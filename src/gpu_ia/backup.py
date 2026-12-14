"""
GPU_IA Backup System
Three-generation sliding daily backups with local encryption.
Per V1.2 Section 33.
"""
import asyncio
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import config
from .memory import memory_manager
from .error_handler import error_handler
from .exceptions import BackupError, BackupVerificationError, RestoreError
from .logging_config import get_logger


logger = get_logger("backup")


@dataclass
class BackupManifest:
    """Backup manifest with metadata and checksums."""
    backup_id: str
    generation: int  # 1, 2, 3
    created_at: datetime
    schema_version: int

    # File listings with SHA-256
    files: Dict[str, str] = field(default_factory=dict)  # relative_path -> sha256

    # Database info
    db_page_count: int = 0
    db_size_bytes: int = 0
    db_checksum: str = ""

    # Counts
    messages_count: int = 0
    attachments_count: int = 0
    events_count: int = 0
    tasks_count: int = 0

    # Verification
    verified_at: Optional[datetime] = None
    verification_status: str = "pending"  # 'pending', 'verified', 'failed'
    verification_error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "backup_id": self.backup_id,
            "generation": self.generation,
            "created_at": self.created_at.isoformat(),
            "schema_version": self.schema_version,
            "files": self.files,
            "db_page_count": self.db_page_count,
            "db_size_bytes": self.db_size_bytes,
            "db_checksum": self.db_checksum,
            "messages_count": self.messages_count,
            "attachments_count": self.attachments_count,
            "events_count": self.events_count,
            "tasks_count": self.tasks_count,
            "verified_at": self.verified_at.isoformat() if self.verified_at else None,
            "verification_status": self.verification_status,
            "verification_error": self.verification_error
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'BackupManifest':
        manifest = cls(
            backup_id=data["backup_id"],
            generation=data["generation"],
            created_at=datetime.fromisoformat(data["created_at"]),
            schema_version=data["schema_version"],
            files=data.get("files", {}),
            db_page_count=data.get("db_page_count", 0),
            db_size_bytes=data.get("db_size_bytes", 0),
            db_checksum=data.get("db_checksum", ""),
            messages_count=data.get("messages_count", 0),
            attachments_count=data.get("attachments_count", 0),
            events_count=data.get("events_count", 0),
            tasks_count=data.get("tasks_count", 0),
            verification_status=data.get("verification_status", "pending"),
            verification_error=data.get("verification_error")
        )
        if data.get("verified_at"):
            manifest.verified_at = datetime.fromisoformat(data["verified_at"])
        return manifest


