"""Project initialisation and clean-up commands for the Maverick CLI.

Detects technologies in the current repo, creates .maverick/config.json,
and optionally supports dry-run mode.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from argparse import Namespace
from pathlib import Path
from typing import Any

from maverick.config import (
    _DEFAULT_BRANCH_PREFIXES,
    CONFIG_DEFAULTS,
    PROJECT_CONFIG_DIR,
)
from maverick.runtime_hooks.adapters import kiro_hook_command

# Marker files → detected module name
_DETECTORS: list[tuple[str, str]] = [
    ("package.json", "nodejs"),
    ("pyproject.toml", "python"),
    ("requirements.txt", "python"),
    ("build.gradle.kts", "kotlin"),
    ("build.gradle", "java"),
    ("go.mod", "go"),
    ("Cargo.toml", "rust"),
    ("Dockerfile", "docker"),
    ("docker-compose.yml", "docker"),
    ("docker-compose.yaml", "docker"),
    (".github/workflows", "github-actions"),
    (".gitlab-ci.yml", "gitlab-ci"),
    ("azure-pipelines.yml", "azure-pipelines"),
    ("terraform", "terraform"),
    ("cdk.json", "aws-cdk"),
]


def _detect_modules() -> list[str]:
    """Scan the current directory for known technology markers."""
    cwd = Path.cwd()
    found: set[str] = set()
    for marker, module in _DETECTORS:
        if (cwd / marker).exists():
            found.add(module)
    return sorted(found)


def _detect_default_branch() -> str:
    """Detect the repo's default branch via ``gh``, falling back to ``main``."""
    try:
        result = subprocess.run(
            ["gh", "repo", "view", "--json", "defaultBranchRef", "-q",
             ".defaultBranchRef.name"],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return "main"


def _detect_git_workflow() -> dict[str, Any]:
    """Propose a ``git_workflow`` config block from detection.

    Detects the repo's default branch to decide whether the project uses
    trunk-based (``main``) or a separate integration branch (``develop``).
    The result is written once and never re-detected at runtime.
    """
    default_branch = _detect_default_branch()

    # Heuristic: if the default branch is not main/master, it's likely
    # an integration branch (e.g. develop). In that case, use it as
    # both story_base and pr_target.
    if default_branch in ("main", "master"):
        story_base = default_branch
        pr_target = default_branch
        chain = [default_branch]
    else:
        story_base = default_branch
        pr_target = default_branch
        chain = [default_branch, "main"]

    return {
        "story_base": story_base,
        "pr_target": pr_target,
        "promotion_chain": chain,
        "branch_prefixes": dict(_DEFAULT_BRANCH_PREFIXES),
    }


def main(args: Namespace) -> None:
    """Initialise a project for use with Maverick.

    Detects technologies in the current repo, creates .maverick/config.json,
    and prints what was found. Supports --override, --add, --remove, --dry-run,
    and --runtime to choose which agent runtimes to configure.
    """
    modules = _detect_modules()
    runtimes = set(getattr(args, "runtime", None) or ["claude"])

    if args.override:
        modules = sorted(set(args.override))
    else:
        if args.add:
            modules = sorted(set(modules) | set(args.add))
        if args.remove:
            modules = sorted(set(modules) - set(args.remove))

    # Build the integration block. If the file already exists and has flags
    # set, preserve them — re-running init must not erase milestones the
    # project has already reached. Always set ``init: true`` since this run
    # of init counts as "init has happened".
    config_path = PROJECT_CONFIG_DIR / "config.json"
    integration: dict[str, Any] = dict(CONFIG_DEFAULTS["integration"])
    if config_path.exists():
        try:
            existing = json.loads(config_path.read_text())
            existing_block = existing.get("integration")
            if isinstance(existing_block, dict):
                for k, v in existing_block.items():
                    if k in integration and isinstance(v, bool):
                        integration[k] = v
        except json.JSONDecodeError:
            pass
    integration["init"] = True

    # Detect git workflow settings. If re-running init, preserve existing
    # git_workflow values — the user may have customised them.
    git_workflow: dict[str, Any] = dict(CONFIG_DEFAULTS["git_workflow"])
    if config_path.exists():
        try:
            existing = json.loads(config_path.read_text())
            existing_gw = existing.get("git_workflow")
            if isinstance(existing_gw, dict):
                git_workflow.update(existing_gw)
        except json.JSONDecodeError:
            pass
    else:
        git_workflow = _detect_git_workflow()

    # Every other block (agent_models, scope_guards, verification, ...) is the
    # project's own setting: carry it over rather than wiping it.
    config: dict[str, Any] = {}
    if config_path.exists():
        try:
            existing = json.loads(config_path.read_text())
            if isinstance(existing, dict):
                config.update(existing)
        except json.JSONDecodeError:
            pass
    config.update(
        {"modules": modules, "integration": integration, "git_workflow": git_workflow}
    )

    if args.platform:
        config["platform"] = args.platform

    if args.dry_run:
        print("Detected modules:", ", ".join(modules) if modules else "(none)")
        print("Would write .maverick/config.json:")
        print(json.dumps(config, indent=2))
        if "claude" in runtimes:
            missing = _missing_permission_denies(Path("."), config.get("scope_guards"))
            if missing:
                print("Would add permission deny rules to .claude/settings.json:")
                for rule in missing:
                    print(f"  {rule}")
        if "kiro" in runtimes:
            print(f"Would write {KIRO_HOOKS_PATH}:")
            print(json.dumps(KIRO_HOOKS, indent=2))
        return

    PROJECT_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(config, indent=2) + "\n")
    print("Detected modules:", ", ".join(modules) if modules else "(none)")
    print(f"Wrote {config_path}")
    if "claude" in runtimes:
        write_permission_denies(Path("."), config.get("scope_guards"))
    if "kiro" in runtimes:
        write_kiro_hooks(Path("."))
    elif (Path(".") / ".kiro").is_dir():
        print(
            "This project has a .kiro/ directory. To enforce Maverick's scope "
            "guard in Kiro too, re-run: maverick init --runtime claude --runtime kiro"
        )


