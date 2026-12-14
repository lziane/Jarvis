"""
GPU_IA Error Handler
Centralized error handling with retry policies, circuit breaker, and structured logging.
"""
import asyncio
import logging
import random
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Type, TypeVar
from functools import wraps

from .exceptions import (
    GPU_IAError, CircuitBreakerOpenError, NetworkError,
    SyncLockError, DatabaseError, InferenceError
)
from .logging_config import get_logger


logger = get_logger("error_handler")

T = TypeVar('T')


class RetryPolicy:
    """Defines retry behavior for operations."""

    def __init__(
        self,
        max_attempts: int = 3,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
        exponential_base: float = 2.0,
        jitter: float = 0.1,
        retryable_exceptions: Optional[List[Type[Exception]]] = None
    ):
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.exponential_base = exponential_base
        self.jitter = jitter
        self.retryable_exceptions = retryable_exceptions or [
            NetworkError,
            InferenceError,
            DatabaseError,
            asyncio.TimeoutError,
            ConnectionError,
            TimeoutError
        ]

    def calculate_delay(self, attempt: int) -> float:
        """Calculate delay with exponential backoff and jitter."""
        delay = min(
            self.base_delay * (self.exponential_base ** attempt),
            self.max_delay
        )
        # Add jitter: ±jitter% of delay
        jitter_amount = delay * self.jitter
        return delay + random.uniform(-jitter_amount, jitter_amount)

    def is_retryable(self, exception: Exception) -> bool:
        """Check if exception is retryable."""
        return any(isinstance(exception, exc_type) for exc_type in self.retryable_exceptions)


class CircuitBreakerState(Enum):
    CLOSED = "closed"      # Normal operation
    OPEN = "open"          # Failing, reject requests
    HALF_OPEN = "half_open"  # Testing recovery


