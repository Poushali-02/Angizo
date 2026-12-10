"""
backend/tools/editor_bridge.py

What each VS Code window's editor shows, and questions the backend can put to that window.

The extension (angizo-extension/src/editor-context.ts) sends, whenever it changes:
    {"type": "editor_context", "file": "backend/api/ws.py", "language": "python", "line": 120,
     "around": "110: ...", "selection": "...",
     "diagnostics": [{"line": 42, "severity": "error", "message": "..."}], "can": ["symbols", "context"]}
so a question like "what does this function do?" is answered from what is on screen.

The backend can ask the window (when it said it "can"):
    -> {"type": "editor_request", "id": 7, "op": "symbols", "query": "match_wake"}
    <- {"type": "editor_response", "id": 7, "result": [{"name", "kind", "file", "line"}, ...]}
    -> {"type": "editor_request", "id": 8, "op": "context"}
    <- {"type": "editor_response", "id": 8, "result": {...editor_context, with "symbol": "VoiceRouter.negotiate"}}
VS Code answers both from its language servers, so definitions are real ones, not text
matches. The function around the cursor ("symbol") is only worked out when a question is asked:
asking the language server on every keystroke delayed its own error reports. No answer within
the timeout counts as "don't know" (the caller falls back).
"""

import asyncio
import itertools
import logging
from typing import Awaitable, Callable, Optional

logger = logging.getLogger("angizo.editor")

SYMBOL_TIMEOUT_S = 2.0
CONTEXT_KEYS = ("file", "language", "line", "symbol", "around", "selection", "diagnostics", "sensitive", "dirty")


class EditorBridge:
    def __init__(self, send: Callable[[dict], Awaitable[None]]):
        self._send = send
        self.context: dict = {}
        self.can: set[str] = set()
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)

    def update(self, message: dict) -> None:
        """A new editor_context message from the window."""
        self.context = {k: message[k] for k in CONTEXT_KEYS if k in message and message[k] not in (None, "", [])}
        self.can = set(message.get("can") or [])

    def answered(self, message: dict) -> None:
        """An editor_response from the window."""
        future = self._pending.pop(message.get("id"), None)
        if future is not None and not future.done():
            future.set_result(message.get("result"))

    async def _ask(self, request: dict, timeout: float):
        """Send an editor_request and wait for its answer; None on timeout or error."""
        request_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._send({"type": "editor_request", "id": request_id, **request})
            return await asyncio.wait_for(future, timeout)
        except (asyncio.TimeoutError, Exception) as e:
            logger.info(f"[Editor] No answer to {request.get('op')}: {type(e).__name__}")
            self._pending.pop(request_id, None)
            return None

    async def current(self, timeout: float = SYMBOL_TIMEOUT_S) -> dict:
        """The editor right now, with the function around the cursor, for a question being asked.
        Falls back to the last editor_context when the window can't say."""
        if "context" in self.can:
            fresh = await self._ask({"op": "context"}, timeout)
            if isinstance(fresh, dict) and fresh:
                self.update({**fresh, "can": sorted(self.can)})
        return self.context

    async def symbols(self, name: str, timeout: float = SYMBOL_TIMEOUT_S) -> Optional[list[dict]]:
        """Definitions of `name` from VS Code's language servers, or None if the window can't say."""
        if "symbols" not in self.can or not name:
            return None
        result = await self._ask({"op": "symbols", "query": name}, timeout)
        if result is None:
            return None
        wanted = name.split(".")[-1].lower()
        found = []
        for s in result or []:
            symbol_name = str(s.get("name") or "")
            if symbol_name.lower() == wanted or symbol_name.lower().endswith("." + wanted):
                found.append({"file": s.get("file", ""), "line": s.get("line", 0),
                              "kind": s.get("kind", ""), "text": f"{s.get('kind', 'symbol')} {symbol_name}",
                              "how": "language server"})
        return found[:10]

    def close(self) -> None:
        for future in self._pending.values():
            if not future.done():
                future.cancel()
        self._pending.clear()


bridges: dict = {}  # session id -> EditorBridge
