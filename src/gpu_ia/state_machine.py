"""
GPU_IA State Machine
Manages state transitions for sensitive operations requiring approval.
"""
import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Callable, Awaitable
from collections import defaultdict

from .exceptions import (
    StateMachineError, InvalidTransitionError, ActionExpiredError, ActionMismatchError
)
from .logging_config import get_logger


logger = get_logger("state_machine")


class ActionState(Enum):
    """States for sensitive actions."""
    PLANNED = "planned"              # Action planned, awaiting approval
    APPROVAL_PENDING = "approval_pending"  # Presented to user, waiting for confirmation
    APPROVED = "approved"            # User approved, ready to execute
    RUNNING = "running"              # Execution in progress
    SUCCESS = "success"              # Completed successfully
    FAILED = "failed"                # Execution failed
    NEEDS_VERIFICATION = "needs_verification"  # Executed, needs result verification
    VERIFIED = "verified"            # Result verified
    INTERRUPTED = "interrupted"      # Interrupted (shutdown, crash)
    EXPIRED = "expired"              # Approval expired
    CANCELLED = "cancelled"          # Cancelled by user


# Valid state transitions
VALID_TRANSITIONS = {
    ActionState.PLANNED: [ActionState.APPROVAL_PENDING, ActionState.CANCELLED],
    ActionState.APPROVAL_PENDING: [ActionState.APPROVED, ActionState.EXPIRED, ActionState.CANCELLED],
    ActionState.APPROVED: [ActionState.RUNNING, ActionState.CANCELLED, ActionState.EXPIRED],
    ActionState.RUNNING: [ActionState.SUCCESS, ActionState.FAILED, ActionState.NEEDS_VERIFICATION, ActionState.INTERRUPTED],
    ActionState.SUCCESS: [ActionState.VERIFIED],
    ActionState.FAILED: [ActionState.PLANNED],  # Can retry
    ActionState.NEEDS_VERIFICATION: [ActionState.VERIFIED, ActionState.FAILED],
    ActionState.VERIFIED: [],  # Terminal
    ActionState.INTERRUPTED: [ActionState.PLANNED],  # Can resume
    ActionState.EXPIRED: [ActionState.PLANNED],  # Can restart
    ActionState.CANCELLED: [],  # Terminal
}


@dataclass
class ActionContext:
    """Context data for an action."""
    action_id: str
    action_type: str  # e.g., "gmail_send", "calendar_write", "bulk_reclassify"
    payload: Dict[str, Any]  # Full action data for verification
    payload_hash: str  # SHA-256 of payload for tamper detection
    created_at: datetime
    expires_at: datetime
    approved_at: Optional[datetime] = None
    executed_at: Optional[datetime] = None
    verified_at: Optional[datetime] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ActionRecord:
    """Complete action record for persistence."""
    action_id: str
    action_type: str
    state: ActionState
    payload: Dict[str, Any]
    payload_hash: str
    created_at: datetime
    expires_at: datetime
    approved_at: Optional[datetime] = None
    executed_at: Optional[datetime] = None
    verified_at: Optional[datetime] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    retry_count: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


