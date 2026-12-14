"""
GPU_IA Exception Hierarchy
Centralized error handling with structured exceptions.
"""
from typing import Any, Dict, Optional


class GPU_IAError(Exception):
    """Base exception for all GPU_IA errors."""

    def __init__(self, message: str, code: str = "GPU_IA_ERROR", details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error": self.code,
            "message": self.message,
            "details": self.details
        }


# Configuration Errors
class ConfigError(GPU_IAError):
    """Configuration loading or validation error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "CONFIG_ERROR", details)


class ConfigValidationError(ConfigError):
    """Configuration validation failed."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


# Inference Errors
class InferenceError(GPU_IAError):
    """Inference engine error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "INFERENCE_ERROR", details)


class ModelNotFoundError(InferenceError):
    """Model file not found."""
    def __init__(self, model_path: str):
        super().__init__(f"Model not found: {model_path}", {"model_path": model_path})


class ModelLoadError(InferenceError):
    """Failed to load model."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


class InferenceServerError(InferenceError):
    """Inference server communication error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


class InferenceTimeoutError(InferenceError):
    """Inference request timeout."""
    def __init__(self, timeout: float):
        super().__init__(f"Inference timeout after {timeout}s", {"timeout": timeout})


# Router Errors
class RouterError(GPU_IAError):
    """Router/mode switching error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "ROUTER_ERROR", details)


class InvalidModeError(RouterError):
    """Requested mode does not exist."""
    def __init__(self, mode: str, available: list):
        super().__init__(
            f"Invalid mode: {mode}. Available: {available}",
            {"mode": mode, "available": available}
        )


class PermissionDeniedError(RouterError):
    """Current mode lacks required permission."""
    def __init__(self, permission: str, mode: str):
        super().__init__(
            f"Permission denied: {permission} not available in mode {mode}",
            {"permission": permission, "mode": mode}
        )


# Memory Errors
class MemoryError(GPU_IAError):
    """Memory/storage error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "MEMORY_ERROR", details)


class DatabaseError(MemoryError):
    """Database operation error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


class DatabaseIntegrityError(DatabaseError):
    """Database integrity check failed."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


class MigrationError(DatabaseError):
    """Schema migration error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


# Scheduler Errors
class SchedulerError(GPU_IAError):
    """Scheduler error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "SCHEDULER_ERROR", details)


class SyncLockError(SchedulerError):
    """Could not acquire synchronization lock."""
    def __init__(self, source: str, account: str):
        super().__init__(
            f"Sync lock already held for {source}/{account}",
            {"source": source, "account": account}
        )


class CircuitBreakerOpenError(SchedulerError):
    """Circuit breaker is open, sync blocked."""
    def __init__(self, source: str, account: str, failures: int):
        super().__init__(
            f"Circuit breaker open for {source}/{account} after {failures} failures",
            {"source": source, "account": account, "failures": failures}
        )


# Collector Errors (Gmail, Zimbra, Calendar)
class CollectorError(GPU_IAError):
    """Base collector error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "COLLECTOR_ERROR", details)


class AuthenticationError(CollectorError):
    """Authentication failed."""
    def __init__(self, service: str, message: str = ""):
        super().__init__(
            f"Authentication failed for {service}: {message}",
            {"service": service}
        )


class SessionExpiredError(CollectorError):
    """Session expired, re-authentication needed."""
    def __init__(self, service: str):
        super().__init__(
            f"Session expired for {service}",
            {"service": service}
        )


class MFARequiredError(CollectorError):
    """Multi-factor authentication required."""
    def __init__(self, service: str):
        super().__init__(
            f"MFA required for {service}",
            {"service": service}
        )


class CaptchaError(CollectorError):
    """CAPTCHA challenge detected."""
    def __init__(self, service: str):
        super().__init__(
            f"CAPTCHA detected for {service}",
            {"service": service}
        )


class UIChangeError(CollectorError):
    """Web UI changed, selectors may be invalid."""
    def __init__(self, service: str, details: Optional[Dict] = None):
        super().__init__(
            f"UI change detected for {service}",
            {"service": service, **(details or {})}
        )


class NetworkError(CollectorError):
    """Network communication error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


# Attachment Errors
class AttachmentError(GPU_IAError):
    """Attachment processing error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "ATTACHMENT_ERROR", details)


class QuarantineError(AttachmentError):
    """File quarantined due to security risk."""
    def __init__(self, reason: str, file_path: str, sha256: str):
        super().__init__(
            f"File quarantined: {reason}",
            {"reason": reason, "file_path": file_path, "sha256": sha256}
        )


class ExtractionError(AttachmentError):
    """Content extraction failed."""
    def __init__(self, message: str, file_path: str, details: Optional[Dict] = None):
        super().__init__(message, {"file_path": file_path, **(details or {})})


class FileTooLargeError(AttachmentError):
    """File exceeds size limit."""
    def __init__(self, file_path: str, size: int, limit: int):
        super().__init__(
            f"File too large: {size} bytes (limit: {limit})",
            {"file_path": file_path, "size": size, "limit": limit}
        )


# Classification Errors
class ClassificationError(GPU_IAError):
    """Message classification error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "CLASSIFICATION_ERROR", details)


class LowConfidenceError(ClassificationError):
    """Classification confidence below threshold."""
    def __init__(self, confidence: float, threshold: float):
        super().__init__(
            f"Low confidence: {confidence} < {threshold}",
            {"confidence": confidence, "threshold": threshold}
        )


# Backup Errors
class BackupError(GPU_IAError):
    """Backup/restore error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "BACKUP_ERROR", details)


class BackupVerificationError(BackupError):
    """Backup verification failed."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


class RestoreError(BackupError):
    """Restore operation failed."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, details)


# Security Errors
class SecurityError(GPU_IAError):
    """Security violation."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "SECURITY_ERROR", details)


class InjectionAttemptError(SecurityError):
    """Possible prompt injection detected."""
    def __init__(self, content: str, indicator: str):
        super().__init__(
            f"Possible injection attempt: {indicator}",
            {"indicator": indicator, "content_preview": content[:200]}
        )


class UnauthorizedActionError(SecurityError):
    """Unauthorized sensitive action attempted."""
    def __init__(self, action: str, reason: str):
        super().__init__(
            f"Unauthorized action: {action} - {reason}",
            {"action": action, "reason": reason}
        )


# State Machine Errors
class StateMachineError(GPU_IAError):
    """State machine transition error."""
    def __init__(self, message: str, details: Optional[Dict] = None):
        super().__init__(message, "STATE_MACHINE_ERROR", details)


class InvalidTransitionError(StateMachineError):
    """Invalid state transition attempted."""
    def __init__(self, from_state: str, to_state: str, valid_transitions: list):
        super().__init__(
            f"Invalid transition: {from_state} -> {to_state}. Valid: {valid_transitions}",
            {"from_state": from_state, "to_state": to_state, "valid_transitions": valid_transitions}
        )


class ActionExpiredError(StateMachineError):
    """Action approval expired."""
    def __init__(self, action_id: str):
        super().__init__(
            f"Action approval expired: {action_id}",
            {"action_id": action_id}
        )


class ActionMismatchError(StateMachineError):
    """Action content changed after approval."""
    def __init__(self, action_id: str, field: str):
        super().__init__(
            f"Action content mismatch: {field} changed after approval",
            {"action_id": action_id, "field": field}
        )