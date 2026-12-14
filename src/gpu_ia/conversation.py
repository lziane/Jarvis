"""
GPU_IA Conversation Manager
Handles persistent conversation history with proper context injection for inference.
"""
import logging
from typing import Any, Dict, List, Optional

from .memory import memory_manager


logger = logging.getLogger(__name__)


class ConversationManager:
    """
    Manages conversation history per namespace (mode).
    Provides context injection for inference calls.
    """

    def __init__(self):
        self._max_context_entries = 20  # Max turns to include in context
        self._max_context_chars = 6000  # Approximate char limit for context
        self._router = None  # Set lazily to avoid circular import

    def _get_router(self):
        """Get router instance lazily."""
        if self._router is None:
            from .router import router
            self._router = router
        return self._router

    def _get_namespace(self) -> str:
        """Get current mode's memory namespace."""
        return self._get_router().get_memory_namespace()

    async def add_turn(self, role: str, content: str, metadata: Optional[Dict] = None, tokens: Optional[int] = None) -> int:
        """
        Add a conversation turn (user or assistant message).
        Returns the entry ID.
        """
        namespace = self._get_namespace()
        entry_id = await memory_manager.store(
            namespace=namespace,
            role=role,
            content=content,
            metadata=metadata,
            tokens=tokens
        )
        logger.debug(f"Added turn to {namespace}: {role} ({len(content)} chars)")
        return entry_id

    async def get_history(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Get recent conversation history for current namespace.
        Returns list of dicts with role, content, created_at, ordered oldest first.
        """
        namespace = self._get_namespace()
        limit = limit or self._max_context_entries
        return await memory_manager.get_recent(namespace, limit=limit)

    async def get_context_for_inference(self, max_entries: Optional[int] = None) -> List[Dict[str, str]]:
        """
        Get formatted conversation history for inference API.
        Returns list of {"role": "...", "content": "..."} for llama.cpp chat format.
        """
        history = await self.get_history(limit=max_entries or self._max_context_entries)

        # Convert to chat format
        messages = []
        for entry in history:
            role = entry['role']
            content = entry['content']
            if role in ('user', 'assistant', 'system'):
                messages.append({"role": role, "content": content})

        return messages

    async def build_prompt_with_history(self, user_message: str, system_prompt: str) -> List[Dict[str, str]]:
        """
        Build complete messages array for inference including:
        1. System prompt
        2. Conversation history (trimmed to fit context)
        3. Current user message
        """
        # Get history
        history = await self.get_context_for_inference()

        # Build messages: system + history + current user
        messages = [{"role": "system", "content": system_prompt}]
        messages.extend(history)
        messages.append({"role": "user", "content": user_message})

        return messages

    async def clear(self) -> int:
        """Clear all conversation history for current namespace."""
        namespace = self._get_namespace()
        with memory_manager._get_conn() as conn:
            cursor = conn.execute("DELETE FROM conversations WHERE namespace = ?", (namespace,))
            conn.commit()
            logger.info(f"Cleared conversation history for {namespace}: {cursor.rowcount} entries")
            return cursor.rowcount

    async def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Search conversation history using FTS5."""
        namespace = self._get_namespace()
        return await memory_manager.search(namespace, query, limit)

    def get_stats(self) -> Dict[str, Any]:
        """Get conversation statistics for current namespace."""
        namespace = self._get_namespace()
        stats = memory_manager.get_stats()
        ns_stats = stats.get('namespaces', {}).get(namespace, {})
        return {
            "namespace": namespace,
            "count": ns_stats.get('count', 0),
            "oldest": ns_stats.get('oldest'),
            "newest": ns_stats.get('newest'),
            "db_size_mb": stats.get('db_size_mb', 0)
        }


# Global instance
conversation_manager = ConversationManager()