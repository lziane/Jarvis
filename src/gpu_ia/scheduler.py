"""
GPU_IA Internal Scheduler
Single scheduler owning Gmail, Zimbra, Calendar sync jobs.
Per V1.2 Section 32: One internal scheduler, Windows Task Scheduler only for service startup.
"""
import asyncio
import logging
import signal
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, time as dt_time, timedelta
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set
from functools import wraps
import pytz

from .config import config
from .error_handler import error_handler, CircuitBreaker, CircuitBreakerState
from .exceptions import SchedulerError, SyncLockError, CircuitBreakerOpenError
from .logging_config import get_logger


logger = get_logger("scheduler")


class CronParser:
    """Simple cron expression parser for scheduling."""

    @staticmethod
    def parse_cron(expression: str, timezone_str: str = "Europe/Paris") -> List[dt_time]:
        """
        Parse cron expression and return next run times for today.
        Supports basic expressions like:
        - "*/30 06-23 * * *" (every 30 min 6am-11pm)
        - "0 7-22 * * *" (hourly 7am-10pm)
        - Specific times: "07:00", "12:00"
        """
        tz = pytz.timezone(timezone_str)
        now = datetime.now(tz)
        times = []

        # Handle list of specific times (Gmail format)
        if isinstance(expression, list):
            for time_str in expression:
                try:
                    h, m = map(int, time_str.split(":"))
                    run_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
                    if run_time > now:
                        times.append(run_time.timetz())
                except Exception:
                    pass
            return times

        # Handle cron expression
        parts = expression.strip().split()
        if len(parts) != 5:
            return times

        minute_spec, hour_spec = parts[0], parts[1]

        # Parse hour range
        hours = CronParser._parse_range(hour_spec, 0, 23)

        # Parse minute spec
        if minute_spec.startswith("*/"):
            # Every N minutes
            interval = int(minute_spec[2:])
            minutes = list(range(0, 60, interval))
        elif "," in minute_spec:
            minutes = [int(m) for m in minute_spec.split(",")]
        else:
            minutes = [int(minute_spec)]

        # Generate times for today
        for hour in hours:
            for minute in minutes:
                run_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if run_time > now:
                    times.append(run_time.timetz())

        return sorted(times)

    @staticmethod
    def _parse_range(spec: str, min_val: int, max_val: int) -> List[int]:
        """Parse range specification like '7-22' or '*'."""
        if spec == "*":
            return list(range(min_val, max_val + 1))
        if "-" in spec:
            start, end = map(int, spec.split("-"))
            return list(range(start, end + 1))
        return [int(spec)]


class SyncSource(Enum):
    GMAIL = "gmail"
    ZIMBRA = "zimbra"
    CALENDAR = "calendar"


class SyncStatus(Enum):
    SCHEDULED = "scheduled"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


@dataclass
class SyncJob:
    """A scheduled synchronization job."""
    source: SyncSource
    account_id: int
    account_email: str
    sync_type: str = "incremental"  # 'initial', 'incremental', 'catchup', 'manual'
    priority: int = 0  # Higher = more urgent
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __lt__(self, other: "SyncJob") -> bool:
        """For priority queue ordering - higher priority first."""
        if not isinstance(other, SyncJob):
            return NotImplemented
        # Priority queue uses min-heap, so negate priority
        return self.priority > other.priority


@dataclass
class SyncResult:
    """Result of a sync execution."""
    job: SyncJob
    status: SyncStatus
    items_new: int = 0
    items_updated: int = 0
    items_deleted: int = 0
    items_errors: int = 0
    cursor_before: Optional[str] = None
    cursor_after: Optional[str] = None
    error: Optional[str] = None
    started_at: datetime = field(default_factory=datetime.utcnow)
    completed_at: Optional[datetime] = None
    duration_ms: int = 0


