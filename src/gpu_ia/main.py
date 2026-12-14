"""
GPU_IA Main Entry Point
CLI interface for the local AI assistant.
"""
import asyncio
import signal
import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from gpu_ia.config import config
from gpu_ia.inference import inference_engine
from gpu_ia.router import router
from gpu_ia.memory import memory_manager
from gpu_ia.conversation import conversation_manager
from gpu_ia.logging_config import setup_logging, get_logger
from gpu_ia.backup import backup_manager
from gpu_ia.collectors_integration import initialize_collectors, shutdown_collectors, collectors_manager


logger = get_logger(__name__)

# Global shutdown event
_shutdown_event = asyncio.Event()


async def initialize(skip_collectors: bool = False) -> bool:
    """Initialize all subsystems."""
    logger.info("Initializing GPU_IA...")

    # Setup logging first
    setup_logging()

    # Start inference engine
    logger.info("Starting inference engine...")
    if not await inference_engine.start():
        logger.error("Failed to start inference engine")
        return False

    # Connect router to memory
    router.set_memory_manager(memory_manager)

    # Initialize collectors (Gmail, Zimbra, Calendar) - optional
    if not skip_collectors:
        logger.info("Initializing collectors...")
        if not await initialize_collectors():
            logger.warning("Collectors initialization had issues (may need account setup)")
    else:
        logger.info("Skipping collectors initialization (use /sync init to enable)")

    logger.info(f"GPU_IA initialized. Mode: {router.current_mode}")
    return True


async def shutdown() -> None:
    """Graceful shutdown."""
    logger.info("Shutting down GPU_IA...")
    await shutdown_collectors()
    await inference_engine.stop()
    await memory_manager.vacuum()
    logger.info("Shutdown complete")


def _setup_signal_handlers():
    """Setup signal handlers for graceful shutdown."""
    def signal_handler(sig, frame):
        logger.info(f"Received signal {sig}, initiating shutdown...")
        _shutdown_event.set()

    # Windows signals
    try:
        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
    except AttributeError:
        pass  # Some signals not available on Windows

    # Windows-specific
    if hasattr(signal, 'SIGBREAK'):
        signal.signal(signal.SIGBREAK, signal_handler)


async def run_cli() -> None:
    """Run interactive CLI."""
    print("\n" + "=" * 60)
    print("GPU_IA - Local AI Assistant (Alpha 0.1)")
    print("=" * 60)
    print(f"Mode: {router.current_mode}")
    print(f"Available modes: {', '.join(router.available_modes)}")
    print("Commands: /mode <name>, /history, /clear, /search <query>, /stats, /health, /sync, /help, /quit")
    print("=" * 60 + "\n")

    while not _shutdown_event.is_set():
        try:
            user_input = input(f"[{router.current_mode}] > ").strip()

            if not user_input:
                continue

            # Handle commands
            if user_input.startswith('/'):
                await handle_command(user_input)
                continue

            # Process message through current mode
            result = await router.process_message(user_input)

            if 'error' in result:
                print(f"\nError: {result['error']}\n")
            else:
                print(f"\n{result['response']}\n")
                # Show timing info in debug
                timing = result.get('timing', {})
                if timing:
                    print(f"  [~{timing.get('total_ms', 0):.0f}ms, "
                          f"{timing.get('tokens_per_second', 0):.1f} tok/s]")

        except KeyboardInterrupt:
            print("\nUse /quit to exit")
        except EOFError:
            break
        except Exception as e:
            logger.error(f"CLI error: {e}")
            print(f"\nError: {e}\n")


