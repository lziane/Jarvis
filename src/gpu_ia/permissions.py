"""
GPU_IA Permissions System
Granular permission checking with context-aware validation.
"""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Callable, Awaitable
from functools import wraps

from .exceptions import PermissionDeniedError, UnauthorizedActionError
from .router import router
from .state_machine import state_machine, ActionState
from .logging_config import get_logger


logger = get_logger("permissions")


class Permission(Enum):
    """System permissions."""
    # Conversation mode
    CHAT = "chat"

    # Email permissions
    EMAIL_READ = "email_read"
    EMAIL_SEND = "email_send"
    EMAIL_DELETE = "email_delete"
    EMAIL_BULK_OPERATION = "email_bulk_operation"

    # Calendar permissions
    CALENDAR_READ = "calendar_read"
    CALENDAR_WRITE = "calendar_write"
    CALENDAR_DELETE = "calendar_delete"
    CALENDAR_BULK_OPERATION = "calendar_bulk_operation"

    # File/Attachment permissions
    FILE_READ = "file_read"
    FILE_WRITE = "file_write"
    FILE_DELETE = "file_delete"

    # Memory permissions
    MEMORY_READ = "memory_read"
    MEMORY_WRITE = "memory_write"
    MEMORY_DELETE = "memory_delete"
    MEMORY_ARCHIVE = "memory_archive"
    MEMORY_BACKUP = "memory_backup"
    MEMORY_RESTORE = "memory_restore"

    # Search permissions
    SEARCH = "search"
    SEARCH_ARCHIVE = "search_archive"
    SEARCH_TRASH = "search_trash"

    # Classification permissions
    CLASSIFY = "classify"
    RECLASSIFY_BULK = "reclassify_bulk"
    CREATE_CATEGORY = "create_category"

    # System permissions
    SHUTDOWN = "shutdown"
    CONFIG_WRITE = "config_write"
    MODEL_MANAGE = "model_manage"

    # Admin/debug
    DEBUG = "debug"
    AUDIT_LOG = "audit_log"


# Permissions requiring explicit user confirmation
CONFIRMATION_REQUIRED = {
    Permission.EMAIL_SEND,
    Permission.EMAIL_DELETE,
    Permission.EMAIL_BULK_OPERATION,
    Permission.CALENDAR_WRITE,
    Permission.CALENDAR_DELETE,
    Permission.CALENDAR_BULK_OPERATION,
    Permission.FILE_DELETE,
    Permission.MEMORY_DELETE,
    Permission.MEMORY_ARCHIVE,
    Permission.MEMORY_RESTORE,
    Permission.RECLASSIFY_BULK,
    Permission.SHUTDOWN,
    Permission.CONFIG_WRITE,
    Permission.MODEL_MANAGE,
}

# Permissions that create state machine actions
STATE_MACHINE_ACTIONS = {
    Permission.EMAIL_SEND: "gmail_send",
    Permission.EMAIL_DELETE: "gmail_delete",
    Permission.CALENDAR_WRITE: "calendar_write",
    Permission.CALENDAR_DELETE: "calendar_delete",
    Permission.MEMORY_RESTORE: "backup_restore",
    Permission.RECLASSIFY_BULK: "bulk_reclassify",
}


