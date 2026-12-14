"""
GPU_IA Gmail Collector
Playwright-based Gmail collection with persistent profile.
Per V1.2: Isolated profile, 4x/day sync, checkpoint/resume, session handling.
"""
import asyncio
import re
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from playwright.async_api import Page

from .base_collector import BaseCollector, CollectorConfig, CollectedMessage, SyncCheckpoint
from ..config import config
from ..memory import memory_manager
from ..logging_config import get_logger

logger = get_logger("gmail")


class GmailCollector(BaseCollector):
    """Gmail collector using Playwright with persistent profile."""

    def __init__(self):
        # Gmail-specific configuration
        gmail_config = CollectorConfig(
            source="gmail",
            profile_name="gmail_profile",
            base_url="https://mail.google.com",
            login_url="https://accounts.google.com/signin",
            sync_schedule=config.scheduler.get("sync_schedule", {}).get("gmail", ["07:00", "12:00", "16:00", "20:00"]),
            selectors={
                # Login
                "email_input": "input[type='email'], input[name='identifier']",
                "next_button": "button:has-text('Next'), button:has-text('Suivant'), #identifierNext",
                "password_input": "input[type='password'], input[name='Passwd']",
                "password_next": "button:has-text('Next'), button:has-text('Suivant'), #passwordNext",

                # Main UI
                "compose_button": "[gh='cm'], div[role='button']:has-text('Compose'), div[role='button']:has-text('Nouveau message')",
                "search_box": "input[name='q'], input[aria-label*='Search'], input[aria-label*='Rechercher']",

                # Message list
                "message_rows": "tr.zA, div[role='row'][data-message-id], table.F.cf.zt tr",
                "message_row": "tr.zA, div[role='row']",
                "message_id_attr": "data-message-id",
                "thread_id_attr": "data-thread-id",

                # Message detail
                "subject": "h2.hP, h3[subject], div[role='heading']",
                "sender": "span[email], span.go, .gD",
                "recipients": "span[email], .gD",
                "date": "span[title], .g3",
                "body": "div.a3s.aiL, div[role='region'][tabindex='0']",
                "body_text": "div.a3s.aiL, div.ii.gt",

                # Folders/Labels
                "folder_list": "div[role='navigation'] div[role='treeitem'], .nH.oy8Mbf .aos",
                "folder_item": "div[role='treeitem']",

                # Attachments
                "attachment": "div.aYn, div[role='button'][aria-label*='Attachment']",
                "attachment_name": "span[aria-label], span.aXj",
                "download_button": "div[role='button'][aria-label*='Download']",

                # Pagination
                "older_button": "div[aria-label*='Older'], div[aria-label*='Plus anciens']",
                "newer_button": "div[aria-label*='Newer'], div[aria-label*='Plus récents']",

                # Settings/Profile
                "profile_button": "a[href*='myaccount'], div[aria-label*='Account'], div[aria-label*='Compte']",
            },
            timeout_ms=45000,
            headless=config.scheduler.get("headless", False),
        )
        super().__init__(gmail_config)

        # Gmail-specific state
        self._current_folder = "INBOX"
        self._page_token = None

    async def authenticate(self) -> bool:
        """Authenticate with Gmail using persistent profile."""
        logger.info("Gmail: Checking authentication status...")

        # First check if session is already valid
        if await self.check_session_valid():
            logger.info("Gmail: Session already valid")
            return True

        # Navigate to login
        logger.info("Gmail: Navigating to login...")
        if not await self.navigate_to(self.config.login_url):
            return False

        # Wait for manual authentication (user handles MFA/CAPTCHA)
        logger.info("Gmail: Waiting for authentication (check browser window)...")
        if not await self.wait_for_authentication(timeout=300):
            return False

        # Verify we're in Gmail
        await self.navigate_to(self.config.base_url)
        await asyncio.sleep(3)

        if await self.check_session_valid():
            logger.info("Gmail: Authentication successful")
            return True

        return False

    async def list_folders(self) -> List[Dict[str, Any]]:
        """List Gmail labels/folders to sync with dynamic discovery."""
        folders = []
        seen_remote_ids = set()

        try:
            # Navigate to Gmail
            await self.navigate_to(self.config.base_url)
            await asyncio.sleep(5)  # Increased wait for page to fully load

            # Wait for label elements to appear
            try:
                await self._page.wait_for_selector("div.J-Ke.n0[aria-label]", timeout=15000)
            except Exception:
                logger.warning("Gmail: Label elements not found, continuing anyway")

            # Click "More" / "Plus" to expand hidden labels if present
            await self._expand_label_list()
            await asyncio.sleep(2)  # Wait for expansion

            # Get labels from the left navigation
            # Modern Gmail: folder items have class 'J-Ke n0' with aria-label
            label_elements = await self._page.query_selector_all("div.J-Ke.n0[aria-label]")

            for elem in label_elements:
                try:
                    aria_label = await elem.get_attribute("aria-label")
                    if not aria_label:
                        continue

                    # Parse aria-label like "Boîte de réception 732 messages non lus" or "Messages suivis"
                    # Extract the folder name (before the count)
                    import re
                    # Remove message count suffix
                    name = re.sub(r'\s+\d+\s+messages?\s+(non\s+lus|non\s+lu)?', '', aria_label).strip()
                    name = name.strip()

                    if name and name not in ["Compose", "Nouveau message", "Meeting", "Réunion", "Libellés", "Plus de libellés"]:
                        # Skip excluded folders and Gmail category tabs (not real labels)
                        # Use exact matching to avoid false positives
                        skip_exact = [
                            "Spam", "Indésirables", "Trash", "Corbeille", "Bin", "Drafts", "Brouillons", "Tous les messages",
                            "Promotions", "Réseaux sociaux", "Notifications", "Forums", "Achats", "Principale", "Social",
                            "Primary", "Updates", "Purchases", "Social", "Forums", "Promotions",
                            "Create new label", "Créer un libellé"
                        ]
                        if name in skip_exact:
                            logger.debug(f"Gmail: Skipping excluded folder/category: {name}")
                            continue

                        # Map folder names to standard remote IDs (supports French and English)
                        name_map = {
                            # French
                            "Boîte de réception": "INBOX",
                            "Envoyés": "SENT",
                            "Messages envoyés": "SENT",
                            "Important": "IMPORTANT",
                            "Suivis": "STARRED",
                            "Messages suivis": "STARRED",
                            "En attente": "SNOOZED",
                            "Tous les messages": "ALL_MAIL",
                            # English
                            "Inbox": "INBOX",
                            "Starred": "STARRED",
                            "Snoozed": "SNOOZED",
                            "Sent": "SENT",
                            "Scheduled": "SCHEDULED",
                            "All Mail": "ALL_MAIL",
                            "Important": "IMPORTANT",
                            "Drafts": "DRAFT",
                            "Spam": "SPAM",
                            "Trash": "TRASH",
                        }
                        remote_id = name_map.get(name, name)

                        # Deduplicate by remote_id
                        if remote_id in seen_remote_ids:
                            continue
                        seen_remote_ids.add(remote_id)

                        folders.append({
                            "name": name,
                            "remote_id": remote_id,
                            "type": "label" if remote_id not in ["INBOX", "SENT", "IMPORTANT", "STARRED", "ALL_MAIL", "SNOOZED"] else "system"
                        })
                except Exception as e:
                    logger.debug(f"Gmail: Error processing label element: {e}")
                    continue

            # Also try to get labels from the "Manage labels" / settings view for nested labels
            # This is a fallback for labels that might not appear in the sidebar
            additional_labels = await self._discover_labels_via_settings()
            for label in additional_labels:
                if label["remote_id"] not in seen_remote_ids:
                    folders.append(label)
                    seen_remote_ids.add(label["remote_id"])

            # Default folders if detection fails
            if not folders:
                logger.warning("Gmail: No folders discovered, using defaults")
                folders = [
                    {"name": "INBOX", "remote_id": "INBOX", "type": "system"},
                    {"name": "SENT", "remote_id": "SENT", "type": "system"},
                    {"name": "IMPORTANT", "remote_id": "IMPORTANT", "type": "system"},
                    {"name": "STARRED", "remote_id": "STARRED", "type": "system"},
                ]

            logger.info(f"Gmail: Found {len(folders)} folders/labels to sync: {[f['name'] for f in folders]}")
            return folders

        except Exception as e:
            logger.error(f"Gmail: Failed to list folders: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")
            # Return defaults
            return [
                {"name": "INBOX", "remote_id": "INBOX", "type": "system"},
                {"name": "SENT", "remote_id": "SENT", "type": "system"},
            ]

    async def _expand_label_list(self):
        """Click 'More' / 'Plus' to expand hidden labels in sidebar."""
        try:
            # Try to find and click "More" or "Plus" button to expand labels
            more_selectors = [
                "div[role='button']:has-text('More')",
                "div[role='button']:has-text('Plus')",
                "button:has-text('More')",
                "button:has-text('Plus')",
                "[aria-label*='More labels']",
                "[aria-label*='Plus de libellés']",
                "[aria-label*='Afficher plus']",
                ".aos[aria-label*='More']",
                ".aos[aria-label*='Plus']",
            ]

            for selector in more_selectors:
                more_btn = await self._page.query_selector(selector)
                if more_btn:
                    is_expanded = await more_btn.get_attribute("aria-expanded")
                    if is_expanded == "false":
                        logger.info(f"Gmail: Expanding label list via {selector}")
                        await more_btn.click()
                        await asyncio.sleep(1.5)
                        break

        except Exception as e:
            logger.debug(f"Gmail: Could not expand label list: {e}")

    async def _discover_labels_via_settings(self) -> List[Dict[str, Any]]:
        """Discover labels via Gmail settings page (for nested/hidden labels)."""
        additional = []

        try:
            # Navigate to Gmail settings labels page
            settings_url = "https://mail.google.com/mail/u/0/#settings/labels"
            await self.navigate_to(settings_url)
            await asyncio.sleep(3)

            # Find label rows in settings
            label_rows = await self._page.query_selector_all("tr[jsmodel], tbody tr")

            for row in label_rows:
                try:
                    # Get label name from the first cell
                    name_elem = await row.query_selector("td:first-child span, td:first-child div")
                    if not name_elem:
                        continue

                    name = (await name_elem.inner_text()).strip()
                    if not name or name in ["Compose", "Nouveau message", "Meeting", "Réunion"]:
                        continue

                    # Skip excluded folders and Gmail category tabs (not real labels)
                    skip_exact = [
                        "Spam", "Indésirables", "Trash", "Corbeille", "Bin", "Drafts", "Brouillons", "Tous les messages",
                        "Promotions", "Réseaux sociaux", "Notifications", "Forums", "Achats", "Principale", "Social",
                        "Primary", "Updates", "Purchases", "Social", "Forums", "Promotions",
                        "Create new label", "Créer un libellé"
                    ]
                    if name in skip_exact:
                        logger.debug(f"Gmail: Skipping excluded folder/category from settings: {name}")
                        continue

                    # Get label ID from row if available
                    row_id = await row.get_attribute("id") or ""
                    # Label IDs in settings often look like "label_xyz"
                    remote_id = row_id.replace("label_", "") if row_id.startswith("label_") else name

                    name_map = {
                        # French
                        "Boîte de réception": "INBOX",
                        "Envoyés": "SENT",
                        "Messages envoyés": "SENT",
                        "Important": "IMPORTANT",
                        "Suivis": "STARRED",
                        "Messages suivis": "STARRED",
                        "En attente": "SNOOZED",
                        "Tous les messages": "ALL_MAIL",
                        # English
                        "Inbox": "INBOX",
                        "Starred": "STARRED",
                        "Snoozed": "SNOOZED",
                        "Sent": "SENT",
                        "Scheduled": "SCHEDULED",
                        "All Mail": "ALL_MAIL",
                        "Important": "IMPORTANT",
                        "Drafts": "DRAFT",
                        "Spam": "SPAM",
                        "Trash": "TRASH",
                    }
                    remote_id = name_map.get(name, remote_id)

                    additional.append({
                        "name": name,
                        "remote_id": remote_id,
                        "type": "label" if remote_id not in ["INBOX", "SENT", "IMPORTANT", "STARRED", "ALL_MAIL", "SNOOZED"] else "system"
                    })

                except Exception:
                    continue

        except Exception as e:
            logger.debug(f"Gmail: Settings label discovery failed: {e}")

        return additional

    def _get_folder_display_name(self, remote_id: str) -> str:
        """Map remote_id to display name for open_folder()."""
        remote_to_display = {
            "INBOX": "Boîte de réception",
            "SENT": "Messages envoyés",
            "DRAFT": "Brouillons",
            "SPAM": "Indésirables",
            "TRASH": "Corbeille",
            "IMPORTANT": "Important",
            "STARRED": "Messages suivis",
            "ALL_MAIL": "Tous les messages",
            "SNOOZED": "En attente",
        }
        return remote_to_display.get(remote_id, remote_id)

    def _get_thread_url_prefix(self, remote_id: str) -> str:
        """Map remote_id to Gmail thread URL prefix (#inbox/, #sent/, etc.)."""
        remote_to_prefix = {
            "INBOX": "#inbox",
            "SENT": "#sent",
            "DRAFT": "#drafts",
            "SPAM": "#spam",
            "TRASH": "#trash",
            "IMPORTANT": "#imp",
            "STARRED": "#starred",
            "ALL_MAIL": "#all",
            "SNOOZED": "#snoozed",
        }
        # For custom labels, use #search/label:...
        return remote_to_prefix.get(remote_id, f"#search/label%3A{remote_id}")

    async def open_folder(self, remote_id: str) -> bool:
        """Open a specific folder/label using remote_id."""
        try:
            # Gmail uses search for labels or direct navigation
            # System folders have direct URLs - match by remote_id (uppercase)
            system_folders = {
                "INBOX": "https://mail.google.com/mail/u/0/#inbox",
                "SENT": "https://mail.google.com/mail/u/0/#sent",
                "DRAFT": "https://mail.google.com/mail/u/0/#drafts",
                "SPAM": "https://mail.google.com/mail/u/0/#spam",
                "TRASH": "https://mail.google.com/mail/u/0/#trash",
                "IMPORTANT": "https://mail.google.com/mail/u/0/#imp",
                "STARRED": "https://mail.google.com/mail/u/0/#starred",
                "ALL_MAIL": "https://mail.google.com/mail/u/0/#all",
                "SNOOZED": "https://mail.google.com/mail/u/0/#snoozed",
                "SCHEDULED": "https://mail.google.com/mail/u/0/#search/label%3ASCHEDULED",
            }
            if remote_id in system_folders:
                url = system_folders[remote_id]
            else:
                # Custom labels - use search with label: prefix
                # URL encode the label name (remote_id is used as label name)
                import urllib.parse
                encoded_label = urllib.parse.quote(remote_id)
                url = f"https://mail.google.com/mail/u/0/#search/label%3A{encoded_label}"

            success = await self.navigate_to(url)
            if success:
                # Wait for message list to load - longer for SENT
                wait_time = 4 if remote_id == "SENT" else 3
                await asyncio.sleep(wait_time)

                # Wait for message rows to appear
                try:
                    await self._page.wait_for_selector("tr.zA", timeout=10000)
                except Exception:
                    pass  # Continue anyway
            return success

        except Exception as e:
            logger.error(f"Gmail: Failed to open folder {remote_id}: {e}")
            return False

    async def collect_messages(
        self,
        folder: str,
        since: Optional[datetime] = None,
        limit: Optional[int] = None
    ) -> List[CollectedMessage]:
        """Collect messages from a Gmail folder using two-pass approach:
        1. Collect message IDs from list view (avoids page crashes)
        2. Navigate to each message for full details

        Note: 'folder' parameter is the remote_id (e.g., 'INBOX', 'SENT', 'Label_1')
        """
        messages = []

        try:
            # Open folder using remote_id (open_folder handles system vs custom labels)
            if not await self.open_folder(folder):
                return messages

            await asyncio.sleep(2)  # Wait for message list to load

            self._current_folder = folder  # Store remote_id for store_message
            collected = 0
            max_messages = limit or 500  # Safety limit

            # PASS 1: Collect message IDs from list view
            message_ids = []  # List of (msg_id, thread_id, subject, sender, date_str, has_attachments)

            while collected < max_messages:
                # Get message rows - modern Gmail uses tr.zA for message rows
                rows = await self._page.query_selector_all("tr.zA")

                if not rows:
                    logger.info(f"Gmail: No messages found in {folder}")
                    break

                for row in rows:
                    if collected >= max_messages:
                        break

                    try:
                        # Extract message ID from row ID attribute (format: :27, :2k, etc.)
                        # and thread ID from jslog attribute
                        msg_id = await row.get_attribute("id")
                        jslog = await row.get_attribute("jslog")
                        data_message_id = await row.get_attribute("data-message-id")
                        data_thread_id = await row.get_attribute("data-thread-id")

                        logger.debug(f"Gmail: Row attrs - id={msg_id}, data-message-id={data_message_id}, data-thread-id={data_thread_id}")

                        # Parse thread ID from jslog if available
                        thread_id = None
                        if jslog:
                            import re
                            import base64
                            # Try direct patterns first
                            match = re.search(r'thread-f:(\w+)', jslog) or re.search(r'thread-a:r-?(\w+)', jslog)
                            if match:
                                thread_id = match.group(1)
                                logger.debug(f"Gmail: Found thread_id directly in jslog: {thread_id}")
                            else:
                                # Try to decode base64 parts of jslog (format: ...; 1:base64data; ...)
                                parts = jslog.split(';')
                                for part in parts:
                                    part = part.strip()
                                    if part.startswith('1:'):
                                        b64_data = part[2:]  # Remove "1:"
                                        # Remove trailing dots if truncated
                                        b64_data = b64_data.rstrip('.')
                                        # Handle truncated base64 - try multiple padding strategies
                                        for padding in ['', '=', '==', '===']:
                                            try:
                                                test_data = b64_data + padding
                                                decoded = base64.b64decode(test_data).decode('utf-8')
                                                logger.debug(f"Gmail: Decoded jslog part: {decoded}")
                                                # Look for thread ID in decoded JSON - format: ["#thread-f:12345",...]
                                                thread_match = re.search(r'thread-f:(\w+)', decoded) or re.search(r'thread-a:r-?(\w+)', decoded)
                                                if thread_match:
                                                    thread_id = thread_match.group(1)
                                                    logger.debug(f"Gmail: Found thread_id in decoded jslog: {thread_id}")
                                                    break
                                            except Exception:
                                                continue
                                        if thread_id:
                                            break

                        # Fallback: use data-thread-id attribute if available
                        if not thread_id and data_thread_id:
                            thread_id = data_thread_id
                            logger.debug(f"Gmail: Using data-thread-id attribute: {thread_id}")

                        # Use data-message-id if available, otherwise use id
                        actual_msg_id = data_message_id or msg_id
                        if not actual_msg_id:
                            continue

                        # Normalize message ID (remove leading colon if present)
                        if actual_msg_id.startswith(':'):
                            actual_msg_id = actual_msg_id[1:]

                        # Extract subject from row
                        subject = ""
                        subject_selectors = [
                            "td[role='gridcell'] span.bog",  # Subject in modern Gmail
                            "td.xY span",                     # Alternative subject location
                            "td span[role='link']",          # Subject as link
                            "td div span",                   # Generic subject
                        ]
                        for selector in subject_selectors:
                            subject_elem = await row.query_selector(selector)
                            if subject_elem:
                                subject = await subject_elem.inner_text()
                                if subject.strip():
                                    break

                        # Extract sender from row
                        sender = ""
                        sender_selectors = [
                            "td[role='gridcell'] span[email]",  # Sender with email attr
                            "td.yX span[email]",                # Alternative sender
                            "td span[email]",                   # Generic sender
                        ]
                        for selector in sender_selectors:
                            sender_elem = await row.query_selector(selector)
                            if sender_elem:
                                sender = await sender_elem.get_attribute("email") or ""
                                if not sender:
                                    sender = await sender_elem.inner_text()
                                if sender.strip():
                                    break

                        # Extract date from row
                        date_str = ""
                        date_selectors = [
                            "td[role='gridcell'] span[title]",  # Date with title attr
                            "td.xW span[title]",                # Alternative date
                            "td span[title]",                   # Generic date
                        ]
                        for selector in date_selectors:
                            date_elem = await row.query_selector(selector)
                            if date_elem:
                                date_str = await date_elem.get_attribute("title") or ""
                                if date_str.strip():
                                    break

                        # Check for attachment indicator in row
                        has_attachments = False
                        try:
                            att_indicator = await row.query_selector("td[role='gridcell'] div.aYn, td[role='gridcell'] [aria-label*='Attachment'], td[role='gridcell'] [aria-label*='Pièce jointe']")
                            if att_indicator:
                                has_attachments = True
                        except Exception:
                            pass

                        # Try to get the actual thread URL from the row using JavaScript
                        # This avoids visibility issues during Pass 2
                        thread_url = None
                        try:
                            # Get the folder prefix for this folder
                            folder_prefix = self._get_thread_url_prefix(folder)

                            script = """({row, folderPrefix}) => {
                                // Try to find the thread URL from onclick or data attributes
                                const onclick = row.getAttribute('onclick') || '';
                                const jslog = row.getAttribute('jslog') || '';
                                const dataThreadId = row.getAttribute('data-thread-id') || '';
                                const rowId = row.getAttribute('id') || '';

                                // Debug: return all attributes for inspection
                                const attrs = {onclick, jslog, dataThreadId, rowId};

                                // Look for thread URL pattern in onclick
                                const urlMatch = onclick.match(/#(?:inbox|sent|starred|imp|all|snoozed|drafts|spam|trash|search)\/([^'"\s&]+)/);
                                if (urlMatch) return {thread_url: urlMatch[0], attrs};

                                // Look in jslog for thread-f pattern (direct)
                                let threadMatch = jslog.match(/thread-f:([\w-]+)/);

                                // If not found directly, try to decode base64 parts of jslog
                                // jslog format: "number; something; 1:base64data; 4:W10."
                                if (!threadMatch) {
                                    const parts = jslog.split(';');
                                    for (const part of parts) {
                                        const trimmed = part.trim();
                                        if (trimmed.startsWith('1:')) {
                                            let b64 = trimmed.substring(2);
                                            // Handle truncated base64 (ends with ..)
                                            b64 = b64.replace(/\.+$/, '');
                                            // Add padding if needed
                                            while (b64.length % 4 !== 0) {
                                                b64 += '=';
                                            }
                                            try {
                                                const decoded = atob(b64);
                                                const decodedMatch = decoded.match(/thread-f:([\w-]+)/);
                                                if (decodedMatch) {
                                                    threadMatch = decodedMatch;
                                                    break;
                                                }
                                            } catch (e) {
                                                // Ignore decode errors
                                            }
                                        }
                                    }
                                }

                                if (threadMatch) {
                                    // Use the provided folder prefix
                                    return {thread_url: folderPrefix + '/' + threadMatch[1], attrs};
                                }

                                // Try data-thread-id
                                if (dataThreadId) {
                                    return {thread_url: folderPrefix + '/' + dataThreadId, attrs};
                                }

                                return {thread_url: null, attrs};
                            }"""
                            # Playwright evaluate takes script and a single argument (object/array)
                            result = await self._page.evaluate(script, {"row": row, "folderPrefix": folder_prefix})
                            thread_url = result.get("thread_url")
                            logger.warning(f"Gmail: JS evaluation result for {actual_msg_id}: {result}")
                        except Exception as e:
                            logger.warning(f"Gmail: Could not extract thread URL via JS: {e}")
                            import traceback
                            logger.warning(f"Traceback: {traceback.format_exc()}")

                        logger.debug(f"Gmail: Extracted thread_url for {actual_msg_id}: {thread_url}")
                        message_ids.append({
                            "msg_id": actual_msg_id,
                            "thread_id": thread_id,
                            "thread_url": thread_url,
                            "subject": subject.strip(),
                            "sender": sender.strip(),
                            "date_str": date_str,
                            "has_attachments": has_attachments,
                        })
                        collected += 1

                    except Exception as e:
                        logger.warning(f"Gmail: Error extracting message ID from row: {e}")
                        continue

                # Check for pagination - try to load older messages
                older_btn = await self._page.query_selector("div[aria-label*='Older'], div[aria-label*='Plus anciens']")
                if older_btn and collected < max_messages:
                    try:
                        await older_btn.click()
                        await asyncio.sleep(2)
                    except Exception:
                        break
                else:
                    break

            logger.info(f"Gmail: Pass 1 complete - collected {len(message_ids)} message IDs from {folder}")

            # PASS 2: Navigate to each message for full details
            for idx, msg_info in enumerate(message_ids):
                try:
                    msg_id = msg_info["msg_id"]
                    thread_id = msg_info["thread_id"]
                    thread_url = msg_info.get("thread_url")

                    # Navigate to message - use thread_url from Pass 1 if available
                    message_url = None
                    if thread_url:
                        message_url = f"https://mail.google.com/mail/u/0/{thread_url}"
                        logger.debug(f"Gmail: Using thread URL from Pass 1: {message_url}")
                        if await self.navigate_to(message_url):
                            await asyncio.sleep(3)
                        else:
                            logger.warning(f"Gmail: Failed to navigate to thread URL for {msg_id}")
                            message_url = None

                    # Navigate to message using JavaScript click on the row (bypasses visibility issues)
                    # First, re-navigate to folder to ensure we're on the first page
                    await self.open_folder(folder)
                    await asyncio.sleep(2)

                    # Find the row and click via JavaScript
                    row_selector = f"tr[id=':{msg_id}'], tr[id='{msg_id}']"
                    logger.debug(f"Gmail: Looking for row with selector: {row_selector}")
                    row_elem = await self._page.query_selector(row_selector)
                    if row_elem:
                        try:
                            logger.debug(f"Gmail: Clicking row via JavaScript for message {msg_id}")
                            await self._page.evaluate('el => el.click()', row_elem)
                            await asyncio.sleep(4)  # Wait for thread view to load
                            message_url = self._page.url
                            logger.info(f"Gmail: Click navigation successful - URL: {message_url}")

                            # Extract thread ID from URL (format: #inbox/THREAD_ID or #all/THREAD_ID)
                            import re
                            url_match = re.search(r'#(?:inbox|sent|starred|imp|all|snoozed|drafts|spam|trash|search)/([^/?]+)', message_url)
                            if url_match:
                                thread_id = url_match.group(1)
                                logger.debug(f"Gmail: Extracted thread_id from URL: {thread_id}")
                        except Exception as e:
                            logger.warning(f"Gmail: Click navigation failed for {msg_id}: {e}")
                            message_url = None
                    else:
                        logger.warning(f"Gmail: Row not found for message {msg_id} with selector {row_selector}")
                        message_url = None

                    # Fallback: construct URL if click didn't work
                    if not message_url:
                        if thread_id:
                            folder_prefix = self._get_thread_url_prefix(folder)
                            message_url = f"https://mail.google.com/mail/u/0/{folder_prefix}/{thread_id}"
                        else:
                            message_url = f"https://mail.google.com/mail/u/0/#search/rfc822msgid%3A{msg_id}"

                        if await self.navigate_to(message_url):
                            await asyncio.sleep(3)
                        else:
                            logger.warning(f"Gmail: Failed to navigate to message {msg_id}")
                            continue

                    # Collect full details
                    full_msg = await self.collect_message_details(msg_id)
                    if full_msg:
                        full_msg.folder = folder
                        # collect_message_details already adds self._current_folder to labels
                        # Don't duplicate - just ensure folder is in labels
                        if folder not in full_msg.labels:
                            full_msg.labels = [folder] + full_msg.labels

                        # NOTE: Deduplication is now handled in store_message() via remote_id
                        # This allows folder associations to be created for messages in multiple folders
                        messages.append(full_msg)
                        logger.debug(f"Gmail: Collected full details for {msg_id} ({idx+1}/{len(message_ids)})")
                    else:
                        # Fallback: create message from list-view data only
                        try:
                            date = self._parse_gmail_date(msg_info["date_str"])
                        except Exception:
                            date = datetime.now(timezone.utc)

                        msg = CollectedMessage(
                            remote_id=msg_id,
                            thread_id=thread_id,
                            folder=folder,
                            subject=msg_info["subject"],
                            sender=msg_info["sender"],
                            recipients=[],
                            cc=[],
                            bcc=[],
                            date=date,
                            body_text="",
                            body_html="",
                            has_attachments=msg_info["has_attachments"],
                            attachment_info=[],
                            labels=[folder],
                        )
                        messages.append(msg)
                except Exception as e:
                    logger.warning(f"Gmail: Error collecting full message details: {e}")
                    continue

            logger.info(f"Gmail: Collected {len(messages)} full messages from {folder}")
            return messages

        except Exception as e:
            logger.error(f"Gmail: Failed to collect messages from {folder}: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")
            return messages

    async def collect_message_details(self, message_id: str) -> Optional[CollectedMessage]:
        """Collect full details of a Gmail message."""
        try:
            # Wait for message to load
            await asyncio.sleep(3)

            # Debug: log current URL
            logger.debug(f"Gmail: Collecting message details from URL: {self._page.url}")

            # Extract thread ID from URL if available
            thread_id = None
            try:
                url = self._page.url
                import re
                # Match #inbox/THREAD_ID, #sent/THREAD_ID, #all/THREAD_ID, etc.
                match = re.search(r'#search/.*thread-f:(\w+)', url) or re.search(r'th=(\w+)', url) or re.search(r'#(?:inbox|sent|imp|starred|all|snoozed|drafts|spam|trash|search)/([^/?]+)', url)
                if match:
                    thread_id = match.group(1)
                    logger.debug(f"Gmail: Extracted thread_id from URL: {thread_id}")
            except Exception:
                pass

            # Extract subject - try multiple selectors for modern Gmail (including thread view)
            subject = ""
            # Check if we're in a thread view (URL pattern: #folder/thread-id)
            import re
            is_thread_view = bool(re.search(r'#(?:inbox|sent|starred|imp|all|snoozed|drafts|spam|trash|search)/[^/?]+', self._page.url))

            if is_thread_view:
                # Wait longer for thread view to fully load
                await asyncio.sleep(3)
                # Thread view selectors - subject is in the thread header or message elements
                subject_selectors = [
                    # Thread header subject (top of thread view)
                    "div[role='main'] h2[subject]",     # Thread subject in main
                    "div.nH[role='main'] h2",           # Main thread header
                    "div.a3s h2[subject]",              # Thread subject in a3s
                    "div.ii.gt h2[subject]",            # Thread subject in ii.gt
                    "h2[subject]",                      # Generic subject attribute
                    "div[role='heading'][aria-level='1']",  # Main heading
                    "div[role='heading'][aria-level='2']",  # Secondary heading
                    # Message-specific subjects in thread
                    "div.ii.gt h2",                     # Message subject in thread
                    "div.a3s h2",                       # Alternative message subject
                    "table.cf tr td h2",                # Table-based message subject
                    "div[role='main'] div.ii.gt h2",    # More specific
                    "div.a4W h2",                       # Another message subject class
                    "h2.ha",                            # Subject class
                    "h2.hP",                            # Another subject class
                    "h2[data-thread-perm-id]",          # Thread view message subject
                    # Thread header area
                    "div.nH div.a3s h2",
                    "div.a3s.aiL h2",
                    "div[role='main'] > div > div h2",  # Nested in main
                ]
            else:
                # Single message view selectors
                subject_selectors = [
                    "h2.hP",
                    "h2[subject]",
                    "div[role='heading'][aria-level='2']",
                    "h2.a4V",
                    "h2.ha",
                    "div[subject]",
                    "table tr td div[role='heading']",
                    "div.ii.gt h2",
                    "div.a3s h2",
                    "h2[data-thread-perm-id]",
                ]

            for selector in subject_selectors:
                subject_elem = await self._page.query_selector(selector)
                if subject_elem:
                    subject = await subject_elem.inner_text()
                    if subject.strip() and subject.strip() != "Conversations":
                        logger.debug(f"Gmail: Found subject with selector '{selector}': {subject[:50]}")
                        break

            if not subject or subject == "Conversations":
                logger.warning(f"Gmail: No subject found for message {message_id} at {self._page.url}")
                try:
                    # Fallback: extract from page title (format: "Subject - Gmail" or "Subject - Inbox - Gmail")
                    title = await self._page.title()
                    logger.debug(f"Gmail: Page title: {title}")
                    if title and " - " in title:
                        # Extract subject from title
                        subject = title.split(" - ")[0].strip()
                        if subject and subject != "Gmail" and subject != "Inbox":
                            logger.info(f"Gmail: Extracted subject from page title: {subject[:50]}")

                    # Debug: list all h2 elements
                    h2_elements = await self._page.query_selector_all("h2")
                    for i, h2 in enumerate(h2_elements[:15]):
                        text = await h2.inner_text()
                        cls = await h2.get_attribute("class")
                        logger.debug(f"Gmail: h2[{i}]: class={cls}, text={text[:100]}")
                except Exception as e:
                    logger.debug(f"Gmail: Title extraction failed: {e}")

            # Extract sender - modern Gmail
            sender = ""
            sender_selectors = [
                "span[email]",           # Most reliable - span with email attribute
                "span.go",               # Legacy
                ".gD",                   # Legacy
                "div[role='button'][email]",  # Button with email
                "span[email]:not([email=''])",  # Non-empty email attr
            ]
            for selector in sender_selectors:
                sender_elem = await self._page.query_selector(selector)
                if sender_elem:
                    sender = await sender_elem.get_attribute("email") or ""
                    if not sender:
                        sender = await sender_elem.inner_text()
                    if sender.strip():
                        logger.debug(f"Gmail: Found sender with selector '{selector}': {sender}")
                        break

            # Extract recipients (To, Cc, Bcc) - improved
            recipients = []
            cc = []
            bcc = []

            # First, try to find the recipient section
            # Look for elements with email attribute in the header area
            header_area = await self._page.query_selector("div[role='region'], div.a3s, div.ii.gt, table.cf")
            if header_area:
                to_elements = await header_area.query_selector_all("span[email], div[email], .gD[email]")
            else:
                to_elements = await self._page.query_selector_all("span[email], div[email], .gD[email]")

            for elem in to_elements:
                try:
                    email = await elem.get_attribute("email")
                    name = await elem.inner_text()
                    if email and "@" in email:
                        cls = (await elem.get_attribute("class") or "").lower()
                        # Check parent/ancestor for cc/bcc indicators
                        parent = await elem.query_selector("xpath=..")
                        parent_text = ""
                        if parent:
                            parent_text = (await parent.inner_text()).lower()

                        if "cc" in cls or "cc" in parent_text or "copie" in parent_text:
                            cc.append(f"{name} <{email}>")
                        elif "bcc" in cls or "bcc" in parent_text or "copie cach" in parent_text:
                            bcc.append(f"{name} <{email}>")
                        else:
                            recipients.append(f"{name} <{email}>")
                except Exception:
                    continue

            # Extract date
            date_str = ""
            date_selectors = [
                "span[title]",                    # Date with title attribute
                ".g3",                            # Legacy date class
                "div[role='heading'] + div span", # Next to heading
                "div.g3 span[title]",             # In g3 with title
                "span[aria-label*='date']",       # Accessible date
                "span[aria-label*='Date']",       # English
            ]
            for selector in date_selectors:
                date_elem = await self._page.query_selector(selector)
                if date_elem:
                    date_str = await date_elem.get_attribute("title") or ""
                    if not date_str:
                        date_str = await date_elem.inner_text()
                    if date_str.strip():
                        logger.debug(f"Gmail: Found date with selector '{selector}': {date_str}")
                        break

            # Parse date
            try:
                date = self._parse_gmail_date(date_str)
            except Exception:
                date = datetime.now(timezone.utc)

            # Extract body - modern Gmail (improved)
            body_html = ""
            body_text = ""
            body_selectors = [
                "div.a3s.aiL",                    # Main message body
                "div.ii.gt",                      # Message body in thread
                "div[role='region'][tabindex='0']",  # Accessible region
                "div.a3s",                        # Generic message container
                "div.gs",                         # Another container
                "div.a4W",                        # Another variant
            ]
            for selector in body_selectors:
                body_elem = await self._page.query_selector(selector)
                if body_elem:
                    body_html = await body_elem.inner_html() or ""
                    body_text = await body_elem.inner_text() or ""
                    if body_text.strip():
                        logger.debug(f"Gmail: Found body with selector '{selector}': {len(body_text)} chars")
                        break

            # Clean body text
            body_text = re.sub(r'\s+', ' ', body_text).strip()

            # Extract attachments - improved
            attachments = []
            attachment_selectors = [
                "div.aYn",                                      # Attachment card
                "div[role='button'][aria-label*='Attachment']", # Attachment button (en)
                "div[aria-label*='Pièce jointe']",              # Attachment button (fr)
                "div[aria-label*='attachment']",                # Generic
                "div.aYn span[aria-label]",                     # Attachment name in card
            ]
            for selector in attachment_selectors:
                attachment_elements = await self._page.query_selector_all(selector)
                for att_elem in attachment_elements:
                    try:
                        name = await att_elem.get_attribute("aria-label") or ""
                        if not name:
                            name = await att_elem.inner_text()
                        # Extract filename from aria-label
                        match = re.search(r'([^\s]+\.(pdf|doc|docx|xls|xlsx|jpg|jpeg|png|gif|txt|csv|zip|rar|ppt|pptx|odt|ods))', name, re.IGNORECASE)
                        if match:
                            filename = match.group(1)
                            # Avoid duplicates
                            if not any(a["filename"] == filename for a in attachments):
                                attachments.append({
                                    "filename": filename,
                                    "content_type": self._guess_mime(filename),
                                    "size_bytes": 0,
                                    "sha256": "",
                                    "storage_path": "",
                                    "is_inline": False,
                                    "extracted_text": "",
                                    "extraction_status": "pending",
                                })
                    except Exception:
                        continue

            # Also check for attachment icons in the message header
            try:
                header_atts = await self._page.query_selector_all("div[role='region'] div.aYn, .a3s div.aYn")
                for att_elem in header_atts:
                    name = await att_elem.get_attribute("aria-label") or ""
                    match = re.search(r'([^\s]+\.(pdf|doc|docx|xls|xlsx|jpg|jpeg|png|gif|txt|csv|zip|rar|ppt|pptx|odt|ods))', name, re.IGNORECASE)
                    if match:
                        filename = match.group(1)
                        if not any(a["filename"] == filename for a in attachments):
                            attachments.append({
                                "filename": filename,
                                "content_type": self._guess_mime(filename),
                                "size_bytes": 0,
                                "sha256": "",
                                "storage_path": "",
                                "is_inline": False,
                                "extracted_text": "",
                                "extraction_status": "pending",
                            })
            except Exception:
                pass

            # Extract labels
            labels = [self._current_folder] if self._current_folder else []
            label_selectors = [
                "span[role='label']",           # Label pills
                ".aM0",                         # Label class
                "div[aria-label*='Label']",     # Label with aria
                "span[aria-label*='Label']",    # Label with aria
                "span.ll",                      # Label list
            ]
            for selector in label_selectors:
                label_elements = await self._page.query_selector_all(selector)
                for le in label_elements:
                    try:
                        label_text = await le.inner_text()
                        if label_text and label_text not in labels:
                            labels.append(label_text)
                    except Exception:
                        continue

            logger.debug(f"Gmail: Collected message {message_id}: subject='{subject[:50]}', sender='{sender}', recipients={len(recipients)}, cc={len(cc)}, attachments={len(attachments)}")

            return CollectedMessage(
                remote_id=message_id,
                thread_id=thread_id,
                folder=self._current_folder,
                subject=subject.strip(),
                sender=sender.strip(),
                recipients=recipients,
                cc=cc,
                bcc=bcc,
                date=date,
                body_text=body_text,
                body_html=body_html,
                has_attachments=len(attachments) > 0,
                attachment_info=attachments,
                labels=labels,
            )

        except Exception as e:
            logger.error(f"Gmail: Failed to collect message details for {message_id}: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")
            return None

    def _parse_gmail_date(self, date_str: str) -> datetime:
        """Parse Gmail date string."""
        date_str = date_str.strip()

        # Common Gmail formats
        formats = [
            "%b %d, %Y, %I:%M %p",      # "Dec 11, 2026, 2:30 PM"
            "%d %b %Y, %H:%M",          # "11 Dec 2026, 14:30"
            "%Y-%m-%d",                 # "2026-12-11"
            "%a, %d %b %Y %H:%M:%S %z", # RFC 2822
        ]

        for fmt in formats:
            try:
                return datetime.strptime(date_str, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue

        # Fallback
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
async def create_gmail_collector(account_id: int, account_email: str) -> Optional[GmailCollector]:
    """Create and initialize Gmail collector."""
    collector = GmailCollector()
    if await collector.initialize(account_id, account_email):
        if await collector.authenticate():
            return collector
        await collector.cleanup()
    return None


async def gmail_sync_handler(
    account_id: int,
    account_email: str,
    sync_type: str = "incremental",
    metadata: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Sync handler for scheduler integration."""
    collector = await create_gmail_collector(account_id, account_email)

    if not collector:
        return {"status": "failed", "error": "Failed to initialize Gmail collector"}

    try:
        result = await collector.sync(sync_type=sync_type)
        return result
    finally:
        await collector.cleanup()