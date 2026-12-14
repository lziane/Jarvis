"""
GPU_IA Memory Manager
SQLite-based persistence with FTS5 for full-text search.
Separate namespaces per mode (conversation, secretaire).

Schema per V1.2 Section 30:
- accounts, messages, threads, folders, message_folders
- attachments, classifications, categories
- tasks, events, action_proposals, approvals
- sync_runs, checkpoints, audit_log
- conversations (GPU_IA chat history)
"""
import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime, timezone

from .config import config


logger = logging.getLogger(__name__)

# Current schema version for migrations
SCHEMA_VERSION = 2


class MemoryManager:
    """
    Manages persistent memory with SQLite + FTS5.
    Separate namespaces for different modes.
    Full schema per V1.2 Section 30.
    """

    def __init__(self):
        self._db_path = Path(config.paths['data']) / "gpu_ia.db"
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_database()
        self._run_migrations()

    def _init_database(self) -> None:
        """Initialize complete database schema per V1.2."""
        with self._get_conn() as conn:
            # ============================================================
            # SCHEMA VERSION TABLE
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS schema_version (
                    version INTEGER PRIMARY KEY,
                    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # ============================================================
            # ACCOUNTS - Email/Calendar accounts
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    type TEXT NOT NULL,              -- 'gmail', 'zimbra', 'calendar'
                    email TEXT NOT NULL,             -- Account identifier
                    display_name TEXT,               -- User-visible name
                    auth_method TEXT,                -- 'oauth', 'password', 'cookie'
                    auth_data TEXT,                  -- Encrypted auth tokens/cookies
                    profile_path TEXT,               -- Playwright profile path
                    sync_enabled BOOLEAN DEFAULT 1,
                    last_sync TIMESTAMP,
                    last_error TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(type, email)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_accounts_type ON accounts(type)")

            # ============================================================
            # FOLDERS/LABELS - Per account
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS folders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    remote_id TEXT NOT NULL,         -- Gmail label ID, Zimbra folder ID
                    name TEXT NOT NULL,              -- Display name
                    parent_id INTEGER,               -- For nested folders
                    type TEXT,                       -- 'inbox', 'sent', 'drafts', 'trash', 'spam', 'archive', 'custom'
                    message_count INTEGER DEFAULT 0,
                    unread_count INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE,
                    FOREIGN KEY (parent_id) REFERENCES folders(id) ON DELETE SET NULL,
                    UNIQUE(account_id, remote_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_account ON folders(account_id)")

            # ============================================================
            # THREADS/CONVERSATIONS - Message threads
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS threads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    remote_thread_id TEXT NOT NULL,  -- Gmail thread ID, Zimbra conversation ID
                    subject TEXT,
                    participant_emails TEXT,         -- JSON array of emails
                    message_count INTEGER DEFAULT 0,
                    first_message_date TIMESTAMP,
                    last_message_date TIMESTAMP,
                    labels TEXT,                     -- JSON array of folder/label IDs
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE,
                    UNIQUE(account_id, remote_thread_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_threads_account ON threads(account_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_threads_dates ON threads(last_message_date DESC)")

            # ============================================================
            # MESSAGES - Individual emails
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    thread_id INTEGER,               -- Nullable for standalone messages
                    remote_id TEXT NOT NULL,         -- Gmail message ID, Zimbra message ID
                    remote_thread_id TEXT,           -- For linking without thread record

                    -- Headers
                    subject TEXT,
                    from_email TEXT,
                    from_name TEXT,
                    to_emails TEXT,                  -- JSON array
                    cc_emails TEXT,                  -- JSON array
                    bcc_emails TEXT,                 -- JSON array
                    reply_to TEXT,
                    in_reply_to TEXT,                -- Message-ID being replied to
                    message_references TEXT,         -- JSON array of Message-IDs

                    -- Dates (stored in UTC, original TZ preserved)
                    sent_at TIMESTAMP,               -- When sent (UTC)
                    received_at TIMESTAMP,           -- When received (UTC)
                    sent_at_tz TEXT,                 -- Original timezone (IANA)
                    received_at_tz TEXT,             -- Original timezone (IANA)

                    -- Content
                    body_text TEXT,                  -- Plain text body
                    body_html TEXT,                  -- HTML body
                    raw_source TEXT,                 -- Full raw MIME if available
                    size_bytes INTEGER,

                    -- Status
                    is_read BOOLEAN DEFAULT 0,
                    is_starred BOOLEAN DEFAULT 0,
                    is_draft BOOLEAN DEFAULT 0,
                    is_sent BOOLEAN DEFAULT 0,       -- True for messages in Sent folder
                    has_attachments BOOLEAN DEFAULT 0,

                    -- Classification (populated by Agent Secrétaire)
                    importance TEXT,                 -- 'high', 'normal', 'low'
                    urgency TEXT,                    -- 'high', 'normal', 'low'
                    confidence REAL,                 -- 0.0-1.0
                    status TEXT,                     -- 'new', 'processed', 'archived', 'trashed'

                    -- Tracking
                    first_seen_local_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,  -- Key for 30-day rule
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE,
                    FOREIGN KEY (thread_id) REFERENCES threads(id) ON DELETE SET NULL,
                    UNIQUE(account_id, remote_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_account ON messages(account_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_dates ON messages(received_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_first_seen ON messages(first_seen_local_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_classification ON messages(importance, urgency)")

            # ============================================================
            # MESSAGE_FOLDERS - Many-to-many relationship
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS message_folders (
                    message_id INTEGER NOT NULL,
                    folder_id INTEGER NOT NULL,
                    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (message_id, folder_id),
                    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE,
                    FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE CASCADE
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_message_folders_folder ON message_folders(folder_id)")

            # ============================================================
            # ATTACHMENTS - File attachments
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS attachments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id INTEGER NOT NULL,
                    filename TEXT NOT NULL,
                    content_type TEXT,               -- MIME type
                    content_type_detected TEXT,      -- Actual detected type
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,            -- For deduplication
                    file_path TEXT,                  -- Local storage path
                    quarantine_path TEXT,            -- If quarantined

                    -- Security analysis
                    security_status TEXT DEFAULT 'pending',  -- 'pending', 'safe', 'quarantined', 'error'
                    security_details TEXT,           -- JSON with scan results
                    extension_valid BOOLEAN,
                    mime_valid BOOLEAN,
                    signature_valid BOOLEAN,
                    double_extension BOOLEAN,

                    -- Extraction
                    extracted_text TEXT,             -- Extracted text content
                    extracted_metadata TEXT,         -- JSON with document metadata
                    ocr_text TEXT,                   -- OCR result if image/PDF
                    extraction_status TEXT DEFAULT 'pending',  -- 'pending', 'completed', 'failed', 'skipped'
                    extraction_error TEXT,

                    -- Tracking
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    processed_at TIMESTAMP,
                    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_attachments_message ON attachments(message_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_attachments_sha256 ON attachments(sha256)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_attachments_security ON attachments(security_status)")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_attachments_sha256_unique ON attachments(sha256) WHERE sha256 IS NOT NULL")

            # ============================================================
            # CATEGORIES - Dynamic categories
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    description TEXT,
                    color TEXT,                      -- Hex color for UI
                    icon TEXT,                       -- Icon identifier
                    rule TEXT,                       -- Classification rule (natural language or structured)
                    rule_type TEXT,                  -- 'natural', 'structured', 'manual'
                    is_system BOOLEAN DEFAULT 0,     -- System categories (non-deletable)
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # ============================================================
            # CLASSIFICATIONS - Message -> Category mapping
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS classifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id INTEGER NOT NULL,
                    category_id INTEGER NOT NULL,
                    confidence REAL NOT NULL,        -- 0.0-1.0
                    source TEXT DEFAULT 'auto',      -- 'auto', 'manual', 'rule', 'user_correction'
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE,
                    FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE,
                    UNIQUE(message_id, category_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_classifications_message ON classifications(message_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_classifications_category ON classifications(category_id)")

            # ============================================================
            # TASKS - Extracted tasks from messages
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id INTEGER NOT NULL,
                    account_id INTEGER NOT NULL,

                    -- Task details
                    title TEXT NOT NULL,
                    description TEXT,
                    source_text TEXT,                -- Exact excerpt from message

                    -- Dates
                    due_date TIMESTAMP,              -- Due date (UTC)
                    due_date_tz TEXT,                -- Original timezone
                    start_date TIMESTAMP,            -- Start date if applicable
                    completed_at TIMESTAMP,          -- When marked complete

                    -- Status
                    status TEXT DEFAULT 'pending',   -- 'pending', 'in_progress', 'completed', 'cancelled', 'deferred'
                    priority TEXT DEFAULT 'normal',  -- 'high', 'normal', 'low'
                    confidence REAL,                 -- 0.0-1.0
                    is_recurring BOOLEAN DEFAULT 0,
                    recurrence_rule TEXT,            -- RRULE if recurring

                    -- Calendar integration
                    calendar_event_id INTEGER,       -- Link to events table
                    calendar_sync_status TEXT,       -- 'synced', 'pending', 'failed', 'unsynced'

                    -- Tracking
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_message ON tasks(message_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_account ON tasks(account_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_due_date ON tasks(due_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")

            # ============================================================
            # EVENTS - Calendar events
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    remote_id TEXT,                  -- Google Calendar event ID
                    remote_ical_uid TEXT,            -- iCal UID for recurrence

                    -- Event details
                    summary TEXT NOT NULL,
                    description TEXT,
                    location TEXT,

                    -- Time (UTC stored, original TZ preserved)
                    start_at TIMESTAMP NOT NULL,
                    end_at TIMESTAMP NOT NULL,
                    start_at_tz TEXT,
                    end_at_tz TEXT,
                    all_day BOOLEAN DEFAULT 0,

                    -- Recurrence
                    is_recurring BOOLEAN DEFAULT 0,
                    recurrence_rule TEXT,            -- RRULE
                    recurrence_exception TEXT,       -- EXDATE
                    recurring_master_id INTEGER,     -- Points to master event

                    -- Attendees
                    organizer_email TEXT,
                    organizer_name TEXT,
                    attendees TEXT,                  -- JSON array

                    -- Status
                    status TEXT DEFAULT 'confirmed', -- 'confirmed', 'tentative', 'cancelled'
                    transparency TEXT,               -- 'opaque', 'transparent'
                    visibility TEXT,                 -- 'default', 'public', 'private', 'confidential'

                    -- Source tracking
                    source_message_id INTEGER,       -- Message that created/updated this
                    source_type TEXT,                -- 'gmail', 'zimbra', 'manual', 'agent'

                    -- Sync tracking
                    last_synced_at TIMESTAMP,
                    etag TEXT,                       -- For change detection
                    sync_status TEXT DEFAULT 'synced',  -- 'synced', 'pending', 'failed', 'deleted_remote'

                    -- Tracking
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE,
                    FOREIGN KEY (source_message_id) REFERENCES messages(id) ON DELETE SET NULL,
                    FOREIGN KEY (recurring_master_id) REFERENCES events(id) ON DELETE SET NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_account ON events(account_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_dates ON events(start_at, end_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_remote ON events(remote_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_recurring ON events(recurring_master_id)")

            # ============================================================
            # ACTION_PROPOSALS - Proposed actions awaiting approval
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS action_proposals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action_id TEXT NOT NULL UNIQUE,  -- UUID from state machine
                    action_type TEXT NOT NULL,       -- 'gmail_send', 'calendar_write', etc.
                    account_id INTEGER,
                    payload TEXT NOT NULL,           -- JSON payload
                    payload_hash TEXT NOT NULL,      -- SHA-256 for tamper detection
                    description TEXT,                -- Human-readable description

                    -- State (mirrors state machine)
                    state TEXT DEFAULT 'planned',    -- 'planned', 'approval_pending', 'approved', 'running', 'success', 'failed', 'verified', 'cancelled', 'expired'

                    -- Approval
                    approved_at TIMESTAMP,
                    approved_by TEXT,                -- 'user'
                    expires_at TIMESTAMP,            -- Approval expiry

                    -- Execution
                    executed_at TIMESTAMP,
                    result TEXT,                     -- JSON result
                    error TEXT,
                    retry_count INTEGER DEFAULT 0,

                    -- Verification
                    verified_at TIMESTAMP,
                    verification_result TEXT,        -- JSON

                    -- Tracking
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE SET NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_action_proposals_state ON action_proposals(state)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_action_proposals_account ON action_proposals(account_id)")

            # ============================================================
            # APPROVALS - User approvals log
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action_proposal_id INTEGER NOT NULL,
                    approved BOOLEAN NOT NULL,
                    payload_snapshot TEXT,           -- JSON of what was approved
                    approved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (action_proposal_id) REFERENCES action_proposals(id) ON DELETE CASCADE
                )
            """)

            # ============================================================
            # SYNC_RUNS - Synchronization history
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sync_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,            -- 'gmail', 'zimbra', 'calendar'
                    account_id INTEGER NOT NULL,
                    sync_type TEXT NOT NULL,         -- 'initial', 'incremental', 'catchup', 'manual'
                    status TEXT NOT NULL,            -- 'running', 'success', 'partial', 'failed', 'cancelled'
                    items_new INTEGER DEFAULT 0,
                    items_updated INTEGER DEFAULT 0,
                    items_deleted INTEGER DEFAULT 0,
                    items_errors INTEGER DEFAULT 0,
                    cursor_before TEXT,
                    cursor_after TEXT,
                    error TEXT,
                    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    completed_at TIMESTAMP,
                    duration_ms INTEGER,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sync_runs_account ON sync_runs(account_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sync_runs_source ON sync_runs(source)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sync_runs_started ON sync_runs(started_at DESC)")

            # ============================================================
            # CHECKPOINTS - Sync cursors for resume
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS checkpoints (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,            -- 'gmail', 'zimbra', 'calendar'
                    account_id INTEGER NOT NULL,
                    cursor TEXT,                     -- Sync cursor/token
                    last_sync TIMESTAMP,
                    status TEXT,                     -- 'success', 'partial', 'failed'
                    items_processed INTEGER,
                    error TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_checkpoints_source_account ON checkpoints(source, account_id, created_at DESC)")

            # ============================================================
            # AUDIT_LOG - Security and operation audit trail
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    component TEXT NOT NULL,         -- 'router', 'inference', 'gmail', 'zimbra', 'calendar', 'attachments', 'memory', 'backup', 'security'
                    action TEXT NOT NULL,            -- Action performed
                    account_id INTEGER,              -- Related account
                    message_id INTEGER,              -- Related message
                    action_proposal_id INTEGER,      -- Related action
                    result TEXT,                     -- 'success', 'failed', 'blocked', 'warning'
                    details TEXT,                    -- JSON details (sanitized)
                    ip_address TEXT,                 -- If applicable
                    user_agent TEXT,                 -- If applicable
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE SET NULL,
                    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE SET NULL,
                    FOREIGN KEY (action_proposal_id) REFERENCES action_proposals(id) ON DELETE SET NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_timestamp ON audit_log(timestamp DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_component ON audit_log(component)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_action ON audit_log(action)")

            # ============================================================
            # CONVERSATIONS - GPU_IA chat history (existing)
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    namespace TEXT NOT NULL,
                    role TEXT NOT NULL,              -- 'user', 'assistant', 'system'
                    content TEXT NOT NULL,
                    metadata TEXT,                   -- JSON metadata
                    tokens INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    first_seen_local_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_conversations_namespace_time ON conversations(namespace, created_at DESC)")

            # FTS5 for conversations
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts
                USING fts5(
                    namespace, role, content,
                    content='conversations', content_rowid='id'
                )
            """)
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS conversations_ai AFTER INSERT ON conversations BEGIN
                    INSERT INTO conversations_fts(rowid, namespace, role, content)
                    VALUES (new.id, new.namespace, new.role, new.content);
                END
            """)
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS conversations_ad AFTER DELETE ON conversations BEGIN
                    INSERT INTO conversations_fts(conversations_fts, rowid, namespace, role, content)
                    VALUES ('delete', old.id, old.namespace, old.role, old.content);
                END
            """)
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS conversations_au AFTER UPDATE ON conversations BEGIN
                    INSERT INTO conversations_fts(conversations_fts, rowid, namespace, role, content)
                    VALUES ('delete', old.id, old.namespace, old.role, old.content);
                    INSERT INTO conversations_fts(rowid, namespace, role, content)
                    VALUES (new.id, new.namespace, new.role, new.content);
                END
            """)

            # ============================================================
            # MESSAGES FTS5 - Full-text search for messages
            # ============================================================
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts
                USING fts5(
                    account_id, subject, from_email, to_emails, body_text,
                    content='messages', content_rowid='id',
                    tokenize='porter unicode61'
                )
            """)
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
                    INSERT INTO messages_fts(rowid, account_id, subject, from_email, to_emails, body_text)
                    VALUES (new.id, new.account_id, new.subject, new.from_email, new.to_emails, new.body_text);
                END
            """)
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
                    INSERT INTO messages_fts(messages_fts, rowid, account_id, subject, from_email, to_emails, body_text)
                    VALUES ('delete', old.id, old.account_id, old.subject, old.from_email, old.to_emails, old.body_text);
                END
            """)
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
                    INSERT INTO messages_fts(messages_fts, rowid, account_id, subject, from_email, to_emails, body_text)
                    VALUES ('delete', old.id, old.account_id, old.subject, old.from_email, old.to_emails, old.body_text);
                    INSERT INTO messages_fts(rowid, account_id, subject, from_email, to_emails, body_text)
                    VALUES (new.id, new.account_id, new.subject, new.from_email, new.to_emails, new.body_text);
                END
            """)

            # ============================================================
            # METADATA - Key-value storage per namespace
            # ============================================================
            conn.execute("""
                CREATE TABLE IF NOT EXISTS metadata (
                    namespace TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (namespace, key)
                )
            """)

            # Set schema version
            conn.execute("INSERT OR REPLACE INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))

            conn.commit()
            logger.info(f"Database initialized with full schema v{SCHEMA_VERSION}: {self._db_path}")

    def _run_migrations(self) -> None:
        """Run schema migrations if needed."""
        with self._get_conn() as conn:
            # Get the maximum version (in case multiple rows exist)
            row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
            current_version = row[0] if row and row[0] is not None else 0

            # Always clean up old version rows first
            conn.execute("DELETE FROM schema_version WHERE version < ?", (SCHEMA_VERSION,))

            if current_version < 2:
                logger.info(f"Migrating database from v{current_version} to v2")
                # v2: Add has_attachments column to messages table
                try:
                    conn.execute("ALTER TABLE messages ADD COLUMN has_attachments BOOLEAN DEFAULT 0")
                except Exception as e:
                    logger.debug(f"Migration v2 (has_attachments): {e}")
                conn.execute("INSERT OR REPLACE INTO schema_version (version) VALUES (2)")
                conn.commit()
                logger.info("Migration to v2 complete")
                current_version = 2

            if current_version < SCHEMA_VERSION:
                logger.info(f"Migrating database from v{current_version} to v{SCHEMA_VERSION}")
                # Future migrations would go here
                conn.execute("INSERT OR REPLACE INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
                conn.commit()
                logger.info(f"Migration to v{SCHEMA_VERSION} complete")

    @contextmanager
    def _get_conn(self):
        """Get database connection with row factory."""
        conn = sqlite3.connect(self._db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    async def store(self,
                    namespace: str,
                    role: str,
                    content: str,
                    metadata: Optional[Dict] = None,
                    tokens: Optional[int] = None) -> int:
        """Store a conversation entry."""
        with self._get_conn() as conn:
            cursor = conn.execute("""
                INSERT INTO conversations (namespace, role, content, metadata, tokens)
                VALUES (?, ?, ?, ?, ?)
            """, (namespace, role, content, json.dumps(metadata) if metadata else None, tokens))
            return cursor.lastrowid

    async def get_recent(self,
                         namespace: str,
                         limit: int = 50,
                         before_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Get recent conversation entries."""
        with self._get_conn() as conn:
            if before_id:
                rows = conn.execute("""
                    SELECT * FROM conversations
                    WHERE namespace = ? AND id < ?
                    ORDER BY created_at DESC LIMIT ?
                """, (namespace, before_id, limit)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT * FROM conversations
                    WHERE namespace = ?
                    ORDER BY created_at DESC LIMIT ?
                """, (namespace, limit)).fetchall()

            return [dict(row) for row in reversed(rows)]

    async def search(self,
                     namespace: str,
                     query: str,
                     limit: int = 20) -> List[Dict[str, Any]]:
        """Full-text search using FTS5."""
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT c.*, bm25(conversations_fts) as rank
                FROM conversations c
                JOIN conversations_fts ON conversations_fts.rowid = c.id
                WHERE conversations_fts MATCH ? AND c.namespace = ?
                ORDER BY rank LIMIT ?
            """, (query, namespace, limit)).fetchall()

            return [dict(row) for row in rows]

    async def get_by_id(self, table: str, criteria: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Get row by criteria from specified table."""
        with self._get_conn() as conn:
            where_clause = " AND ".join([f"{k} = ?" for k in criteria.keys()])
            values = list(criteria.values())
            row = conn.execute(f"SELECT * FROM {table} WHERE {where_clause}", values).fetchone()
            return dict(row) if row else None

    async def get_conversation_by_id(self, entry_id: int) -> Optional[Dict[str, Any]]:
        """Get conversation entry by ID."""
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (entry_id,)).fetchone()
            return dict(row) if row else None

    async def get_message_by_remote_id(self, account_id: int, remote_id: str) -> Optional[Dict[str, Any]]:
        """Get message by account_id and remote_id (for deduplication)."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM messages WHERE account_id = ? AND remote_id = ?",
                (account_id, remote_id)
            ).fetchone()
            return dict(row) if row else None

    async def get_account_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        """Get account by email."""
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE email = ?", (email,)).fetchone()
            return dict(row) if row else None

    async def execute(self, query: str, params: tuple = ()) -> int:
        """Execute a write query and return lastrowid."""
        with self._get_conn() as conn:
            cursor = conn.execute(query, params)
            conn.commit()
            return cursor.lastrowid

    async def delete_old_entries(self, namespace: str, days: int) -> int:
        """Delete entries older than specified days (for retention)."""
        with self._get_conn() as conn:
            cursor = conn.execute("""
                DELETE FROM conversations
                WHERE namespace = ? AND created_at < datetime('now', ?)
            """, (namespace, f'-{days} days'))
            return cursor.rowcount

    async def archive_old_entries(self,
                                  namespace: str,
                                  days: int,
                                  archive_path: str) -> int:
        """Archive old entries to separate storage (poubelle)."""
        archive_dir = Path(archive_path)
        archive_dir.mkdir(parents=True, exist_ok=True)

        with self._get_conn() as conn:
            # Get entries to archive
            rows = conn.execute("""
                SELECT * FROM conversations
                WHERE namespace = ? AND created_at < datetime('now', ?)
                ORDER BY created_at
            """, (namespace, f'-{days} days')).fetchall()

            if not rows:
                return 0

            # Write to archive file (JSONL)
            archive_file = archive_dir / f"{namespace}_archive_{datetime.now().strftime('%Y%m%d')}.jsonl"
            with open(archive_file, 'w', encoding='utf-8') as f:
                for row in rows:
                    f.write(json.dumps(dict(row), ensure_ascii=False) + '\n')

            # Delete from main table (triggers handle FTS)
            ids = [row['id'] for row in rows]
            placeholders = ','.join('?' * len(ids))
            conn.execute(f"DELETE FROM conversations WHERE id IN ({placeholders})", ids)

            logger.info(f"Archived {len(rows)} entries from {namespace} to {archive_file}")
            return len(rows)

    # Metadata operations
    async def set_metadata(self, namespace: str, key: str, value: Any) -> None:
        """Set metadata key-value."""
        with self._get_conn() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO metadata (namespace, key, value, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            """, (namespace, key, json.dumps(value) if not isinstance(value, str) else value))

    async def get_metadata(self, namespace: str, key: str, default: Any = None) -> Any:
        """Get metadata value."""
        with self._get_conn() as conn:
            row = conn.execute("""
                SELECT value FROM metadata WHERE namespace = ? AND key = ?
            """, (namespace, key)).fetchone()
            if row:
                try:
                    return json.loads(row['value'])
                except json.JSONDecodeError:
                    return row['value']
            return default

    # Checkpoint operations for sync
    async def save_checkpoint(self,
                              source: str,
                              account: str,
                              cursor: Optional[str],
                              status: str,
                              items_processed: int = 0,
                              error: Optional[str] = None) -> int:
        """Save sync checkpoint. Account can be email string or account_id."""
        with self._get_conn() as conn:
            # Resolve account to account_id
            if isinstance(account, str) and '@' in account:
                row = conn.execute("SELECT id FROM accounts WHERE email = ?", (account,)).fetchone()
                if row:
                    account_id = row[0]
                else:
                    # Create account if not exists
                    cursor_obj = conn.execute(
                        "INSERT INTO accounts (type, email, display_name, auth_method, sync_enabled) VALUES (?, ?, ?, 'oauth', 1)",
                        (source, account, account)
                    )
                    account_id = cursor_obj.lastrowid
            else:
                account_id = int(account)

            cursor_obj = conn.execute("""
                INSERT INTO checkpoints (source, account_id, cursor, last_sync, status, items_processed, error)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
            """, (source, account_id, cursor, status, items_processed, error))
            return cursor_obj.lastrowid

    async def get_latest_checkpoint(self, source: str, account: str) -> Optional[Dict[str, Any]]:
        """Get latest checkpoint for a source/account."""
        import json
        with self._get_conn() as conn:
            # Resolve account to account_id
            if isinstance(account, str) and '@' in account:
                row = conn.execute("SELECT id, email FROM accounts WHERE email = ?", (account,)).fetchone()
                if not row:
                    return None
                account_id = row[0]
                account_email = row[1]
            else:
                account_id = int(account)
                # Get email for return
                row = conn.execute("SELECT email FROM accounts WHERE id = ?", (account_id,)).fetchone()
                account_email = row[0] if row else ""

            row = conn.execute("""
                SELECT * FROM checkpoints
                WHERE source = ? AND account_id = ?
                ORDER BY created_at DESC LIMIT 1
            """, (source, account_id)).fetchone()

            if not row:
                return None

            result = dict(row)
            result["account_email"] = account_email
            result["account_id"] = account_id

            # Parse cursor JSON to get extended fields
            if result.get("cursor"):
                try:
                    cursor_data = json.loads(result["cursor"])
                    result["last_message_id"] = cursor_data.get("last_message_id")
                    result["last_folder"] = cursor_data.get("last_folder")
                    result["folders_processed"] = cursor_data.get("folders_processed", [])
                    result["metadata"] = cursor_data.get("metadata", {})
                except json.JSONDecodeError:
                    pass

            # Map last_sync to last_sync_time for compatibility
            if result.get("last_sync"):
                result["last_sync_time"] = result["last_sync"]

            return result

    def get_stats(self) -> Dict[str, Any]:
        """Get memory statistics."""
        with self._get_conn() as conn:
            stats = {}

            # Total entries per namespace
            rows = conn.execute("""
                SELECT namespace, COUNT(*) as count,
                       MIN(created_at) as oldest, MAX(created_at) as newest
                FROM conversations GROUP BY namespace
            """).fetchall()
            stats['namespaces'] = {row['namespace']: dict(row) for row in rows}

            # Database size
            stats['db_size_mb'] = self._db_path.stat().st_size / (1024 * 1024)

            # FTS status
            try:
                row = conn.execute("SELECT count(*) as count FROM conversations_fts").fetchone()
                stats['fts_entries'] = row['count']
            except:
                stats['fts_entries'] = 0

            return stats

    async def vacuum(self) -> None:
        """Vacuum database to reclaim space."""
        with self._get_conn() as conn:
            conn.execute("VACUUM")
        logger.info("Database vacuumed")

    async def integrity_check(self) -> bool:
        """Run integrity check on database."""
        with self._get_conn() as conn:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            result = row[0] == 'ok'
            if not result:
                logger.error(f"Integrity check failed: {row[0]}")
            return result


# Global memory manager instance
memory_manager = MemoryManager()