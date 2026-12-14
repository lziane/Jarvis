"""
GPU_IA Zimbra Collector
Playwright-based Zimbra collection with persistent profile.
Per V1.2: Isolated profile, 30min sync (6am-11pm), checkpoint/resume, session handling.
"""
import asyncio
import re
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from playwright.async_api import Page

from .base_collector import BaseCollector, CollectorConfig, CollectedMessage, SyncCheckpoint
from ..config import config
from ..memory import memory_manager
from ..logging_config import get_logger

logger = get_logger("collectors.zimbra")


class ZimbraCollector(BaseCollector):
    """Zimbra collector using Playwright with persistent profile."""

    def __init__(self):
        # Zimbra-specific configuration
        zimbra_config = CollectorConfig(
            source="zimbra",
            profile_name="zimbra_profile",
            base_url="",  # Will be set from account config
            login_url="",  # Will be set from account config
            sync_schedule=config.scheduler.get("sync_schedule", {}).get("zimbra", "*/30 06-23 * * *"),
            selectors={
                # Login
                "username_input": "input[name='username'], input[id='username'], input[autocomplete='username']",
                "password_input": "input[name='password'], input[id='password'], input[autocomplete='current-password']",
                "login_button": "button[type='submit'], input[type='submit'], button:has-text('Sign In'), button:has-text('Se connecter')",
                "remember_me": "input[name='remember'], input[id='remember']",

                # Main UI (Zimbra Classic/Modern)
                "app_root": "#skin_container, #zm-app, .ZmApp",
                "mail_tab": "td[id*='MAIL'], a[title*='Mail'], div[role='tab']:has-text('Mail')",
                "folder_tree": "#foldersTree, .ZmFolderTree, [role='tree']",
                "folder_item": ".TreeItem, [role='treeitem'], .FolderName",

                # Message list
                "message_table": "#zv__TV-main, .MsgListTable, table[role='grid']",
                "message_row": "tr[id^='zli__'], tr[role='row'], .MsgRow",
                "message_id_attr": "id",

                # Message detail
                "subject": "#zti__main__subject, .SubjectField, h1[id*='subject']",
                "from_field": "#zti__main__from, .FromField, span[email]",
                "to_field": "#zti__main__to, .ToField",
                "cc_field": "#zti__main__cc, .CcField",
                "date_field": "#zti__main__date, .DateField, .ZmMsgDate",
                "body_frame": "#ifr, iframe[id*='ifr'], .msg-body",
                "body": "body, #msgBody, .msg-body-content",

                # Attachments
                "attachment_list": ".AttachList, #attList, .attachment-item",
                "attachment_item": ".attach-item, .attachment-link",
                "attachment_name": ".attach-name, .filename",
                "download_link": "a[href*='download'], a[href*='get']",

                # Pagination
                "next_page": "button[title*='Next'], button[title*='Suivant'], .NextPage",
                "prev_page": "button[title*='Previous'], button[title*='Précédent'], .PrevPage",
                "page_info": ".PageInfo, .paging-info",

                # Search
                "search_box": "#searchField, input[name='search'], .SearchField",
                "search_button": "button[title*='Search'], button:has-text('Search')",
            },
            timeout_ms=45000,
            headless=config.scheduler.get("headless", False),
        )
        super().__init__(zimbra_config)

        # Zimbra-specific state
        self._server_url = ""
        self._current_folder = "Inbox"
        self._is_modern_ui = False

    async def initialize(self, account_id: int, account_email: str, server_url: str = "") -> bool:
        """Initialize with account info and Zimbra server URL."""
        # Store server URL
        if server_url:
            self._server_url = server_url
            self.config.base_url = server_url
            self.config.login_url = f"{server_url}/"
        else:
            # Try to get from account config in database
            try:
                account = await memory_manager.get_by_id(
                    "accounts",
                    {"id": account_id, "email": account_email}
                )
                if account and account.get("auth_data"):
                    auth_data = account["auth_data"]
                    if isinstance(auth_data, str):
                        import json
                        auth_data = json.loads(auth_data)
                    self._server_url = auth_data.get("server_url", "")
                    if self._server_url:
                        self.config.base_url = self._server_url
                        self.config.login_url = f"{self._server_url}/"
            except Exception:
                pass

        if not self._server_url:
            logger.error("Zimbra: No server URL configured")
            return False

        return await super().initialize(account_id, account_email)

    async def authenticate(self) -> bool:
        """Authenticate with Zimbra using persistent profile."""
        logger.info(f"Zimbra: Checking authentication for {self._server_url}...")

        # First check if session is already valid
        if await self.check_session_valid():
            logger.info("Zimbra: Session already valid")
            return True

        # Navigate to login
        logger.info("Zimbra: Navigating to login...")
        if not await self.navigate_to(self.config.login_url):
            return False

        await asyncio.sleep(2)

        # Detect UI version (Classic vs Modern)
        await self._detect_ui_version()

        # Check if already logged in (session restored from profile)
        if await self.check_session_valid():
            logger.info("Zimbra: Session restored from profile")
            return True

        # Wait for manual authentication (user handles MFA/CAPTCHA)
        logger.info("Zimbra: Waiting for authentication (check browser window)...")
        if not await self.wait_for_authentication(timeout=300):
            return False

        # Verify we're in Zimbra mail
        await self.navigate_to(self._server_url)
        await asyncio.sleep(3)

        if await self.check_session_valid():
            logger.info("Zimbra: Authentication successful")
            return True

        return False

    async def _detect_ui_version(self):
        """Detect Zimbra UI version (Classic vs Modern)."""
        try:
            # Check for Modern UI indicators
            modern_indicators = [
                "zm-app",
                "[data-test-id='app-root']",
                ".ModernApp",
            ]

            for indicator in modern_indicators:
                if await self._page.query_selector(indicator):
                    self._is_modern_ui = True
                    logger.info("Zimbra: Detected Modern UI")
                    return

            logger.info("Zimbra: Detected Classic UI")

        except Exception:
            pass

    async def check_session_valid(self) -> bool:
        """Check if Zimbra session is valid."""
        if not self._page:
            return False

        try:
            await self.navigate_to(self._server_url)
            await asyncio.sleep(2)

            # Check for login form
            login_indicators = [
                "input[name='username']",
                "input[name='password']",
                "button:has-text('Sign In')",
                "button:has-text('Se connecter')",
                "#login_form",
                ".LoginScreen",
            ]

            for indicator in login_indicators:
                if await self._page.query_selector(indicator):
                    return False

            # Check for MFA/CAPTCHA
            if await self.detect_mfa_or_captcha():
                return False

            # Check for mail app loaded
            mail_indicators = [
                "#skin_container",
                "#zm-app",
                "[role='application']",
                "td[id*='MAIL']",
            ]

            for indicator in mail_indicators:
                if await self._page.query_selector(indicator):
                    self._is_authenticated = True
                    return True

            return False

        except Exception as e:
            logger.error(f"Zimbra session check failed: {e}")
            return False

    async def list_folders(self) -> List[Dict[str, Any]]:
        """List Zimbra folders to sync."""
        folders = []

        try:
            await self.navigate_to(self._server_url)
            await asyncio.sleep(2)

            # Click Mail tab if not already active
            mail_tab = await self._page.query_selector("td[id*='MAIL'], a[title*='Mail']")
            if mail_tab:
                await mail_tab.click()
                await asyncio.sleep(1)

            # Get folders from tree
            folder_elements = await self._page.query_selector_all(
                "#foldersTree .TreeItem, .ZmFolderTree [role='treeitem'], .FolderName"
            )

            for elem in folder_elements:
                try:
                    name = await elem.get_attribute("title") or await elem.inner_text()
                    name = name.strip()
                    folder_id = await elem.get_attribute("id") or name

                    if name:
                        # Skip system folders we don't want
                        skip = ["Junk", "Spam", "Trash", "Corbeille", "Drafts", "Brouillons", "Virus"]
                        if not any(s.lower() == name.lower() for s in skip):
                            folders.append({
                                "name": name,
                                "remote_id": folder_id,
                                "type": "user" if "user" in folder_id.lower() else "system"
                            })
                except Exception:
                    continue

            # Default folders if detection fails
            if not folders:
                folders = [
                    {"name": "Inbox", "remote_id": "1", "type": "system"},
                    {"name": "Sent", "remote_id": "5", "type": "system"},
                    {"name": "Drafts", "remote_id": "6", "type": "system"},
                ]

            logger.info(f"Zimbra: Found {len(folders)} folders to sync")
            return folders

        except Exception as e:
            logger.error(f"Zimbra: Failed to list folders: {e}")
            return [
                {"name": "Inbox", "remote_id": "1", "type": "system"},
                {"name": "Sent", "remote_id": "5", "type": "system"},
            ]

    async def open_folder(self, folder_name: str, folder_id: str = "") -> bool:
        """Open a specific Zimbra folder."""
        try:
            # In Zimbra, folders are clicked in the tree
            # Try to find and click the folder
            selectors = [
                f"#foldersTree .TreeItem[title='{folder_name}']",
                f".ZmFolderTree [role='treeitem'][title='{folder_name}']",
                f".FolderName:has-text('{folder_name}')",
            ]

            if folder_id:
                selectors.insert(0, f"#foldersTree .TreeItem[id*='{folder_id}']")

            for selector in selectors:
                elem = await self._page.query_selector(selector)
                if elem:
                    await elem.click()
                    await asyncio.sleep(1)
                    self._current_folder = folder_name
                    return True

            # Fallback: use search or direct URL if available
            # Zimbra classic uses URLs like ?app=mail&folder=Inbox
            search_url = f"{self._server_url}/?app=mail&folder={folder_name}"
            return await self.navigate_to(search_url)

        except Exception as e:
            logger.error(f"Zimbra: Failed to open folder {folder_name}: {e}")
            return False

    async def collect_messages(
        self,
        folder: str,
        since: Optional[datetime] = None,
        limit: Optional[int] = None
    ) -> List[CollectedMessage]:
        """Collect messages from a Zimbra folder."""
        messages = []

        try:
            # Get folder info
            folders = await self.list_folders()
            folder_info = next((f for f in folders if f["name"] == folder), None)
            folder_id = folder_info["remote_id"] if folder_info else ""

            # Open folder
            if not await self.open_folder(folder, folder_id):
                return messages

            await asyncio.sleep(2)

            self._current_folder = folder
            collected = 0
            max_messages = limit or 500

            while collected < max_messages:
                # Get message rows
                rows = await self._page.query_selector_all(
                    "tr[id^='zli__'], tr[role='row'], .MsgRow"
                )

                if not rows:
                    logger.info(f"Zimbra: No messages found in {folder}")
                    break

                for row in rows:
                    if collected >= max_messages:
                        break

                    try:
                        # Extract message ID from row ID
                        row_id = await row.get_attribute("id")
                        msg_id = row_id.replace("zli__", "").replace("zli_", "") if row_id else ""

                        if not msg_id:
                            continue

                        # Check if already collected
                        if await self.is_duplicate(CollectedMessage(
                            remote_id=msg_id,
                            thread_id=None,
                            folder=folder,
                            subject="",
                            sender="",
                            recipients=[],
                            cc=[],
                            bcc=[],
                            date=datetime.now(timezone.utc),
                            body_text="",
                            has_attachments=False
                        )):
                            collected += 1
                            continue

                        # Click to open message (double-click or click)
                        await row.dblclick()
                        await asyncio.sleep(1.5)

                        # Collect full message details
                        msg = await self.collect_message_details(msg_id)
                        if msg:
                            msg.folder = folder
                            messages.append(msg)
                            collected += 1

                        # Close message view (back to list)
                        # Zimbra: press Escape or click back
                        await self._page.keyboard.press("Escape")
                        await asyncio.sleep(0.5)

                    except Exception as e:
                        logger.warning(f"Zimbra: Error collecting message: {e}")
                        try:
                            await self._page.keyboard.press("Escape")
                        except Exception:
                            pass
                        continue

                # Pagination - try next page
                next_btn = await self._page.query_selector(
                    "button[title*='Next'], button[title*='Suivant'], .NextPage"
                )
                if next_btn and collected < max_messages:
                    try:
                        await next_btn.click()
                        await asyncio.sleep(2)
                    except Exception:
                        break
                else:
                    break

            logger.info(f"Zimbra: Collected {len(messages)} messages from {folder}")
            return messages

        except Exception as e:
            logger.error(f"Zimbra: Failed to collect messages from {folder}: {e}")
            return messages

    async def collect_message_details(self, message_id: str) -> Optional[CollectedMessage]:
        """Collect full details of a Zimbra message."""
        try:
            await asyncio.sleep(1)

            # Subject
            subject_elem = await self._page.query_selector("#zti__main__subject, .SubjectField, h1[id*='subject']")
            subject = await subject_elem.inner_text() if subject_elem else ""

            # Sender (From)
            from_elem = await self._page.query_selector("#zti__main__from, .FromField, span[email]")
            sender = await from_elem.get_attribute("email") if from_elem else ""
            if not sender and from_elem:
                sender = await from_elem.inner_text()

            # Recipients (To)
            to_elem = await self._page.query_selector("#zti__main__to, .ToField")
            recipients = []
            if to_elem:
                to_text = await to_elem.inner_text()
                # Parse comma-separated emails
                for addr in to_text.split(","):
                    addr = addr.strip()
                    if addr:
                        recipients.append(addr)

            # CC
            cc_elem = await self._page.query_selector("#zti__main__cc, .CcField")
            cc = []
            if cc_elem:
                cc_text = await cc_elem.inner_text()
                for addr in cc_text.split(","):
                    addr = addr.strip()
                    if addr:
                        cc.append(addr)

            # Date
            date_elem = await self._page.query_selector("#zti__main__date, .DateField, .ZmMsgDate")
            date_str = await date_elem.inner_text() if date_elem else ""
            date = self._parse_zimbra_date(date_str)

            # Body - Zimbra often uses iframe
            body_text = ""
            body_html = ""

            try:
                # Try to find iframe
                iframe = await self._page.query_selector("#ifr, iframe[id*='ifr']")
                if iframe:
                    # Get iframe content
                    frame = await iframe.content_frame()
                    if frame:
                        body_elem = await frame.query_selector("body, #msgBody, .msg-body-content")
                        if body_elem:
                            body_html = await body_elem.inner_html()
                            body_text = await body_elem.inner_text()
                else:
                    # Direct body
                    body_elem = await self._page.query_selector("body, #msgBody, .msg-body-content")
                    if body_elem:
                        body_html = await body_elem.inner_html()
                        body_text = await body_elem.inner_text()
            except Exception:
                pass

            body_text = re.sub(r'\s+', ' ', body_text).strip()

            # Attachments
            attachments = []
            att_elements = await self._page.query_selector_all(".AttachList .attach-item, .attachment-item")
            for att_elem in att_elements:
                try:
                    name_elem = await att_elem.query_selector(".attach-name, .filename")
                    name = await name_elem.inner_text() if name_elem else ""

                    if name:
                        attachments.append({
                            "filename": name.strip(),
                            "content_type": self._guess_mime(name),
                            "size_bytes": 0,
                            "sha256": "",
                            "storage_path": "",
                            "is_inline": False,
                            "extracted_text": "",
                            "extraction_status": "pending",
                        })
                except Exception:
                    continue

            return CollectedMessage(
                remote_id=message_id,
                thread_id=None,
                folder=self._current_folder,
                subject=subject.strip(),
                sender=sender.strip(),
                recipients=recipients,
                cc=cc,
                bcc=[],
                date=date,
                body_text=body_text,
                body_html=body_html,
                has_attachments=len(attachments) > 0,
                attachment_info=attachments,
                labels=[self._current_folder] if self._current_folder else [],
            )

        except Exception as e:
            logger.error(f"Zimbra: Failed to collect message details for {message_id}: {e}")
            return None

    def _parse_zimbra_date(self, date_str: str) -> datetime:
        """Parse Zimbra date string."""
        date_str = date_str.strip()

        formats = [
            "%m/%d/%y %I:%M %p",      # "12/11/26 02:30 PM"
            "%d/%m/%y %H:%M",         # "11/12/26 14:30"
            "%b %d, %Y %I:%M %p",     # "Dec 11, 2026 2:30 PM"
            "%Y-%m-%d %H:%M:%S",      # "2026-12-11 14:30:00"
            "%a, %d %b %Y %H:%M:%S %z", # RFC 2822
        ]

        for fmt in formats:
            try:
                return datetime.strptime(date_str, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue

        return datetime.now(timezone.utc)

    def _guess_mime(self, filename: str) -> str:
        """Guess MIME type from filename."""
        ext = filename.lower().split('.')[-1]
        mime_map = {
            'pdf': 'application/pdf',
            'doc': 'application/msword',
            'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            'xls': 'application/vnd.ms-excel',
            'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            'jpg': 'image/jpeg',
            'jpeg': 'image/jpeg',
            'png': 'image/png',
            'gif': 'image/gif',
            'txt': 'text/plain',
            'csv': 'text/csv',
            'zip': 'application/zip',
            'rar': 'application/x-rar-compressed',
        }
        return mime_map.get(ext, 'application/octet-stream')


# Factory function for scheduler integration
async def create_zimbra_collector(account_id: int, account_email: str, server_url: str = "") -> Optional[ZimbraCollector]:
    """Create and initialize Zimbra collector."""
    collector = ZimbraCollector()
    if await collector.initialize(account_id, account_email, server_url):
        if await collector.authenticate():
            return collector
        await collector.cleanup()
    return None


async def zimbra_sync_handler(
    account_id: int,
    account_email: str,
    sync_type: str = "incremental",
    metadata: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Sync handler for scheduler integration."""
    # Get server URL from metadata or account config
    server_url = metadata.get("server_url") if metadata else None

    collector = await create_zimbra_collector(account_id, account_email, server_url)

    if not collector:
        return {"status": "failed", "error": "Failed to initialize Zimbra collector"}

    try:
        result = await collector.sync(sync_type=sync_type)
        return result
    finally:
        await collector.cleanup()