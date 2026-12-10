"""
backend/agent/nodes/context.py
"""
import asyncio
import logging
from agent.state import AgentState
from tools.git_tool import status as git_status_tool, diff as git_diff_tool

logger = logging.getLogger("angizo.agent.context")

async def gather_context(state: AgentState) -> AgentState:
    """
    [Gather Context] node.
    Fetches the git status and the working tree diff. (Code is not retrieved here: questions about
    the code are answered by tools/code_agent.py, which searches and reads what it needs.)
    """
    intent = state.get("intent")
    transcript = state.get("transcript", "")
    context_data = {}

    try:
        status = await asyncio.to_thread(git_status_tool)  # git is slow: keep the event loop free
        diff_text = await asyncio.to_thread(git_diff_tool)
        context_data["git_status"] = status
        context_data["diff_text"] = diff_text
        logger.info(f"[Context] Gathered git status: branch={status.get('branch')}, changed_files={len(status.get('changed_files', []))}, diff_len={len(diff_text)}")

    except Exception as e:
        logger.error(f"[Context] Failed to gather context: {e}")
        context_data["error"] = str(e)

    return {"context": context_data}