@dataclass
class CircuitBreaker:
    """Circuit breaker for preventing cascade failures."""
    name: str
    failure_threshold: int = 5
    success_threshold: int = 2
    timeout: float = 60.0  # seconds before half-open

    _state: CircuitBreakerState = field(default=CircuitBreakerState.CLOSED, init=False)
    _failure_count: int = field(default=0, init=False)
    _success_count: int = field(default=0, init=False)
    _last_failure_time: Optional[float] = field(default=None, init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    @property
    def state(self) -> CircuitBreakerState:
        return self._state

    @property
    def failure_count(self) -> int:
        return self._failure_count

    async def call(self, func: Callable[..., T], *args, **kwargs) -> T:
        """Execute function with circuit breaker protection."""
        async with self._lock:
            if self._state == CircuitBreakerState.OPEN:
                if time.time() - self._last_failure_time >= self.timeout:
                    self._state = CircuitBreakerState.HALF_OPEN
                    self._success_count = 0
                    logger.info(f"Circuit breaker {self.name}: OPEN -> HALF_OPEN")
                else:
                    raise CircuitBreakerOpenError(
                        self.name, "unknown", self._failure_count
                    )

        try:
            result = await func(*args, **kwargs) if asyncio.iscoroutinefunction(func) else func(*args, **kwargs)
            await self._on_success()
            return result
        except Exception as e:
            await self._on_failure()
            raise

    async def _on_success(self):
        async with self._lock:
            self._failure_count = 0
            if self._state == CircuitBreakerState.HALF_OPEN:
                self._success_count += 1
                if self._success_count >= self.success_threshold:
                    self._state = CircuitBreakerState.CLOSED
                    logger.info(f"Circuit breaker {self.name}: HALF_OPEN -> CLOSED")

    async def _on_failure(self):
        async with self._lock:
            self._failure_count += 1
            self._last_failure_time = time.time()
            self._success_count = 0

            if self._state == CircuitBreakerState.HALF_OPEN:
                self._state = CircuitBreakerState.OPEN
                logger.warning(f"Circuit breaker {self.name}: HALF_OPEN -> OPEN")
            elif self._failure_count >= self.failure_threshold:
                self._state = CircuitBreakerState.OPEN
                logger.warning(f"Circuit breaker {self.name}: CLOSED -> OPEN (failures: {self._failure_count})")

    def reset(self):
        """Manually reset circuit breaker."""
        self._state = CircuitBreakerState.CLOSED
        self._failure_count = 0
        self._success_count = 0
        self._last_failure_time = None


class ErrorHandler:
    """Centralized error handling with retry, circuit breaker, and logging."""

    def __init__(self):
        self._circuit_breakers: Dict[str, CircuitBreaker] = {}
        self._retry_policies: Dict[str, RetryPolicy] = {}
        self._default_retry = RetryPolicy()

        # Register default retry policies
        self.register_retry_policy("default", RetryPolicy())
        self.register_retry_policy("network", RetryPolicy(
            max_attempts=5, base_delay=2.0, max_delay=120.0
        ))
        self.register_retry_policy("inference", RetryPolicy(
            max_attempts=2, base_delay=1.0, max_delay=10.0,
            retryable_exceptions=[InferenceError, asyncio.TimeoutError]
        ))
        self.register_retry_policy("database", RetryPolicy(
            max_attempts=3, base_delay=0.5, max_delay=5.0,
            retryable_exceptions=[DatabaseError]
        ))
        self.register_retry_policy("collector", RetryPolicy(
            max_attempts=3, base_delay=5.0, max_delay=300.0,
            retryable_exceptions=[NetworkError, TimeoutError]
        ))

    def register_circuit_breaker(self, name: str, **kwargs) -> CircuitBreaker:
        """Register a circuit breaker."""
        cb = CircuitBreaker(name, **kwargs)
        self._circuit_breakers[name] = cb
        return cb

    def get_circuit_breaker(self, name: str) -> Optional[CircuitBreaker]:
        """Get circuit breaker by name."""
        return self._circuit_breakers.get(name)

    def register_retry_policy(self, name: str, policy: RetryPolicy):
        """Register a retry policy."""
        self._retry_policies[name] = policy

    def get_retry_policy(self, name: str) -> RetryPolicy:
        """Get retry policy by name."""
        return self._retry_policies.get(name, self._default_retry)

    async def execute_with_retry(
        self,
        func: Callable[..., T],
        *args,
        policy_name: str = "default",
        circuit_breaker: Optional[str] = None,
        **kwargs
    ) -> T:
        """Execute function with retry policy and optional circuit breaker."""
        policy = self.get_retry_policy(policy_name)
        cb = self._circuit_breakers.get(circuit_breaker) if circuit_breaker else None

        last_exception = None

        for attempt in range(policy.max_attempts):
            try:
                if cb:
                    return await cb.call(func, *args, **kwargs)
                else:
                    if asyncio.iscoroutinefunction(func):
                        return await func(*args, **kwargs)
                    else:
                        return func(*args, **kwargs)

            except Exception as e:
                last_exception = e

                # Log retry attempt
                if attempt < policy.max_attempts - 1:
                    delay = policy.calculate_delay(attempt)
                    logger.warning(
                        f"Attempt {attempt + 1}/{policy.max_attempts} failed: {e}. "
                        f"Retrying in {delay:.1f}s (policy: {policy_name})"
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error(
                        f"All {policy.max_attempts} attempts failed (policy: {policy_name}): {e}"
                    )

                # Check if we should retry
                if not policy.is_retryable(e):
                    logger.error(f"Non-retryable exception: {type(e).__name__}: {e}")
                    raise

        raise last_exception

    def handle_error(self, error: Exception, context: Dict[str, Any] = None) -> GPU_IAError:
        """Convert exception to GPU_IAError with context."""
        if isinstance(error, GPU_IAError):
            return error

        context = context or {}

        # Map common exceptions
        if isinstance(error, asyncio.TimeoutError):
            return InferenceTimeoutError(context.get("timeout", 30.0))
        elif isinstance(error, ConnectionError):
            return NetworkError(str(error), context)
        elif isinstance(error, PermissionError):
            from .exceptions import PermissionDeniedError
            return PermissionDeniedError(
                context.get("permission", "unknown"),
                context.get("mode", "unknown")
            )
        elif isinstance(error, sqlite3.IntegrityError):
            return DatabaseError(f"Integrity error: {error}", context)
        elif isinstance(error, sqlite3.OperationalError):
            return DatabaseError(f"Operational error: {error}", context)

        # Generic wrapper
        return GPU_IAError(
            f"Unexpected error: {error}",
            "UNEXPECTED_ERROR",
            {"original_type": type(error).__name__, **context}
        )


# Global error handler instance
error_handler = ErrorHandler()


# Decorator for easy retry
def with_retry(policy_name: str = "default", circuit_breaker: Optional[str] = None):
    """Decorator to add retry logic to a function."""
    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @wraps(func)
        async def async_wrapper(*args, **kwargs) -> T:
            return await error_handler.execute_with_retry(
                func, *args, policy_name=policy_name, circuit_breaker=circuit_breaker, **kwargs
            )

        @wraps(func)
        def sync_wrapper(*args, **kwargs) -> T:
            # For sync functions, we need to run in event loop
            try:
                loop = asyncio.get_event_loop()
            except RuntimeError:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
            return loop.run_until_complete(
                error_handler.execute_with_retry(
                    func, *args, policy_name=policy_name, circuit_breaker=circuit_breaker, **kwargs
                )
            )

        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        else:
            return sync_wrapper

    return decorator


# Context manager for error handling
@asynccontextmanager
async def error_context(operation: str, **context):
    """Context manager for structured error handling."""
    start_time = time.time()
    try:
        yield
        logger.debug(f"{operation} completed in {time.time() - start_time:.3f}s")
    except GPU_IAError:
        raise
    except Exception as e:
        gpu_error = error_handler.handle_error(e, {"operation": operation, **context})
        logger.error(f"{operation} failed: {gpu_error.message}", extra={"error": gpu_error.to_dict()})
        raise gpu_error


import sqlite3