async def handle_command(command: str) -> None:
    """Handle CLI commands."""
    parts = command.split()
    cmd = parts[0].lower()

    if cmd == '/help':
        print("""
Commands:
  /mode <name>           - Switch mode (conversation, secretaire)
  /history [n]           - Show last n conversation turns (default: 10)
  /clear                 - Clear conversation history for current mode
  /search <query>        - Search conversation history
  /stats                 - Show system statistics
  /health                - Run health checks
  /sync [init|status]    - Sync management (init collectors, status)
  /help                  - Show this help
  /quit                  - Exit GPU_IA
        """)

    elif cmd == '/mode':
        if len(parts) < 2:
            print(f"Current mode: {router.current_mode}")
            print(f"Available: {', '.join(router.available_modes)}")
        else:
            if router.switch_mode(parts[1]):
                print(f"Switched to mode: {parts[1]}")
                # Show new mode's system prompt preview
                mode = router.get_mode(parts[1])
                if mode and mode.system_prompt:
                    preview = mode.system_prompt[:200] + "..." if len(mode.system_prompt) > 200 else mode.system_prompt
                    print(f"System prompt: {preview}")
            else:
                print(f"Unknown mode: {parts[1]}")

    elif cmd == '/history':
        limit = int(parts[1]) if len(parts) > 1 else 10
        history = await conversation_manager.get_history(limit=limit)
        if not history:
            print("No conversation history yet.")
        else:
            print(f"\n--- Conversation History ({router.current_mode}) ---")
            for entry in history:
                role = entry['role']
                content = entry['content']
                # Truncate long messages
                if len(content) > 150:
                    content = content[:150] + "..."
                print(f"  [{role}] {content}")
            print()

    elif cmd == '/clear':
        count = await conversation_manager.clear()
        print(f"Cleared {count} conversation entries for {router.current_mode}")

    elif cmd == '/search':
        if len(parts) < 2:
            print("Usage: /search <query>")
            return
        query = ' '.join(parts[1:])
        results = await conversation_manager.search(query, limit=10)
        if not results:
            print(f"No results for: {query}")
        else:
            print(f"\n--- Search Results for '{query}' ---")
            for entry in results:
                role = entry['role']
                content = entry['content']
                if len(content) > 150:
                    content = content[:150] + "..."
                print(f"  [{role}] {content}")
            print()

    elif cmd == '/stats':
        print("\n--- System Statistics ---")
        print(f"Mode: {router.current_mode}")
        print(f"Inference: {inference_engine.get_stats()}")
        print(f"Memory: {memory_manager.get_stats()}")
        print(f"Conversation: {conversation_manager.get_stats()}")

    elif cmd == '/health':
        print("\n--- Health Checks ---")
        # Inference health
        inf_health = await inference_engine.health_check()
        print(f"Inference: {inf_health['status']}")
        for check, result in inf_health['checks'].items():
            status = result.get('status', 'unknown')
            print(f"  {check}: {status}")

        # Readiness
        ready = await inference_engine.readiness_check()
        print(f"Ready: {ready['ready']}")

        # Liveness
        live = await inference_engine.liveness_check()
        print(f"Alive: {live['alive']} (pid={live['pid']})")

    elif cmd == '/sync':
        if len(parts) < 2:
            print("Sync commands: init, status")
            return

        subcmd = parts[1].lower()

        if subcmd == 'init':
            print("Initializing collectors (Gmail, Zimbra, Calendar)...")
            try:
                success = await initialize_collectors()
                if success:
                    print("Collectors initialized successfully")
                else:
                    print("Collectors initialization had issues")
            except Exception as e:
                print(f"Failed to initialize collectors: {e}")

        elif subcmd == 'status':
            status = collectors_manager.get_scheduler_status()
            print("\n--- Sync Scheduler Status ---")
            print(f"Running: {status['running']}")
            print(f"Queue size: {status['queue_size']}")
            print(f"Running jobs: {status['running_jobs']}")
            for job in status['running_job_details']:
                print(f"  {job['job_id']}: {job['source']}/{job['account']} ({job['type']})")
            print(f"Locks held: {status['locks_held']}")
            print(f"Completed jobs: {status['completed_jobs']}")
            print("\nCircuit Breakers:")
            for name, cb in status['circuit_breakers'].items():
                print(f"  {name}: {cb['state']} (failures: {cb['failures']})")

        else:
            print(f"Unknown sync command: {subcmd}")

    elif cmd == '/quit':
        print("Goodbye!")
        await shutdown()
        sys.exit(0)

    else:
        print(f"Unknown command: {cmd}. Type /help for help.")


async def main() -> int:
    """Main entry point."""
    # Setup signal handlers
    _setup_signal_handlers()

    try:
        if not await initialize(skip_collectors=True):
            return 1

        await run_cli()
        return 0
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        return 1
    finally:
        await shutdown()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))