@dataclass
class PermissionContext:
    """Context for permission checking."""
    permission: Permission
    mode: str
    user_id: str = "local"
    resource_id: Optional[str] = None  # e.g., account email, calendar ID
    action_data: Optional[Dict[str, Any]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PermissionResult:
    """Result of permission check."""
    allowed: bool
    permission: Permission
    reason: Optional[str] = None
    requires_confirmation: bool = False
    action_type: Optional[str] = None
    action_id: Optional[str] = None


class PermissionsManager:
    """
    Manages permissions with mode-based access control,
    confirmation requirements, and state machine integration.
    """

    def __init__(self):
        self._mode_permissions: Dict[str, Set[Permission]] = {}
        self._custom_checks: Dict[Permission, Callable[[PermissionContext], Awaitable[bool]]] = {}
        self._audit_callbacks: List[Callable[[PermissionContext, PermissionResult], Awaitable[None]]] = []
        self._load_default_permissions()

    def _load_default_permissions(self):
        """Load permissions from router configuration."""
        # These are defined in config.yaml and loaded by router
        # We'll sync with router on first check
        pass

    def sync_with_router(self):
        """Sync permissions from router's mode configuration."""
        router_cfg = router.router if hasattr(router, 'router') else None
        # Router loads from config, we trust it as source of truth
        pass

    def get_mode_permissions(self, mode: str) -> Set[Permission]:
        """Get permissions for a mode."""
        if mode in self._mode_permissions:
            return self._mode_permissions[mode]

        # Fallback to router
        if router.current_mode == mode:
            mode_obj = router.get_mode(mode)
            if mode_obj:
                perms = set()
                for p in mode_obj.permissions:
                    try:
                        perms.add(Permission(p))
                    except ValueError:
                        logger.warning(f"Unknown permission in mode {mode}: {p}")
                self._mode_permissions[mode] = perms
                return perms

        return set()

    async def check_permission(self, context: PermissionContext) -> PermissionResult:
        """
        Check if permission is granted in current context.
        Returns detailed result with confirmation requirements.
        """
        mode_perms = self.get_mode_permissions(context.mode)

        # Check if permission exists in mode
        if context.permission not in mode_perms:
            result = PermissionResult(
                allowed=False,
                permission=context.permission,
                reason=f"Permission {context.permission.value} not granted in mode {context.mode}"
            )
            await self._audit(context, result)
            return result

        # Run custom checks if any
        if context.permission in self._custom_checks:
            try:
                custom_allowed = await self._custom_checks[context.permission](context)
                if not custom_allowed:
                    result = PermissionResult(
                        allowed=False,
                        permission=context.permission,
                        reason="Custom check failed"
                    )
                    await self._audit(context, result)
                    return result
            except Exception as e:
                logger.error(f"Custom check error for {context.permission}: {e}")
                result = PermissionResult(
                    allowed=False,
                    permission=context.permission,
                    reason=f"Custom check error: {e}"
                )
                await self._audit(context, result)
                return result

        # Check confirmation requirement
        requires_confirmation = context.permission in CONFIRMATION_REQUIRED
        action_type = STATE_MACHINE_ACTIONS.get(context.permission)

        result = PermissionResult(
            allowed=True,
            permission=context.permission,
            requires_confirmation=requires_confirmation,
            action_type=action_type
        )

        await self._audit(context, result)
        return result

    async def require_permission(
        self,
        permission: Permission,
        action_data: Optional[Dict[str, Any]] = None,
        resource_id: Optional[str] = None,
        **metadata
    ) -> PermissionResult:
        """
        Require a permission, raising if not granted.
        Creates state machine action if confirmation needed.
        """
        context = PermissionContext(
            permission=permission,
            mode=router.current_mode or "unknown",
            resource_id=resource_id,
            action_data=action_data,
            metadata=metadata
        )

        result = await self.check_permission(context)

        if not result.allowed:
            raise PermissionDeniedError(permission.value, context.mode)

        # If confirmation required, create state machine action
        if result.requires_confirmation and action_data:
            action_record = await state_machine.create_action(
                action_type=result.action_type or permission.value,
                payload=action_data,
                metadata={"permission": permission.value, "resource_id": resource_id, **metadata}
            )
            result.action_id = action_record.action_id

            # Move to approval pending
            await state_machine.request_approval(action_record.action_id)

        return result

    async def confirm_action(self, action_id: str, payload: Optional[Dict[str, Any]] = None) -> bool:
        """Confirm a pending action."""
        try:
            await state_machine.approve(action_id, payload)
            return True
        except Exception as e:
            logger.error(f"Action confirmation failed: {e}")
            return False

    async def execute_action(self, action_id: str) -> Any:
        """Execute an approved action."""
        record = await state_machine.get_action(action_id)
        if not record:
            raise UnauthorizedActionError("execute", f"Action not found: {action_id}")

        if record.state != ActionState.APPROVED:
            raise UnauthorizedActionError("execute", f"Action not approved: {record.state.value}")

        await state_machine.execute(action_id)
        return record

    async def complete_action(self, action_id: str, result: Dict[str, Any], needs_verification: bool = True):
        """Complete an action execution."""
        await state_machine.complete(action_id, result, needs_verification)

    async def verify_action(self, action_id: str, verification: Dict[str, Any]):
        """Verify action result."""
        await state_machine.verify(action_id, verification)

    def register_custom_check(self, permission: Permission, check: Callable[[PermissionContext], Awaitable[bool]]):
        """Register a custom permission check."""
        self._custom_checks[permission] = check

    def register_audit_callback(self, callback: Callable[[PermissionContext, PermissionResult], Awaitable[None]]):
        """Register audit callback for permission checks."""
        self._audit_callbacks.append(callback)

    async def _audit(self, context: PermissionContext, result: PermissionResult):
        """Log permission check for audit trail."""
        log_data = {
            "permission": context.permission.value,
            "mode": context.mode,
            "allowed": result.allowed,
            "resource_id": context.resource_id,
            "requires_confirmation": result.requires_confirmation,
            "action_id": result.action_id
        }

        if result.allowed:
            logger.debug(f"Permission granted: {context.permission.value}", extra=log_data)
        else:
            logger.warning(f"Permission denied: {context.permission.value}", extra=log_data)

        for callback in self._audit_callbacks:
            try:
                await callback(context, result)
            except Exception as e:
                logger.error(f"Audit callback error: {e}")


# Global permissions manager
permissions_manager = PermissionsManager()


# Decorators for easy permission checking
def require_permission(permission: Permission, **context_kwargs):
    """Decorator to require permission for a function."""
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            # Extract action_data from function arguments if available
            action_data = kwargs.pop('_action_data', None)
            resource_id = kwargs.pop('_resource_id', None)

            result = await permissions_manager.require_permission(
                permission,
                action_data=action_data,
                resource_id=resource_id,
                **context_kwargs
            )

            # If confirmation needed, store action_id for later
            if result.requires_confirmation:
                kwargs['_action_id'] = result.action_id

            return await func(*args, **kwargs)

        @wraps(func)
        def sync_wrapper(*args, **kwargs):
            # For sync functions
            loop = asyncio.get_event_loop()
            return loop.run_until_complete(async_wrapper(*args, **kwargs))

        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        else:
            return sync_wrapper

    return decorator


def confirm_required(permission: Permission):
    """Decorator that requires confirmation before execution."""
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            action_id = kwargs.pop('_action_id', None)
            if not action_id:
                # Need to request confirmation first
                raise PermissionDeniedError(
                    permission.value,
                    router.current_mode or "unknown",
                    "Confirmation required before execution"
                )

            # Verify approval
            record = await state_machine.get_action(action_id)
            if not record or record.state != ActionState.APPROVED:
                raise PermissionDeniedError(
                    permission.value,
                    router.current_mode or "unknown",
                    "Action not approved"
                )

            # Execute with verification
            await state_machine.execute(action_id)
            try:
                result = await func(*args, **kwargs)
                await state_machine.complete(action_id, {"result": str(result)}, needs_verification=True)
                return result
            except Exception as e:
                await state_machine.fail(action_id, str(e))
                raise

        return async_wrapper
    return decorator


@asynccontextmanager
async def permission_context(permission: Permission, **context):
    """Context manager for permission-checked operations."""
    result = await permissions_manager.require_permission(permission, **context)
    if not result.allowed:
        raise PermissionDeniedError(permission.value, router.current_mode or "unknown")

    try:
        yield result
    finally:
        pass  # Cleanup if needed