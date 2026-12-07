"""#206: a subagent's Write is confined to the writable_paths its config declares."""

from __future__ import annotations

import os
import subprocess

import pytest

from maverick.registry import discover_agents
from maverick.runtime_hooks import agent_writes, scope_guard
from maverick.runtime_hooks.cli import run

from .hook_calls import claude_call

PLANNER = "agent-github-issue-planner"
AUTONOMOUS = {"MAVERICK_AUTONOMOUS": "1"}


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    return root


def _write(path: str, cwd, agent: str | None = PLANNER, tool: str = "Write", agent_id=True):
    payload = {"tool_name": tool, "tool_input": {"file_path": path}, "cwd": str(cwd)}
    if agent is not None:
        payload["agent_type"] = agent
    if agent_id:
        payload["agent_id"] = "a1"
    return claude_call(payload)


def _decide(call, env=None):
    return scope_guard.resolve(scope_guard.decide(call), call, env=env or {})


class TestConfined:
    @pytest.mark.parametrize("path", [".maverick/tmp/tasks-1.md", "./.maverick/tmp/d.md"])
    def test_inside_is_allowed(self, checkout, path):
        assert _decide(_write(path, checkout)).decision == scope_guard.ALLOW

    def test_absolute_inside_is_allowed(self, checkout):
        target = str(checkout / ".maverick" / "tmp" / "design.md")
        assert _decide(_write(target, checkout)).decision == scope_guard.ALLOW

    def test_from_a_subdirectory_globs_are_checkout_relative(self, checkout):
        sub = checkout / "src"
        sub.mkdir()
        assert _decide(_write("../.maverick/tmp/t.md", sub)).decision == scope_guard.ALLOW
        assert _decide(_write(".maverick/tmp/t.md", sub)).decision == scope_guard.DENY

    @pytest.mark.parametrize(
        "path",
        ["src/x.py", "../x", "/etc/passwd", ".maverick/tmp/../config.json", ".maverick/x.md"],
    )
    def test_outside_is_denied(self, checkout, path):
        verdict = _decide(_write(path, checkout))
        assert verdict.decision == scope_guard.DENY
        assert ".maverick/tmp/*" in verdict.reason
        # The consent advice cannot unlock this rule, so it is not offered.
        assert "coord authorize" not in verdict.reason

    def test_denied_in_every_mode(self, checkout):
        assert _decide(_write("src/x.py", checkout), AUTONOMOUS).decision == scope_guard.DENY

    def test_symlink_out_of_the_allowed_directory(self, checkout, tmp_path):
        (checkout / ".maverick" / "tmp").mkdir(parents=True)
        os.symlink(tmp_path, checkout / ".maverick" / "tmp" / "out")
        verdict = _decide(_write(".maverick/tmp/out/x.md", checkout))
        assert verdict.decision == scope_guard.DENY

    def test_story_worktree_from_the_main_checkout(self, checkout):
        story = checkout / ".maverick" / "worktrees" / "feat__42-x"
        story.mkdir(parents=True)
        (story / ".git").write_text("gitdir: elsewhere\n")  # a linked worktree's .git file
        target = story / ".maverick" / "tmp" / "design-42.md"
        assert _decide(_write(str(target), checkout)).decision == scope_guard.ALLOW
        rel = ".maverick/worktrees/feat__42-x/.maverick/tmp/design-42.md"
        assert _decide(_write(rel, checkout)).decision == scope_guard.ALLOW
        # Elsewhere in the story worktree is still outside.
        assert _decide(_write(str(story / "src" / "x.py"), checkout)).decision == scope_guard.DENY

    def test_look_alike_below_a_checkout_root(self, checkout):
        for rel in ("sub/.maverick/tmp/x.md", ".maverick/worktrees/not-a-checkout/.maverick/tmp/x.md"):
            assert _decide(_write(rel, checkout)).decision == scope_guard.DENY, rel

    def test_target_in_no_checkout(self, tmp_path):
        loose = tmp_path / "loose"
        (loose / ".maverick" / "tmp").mkdir(parents=True)
        call = _write(".maverick/tmp/x.md", loose)
        assert _decide(call).decision == scope_guard.DENY

    def test_namespaced_agent_type(self, checkout):
        call = _write("src/x.py", checkout, agent=f"maverick:{PLANNER}")
        assert _decide(call).decision == scope_guard.DENY
        call = _write(".maverick/tmp/t.md", checkout, agent=f"maverick:{PLANNER}")
        assert _decide(call).decision == scope_guard.ALLOW

    @pytest.mark.parametrize("tool", ["Edit", "NotebookEdit"])
    def test_backs_up_the_denied_edit_tools(self, checkout, tool):
        assert _decide(_write("src/x.py", checkout, tool=tool)).decision == scope_guard.DENY

    def test_analyst_is_confined_too(self, checkout):
        call = _write("src/x.py", checkout, agent="agent-issue-analyst")
        assert _decide(call).decision == scope_guard.DENY

    def test_through_the_hook_cli(self, checkout):
        out = run(
            "scope-guard",
            "claude",
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "src/x.py"},
                "cwd": str(checkout),
                "agent_id": "a1",
                "agent_type": f"maverick:{PLANNER}",
            },
            {},
        )
        assert '"permissionDecision": "deny"' in out.stdout


class TestUnchanged:
    def test_agent_without_writable_paths(self, checkout):
        call = _write("src/x.py", checkout, agent="agent-implementer")
        assert _decide(call).decision == scope_guard.ALLOW

    def test_unknown_agent(self, checkout):
        call = _write("src/x.py", checkout, agent="some-other-agent")
        assert _decide(call).decision == scope_guard.ALLOW

    @pytest.mark.parametrize("agent", ["../agents/agent-implementer", "Agent X", ""])
    def test_odd_agent_names_add_no_rule(self, checkout, agent):
        assert _decide(_write("src/x.py", checkout, agent=agent)).decision == scope_guard.ALLOW

    def test_no_agent_type(self, checkout):
        assert _decide(_write("src/x.py", checkout, agent=None)).decision == scope_guard.ALLOW

    def test_main_session_with_an_agent_type(self, checkout):
        # `claude --agent <name>` reports agent_type without agent_id.
        call = _write("src/x.py", checkout, agent_id=False)
        assert _decide(call).decision == scope_guard.ALLOW

    def test_main_session_payload_never_loads_a_config(self, checkout, monkeypatch):
        def boom(agent):
            raise AssertionError("loaded")

        monkeypatch.setattr(agent_writes, "writable_paths", boom)
        assert _decide(_write("src/x.py", checkout, agent=None)).decision == scope_guard.ALLOW

    def test_other_write_rules_still_apply_inside(self, checkout):
        # A path the agent may write is still judged by the existing rules.
        verdict = scope_guard.decide(_write(".maverick/session-auth.json", checkout))
        assert verdict.always_deny


class TestDeclarations:
    def test_hook_reads_every_agents_declaration(self):
        for agent in discover_agents():
            assert agent_writes.writable_paths(agent.name) == tuple(agent.writable_paths)

    def test_the_confined_agents(self):
        confined = {a.name for a in discover_agents() if a.writable_paths}
        assert confined == {PLANNER, "agent-issue-analyst"}
