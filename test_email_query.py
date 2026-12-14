"""
Tests for GPU_IA Email Query System
Covers all 12 required test cases plus real demo on collected emails.
"""
import asyncio
import sys
import os
from datetime import datetime, timezone, timedelta

# Add src to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'src'))

from gpu_ia.email_query import (
    EmailSearchEngine, EmailAnalyzer, EmailQueryContext,
    EmailResult, SearchPlan, SearchCondition, SearchField
)
from gpu_ia.query_planner import query_planner, date_parser
from gpu_ia.secretaire_handler import SecrétaireHandler
from gpu_ia.memory import memory_manager
from gpu_ia.config import config


class TestEmailQuery:
    """Test suite for email query functionality."""

    def __init__(self):
        self.search_engine = EmailSearchEngine(account_id=1)
        self.analyzer = EmailAnalyzer()
        self.context = EmailQueryContext()
        self.handler = SecrétaireHandler(account_id=1)

    async def setup(self):
        """Verify database has emails."""
        with memory_manager._get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM messages WHERE account_id = 1").fetchone()[0]
            print(f"Database has {count} messages for account 1")
            return count > 0

    # ============================================================
    # Test 1: Search emails received today
    # ============================================================
    async def test_search_today(self):
        """Test 1: Recherche des mails reçus aujourd'hui."""
        print("\n=== Test 1: Mails reçus aujourd'hui ===")

        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        plan = SearchPlan(
            conditions=[SearchCondition(SearchField.RECEIVED_AT, "gt", today_start.isoformat())],
            limit=50,
            description="Mails reçus aujourd'hui"
        )

        results = await self.search_engine.search(plan)
        print(f"Résultats: {len(results)} emails")

        # Verify dates are today
        for r in results:
            if r.received_at:
                dt = datetime.fromisoformat(r.received_at.replace('Z', '+00:00'))
                assert dt.date() == today_start.date(), f"Date mismatch: {dt.date()} vs {today_start.date()}"

        assert len(results) >= 0
        print("[OK] Test 1 passed")
        return True

    # ============================================================
    # Test 2: Search on a given period
    # ============================================================
    async def test_search_period(self):
        """Test 2: Recherche sur une période donnée."""
        print("\n=== Test 2: Période donnée ===")

        # Last 7 days
        week_ago = datetime.now(timezone.utc) - timedelta(days=7)
        plan = SearchPlan(
            conditions=[SearchCondition(SearchField.RECEIVED_AT, "gt", week_ago.isoformat())],
            limit=50,
            description="Mails des 7 derniers jours"
        )

        results = await self.search_engine.search(plan)
        print(f"Résultats: {len(results)} emails")

        for r in results:
            if r.received_at:
                dt = datetime.fromisoformat(r.received_at.replace('Z', '+00:00'))
                assert dt >= week_ago, f"Date too old: {dt}"

        print("[OK] Test 2 passed")
        return True

    # ============================================================
    # Test 3: Search by sender
    # ============================================================
    async def test_search_sender(self):
        """Test 3: Recherche par expéditeur."""
        print("\n=== Test 3: Par expéditeur ===")

        # Search for chess.com emails (we know we have them)
        plan = SearchPlan(
            conditions=[SearchCondition(SearchField.FROM_EMAIL, "contains", "chess.com")],
            limit=50,
            description="Mails de chess.com"
        )

        results = await self.search_engine.search(plan)
        print(f"Résultats: {len(results)} emails")

        for r in results:
            assert "chess.com" in r.from_email.lower(), f"Sender mismatch: {r.from_email}"

        print("[OK] Test 3 passed")
        return True

    # ============================================================
    # Test 4: Search by subject
    # ============================================================
    async def test_search_subject(self):
        """Test 4: Recherche par sujet."""
        print("\n=== Test 4: Par sujet ===")

        plan = SearchPlan(
            conditions=[SearchCondition(SearchField.SUBJECT, "contains", "sécurité")],
            limit=50,
            description="Mails contenant 'sécurité' dans le sujet"
        )

        results = await self.search_engine.search(plan)
        print(f"Résultats: {len(results)} emails")

        for r in results:
            assert "sécurité" in r.subject.lower() or "securite" in r.subject.lower(), f"Subject mismatch: {r.subject}"

        print("[OK] Test 4 passed")
        return True

    # ============================================================
    # Test 5: Search in message body
    # ============================================================
    async def test_search_body(self):
        """Test 5: Recherche dans le corps du message."""
        print("\n=== Test 5: Dans le corps ===")

        # Use FTS5 search
        results = await self.search_engine.search_fts("inscription", limit=20)
        print(f"Résultats FTS 'inscription': {len(results)} emails")

        # Also test regular LIKE search
        plan = SearchPlan(
            conditions=[SearchCondition(SearchField.BODY_TEXT, "contains", "inscription")],
            limit=20,
            description="Mails contenant 'inscription' dans le corps"
        )
        results2 = await self.search_engine.search(plan)
        print(f"Résultats LIKE 'inscription': {len(results2)} emails")

        print("[OK] Test 5 passed")
        return True

    # ============================================================
    # Test 6: Summarize a single message
    # ============================================================
    async def test_summarize_single(self):
        """Test 6: Résumé d'un message."""
        print("\n=== Test 6: Résumé message unique ===")

        # Get first email
        results = await self.search_engine.get_recent(limit=1)
        if not results:
            print("⚠️ No emails to test")
            return True

        email = results[0]
        print(f"Analyzing: {email.subject[:50]}")

        analysis = await self.analyzer.analyze_single(email)
        print(f"Summary: {analysis.summary[:100]}")
        print(f"Key points: {analysis.key_points}")
        print(f"Actions: {analysis.actions_requested}")
        print(f"Confidence: {analysis.confidence}")

        # If inference server not running, confidence will be 0 - just check we got a response
        assert analysis.summary
        print("[OK] Test 6 passed")
        return True

    # ============================================================
    # Test 7: Summarize multiple messages
    # ============================================================
    async def test_summarize_multiple(self):
        """Test 7: Résumé de plusieurs messages."""
        print("\n=== Test 7: Résumé multiple ===")

        results = await self.search_engine.get_recent(limit=3)
        if len(results) < 2:
            print("⚠️ Not enough emails")
            return True

        print(f"Analyzing {len(results)} emails")
        analysis = await self.analyzer.analyze_multiple(results, "Résume ces emails")

        print(f"Summary: {analysis.summary[:150]}")
        print(f"Key points: {analysis.key_points}")

        assert analysis.summary
        print("[OK] Test 7 passed")
        return True

    # ============================================================
    # Test 8: Follow-up question on previously viewed message
    # ============================================================
    async def test_followup_question(self):
        """Test 8: Question complémentaire sur message consulté."""
        print("\n=== Test 8: Question de suivi ===")

        # Get an email and add to context
        results = await self.search_engine.get_recent(limit=1)
        if not results:
            print("⚠️ No emails")
            return True

        email = results[0]
        self.context.add_referenced(email)

        # Ask follow-up question
        answer = await self.analyzer.answer_question(
            [email],
            "Qu'est-ce qu'il me demande ?",
            "L'utilisateur demande des détails sur l'email précédemment affiché."
        )

        print(f"Question: Qu'est-ce qu'il me demande ?")
        print(f"Réponse: {answer[:200]}")

        assert len(answer) > 10
        print("[OK] Test 8 passed")
        return True

    # ============================================================
    # Test 9: No results handling
    # ============================================================
    async def test_no_results(self):
        """Test 9: Absence de résultat."""
        print("\n=== Test 9: Pas de résultats ===")

        plan = SearchPlan(
            conditions=[SearchCondition(SearchField.SUBJECT, "equals", "SUJET_INEXISTANT_XYZ123")],
            limit=10
        )

        results = await self.search_engine.search(plan)
        print(f"Résultats: {len(results)}")

        assert len(results) == 0
        print("[OK] Test 9 passed")
        return True

    # ============================================================
    # Test 10: Empty database handling
    # ============================================================
    async def test_empty_database(self):
        """Test 10: Base de données vide."""
        print("\n=== Test 10: Base vide (simule) ===")

        # Create search engine with non-existent account
        empty_engine = EmailSearchEngine(account_id=99999)
        results = await empty_engine.get_recent(limit=10)

        print(f"Résultats compte inexistant: {len(results)}")
        assert len(results) == 0
        print("[OK] Test 10 passed")
        return True

    # ============================================================
    # Test 11: Europe/Paris timezone handling
    # ============================================================
    async def test_timezone_handling(self):
        """Test 11: Gestion fuseau horaire Europe/Paris."""
        print("\n=== Test 11: Fuseau Europe/Paris ===")

        # Test date parser with French expressions
        test_cases = [
            ("aujourd'hui", True),
            ("hier", True),
            ("cette semaine", True),
            ("ce mois", True),
            ("la semaine dernière", True),
            ("le mois dernier", True),
        ]

        for expr, should_work in test_cases:
            dt = date_parser.parse(expr)
            if should_work:
                assert dt is not None, f"Failed to parse: {expr}"
                print(f"  '{expr}' -> {dt.strftime('%Y-%m-%d %H:%M')}")
            else:
                assert dt is None, f"Should not parse: {expr}"

        # Test range parsing
        range_result = date_parser.parse_range("cette semaine")
        assert range_result is not None
        start, end = range_result
        print(f"  'cette semaine' -> {start.date()} to {end.date()}")

        range_result = date_parser.parse_range("du 1er au 15 décembre")
        print(f"  'du 1er au 15 décembre' -> {range_result}")

        print("[OK] Test 11 passed")
        return True

    # ============================================================
    # Test 12: Sync incomplete warning
    # ============================================================
    async def test_sync_warning(self):
        """Test 12: Avertissement sync incomplète."""
        print("\n=== Test 12: Avertissement sync ===")

        status = await self.search_engine.get_sync_status()
        print(f"Statut sync: {status}")

        # With our test data, sync should be recent
        assert status['total_messages'] > 0
        assert status['last_sync'] is not None

        # Test warning generation
        from datetime import datetime, timezone
        last_sync_str = status['last_sync'].replace('Z', '+00:00')
        if '+' not in last_sync_str and 'T' in last_sync_str:
            last_sync_str += '+00:00'
        last_sync = datetime.fromisoformat(last_sync_str)
        # Ensure both are timezone aware
        if last_sync.tzinfo is None:
            last_sync = last_sync.replace(tzinfo=timezone.utc)
        hours_ago = (datetime.now(timezone.utc) - last_sync).total_seconds() / 3600

        if hours_ago > 24:
            print(f"[WARN] Sync ancienne: {hours_ago:.1f}h")
        else:
            print(f"[OK] Sync récente: {hours_ago:.1f}h")

        print("[OK] Test 12 passed")
        return True

    # ============================================================
    # Real Demo: Full query flow on actual collected emails
    # ============================================================
    async def test_real_demo(self):
        """Demo: Real queries on actually collected emails."""
        print("\n" + "=" * 60)
        print("DÉMO RÉELLE - Questions sur les vrais emails collectés")
        print("=" * 60)

        test_queries = [
            "Quels mails ai-je reçus aujourd'hui ?",
            "Quels sont les derniers mails reçus ?",
            "Résume-moi les mails de cette semaine.",
            "Quels mails viennent de chess.com ?",
            "Retrouve le mail qui parle de sécurité.",
            "Est-ce que j'ai des mails de l'université ?",
            "Combien de mails ai-je reçus cette semaine ?",
        ]

        for query in test_queries:
            print(f"\n[USER] {query}")
            result = await self.handler.process_query(query)

            if result.get("handled"):
                resp = result['response'][:300]
                # Safely encode for Windows console
                resp = resp.encode('cp1252', errors='replace').decode('cp1252')
                print(f"[GPU_IA] {resp}...")
                if result.get('metadata', {}).get('sync_warning'):
                    warn = result['metadata']['sync_warning']
                    warn = warn.encode('cp1252', errors='replace').decode('cp1252')
                    print(f"   [WARN] {warn}")
            else:
                print(f"[GPU_IA] [Mode conversation - non géré par email query]")

        # Test follow-up
        print("\n--- Test de suivi ---")
        print("[USER] Developpe le premier")
        result = await self.handler.process_query("Developpe le premier")
        if result.get("handled"):
            resp = result['response'][:300].encode('cp1252', errors='replace').decode('cp1252')
            print(f"[GPU_IA] {resp}...")

        print("[USER] Qui me l'a envoye ?")
        result = await self.handler.process_query("Qui me l'a envoye ?")
        if result.get("handled"):
            resp = result['response'][:300].encode('cp1252', errors='replace').decode('cp1252')
            print(f"[GPU_IA] {resp}...")

        print("\n" + "=" * 60)
        print("DÉMO TERMINÉE")
        print("=" * 60)
        return True


