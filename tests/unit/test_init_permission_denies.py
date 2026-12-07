"""Tests for init's permission-deny writer (scope-guard second layer)."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest

from maverick.init import (
    PERMISSION_DENY_RULES,
    _missing_permission_denies,
    write_permission_denies,
)
from maverick.init import main as init_main


def _read_settings(project: Path) -> dict:
    return json.loads((project / ".claude" / "settings.json").read_text())


class TestWritePermissionDenies:
    def test_creates_settings_from_scratch(self, tmp_path: Path):
        assert write_permission_denies(tmp_path) is True
        deny = _read_settings(tmp_path)["permissions"]["deny"]
        assert list(PERMISSION_DENY_RULES) == deny

    def test_preserves_existing_content(self, tmp_path: Path):
        settings_dir = tmp_path / ".claude"
        settings_dir.mkdir()
        (settings_dir / "settings.json").write_text(
            json.dumps(
                {
                    "env": {"FOO": "bar"},
                    "permissions": {"allow": ["Bash(ls*)"], "deny": ["WebFetch"]},
                }
            )
        )
        assert write_permission_denies(tmp_path) is True
        settings = _read_settings(tmp_path)
        assert settings["env"] == {"FOO": "bar"}
        assert settings["permissions"]["allow"] == ["Bash(ls*)"]
        assert settings["permissions"]["deny"][0] == "WebFetch"
        for rule in PERMISSION_DENY_RULES:
            assert rule in settings["permissions"]["deny"]

    def test_idempotent(self, tmp_path: Path):
        assert write_permission_denies(tmp_path) is True
        assert write_permission_denies(tmp_path) is False
        deny = _read_settings(tmp_path)["permissions"]["deny"]
        assert len(deny) == len(PERMISSION_DENY_RULES)

    def test_unparseable_settings_left_untouched(self, tmp_path: Path, capsys):
        settings_dir = tmp_path / ".claude"
        settings_dir.mkdir()
        original = "{invalid json"
        (settings_dir / "settings.json").write_text(original)
        assert write_permission_denies(tmp_path) is False
        assert (settings_dir / "settings.json").read_text() == original
        assert "Warning" in capsys.readouterr().out

    def test_non_object_settings_left_untouched(self, tmp_path: Path):
        settings_dir = tmp_path / ".claude"
        settings_dir.mkdir()
        (settings_dir / "settings.json").write_text("[1, 2]")
        assert write_permission_denies(tmp_path) is False


class TestMissingPermissionDenies:
    def test_all_missing_when_no_settings(self, tmp_path: Path):
        assert _missing_permission_denies(tmp_path) == list(PERMISSION_DENY_RULES)

    def test_partial(self, tmp_path: Path):
        settings_dir = tmp_path / ".claude"
        settings_dir.mkdir()
        (settings_dir / "settings.json").write_text(
            json.dumps({"permissions": {"deny": [PERMISSION_DENY_RULES[0]]}})
        )
        missing = _missing_permission_denies(tmp_path)
        assert PERMISSION_DENY_RULES[0] not in missing
        assert len(missing) == len(PERMISSION_DENY_RULES) - 1


WORKFLOW_RULES = {"Edit(.github/workflows/**)", "Write(.github/workflows/**)"}
ON = {"autonomous_infra": ["workflow-steps"]}


class TestAutonomousInfraSetting:
    """#169: init leaves the workflow deny rules out while the setting is on."""

    @pytest.mark.parametrize(
        "guards,expect_workflow_rules",
        [
            (None, True),
            ({}, True),
            ({"autonomous_infra": []}, True),
            ({"autonomous_infra": ["bogus"]}, True),
            (ON, False),
            ({"autonomous_infra": ["workflow-path-filters"]}, False),
        ],
    )
    def test_write(self, tmp_path: Path, guards, expect_workflow_rules):
        assert write_permission_denies(tmp_path, guards) is True
        deny = set(_read_settings(tmp_path)["permissions"]["deny"])
        assert WORKFLOW_RULES.issubset(deny) is expect_workflow_rules
        assert "Bash(git push --force*)" in deny

    @pytest.mark.parametrize("guards,expected", [(None, 4), (ON, 2)])
    def test_missing(self, tmp_path: Path, guards, expected):
        assert len(_missing_permission_denies(tmp_path, guards)) == expected

    def test_existing_rules_are_not_removed(self, tmp_path: Path):
        assert write_permission_denies(tmp_path) is True
        assert write_permission_denies(tmp_path, ON) is False
        assert WORKFLOW_RULES.issubset(set(_read_settings(tmp_path)["permissions"]["deny"]))

    def test_turning_the_setting_off_restores_them(self, tmp_path: Path):
        write_permission_denies(tmp_path, ON)
        assert write_permission_denies(tmp_path, {}) is True
        assert WORKFLOW_RULES.issubset(set(_read_settings(tmp_path)["permissions"]["deny"]))

    @pytest.mark.parametrize("guards,listed", [({}, True), (ON, False)])
    @pytest.mark.parametrize("dry_run", [True, False])
    def test_init_main_reads_the_project_config(
        self, tmp_path: Path, monkeypatch, capsys, guards, listed, dry_run
    ):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": guards, "git_workflow": {}})
        )
        args = Namespace(
            override=None, add=None, remove=None, dry_run=dry_run, platform=None,
            runtime=["claude"],
        )
        init_main(args)
        if dry_run:
            out = capsys.readouterr().out
            assert ("Edit(.github/workflows/**)" in out) is listed
            assert not (tmp_path / ".claude").exists()
        else:
            deny = set(_read_settings(tmp_path)["permissions"]["deny"])
            assert WORKFLOW_RULES.issubset(deny) is listed
