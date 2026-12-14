"""
GPU_IA Collectors Package
Gmail, Zimbra, and Calendar collectors with Playwright.
"""
from .base_collector import (
    BaseCollector,
    CollectorConfig,
    CollectedMessage,
    SyncCheckpoint,
)

from .gmail_collector import (
    GmailCollector,
    create_gmail_collector,
    gmail_sync_handler,
)

from .zimbra_collector import (
    ZimbraCollector,
    create_zimbra_collector,
    zimbra_sync_handler,
)

from .calendar_collector import (
    CalendarCollector,
    create_calendar_collector,
    calendar_sync_handler,
    CollectedEvent,
)

__all__ = [
    "BaseCollector",
    "CollectorConfig",
    "CollectedMessage",
    "SyncCheckpoint",
    "GmailCollector",
    "create_gmail_collector",
    "gmail_sync_handler",
    "ZimbraCollector",
    "create_zimbra_collector",
    "zimbra_sync_handler",
    "CalendarCollector",
    "create_calendar_collector",
    "calendar_sync_handler",
    "CollectedEvent",
]