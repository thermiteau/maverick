"""Tests for the pre-merge auth-scan gate."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pytest

from maverick import path_globs, pr_gate


class TestScanPaths:
    def test_auth_segments_hit(self):
        hits = pr_gate.scan_paths(
            [
                "src/auth/token.py",
                "app/middleware/authentication.ts",
                "lib/oauth2/client.go",
                "config/rbac/roles.yaml",
                "src/login-form.tsx",
            ]
        )
        assert len(hits) == 5

    def test_filename_tokens_hit(self):
        assert pr_gate.scan_paths(["src/auth.py"]) == ["src/auth.py"]
        assert pr_gate.scan_paths(["middleware/session_store.ts"]) == [
            "middleware/session_store.ts"
        ]

    def test_author_does_not_match_auth(self):
        assert pr_gate.scan_paths(["src/author.py", "docs/authors.md"]) == []

    def test_workflows_dir_gated(self):
        assert pr_gate.scan_paths([".github/workflows/ci.yml"]) == [
            ".github/workflows/ci.yml"
        ]
        assert pr_gate.scan_paths(["./.github/workflows/ci.yml"]) == [
            "./.github/workflows/ci.yml"
        ]

    def test_clean_paths_pass(self):
        assert (
            pr_gate.scan_paths(
                ["src/app.py", "README.md", "tests/unit/test_export.py", "docs/api.md"]
            )
            == []
        )

    def test_project_extra_tokens(self, tmp_path: Path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": {"auth_paths": ["gatekeeper"]}})
        )
        hits = pr_gate.scan_paths(["src/gatekeeper/rules.py"], project_dir=tmp_path)
        assert hits == ["src/gatekeeper/rules.py"]

    def test_corrupt_project_config_ignored(self, tmp_path: Path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text("{broken")
        assert pr_gate.scan_paths(["src/app.py"], project_dir=tmp_path) == []


class TestNarrowing:
    """#167: generic tokens must not strand PRs that cannot change auth."""

    @pytest.mark.parametrize(
        "path",
        [
            "src/tasks/task-comments-person-session.integration.test.ts",
            "web/__tests__/member-roles-card.tsx",
            "src/login.spec.js",
            "tests/unit/test_auth.py",
            "pkg/session/store_test.go",
        ],
    )
    def test_test_files_cleared(self, path):
        result = pr_gate.scan([path])
        assert result.hits == []
        assert result.cleared == {path: "test file"}

    @pytest.mark.parametrize(
        "path",
        ["src/auth/test_mode.py", "src/auth/policy.spec.json", "tests/fixtures/auth.yml"],
    )
    def test_non_test_code_named_like_tests_still_gated(self, path):
        assert pr_gate.scan([path]).auth_hits == [path]

    def test_auth_paths_exclude(self, tmp_path: Path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": {"auth_paths_exclude": ["roles", "Credentials"]}})
        )
        paths = ["src/member-roles-card.tsx", "db/seed-staff-credentials.ts", "src/auth/x.ts"]
        assert pr_gate.scan_paths(paths, project_dir=tmp_path) == ["src/auth/x.ts"]

    def test_comment_only_change_cleared(self):
        diff = pr_gate.parse_diff(
            "diff --git a/src/task-context-permissions.ts b/src/task-context-permissions.ts\n"
            "index 1..2 100644\n"
            "--- a/src/task-context-permissions.ts\n"
            "+++ b/src/task-context-permissions.ts\n"
            "@@ -1,3 +1,4 @@\n"
            " export function canEdit() {\n"
            "-  // old note\n"
            "+  // new note\n"
            "+\n"
            "   return x;\n"
        )
        result = pr_gate.scan(["src/task-context-permissions.ts"], diff=diff)
        assert result.hits == []
        assert "comment" in result.cleared["src/task-context-permissions.ts"]

    @pytest.mark.parametrize(
        "line",
        [
            "/* x */ return true;",
            "/* istanbul ignore next */ if (!isAdmin) return;",
            "*/ return true;",
            "*ptr = 0;",
            " * looks like a block comment body",
        ],
    )
    def test_code_after_or_ambiguous_comment_not_cleared(self, line):
        diff = {"src/auth/x.ts": ["// note", line]}
        assert pr_gate.scan(["src/auth/x.ts"], diff=diff).auth_hits == ["src/auth/x.ts"]

    @pytest.mark.parametrize(
        "path, line",
        [
            ("src/auth/x.ts", "// note \\"),
            ("src/auth/x.c", "/* ok */ \\"),
            ("src/auth/x.php", "// done ?> <?php"),
            ("src/auth/x.py", "# -*- coding: utf-7 -*-"),
        ],
    )
    def test_context_changing_comments_not_cleared(self, path, line):
        """A trailing backslash comments out the next, unchanged line."""
        diff = {path: [line]}
        assert pr_gate.scan([path], diff=diff).auth_hits == [path]

    def test_whole_line_block_comment_cleared(self):
        diff = {"src/auth/x.ts": ["/* note */", "// other", ""]}
        assert pr_gate.scan(["src/auth/x.ts"], diff=diff).auth_hits == []

    def test_parse_diff_added_line_starting_with_plus_plus(self):
        """A `+++ counter;` change inside a hunk is content, not a header."""
        diff = pr_gate.parse_diff(
            "diff --git a/src/auth/x.c b/src/auth/x.c\n"
            "--- a/src/auth/x.c\n"
            "+++ b/src/auth/x.c\n"
            "@@ -1,1 +1,4 @@\n"
            " int f() {\n"
            "+// note\n"
            "+++ counter;\n"
            "+if (isAdmin) return 1;\n"
        )
        assert diff == {"src/auth/x.c": ["// note", "++ counter;", "if (isAdmin) return 1;"]}
        assert pr_gate.scan(["src/auth/x.c"], diff=diff).auth_hits == ["src/auth/x.c"]

    def test_parse_diff_malformed_raises(self):
        with pytest.raises(ValueError):
            pr_gate.parse_diff("+++ b/x.py\n+code without a hunk header\n")

    def test_guard_config_is_hard_gated(self):
        result = pr_gate.scan([".maverick/config.json"], diff={".maverick/config.json": []})
        assert result.ci_hits == [".maverick/config.json"]

    def test_code_change_still_gated(self):
        diff = {"src/change-member-roles.ts": ["  // why", "  return replaceRoles(m);"]}
        assert pr_gate.scan(["src/change-member-roles.ts"], diff=diff).auth_hits == [
            "src/change-member-roles.ts"
        ]

    def test_comment_check_needs_known_language(self):
        # Markdown "#" is a heading, not a comment.
        diff = {"docs/auth.md": ["# Heading"]}
        assert pr_gate.scan(["docs/auth.md"], diff=diff).auth_hits == ["docs/auth.md"]

    def test_no_changed_lines_never_comment_only(self):
        diff = {"src/auth.py": []}  # pure rename or binary
        assert pr_gate.scan(["src/auth.py"], diff=diff).auth_hits == ["src/auth.py"]

    def test_workflows_gate_even_in_tests_dir_and_comment_only(self):
        diff = {".github/workflows/test.yml": ["# comment"]}
        assert pr_gate.scan([".github/workflows/test.yml"], diff=diff).ci_hits == [
            ".github/workflows/test.yml"
        ]

    def test_parse_diff_deleted_file_uses_old_path(self):
        diff = pr_gate.parse_diff(
            "diff --git a/src/auth.py b/src/auth.py\n"
            "deleted file mode 100644\n"
            "--- a/src/auth.py\n"
            "+++ /dev/null\n"
            "@@ -1 +0,0 @@\n"
            "-SECRET = 1\n"
        )
        assert diff == {"src/auth.py": ["SECRET = 1"]}


