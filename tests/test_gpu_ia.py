"""
GPU_IA Tests
Basic tests for core functionality.
"""
import asyncio
import tempfile
import pytest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from gpu_ia.config import Config
from gpu_ia.memory import MemoryManager
from gpu_ia.router import Router, Mode
from gpu_ia import config  # This is the Config instance


class TestConfig:
    """Test configuration loading."""

    def test_config_singleton(self):
        """Config should be singleton."""
        c1 = Config()
        c2 = Config()
        assert c1 is c2

    def test_config_loads(self):
        """Config should load from YAML."""
        # Config loads on first instantiation
        c = Config()
        assert c.inference is not None
        assert c.router is not None
        assert c.memory is not None
        assert c.security is not None

    def test_security_local_only(self):
        """Security should enforce localhost only."""
        c = Config()
        assert c.security.get('enforce_localhost_only') is True
        assert c.security.get('allow_external_inference') is False
        assert c.security.get('allow_cloud_fallback') is False


class TestMemoryManager:
    """Test memory management."""

    @pytest.fixture
    def memory(self):
        """Create temporary memory manager."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Override config path
            original_paths = config.paths.copy()
            # Directly modify the internal config to override data path
            config._config['paths']['data'] = tmpdir

            mem = MemoryManager()
            yield mem

            # Restore
            config._config['paths'] = original_paths

    @pytest.mark.asyncio
    async def test_store_and_retrieve(self, memory):
        """Test storing and retrieving conversations."""
        entry_id = await memory.store(
            namespace="test",
            role="user",
            content="Hello world",
            metadata={"test": True}
        )
        assert entry_id > 0

        # Retrieve
        entries = await memory.get_recent("test", limit=10)
        assert len(entries) == 1
        assert entries[0]['content'] == "Hello world"
        assert entries[0]['role'] == "user"
        assert entries[0]['namespace'] == "test"

    @pytest.mark.asyncio
    async def test_fts_search(self, memory):
        """Test full-text search."""
        await memory.store("test", "user", "The quick brown fox")
        await memory.store("test", "assistant", "Jumps over the lazy dog")

        results = await memory.search("test", "quick fox")
        assert len(results) == 1
        assert "quick brown fox" in results[0]['content']

        results = await memory.search("test", "lazy dog")
        assert len(results) == 1
        assert "lazy dog" in results[0]['content']

    @pytest.mark.asyncio
    async def test_namespace_isolation(self, memory):
        """Test namespaces are isolated."""
        await memory.store("ns1", "user", "Message in namespace 1")
        await memory.store("ns2", "user", "Message in namespace 2")

        ns1_results = await memory.get_recent("ns1")
        ns2_results = await memory.get_recent("ns2")

        assert len(ns1_results) == 1
        assert len(ns2_results) == 1
        assert ns1_results[0]['content'] != ns2_results[0]['content']

    @pytest.mark.asyncio
    async def test_metadata(self, memory):
        """Test metadata storage."""
        await memory.set_metadata("test", "key1", "value1")
        await memory.set_metadata("test", "key2", {"nested": "value"})

        val1 = await memory.get_metadata("test", "key1")
        val2 = await memory.get_metadata("test", "key2")

        assert val1 == "value1"
        assert val2 == {"nested": "value"}

    @pytest.mark.asyncio
    async def test_checkpoints(self, memory):
        """Test sync checkpoints."""
        cid = await memory.save_checkpoint(
            source="gmail",
            account="test@gmail.com",
            cursor="abc123",
            status="success",
            items_processed=10
        )
        assert cid > 0

        checkpoint = await memory.get_latest_checkpoint("gmail", "test@gmail.com")
        assert checkpoint is not None
        assert checkpoint['cursor'] == "abc123"
        assert checkpoint['items_processed'] == 10


class TestRouter:
    """Test mode router."""

    @pytest.fixture
    def router(self):
        """Create router instance."""
        return Router()

    def test_modes_loaded(self, router):
        """Test modes are loaded from config."""
        assert 'conversation' in router.available_modes
        assert 'secretaire' in router.available_modes
        assert router.current_mode == 'conversation'

    def test_mode_switching(self, router):
        """Test switching between modes."""
        assert router.switch_mode('secretaire')
        assert router.current_mode == 'secretaire'
        assert router.switch_mode('conversation')
        assert router.current_mode == 'conversation'

        # Invalid mode
        assert not router.switch_mode('invalid')
        assert router.current_mode == 'conversation'

    def test_mode_context(self, router):
        """Test mode context includes system prompt and tools."""
        ctx = router.get_current_context()
        assert 'mode' in ctx
        assert 'system_prompt' in ctx
        assert 'tools' in ctx
        assert 'permissions' in ctx
        assert 'memory_namespace' in ctx

    def test_permissions(self, router):
        """Test permission checking."""
        router.switch_mode('conversation')
        assert router.check_permission('chat')
        assert not router.check_permission('email_send')

        router.switch_mode('secretaire')
        assert router.check_permission('email_read')
        assert router.check_permission('email_send')
        assert router.check_permission('calendar_write')

    def test_available_tools(self, router):
        """Test tool listing per mode."""
        router.switch_mode('conversation')
        assert router.get_available_tools() == []

        router.switch_mode('secretaire')
        tools = router.get_available_tools()
        assert 'gmail_collect' in tools
        assert 'calendar_write' in tools


class TestMode:
    """Test Mode class."""

    @pytest.fixture
    def router(self):
        """Create router instance."""
        return Router()

    def test_mode_creation_with_nonexistent_prompt(self):
        """Test Mode uses config fallback when prompt file doesn't exist."""
        mode_config = {
            'system_prompt': 'config/prompts/nonexistent.yaml',
            'tools': ['tool1'],
            'permissions': ['perm1'],
            'memory_namespace': 'test_ns'
        }
        mode = Mode('test_mode', mode_config)

        assert mode.name == 'test_mode'
        assert mode.memory_namespace == 'test_ns'
        assert 'tool1' in mode.tools
        assert 'perm1' in mode.permissions

    def test_router_mode_tools_and_permissions(self, router):
        """Test router loads tools and permissions from config."""
        # Conversation mode
        router.switch_mode('conversation')
        assert router.get_available_tools() == []
        assert router.check_permission('chat')
        assert not router.check_permission('email_send')
        assert router.get_memory_namespace() == 'conversation_history'

        # Secrétaire mode
        router.switch_mode('secretaire')
        tools = router.get_available_tools()
        assert 'gmail_collect' in tools
        assert 'calendar_write' in tools
        assert router.check_permission('email_read')
        assert router.check_permission('email_send')
        assert router.check_permission('calendar_write')
        assert router.get_memory_namespace() == 'secretaire_memory'


if __name__ == "__main__":
    pytest.main([__file__, "-v"])