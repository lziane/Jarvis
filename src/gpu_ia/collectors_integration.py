"""
GPU_IA Collectors Integration
Registers Gmail, Zimbra, and Calendar collectors with the scheduler.
"""
import asyncio
from typing import Dict, List, Optional

from .config import config
from .memory import memory_manager
from .scheduler import scheduler, SyncSource
from .collectors import (
    gmail_sync_handler,
    zimbra_sync_handler,
    calendar_sync_handler,
)
from .logging_config import get_logger

logger = get_logger("collectors.integration")


class CollectorsManager:
    """
    Manages collector integration with scheduler.
    Handles account discovery, handler registration, and sync coordination.
    """

    def __init__(self):
        self._initialized = False
        self._account_cache: Dict[SyncSource, List[Dict]] = {}

    async def initialize(self) -> bool:
        """Initialize collectors manager and register handlers."""
        if self._initialized:
            return True

        try:
            logger.info("CollectorsManager.initialize: Registering handlers")
            # Register sync handlers with scheduler
            scheduler.register_handler(SyncSource.GMAIL, gmail_sync_handler)
            scheduler.register_handler(SyncSource.ZIMBRA, zimbra_sync_handler)
            scheduler.register_handler(SyncSource.CALENDAR, calendar_sync_handler)

            logger.info("CollectorsManager.initialize: Loading and scheduling accounts")
            # Load accounts from database and schedule initial syncs
            await self._load_and_schedule_accounts()

            logger.info("CollectorsManager.initialize: Starting scheduler")
            # Start scheduler
            await scheduler.start()

            self._initialized = True
            logger.info("Collectors manager initialized")
            return True

        except Exception as e:
            logger.error(f"Failed to initialize collectors manager: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")
            return False

    async def _load_and_schedule_accounts(self):
        """Load accounts from database and schedule syncs."""
        logger.info("_load_and_schedule_accounts: START")
        try:
            with memory_manager._get_conn() as conn:
                # Get Gmail accounts
                gmail_accounts = conn.execute(
                    "SELECT id, email, auth_data FROM accounts WHERE type = 'gmail' AND sync_enabled = 1"
                ).fetchall()
                logger.info(f"_load_and_schedule_accounts: Found {len(gmail_accounts)} Gmail accounts")

                for acc in gmail_accounts:
                    logger.info(f"_load_and_schedule_accounts: Scheduling Gmail account_id={acc['id']}, email={acc['email']}")
                    self._schedule_account_sync(SyncSource.GMAIL, acc["id"], acc["email"])

                # Get Zimbra accounts
                zimbra_accounts = conn.execute(
                    "SELECT id, email, auth_data FROM accounts WHERE type = 'zimbra' AND sync_enabled = 1"
                ).fetchall()
                logger.info(f"_load_and_schedule_accounts: Found {len(zimbra_accounts)} Zimbra accounts")

                for acc in zimbra_accounts:
                    logger.info(f"_load_and_schedule_accounts: Scheduling Zimbra account_id={acc['id']}, email={acc['email']}")
                    self._schedule_account_sync(SyncSource.ZIMBRA, acc["id"], acc["email"])

                # Get Calendar accounts
                calendar_accounts = conn.execute(
                    "SELECT id, email, auth_data FROM accounts WHERE type = 'calendar' AND sync_enabled = 1"
                ).fetchall()
                logger.info(f"_load_and_schedule_accounts: Found {len(calendar_accounts)} Calendar accounts")

                for acc in calendar_accounts:
                    logger.info(f"_load_and_schedule_accounts: Scheduling Calendar account_id={acc['id']}, email={acc['email']}")
                    self._schedule_account_sync(SyncSource.CALENDAR, acc["id"], acc["email"])

        except Exception as e:
            logger.warning(f"Could not load accounts for scheduling: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")
        logger.info("_load_and_schedule_accounts: END")

    def _schedule_account_sync(self, source: SyncSource, account_id: int, account_email: str):
        """Schedule initial sync for an account."""
        # Schedule initial sync (will run as catchup if no checkpoint)
        asyncio.create_task(
            scheduler.schedule_sync(
                source=source,
                account_id=account_id,
                account_email=account_email,
                sync_type="initial",
                priority=5
            )
        )
        logger.info(f"Scheduled initial sync for {source.value}/{account_email}")

    async def add_account(
        self,
        source: SyncSource,
        email: str,
        display_name: str = "",
        auth_method: str = "cookie",
        auth_data: Optional[Dict] = None,
        server_url: str = ""  # For Zimbra
    ) -> int:
        """Add a new account and schedule its sync."""
        try:
            import json

            auth_json = json.dumps(auth_data) if auth_data else "{}"

            # Determine profile path
            profile_map = {
                SyncSource.GMAIL: "gmail_profile",
                SyncSource.ZIMBRA: "zimbra_profile",
                SyncSource.CALENDAR: "calendar_profile",
            }

            with memory_manager._get_conn() as conn:
                cursor = conn.execute(
                    """INSERT INTO accounts (type, email, display_name, auth_method, auth_data, profile_path, sync_enabled)
                       VALUES (?, ?, ?, ?, ?, ?, 1)""",
                    (
                        source.value,
                        email,
                        display_name or email,
                        auth_method,
                        auth_json,
                        f"data/browser_profiles/{profile_map.get(source, source.value)}"
                    )
                )
                account_id = cursor.lastrowid
                conn.commit()

            # Schedule initial sync
            self._schedule_account_sync(source, account_id, email)

            logger.info(f"Added {source.value} account: {email} (id={account_id})")
            return account_id

        except Exception as e:
            logger.error(f"Failed to add account: {e}")
            raise

    async def remove_account(self, source: SyncSource, account_id: int):
        """Remove an account and cancel its scheduled syncs."""
        try:
            with memory_manager._get_conn() as conn:
                conn.execute("UPDATE accounts SET sync_enabled = 0 WHERE id = ?", (account_id,))
                conn.commit()

            logger.info(f"Disabled {source.value} account id={account_id}")

        except Exception as e:
            logger.error(f"Failed to remove account: {e}")

    async def trigger_manual_sync(
        self,
        source: SyncSource,
        account_id: int,
        account_email: str,
        sync_type: str = "incremental"
    ) -> str:
        """Trigger a manual sync for an account."""
        return await scheduler.schedule_sync(
            source=source,
            account_id=account_id,
            account_email=account_email,
            sync_type=sync_type,
            priority=10
        )

    async def trigger_catchup_sync(self, source: SyncSource, account_id: int, account_email: str):
        """Trigger catchup sync after downtime."""
        return await scheduler.schedule_catchup(source, account_id, account_email)

    def get_scheduler_status(self) -> Dict:
        """Get scheduler status."""
        return scheduler.get_status()

    def get_recent_sync_results(self, limit: int = 50) -> List[Dict]:
        """Get recent sync results."""
        return scheduler.get_recent_results(limit)

    async def shutdown(self):
        """Shutdown collectors manager."""
        await scheduler.stop(graceful=True)
        self._initialized = False
        logger.info("Collectors manager shutdown")


# Global instance
collectors_manager = CollectorsManager()


async def initialize_collectors() -> bool:
    """Initialize collectors integration."""
    return await collectors_manager.initialize()


async def shutdown_collectors():
    """Shutdown collectors integration."""
    await collectors_manager.shutdown()