"""
GPU_IA Configuration Loader
Loads and validates configuration from YAML files.
"""
import os
from pathlib import Path
from typing import Any, Dict, Optional
import yaml


class Config:
    """Singleton configuration manager."""

    _instance: Optional['Config'] = None
    _config: Dict[str, Any] = {}

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if not self._config:
            self.load()

    def load(self, config_path: Optional[str] = None) -> None:
        """Load configuration from YAML file."""
        if config_path is None:
            # Find project root by looking for config/gpu_ia.yaml
            current = Path(__file__).parent
            while current != current.parent:
                candidate = current / "config" / "gpu_ia.yaml"
                if candidate.exists():
                    config_path = candidate
                    project_root = current
                    break
                current = current.parent
            else:
                # Fallback: assume standard structure
                project_root = Path(__file__).parent.parent.parent.parent
                config_path = project_root / "config" / "gpu_ia.yaml"

        with open(config_path, 'r', encoding='utf-8') as f:
            self._config = yaml.safe_load(f)

        # Resolve paths relative to project root
        self._resolve_paths(project_root)

    def _resolve_paths(self, project_root: Path) -> None:
        """Resolve relative paths in configuration."""
        paths = self._config.get('paths', {})
        for key, value in paths.items():
            if isinstance(value, str) and not os.path.isabs(value):
                paths[key] = str(project_root / value)
        self._config['paths'] = paths

    def get(self, key: str, default: Any = None) -> Any:
        """Get configuration value by dot-notation key."""
        keys = key.split('.')
        value = self._config
        for k in keys:
            if isinstance(value, dict):
                value = value.get(k)
                if value is None:
                    return default
            else:
                return default
        return value

    def get_section(self, section: str) -> Dict[str, Any]:
        """Get entire configuration section."""
        return self._config.get(section, {})

    @property
    def inference(self) -> Dict[str, Any]:
        return self._config.get('inference', {})

    @property
    def router(self) -> Dict[str, Any]:
        return self._config.get('router', {})

    @property
    def memory(self) -> Dict[str, Any]:
        return self._config.get('memory', {})

    @property
    def security(self) -> Dict[str, Any]:
        return self._config.get('security', {})

    @property
    def logging(self) -> Dict[str, Any]:
        return self._config.get('logging', {})

    @property
    def scheduler(self) -> Dict[str, Any]:
        return self._config.get('scheduler', {})

    @property
    def paths(self) -> Dict[str, str]:
        return self._config.get('paths', {})


# Global config instance
config = Config()