"""Tests for maverick.workflow_settings — the per-project merge, push, gate
and implementer settings the story workflows read (#185)."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest

from maverick import config, workflow_settings
from maverick.workflow_settings import (
    WORKFLOW_SETTING_DEFAULTS,
    non_default_keys,
    read_workflow_settings,
    render_lines,
)


def _stage(tmp_path: Path, monkeypatch, user: dict | None = None, repo: dict | None = None):
    project_dir = tmp_path / ".maverick"
    project_dir.mkdir(parents=True, exist_ok=True)
    if repo is not None:
        (project_dir / "config.json").write_text(json.dumps(repo))
    monkeypatch.setattr(config, "PROJECT_CONFIG_DIR", project_dir)
    system_cfg = tmp_path / "system_config.json"
    if user is not None:
        system_cfg.write_text(json.dumps(user))
    monkeypatch.setattr(config, "SYSTEM_CONFIG_FILE", system_cfg)


class TestDefaults:
    def test_defaults_are_todays_behaviour(self):
        """A project that sets nothing must see exactly the pre-#185 workflow."""
        assert WORKFLOW_SETTING_DEFAULTS == {
            "git_workflow": {
                "merge_method": "squash",
                "auto_merge": True,
                "app_approval": True,
                "merge_as": "app",
            },
            "verification": {
                "per_task": "hooks",
                "push_flags": [],
                "gate_command": None,
                "gate_check_command": None,
                "pre_pr_commands": [],
            },
            "implementer": {"grouping": "per_task", "max_tasks": 3},
            "worktree": {"on_eject": "keep"},
        }

    def test_nothing_configured_reads_defaults(self, tmp_path: Path, monkeypatch, capsys):
        _stage(tmp_path, monkeypatch)
        assert read_workflow_settings() == WORKFLOW_SETTING_DEFAULTS
        assert capsys.readouterr().err == ""

    def test_branching_keys_alone_read_defaults(self, tmp_path: Path, monkeypatch, capsys):
        _stage(tmp_path, monkeypatch, repo={"git_workflow": {"story_base": "develop"}})
        assert read_workflow_settings() == WORKFLOW_SETTING_DEFAULTS
        assert capsys.readouterr().err == ""

    def test_defaults_are_not_shared(self, tmp_path: Path, monkeypatch):
        _stage(tmp_path, monkeypatch)
        read_workflow_settings()["verification"]["push_flags"].append("--no-verify")
        assert WORKFLOW_SETTING_DEFAULTS["verification"]["push_flags"] == []


class TestLayering:
    def test_repo_overrides_user_by_key(self, tmp_path: Path, monkeypatch):
        _stage(
            tmp_path,
            monkeypatch,
            user={"git_workflow": {"merge_method": "rebase", "auto_merge": False}},
            repo={"git_workflow": {"merge_method": "merge"}},
        )
        gw = read_workflow_settings()["git_workflow"]
        assert gw == {
            "merge_method": "merge",
            "auto_merge": False,
            "app_approval": True,
            "merge_as": "app",
        }

    def test_null_in_repo_unsets_user_gate(self, tmp_path: Path, monkeypatch):
        _stage(
            tmp_path,
            monkeypatch,
            user={"verification": {"gate_command": "make gate"}},
            repo={"verification": {"gate_command": None}},
        )
        assert read_workflow_settings()["verification"]["gate_command"] is None

    def test_dnh_values(self, tmp_path: Path, monkeypatch, capsys):
        dnh = {
            "git_workflow": {
                "merge_method": "merge",
                "auto_merge": False,
                "app_approval": False,
                "merge_as": "user",
            },
            "verification": {
                "per_task": "targeted",
                "push_flags": ["--no-verify"],
                "gate_command": "node scripts/story-gate.mjs",
                "gate_check_command": "node scripts/story-gate.mjs --check",
                "pre_pr_commands": ["node .claude/hooks/check-docs-and-synthetic-data.mjs --report"],
            },
            "implementer": {"grouping": "grouped", "max_tasks": 3},
            "worktree": {"on_eject": "destroy"},
        }
        _stage(tmp_path, monkeypatch, repo=dnh)
        assert read_workflow_settings() == dnh
        assert capsys.readouterr().err == ""