#: Baseline deny rules mirroring the scope-guard hook's hard limits. A second,
#: hook-independent enforcement layer: permission rules keep working even if
#: the user disables hooks (mav-scope-boundaries defence-in-depth).
PERMISSION_DENY_RULES = (
    "Bash(git push --force*)",
    "Bash(git push -f*)",
    "Edit(.github/workflows/**)",
    "Write(.github/workflows/**)",
)

#: Left out while ``scope_guards.autonomous_infra`` is on (#169): a deny rule
#: applies before any hook, so it would block every edit the setting allows.
#: Existing rules are never removed; turning the setting off restores them.
WORKFLOW_DENY_RULES = frozenset({"Edit(.github/workflows/**)", "Write(.github/workflows/**)"})


def _deny_rules(guards: Any) -> list[str]:
    from maverick.runtime_hooks.workflow_edit import enabled_values

    if enabled_values(guards)[0]:
        return [r for r in PERMISSION_DENY_RULES if r not in WORKFLOW_DENY_RULES]
    return list(PERMISSION_DENY_RULES)


def _missing_permission_denies(project_dir: Path, guards: Any = None) -> list[str]:
    """The baseline deny rules not yet present in .claude/settings.json."""
    settings_path = project_dir / ".claude" / "settings.json"
    existing: list[str] = []
    if settings_path.exists():
        try:
            raw = json.loads(settings_path.read_text())
            existing = list(raw.get("permissions", {}).get("deny", []))
        except (json.JSONDecodeError, AttributeError):
            return []  # unreadable settings — never risk clobbering (see writer)
    return [r for r in _deny_rules(guards) if r not in existing]


