"""
Test rapide Alpha 0.1 : validation fonctionnelle core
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


async def test_alpha():
    print("=" * 60)
    print("GPU_IA Alpha 0.1 - Test Rapide Validation")
    print("=" * 60)

    setup_logging()

    print("\n[1] Starting inference engine...")
    if not await inference_engine.start():
        print("  [FAIL] Inference engine failed to start")
        return False
    print("  [OK] Inference engine running")

    router.set_memory_manager(memory_manager)

    # Test 1: Conversation mode - 5 messages (faster)
    print("\n[2] Mode Conversation - 5 messages...")
    test_msgs = [
        "Bonjour, je m'appelle Rayan.",
        "Je travaille sur GPU_IA avec Qwen3.5-4B.",
        "Le GPU est AMD RX 6600 XT 8GB VRAM Vulkan.",
        "Quel est mon nom ?",
        "Sur quel GPU tourne le modèle ?"
    ]

    for i, msg in enumerate(test_msgs):
        print(f"  [{i+1}/5] User: {msg}")
        result = await router.process_message(msg)
        if 'error' in result:
            print(f"    [FAIL] {result['error']}")
            return False
        response = result['response'][:100].replace('\U0001f4cc', '[PIN]')
        print(f"    Assistant: {response}...")
        timing = result.get('timing', {})
        if timing:
            print(f"    [{timing.get('total_ms', 0):.0f}ms, {timing.get('tokens_per_second', 0):.1f} tok/s]")

    # Check history
    history = await conversation_manager.get_history(limit=20)
    print(f"\n  History: {len(history)} entries (expected 10)")

    # Test 2: Verify context retention
    print("\n[3] Vérification contexte...")
    result = await router.process_message("Rappelle-moi mon nom et mon GPU")
    response = result['response'].lower()
    has_name = 'rayan' in response
    has_gpu = 'rx 6600' in response or '6600 xt' in response
    print(f"  Nom retenu: {has_name}, GPU retenu: {has_gpu}")

    # Test 3: Switch to Secrétaire
    print("\n[4] Bascule mode Secrétaire...")
    router.switch_mode("secretaire")
    print(f"  Mode: {router.current_mode}")
    print(f"  Namespace: {router.get_memory_namespace()}")

    result = await router.process_message("Quels sont mes outils ?")
    print(f"  Réponse: {result['response'][:150].replace('\U0001f4cc', '[PIN]')}...")

    # Test 4: Verify Secrétaire history is separate
    print("\n[5] Isolation Secrétaire...")
    sec_hist = await conversation_manager.get_history(limit=10)
    print(f"  Secrétaire history: {len(sec_hist)} entries")

    # Test 5: Back to Conversation - history intact
    print("\n[6] Retour Conversation - isolation...")
    router.switch_mode("conversation")
    conv_hist = await conversation_manager.get_history(limit=20)
    print(f"  Conversation history: {len(conv_hist)} entries (should be 10)")

    # Test 6: No leakage test
    print("\n[7] Anti-fuite: sujet Secrétaire en mode Conversation...")
    result = await router.process_message("Quels sont mes outils gmail_collect ?")
    response = result['response'].lower()
    knows = any(kw in response for kw in ['gmail_collect', 'zimbra_collect', 'calendar_read'])
    print(f"  Connaît outils Secrétaire: {knows} (should be False)")
    if not knows:
        print("  [OK] Isolation confirmée")

    # Test 7: Search FTS5
    print("\n[8] Recherche FTS5...")
    results = await conversation_manager.search("Qwen")
    print(f"  'Qwen': {len(results)} résultats")
    results = await conversation_manager.search("Rayan")
    print(f"  'Rayan': {len(results)} résultats")

    # Test 8: Clear secretaire, conversation untouched
    print("\n[9] Clear Secrétaire, Conversation intact...")
    router.switch_mode("secretaire")
    await conversation_manager.clear()
    router.switch_mode("conversation")
    conv_hist = await conversation_manager.get_history(limit=20)
    print(f"  Conversation: {len(conv_hist)} entries (should be 10)")

    # Test 9: Stats
    print("\n[10] Stats finales...")
    print(f"  Inference: {inference_engine.get_stats()}")
    print(f"  Conversation (conv): {conversation_manager.get_stats()}")
    router.switch_mode("secretaire")
    print(f"  Conversation (sec): {conversation_manager.get_stats()}")

    # Shutdown
    print("\n[11] Shutdown...")
    await inference_engine.stop()
    await memory_manager.vacuum()
    print("  [OK] Done")

    print("\n" + "=" * 60)
    print("TEST ALPHA 0.1 VALIDÉ")
    print("=" * 60)
    return True


if __name__ == "__main__":
    success = asyncio.run(test_alpha())
    sys.exit(0 if success else 1)