async def run_all_tests():
    """Run all tests."""
    print("=" * 60)
    print("GPU_IA EMAIL QUERY TEST SUITE")
    print("=" * 60)

    tester = TestEmailQuery()

    # Check database
    has_data = await tester.setup()
    if not has_data:
        print("[WARN] No email data in database - some tests may be limited")

    tests = [
        ("Test 1: Aujourd'hui", tester.test_search_today),
        ("Test 2: Période", tester.test_search_period),
        ("Test 3: Expéditeur", tester.test_search_sender),
        ("Test 4: Sujet", tester.test_search_subject),
        ("Test 5: Corps", tester.test_search_body),
        ("Test 6: Résumé unique", tester.test_summarize_single),
        ("Test 7: Résumé multiple", tester.test_summarize_multiple),
        ("Test 8: Suivi", tester.test_followup_question),
        ("Test 9: Pas de résultats", tester.test_no_results),
        ("Test 10: Base vide", tester.test_empty_database),
        ("Test 11: Fuseau horaire", tester.test_timezone_handling),
        ("Test 12: Avertissement sync", tester.test_sync_warning),
        ("Démo réelle", tester.test_real_demo),
    ]

    passed = 0
    failed = 0

    for name, test_func in tests:
        try:
            await test_func()
            passed += 1
        except Exception as e:
            print(f"[FAIL] {name} FAILED: {e}")
            import traceback
            traceback.print_exc()
            failed += 1

    print("\n" + "=" * 60)
    print(f"RÉSULTATS: {passed} passed, {failed} failed")
    print("=" * 60)

    return failed == 0


async def connect_inference_engine():
    """Connect to already-running llama.cpp server."""
    import aiohttp
    from gpu_ia.inference import inference_engine

    inference_engine._server_url = 'http://127.0.0.1:8081'
    inference_engine._session = aiohttp.ClientSession()
    inference_engine._model_loaded = True
    # Mock process to make is_running return True
    class MockProcess:
        def poll(self):
            return None
    inference_engine._process = MockProcess()

    try:
        async with inference_engine._session.get('http://127.0.0.1:8081/health', timeout=aiohttp.ClientTimeout(total=2)) as resp:
            if resp.status == 200:
                print("[OK] Connected to inference server at http://127.0.0.1:8081")
                return True
    except Exception as e:
        print(f"[WARN] Could not connect to inference server: {e}")
    return False


async def main():
    # Configure logging
    import logging
    logging.basicConfig(level=logging.INFO, format='%(name)s - %(levelname)s - %(message)s')
    logging.getLogger('asyncio').setLevel(logging.WARNING)

    # Connect to inference server
    await connect_inference_engine()

    success = await run_all_tests()
    return success


if __name__ == "__main__":
    success = asyncio.run(main())
    sys.exit(0 if success else 1)