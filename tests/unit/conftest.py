"""Shared fixtures for unit tests."""

from __future__ import annotations

import pytest

from maverick.runtime_hooks import pr_guard
from maverick.session_review.parser import SessionData, ToolCall


@pytest.fixture(autouse=True)
def _no_ambient_kiro_session(monkeypatch):
    """Tests control session ids explicitly; never inherit a live Kiro session."""
    monkeypatch.delenv("KIRO_SESSION_ID", raising=False)


@pytest.fixture
def empty_session() -> SessionData:
    """A minimal SessionData with no activity."""
    return SessionData(
        session_id="test-session-001",
        project_path="/home/user/project",
        git_branch="feat/test",
        created="2026-01-15T10:00:00Z",
        modified="2026-01-15T11:00:00Z",
        model="claude-sonnet-4-20250514",
    )


@pytest.fixture
def session_with_maverick(empty_session: SessionData) -> SessionData:
    """A session where Maverick plugin was loaded but not invoked."""
    empty_session.skills_available = [
        "maverick:do-issue-solo",
        "maverick:do-issue-guided",
        "maverick:mav-bp-logging",
    ]
    return empty_session


@pytest.fixture
def session_with_workflow(session_with_maverick: SessionData) -> SessionData:
    """A session where a Maverick workflow was invoked."""
    session_with_maverick.skills_invoked = ["maverick:do-issue-solo", "do-issue-solo"]
    return session_with_maverick


def make_bash_tool_call(command: str, timestamp: str = "2026-01-15T10:30:00Z") -> ToolCall:
    """Helper to create a Bash ToolCall."""
    return ToolCall(
        timestamp=timestamp,
        tool_name="Bash",
        input_data={"command": command},
    )


def make_edit_tool_call(
    file_path: str, timestamp: str = "2026-01-15T10:30:00Z"
) -> ToolCall:
    """Helper to create an Edit ToolCall."""
    return ToolCall(
        timestamp=timestamp,
        tool_name="Edit",
        input_data={"file_path": file_path, "old_string": "x", "new_string": "y"},
        file_path=file_path,
    )


@pytest.fixture(autouse=True)
def _isolate_claims_registry(tmp_path, monkeypatch):
    """Keep the local claims registry out of the developer's real home dir.

    coordinator.claim()/takeover()/release() write to
    ~/.maverick/active-claims.json (the SessionEnd-hook / autonomous-mode
    registry). Any test that exercises them without patching the path
    would pollute — and be polluted by — the machine's real registry.
    Discovered when fake test claims (me/r#42) showed up in the real file.
    """
    from maverick import coordinator

    monkeypatch.setattr(
        coordinator,
        "_claims_registry_path",
        lambda: tmp_path / "active-claims.json",
    )


# Scope-guard pull-request rule: no test reaches GitHub.


@pytest.fixture(autouse=True)
def _no_gh(monkeypatch):
    """No test reaches GitHub: an unstubbed base lookup fails (closed)."""
    monkeypatch.setattr(pr_guard, "_gh_output", lambda cwd, args, extra_env: None)


@pytest.fixture
def gh_base(monkeypatch):
    """Stub the guard's one gh call; record every call it makes."""
    calls: list[list[str]] = []

    def install(answer):
        def fake(cwd, args, extra_env):
            calls.append(list(args))
            return answer(args) if callable(answer) else answer

        monkeypatch.setattr(pr_guard, "_gh_output", fake)
        return calls

    return install


@pytest.fixture(autouse=True)
def _fresh_grant_lookups():
    """The grant look-up is memoised per hook run; each test is a new run."""
    from maverick.runtime_hooks import session_grant

    caches = (session_grant.grant, session_grant._origin_repo, session_grant._checkout_issue)
    for cached in caches:
        cached.cache_clear()
    yield
    for cached in caches:
        cached.cache_clear()


def _git(cwd, *args: str) -> None:
    import subprocess

    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def story_checkout(tmp_path):
    """Make a git checkout whose origin and branch name a repo and issue.

    ``story_checkout(repo="o/r", branch="feat/1-x", path=None)`` returns the
    checkout's path; *path* defaults to ``tmp_path``. ``repo=None`` leaves
    the checkout without an origin.
    """

    def make(repo: str | None = "o/r", branch: str | None = "feat/1-x", path=None):
        root = path or tmp_path
        root.mkdir(parents=True, exist_ok=True)
        _git(root, "init", "-q", "-b", branch or "main")
        if repo is not None:
            _git(root, "remote", "add", "origin", f"https://github.com/{repo}.git")
        return root

    return make