class SyncLock:
    """Per-account and per-profile lock to prevent concurrent syncs."""

    def __init__(self):
        self._locks: Dict[str, asyncio.Lock] = {}
        self._held_by: Dict[str, str] = {}  # lock_key -> job_id

    def _lock_key(self, source: SyncSource, account_id: int) -> str:
        return f"{source.value}:{account_id}"

    async def acquire(self, source: SyncSource, account_id: int, job_id: str, timeout: float = 30.0) -> bool:
        """Try to acquire lock for sync."""
        key = self._lock_key(source, account_id)

        if key not in self._locks:
            self._locks[key] = asyncio.Lock()

        lock = self._locks[key]

        try:
            await asyncio.wait_for(lock.acquire(), timeout=timeout)
            self._held_by[key] = job_id
            logger.debug(f"Sync lock acquired: {key} by {job_id}")
            return True
        except asyncio.TimeoutError:
            logger.warning(f"Sync lock timeout: {key} (held by {self._held_by.get(key, 'unknown')})")
            return False

    def release(self, source: SyncSource, account_id: int, job_id: str) -> bool:
        """Release lock if held by this job."""
        key = self._lock_key(source, account_id)

        if self._held_by.get(key) != job_id:
            logger.warning(f"Lock release attempted by non-holder: {key} (holder: {self._held_by.get(key)}, requester: {job_id})")
            return False

        if key in self._locks:
            self._locks[key].release()
            del self._held_by[key]
            logger.debug(f"Sync lock released: {key} by {job_id}")
            return True

        return False

    def is_locked(self, source: SyncSource, account_id: int) -> bool:
        """Check if lock is held."""
        key = self._lock_key(source, account_id)
        return key in self._held_by

    def get_holder(self, source: SyncSource, account_id: int) -> Optional[str]:
        """Get current lock holder job ID."""
        key = self._lock_key(source, account_id)
        return self._held_by.get(key)


