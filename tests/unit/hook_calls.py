"""Tool calls for the scope-guard tests, shaped the way the hook receives them."""

from __future__ import annotations

from maverick.runtime_hooks import scope_guard
from maverick.runtime_hooks.adapters import ClaudeAdapter, ToolCall


def claude_call(payload: dict) -> ToolCall:
    """Normalize a Claude Code PreToolUse payload the way the hook does."""
    return ClaudeAdapter().normalize(payload).tool or ToolCall("other")


def bash_call(command: str, cwd: str = ".") -> ToolCall:
    return claude_call({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd})


def edit_call(path: str, cwd: str = ".") -> ToolCall:
    return claude_call({"tool_name": "Edit", "tool_input": {"file_path": path}, "cwd": cwd})


def asks_then_denies(guard, command: str) -> None:
    """ASK in an interactive session, DENY under MAVERICK_AUTONOMOUS=1."""
    call = bash_call(command)
    verdict = guard.decide(call)
    assert verdict.decision == scope_guard.ASK, command
    resolved = guard.resolve(verdict, call, env={"MAVERICK_AUTONOMOUS": "1"})
    assert resolved.decision == scope_guard.DENY, command
