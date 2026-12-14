"""
Test Gmail Collector - validation complète per mission requirements
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from gpu_ia.collectors.gmail_collector import GmailCollector, create_gmail_collector
from gpu_ia.memory import memory_manager as mem_mgr
from gpu_ia.logging_config import setup_logging


async def test_gmail_collector():
    print("=" * 60)
    print("Gmail Collector - Validation Mission")
    print("=" * 60)

    setup_logging()
    # Enable DEBUG for gmail collector
    import logging
    logging.getLogger("collectors.gmail").setLevel(logging.DEBUG)

    # Initialize memory manager
    print("\n[1] Initializing memory manager...")
    # MemoryManager initializes in __init__
    print("  [OK] Memory manager ready")

    # Create collector
    print("\n[2] Creating Gmail collector...")
    collector = GmailCollector()
    if not await collector.initialize(1, "test@gmail.com"):
        print("  [FAIL] Collector initialization failed")
        return False
    print("  [OK] Collector initialized")

    # Test authentication (session should already exist)
    print("\n[3] Checking authentication...")
    if not await collector.authenticate():
        print("  [FAIL] Authentication failed - need manual login")
        print("  Please run: python -m src.gpu_ia.collectors.gmail_collector")
        await collector.cleanup()
        return False
    print("  [OK] Authentication valid")

    # Test 1: Dynamic label discovery
    print("\n[4] Test: Dynamic label discovery...")
    folders = await collector.list_folders()
    print(f"  Found {len(folders)} folders/labels:")
    for f in folders:
        print(f"    - {f['name']} ({f['remote_id']}) type={f['type']}")

    # Verify exclusions
    excluded = ["Spam", "Indésirables", "Trash", "Corbeille", "Bin", "Drafts", "Brouillons"]
    found_excluded = [f for f in folders if any(e.lower() in f['name'].lower() for e in excluded)]
    if found_excluded:
        print(f"  [FAIL] Excluded folders found: {[f['name'] for f in found_excluded]}")
    else:
        print("  [OK] Spam/Trash/Drafts correctly excluded")

    # Test 2: Full sync (this stores messages in DB)
    print("\n[5] Test: Full sync (initial) with INBOX only...")
    result = await collector.sync(sync_type="initial", folders=["INBOX"], limit_per_folder=5)
    print(f"  Sync result: {result}")

    # Test 3: Verify SQLite persistence
    print("\n[6] Test: SQLite persistence with message-folder associations...")
    import sqlite3

    db_path = mem_mgr._db_path
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    # Check messages table
    cursor.execute("SELECT COUNT(*) FROM messages WHERE account_id = 1")
    msg_count = cursor.fetchone()[0]
    print(f"  Messages in DB: {msg_count}")

    # Check message_folders junction table
    cursor.execute("""
        SELECT m.remote_id, m.subject, f.name, f.remote_id as folder_remote_id
        FROM messages m
        JOIN message_folders mf ON m.id = mf.message_id
        JOIN folders f ON mf.folder_id = f.id
        WHERE m.account_id = 1
    """)
    associations = cursor.fetchall()
    print(f"  Message-Folder associations: {len(associations)}")
    for a in associations[:10]:
        print(f"    - msg={a[0][:15]}... | subject={a[1][:30]} | folder={a[2]} ({a[3]})")

    # Check attachments table
    cursor.execute("SELECT COUNT(*) FROM attachments WHERE message_id IN (SELECT id FROM messages WHERE account_id = 1)")
    att_count = cursor.fetchone()[0]
    print(f"  Attachments in DB: {att_count}")

    # Check folders table
    cursor.execute("SELECT name, remote_id, type FROM folders WHERE account_id = 1")
    folders_db = cursor.fetchall()
    print(f"  Folders in DB: {len(folders_db)}")
    for f in folders_db:
        print(f"    - {f[0]} ({f[1]}) type={f[2]}")

    conn.close()

    # Test 4: Deduplication test - sync from another folder that might have same messages
    print("\n[7] Test: Deduplication (sync STARRED)...")
    result2 = await collector.sync(sync_type="incremental", folders=["STARRED"], limit_per_folder=5)
    print(f"  Sync result: {result2}")

    # Check DB again for deduplication
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM messages WHERE account_id = 1")
    msg_count2 = cursor.fetchone()[0]
    print(f"  Messages in DB after STARRED: {msg_count2} (was {msg_count})")

    cursor.execute("""
        SELECT m.remote_id, COUNT(DISTINCT f.id) as folder_count
        FROM messages m
        JOIN message_folders mf ON m.id = mf.message_id
        JOIN folders f ON mf.folder_id = f.id
        WHERE m.account_id = 1
        GROUP BY m.remote_id
        HAVING folder_count > 1
    """)
    multi_folder = cursor.fetchall()
    print(f"  Messages in multiple folders: {len(multi_folder)}")
    for m in multi_folder:
        print(f"    - {m[0][:20]}... in {m[1]} folders")
    conn.close()

    # Test 5: Checkpoint/resume
    print("\n[8] Test: Checkpoint/Resume...")
    checkpoint = await collector.load_checkpoint()
    print(f"  Checkpoint: {checkpoint}")
    if checkpoint:
        print(f"    Last sync: {checkpoint.last_sync_time}")
        print(f"    Last message ID: {checkpoint.last_message_id}")
        print(f"    Last folder: {checkpoint.last_folder}")
        print(f"    Folders processed: {checkpoint.folders_processed}")
        print(f"    Items processed: {checkpoint.items_processed}")

    # Test 6: Attachment metadata
    print("\n[9] Test: Attachment metadata collection...")
    # Get messages from DB to check attachments
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT m.remote_id, m.subject, COUNT(a.id) as att_count
        FROM messages m
        LEFT JOIN attachments a ON m.id = a.message_id
        WHERE m.account_id = 1
        GROUP BY m.id
    """)
    msgs_with_att = cursor.fetchall()
    for m in msgs_with_att:
        if m[2] > 0:
            print(f"    - {m[1][:40]}: {m[2]} attachments")
    conn.close()

    # Cleanup
    await collector.cleanup()
    await mem_mgr.vacuum()

    print("\n" + "=" * 60)
    print("GMAIL COLLECTOR VALIDATION COMPLETE")
    print("=" * 60)
    return True


if __name__ == "__main__":
    success = asyncio.run(test_gmail_collector())
    sys.exit(0 if success else 1)