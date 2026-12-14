"""
GPU_IA Calendar Collector
Playwright-based Google Calendar collection with persistent profile.
Per V1.2: Isolated profile, hourly sync (7am-10pm), checkpoint/resume, session handling.
"""
import asyncio
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from playwright.async_api import Page

from .base_collector import BaseCollector, CollectorConfig, CollectedMessage, SyncCheckpoint
from ..config import config
from ..memory import memory_manager
from ..logging_config import get_logger

logger = get_logger("collectors.calendar")


@dataclass
class CollectedEvent:
    """A collected calendar event."""
    remote_id: str
    calendar_id: str
    summary: str
    description: str
    location: str
    start_time: datetime
    end_time: datetime
    all_day: bool
    status: str  # confirmed, tentative, cancelled
    organizer: str
    attendees: List[Dict[str, Any]]
    recurrence_rule: Optional[str]
    transparency: str  # opaque, transparent
    collected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class CalendarCollector(BaseCollector):
    """Google Calendar collector using Playwright with persistent profile."""

    def __init__(self):
        # Calendar-specific configuration
        calendar_config = CollectorConfig(
            source="calendar",
            profile_name="calendar_profile",
            base_url="https://calendar.google.com",
            login_url="https://accounts.google.com/signin",
            sync_schedule=config.scheduler.get("sync_schedule", {}).get("calendar", "0 7-22 * * *"),
            selectors={
                # Login (reuse Gmail login)
                "email_input": "input[type='email'], input[name='identifier']",
                "next_button": "button:has-text('Next'), button:has-text('Suivant'), #identifierNext",
                "password_input": "input[type='password'], input[name='Passwd']",
                "password_next": "button:has-text('Next'), button:has-text('Suivant'), #passwordNext",

                # Main UI
                "main_container": "[role='main'], .WCAG, .DPvwYc",
                "calendar_list": "[role='listbox'], .xpdDbc, .MONrqb",
                "calendar_item": "[role='option'], .MONrqb .cGZ",

                # Navigation
                "day_view": "button[aria-label*='Day'], button[aria-label*='Jour']",
                "week_view": "button[aria-label*='Week'], button[aria-label*='Semaine']",
                "month_view": "button[aria-label*='Month'], button[aria-label*='Mois']",
                "schedule_view": "button[aria-label*='Schedule'], button[aria-label*='Programme']",
                "today_button": "button[aria-label*='Today'], button[aria-label*='Aujourd']",
                "prev_button": "button[aria-label*='Previous'], button[aria-label*='Précédent']",
                "next_button": "button[aria-label*='Next'], button[aria-label*='Suivant']",

                # Date navigation
                "date_picker": "button[aria-label*='Choose date'], button[aria-label*='Choisir une date']",
                "current_date": "[aria-live='polite'], .zfvQqb",

                # Events
                "event_elements": "[role='button'][data-eventid], .V3F2Cf, .YlJxhd, .dp35mf",
                "event_title": ".h1, .DPvwYc .InNqde, [data-event-title]",
                "event_time": ".yivNxb, .XxKLqe, .time",
                "event_location": ".CwaK9, .location, [data-event-location]",
                "event_calendar": ".EO1Yfd, .calendar-color, .qjTEB",

                # Event detail (when clicking)
                "detail_dialog": "[role='dialog'], .DPvwYc, .B9dZhd",
                "detail_title": "h1, .DPvwYc .InNqde",
                "detail_time": ".yivNxb, .XxKLqe",
                "detail_location": ".CwaK9, .location",
                "detail_description": ".B9dZhd, .description, [data-description]",
                "detail_attendees": ".attendee, .XqQF9c, [data-attendee]",
                "detail_organizer": ".organizer, [data-organizer]",
                "close_button": "button[aria-label*='Close'], button[aria-label*='Fermer'], [aria-label*='close']",

                # Create/Edit
                "create_button": "button[aria-label*='Create'], button[aria-label*='Créer'], .cGZ",
                "create_event_option": "[role='menuitem']:has-text('Event'), [role='menuitem']:has-text('Événement')",
            },
            timeout_ms=45000,
            headless=config.scheduler.get("headless", False),
        )
        super().__init__(calendar_config)

        # Calendar-specific state
        self._current_view = "month"
        self._calendars: List[Dict[str, Any]] = []

    async def authenticate(self) -> bool:
        """Authenticate with Google Calendar using persistent profile."""
        logger.info("Calendar: Checking authentication status...")

        # First check if session is already valid
        if await self.check_session_valid():
            logger.info("Calendar: Session already valid")
            return True

        # Navigate to login
        logger.info("Calendar: Navigating to login...")
        if not await self.navigate_to(self.config.login_url):
            return False

        # Wait for manual authentication (user handles MFA/CAPTCHA)
        logger.info("Calendar: Waiting for authentication (check browser window)...")
        if not await self.wait_for_authentication(timeout=300):
            return False

        # Verify we're in Calendar
        await self.navigate_to(self.config.base_url)
        await asyncio.sleep(3)

        if await self.check_session_valid():
            logger.info("Calendar: Authentication successful")
            return True

        return False

    async def check_session_valid(self) -> bool:
        """Check if Google Calendar session is valid."""
        if not self._page:
            return False

        try:
            await self.navigate_to(self.config.base_url)
            await asyncio.sleep(2)

            # Check for login form
            login_indicators = [
                "input[type='email']",
                "input[name='identifier']",
                "input[type='password']",
                "button:has-text('Next')",
                "button:has-text('Suivant')",
                "#identifierNext",
                "#passwordNext",
            ]

            for indicator in login_indicators:
                if await self._page.query_selector(indicator):
                    logger.info("Calendar: Login form detected")
                    return False

            # Check for MFA/CAPTCHA
            if await self.detect_mfa_or_captcha():
                return False

            # Check for Calendar app loaded
            calendar_indicators = [
                "[role='main']",
                ".WCAG",
                ".DPvwYc",
                "button[aria-label*='Create']",
                "button[aria-label*='Créer']",
            ]

            for indicator in calendar_indicators:
                if await self._page.query_selector(indicator):
                    self._is_authenticated = True
                    return True

            return False

        except Exception as e:
            logger.error(f"Calendar session check failed: {e}")
            return False

    async def list_calendars(self) -> List[Dict[str, Any]]:
        """List available calendars to sync."""
        calendars = []

        try:
            await self.navigate_to(self.config.base_url)
            await asyncio.sleep(2)

            # Click on calendar list dropdown (if available)
            cal_list_btn = await self._page.query_selector("[aria-label*='Calendar list'], [aria-label*='Liste des calendriers'], .xpdDbc")
            if cal_list_btn:
                await cal_list_btn.click()
                await asyncio.sleep(1)

            # Get calendar items
            cal_elements = await self._page.query_selector_all("[role='option'], .MONrqb .cGZ, .xpdDbc [role='option']")

            for elem in cal_elements:
                try:
                    name = await elem.get_attribute("aria-label") or await elem.inner_text()
                    name = name.strip()
                    cal_id = await elem.get_attribute("data-calendar-id") or name
                    checked = await elem.get_attribute("aria-checked") == "true"

                    if name and checked:
                        calendars.append({
                            "name": name,
                            "remote_id": cal_id,
                            "type": "user" if "user" in cal_id.lower() else "system"
                        })
                except Exception:
                    continue

            # If no calendars detected via dropdown, try to get from page
            if not calendars:
                # Look for calendar color indicators
                color_elements = await self._page.query_selector_all(".EO1Yfd, .calendar-color, .qjTEB")
                for elem in color_elements:
                    try:
                        title = await elem.get_attribute("title") or await elem.get_attribute("aria-label")
                        if title:
                            calendars.append({
                                "name": title.strip(),
                                "remote_id": title.strip(),
                                "type": "user"
                            })
                    except Exception:
                        continue

            # Default calendar if detection fails
            if not calendars:
                calendars = [
                    {"name": "Primary", "remote_id": "primary", "type": "system"},
                ]

            logger.info(f"Calendar: Found {len(calendars)} calendars to sync: {[c['name'] for c in calendars]}")
            self._calendars = calendars
            return calendars

        except Exception as e:
            logger.error(f"Calendar: Failed to list calendars: {e}")
            return [
                {"name": "Primary", "remote_id": "primary", "type": "system"},
            ]

    async def navigate_to_date(self, target_date: datetime) -> bool:
        """Navigate to a specific date in calendar."""
        try:
            # Use date picker if available
            date_picker = await self._page.query_selector("button[aria-label*='Choose date'], button[aria-label*='Choisir une date']")
            if date_picker:
                await date_picker.click()
                await asyncio.sleep(0.5)

                # Navigate to target month/year if needed
                # For simplicity, use URL navigation
                pass

            # Navigate via URL - Google Calendar supports direct date URLs
            date_str = target_date.strftime("%Y/%m/%d")
            url = f"{self.config.base_url}/calendar/r/day/{date_str}"
            return await self.navigate_to(url)

        except Exception as e:
            logger.error(f"Calendar: Failed to navigate to date: {e}")
            return False

    async def collect_events(
        self,
        calendar_id: str,
        start_date: datetime,
        end_date: datetime,
        limit: Optional[int] = None
    ) -> List[CollectedEvent]:
        """Collect events from a calendar within date range."""
        events = []

        try:
            # Navigate to start date
            await self.navigate_to_date(start_date)
            await asyncio.sleep(2)

            collected = 0
            max_events = limit or 500

            current_date = start_date
            while current_date <= end_date and collected < max_events:
                # Get events for current view
                event_elements = await self._page.query_selector_all("[role='button'][data-eventid], .V3F2Cf, .YlJxhd, .dp35mf")

                for event_elem in event_elements:
                    if collected >= max_events:
                        break

                    try:
                        # Get event ID
                        event_id = await event_elem.get_attribute("data-eventid")
                        if not event_id:
                            # Try to get from other attributes
                            event_id = await event_elem.get_attribute("id") or ""

                        if not event_id:
                            continue

                        # Click to open event details
                        await event_elem.click()
                        await asyncio.sleep(1)

                        # Collect event details
                        event = await self.collect_event_details(event_id)
                        if event:
                            event.calendar_id = calendar_id
                            events.append(event)
                            collected += 1

                        # Close detail dialog
                        close_btn = await self._page.query_selector("button[aria-label*='Close'], button[aria-label*='Fermer'], [aria-label*='close']")
                        if close_btn:
                            await close_btn.click()
                        else:
                            await self._page.keyboard.press("Escape")
                        await asyncio.sleep(0.5)

                    except Exception as e:
                        logger.warning(f"Calendar: Error collecting event: {e}")
                        try:
                            await self._page.keyboard.press("Escape")
                        except Exception:
                            pass
                        continue

                # Move to next day/week
                next_btn = await self._page.query_selector("button[aria-label*='Next'], button[aria-label*='Suivant']")
                if next_btn:
                    await next_btn.click()
                    await asyncio.sleep(1)
                    current_date += timedelta(days=1)
                else:
                    break

            logger.info(f"Calendar: Collected {len(events)} events from calendar {calendar_id}")
            return events

        except Exception as e:
            logger.error(f"Calendar: Failed to collect events from {calendar_id}: {e}")
            return events

    async def collect_event_details(self, event_id: str) -> Optional[CollectedEvent]:
        """Collect full details of a calendar event."""
        try:
            await asyncio.sleep(1)

            # Title
            title_elem = await self._page.query_selector("h1, .DPvwYc .InNqde, [data-event-title]")
            summary = await title_elem.inner_text() if title_elem else ""

            # Time
            time_elem = await self._page.query_selector(".yivNxb, .XxKLqe, [data-event-time]")
            time_text = await time_elem.inner_text() if time_elem else ""

            # Parse start/end times
            start_time, end_time, all_day = self._parse_event_time(time_text)

            # Location
            loc_elem = await self._page.query_selector(".CwaK9, .location, [data-event-location]")
            location = await loc_elem.inner_text() if loc_elem else ""

            # Description
            desc_elem = await self._page.query_selector(".B9dZhd, .description, [data-description]")
            description = await desc_elem.inner_text() if desc_elem else ""

            # Attendees
            attendees = []
            attendee_elements = await self._page.query_selector_all(".attendee, .XqQF9c, [data-attendee]")
            for att_elem in attendee_elements:
                try:
                    name = await att_elem.inner_text()
                    email = await att_elem.get_attribute("data-email") or ""
                    status = await att_elem.get_attribute("data-status") or "needsAction"
                    if name:
                        attendees.append({
                            "name": name.strip(),
                            "email": email,
                            "status": status
                        })
                except Exception:
                    continue

            # Organizer
            org_elem = await self._page.query_selector(".organizer, [data-organizer]")
            organizer = await org_elem.inner_text() if org_elem else ""

            # Status
            status = "confirmed"  # default

            # Recurrence
            recurrence_rule = None
            # Would need to check for recurrence indicator

            return CollectedEvent(
                remote_id=event_id,
                calendar_id="",  # Set by caller
                summary=summary.strip(),
                description=description.strip(),
                location=location.strip(),
                start_time=start_time,
                end_time=end_time,
                all_day=all_day,
                status=status,
                organizer=organizer.strip(),
                attendees=attendees,
                recurrence_rule=recurrence_rule,
                transparency="opaque",
            )

        except Exception as e:
            logger.error(f"Calendar: Failed to collect event details for {event_id}: {e}")
            return None

    def _parse_event_time(self, time_text: str) -> tuple[datetime, datetime, bool]:
        """Parse event time string to start/end datetimes."""
        time_text = time_text.strip()

        # All day event
        if "All day" in time_text or "Toute la journée" in time_text:
            # Extract date
            date_match = re.search(r'(\w+ \d+, \d{4})', time_text)
            if date_match:
                try:
                    date = datetime.strptime(date_match.group(1), "%b %d, %Y").replace(tzinfo=timezone.utc)
                    return date, date + timedelta(days=1), True
                except Exception:
                    pass
            return datetime.now(timezone.utc), datetime.now(timezone.utc) + timedelta(days=1), True

        # Timed event: "2:30 PM – 3:30 PM" or "14:30 – 15:30"
        time_match = re.search(r'(\d{1,2}:\d{2}\s*[AP]M?)\s*[–-]\s*(\d{1,2}:\d{2}\s*[AP]M?)', time_text)
        if time_match:
            try:
                start_str = time_match.group(1).strip()
                end_str = time_match.group(2).strip()
                # Need date context - for now use today
                today = datetime.now(timezone.utc).date()
                start_time = datetime.strptime(f"{today} {start_str}", "%Y-%m-%d %I:%M %p").replace(tzinfo=timezone.utc)
                end_time = datetime.strptime(f"{today} {end_str}", "%Y-%m-%d %I:%M %p").replace(tzinfo=timezone.utc)
                return start_time, end_time, False
            except Exception:
                pass

        # 24h format
        time_match = re.search(r'(\d{1,2}:\d{2})\s*[–-]\s*(\d{1,2}:\d{2})', time_text)
        if time_match:
            try:
                start_str = time_match.group(1).strip()
                end_str = time_match.group(2).strip()
                today = datetime.now(timezone.utc).date()
                start_time = datetime.strptime(f"{today} {start_str}", "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
                end_time = datetime.strptime(f"{today} {end_str}", "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
                return start_time, end_time, False
            except Exception:
                pass

        # Fallback
        return datetime.now(timezone.utc), datetime.now(timezone.utc) + timedelta(hours=1), False

    # ============================================================
    # Event Storage (dedicated events table)
    # ============================================================

    async def store_event(self, event: CollectedEvent) -> Optional[int]:
        """Store collected event in the events table."""
        if not self._account_id:
            return None

        try:
            import json

            # Check if event already exists
            existing = await memory_manager.get_by_id(
                "events",
                {"account_id": self._account_id, "remote_id": event.remote_id}
            )

            now_utc = datetime.now(timezone.utc).isoformat()

            # Parse organizer
            organizer_email = ""
            organizer_name = ""
            if event.organizer:
                if "<" in event.organizer and ">" in event.organizer:
                    match = re.match(r'(.+?)\s*<(.+?)>', event.organizer)
                    if match:
                        organizer_name = match.group(1).strip()
                        organizer_email = match.group(2).strip()
                else:
                    organizer_email = event.organizer

            if existing:
                # Update existing event
                event_id = existing["id"]
                await memory_manager.execute(
                    """UPDATE events SET
                       summary=?, description=?, location=?,
                       start_at=?, end_at=?, start_at_tz=?, end_at_tz=?, all_day=?,
                       is_recurring=?, recurrence_rule=?, recurrence_exception=?,
                       organizer_email=?, organizer_name=?, attendees=?,
                       status=?, transparency=?, visibility=?,
                       source_type=?, last_synced_at=?, etag=?, sync_status=?, updated_at=?
                       WHERE id=?""",
                    (
                        event.summary,
                        event.description,
                        event.location,
                        event.start_time.isoformat(),
                        event.end_time.isoformat(),
                        str(event.start_time.tzinfo) if event.start_time.tzinfo else "UTC",
                        str(event.end_time.tzinfo) if event.end_time.tzinfo else "UTC",
                        1 if event.all_day else 0,
                        1 if event.recurrence_rule else 0,
                        event.recurrence_rule or "",
                        "",  # recurrence_exception
                        organizer_email,
                        organizer_name,
                        json.dumps(event.attendees),
                        event.status,
                        event.transparency,
                        "default",  # visibility
                        "calendar",  # source_type
                        now_utc,
                        "",  # etag
                        "synced",
                        now_utc,
                        event_id
                    )
                )
                logger.debug(f"Updated event: {event.remote_id}")
            else:
                # Insert new event
                event_id = await memory_manager.execute(
                    """INSERT INTO events
                       (account_id, remote_id, remote_ical_uid,
                        summary, description, location,
                        start_at, end_at, start_at_tz, end_at_tz, all_day,
                        is_recurring, recurrence_rule, recurrence_exception, recurring_master_id,
                        organizer_email, organizer_name, attendees,
                        status, transparency, visibility,
                        source_message_id, source_type,
                        last_synced_at, etag, sync_status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        self._account_id,
                        event.remote_id,
                        "",  # remote_ical_uid
                        event.summary,
                        event.description,
                        event.location,
                        event.start_time.isoformat(),
                        event.end_time.isoformat(),
                        str(event.start_time.tzinfo) if event.start_time.tzinfo else "UTC",
                        str(event.end_time.tzinfo) if event.end_time.tzinfo else "UTC",
                        1 if event.all_day else 0,
                        1 if event.recurrence_rule else 0,
                        event.recurrence_rule or "",
                        "",  # recurrence_exception
                        None,  # recurring_master_id
                        organizer_email,
                        organizer_name,
                        json.dumps(event.attendees),
                        event.status,
                        event.transparency,
                        "default",  # visibility
                        None,  # source_message_id
                        "calendar",  # source_type
                        now_utc,
                        "",  # etag
                        "synced"
                    )
                )
                logger.debug(f"Stored new event: {event.remote_id}")

            return event_id

        except Exception as e:
            logger.error(f"Failed to store event {event.remote_id}: {e}")
            return None

    # ============================================================
    # Override sync method for calendar-specific flow
    # ============================================================

    async def sync(
        self,
        sync_type: str = "incremental",
        calendars: Optional[List[str]] = None,
        limit_per_calendar: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Calendar-specific sync method.
        Stores events in the dedicated events table.
        """
        if not self._account_id or not self._account_email:
            return {"status": "failed", "error": "Not initialized with account"}

        # Load checkpoint
        checkpoint = await self.load_checkpoint()

        # For initial sync, ignore existing checkpoint and start fresh
        if sync_type == "initial":
            checkpoint = None
            since = None  # Get all
            logger.info(f"Calendar: Initial sync for {self._account_email}")
        elif not checkpoint:
            since = datetime.now(timezone.utc) - timedelta(days=30)
            logger.info(f"Calendar: No checkpoint found, sync from {since}")
        elif sync_type == "catchup":
            since = checkpoint.last_sync_time - timedelta(days=1)  # 1 day overlap
            logger.info(f"Calendar: Catchup sync since {since}")
        else:  # incremental
            since = checkpoint.last_sync_time - timedelta(hours=1)  # 1 hour overlap
            logger.info(f"Calendar: Incremental sync since {since}")

        # Get calendars to sync
        all_calendars = await self.list_calendars()
        if calendars:
            all_calendars = [c for c in all_calendars if c["name"] in calendars or c["remote_id"] in calendars]

        # Create/update calendar entries in folders table (for reference)
        for cal_info in all_calendars:
            await memory_manager.execute(
                """INSERT OR REPLACE INTO folders
                   (account_id, remote_id, name, type, updated_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    self._account_id,
                    cal_info.get("remote_id", cal_info["name"]),
                    cal_info["name"],
                    cal_info.get("type", "calendar"),
                    datetime.now(timezone.utc).isoformat()
                )
            )

        # Skip already processed calendars (from checkpoint) - ONLY for incremental/catchup, not initial
        if checkpoint and checkpoint.folders_processed and sync_type != "initial":
            all_calendars = [c for c in all_calendars if c["name"] not in checkpoint.folders_processed]
            logger.info(f"Calendar: Skipping {len(checkpoint.folders_processed)} already processed calendars for {sync_type} sync")
        elif sync_type == "initial":
            logger.info(f"Calendar: Initial sync - processing all {len(all_calendars)} calendars")

        stats = {
            "status": "success",
            "items_new": 0,
            "items_updated": 0,
            "items_errors": 0,
            "calendars_processed": [],
            "cursor_after": None,
        }

        # Process each calendar
        for cal_info in all_calendars:
            cal_name = cal_info["name"]
            cal_remote_id = cal_info["remote_id"]

            # Check for shutdown
            if not self._page:
                stats["status"] = "interrupted"
                break

            try:
                # Determine date range
                end_date = datetime.now(timezone.utc) + timedelta(days=60)  # Future events too
                if since:
                    start_date = since
                else:
                    start_date = datetime.now(timezone.utc) - timedelta(days=30)

                events = await self.collect_events(cal_remote_id, start_date, end_date, limit_per_calendar)

                # Process events
                for event in events:
                    event_id = await self.store_event(event)
                    if event_id:
                        stats["items_new"] += 1
                    else:
                        stats["items_updated"] += 1

                stats["calendars_processed"].append(cal_name)

                # Save checkpoint after each calendar
                checkpoint = SyncCheckpoint(
                    source=self.config.source,
                    account_id=self._account_id,
                    account_email=self._account_email,
                    last_sync_time=datetime.now(timezone.utc),
                    last_folder=cal_name,
                    items_processed=(checkpoint.items_processed if checkpoint else 0) + len(events),
                    folders_processed=(checkpoint.folders_processed if checkpoint else []) + [cal_name],
                )
                await self.save_checkpoint(checkpoint)

            except Exception as e:
                logger.error(f"Error syncing calendar {cal_name}: {e}")
                stats["items_errors"] += 1

        # Final checkpoint
        if checkpoint:
            checkpoint.last_sync_time = datetime.now(timezone.utc)
            await self.save_checkpoint(checkpoint)
            stats["cursor_after"] = checkpoint.cursor

        logger.info(f"Calendar sync completed: {stats}")
        return stats

    # ============================================================
    # Abstract Methods from BaseCollector (for compatibility)
    # ============================================================

    async def list_folders(self) -> List[Dict[str, Any]]:
        """List calendars as 'folders' for sync compatibility."""
        return await self.list_calendars()

    async def collect_messages(
        self,
        folder: str,
        since: Optional[datetime] = None,
        limit: Optional[int] = None
    ) -> List[CollectedMessage]:
        """Collect events from a calendar (adapted to message interface for compatibility)."""
        # For calendar, we collect events and convert to message-like objects
        # This is for compatibility with the base sync flow
        messages = []

        try:
            calendars = await self.list_calendars()
            cal_info = next((c for c in calendars if c["name"] == folder or c["remote_id"] == folder), None)

            if not cal_info:
                logger.warning(f"Calendar: Calendar {folder} not found")
                return messages

            # Default to last 30 days if no since specified
            if since is None:
                since = datetime.now(timezone.utc) - timedelta(days=30)
            end_date = datetime.now(timezone.utc) + timedelta(days=30)  # Future events too

            events = await self.collect_events(cal_info["remote_id"], since, end_date, limit)

            # Convert events to CollectedMessage for storage compatibility
            for event in events:
                # Create a message representation of the event
                body = f"{event.summary}\n\n{event.description}\n\nLocation: {event.location}\nTime: {event.start_time} - {event.end_time}"
                if event.attendees:
                    body += "\n\nAttendees: " + ", ".join([f"{a['name']} ({a['email']})" for a in event.attendees])

                msg = CollectedMessage(
                    remote_id=event.remote_id,
                    thread_id=None,
                    folder=folder,
                    subject=f"[Calendar] {event.summary}",
                    sender=event.organizer or "Calendar",
                    recipients=[a.get("email", "") for a in event.attendees if a.get("email")],
                    cc=[],
                    bcc=[],
                    date=event.start_time,
                    body_text=body,
                    body_html=None,
                    has_attachments=False,
                    attachment_info=[],
                    labels=[folder, "calendar"],
                )
                messages.append(msg)

            return messages

        except Exception as e:
            logger.error(f"Calendar: Failed to collect messages from {folder}: {e}")
            return messages

    async def collect_message_details(self, message_id: str) -> Optional[CollectedMessage]:
        """Collect full details of a calendar event by ID."""
        # For calendar, we'd need to navigate to the event and collect details
        # This is a placeholder - would require navigating to specific event
        logger.warning("Calendar: collect_message_details not fully implemented")
        return None


# Factory function for scheduler integration
async def create_calendar_collector(account_id: int, account_email: str) -> Optional[CalendarCollector]:
    """Create and initialize Calendar collector."""
    collector = CalendarCollector()
    if await collector.initialize(account_id, account_email):
        if await collector.authenticate():
            return collector
        await collector.cleanup()
    return None


async def calendar_sync_handler(
    account_id: int,
    account_email: str,
    sync_type: str = "incremental",
    metadata: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Sync handler for scheduler integration."""
    collector = await create_calendar_collector(account_id, account_email)

    if not collector:
        return {"status": "failed", "error": "Failed to initialize Calendar collector"}

    try:
        result = await collector.sync(sync_type=sync_type)
        return result
    finally:
        await collector.cleanup()