class TestAuthScanCli:
    def _run(self, monkeypatch, tmp_path, files, config, verdict, local=None):
        """*config* is what the PR's base branch holds; *local* the working tree."""
        from maverick import coord_cli

        monkeypatch.chdir(tmp_path)
        if local is not None:
            (tmp_path / ".maverick").mkdir()
            (tmp_path / ".maverick" / "config.json").write_text(json.dumps(local))
        base = (config or {}).get("scope_guards", {})
        monkeypatch.setattr(pr_gate, "pr_base_guards", lambda repo, pr: base)
        monkeypatch.setattr(pr_gate, "pr_changed_files", lambda repo, pr: files)
        monkeypatch.setattr(pr_gate, "pr_diff", lambda repo, pr: {})
        args = argparse.Namespace(repo="o/r", pr="1", security_verdict=verdict)
        return coord_cli._pr_auth_scan(args)

    def test_auth_hit_gates_by_default(self, monkeypatch, tmp_path):
        assert self._run(monkeypatch, tmp_path, ["src/auth.py"], None, "PASS") == 3

    def test_advisory_with_pass_does_not_gate(self, monkeypatch, tmp_path, capsys):
        config = {"scope_guards": {"auth_scan": "advisory"}}
        assert self._run(monkeypatch, tmp_path, ["src/auth.py"], config, "PASS") == 0
        assert "advisory" in capsys.readouterr().out

    @pytest.mark.parametrize("verdict", [None, "FINDINGS", "BLOCKING"])
    def test_advisory_without_pass_gates(self, monkeypatch, tmp_path, verdict):
        config = {"scope_guards": {"auth_scan": "advisory"}}
        assert self._run(monkeypatch, tmp_path, ["src/auth.py"], config, verdict) == 3

    def test_working_tree_config_ignored(self, monkeypatch, tmp_path):
        """An uncommitted local edit must not switch the gate off (#167 review)."""
        local = {"scope_guards": {"auth_scan": "advisory", "auth_paths_exclude": ["auth"]}}
        assert self._run(monkeypatch, tmp_path, ["src/auth.py"], None, "PASS", local=local) == 3

    def test_base_config_unreadable_is_scan_error(self, monkeypatch, tmp_path):
        import subprocess as sp

        from maverick import coord_cli

        monkeypatch.setattr(pr_gate, "pr_changed_files", lambda repo, pr: ["src/app.py"])

        def boom(repo, pr):
            raise sp.CalledProcessError(1, ["gh"], "", "HTTP 500")

        monkeypatch.setattr(pr_gate, "pr_base_guards", boom)
        args = argparse.Namespace(repo="o/r", pr="1", security_verdict=None)
        assert coord_cli._pr_auth_scan(args) == 2

    def test_advisory_never_covers_workflows(self, monkeypatch, tmp_path):
        config = {"scope_guards": {"auth_scan": "advisory"}}
        files = [".github/workflows/ci.yml"]
        assert self._run(monkeypatch, tmp_path, files, config, "PASS") == 3


