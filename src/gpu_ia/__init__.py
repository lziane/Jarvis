"""
GPU_IA - Local AI Assistant with Agent Secrétaire mode.
100% local inference via llama.cpp + Vulkan.
"""
from .config import config
from .inference import inference_engine
from .router import router, Mode
from .memory import memory_manager
from .conversation import conversation_manager
from .logging_config import setup_logging, get_logger
from .exceptions import GPU_IAError
from .error_handler import error_handler, with_retry, error_context
from .state_machine import state_machine, ActionState, ActionRecord
from .permissions import permissions_manager, Permission, require_permission, confirm_required
from .backup import backup_manager, BackupManifest

__version__ = "1.0.0"
__all__ = [
    'config',
    'inference_engine',
    'router',
    'Mode',
    'memory_manager',
    'conversation_manager',
    'setup_logging',
    'get_logger',
    'GPU_IAError',
    'error_handler',
    'with_retry',
    'error_context',
    'state_machine',
    'ActionState',
    'ActionRecord',
    'permissions_manager',
    'Permission',
    'require_permission',
    'confirm_required',
    'backup_manager',
    'BackupManifest',
]