def write_permission_denies(project_dir: Path, guards: Any = None) -> bool:
    """Merge Maverick's baseline deny rules into the project's settings.json.

    Preserves everything already in the file and only appends missing rules.
    If the file exists but cannot be parsed, it is left untouched (a warning
    is printed) — init must never destroy a hand-edited settings file.
    *guards* is the project's ``scope_guards``: with ``autonomous_infra`` on,
    the workflow-file rules are not added. Returns True when the file was
    modified.
    """
    settings_path = project_dir / ".claude" / "settings.json"
    settings: dict[str, Any] = {}
    if settings_path.exists():
        try:
            settings = json.loads(settings_path.read_text())
        except json.JSONDecodeError:
            print(
                f"Warning: {settings_path} is not valid JSON — skipped adding "
                "permission deny rules. Add them manually:",
                *(f"  {r}" for r in PERMISSION_DENY_RULES),
                sep="\n",
            )
            return False
        if not isinstance(settings, dict):
            print(f"Warning: {settings_path} is not a JSON object — skipped.")
            return False

    permissions = settings.setdefault("permissions", {})
    deny = permissions.setdefault("deny", [])
    missing = [r for r in _deny_rules(guards) if r not in deny]
    if not missing:
        return False

    deny.extend(missing)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(settings, indent=2) + "\n")
    print(f"Added {len(missing)} permission deny rule(s) to {settings_path}")
    return True


#: Kiro runs project hooks from .kiro/hooks/*.json (Kiro has no plugin-level
#: hooks; Powers cannot ship them). No ``matcher``: in Kiro's V3 hook files the
#: documented "*" and alias matchers silently stop a hook firing, so the
#: adapter filters tools itself. Kiro always asks before the agent writes to
#: .kiro/hooks, so an agent cannot quietly disable its own guard.
KIRO_HOOKS_PATH = Path(".kiro") / "hooks" / "maverick.json"
_KIRO_HOOK_PREFIX = "maverick-"
_KIRO_HOOK_NOTE = (
    "Generated by `maverick init --runtime kiro`; re-run it to update. "
    "Logic lives in the maverick CLI (maverick hook ... --runtime kiro)."
)
KIRO_HOOKS: dict[str, Any] = {
    "version": "v1",
    "hooks": [
        {
            "name": "maverick-scope-guard",
            "description": "Blocks actions mav-scope-boundaries forbids. " + _KIRO_HOOK_NOTE,
            "trigger": "PreToolUse",
            "action": {
                "type": "command",
                "command": kiro_hook_command("scope-guard"),
            },
            "timeout": 30,
        },
        {
            "name": "maverick-session-release",
            "description": "Releases this session's issue claims. " + _KIRO_HOOK_NOTE,
            "trigger": "SessionEnd",
            "action": {
                "type": "command",
                "command": kiro_hook_command("session-release"),
            },
            "timeout": 90,
        },
    ],
}


def _is_maverick_kiro_hooks(path: Path) -> bool:
    """True when *path* is a hook file Maverick generated (safe to replace)."""
    try:
        data = json.loads(path.read_text())
        hooks = data.get("hooks")
        return bool(hooks) and all(
            str(h.get("name", "")).startswith(_KIRO_HOOK_PREFIX) for h in hooks
        )
    except (OSError, json.JSONDecodeError, AttributeError):
        return False


def write_kiro_hooks(project_dir: Path) -> bool:
    """Write Maverick's Kiro hook file. Returns True when the file changed.

    Replaces the file only if Maverick generated it; a hand-written file at
    the same path is left untouched with a warning.
    """
    path = project_dir / KIRO_HOOKS_PATH
    content = json.dumps(KIRO_HOOKS, indent=2) + "\n"
    if path.exists():
        if not _is_maverick_kiro_hooks(path):
            print(f"Warning: {path} exists and was not generated by Maverick — skipped.")
            return False
        if path.read_text() == content:
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    print(f"Wrote {path} (Maverick scope guard for Kiro)")
    return True


def clean(dry_run: bool = False) -> None:
    """Remove Maverick artifacts from the current project."""
    kiro_hooks = KIRO_HOOKS_PATH
    owned_kiro_hooks = kiro_hooks.exists() and _is_maverick_kiro_hooks(kiro_hooks)
    target = PROJECT_CONFIG_DIR
    if not target.exists() and not owned_kiro_hooks:
        print("Nothing to clean — .maverick/ does not exist.")
        return

    if dry_run:
        if target.exists():
            print(f"Would remove {target}/")
        if owned_kiro_hooks:
            print(f"Would remove {kiro_hooks}")
        return

    if target.exists():
        shutil.rmtree(target)
        print(f"Removed {target}/")
    if owned_kiro_hooks:
        kiro_hooks.unlink()
        print(f"Removed {kiro_hooks}")
