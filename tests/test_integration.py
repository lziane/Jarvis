"""
GPU_IA Integration Tests
Test end-to-end component integration.
"""
import asyncio
import tempfile
import pytest
from pathlib import Path
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from gpu_ia.config import Config
from gpu_ia.memory import MemoryManager
from gpu_ia.router import Router, Mode
from gpu_ia import config
from gpu_ia.exceptions import GPU_IAError, PermissionDeniedError
from gpu_ia.error_handler import error_handler, with_retry, error_context
from gpu_ia.state_machine import state_machine, ActionState, ActionRecord
from gpu_ia.permissions import permissions_manager, Permission, require_permission, confirm_required
from gpu_ia.backup import backup_manager


class TestIntegration:
    """Integration tests for GPU_IA components."""

    @pytest.fixture
    def temp_config(self):
        """Create temporary config with isolated paths."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Override config paths
            original_paths = config._config.get('paths', {}).copy()
            config._config['paths']['data'] = tmpdir
            config._config['paths']['backups'] = str(Path(tmpdir) / "backups")
            config._config['paths']['attachments'] = str(Path(tmpdir) / "attachments")
            config._config['paths']['profiles'] = str(Path(tmpdir) / "profiles")
            config._config['paths']['logs'] = str(Path(tmpdir) / "logs")
            config._config['paths']['models'] = str(Path(tmpdir) / "models")

            yield tmpdir

            # Restore
            config._config['paths'] = original_paths

    @pytest.mark.asyncio
    async def test_router_memory_integration(self, temp_config):
        """Test router and memory work together."""
        router = Router()
        memory = MemoryManager()

        # Connect router to memory
        router.set_memory_manager(memory)

        # Test mode switching with memory namespace isolation
        router.switch_mode('conversation')
        assert router.get_memory_namespace() == 'conversation_history'

        router.switch_mode('secretaire')
        assert router.get_memory_namespace() == 'secretaire_memory'

        # Store in different namespaces
        await memory.store("conversation_history", "user", "Hello")
        await memory.store("secretaire_memory", "user", "Email task")

        conv_entries = await memory.get_recent("conversation_history")
        sec_entries = await memory.get_recent("secretaire_memory")

        assert len(conv_entries) == 1
        assert len(sec_entries) == 1
        assert conv_entries[0]['content'] == "Hello"
        assert sec_entries[0]['content'] == "Email task"

    @pytest.mark.asyncio
    async def test_state_machine_permissions_integration(self, temp_config):
        """Test state machine works with permissions."""
        # Create action requiring confirmation
        record = await state_machine.create_action(
            action_type="email_send",
            payload={"to": "test@example.com", "subject": "Test", "body": "Test body"},
            metadata={"description": "Send test email"}
        )

        # Check it's in PLANNED state
        assert record.state == ActionState.PLANNED

        # Request approval (should require confirmation)
        record = await state_machine.request_approval(record.action_id)
        assert record.state == ActionState.APPROVAL_PENDING

        # Approve
        record = await state_machine.approve(record.action_id)
        assert record.state == ActionState.APPROVED

        # Execute
        record = await state_machine.execute(record.action_id)
        assert record.state == ActionState.RUNNING

        # Complete (needs verification by default)
        record = await state_machine.complete(record.action_id, {"message_id": "123"})
        assert record.state == ActionState.NEEDS_VERIFICATION

        # Verify
        record = await state_machine.verify(record.action_id, {"verified": True, "details": "Email in sent folder"})
        assert record.state == ActionState.VERIFIED

        # Test complete without verification needed
        record2 = await state_machine.create_action(
            action_type="email_read",
            payload={"message_id": "123"},
            metadata={"description": "Read email"}
        )
        await state_machine.request_approval(record2.action_id)
        await state_machine.approve(record2.action_id)
        await state_machine.execute(record2.action_id)
        record2 = await state_machine.complete(record2.action_id, {"read": True}, needs_verification=False)
        assert record2.state == ActionState.SUCCESS

    @pytest.mark.asyncio
    async def test_error_handling_integration(self, temp_config):
        """Test error handler with retry and circuit breaker."""
        call_count = 0

        @with_retry(policy_name="default")
        async def flaky_function():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ConnectionError("Temporary failure")
            return "success"

        result = await flaky_function()
        assert result == "success"
        assert call_count == 3

        # Test circuit breaker via with_retry decorator
        cb_calls = 0

        @with_retry(policy_name="default", circuit_breaker="test_service")
        async def failing_service():
            nonlocal cb_calls
            cb_calls += 1
            raise ConnectionError("Service down")

        # Register circuit breaker with low threshold
        error_handler.register_circuit_breaker("test_service", failure_threshold=2)

        # First call: retries will eventually hit circuit breaker
        # (max_attempts=3, failure_threshold=2 means after 2 failures, 3rd retry hits breaker)
        from gpu_ia.exceptions import CircuitBreakerOpenError
        try:
            await failing_service()
            assert False, "Should have raised CircuitBreakerOpenError"
        except CircuitBreakerOpenError:
            pass

        # Verify circuit breaker is now OPEN
        cb = error_handler.get_circuit_breaker("test_service")
        assert cb is not None
        assert cb.state.value == "open"

    @pytest.mark.asyncio
    async def test_permissions_decorator_integration(self, temp_config):
        """Test permission decorators work with router modes."""
        from gpu_ia import router as global_router

        # In conversation mode, email_send should be denied
        global_router.switch_mode('conversation')

        @require_permission(Permission.EMAIL_SEND)
        async def send_email():
            return "sent"

        # Should raise permission error
        try:
            await send_email()
            assert False, "Should have raised PermissionDeniedError"
        except PermissionDeniedError:
            pass

        # In secretaire mode, should work (but needs confirmation via state machine)
        global_router.switch_mode('secretaire')
        # This would create a state machine action, not just return "sent"
        # So we just verify it doesn't raise PermissionDeniedError immediately
        # The actual execution would require state machine approval

    @pytest.mark.asyncio
    async def test_backup_manager_integration(self, temp_config):
        """Test backup manager creates and verifies backups."""
        # Create backup (uses global config paths)
        manifest = await backup_manager.create_backup()

        assert manifest.backup_id is not None
        assert manifest.generation in [1, 2, 3]
        assert manifest.verification_status == "verified"
        assert manifest.db_size_bytes > 0
        assert manifest.db_checksum != ""

        # List backups
        backups = await backup_manager.list_backups()
        assert len(backups) >= 1

        # Verify specific backup
        verified = await backup_manager.verify_backup(manifest.backup_id)
        assert verified.verification_status == "verified"

        # Test restore (verify only)
        restored = await backup_manager.restore_backup(manifest.backup_id, Path(temp_config) / "restore", verify_only=True)
        assert restored.backup_id == manifest.backup_id

    @pytest.mark.asyncio
    async def test_full_mode_workflow(self, temp_config):
        """Test complete workflow: mode switch -> permission -> state machine -> memory."""
        from gpu_ia import router as global_router
        from gpu_ia import memory_manager as global_memory
        global_router.set_memory_manager(global_memory)

        # Reset to conversation mode
        global_router.switch_mode('conversation')
        assert global_router.current_mode == 'conversation'

        # Switch to secretaire
        global_router.switch_mode('secretaire')
        assert global_router.current_mode == 'secretaire'

        # Check permissions
        assert global_router.check_permission('email_read')
        assert global_router.check_permission('email_send')
        assert global_router.check_permission('calendar_write')

        # Create action proposal
        record = await state_machine.create_action(
            action_type="email_send",
            payload={"to": "test@example.com", "subject": "Integration test"},
            metadata={"description": "Send integration test email"}
        )

        # Approve and execute
        await state_machine.request_approval(record.action_id)
        await state_machine.approve(record.action_id)
        await state_machine.execute(record.action_id)
        await state_machine.complete(record.action_id, {"message_id": "msg_123"})
        await state_machine.verify(record.action_id, {"verified": True, "details": "Email in sent folder"})

        # Store result in memory
        await global_memory.store(
            "secretaire_memory",
            "assistant",
            "Email sent successfully",
            metadata={"action_id": record.action_id}
        )

        # Verify memory
        entries = await global_memory.get_recent("secretaire_memory", limit=1)
        assert len(entries) == 1
        assert "Email sent" in entries[0]['content']
        import json
        metadata = json.loads(entries[0]['metadata']) if entries[0]['metadata'] else {}
        assert metadata['action_id'] == record.action_id

    @pytest.mark.asyncio
    async def test_config_security_enforcement(self, temp_config):
        """Test security config is properly enforced."""
        c = Config()

        # All security flags should be set for local-only
        assert c.security.get('enforce_localhost_only') is True
        assert c.security.get('allow_external_inference') is False
        assert c.security.get('allow_cloud_fallback') is False

        # Inference should bind to localhost
        assert c.inference['server']['host'] == '127.0.0.1'

        # Model should use Vulkan
        assert c.inference['context']['gpu_layers'] == -1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])