class TestValidation:
    @pytest.mark.parametrize(
        ("section", "key", "value"),
        [
            ("git_workflow", "merge_method", "fast-forward"),
            ("git_workflow", "auto_merge", "yes"),
            ("git_workflow", "app_approval", 1),
            ("git_workflow", "merge_as", "bot"),
            ("verification", "per_task", "none"),
            ("verification", "push_flags", "--no-verify"),
            ("verification", "push_flags", ["--no-verify; rm -rf /"]),
            ("verification", "push_flags", ["--force"]),
            ("verification", "push_flags", ["--force-with-lease"]),
            ("verification", "push_flags", ["-f"]),
            ("verification", "push_flags", ["--delete"]),
            ("verification", "push_flags", ["--mirror"]),
            ("verification", "push_flags", ["--repo=evil"]),
            ("verification", "push_flags", ["--receive-pack=sh -c id"]),
            ("verification", "push_flags", ["--receive-pack=git-receive-pack"]),
            ("verification", "push_flags", ["--exec=id"]),
            ("verification", "push_flags", ["--tags"]),
            ("verification", "push_flags", ["-qf"]),
            ("verification", "push_flags", ["-nq"]),
            ("verification", "push_flags", ["--no-verify", "--set-upstream"]),
            ("verification", "push_flags", ["--push-option="]),
            ("verification", "push_flags", ["--push-option=a b"]),
            ("verification", "push_flags", ["--push-option=$(id)"]),
            ("verification", "push_flags", ["-o"]),
            ("verification", "push_flags", ["-o", "--force"]),
            ("verification", "push_flags", ["-o", "x;id"]),
            ("verification", "push_flags", ["-ox"]),
            ("verification", "gate_command", 42),
            ("verification", "gate_command", "make gate\nrm -rf /"),
            ("verification", "gate_check_command", "x" * 1001),
            ("verification", "pre_pr_commands", "make report"),
            ("verification", "pre_pr_commands", ["make report", ""]),
            ("implementer", "grouping", "batched"),
            ("implementer", "max_tasks", 0),
            ("implementer", "max_tasks", 11),
            ("implementer", "max_tasks", True),
            ("implementer", "max_tasks", "3"),
            ("worktree", "on_eject", "archive"),
        ],
    )
    def test_invalid_value_warns_and_keeps_default(
        self, tmp_path: Path, monkeypatch, capsys, section, key, value
    ):
        _stage(tmp_path, monkeypatch, repo={section: {key: value}})
        assert read_workflow_settings()[section][key] == WORKFLOW_SETTING_DEFAULTS[section][key]
        assert f"warning: {section}.{key}" in capsys.readouterr().err

    def test_invalid_repo_value_keeps_user_value(self, tmp_path: Path, monkeypatch):
        _stage(
            tmp_path,
            monkeypatch,
            user={"worktree": {"on_eject": "destroy"}},
            repo={"worktree": {"on_eject": "archive"}},
        )
        assert read_workflow_settings()["worktree"]["on_eject"] == "destroy"

    def test_unknown_key_in_owned_section_warns(self, tmp_path: Path, monkeypatch, capsys):
        _stage(tmp_path, monkeypatch, repo={"verification": {"gate_comand": "make gate"}})
        assert read_workflow_settings() == WORKFLOW_SETTING_DEFAULTS
        assert "verification.gate_comand is not a known setting" in capsys.readouterr().err

    def test_section_that_is_not_an_object_warns(self, tmp_path: Path, monkeypatch, capsys):
        _stage(tmp_path, monkeypatch, repo={"implementer": "grouped"})
        assert read_workflow_settings() == WORKFLOW_SETTING_DEFAULTS
        assert "implementer is not an object" in capsys.readouterr().err

    def test_plausible_push_flags_pass(self, tmp_path: Path, monkeypatch, capsys):
        flags = [
            "--no-verify",
            "-q",
            "--quiet",
            "-v",
            "--verbose",
            "--atomic",
            "--follow-tags",
            "--push-option=ci.skip",
            "-o",
            "ci.variable=KEY=value",
        ]
        _stage(
            tmp_path,
            monkeypatch,
            repo={"verification": {"per_task": "targeted", "push_flags": flags}},
        )
        assert read_workflow_settings()["verification"]["push_flags"] == flags
        assert capsys.readouterr().err == ""

    def test_push_flags_without_targeted_warn(self, tmp_path: Path, monkeypatch, capsys):
        _stage(tmp_path, monkeypatch, repo={"verification": {"push_flags": ["--no-verify"]}})
        read_workflow_settings()
        assert "applies only when verification.per_task is targeted" in capsys.readouterr().err


