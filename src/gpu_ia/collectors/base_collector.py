"""
GPU_IA Base Collector
Common functionality for Gmail, Zimbra, and Calendar collectors.
Per V1.2: Isolated persistent Chromium profiles, checkpoint/resume, session handling.
"""
import asyncio
import hashlib
import json
import logging
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from ..config import config
from ..memory import memory_manager
from ..logging_config import get_logger

logger = get_logger("collectors.base")


@dataclass
class CollectorConfig:
    """Configuration for a collector."""
    source: str  # 'gmail', 'zimbra', 'calendar'
    profile_name: str
    base_url: str
    login_url: str
    sync_schedule: Any  # Can be list (Gmail) or dict/cron string (Zimbra/Calendar)
    selectors: Dict[str, str]  # CSS/XPath selectors for elements
    timeout_ms: int = 30000
    headless: bool = False  # Default false for debugging MFA/CAPTCHA


@dataclass
class CollectedMessage:
    """A collected email message."""
    remote_id: str
    thread_id: Optional[str]
    folder: str
    subject: str
    sender: str
    recipients: List[str]
    cc: List[str]
    bcc: List[str]
    date: datetime
    body_text: str
    body_html: Optional[str] = None
    has_attachments: bool = False
    attachment_info: List[Dict[str, Any]] = field(default_factory=list)
    labels: List[str] = field(default_factory=list)
    raw_headers: Optional[Dict[str, str]] = None
    collected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class SyncCheckpoint:
    """Checkpoint for resume capability."""
    source: str
    account_id: int
    account_email: str
    last_sync_time: datetime
    last_message_id: Optional[str] = None
    last_folder: Optional[str] = None
    cursor: Optional[str] = None
    items_processed: int = 0
    folders_processed: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class BaseCollector(ABC):
    """
    Base collector with Playwright automation.

    Features per V1.2:
    - Persistent isolated Chromium profile
    - Single process per profile with exclusive lock
    - Checkpoint/resume with overlap window
    - Session expiry, MFA, CAPTCHA detection
    - Accessible selectors (role, label, text)
    - No credential storage in code
    """

    def __init__(self, collector_config: CollectorConfig):
        self.config = collector_config
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._lock = asyncio.Lock()
        self._profile_path: Optional[Path] = None
        self._is_authenticated = False
        self._account_id: Optional[int] = None
        self._account_email: Optional[str] = None

    @property
    def profile_path(self) -> Path:
        """Get the persistent profile path."""
        if self._profile_path is None:
            base = Path(config.paths['data']) / "browser_profiles" / self.config.profile_name
            base.mkdir(parents=True, exist_ok=True)
            self._profile_path = base
        return self._profile_path

    async def initialize(self, account_id: int, account_email: str) -> bool:
        """Initialize the collector with account info and launch browser."""
        self._account_id = account_id
        self._account_email = account_email

        async with self._lock:
            try:
                self._playwright = await async_playwright().start()

                # Launch persistent context with isolated profile
                self._browser = await self._playwright.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_path),
                    headless=self.config.headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--disable-dev-shm-usage",
                        "--no-sandbox",
                        "--disable-setuid-sandbox",
                        "--disable-web-security",
                        "--disable-features=IsolateOrigins,site-per-process",
                    ],
                    viewport={"width": 1280, "height": 720},
                    locale="fr-FR",
                    timezone_id=self.config.sync_schedule.get("timezone", "Europe/Paris") if isinstance(self.config.sync_schedule, dict) else "Europe/Paris",
                    # Accept downloads for attachments
                    accept_downloads=True,
                    # Record video for debugging (optional)
                    # record_video_dir=str(self.profile_path / "videos"),
                )

                self._context = self._browser
                self._page = self._context.pages[0] if self._context.pages else await self._context.new_page()

                # Set default timeouts
                self._page.set_default_timeout(self.config.timeout_ms)
                self._page.set_default_navigation_timeout(self.config.timeout_ms * 2)

                logger.info(f"{self.config.source} collector initialized with profile: {self.profile_path}")

                # Ensure account exists in database (use UPSERT to avoid deleting checkpoints)
                await memory_manager.execute(
                    """INSERT INTO accounts (id, type, email, profile_path, sync_enabled, updated_at)
                       VALUES (?, ?, ?, ?, 1, ?)
                       ON CONFLICT(id) DO UPDATE SET
                           type=excluded.type,
                           email=excluded.email,
                           profile_path=excluded.profile_path,
                           sync_enabled=excluded.sync_enabled,
                           updated_at=excluded.updated_at""",
                    (
                        self._account_id,
                        self.config.source,
                        self._account_email,
                        str(self.profile_path),
                        datetime.now(timezone.utc).isoformat()
                    )
                )
                return True

            except Exception as e:
                logger.error(f"Failed to initialize {self.config.source} collector: {e}")
                await self.cleanup()
                return False

    async def cleanup(self):
        """Clean up browser resources."""
        async with self._lock:
            try:
                if self._context:
                    await self._context.close()
                if self._playwright:
                    await self._playwright.stop()
            except Exception as e:
                logger.warning(f"Error during cleanup: {e}")
            finally:
                self._context = None
                self._browser = None
                self._playwright = None
                self._page = None

    async def navigate_to(self, url: str, wait_until: str = "domcontentloaded") -> bool:
        """Navigate to URL with error handling."""
        if not self._page:
            return False
        try:
            await self._page.goto(url, wait_until=wait_until, timeout=self.config.timeout_ms * 2)
            return True
        except Exception as e:
            logger.error(f"Navigation failed to {url}: {e}")
            return False

    async def wait_for_selector(
        self,
        selector: str,
        state: str = "visible",
        timeout: Optional[int] = None
    ) -> bool:
        """Wait for element with accessible selector."""
        if not self._page:
            return False
        try:
            await self._page.wait_for_selector(selector, state=state, timeout=timeout or self.config.timeout_ms)
            return True
        except Exception:
            return False

    async def click_element(self, selector: str, force: bool = False) -> bool:
        """Click element with accessible selector."""
        if not self._page:
            return False
        try:
            await self._page.click(selector, force=force, timeout=self.config.timeout_ms)
            return True
        except Exception as e:
            logger.warning(f"Click failed on {selector}: {e}")
            return False

    async def fill_input(self, selector: str, value: str, clear: bool = True) -> bool:
        """Fill input field."""
        if not self._page:
            return False
        try:
            if clear:
                await self._page.fill(selector, value)
            else:
                await self._page.type(selector, value)
            return True
        except Exception as e:
            logger.warning(f"Fill failed on {selector}: {e}")
            return False

    async def get_text(self, selector: str) -> Optional[str]:
        """Get text content of element."""
        if not self._page:
            return None
        try:
            element = await self._page.query_selector(selector)
            if element:
                return await element.inner_text()
        except Exception:
            pass
        return None

    async def get_attribute(self, selector: str, attribute: str) -> Optional[str]:
        """Get attribute of element."""
        if not self._page:
            return None
        try:
            element = await self._page.query_selector(selector)
            if element:
                return await element.get_attribute(attribute)
        except Exception:
            pass
        return None

    async def evaluate(self, script: str, *args) -> Any:
        """Evaluate JavaScript in page context."""
        if not self._page:
            return None
        try:
            return await self._page.evaluate(script, *args)
        except Exception as e:
            logger.warning(f"Evaluate failed: {e}")
            return None

    # ============================================================
    # Session & Authentication Management
    # ============================================================

    async def check_session_valid(self) -> bool:
        """Check if current session is still valid."""
        if not self._page:
            return False
        try:
            # Navigate to base URL and check for login indicators
            await self.navigate_to(self.config.base_url)
            await asyncio.sleep(2)

            # Check for common login/sign-in elements
            login_indicators = [
                "input[type='password']",
                "input[name='password']",
                "button:has-text('Sign in')",
                "button:has-text('Se connecter')",
                "button:has-text('Connexion')",
                "a:has-text('Sign in')",
                "[data-testid='login-button']",
            ]

            for indicator in login_indicators:
                if await self._page.query_selector(indicator):
                    logger.info(f"{self.config.source}: Session expired - login form detected")
                    return False

            # Check for MFA/CAPTCHA
            if await self.detect_mfa_or_captcha():
                return False

            self._is_authenticated = True
            return True

        except Exception as e:
            logger.error(f"Session check failed: {e}")
            return False

    async def detect_mfa_or_captcha(self) -> bool:
        """Detect MFA, CAPTCHA, or security challenges."""
        if not self._page:
            return False

        mfa_selectors = [
            # Google MFA
            "div[id*='totp']", "div[id*='mfa']", "div[id*='challenge']",
            "form[id*='challenge']", "[data-challenge-type]",
            # Generic MFA
            "input[name*='totp']", "input[name*='mfa']", "input[name*='code']",
            "button:has-text('Verify')", "button:has-text('Vérifier')",
            # CAPTCHA
            "iframe[src*='recaptcha']", "iframe[src*='hcaptcha']",
            "div[id*='captcha']", "div[class*='captcha']",
            "img[src*='captcha']",
            # Security challenge
            "div:has-text('unusual activity')", "div:has-text('activité inhabituelle')",
            "div:has-text('verify your identity')", "div:has-text('vérifier votre identité')",
        ]

        for selector in mfa_selectors:
            if await self._page.query_selector(selector):
                logger.warning(f"{self.config.source}: MFA/CAPTCHA detected: {selector}")
                return True
        return False

    async def wait_for_authentication(self, timeout: int = 300) -> bool:
        """Wait for user to complete authentication (MFA, CAPTCHA, etc.)."""
        logger.info(f"{self.config.source}: Waiting for authentication (timeout: {timeout}s)...")
        start = time.time()

        while time.time() - start < timeout:
            if await self.check_session_valid():
                logger.info(f"{self.config.source}: Authentication completed")
                return True

            if await self.detect_mfa_or_captcha():
                logger.info(f"{self.config.source}: MFA/CAPTCHA still present, waiting...")

            await asyncio.sleep(5)

        logger.error(f"{self.config.source}: Authentication timeout")
        return False

    # ============================================================
    # Checkpoint Management
    # ============================================================

    async def load_checkpoint(self) -> Optional[SyncCheckpoint]:
        """Load last checkpoint from database."""
        if not self._account_id or not self._account_email:
            return None

        try:
            checkpoint_data = await memory_manager.get_latest_checkpoint(
                self.config.source, self._account_email
            )
            if checkpoint_data:
                return SyncCheckpoint(
                    source=checkpoint_data["source"],
                    account_id=checkpoint_data["account_id"],
                    account_email=checkpoint_data["account_email"],
                    last_sync_time=datetime.fromisoformat(checkpoint_data["last_sync_time"]),
                    last_message_id=checkpoint_data.get("last_message_id"),
                    last_folder=checkpoint_data.get("last_folder"),
                    cursor=checkpoint_data.get("cursor"),
                    items_processed=checkpoint_data.get("items_processed", 0),
                    folders_processed=checkpoint_data.get("folders_processed", []),
                    metadata=checkpoint_data.get("metadata", {}),
                )
        except Exception as e:
            logger.warning(f"Failed to load checkpoint: {e}")
        return None

    async def save_checkpoint(self, checkpoint: SyncCheckpoint) -> bool:
        """Save checkpoint to database."""
        try:
            # Build cursor string with metadata
            cursor_data = {
                "cursor": checkpoint.cursor,
                "last_message_id": checkpoint.last_message_id,
                "last_folder": checkpoint.last_folder,
                "folders_processed": checkpoint.folders_processed,
                "metadata": checkpoint.metadata,
            }
            import json
            cursor_str = json.dumps(cursor_data)

            await memory_manager.save_checkpoint(
                source=checkpoint.source,
                account=checkpoint.account_email,  # Can be email or account_id
                cursor=cursor_str,
                status="in_progress",
                items_processed=checkpoint.items_processed,
            )
            return True
        except Exception as e:
            logger.error(f"Failed to save checkpoint: {e}")
            return False

    # ============================================================
    # Message Deduplication
    # ============================================================

    def compute_message_hash(self, message: CollectedMessage) -> str:
        """Compute stable hash for deduplication."""
        # Use account + remote_id for stable identity
        content = f"{self._account_email}:{message.remote_id}"
        return hashlib.sha256(content.encode()).hexdigest()[:32]

    def compute_content_hash(self, message: CollectedMessage) -> str:
        """Compute stable hash from message content (subject + sender + date + thread_id)."""
        # Use content that doesn't change across sessions
        date_str = message.date.isoformat() if message.date else ""
        thread_id = message.thread_id or ""
        content = f"{self._account_email}:{thread_id}:{message.subject}:{message.sender}:{date_str}"
        return hashlib.sha256(content.encode()).hexdigest()[:32]

    async def is_duplicate(self, message: CollectedMessage) -> bool:
        """Check if message already exists in database."""
        msg_hash = self.compute_message_hash(message)
        try:
            # Check in messages table
            existing = await memory_manager.get_by_id(
                "messages",
                {"account_id": self._account_id, "remote_id": message.remote_id}
            )
            return existing is not None
        except Exception:
            return False

    async def is_duplicate_by_content(self, message: CollectedMessage) -> bool:
        """Check if message already exists using content-based hash."""
        content_hash = self.compute_content_hash(message)
        try:
            # Check in messages table by content hash
            # We need to search for messages with matching content
            # For now, check by thread_id + subject + sender + date combination
            existing = await memory_manager.get_by_id(
                "messages",
                {"account_id": self._account_id, "remote_thread_id": message.thread_id}
            )
            if existing:
                # Verify it's the same message by comparing subject and sender
                if (existing.get("subject") == message.subject and
                    existing.get("from_email") == message.sender):
                    return True
            return False
        except Exception:
            return False

    # ============================================================
    # Message Storage
    # ============================================================

    async def store_message(self, message: CollectedMessage) -> Optional[int]:
        """Store collected message in database."""
        if not self._account_id:
            return None

        # Resolve folder to folder_id
        folder_id = None
        if message.folder:
            logger.debug(f"store_message: looking up folder account_id={self._account_id}, remote_id={message.folder}")
            folder_row = await memory_manager.get_by_id(
                "folders",
                {"account_id": self._account_id, "remote_id": message.folder}
            )
            if folder_row:
                folder_id = folder_row["id"]
                logger.debug(f"store_message: found folder_id={folder_id}")
            else:
                logger.warning(f"store_message: folder not found for remote_id={message.folder}")

        # Determine if this is a sent message (for is_sent flag)
        is_sent = 1 if message.folder in ["SENT", "OUTBOX"] else 0
        # Map sender to from_email/from_name
        from_email = message.sender
        from_name = ""
        if "<" in message.sender and ">" in message.sender:
            # Parse "Name <email@domain.com>"
            import re
            match = re.match(r'(.+?)\s*<(.+?)>', message.sender)
            if match:
                from_name = match.group(1).strip()
                from_email = match.group(2).strip()

        try:
            msg_hash = self.compute_message_hash(message)

            # Check if already exists
            existing = await memory_manager.get_by_id(
                "messages",
                {"account_id": self._account_id, "remote_id": message.remote_id}
            )

            now_utc = datetime.now(timezone.utc).isoformat()

            if existing:
                # Update existing
                message_id = existing["id"]
                await memory_manager.execute(
                    """UPDATE messages SET
                       subject=?, from_email=?, from_name=?, to_emails=?, cc_emails=?, bcc_emails=?,
                       sent_at=?, received_at=?, body_text=?, body_html=?,
                       raw_source=?, is_sent=?, updated_at=?
                       WHERE id=?""",
                    (
                        message.subject,
                        from_email,
                        from_name,
                        json.dumps(message.recipients),
                        json.dumps(message.cc),
                        json.dumps(message.bcc),
                        message.date.isoformat() if is_sent else None,  # sent_at
                        message.date.isoformat() if not is_sent else None,  # received_at
                        message.body_text,
                        message.body_html,
                        json.dumps(message.raw_headers) if message.raw_headers else None,
                        is_sent,
                        now_utc,
                        message_id
                    )
                )
                # Update folder association
                if folder_id:
                    await memory_manager.execute(
                        """INSERT OR IGNORE INTO message_folders (message_id, folder_id) VALUES (?, ?)""",
                        (message_id, folder_id)
                    )
                logger.debug(f"Updated message: {message.remote_id}")
            else:
                # Insert new message (without folder - uses junction table)
                logger.info(f"store_message: account_id={self._account_id}, remote_id={message.remote_id}, folder_id={folder_id}")
                # Use remote_thread_id for Gmail/Zimbra thread ID, thread_id is FK to threads table
                remote_thread_id = message.thread_id if message.thread_id else None
                message_id = await memory_manager.execute(
                    """INSERT INTO messages
                       (account_id, remote_id, thread_id, remote_thread_id, subject, from_email, from_name,
                        to_emails, cc_emails, bcc_emails, sent_at, received_at,
                        body_text, body_html, raw_source,
                        is_sent, first_seen_local_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        self._account_id,
                        message.remote_id,
                        None,  # thread_id - FK to threads table, not set here
                        remote_thread_id,  # remote_thread_id - Gmail/Zimbra thread ID
                        message.subject,
                        from_email,
                        from_name,
                        json.dumps(message.recipients),
                        json.dumps(message.cc),
                        json.dumps(message.bcc),
                        message.date.isoformat() if is_sent else None,  # sent_at
                        message.date.isoformat() if not is_sent else None,  # received_at
                        message.body_text,
                        message.body_html,
                        json.dumps(message.raw_headers) if message.raw_headers else None,
                        is_sent,
                        now_utc
                    )
                )
                # Associate with folder via junction table
                if folder_id:
                    await memory_manager.execute(
                        """INSERT INTO message_folders (message_id, folder_id) VALUES (?, ?)""",
                        (message_id, folder_id)
                    )
                logger.debug(f"Stored new message: {message.remote_id}")

            # Create/update thread entry
            if message.thread_id:
                try:
                    # Check if thread exists
                    existing_thread = await memory_manager.get_by_id(
                        "threads",
                        {"account_id": self._account_id, "remote_thread_id": message.thread_id}
                    )
                    now_utc = datetime.now(timezone.utc).isoformat()
                    if existing_thread:
                        # Update thread
                        await memory_manager.execute(
                            """UPDATE threads SET
                               subject=?, last_message_date=?, message_count=message_count+1, updated_at=?
                               WHERE id=?""",
                            (message.subject, now_utc, now_utc, existing_thread["id"])
                        )
                        thread_db_id = existing_thread["id"]
                    else:
                        # Insert new thread
                        thread_db_id = await memory_manager.execute(
                            """INSERT INTO threads
                               (account_id, remote_thread_id, subject, participant_emails, message_count, first_message_date, last_message_date)
                               VALUES (?, ?, ?, ?, 1, ?, ?)""",
                            (
                                self._account_id,
                                message.thread_id,
                                message.subject,
                                json.dumps([message.sender] + message.recipients),
                                message.date.isoformat() if message.date else now_utc,
                                message.date.isoformat() if message.date else now_utc
                            )
                        )
                    # Update message with thread_id FK
                    await memory_manager.execute(
                        """UPDATE messages SET thread_id=? WHERE id=?""",
                        (thread_db_id, message_id)
                    )
                except Exception as e:
                    logger.warning(f"Failed to create/update thread for message {message.remote_id}: {e}")

            # Store attachments if any
            if message.attachment_info:
                await self.store_attachments(message_id, message.attachment_info)

            # Index in FTS
            await self.index_message(message_id, message)

            return message_id

        except Exception as e:
            logger.error(f"Failed to store message {message.remote_id}: {e}")
            return None

    async def store_attachments(self, message_id: int, attachments: List[Dict[str, Any]]):
        """Store attachment metadata."""
        for att in attachments:
            try:
                await memory_manager.execute(
                    """INSERT OR REPLACE INTO attachments
                       (message_id, filename, content_type, size_bytes, sha256,
                        storage_path, is_inline, extracted_text, extraction_status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        message_id,
                        att.get("filename", ""),
                        att.get("content_type", ""),
                        att.get("size_bytes", 0),
                        att.get("sha256", ""),
                        att.get("storage_path", ""),
                        1 if att.get("is_inline", False) else 0,
                        att.get("extracted_text", ""),
                        att.get("extraction_status", "pending"),
                    )
                )
            except Exception as e:
                logger.warning(f"Failed to store attachment: {e}")

    async def index_message(self, message_id: int, message: CollectedMessage):
        """Index message in FTS5."""
        try:
            await memory_manager.execute(
                """INSERT INTO messages_fts (rowid, subject, body_text, sender, recipients)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    message_id,
                    message.subject,
                    message.body_text,
                    message.sender,
                    " ".join(message.recipients)
                )
            )
        except Exception as e:
            logger.debug(f"FTS index (may already exist): {e}")

    # ============================================================
    # Abstract Methods (to be implemented by subclasses)
    # ============================================================

    @abstractmethod
    async def authenticate(self) -> bool:
        """Perform authentication flow."""
        pass

    @abstractmethod
    async def list_folders(self) -> List[Dict[str, Any]]:
        """List all folders/labels to sync."""
        pass

    @abstractmethod
    async def collect_messages(
        self,
        folder: str,
        since: Optional[datetime] = None,
        limit: Optional[int] = None
    ) -> List[CollectedMessage]:
        """Collect messages from a folder."""
        pass

    @abstractmethod
    async def collect_message_details(self, message_id: str) -> Optional[CollectedMessage]:
        """Collect full details of a single message."""
        pass

    # ============================================================
    # Main Sync Flow
    # ============================================================

    async def sync(
        self,
        sync_type: str = "incremental",
        folders: Optional[List[str]] = None,
        limit_per_folder: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Main sync method with checkpoint/resume support.

        Per V1.2:
        - Compare with checkpoints and local DB
        - Deduplicate by account + stable message ID
        - Overlap window for safety
        - Validate checkpoint only after durable persistence
        """
        if not self._account_id or not self._account_email:
            return {"status": "failed", "error": "Not initialized with account"}

        # Load checkpoint
        checkpoint = await self.load_checkpoint()

        # For initial sync, ignore existing checkpoint and start fresh
        if sync_type == "initial":
            checkpoint = None
            since = None  # Get all
            logger.info(f"{self.config.source}: Initial sync for {self._account_email}")
        elif not checkpoint:
            since = None
            logger.info(f"{self.config.source}: No checkpoint found, full sync for {self._account_email}")
        elif sync_type == "catchup":
            since = checkpoint.last_sync_time - timedelta(days=1)  # 1 day overlap
            logger.info(f"{self.config.source}: Catchup sync since {since}")
        else:  # incremental
            since = checkpoint.last_sync_time - timedelta(hours=1)  # 1 hour overlap
            logger.info(f"{self.config.source}: Incremental sync since {since}")

        # Get folders to sync
        all_folders = await self.list_folders()
        if folders:
            # Match against both name and remote_id for flexibility
            all_folders = [f for f in all_folders if f["name"] in folders or f.get("remote_id") in folders]

        # Create/update folder entries in database - use UPSERT to preserve folder_id (FK)
        for folder_info in all_folders:
            await memory_manager.execute(
                """INSERT INTO folders
                   (account_id, remote_id, name, type, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(account_id, remote_id) DO UPDATE SET
                       name=excluded.name,
                       type=excluded.type,
                       updated_at=excluded.updated_at""",
                (
                    self._account_id,
                    folder_info.get("remote_id", folder_info["name"]),
                    folder_info["name"],
                    folder_info.get("type", "label"),
                    datetime.now(timezone.utc).isoformat()
                )
            )

        # Skip already processed folders (from checkpoint) - ONLY for incremental/catchup, not initial
        if checkpoint and checkpoint.folders_processed and sync_type != "initial":
            # Match against both name and remote_id
            processed_set = set(checkpoint.folders_processed)
            all_folders = [f for f in all_folders if f["name"] not in processed_set and f.get("remote_id") not in processed_set]
            logger.info(f"{self.config.source}: Skipping {len(checkpoint.folders_processed)} already processed folders for {sync_type} sync")
        elif sync_type == "initial":
            logger.info(f"{self.config.source}: Initial sync - processing all {len(all_folders)} folders")

        stats = {
            "status": "success",
            "items_new": 0,
            "items_updated": 0,
            "items_errors": 0,
            "folders_processed": [],
            "cursor_after": None,
        }

        # Process each folder
        for folder_info in all_folders:
            folder_name = folder_info["name"]
            folder_remote_id = folder_info.get("remote_id", folder_name)

            # Check for shutdown
            if not self._page:
                stats["status"] = "interrupted"
                break

            try:
                messages = await self.collect_messages(
                    folder_remote_id,  # Pass remote_id for folder lookup in store_message
                    since=since,
                    limit=limit_per_folder
                )

                # Process messages
                for msg in messages:
                    msg.folder = folder_remote_id  # Use remote_id for folder lookup
                    msg_id = await self.store_message(msg)
                    if msg_id:
                        stats["items_new"] += 1
                    else:
                        stats["items_updated"] += 1

                stats["folders_processed"].append(folder_name)

                # Save checkpoint after each folder
                checkpoint = SyncCheckpoint(
                    source=self.config.source,
                    account_id=self._account_id,
                    account_email=self._account_email,
                    last_sync_time=datetime.now(timezone.utc),
                    last_folder=folder_name,
                    items_processed=checkpoint.items_processed + len(messages) if checkpoint else len(messages),
                    folders_processed=(checkpoint.folders_processed if checkpoint else []) + [folder_name],
                )
                await self.save_checkpoint(checkpoint)

            except Exception as e:
                logger.error(f"Error syncing folder {folder_name}: {e}")
                stats["items_errors"] += 1

        # Final checkpoint
        if checkpoint:
            checkpoint.last_sync_time = datetime.now(timezone.utc)
            await self.save_checkpoint(checkpoint)
            stats["cursor_after"] = checkpoint.cursor

        logger.info(f"{self.config.source} sync completed: {stats}")
        return stats