class TestBuiltInTestRecognition:
    """#176: e2e directories and Playwright setup projects are test code."""

    @pytest.mark.parametrize(
        "path",
        [
            "saas/app/__e2e__/auth.setup.ts",
            "saas/app/__e2e__/session.teardown.ts",
            "saas/app/src/__e2e__/auth.setup.ts",
            "e2e/login.ts",
            "e2e/auth.setup.ts",
            "apps/web/e2e/auth.setup.ts",
            "packages/x/e2e/session.ts",
            "tests/e2e/login.ts",
            "web/e2e/flows/permissions-page.tsx",
            "tests/auth.setup.ts",
        ],
    )
    def test_e2e_and_setup_files_cleared(self, path):
        result = pr_gate.scan([path])
        assert result.hits == []
        assert result.cleared == {path: "test file"}
        assert result.excluded == {}

    @pytest.mark.parametrize(
        "path",
        ["src/auth.setup.ts", "src/login/db.teardown.ts", "e2e-helpers/auth.ts", "e2e/auth.json"],
    )
    def test_setup_file_outside_test_directory_still_scanned(self, path):
        assert pr_gate.scan([path]).auth_hits == [path]

    @pytest.mark.parametrize(
        "path",
        [
            # "e2e" as end-to-end encryption inside a source tree.
            "src/crypto/e2e/session.ts",
            "lib/e2e/session.py",
            "src/e2e/auth.ts",
            "app/e2e/login.ts",
            "saas/app/src/e2e/auth.setup.ts",
            "pkg/e2e/oauth/client.go",
        ],
    )
    def test_e2e_inside_source_tree_still_scanned(self, path):
        assert pr_gate.scan([path]).auth_hits == [path]

    def test_e2e_inside_source_tree_clearable_by_test_paths(self):
        result = pr_gate.scan(["src/e2e/auth.ts"], guards={"test_paths": ["src/e2e/auth.ts"]})
        assert result.excluded == {"src/e2e/auth.ts": "scope_guards.test_paths: src/e2e/auth.ts"}