class TestRendering:
    def test_non_default_keys(self):
        settings = workflow_settings.default_settings()
        settings["git_workflow"]["auto_merge"] = False
        settings["verification"]["gate_command"] = "make gate"
        assert non_default_keys(settings) == [
            "git_workflow.auto_merge",
            "verification.gate_command",
        ]

    def test_render_marks_non_defaults(self):
        settings = workflow_settings.default_settings()
        settings["implementer"]["grouping"] = "grouped"
        lines = render_lines(settings)
        assert len(lines) == len(workflow_settings.setting_keys())
        grouping = next(line for line in lines if line.startswith("implementer.grouping"))
        assert grouping.endswith("grouped  *")
        gate = next(line for line in lines if line.startswith("verification.gate_command"))
        assert gate.endswith("(unset)")
        flags = next(line for line in lines if line.startswith("verification.push_flags"))
        assert flags.endswith("[]")


class TestHealingAndInit:
    def test_git_workflow_keys_do_not_trip_healing(self):
        raw = {
            "git_workflow": {
                "merge_method": "merge",
                "auto_merge": False,
                "app_approval": False,
                "merge_as": "user",
            }
        }
        assert config._has_unknown_keys(raw) == []

    def test_config_knows_every_git_workflow_setting(self):
        assert config.WORKFLOW_GIT_KEYS == set(WORKFLOW_SETTING_DEFAULTS["git_workflow"])

    def test_healing_keeps_blocks_outside_the_schema(self, tmp_path: Path, monkeypatch):
        path = tmp_path / "config.json"
        path.write_text(
            json.dumps(
                {
                    "worker": {"stale_key": 1},
                    "verification": {"per_task": "targeted"},
                    "agent_models": {"agent-issue-analyst": "sonnet"},
                    "git_workflow": {"merge_method": "merge"},
                }
            )
        )
        healed = config._load_and_heal(path)
        assert healed["verification"] == {"per_task": "targeted"}
        assert healed["agent_models"] == {"agent-issue-analyst": "sonnet"}
        assert healed["git_workflow"]["merge_method"] == "merge"
        assert "stale_key" not in healed["worker"]

    def test_init_keeps_settings_and_writes_none_unasked(self, tmp_path: Path, monkeypatch):
        from maverick import init

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(init, "write_permission_denies", lambda _p, _guards=None: False)
        args = Namespace(
            override=None, add=None, remove=None, dry_run=False, platform=None, runtime=["claude"]
        )
        init.main(args)
        written = json.loads((tmp_path / ".maverick" / "config.json").read_text())
        assert "verification" not in written
        assert not set(written["git_workflow"]) & config.WORKFLOW_GIT_KEYS

        written["verification"] = {"per_task": "targeted"}
        written["git_workflow"]["auto_merge"] = False
        (tmp_path / ".maverick" / "config.json").write_text(json.dumps(written))
        init.main(args)
        rewritten = json.loads((tmp_path / ".maverick" / "config.json").read_text())
        assert rewritten["verification"] == {"per_task": "targeted"}
        assert rewritten["git_workflow"]["auto_merge"] is False
