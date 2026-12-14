"""
GPU_IA Logging Configuration
Structured logging with rotation and sensitive data redaction.
"""
import logging
import logging.handlers
import os
import re
from pathlib import Path
from typing import Dict, Any

from .config import config


class RedactingFormatter(logging.Formatter):
    """Formatter that redacts sensitive information from logs."""

    # Patterns for sensitive data (case-insensitive)
    SENSITIVE_PATTERNS = [
        (re.compile(r'(password|passwd|pwd)["\']?\s*[:=]\s*["\']?([^"\'\s]+)', re.IGNORECASE), r'\1=***REDACTED***'),
        (re.compile(r'(token|apikey|api[_\s]?key|secret)["\']?\s*[:=]\s*["\']?([^"\'\s]+)', re.IGNORECASE), r'\1=***REDACTED***'),
        (re.compile(r'(cookie|session)["\']?\s*[:=]\s*["\']?([^"\'\s]+)', re.IGNORECASE), r'\1=***REDACTED***'),
        (re.compile(r'authorization["\']?\s*[:=]\s*["\']?Bearer\s+([^"\'\s]+)', re.IGNORECASE), r'authorization=Bearer ***REDACTED***'),
        (re.compile(r'("email"|"body"|"content")\s*:\s*"([^"]{200,})"', re.IGNORECASE), r'\1: "[CONTENT REDACTED - >200 chars]"'),
    ]

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        # Redact sensitive data
        for pattern, replacement in self.SENSITIVE_PATTERNS:
            formatted = pattern.sub(replacement, formatted)
        return formatted


def setup_logging() -> None:
    """Configure structured logging for all subsystems."""
    log_cfg = config.logging
    log_dir = Path(config.paths['logs'])
    log_dir.mkdir(parents=True, exist_ok=True)

    # Root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, log_cfg.get('level', 'INFO')))

    # Clear existing handlers
    root_logger.handlers.clear()

    # Console handler
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_formatter = RedactingFormatter(
        '%(asctime)s | %(levelname)-8s | %(name)s | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    console_handler.setFormatter(console_formatter)
    root_logger.addHandler(console_handler)

    # File handler with rotation (system log)
    system_log = log_dir / "system.log"
    file_handler = logging.handlers.RotatingFileHandler(
        system_log,
        maxBytes=log_cfg.get('rotation', {}).get('max_size_mb', 10) * 1024 * 1024,
        backupCount=log_cfg.get('rotation', {}).get('max_files', 10),
        encoding='utf-8'
    )
    file_handler.setLevel(logging.DEBUG)
    file_formatter = RedactingFormatter(
        '%(asctime)s | %(levelname)-8s | %(name)s | %(funcName)s:%(lineno)d | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    file_handler.setFormatter(file_formatter)
    root_logger.addHandler(file_handler)

    # Error log (only errors)
    error_log = log_dir / "system_errors.log"
    error_handler = logging.handlers.RotatingFileHandler(
        error_log,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding='utf-8'
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(file_formatter)
    root_logger.addHandler(error_handler)

    # Subsystem loggers
    subsystems = log_cfg.get('subsystems', [])
    for subsystem in subsystems:
        logger = logging.getLogger(subsystem)
        logger.setLevel(logging.DEBUG)

        # Subsystem-specific log file
        sub_log = log_dir / f"{subsystem}.log"
        sub_handler = logging.handlers.RotatingFileHandler(
            sub_log,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding='utf-8'
        )
        sub_handler.setLevel(logging.DEBUG)
        sub_handler.setFormatter(file_formatter)
        logger.addHandler(sub_handler)
        logger.propagate = True  # Also goes to root handlers

    logging.info("Logging configured", extra={'subsystem': 'logging'})


def get_logger(name: str) -> logging.Logger:
    """Get logger for a subsystem."""
    return logging.getLogger(name)