class TestProjectGlobs:
    """#176: scope_guards.test_paths and auth_paths_exclude_paths."""

    def test_test_paths_match_is_excluded_and_reported(self):
        guards = {"test_paths": ["playwright/**"]}
        result = pr_gate.scan(["playwright/fixtures/auth.ts", "src/auth.ts"], guards=guards)
        assert result.auth_hits == ["src/auth.ts"]
        assert result.excluded == {
            "playwright/fixtures/auth.ts": "scope_guards.test_paths: playwright/**"
        }
        assert result.cleared == {}

    def test_test_paths_no_match_still_gated(self):
        guards = {"test_paths": ["playwright/*.ts"]}
        # `*` stays within one directory.
        result = pr_gate.scan(["playwright/fixtures/auth.ts"], guards=guards)
        assert result.auth_hits == ["playwright/fixtures/auth.ts"]
        assert result.excluded == {}

    def test_exclude_paths_match(self):
        guards = {"auth_paths_exclude_paths": ["iac/src/lib/permissions-policy.ts"]}
        paths = ["iac/src/lib/permissions-policy.ts", "src/permissions/check.ts"]
        result = pr_gate.scan(paths, guards=guards)
        assert result.auth_hits == ["src/permissions/check.ts"]
        assert result.excluded == {
            "iac/src/lib/permissions-policy.ts": (
                "scope_guards.auth_paths_exclude_paths: iac/src/lib/permissions-policy.ts"
            )
        }

    def test_exclude_paths_no_match(self):
        guards = {"auth_paths_exclude_paths": ["iac/**/permissions-policy.ts"]}
        result = pr_gate.scan(["app/src/permissions-policy.ts"], guards=guards)
        assert result.auth_hits == ["app/src/permissions-policy.ts"]

    def test_built_in_clearance_reported_before_project_glob(self):
        guards = {"test_paths": ["**/__e2e__/**"]}
        result = pr_gate.scan(["saas/app/__e2e__/auth.setup.ts"], guards=guards)
        assert result.cleared == {"saas/app/__e2e__/auth.setup.ts": "test file"}
        assert result.excluded == {}

    @pytest.mark.parametrize("key", ["test_paths", "auth_paths_exclude_paths"])
    def test_globs_never_clear_gated_files(self, key):
        guards = {key: [".github/**", ".maverick/**"]}
        paths = [".github/workflows/ci.yml", ".maverick/config.json"]
        result = pr_gate.scan(paths, guards=guards)
        assert result.ci_hits == paths
        assert result.excluded == {}

    @pytest.mark.parametrize(
        "pattern, path, expected",
        [
            ("a/**/b.ts", "a/b.ts", True),
            ("a/**/b.ts", "a/x/y/b.ts", True),
            ("**/auth.ts", "auth.ts", True),
            ("**/auth.ts", "deep/er/auth.ts", True),
            ("iac/", "iac/src/lib/permissions-policy.ts", True),
            ("iac/**", "iac/permissions.ts", True),
            ("iac/**", "iac", False),
            ("src/*.ts", "src/sub/auth.ts", False),
            ("src/?uth.ts", "src/auth.ts", True),
            ("src/[ab].ts", "src/a.ts", False),
            ("src/[ab].ts", "src/[ab].ts", True),
            ("Src/auth.ts", "src/auth.ts", False),
            ("./src/auth.ts", "src/auth.ts", True),
            ("src/auth.ts", "lib/src/auth.ts", False),
            ("a/***/b.ts", "a/x/b.ts", True),
            ("a/**/**/b.ts", "a/b.ts", True),
            ("src/a**b.ts", "src/axyb.ts", True),
            ("src/a**b.ts", "src/a/b.ts", False),
            ("**/x/**", "x/y.ts", True),
            ("src/*", "src/*", True),
        ],
    )
    def test_glob_semantics(self, pattern, path, expected):
        globs, warnings = path_globs.project_globs({"test_paths": [pattern]}, "test_paths")
        assert warnings == []
        assert globs[0].matches(path) is expected

    @pytest.mark.parametrize(
        "pattern, path",
        [
            ("******x", "a" * 200),
            ("**/" * 8 + "x.ts", "/".join(["a"] * 40) + "/y.ts"),
            ("*a" * 30 + "b", "a" * 170),
            ("a/" + "?*" * 40 + "x", "a/" + "a" * 150),
        ],
    )
    def test_no_catastrophic_backtracking(self, pattern, path):
        globs, _ = path_globs.project_globs({"k": [pattern]}, "k")
        start = time.perf_counter()
        assert globs[0].matches(path) is False
        assert time.perf_counter() - start < 0.1

    @pytest.mark.parametrize(
        "pattern, wide",
        [
            ("**/*.ts", True),
            ("*.*", True),
            ("**/auth.ts", True),
            ("src/**", True),
            ("src/**/*.ts", True),
            ("iac/", True),
            ("iac/src/lib/permissions-policy.ts", False),
            ("iac/**/permissions-policy.ts", False),
            ("saas/app/playwright/**", False),
            ("saas/app/__e2e__/**", False),
            ("**/src/**", True),
            ("*/src/**", True),
            ("**/auth/**", True),
            ("**/__e2e__/**", True),
            ("**/auth/*.ts", False),
            ("auth.ts", False),
        ],
    )
    def test_wide_classification(self, pattern, wide):
        globs, warnings = path_globs.project_globs({"k": [pattern]}, "k")
        assert warnings == []
        assert globs[0].wide is wide

    @pytest.mark.parametrize("count, warned", [(25, False), (26, True)])
    def test_count_backstop_reports_targeted_glob_as_wide(self, count, warned):
        guards = {"auth_paths_exclude_paths": ["iac/policies/**", "iac/src/lib/permissions-policy.ts"]}
        paths = [f"iac/policies/permissions-{i}.ts" for i in range(count)]
        paths.append("iac/src/lib/permissions-policy.ts")
        result = pr_gate.scan(paths, guards=guards)
        assert result.auth_hits == []
        expected = (
            [f"wide glob scope_guards.auth_paths_exclude_paths: iac/policies/** "
             f"(excluded {count} file(s) in this PR)"]
            if warned
            else []
        )
        assert result.warnings == expected

    def test_wide_glob_warned_with_count_on_every_scan(self):
        guards = {"auth_paths_exclude_paths": ["**/*-policy.ts", "iac/**/permissions.ts"]}
        paths = ["iac/permissions-policy.ts", "web/session-policy.ts", "src/auth.ts"]
        for _ in range(2):
            result = pr_gate.scan(paths, guards=guards)
            assert result.auth_hits == ["src/auth.ts"]
            assert result.warnings == [
                "wide glob scope_guards.auth_paths_exclude_paths: **/*-policy.ts "
                "(excluded 2 file(s) in this PR)"
            ]

    @pytest.mark.parametrize(
        "pattern, reason",
        [
            ("*", "matches every file"),
            ("**", "matches every file"),
            ("**/*", "matches every file"),
            ("*/**", "matches every file"),
            ("**/?*", "matches every file"),
            ("**/?", "matches every file"),
            ("?*/**", "matches every file"),
            ("*/?*", "matches every file"),
            ("***/****", "matches every file"),
            ("./", "matches every file"),
            ("/etc/auth/**", "absolute path"),
            ("~/auth.ts", "absolute path"),
            ("C:/src/auth.ts", "absolute path"),
            ("src/../auth.ts", "'..' segment"),
            ("..", "'..' segment"),
            ("src\\auth.ts", "backslash"),
            ("", "empty"),
            ("a" * 201, "longer than 200"),
        ],
    )
    @pytest.mark.parametrize("key", ["test_paths", "auth_paths_exclude_paths"])
    def test_rejected_patterns_warn_and_keep_scanning(self, key, pattern, reason):
        result = pr_gate.scan(["src/auth.ts"], guards={key: [pattern, "docs/auth/**"]})
        assert result.auth_hits == ["src/auth.ts"]
        assert len(result.warnings) == 1
        assert key in result.warnings[0] and reason in result.warnings[0]

    def test_non_list_and_non_string_entries_warn(self):
        result = pr_gate.scan(
            ["src/auth.ts"], guards={"test_paths": "src/**", "auth_paths_exclude_paths": [7]}
        )
        assert result.auth_hits == ["src/auth.ts"]
        assert result.warnings == [
            "scope_guards.test_paths is not a list; ignored",
            "scope_guards.auth_paths_exclude_paths: ignored 7 (not a string)",
        ]

    def test_entry_count_capped(self):
        values = [f"x{i}/**" for i in range(path_globs.MAX_GLOBS)] + ["src/**"]
        result = pr_gate.scan(["src/auth.ts"], guards={"test_paths": values})
        assert result.auth_hits == ["src/auth.ts"]
        assert "only the first" in result.warnings[0]

    def test_read_from_local_config_when_no_guards_given(self, tmp_path: Path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": {"auth_paths_exclude_paths": ["iac/**"]}})
        )
        assert pr_gate.scan_paths(["iac/permissions-policy.ts"], project_dir=tmp_path) == []


class TestAuthScanCliProjectGlobs:
    def _run(self, monkeypatch, tmp_path, files, base, local=None):
        """*base* is the base branch's scope_guards; *local* the working tree's config."""
        from maverick import coord_cli

        monkeypatch.chdir(tmp_path)
        if local is not None:
            (tmp_path / ".maverick").mkdir()
            (tmp_path / ".maverick" / "config.json").write_text(json.dumps(local))
        monkeypatch.setattr(pr_gate, "pr_base_guards", lambda repo, pr: base)
        monkeypatch.setattr(pr_gate, "pr_changed_files", lambda repo, pr: files)
        monkeypatch.setattr(pr_gate, "pr_diff", lambda repo, pr: {})
        args = argparse.Namespace(repo="o/r", pr="1", security_verdict=None)
        return coord_cli._pr_auth_scan(args)

    def test_exclusion_listed_by_glob(self, monkeypatch, tmp_path, capsys):
        base = {"auth_paths_exclude_paths": ["iac/src/lib/permissions-policy.ts"]}
        files = ["iac/src/lib/permissions-policy.ts", "saas/app/__e2e__/auth.setup.ts"]
        assert self._run(monkeypatch, tmp_path, files, base) == 0
        out = capsys.readouterr().out
        assert (
            "excluded by project config (scope_guards.auth_paths_exclude_paths: "
            "iac/src/lib/permissions-policy.ts): iac/src/lib/permissions-policy.ts"
        ) in out
        assert "cleared (test file): saas/app/__e2e__/auth.setup.ts" in out

    def test_wide_glob_warned_in_output(self, monkeypatch, tmp_path, capsys):
        base = {"test_paths": ["**/*.ts"]}
        assert self._run(monkeypatch, tmp_path, ["src/auth.ts", "README.md"], base) == 0
        out = capsys.readouterr().out
        assert (
            "config warning (base branch): wide glob scope_guards.test_paths: **/*.ts "
            "(excluded 1 file(s) in this PR)"
        ) in out
        assert "excluded by project config (scope_guards.test_paths: **/*.ts): src/auth.ts" in out

    def test_rejected_glob_warned_and_still_gates(self, monkeypatch, tmp_path, capsys):
        base = {"test_paths": ["**"]}
        assert self._run(monkeypatch, tmp_path, ["src/auth.ts"], base) == 3
        assert "config warning (base branch): scope_guards.test_paths" in capsys.readouterr().out

    def test_working_tree_globs_ignored(self, monkeypatch, tmp_path):
        local = {"scope_guards": {"test_paths": ["src/**"]}}
        assert self._run(monkeypatch, tmp_path, ["src/auth.ts"], {}, local=local) == 3

    def test_pr_adding_its_own_exclusion_still_held(self, monkeypatch, tmp_path, capsys):
        """The PR's own config edit is not used, and the edit itself gates."""
        local = {"scope_guards": {"auth_paths_exclude_paths": ["src/auth.ts"]}}
        files = [".maverick/config.json", "src/auth.ts"]
        assert self._run(monkeypatch, tmp_path, files, {}, local=local) == 3
        out = capsys.readouterr().out
        assert "  src/auth.ts" in out and "  .maverick/config.json" in out
        assert "this PR changes the guard config" in out
        assert "excluded by project config" not in out


class TestAuthPathsAlways:
    """``scope_guards.auth_paths_always`` holds a file over every clearing rule (#207)."""

    @pytest.mark.parametrize(
        "path, clearing",
        [
            ("packages/crypto/e2e/session.ts", {}),
            ("packages/crypto/__e2e__/session.ts", {}),
            ("packages/crypto/tests/session.ts", {}),
            ("packages/crypto/session.test.ts", {}),
            ("packages/crypto/session.ts", {"test_paths": ["packages/crypto/**"]}),
            ("packages/crypto/session.ts", {"auth_paths_exclude": ["session"]}),
            (
                "packages/crypto/session.ts",
                {"auth_paths_exclude_paths": ["packages/crypto/session.ts"]},
            ),
        ],
    )
    def test_wins_over_each_clearing_rule(self, path, clearing):
        assert pr_gate.scan([path], guards=clearing).auth_hits == []
        guards = {**clearing, "auth_paths_always": ["packages/crypto/**"]}
        result = pr_gate.scan([path], guards=guards)
        assert result.auth_hits == [path]
        assert result.held == {path: "scope_guards.auth_paths_always: packages/crypto/**"}
        assert result.cleared == {} and result.excluded == {}

    def test_wins_over_comment_only_clearing(self):
        diff = {"src/auth.py": ["# a comment"]}
        assert pr_gate.scan(["src/auth.py"], diff=diff, guards={}).auth_hits == []
        guards = {"auth_paths_always": ["src/auth.py"]}
        assert pr_gate.scan(["src/auth.py"], diff=diff, guards=guards).auth_hits == ["src/auth.py"]

    def test_file_without_auth_token_held(self):
        guards = {"auth_paths_always": ["src/vault/**"]}
        result = pr_gate.scan(["src/vault/keys.ts", "src/other.ts"], guards=guards)
        assert result.auth_hits == ["src/vault/keys.ts"]
        assert list(result.held) == ["src/vault/keys.ts"]

    def test_gated_files_stay_ci_hits(self):
        result = pr_gate.scan([".github/workflows/ci.yml"], guards={"auth_paths_always": ["**"]})
        assert result.ci_hits == [".github/workflows/ci.yml"]
        assert result.held == {}

    @pytest.mark.parametrize(
        "guards", [{}, {"auth_paths_always": []}, {"auth_paths_always": None}]
    )
    def test_absent_key_changes_nothing(self, guards):
        result = pr_gate.scan(["packages/crypto/e2e/session.ts", "src/auth.ts"], guards=guards)
        assert result.auth_hits == ["src/auth.ts"]
        assert result.cleared == {"packages/crypto/e2e/session.ts": "test file"}
        assert result.held == {} and result.warnings == []

    @pytest.mark.parametrize("pattern", ["**", "*", "./", "**/*"])
    def test_match_everything_allowed_and_noted_once(self, pattern):
        guards = {"auth_paths_always": [pattern, "**"]}
        result = pr_gate.scan(["README.md", "docs/x.md"], guards=guards)
        assert result.auth_hits == ["README.md", "docs/x.md"]
        assert result.warnings == [
            f"scope_guards.auth_paths_always: {pattern if pattern != './' else '**'} "
            "matches every file; every changed file is held as auth code"
        ]

    def test_match_everything_still_refused_for_clearing_keys(self):
        globs, warnings = path_globs.project_globs({"test_paths": ["**"]}, "test_paths")
        assert globs == [] and "matches every file" in warnings[0]

    @pytest.mark.parametrize(
        "pattern, reason",
        [
            ("/abs/**", "absolute path"),
            ("a/../b", "'..' segment"),
            ("a\\b", "backslash"),
            ("", "empty"),
        ],
    )
    def test_invalid_glob_warned_like_other_keys(self, pattern, reason):
        guards = {"auth_paths_always": [pattern]}
        result = pr_gate.scan(["packages/crypto/e2e/session.ts"], guards=guards)
        assert result.auth_hits == []
        assert len(result.warnings) == 1
        assert result.warnings[0].startswith("scope_guards.auth_paths_always: ignored")
        assert reason in result.warnings[0]

    def test_not_a_list_warned(self):
        result = pr_gate.scan(["src/x.ts"], guards={"auth_paths_always": "src/**"})
        assert result.warnings == ["scope_guards.auth_paths_always is not a list; ignored"]


class TestAuthPathsAlwaysCli:
    def _run(self, monkeypatch, tmp_path, files, base, local=None, as_json=False, verdict=None):
        """*base* is the base branch's scope_guards; *local* the working tree's config."""
        from maverick import coord_cli

        monkeypatch.chdir(tmp_path)
        if local is not None:
            (tmp_path / ".maverick").mkdir()
            (tmp_path / ".maverick" / "config.json").write_text(json.dumps(local))
        monkeypatch.setattr(pr_gate, "pr_base_guards", lambda repo, pr: base)
        monkeypatch.setattr(pr_gate, "pr_changed_files", lambda repo, pr: files)
        monkeypatch.setattr(pr_gate, "pr_diff", lambda repo, pr: {})
        args = argparse.Namespace(repo="o/r", pr="1", security_verdict=verdict, json=as_json)
        return coord_cli._pr_auth_scan(args)

    def test_held_listed_in_text(self, monkeypatch, tmp_path, capsys):
        base = {"auth_paths_always": ["packages/crypto/e2e/**"]}
        files = ["packages/crypto/e2e/session.ts"]
        assert self._run(monkeypatch, tmp_path, files, base) == 3
        out = capsys.readouterr().out
        assert (
            "held by project config (scope_guards.auth_paths_always: packages/crypto/e2e/**): "
            "packages/crypto/e2e/session.ts"
        ) in out
        assert "  packages/crypto/e2e/session.ts" in out

    def test_json_shape(self, monkeypatch, tmp_path, capsys):
        base = {"auth_paths_always": ["packages/crypto/e2e/**"]}
        files = ["packages/crypto/e2e/session.ts", "saas/app/__e2e__/auth.setup.ts"]
        assert self._run(monkeypatch, tmp_path, files, base, as_json=True) == 3
        assert json.loads(capsys.readouterr().out) == {
            "status": "gated",
            "files_scanned": 2,
            "gated": ["packages/crypto/e2e/session.ts"],
            "advisory": [],
            "held": {
                "packages/crypto/e2e/session.ts": (
                    "scope_guards.auth_paths_always: packages/crypto/e2e/**"
                )
            },
            "cleared": {"saas/app/__e2e__/auth.setup.ts": "test file"},
            "excluded": {},
            "warnings": [],
            "guard_config_changed": False,
        }

    def test_json_notes_match_everything(self, monkeypatch, tmp_path, capsys):
        base = {"auth_paths_always": ["**"]}
        assert self._run(monkeypatch, tmp_path, ["README.md"], base, as_json=True) == 3
        data = json.loads(capsys.readouterr().out)
        assert data["held"] == {"README.md": "scope_guards.auth_paths_always: **"}
        assert data["warnings"] == [
            "scope_guards.auth_paths_always: ** matches every file; "
            "every changed file is held as auth code"
        ]

    def test_text_notes_match_everything(self, monkeypatch, tmp_path, capsys):
        assert self._run(monkeypatch, tmp_path, ["README.md"], {"auth_paths_always": ["**"]}) == 3
        assert "config warning (base branch): scope_guards.auth_paths_always: ** matches" in (
            capsys.readouterr().out
        )

    def test_json_invalid_glob(self, monkeypatch, tmp_path, capsys):
        base = {"auth_paths_always": ["../x/**"]}
        assert self._run(monkeypatch, tmp_path, ["README.md"], base, as_json=True) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["warnings"] == ["scope_guards.auth_paths_always: ignored '../x/**' ('..' segment)"]

    def test_json_clean(self, monkeypatch, tmp_path, capsys):
        assert self._run(monkeypatch, tmp_path, ["README.md"], {}, as_json=True) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "clean" and data["gated"] == [] and data["held"] == {}

    def test_json_scan_error(self, monkeypatch, tmp_path, capsys):
        import subprocess as sp

        from maverick import coord_cli

        def boom(repo, pr):
            raise sp.CalledProcessError(1, ["gh"], "", "HTTP 500")

        monkeypatch.setattr(pr_gate, "pr_changed_files", boom)
        args = argparse.Namespace(repo="o/r", pr="1", security_verdict=None, json=True)
        assert coord_cli._pr_auth_scan(args) == 2
        captured = capsys.readouterr()
        assert json.loads(captured.out) == {"status": "error", "error": "HTTP 500"}
        assert "auth-scan error: HTTP 500" in captured.err

    def test_json_keys_sorted(self, monkeypatch, tmp_path, capsys):
        assert self._run(monkeypatch, tmp_path, ["README.md"], {}, as_json=True) == 0
        keys = list(json.loads(capsys.readouterr().out))
        assert keys == sorted(keys)

    def test_json_advisory_pass_is_clean_with_advisory_list(self, monkeypatch, tmp_path, capsys):
        base = {"auth_scan": "advisory", "auth_paths_always": ["src/vault/**"]}
        files = ["src/vault/keys.ts"]
        assert self._run(monkeypatch, tmp_path, files, base, as_json=True, verdict="PASS") == 0
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "clean" and data["gated"] == []
        assert data["advisory"] == ["src/vault/keys.ts"]
        assert list(data["held"]) == ["src/vault/keys.ts"]

    def test_read_from_base_branch_not_pr_head(self, monkeypatch, tmp_path, capsys):
        """A PR that removes the key is still judged with it; its config edit gates."""
        base = {"auth_paths_always": ["packages/crypto/e2e/**"]}
        local = {"scope_guards": {}}
        files = [".maverick/config.json", "packages/crypto/e2e/session.ts"]
        assert self._run(monkeypatch, tmp_path, files, base, local=local) == 3
        out = capsys.readouterr().out
        assert "held by project config (scope_guards.auth_paths_always" in out
        assert "  .maverick/config.json" in out
        assert "this PR changes the guard config" in out

    def test_working_tree_key_ignored(self, monkeypatch, tmp_path):
        local = {"scope_guards": {"auth_paths_always": ["**"]}}
        assert self._run(monkeypatch, tmp_path, ["README.md"], {}, local=local) == 0

    def test_advisory_mode_treats_held_as_auth_code(self, monkeypatch, tmp_path, capsys):
        base = {"auth_scan": "advisory", "auth_paths_always": ["src/vault/**"]}
        files = ["src/vault/keys.ts"]
        assert self._run(monkeypatch, tmp_path, files, base, verdict="PASS") == 0
        assert "  src/vault/keys.ts" in capsys.readouterr().out
