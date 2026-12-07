"""Tests for maverick.cli — argument parsing and command dispatch."""

from __future__ import annotations

import pytest

from maverick.cli import main


class TestCliParsing:
    """Test that the CLI parser accepts and rejects the expected arguments."""

    def test_no_command_exits(self):
        with pytest.raises(SystemExit):
            from unittest.mock import patch

            with patch("sys.argv", ["maverick"]):
                main()

    def test_init_dry_run(self, monkeypatch: pytest.MonkeyPatch):
        from unittest.mock import MagicMock, patch

        mock_init = MagicMock()
        monkeypatch.setattr("sys.argv", ["maverick", "init", "--dry-run"])

        with patch("maverick.init.main", mock_init):
            main()
        assert mock_init.called
        args = mock_init.call_args[0][0]
        assert args.dry_run is True

    def test_init_with_override(self, monkeypatch: pytest.MonkeyPatch):
        from unittest.mock import MagicMock, patch

        mock_init = MagicMock()
        monkeypatch.setattr("sys.argv", ["maverick", "init", "--override", "nodejs", "python"])

        with patch("maverick.init.main", mock_init):
            main()
        args = mock_init.call_args[0][0]
        assert args.override == ["nodejs", "python"]

    def test_plugin_install(self, monkeypatch: pytest.MonkeyPatch):
        from unittest.mock import MagicMock, patch

        mock_plugin = MagicMock()
        monkeypatch.setattr("sys.argv", ["maverick", "plugin", "install", "--dev"])

        with patch("maverick.plugin.main", mock_plugin):
            main()
        mock_plugin.assert_called_once_with("install", dev=True, clean=False)

    def test_clean_dry_run(self, monkeypatch: pytest.MonkeyPatch):
        from unittest.mock import MagicMock, patch

        mock_clean = MagicMock()
        monkeypatch.setattr("sys.argv", ["maverick", "clean", "--dry-run"])

        with patch("maverick.init.clean", mock_clean):
            main()
        mock_clean.assert_called_once_with(dry_run=True)

    def test_invalid_plugin_action(self):
        from unittest.mock import patch

        with patch("sys.argv", ["maverick", "plugin", "invalid"]):
            with pytest.raises(SystemExit):
                main()

    @pytest.mark.parametrize(
        "argv",
        [
            ["maverick", "issue", "policy"],
            ["maverick", "task-progress", "read", "owner/repo", "1"],
            ["maverick", "coord", "read", "owner/repo", "1"],
        ],
    )
    def test_subcommand_dispatches_to_coord_cli(self, monkeypatch, argv):
        """All coord_cli-owned top-level subcommands must be in the dispatch
        allow-list in cli.py. Regression for the silent-exit bug where
        `maverick issue policy` would exit 0 without running anything
        because the subcommand wasn't routed."""
        from unittest.mock import MagicMock, patch

        mock_dispatch = MagicMock(return_value=0)
        monkeypatch.setattr("sys.argv", argv)

        with patch("maverick.coord_cli.dispatch", mock_dispatch):
            with pytest.raises(SystemExit) as excinfo:
                main()

        assert excinfo.value.code == 0
        assert mock_dispatch.called


class TestAgentModelCommand:
    """#181: `maverick agent-model` prints an agent's routed model."""

    def _run(self, monkeypatch, capsys, argv, routes):
        monkeypatch.setattr("maverick.agent_model_cli.read_agent_models", lambda: routes)
        monkeypatch.setattr("sys.argv", ["maverick", "agent-model", *argv])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 0
        return capsys.readouterr().out

    def test_prints_route(self, monkeypatch, capsys):
        out = self._run(
            monkeypatch, capsys, ["agent-issue-analyst"], {"agent-issue-analyst": "sonnet"}
        )
        assert out == "sonnet\n"

    def test_prints_empty_line_when_unrouted(self, monkeypatch, capsys):
        out = self._run(monkeypatch, capsys, ["agent-code-reviewer"], {})
        assert out == "\n"

    def test_lists_every_route_as_json(self, monkeypatch, capsys):
        import json

        routes = {"agent-issue-analyst": "sonnet", "agent-tech-docs-writer": "haiku"}
        out = self._run(monkeypatch, capsys, ["--json"], routes)
        assert json.loads(out) == routes


class TestAgentEffortCommand:
    """#186: `maverick agent-effort` prints an agent's effort override."""

    def _run(self, monkeypatch, capsys, argv, routes):
        monkeypatch.setattr("maverick.agent_model_cli.read_agent_effort", lambda: routes)
        monkeypatch.setattr("sys.argv", ["maverick", "agent-effort", *argv])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 0
        return capsys.readouterr().out

    def test_prints_override(self, monkeypatch, capsys):
        out = self._run(
            monkeypatch, capsys, ["agent-implementer"], {"agent-implementer": "xhigh"}
        )
        assert out == "xhigh\n"

    def test_prints_empty_line_without_override(self, monkeypatch, capsys):
        out = self._run(monkeypatch, capsys, ["agent-code-reviewer"], {})
        assert out == "\n"

    def test_lists_as_tab_separated_text(self, monkeypatch, capsys):
        routes = {"agent-tech-docs-writer": "low", "agent-issue-analyst": "high"}
        out = self._run(monkeypatch, capsys, [], routes)
        assert out == "agent-issue-analyst\thigh\nagent-tech-docs-writer\tlow\n"


class TestWorkflowSettingsCommand:
    """#185: `maverick workflow-settings` prints the effective workflow settings."""

    def _run(self, monkeypatch, capsys, argv, settings=None, code=0):
        from maverick.workflow_settings import default_settings

        effective = settings or default_settings()
        monkeypatch.setattr(
            "maverick.workflow_settings_cli.read_workflow_settings", lambda: effective
        )
        monkeypatch.setattr("sys.argv", ["maverick", "workflow-settings", *argv])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == code
        return capsys.readouterr()

    def test_lists_every_setting(self, monkeypatch, capsys):
        from maverick.workflow_settings import setting_keys

        out = self._run(monkeypatch, capsys, []).out
        assert [line.split()[0] for line in out.splitlines()] == setting_keys()
        assert "*" not in out

    def test_json_is_the_nested_settings(self, monkeypatch, capsys):
        import json

        from maverick.workflow_settings import WORKFLOW_SETTING_DEFAULTS

        out = self._run(monkeypatch, capsys, ["--json"]).out
        assert json.loads(out) == WORKFLOW_SETTING_DEFAULTS

    def test_single_key(self, monkeypatch, capsys):
        out = self._run(monkeypatch, capsys, ["git_workflow.merge_method"]).out
        assert out == "squash\n"

    def test_single_bool_and_list_and_unset(self, monkeypatch, capsys):
        from maverick.workflow_settings import default_settings

        settings = default_settings()
        settings["verification"]["push_flags"] = ["--no-verify"]
        assert self._run(monkeypatch, capsys, ["git_workflow.auto_merge"], settings).out == "true\n"
        assert (
            self._run(monkeypatch, capsys, ["verification.push_flags"], settings).out
            == '["--no-verify"]\n'
        )
        assert self._run(monkeypatch, capsys, ["verification.gate_command"], settings).out == "\n"

    def test_unknown_key_exits_2(self, monkeypatch, capsys):
        err = self._run(monkeypatch, capsys, ["git_workflow.story_base"], code=2).err
        assert "unknown workflow setting" in err