class BackupManager:
    """
    Manages three-generation sliding daily backups.

    Features per V1.2:
    - Three generations (J1, J2, J3 sliding)
    - Consistent SQLite backup (using backup API)
    - Manifest with SHA-256 checksums
    - PRAGMA integrity_check verification
    - Reference consistency checks
    - Attachment presence verification
    - Local encryption (Fernet)
    - Key stored locally with Windows permissions
    - No manual password per backup
    - Monthly restore test in isolated directory
    """

    def __init__(self):
        self.backup_dir = Path(config.paths['backups'])
        self.backup_dir.mkdir(parents=True, exist_ok=True)

        self.data_dir = Path(config.paths['data'])
        self.db_path = self.data_dir / "gpu_ia.db"
        self.attachments_dir = Path(config.paths['attachments'])

        # Encryption key management
        self._key_path = self.backup_dir / ".backup_key"
        self._fernet = None
        self._init_encryption()

        # Current generation tracking
        self._current_generation = 0
        self._load_generation_state()

    def _init_encryption(self):
        """Initialize or load encryption key."""
        from cryptography.fernet import Fernet

        if self._key_path.exists():
            with open(self._key_path, 'rb') as f:
                key = f.read()
        else:
            key = Fernet.generate_key()
            # Save with restricted permissions
            with open(self._key_path, 'wb') as f:
                f.write(key)
            # Set restrictive permissions (Windows)
            try:
                import stat
                os.chmod(self._key_path, stat.S_IRUSR | stat.S_IWUSR)  # 600
            except Exception:
                pass

        self._fernet = Fernet(key)
        logger.info("Backup encryption initialized")

    def _load_generation_state(self):
        """Load current generation from existing backups."""
        manifests = list(self.backup_dir.glob("manifest_gen*.json"))
        if manifests:
            # Find highest generation number
            gens = []
            for m in manifests:
                try:
                    gen = int(m.stem.replace("manifest_gen", ""))
                    gens.append(gen)
                except ValueError:
                    pass
            if gens:
                self._current_generation = max(gens)
        logger.info(f"Backup generation state loaded: current={self._current_generation}")

    def _next_generation(self) -> int:
        """Get next generation number (1-3 sliding)."""
        self._current_generation = (self._current_generation % 3) + 1
        return self._current_generation

    def _compute_sha256(self, file_path: Path) -> str:
        """Compute SHA-256 of file."""
        sha256 = hashlib.sha256()
        with open(file_path, 'rb') as f:
            for chunk in iter(lambda: f.read(8192), b''):
                sha256.update(chunk)
        return sha256.hexdigest()

    def _encrypt_file(self, source: Path, dest: Path) -> str:
        """Encrypt file and return SHA-256 of encrypted content."""
        with open(source, 'rb') as f:
            data = f.read()

        encrypted = self._fernet.encrypt(data)
        sha256 = hashlib.sha256(encrypted).hexdigest()

        with open(dest, 'wb') as f:
            f.write(encrypted)

        return sha256

    def _decrypt_file(self, source: Path, dest: Path) -> bool:
        """Decrypt file. Returns True on success."""
        try:
            with open(source, 'rb') as f:
                encrypted = f.read()
            data = self._fernet.decrypt(encrypted)
            with open(dest, 'wb') as f:
                f.write(data)
            return True
        except Exception as e:
            logger.error(f"Decryption failed: {e}")
            return False

    async def create_backup(self) -> BackupManifest:
        """
        Create a new backup (next generation).
        Returns the manifest.
        """
        generation = self._next_generation()
        now = datetime.now(timezone.utc)
        backup_id = f"backup_{generation}_{now.strftime('%Y%m%d_%H%M%S')}"
        backup_path = self.backup_dir / backup_id
        backup_path.mkdir(parents=True, exist_ok=True)

        logger.info(f"Creating backup generation {generation}: {backup_id}")

        manifest = BackupManifest(
            backup_id=backup_id,
            generation=generation,
            created_at=now,
            schema_version=1  # Current schema version
        )

        try:
            # 1. Backup database using SQLite backup API (consistent)
            db_backup_path = backup_path / "gpu_ia.db"
            await self._backup_database(db_backup_path)

            # Compute database checksum
            manifest.db_checksum = self._compute_sha256(db_backup_path)
            manifest.db_size_bytes = db_backup_path.stat().st_size

            # Get page count
            with sqlite3.connect(str(db_backup_path)) as conn:
                row = conn.execute("PRAGMA page_count").fetchone()
                manifest.db_page_count = row[0] if row else 0

            # 2. Backup attachments (encrypt each)
            attachments_backup = backup_path / "attachments"
            attachments_backup.mkdir(parents=True, exist_ok=True)

            if self.attachments_dir.exists():
                for attachment_file in self.attachments_dir.rglob("*"):
                    if attachment_file.is_file():
                        rel_path = attachment_file.relative_to(self.attachments_dir)
                        dest = attachments_backup / rel_path
                        dest.parent.mkdir(parents=True, exist_ok=True)

                        sha256 = self._encrypt_file(attachment_file, dest)
                        manifest.files[f"attachments/{rel_path}"] = sha256
                        manifest.attachments_count += 1

            # 3. Get counts from database
            await self._populate_counts(manifest)

            # 4. Save manifest (both in backup dir and backup subdirectory)
            manifest_path = backup_path / f"manifest_gen{generation}.json"
            with open(manifest_path, 'w', encoding='utf-8') as f:
                json.dump(manifest.to_dict(), f, indent=2)

            # Also save in backup_dir for easy listing
            manifest_path_dir = self.backup_dir / f"manifest_gen{generation}.json"
            with open(manifest_path_dir, 'w', encoding='utf-8') as f:
                json.dump(manifest.to_dict(), f, indent=2)

            # 5. Verify backup
            await self._verify_backup(backup_path, manifest)

            # 6. Rotate: remove oldest generation if we have 3
            await self._rotate_backups(generation)

            logger.info(f"Backup {backup_id} created and verified successfully")
            return manifest

        except Exception as e:
            # Cleanup on failure
            if backup_path.exists():
                shutil.rmtree(backup_path, ignore_errors=True)
            logger.error(f"Backup creation failed: {e}")
            raise BackupError(f"Backup creation failed: {e}")

    async def _backup_database(self, dest_path: Path):
        """Create consistent database backup using SQLite backup API."""
        # Use SQLite's backup API for consistent backup
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, self._sqlite_backup, dest_path)

    def _sqlite_backup(self, dest_path: Path):
        """Synchronous SQLite backup."""
        source = sqlite3.connect(str(self.db_path))
        dest = sqlite3.connect(str(dest_path))
        try:
            source.backup(dest)
        finally:
            dest.close()
            source.close()

    async def _populate_counts(self, manifest: BackupManifest):
        """Populate manifest with database counts."""
        with sqlite3.connect(str(self.db_path)) as conn:
            # Messages
            row = conn.execute("SELECT COUNT(*) FROM messages").fetchone()
            manifest.messages_count = row[0] if row else 0

            # Events
            row = conn.execute("SELECT COUNT(*) FROM events").fetchone()
            manifest.events_count = row[0] if row else 0

            # Tasks
            row = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()
            manifest.tasks_count = row[0] if row else 0

    async def _verify_backup(self, backup_path: Path, manifest: BackupManifest):
        """Verify backup integrity."""
        logger.info(f"Verifying backup: {manifest.backup_id}")

        try:
            # 1. Verify manifest checksums
            for rel_path, expected_sha256 in manifest.files.items():
                file_path = backup_path / rel_path
                if not file_path.exists():
                    raise BackupVerificationError(f"Missing file: {rel_path}")

                actual_sha256 = self._compute_sha256(file_path)
                if actual_sha256 != expected_sha256:
                    raise BackupVerificationError(f"Checksum mismatch: {rel_path}")

            # 2. Verify database integrity
            db_path = backup_path / "gpu_ia.db"
            with sqlite3.connect(str(db_path)) as conn:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                if row[0] != 'ok':
                    raise BackupVerificationError(f"Integrity check failed: {row[0]}")

                # 3. Verify reference consistency
                # Check foreign keys
                row = conn.execute("PRAGMA foreign_key_check").fetchall()
                if row:
                    raise BackupVerificationError(f"Foreign key violations: {row}")

                # 4. Verify counts match
                row = conn.execute("SELECT COUNT(*) FROM messages").fetchone()
                actual_messages = row[0] if row else 0
                if actual_messages != manifest.messages_count:
                    raise BackupVerificationError(
                        f"Message count mismatch: manifest={manifest.messages_count}, actual={actual_messages}"
                    )

            # 5. Verify attachments can be decrypted
            attachments_backup = backup_path / "attachments"
            if attachments_backup.exists():
                for attachment_file in attachments_backup.rglob("*"):
                    if attachment_file.is_file():
                        with tempfile.NamedTemporaryFile(delete=False) as tmp:
                            tmp_path = Path(tmp.name)
                        try:
                            if not self._decrypt_file(attachment_file, tmp_path):
                                raise BackupVerificationError(f"Decryption failed: {attachment_file}")
                            tmp_path.unlink()
                        except Exception:
                            if tmp_path.exists():
                                tmp_path.unlink()
                            raise

            manifest.verification_status = "verified"
            manifest.verified_at = datetime.now(timezone.utc)

            # Update manifest file
            manifest_path = backup_path / f"manifest_gen{manifest.generation}.json"
            with open(manifest_path, 'w', encoding='utf-8') as f:
                json.dump(manifest.to_dict(), f, indent=2)

            logger.info(f"Backup verification passed: {manifest.backup_id}")

        except BackupVerificationError:
            raise
        except Exception as e:
            manifest.verification_status = "failed"
            manifest.verification_error = str(e)
            raise BackupVerificationError(f"Verification failed: {e}")

    async def _rotate_backups(self, current_generation: int):
        """Remove oldest generation, keep 3."""
        # Find all generations present
        generations = set()
        for manifest_file in self.backup_dir.glob("manifest_gen*.json"):
            try:
                gen = int(manifest_file.stem.replace("manifest_gen", ""))
                generations.add(gen)
            except ValueError:
                pass

        # If we have more than 3, remove oldest
        if len(generations) > 3:
            oldest = min(generations)
            if oldest != current_generation:
                await self._remove_generation(oldest)

    async def _remove_generation(self, generation: int):
        """Remove a generation backup."""
        # Remove backup directory
        for backup_dir in self.backup_dir.glob(f"backup_{generation}_*"):
            if backup_dir.is_dir():
                shutil.rmtree(backup_dir, ignore_errors=True)
                logger.info(f"Removed old backup generation {generation}: {backup_dir.name}")

        # Remove manifest
        manifest_file = self.backup_dir / f"manifest_gen{generation}.json"
        if manifest_file.exists():
            manifest_file.unlink()

    async def list_backups(self) -> List[BackupManifest]:
        """List all available backups."""
        manifests = []
        for manifest_file in self.backup_dir.glob("manifest_gen*.json"):
            try:
                with open(manifest_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                manifests.append(BackupManifest.from_dict(data))
            except Exception as e:
                logger.error(f"Failed to load manifest {manifest_file}: {e}")

        return sorted(manifests, key=lambda m: m.created_at, reverse=True)

    async def verify_backup(self, backup_id: str) -> BackupManifest:
        """Verify a specific backup."""
        backup_path = self.backup_dir / backup_id
        if not backup_path.exists():
            raise BackupError(f"Backup not found: {backup_id}")

        # Find manifest
        manifest_file = backup_path / f"manifest_gen*.json"
        manifests = list(backup_path.glob("manifest_gen*.json"))
        if not manifests:
            raise BackupError(f"Manifest not found in {backup_id}")

        with open(manifests[0], 'r', encoding='utf-8') as f:
            data = json.load(f)
        manifest = BackupManifest.from_dict(data)

        await self._verify_backup(backup_path, manifest)
        return manifest

    async def restore_backup(
        self,
        backup_id: str,
        restore_dir: Path,
        verify_only: bool = False
    ) -> BackupManifest:
        """
        Restore backup to isolated directory.
        NEVER overwrites active data directly.
        """
        backup_path = self.backup_dir / backup_id
        if not backup_path.exists():
            raise BackupError(f"Backup not found: {backup_id}")

        # Verify first
        manifest = await self.verify_backup(backup_id)

        if verify_only:
            return manifest

        restore_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"Restoring backup {backup_id} to {restore_dir}")

        try:
            # 1. Restore database
            db_src = backup_path / "gpu_ia.db"
            db_dest = restore_dir / "gpu_ia.db"
            self._decrypt_file(db_src, db_dest) if db_src.suffix == '.enc' else shutil.copy2(db_src, db_dest)

            # 2. Restore attachments
            attachments_src = backup_path / "attachments"
            attachments_dest = restore_dir / "attachments"
            if attachments_src.exists():
                for attachment_file in attachments_src.rglob("*"):
                    if attachment_file.is_file():
                        rel_path = attachment_file.relative_to(attachments_src)
                        dest = attachments_dest / rel_path
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        self._decrypt_file(attachment_file, dest)

            # 3. Verify restored database
            with sqlite3.connect(str(db_dest)) as conn:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                if row[0] != 'ok':
                    raise RestoreError(f"Restored database integrity check failed: {row[0]}")

            logger.info(f"Backup {backup_id} restored to {restore_dir}")
            return manifest

        except Exception as e:
            logger.error(f"Restore failed: {e}")
            raise RestoreError(f"Restore failed: {e}")

    async def monthly_restore_test(self) -> Dict[str, Any]:
        """
        Monthly restore test in isolated directory.
        Verifies: integrity, counts, sample messages, attachments, trash, calendar archive.
        """
        test_dir = Path(tempfile.mkdtemp(prefix="gpu_ia_restore_test_"))

        try:
            # Get latest backup
            backups = await self.list_backups()
            if not backups:
                raise RestoreError("No backups available for test")

            latest = backups[0]
            logger.info(f"Starting monthly restore test with backup: {latest.backup_id}")

            manifest = await self.restore_backup(latest.backup_id, test_dir)

            # Run verification checks
            results = {
                "backup_id": latest.backup_id,
                "test_dir": str(test_dir),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "checks": {}
            }

            # Check 1: Database integrity
            db_path = test_dir / "gpu_ia.db"
            with sqlite3.connect(str(db_path)) as conn:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                results["checks"]["integrity"] = row[0] == 'ok'

                # Check 2: Counts
                row = conn.execute("SELECT COUNT(*) FROM messages").fetchone()
                results["checks"]["messages_count"] = row[0] if row else 0
                results["checks"]["messages_match"] = (row[0] if row else 0) == manifest.messages_count

                row = conn.execute("SELECT COUNT(*) FROM events").fetchone()
                results["checks"]["events_count"] = row[0] if row else 0

                row = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()
                results["checks"]["tasks_count"] = row[0] if row else 0

                # Check 3: Sample messages
                rows = conn.execute("""
                    SELECT id, subject, from_email, received_at, status
                    FROM messages ORDER BY received_at DESC LIMIT 5
                """).fetchall()
                results["checks"]["sample_messages"] = [
                    {"id": r[0], "subject": r[1], "from": r[2], "date": r[3], "status": r[4]}
                    for r in rows
                ]

                # Check 4: Trash/poubelle
                row = conn.execute("SELECT COUNT(*) FROM messages WHERE status = 'trashed'").fetchone()
                results["checks"]["trashed_count"] = row[0] if row else 0

                # Check 5: Calendar archive (old events)
                row = conn.execute("""
                    SELECT COUNT(*) FROM events
                    WHERE start_at < datetime('now', '-2 years')
                """).fetchone()
                results["checks"]["archived_events_count"] = row[0] if row else 0

            # Check 6: Attachments
            attachments_dir = test_dir / "attachments"
            if attachments_dir.exists():
                attachment_files = list(attachments_dir.rglob("*"))
                results["checks"]["attachments_restored"] = len([f for f in attachment_files if f.is_file()])
                results["checks"]["attachments_match"] = results["checks"]["attachments_restored"] == manifest.attachments_count
            else:
                results["checks"]["attachments_restored"] = 0
                results["checks"]["attachments_match"] = manifest.attachments_count == 0

            all_passed = all(
                v for k, v in results["checks"].items()
                if isinstance(v, bool)
            )
            results["overall_passed"] = all_passed

            logger.info(f"Monthly restore test: {'PASSED' if all_passed else 'FAILED'}")
            return results

        finally:
            # Cleanup test directory
            shutil.rmtree(test_dir, ignore_errors=True)


# Global backup manager instance
backup_manager = BackupManager()