class Scheduler:
    """
    Internal scheduler for Gmail, Zimbra, Calendar sync jobs.

    Features per V1.2:
    - Single scheduler owning all sync jobs
    - Per-account and per-profile locks
    - No overlapping syncs on same source
    - Exponential backoff with jitter for retries
    - Circuit breaker after repeated failures
    - Graceful shutdown
    - Checkpoints for resume
    - Idempotent operations
    - UTC timestamps with Europe/Paris timezone handling
    """

    def __init__(self):
        self._sync_config = config.scheduler
        self._timezone = self._sync_config.get('timezone', 'Europe/Paris')

        # Job queue
        self._job_queue: asyncio.PriorityQueue = asyncio.PriorityQueue()
        self._running_jobs: Dict[str, SyncJob] = {}
        self._job_results: List[SyncResult] = []

        # Locks
        self._sync_lock = SyncLock()

        # Circuit breakers per source/account
        self._circuit_breakers: Dict[str, CircuitBreaker] = {}

        # Control
        self._running = False
        self._shutdown_event = asyncio.Event()
        self._scheduler_task: Optional[asyncio.Task] = None
        self._dispatcher_task: Optional[asyncio.Task] = None

        # Handlers (to be set by modules)
        self._handlers: Dict[SyncSource, Callable] = {}

        # Job counter for unique IDs
        self._job_counter = 0

    def register_handler(self, source: SyncSource, handler: Callable):
        """Register sync handler for a source."""
        self._handlers[source] = handler
        logger.info(f"Registered handler for {source.value}")

    def _get_circuit_breaker(self, source: SyncSource, account_id: int) -> CircuitBreaker:
        """Get or create circuit breaker for source/account."""
        key = f"{source.value}:{account_id}"
        if key not in self._circuit_breakers:
            self._circuit_breakers[key] = CircuitBreaker(
                name=key,
                failure_threshold=5,
                success_threshold=2,
                timeout=300  # 5 minutes
            )
        return self._circuit_breakers[key]

    def _generate_job_id(self) -> str:
        self._job_counter += 1
        return f"job_{self._job_counter}_{int(time.time() * 1000)}"

    async def start(self):
        """Start the scheduler."""
        if self._running:
            logger.warning("Scheduler already running")
            return

        self._running = True
        self._shutdown_event.clear()

        # Start dispatcher (checks for scheduled jobs)
        self._dispatcher_task = asyncio.create_task(self._dispatcher_loop())

        # Start job processor
        self._scheduler_task = asyncio.create_task(self._processor_loop())

        # Schedule initial jobs from config
        await self._schedule_from_config()

        logger.info("Scheduler started")

    async def stop(self, graceful: bool = True):
        """Stop the scheduler."""
        if not self._running:
            return

        logger.info("Stopping scheduler...")
        self._running = False
        self._shutdown_event.set()

        # Wait for running jobs if graceful
        if graceful and self._running_jobs:
            logger.info(f"Waiting for {len(self._running_jobs)} running jobs to complete...")
            # Interrupt running jobs
            for job_id, job in list(self._running_jobs.items()):
                # Mark as interrupted - handlers should check _shutdown_event
                pass

            # Wait up to 60 seconds for completion
            try:
                await asyncio.wait_for(
                    self._wait_for_running_jobs(),
                    timeout=60.0
                )
            except asyncio.TimeoutError:
                logger.warning("Timeout waiting for running jobs")

        # Cancel tasks
        for task in [self._dispatcher_task, self._scheduler_task]:
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        logger.info("Scheduler stopped")

    async def _wait_for_running_jobs(self):
        """Wait for all running jobs to complete."""
        while self._running_jobs:
            await asyncio.sleep(1.0)

    async def _schedule_from_config(self):
        """Schedule initial jobs from configuration."""
        sync_schedule = self._sync_config.get('sync_schedule', {})

        # This would normally read accounts from database and schedule
        # For now, we just log the schedule
        for source_str, schedule in sync_schedule.items():
            try:
                source = SyncSource(source_str)
                logger.info(f"Schedule for {source.value}: {schedule}")
            except ValueError:
                logger.warning(f"Unknown sync source in config: {source_str}")

    async def schedule_sync(
        self,
        source: SyncSource,
        account_id: int,
        account_email: str,
        sync_type: str = "incremental",
        delay_seconds: float = 0,
        priority: int = 0
    ) -> str:
        """Schedule a sync job."""
        job_id = self._generate_job_id()

        job = SyncJob(
            source=source,
            account_id=account_id,
            account_email=account_email,
            sync_type=sync_type,
            priority=priority,
            metadata={"job_id": job_id}
        )

        # Add delay if specified
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)

        # Priority queue uses negative priority for max-heap behavior
        await self._job_queue.put((-priority, time.time(), job))
        logger.debug(f"Scheduled sync: {job_id} ({source.value}/{account_email})")

        return job_id

    async def schedule_catchup(self, source: SyncSource, account_id: int, account_email: str):
        """Schedule catchup sync after downtime."""
        return await self.schedule_sync(
            source, account_id, account_email,
            sync_type="catchup",
            priority=10  # High priority
        )

    async def _dispatcher_loop(self):
        """Check for time-based scheduled jobs."""
        while self._running:
            try:
                await self._check_scheduled_jobs()
                await asyncio.sleep(30)  # Check every 30 seconds
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Dispatcher error: {e}")
                await asyncio.sleep(60)

    async def _check_scheduled_jobs(self):
        """Check if any scheduled jobs should run now based on cron config."""
        try:
            sync_schedule = self._sync_config.get('sync_schedule', {})
            timezone_str = self._timezone
            tz = pytz.timezone(timezone_str)
            now = datetime.now(tz)

            # Check each source's schedule
            for source_str, schedule_expr in sync_schedule.items():
                try:
                    source = SyncSource(source_str)
                except ValueError:
                    continue

                # Get next scheduled times for today
                scheduled_times = CronParser.parse_cron(schedule_expr, timezone_str)

                for scheduled_time in scheduled_times:
                    # scheduled_time is a dt_time with timezone (timetz)
                    # Extract naive time components to avoid double-localization
                    scheduled_dt = datetime.combine(
                        now.date(),
                        dt_time(hour=scheduled_time.hour, minute=scheduled_time.minute, second=0, microsecond=0)
                    )
                    scheduled_dt = tz.localize(scheduled_dt)

                    time_diff = (scheduled_dt - now).total_seconds()

                    # If scheduled time is within the next 60 seconds (and not in past)
                    if 0 <= time_diff <= 60:
                        # Check if we already have a job scheduled for this time
                        # (avoid duplicate scheduling)
                        await self._schedule_recurring_sync(source, scheduled_dt)

        except Exception as e:
            logger.error(f"Error checking scheduled jobs: {e}")

    async def _schedule_recurring_sync(self, source: SyncSource, scheduled_time: datetime):
        """Schedule recurring sync for all enabled accounts of this source."""
        try:
            from .memory import memory_manager

            with memory_manager._get_conn() as conn:
                accounts = conn.execute(
                    "SELECT id, email FROM accounts WHERE type = ? AND sync_enabled = 1",
                    (source.value,)
                ).fetchall()

            for acc in accounts:
                # Check if we already have a recent job for this account/source
                recent = False
                for job in self._running_jobs.values():
                    if job.source == source and job.account_id == acc["id"]:
                        recent = True
                        break

                if not recent:
                    # Check queue too
                    # Schedule with small random delay to avoid thundering herd
                    import random
                    delay = random.uniform(0, 30)

                    await self.schedule_sync(
                        source=source,
                        account_id=acc["id"],
                        account_email=acc["email"],
                        sync_type="incremental",
                        delay_seconds=delay,
                        priority=0
                    )
                    logger.debug(f"Scheduled recurring {source.value} sync for {acc['email']} at {scheduled_time}")

        except Exception as e:
            logger.error(f"Error scheduling recurring sync: {e}")

    async def _processor_loop(self):
        """Process jobs from queue."""
        while self._running:
            try:
                # Get next job with timeout to allow shutdown check
                try:
                    priority, timestamp, job = await asyncio.wait_for(
                        self._job_queue.get(),
                        timeout=1.0
                    )
                except asyncio.TimeoutError:
                    continue

                # Process job
                await self._execute_job(job)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Processor error: {e}")
                await asyncio.sleep(5)

    async def _execute_job(self, job: SyncJob):
        """Execute a sync job with locking, circuit breaker, retry."""
        job_id = job.metadata.get("job_id", self._generate_job_id())
        self._running_jobs[job_id] = job

        # Get circuit breaker
        cb = self._get_circuit_breaker(job.source, job.account_id)

        # Check circuit breaker
        if cb.state == CircuitBreakerState.OPEN:
            logger.warning(f"Circuit breaker open for {job.source.value}/{job.account_email}, skipping")
            result = SyncResult(
                job=job,
                status=SyncStatus.FAILED,
                error="Circuit breaker open",
                completed_at=datetime.utcnow()
            )
            self._job_results.append(result)
            del self._running_jobs[job_id]
            return

        # Acquire lock
        lock_acquired = await self._sync_lock.acquire(
            job.source, job.account_id, job_id, timeout=10.0
        )

        if not lock_acquired:
            # Re-queue with delay
            logger.warning(f"Could not acquire lock for {job.source.value}/{job.account_email}, re-queuing")
            await asyncio.sleep(30)
            await self._job_queue.put((-job.priority, time.time(), job))
            del self._running_jobs[job_id]
            return

        # Execute with retry and circuit breaker
        start_time = time.time()
        result = None

        try:
            result = await error_handler.execute_with_retry(
                self._run_sync_handler,
                job,
                policy_name="collector",
                circuit_breaker=f"{job.source.value}:{job.account_id}"
            )
            result.completed_at = datetime.utcnow()
            result.duration_ms = int((time.time() - start_time) * 1000)

        except CircuitBreakerOpenError as e:
            logger.error(f"Circuit breaker opened during sync: {e}")
            result = SyncResult(
                job=job,
                status=SyncStatus.FAILED,
                error=str(e),
                completed_at=datetime.utcnow(),
                duration_ms=int((time.time() - start_time) * 1000)
            )
        except Exception as e:
            logger.error(f"Sync job failed: {job_id} - {e}")
            result = SyncResult(
                job=job,
                status=SyncStatus.FAILED,
                error=str(e),
                completed_at=datetime.utcnow(),
                duration_ms=int((time.time() - start_time) * 1000)
            )
        finally:
            # Always release lock
            self._sync_lock.release(job.source, job.account_id, job_id)
            del self._running_jobs[job_id]

        # Store result
        if result:
            self._job_results.append(result)
            logger.info(f"Sync completed: {job_id} - {result.status.value} "
                       f"(new: {result.items_new}, updated: {result.items_updated}, errors: {result.items_errors})")

    async def _run_sync_handler(self, job: SyncJob) -> SyncResult:
        """Run the actual sync handler for the source."""
        handler = self._handlers.get(job.source)

        if not handler:
            raise SchedulerError(f"No handler registered for {job.source.value}")

        # Call handler with job info
        # Handler should return dict with items_new, items_updated, etc.
        sync_result = await handler(
            account_id=job.account_id,
            account_email=job.account_email,
            sync_type=job.sync_type,
            metadata=job.metadata
        )

        return SyncResult(
            job=job,
            status=SyncStatus(sync_result.get("status", "success")),
            items_new=sync_result.get("items_new", 0),
            items_updated=sync_result.get("items_updated", 0),
            items_deleted=sync_result.get("items_deleted", 0),
            items_errors=sync_result.get("items_errors", 0),
            cursor_before=sync_result.get("cursor_before"),
            cursor_after=sync_result.get("cursor_after"),
            error=sync_result.get("error")
        )

    def get_status(self) -> Dict[str, Any]:
        """Get scheduler status."""
        return {
            "running": self._running,
            "queue_size": self._job_queue.qsize(),
            "running_jobs": len(self._running_jobs),
            "running_job_details": [
                {
                    "job_id": job.metadata.get("job_id"),
                    "source": job.source.value,
                    "account": job.account_email,
                    "type": job.sync_type
                }
                for job in self._running_jobs.values()
            ],
            "circuit_breakers": {
                name: {"state": cb.state.value, "failures": cb.failure_count}
                for name, cb in self._circuit_breakers.items()
            },
            "locks_held": len(self._sync_lock._held_by),
            "completed_jobs": len(self._job_results)
        }

    def get_recent_results(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Get recent sync results."""
        results = self._job_results[-limit:]
        return [
            {
                "job_id": r.job.metadata.get("job_id"),
                "source": r.job.source.value,
                "account": r.job.account_email,
                "type": r.job.sync_type,
                "status": r.status.value,
                "items_new": r.items_new,
                "items_updated": r.items_updated,
                "items_deleted": r.items_deleted,
                "items_errors": r.items_errors,
                "duration_ms": r.duration_ms,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "completed_at": r.completed_at.isoformat() if r.completed_at else None,
                "error": r.error
            }
            for r in results
        ]


# Global scheduler instance
scheduler = Scheduler()


def setup_signal_handlers(scheduler_instance: Scheduler):
    """Setup signal handlers for graceful shutdown."""
    def signal_handler(signum, frame):
        logger.info(f"Received signal {signum}, initiating graceful shutdown...")
        asyncio.create_task(scheduler_instance.stop(graceful=True))

    # Windows signals
    try:
        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
    except (AttributeError, ValueError):
        # Some signals not available on Windows
        pass

    # Windows-specific
    try:
        signal.signal(signal.SIGBREAK, signal_handler)
    except (AttributeError, ValueError):
        pass