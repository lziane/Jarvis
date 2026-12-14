"""
GPU_IA Router - Central orchestrator managing mode switching.
Single agent, multiple "hats" (modes) with isolated contexts.
"""
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
import yaml

from .config import config
from .inference import inference_engine
from .memory import MemoryManager
from .conversation import conversation_manager
from .secretaire_handler import SecrétaireHandler


logger = logging.getLogger(__name__)


class Mode:
    """Represents a GPU_IA mode (hat)."""

    def __init__(self, name: str, config: Dict[str, Any]):
        self.name = name
        self.config = config
        self.system_prompt: str = ""
        self.tools: List[str] = []
        self.permissions: List[str] = []
        self.memory_namespace: str = ""
        self._load_prompt()

    def _load_prompt(self) -> None:
        """Load system prompt from YAML file."""
        prompt_path = self.config.get('system_prompt')
        if prompt_path:
            # Find project root by looking for config/gpu_ia.yaml
            current = Path(__file__).parent
            while current != current.parent:
                candidate = current / "config" / "gpu_ia.yaml"
                if candidate.exists():
                    project_root = current
                    break
                current = current.parent
            else:
                project_root = Path(__file__).parent.parent.parent.parent

            full_path = project_root / prompt_path
            if full_path.exists():
                with open(full_path, 'r', encoding='utf-8') as f:
                    prompt_config = yaml.safe_load(f)
                    self.system_prompt = prompt_config.get('system_prompt', '')
                    self.tools = prompt_config.get('tools', [])
                    self.permissions = prompt_config.get('permissions', [])
                    self.memory_namespace = prompt_config.get('memory_namespace', '')
            else:
                logger.warning(f"Prompt file not found: {full_path}")
                # Fallback to config values
                self.tools = self.config.get('tools', [])
                self.permissions = self.config.get('permissions', [])
                self.memory_namespace = self.config.get('memory_namespace', '')

    def get_context(self) -> Dict[str, Any]:
        """Get mode context for inference."""
        return {
            "mode": self.name,
            "system_prompt": self.system_prompt,
            "tools": self.tools,
            "permissions": self.permissions,
            "memory_namespace": self.memory_namespace
        }


class Router:
    """
    Central router managing mode switching.
    Preserves inference engine, isolates contexts per mode.
    """

    def __init__(self):
        self._modes: Dict[str, Mode] = {}
        self._current_mode: Optional[str] = None
        self._mode_history: List[str] = []
        self._memory_manager: Optional[MemoryManager] = None
        self._load_modes()

    def _load_modes(self) -> None:
        """Load mode configurations from router config."""
        router_cfg = config.router
        modes_cfg = router_cfg.get('modes', {})

        for mode_name, mode_cfg in modes_cfg.items():
            self._modes[mode_name] = Mode(mode_name, mode_cfg)
            logger.info(f"Loaded mode: {mode_name}")

        # Set default mode
        default_mode = router_cfg.get('default_mode', 'conversation')
        if default_mode in self._modes:
            self._current_mode = default_mode
        elif self._modes:
            self._current_mode = list(self._modes.keys())[0]

    @property
    def current_mode(self) -> Optional[str]:
        return self._current_mode

    @property
    def available_modes(self) -> List[str]:
        return list(self._modes.keys())

    def get_mode(self, name: str) -> Optional[Mode]:
        return self._modes.get(name)

    def switch_mode(self, mode_name: str) -> bool:
        """Switch to a different mode (hat)."""
        if mode_name not in self._modes:
            logger.error(f"Unknown mode: {mode_name}")
            return False

        if mode_name == self._current_mode:
            logger.info(f"Already in mode: {mode_name}")
            return True

        logger.info(f"Switching mode: {self._current_mode} -> {mode_name}")
        self._mode_history.append(self._current_mode) if self._current_mode else None
        self._current_mode = mode_name
        return True

    def get_current_context(self) -> Dict[str, Any]:
        """Get current mode context for inference."""
        if not self._current_mode:
            return {}

        mode = self._modes[self._current_mode]
        context = mode.get_context()
        context['router'] = {
            'current_mode': self._current_mode,
            'available_modes': self.available_modes,
            'mode_history': self._mode_history[-5:]  # Last 5 switches
        }
        return context

    def set_memory_manager(self, memory_manager: MemoryManager) -> None:
        self._memory_manager = memory_manager

    def get_memory_namespace(self) -> str:
        """Get current mode's memory namespace."""
        if not self._current_mode:
            return "default"
        mode = self._modes[self._current_mode]
        return mode.memory_namespace

    def check_permission(self, permission: str) -> bool:
        """Check if current mode has a permission."""
        if not self._current_mode:
            return False
        mode = self._modes[self._current_mode]
        return permission in mode.permissions

    def get_available_tools(self) -> List[str]:
        """Get tools available in current mode."""
        if not self._current_mode:
            return []
        mode = self._modes[self._current_mode]
        return mode.tools

    def __init__(self):
        self._modes: Dict[str, Mode] = {}
        self._current_mode: Optional[str] = None
        self._mode_history: List[str] = []
        self._memory_manager: Optional[MemoryManager] = None
        self._secretaire_handler: Optional[SecrétaireHandler] = None
        self._load_modes()

    async def process_message(self, user_message: str) -> Dict[str, Any]:
        """
        Process user message through current mode with conversation history.
        Returns response with metadata.
        """
        if not self._current_mode:
            return {"error": "No active mode"}

        mode = self._modes[self._current_mode]

        # Special handling for Secrétaire mode - email queries
        if self._current_mode == "secretaire":
            if self._secretaire_handler is None:
                self._secretaire_handler = SecrétaireHandler(account_id=1)

            handler_result = await self._secretaire_handler.process_query(user_message)

            if handler_result.get("handled", False):
                # Store in conversation history
                await conversation_manager.add_turn("user", user_message)
                await conversation_manager.add_turn("assistant", handler_result['response'])

                return {
                    "mode": self._current_mode,
                    "response": handler_result['response'],
                    "timing": {"total_ms": 0},
                    "tokens": {},
                    "metadata": handler_result.get('metadata', {})
                }
            # If not handled (not an email query), fall through to normal conversation

        # Normal conversation flow for other modes or non-email queries
        messages = await conversation_manager.build_prompt_with_history(
            user_message=user_message,
            system_prompt=mode.system_prompt
        )

        # Get inference
        try:
            result = await inference_engine.complete(
                messages=messages,
                temperature=0.7,
                max_tokens=2048
            )

            # Store in conversation history
            await conversation_manager.add_turn("user", user_message)
            await conversation_manager.add_turn("assistant", result['text'], tokens=result.get('tokens', {}).get('completion_tokens'))

            return {
                "mode": self._current_mode,
                "response": result['text'],
                "timing": result['timing'],
                "tokens": result['tokens']
            }

        except Exception as e:
            logger.error(f"Error processing message: {e}")
            return {"error": str(e), "mode": self._current_mode}


# Global router instance
router = Router()