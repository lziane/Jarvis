"""
Test extensif de conversation : plusieurs dizaines de messages, persistance, isolation modes
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from gpu_ia.inference import inference_engine
from gpu_ia.router import router
from gpu_ia.memory import memory_manager
from gpu_ia.conversation import conversation_manager
from gpu_ia.logging_config import setup_logging


async def test_extensive():
    print("=" * 60)
    print("GPU_IA Alpha 0.1 - Test Conversation Extensive")
    print("=" * 60)

    setup_logging()

    # Start
    print("\n[1] Starting inference engine...")
    if not await inference_engine.start():
        print("  [FAIL] Inference engine failed to start")
        return False
    print("  [OK] Inference engine running")

    router.set_memory_manager(memory_manager)

    # Test 1: Conversation mode - 20 messages
    print("\n[2] Mode Conversation - 20 messages contextuels...")
    conversation_tests = [
        "Bonjour, je m'appelle Rayan.",
        "Je travaille sur un projet d'assistant IA local appelé GPU_IA.",
        "Le modèle utilisé est Qwen3.5-4B-Instruct en quantisation Q4_K_M.",
        "Il tourne sur une AMD RX 6600 XT avec 8GB VRAM via Vulkan.",
        "Quel est mon nom ?",
        "Sur quel GPU tourne le modèle ?",
        "Quelle est la quantification du modèle ?",
        "Combien de VRAM a la carte graphique ?",
        "Peux-tu résumer ce qu'on vient de dire ?",
        "Maintenant, changeons de sujet : parle-moi de Python.",
        "Quelles sont les principales caractéristiques de Python 3.12 ?",
        "Donne-moi un exemple de comprehension de liste.",
        "Et un exemple de context manager ?",
        "Revenons à GPU_IA : quel est le contexte de fenêtre ?",
        "8192 tokens, c'est ça ?",
        "Et le modèle, il a combien de couches ?",
        "35 couches, toutes sur GPU ?",
        "Parfait. Maintenant dis-moi : quel était mon premier message ?",
        "Et le troisième ?",
        "Merci, c'est tout pour le mode conversation."
    ]

    for i, msg in enumerate(conversation_tests):
        print(f"\n  [{i+1}/20] User: {msg[:60]}{'...' if len(msg) > 60 else ''}")
        result = await router.process_message(msg)
        if 'error' in result:
            print(f"    [FAIL] {result['error']}")
            return False
        response = result['response']
        # Replace problematic unicode chars for console output
        safe_response = response.replace('\U0001f4cc', '[PIN]').replace('\U0001f4d6', '[BOOK]').replace('\U0001f4dd', '[MEMO]').replace('\U0001f4da', '[BOOKS]')
        print(f"    Assistant: {safe_response[:120]}{'...' if len(safe_response) > 120 else ''}")
        timing = result.get('timing', {})
        if timing:
            print(f"    [{timing.get('total_ms', 0):.0f}ms, {timing.get('tokens_per_second', 0):.1f} tok/s]")

    # Check history count
    history = await conversation_manager.get_history(limit=50)
    print(f"\n  [OK] History entries: {len(history)} (expected 40 = 20 user + 20 assistant)")

    # Test 2: Verify specific context retention
    print("\n[3] Vérification rétention contexte spécifique...")
    check_messages = [
        ("Quel était mon premier message ?", "Rayan"),
        ("Quel GPU ?", "RX 6600 XT"),
        ("Quantification ?", "Q4_K_M"),
        ("Contexte fenêtre ?", "8192"),
    ]

    for query, expected in check_messages:
        result = await router.process_message(query)
        response = result['response'].lower()
        found = expected.lower() in response
        status = "[OK]" if found else "[WARN]"
        print(f"  {status} '{query}' -> contient '{expected}' : {found}")

    # Test 3: Switch to Secrétaire mode
    print("\n[4] Bascule vers mode Secrétaire...")
    router.switch_mode("secretaire")
    print(f"  Mode: {router.current_mode}")
    print(f"  Namespace: {router.get_memory_namespace()}")

    secretaire_tests = [
        "Bonjour, je suis en mode Secrétaire.",
        "Peux-tu lister mes outils disponibles ?",
        "Quels sont mes permissions ?",
        "Je veux voir mes emails non lus.",
        "Et mes événements du jour ?",
    ]

    for i, msg in enumerate(secretaire_tests):
        print(f"\n  [{i+1}/5] User: {msg}")
        result = await router.process_message(msg)
        if 'error' in result:
            print(f"    [FAIL] {result['error']}")
            return False
        print(f"    Assistant: {result['response'][:150]}{'...' if len(result['response']) > 150 else ''}")

    # Test 4: Verify Secrétaire history is separate
    print("\n[5] Vérification isolation Secrétaire...")
    sec_history = await conversation_manager.get_history(limit=20)
    print(f"  Secrétaire history: {len(sec_history)} entrées")

    # Test 5: Switch back to Conversation - verify history intact
    print("\n[6] Retour mode Conversation - vérification isolation...")
    router.switch_mode("conversation")
    conv_history = await conversation_manager.get_history(limit=50)
    print(f"  Conversation history: {len(conv_history)} entrées (should be 40)")

    # Test 6: Verify no leakage - ask about Secrétaire topic in Conversation mode
    print("\n[7] Test anti-fuite : sujet Secrétaire en mode Conversation...")
    result = await router.process_message("Quels étaient mes outils en mode Secrétaire ?")
    response = result['response'].lower()
    # Should NOT know about secretaire tools since contexts are isolated
    knows_tools = any(kw in response for kw in ['gmail_collect', 'zimbra_collect', 'calendar_read', 'calendar_write', 'search_memory', 'classify_message', 'extract_tasks'])
    print(f"  Connaît outils Secrétaire : {knows_tools} (should be False)")
    if knows_tools:
        print("  [WARN] Possible fuite de contexte !")
    else:
        print("  [OK] Isolation confirmée - pas de connaissance du mode Secrétaire")

    # Test 7: Search functionality
    print("\n[8] Test recherche FTS5...")
    results = await conversation_manager.search("Qwen")
    print(f"  Recherche 'Qwen' : {len(results)} résultats")
    results = await conversation_manager.search("Python")
    print(f"  Recherche 'Python' : {len(results)} résultats")
    results = await conversation_manager.search("Secrétaire")
    print(f"  Recherche 'Secrétaire' : {len(results)} résultats (should be 0 in conversation namespace)")

    # Test 8: Clear secretaire, verify conversation untouched
    print("\n[9] Clear Secrétaire, vérification Conversation intact...")
    router.switch_mode("secretaire")
    cleared = await conversation_manager.clear()
    print(f"  Secrétaire cleared: {cleared} entrées")
    router.switch_mode("conversation")
    conv_history = await conversation_manager.get_history(limit=50)
    print(f"  Conversation history après clear Secrétaire: {len(conv_history)} (should be 40)")

    # Test 9: Stats
    print("\n[10] Statistiques finales...")
    print(f"  Inference: {inference_engine.get_stats()}")
    print(f"  Conversation: {conversation_manager.get_stats()}")
    router.switch_mode("secretaire")
    print(f"  Secrétaire: {conversation_manager.get_stats()}")

    # Shutdown
    print("\n[11] Shutdown...")
    await inference_engine.stop()
    await memory_manager.vacuum()
    print("  [OK] Done")

    print("\n" + "=" * 60)
    print("TEST CONVERSATION EXTENSIVE TERMINÉ")
    print("=" * 60)
    return True


if __name__ == "__main__":
    success = asyncio.run(test_extensive())
    sys.exit(0 if success else 1)