class StateMachine:
    """
    State machine for sensitive actions.
    Ensures proper approval flow and prevents tampering.
    """

    def __init__(self, approval_ttl_minutes: int = 5):
        self._actions: Dict[str, ActionRecord] = {}
        self._approval_ttl = timedelta(minutes=approval_ttl_minutes)
        self._locks: Dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._callbacks: Dict[ActionState, List[Callable[[ActionRecord], Awaitable[None]]]] = defaultdict(list)
        self._cleanup_task: Optional[asyncio.Task] = None

    async def start(self):
        """Start background cleanup task."""
        self._cleanup_task = asyncio.create_task(self._cleanup_expired())
        logger.info("State machine started")

    async def stop(self):
        """Stop background cleanup task."""
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
        logger.info("State machine stopped")

    def _compute_hash(self, payload: Dict[str, Any]) -> str:
        """Compute SHA-256 hash of payload for tamper detection."""
        import hashlib
        import json
        content = json.dumps(payload, sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(content.encode()).hexdigest()

    def _verify_hash(self, payload: Dict[str, Any], expected_hash: str) -> bool:
        """Verify payload hasn't been tampered with."""
        return self._compute_hash(payload) == expected_hash

    async def create_action(
        self,
        action_type: str,
        payload: Dict[str, Any],
        metadata: Optional[Dict[str, Any]] = None
    ) -> ActionRecord:
        """Create a new action in PLANNED state."""
        action_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

        record = ActionRecord(
            action_id=action_id,
            action_type=action_type,
            state=ActionState.PLANNED,
            payload=payload,
            payload_hash=self._compute_hash(payload),
            created_at=now,
            expires_at=now + self._approval_ttl,
            metadata=metadata or {}
        )

        async with self._locks[action_id]:
            self._actions[action_id] = record
            await self._trigger_callbacks(record)

        logger.info(f"Action created: {action_id} ({action_type})")
        return record

    async def request_approval(self, action_id: str) -> ActionRecord:
        """Move action to APPROVAL_PENDING state."""
        return await self._transition(action_id, ActionState.APPROVAL_PENDING)

    async def approve(self, action_id: str, payload: Optional[Dict[str, Any]] = None) -> ActionRecord:
        """
        Approve an action. If payload provided, verify it matches original.
        """
        async with self._locks[action_id]:
            record = self._actions.get(action_id)
            if not record:
                raise StateMachineError(f"Action not found: {action_id}")

            if record.state != ActionState.APPROVAL_PENDING:
                raise InvalidTransitionError(
                    record.state.value, ActionState.APPROVED.value,
                    [s.value for s in VALID_TRANSITIONS.get(record.state, [])]
                )

            # Check expiration
            if datetime.now(timezone.utc) > record.expires_at:
                record.state = ActionState.EXPIRED
                await self._trigger_callbacks(record)
                raise ActionExpiredError(action_id)

            # Verify payload hasn't changed
            if payload is not None:
                if not self._verify_hash(payload, record.payload_hash):
                    raise ActionMismatchError(action_id, "payload")

            record.state = ActionState.APPROVED
            record.approved_at = datetime.now(timezone.utc)
            await self._trigger_callbacks(record)

        logger.info(f"Action approved: {action_id}")
        return record

    async def execute(self, action_id: str) -> ActionRecord:
        """Move action to RUNNING state."""
        return await self._transition(action_id, ActionState.RUNNING, executed_at=datetime.now(timezone.utc))

    async def complete(self, action_id: str, result: Dict[str, Any], needs_verification: bool = True) -> ActionRecord:
        """Mark action as completed (success or needs verification)."""
        next_state = ActionState.NEEDS_VERIFICATION if needs_verification else ActionState.SUCCESS
        async with self._locks[action_id]:
            record = self._actions.get(action_id)
            if not record:
                raise StateMachineError(f"Action not found: {action_id}")

            record.state = next_state
            record.result = result
            await self._trigger_callbacks(record)

        logger.info(f"Action completed: {action_id} -> {next_state.value}")
        return record

    async def fail(self, action_id: str, error: str) -> ActionRecord:
        """Mark action as failed."""
        async with self._locks[action_id]:
            record = self._actions.get(action_id)
            if not record:
                raise StateMachineError(f"Action not found: {action_id}")

            record.state = ActionState.FAILED
            record.error = error
            record.retry_count += 1
            await self._trigger_callbacks(record)

        logger.warning(f"Action failed: {action_id} - {error}")
        return record

    async def verify(self, action_id: str, verification_result: Dict[str, Any]) -> ActionRecord:
        """Verify action result and mark as VERIFIED."""
        async with self._locks[action_id]:
            record = self._actions.get(action_id)
            if not record:
                raise StateMachineError(f"Action not found: {action_id}")

            if record.state != ActionState.NEEDS_VERIFICATION:
                raise InvalidTransitionError(
                    record.state.value, ActionState.VERIFIED.value,
                    [s.value for s in VALID_TRANSITIONS.get(record.state, [])]
                )

            record.state = ActionState.VERIFIED
            record.verified_at = datetime.now(timezone.utc)
            record.result = {**(record.result or {}), "verification": verification_result}
            await self._trigger_callbacks(record)

        logger.info(f"Action verified: {action_id}")
        return record

    async def cancel(self, action_id: str) -> ActionRecord:
        """Cancel an action."""
        return await self._transition(action_id, ActionState.CANCELLED)

    async def interrupt(self, action_id: str) -> ActionRecord:
        """Mark action as interrupted (e.g., shutdown)."""
        return await self._transition(action_id, ActionState.INTERRUPTED)

    async def resume(self, action_id: str) -> ActionRecord:
        """Resume an interrupted/failed action."""
        async with self._locks[action_id]:
            record = self._actions.get(action_id)
            if not record:
                raise StateMachineError(f"Action not found: {action_id}")

            if record.state not in [ActionState.INTERRUPTED, ActionState.FAILED, ActionState.EXPIRED]:
                raise InvalidTransitionError(
                    record.state.value, ActionState.PLANNED.value,
                    [s.value for s in VALID_TRANSITIONS.get(record.state, [])]
                )

            # Reset for retry
            record.state = ActionState.PLANNED
            record.expires_at = datetime.now(timezone.utc) + self._approval_ttl
            record.error = None
            await self._trigger_callbacks(record)

        logger.info(f"Action resumed: {action_id}")
        return record

    async def _transition(
        self,
        action_id: str,
        new_state: ActionState,
        **extra_fields
    ) -> ActionRecord:
        """Internal state transition with validation."""
        async with self._locks[action_id]:
            record = self._actions.get(action_id)
            if not record:
                raise StateMachineError(f"Action not found: {action_id}")

            valid_next = VALID_TRANSITIONS.get(record.state, [])
            if new_state not in valid_next:
                raise InvalidTransitionError(
                    record.state.value, new_state.value,
                    [s.value for s in valid_next]
                )

            record.state = new_state
            for key, value in extra_fields.items():
                setattr(record, key, value)

            await self._trigger_callbacks(record)

        return record

    async def get_action(self, action_id: str) -> Optional[ActionRecord]:
        """Get action by ID."""
        return self._actions.get(action_id)

    async def get_actions_by_state(self, state: ActionState) -> List[ActionRecord]:
        """Get all actions in a specific state."""
        return [r for r in self._actions.values() if r.state == state]

    async def get_pending_approvals(self) -> List[ActionRecord]:
        """Get actions awaiting approval."""
        return await self.get_actions_by_state(ActionState.APPROVAL_PENDING)

    def register_callback(self, state: ActionState, callback: Callable[[ActionRecord], Awaitable[None]]):
        """Register callback for state changes."""
        self._callbacks[state].append(callback)

    async def _trigger_callbacks(self, record: ActionRecord):
        """Trigger callbacks for new state."""
        callbacks = self._callbacks.get(record.state, [])
        for callback in callbacks:
            try:
                await callback(record)
            except Exception as e:
                logger.error(f"Callback error for {record.action_id}: {e}")

    async def _cleanup_expired(self):
        """Background task to expire old approvals."""
        while True:
            try:
                await asyncio.sleep(60)  # Check every minute
                now = datetime.now(timezone.utc)

                for action_id, record in list(self._actions.items()):
                    if record.state == ActionState.APPROVAL_PENDING and now > record.expires_at:
                        async with self._locks[action_id]:
                            if record.state == ActionState.APPROVAL_PENDING:
                                record.state = ActionState.EXPIRED
                                await self._trigger_callbacks(record)
                                logger.info(f"Action expired: {action_id}")

                    # Clean up old terminal states (older than 24h)
                    if record.state in [ActionState.VERIFIED, ActionState.CANCELLED, ActionState.EXPIRED]:
                        if record.verified_at and now - record.verified_at > timedelta(hours=24):
                            async with self._locks[action_id]:
                                self._actions.pop(action_id, None)
                                self._locks.pop(action_id, None)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Cleanup error: {e}")


# Global state machine instance
state_machine = StateMachine()