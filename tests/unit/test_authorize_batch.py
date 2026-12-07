"""Tests for the batch form of `maverick coord authorize` (#170)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest

from maverick import authorize_batch, coord_cli, coordinator, worktree

AUTH_REL = Path(".maverick/session-auth.json")
REAL_CHECKOUT_REPO = authorize_batch.checkout_repo


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    coord_cli.build_subparsers(sub)
    return parser.parse_args(["coord", "authorize", *argv])


class FakeGitHub:
    """Issue labels and bodies keyed by issue number; counts calls per issue."""

    def __init__(self, issues: dict[int, dict], failing: set[int] = frozenset()):
        self.issues = issues
        self.failing = set(failing)
        self.calls: dict[int, int] = {}
        self.mirrored: list[tuple[int, list[str]]] = []
        self.listed: list[tuple[str, ...]] = []
        self.open_issues: list[int] = []

    def _count(self, issue: int) -> None:
        self.calls[issue] = self.calls.get(issue, 0) + 1
        if issue in self.failing:
            raise subprocess.CalledProcessError(
                1, ["gh"], stderr="HTTP 502: Bad Gateway\nmore detail"
            )

    def labels(self, repo: str, issue: int) -> list[str]:
        self._count(issue)
        return list(self.issues.get(issue, {}).get("labels", []))

    def gh(self, *args: str, env=None) -> str:
        if args[:2] == ("issue", "list"):
            self.listed.append(args)
            return json.dumps([{"number": n} for n in self.open_issues])
        assert args[:2] == ("issue", "view") and "body" in args
        issue = int(args[2])
        self._count(issue)
        return json.dumps({"body": self.issues.get(issue, {}).get("body", "")})

    def mirror(self, repo, issue, updates, env=None):
        self.mirrored.append((issue, updates["authorized"]))
        return updates


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A coordinator checkout with story worktrees for #791 and #808."""
    monkeypatch.chdir(tmp_path)
    root = tmp_path / ".maverick" / "worktrees"
    trees = {
        791: root / "fix__791-ci-path-filters",
        808: root / "chore__808-workflow-wiring",
        900: root / "feat__900-unrelated",
    }
    for path in trees.values():
        path.mkdir(parents=True)
    listing = [
        worktree.Worktree(path=tmp_path, branch="main", head="a"),
        worktree.Worktree(path=trees[791], branch="fix/791-ci-path-filters", head="b"),
        worktree.Worktree(path=trees[808], branch="chore/808-workflow-wiring", head="c"),
        worktree.Worktree(path=trees[900], branch="feat/900-unrelated", head="d"),
    ]
    monkeypatch.setattr(worktree, "list_worktrees", lambda: listing)
    monkeypatch.setattr(authorize_batch, "checkout_repo", lambda: ("github.com", "o/r"))
    monkeypatch.delenv("GH_HOST", raising=False)
    return trees


@pytest.fixture
def github(monkeypatch):
    def install(issues, failing=frozenset()):
        fake = FakeGitHub(issues, failing)
        monkeypatch.setattr(coordinator, "_issue_labels", fake.labels)
        monkeypatch.setattr(coordinator, "_gh", fake.gh)
        monkeypatch.setattr("maverick.gh_state.patch_task_progress", fake.mirror)
        return fake

    return install


LABELLED = {"labels": ["maverick-authorize-infra"]}
BODY_LINE = {"labels": [], "body": "Wire it up.\n\nMaverick-Authorize: infra\n"}
UNAUTHORIZED = {"labels": ["bug"], "body": "Fix CI."}


def _grant(path: Path) -> dict:
    return json.loads((path / AUTH_REL).read_text())


class TestAllGranted:
    def test_each_grant_lands_in_its_own_worktree(self, project, github, capsys):
        github({791: LABELLED, 808: BODY_LINE})
        rc = coord_cli._coord_authorize(_parse("o/r", "--issues", "791,808", "infra"))

        assert rc == 0
        assert _grant(project[791])["issue"] == 791
        assert _grant(project[791])["scopes"] == ["infra"]
        assert _grant(project[808])["issue"] == 808
        # Neither the coordinator's checkout nor an unrelated worktree gains a scope.
        assert not AUTH_REL.exists()
        assert not (project[900] / AUTH_REL).exists()
        out = capsys.readouterr().out
        assert "#791" in out and "granted" in out
        assert "2 of 2 issue(s) authorize 'infra'" in out

    def test_issue_without_worktree_is_verified_not_written(self, project, github):
        fake = github({814: LABELLED})
        rc = coord_cli._coord_authorize(_parse("o/r", "--issues", "814", "infra"))

        assert rc == 0
        assert not AUTH_REL.exists()
        assert fake.mirrored == [(814, ["infra"])]

    def test_existing_scopes_for_the_same_issue_are_kept(self, project, github):
        github({791: LABELLED})
        (project[791] / ".maverick").mkdir()
        (project[791] / AUTH_REL).write_text(
            json.dumps({"repo": "o/r", "issue": 791, "scopes": ["deps"]})
        )
        coord_cli._coord_authorize(_parse("o/r", "--issues", "791", "infra"))
        assert _grant(project[791])["scopes"] == ["deps", "infra"]


class TestMixed:
    def test_unauthorized_issues_are_reported_not_fatal(self, project, github, capsys):
        fake = github({791: LABELLED, 808: UNAUTHORIZED})
        rc = coord_cli._coord_authorize(
            _parse("o/r", "--issues", "791,808", "infra", "--json")
        )

        assert rc == 3
        report = json.loads(capsys.readouterr().out)
        assert report["outcome"] == "partial"
        by_issue = {r["issue"]: r for r in report["results"]}
        assert by_issue[791]["status"] == "granted"
        assert by_issue[808]["status"] == "not_authorized"
        assert "maverick-authorize-infra" in by_issue[808]["reason"]
        assert not (project[808] / AUTH_REL).exists()
        assert fake.mirrored == [(791, ["infra"])]

    def test_none_authorized_exits_4(self, project, github):
        github({791: UNAUTHORIZED, 808: UNAUTHORIZED})
        rc = coord_cli._coord_authorize(_parse("o/r", "--issues", "791,808", "infra"))
        assert rc == 4


class TestGitHubErrors:
    def test_one_failure_does_not_stop_the_rest(self, project, github, capsys):
        github({791: LABELLED, 808: LABELLED, 814: LABELLED}, failing={808})
        rc = coord_cli._coord_authorize(
            _parse("o/r", "--issues", "808,791,814", "infra", "--json")
        )

        assert rc == 3
        results = json.loads(capsys.readouterr().out)["results"]
        assert [r["issue"] for r in results] == [808, 791, 814]
        assert results[0]["status"] == "error"
        assert results[0]["reason"] == "could not verify: HTTP 502: Bad Gateway"
        assert [r["status"] for r in results[1:]] == ["granted", "verified"]
        assert not (project[808] / AUTH_REL).exists()

    def test_no_more_github_calls_per_issue_than_the_single_form(
        self, project, github
    ):
        fake = github({791: LABELLED, 808: BODY_LINE, 814: UNAUTHORIZED})
        coord_cli._coord_authorize(_parse("o/r", "--issues", "791,808,814", "infra"))
        # Label read, plus the body only when the label is absent: as `authorize`.
        assert fake.calls == {791: 1, 808: 2, 814: 2}
        # One task-progress mirror per granted issue, as `authorize`.
        assert [n for n, _ in fake.mirrored] == [791, 808]


class TestBounds:
    def test_duplicates_are_checked_once(self, project, github, capsys):
        fake = github({791: LABELLED, 808: LABELLED})
        rc = coord_cli._coord_authorize(
            _parse("o/r", "--issues", "791,808,791", "--issues", "#808", "infra", "--json")
        )
        assert rc == 0
        results = json.loads(capsys.readouterr().out)["results"]
        assert [r["issue"] for r in results] == [791, 808]
        assert fake.calls == {791: 1, 808: 1}

    def test_over_the_maximum_is_refused_before_any_call(self, project, github, capsys):
        fake = github({})
        too_many = ",".join(str(n) for n in range(1, authorize_batch.MAX_BATCH_ISSUES + 2))
        rc = coord_cli._coord_authorize(_parse("o/r", "--issues", too_many, "infra"))
        assert rc == 2
        assert "at most 50" in capsys.readouterr().err
        assert fake.calls == {}

    @pytest.mark.parametrize(
        "bad", ["0", "-3", "abc", "1,,2", "12.5", "\u00b2", "\u0663", "10000000"]
    )
    def test_invalid_issue_numbers_are_refused(self, project, github, capsys, bad):
        fake = github({})
        rc = coord_cli._coord_authorize(_parse("o/r", f"--issues={bad}", "infra"))
        assert rc == 2
        assert "invalid issue number" in capsys.readouterr().err
        assert fake.calls == {}

    def test_issue_number_with_batch_flags_is_refused(self, project, github, capsys):
        fake = github({})
        rc = coord_cli._coord_authorize(
            _parse("o/r", "42", "infra", "--issues", "791")
        )
        assert rc == 2
        assert fake.calls == {}


class TestUnauthorizedIssueRefusal:
    """#788: neither form identifies its caller. A grant requires the
    authorization on the GitHub issue, which only a person adds, so an issue
    without it is refused by the batch form exactly as by the single form."""

    def test_unauthorized_issue_is_refused_by_both_forms(
        self, project, github, monkeypatch
    ):
        github({791: UNAUTHORIZED})
        monkeypatch.chdir(project[791])

        single = coord_cli._coord_authorize(_parse("o/r", "791", "infra"))
        batch = coord_cli._coord_authorize(_parse("o/r", "--issues", "791", "infra"))

        assert single == 2
        assert batch == 4
        assert not (project[791] / AUTH_REL).exists()

    def test_batch_uses_the_single_form_verification(self, project, github, monkeypatch):
        github({791: LABELLED})
        seen = []
        real = coordinator.verify_authorization

        def spy(repo, issue, scope, env=None):
            seen.append((repo, issue, scope))
            return real(repo, issue, scope, env=env)

        monkeypatch.setattr(coordinator, "verify_authorization", spy)
        coord_cli._coord_authorize(_parse("o/r", "--issues", "791", " INFRA "))
        assert seen == [("o/r", 791, "infra")]

    def test_label_for_another_scope_does_not_grant(self, project, github):
        github({791: {"labels": ["maverick-authorize-deps"], "body": ""}})
        rc = coord_cli._coord_authorize(_parse("o/r", "--issues", "791", "infra"))
        assert rc == 4
        assert not (project[791] / AUTH_REL).exists()


class TestJsonShape:
    def test_json_report(self, project, github, capsys):
        github({791: LABELLED, 814: UNAUTHORIZED})
        coord_cli._coord_authorize(
            _parse("o/r", "--issues", "791,814", "infra", "--json")
        )
        report = json.loads(capsys.readouterr().out)
        assert set(report) == {"repo", "scope", "outcome", "grants_written", "results"}
        assert report["grants_written"] == 1
        assert report["repo"] == "o/r"
        assert report["scope"] == "infra"
        granted, refused = report["results"]
        assert granted == {
            "issue": 791,
            "status": "granted",
            "worktree": str(project[791]),
        }
        assert set(refused) == {"issue", "status", "worktree", "reason"}
        assert refused["worktree"] is None


class TestSelection:
    def test_label_and_milestone_select_open_issues(self, project, github):
        fake = github({791: LABELLED, 808: LABELLED})
        fake.open_issues = [808, 791]
        rc = coord_cli._coord_authorize(
            _parse("o/r", "--label", "ci", "--milestone", "Run 3", "infra")
        )
        assert rc == 0
        (listed,) = fake.listed
        assert ("--state", "open") == listed[4:6]
        assert listed[listed.index("--label") + 1] == "ci"
        assert listed[listed.index("--milestone") + 1] == "Run 3"
        assert listed[listed.index("--limit") + 1] == str(
            authorize_batch.MAX_BATCH_ISSUES + 1
        )

    def test_selection_combines_with_issues(self, project, github, capsys):
        fake = github({791: LABELLED, 808: LABELLED})
        fake.open_issues = [808]
        coord_cli._coord_authorize(
            _parse("o/r", "--issues", "791,808", "--label", "ci", "infra", "--json")
        )
        results = json.loads(capsys.readouterr().out)["results"]
        assert [r["issue"] for r in results] == [791, 808]

    def test_empty_selection_is_refused(self, project, github, capsys):
        github({}).open_issues = []
        rc = coord_cli._coord_authorize(_parse("o/r", "--label", "ci", "infra"))
        assert rc == 2
        assert "no issues selected" in capsys.readouterr().err

    def test_listing_failure_is_refused(self, project, monkeypatch, capsys):
        def boom(*args, env=None):
            raise subprocess.CalledProcessError(1, ["gh"], stderr="no such milestone")

        monkeypatch.setattr(coordinator, "_gh", boom)
        rc = coord_cli._coord_authorize(_parse("o/r", "--milestone", "X", "infra"))
        assert rc == 2
        assert "no such milestone" in capsys.readouterr().err


class TestSingleFormUnchanged:
    def test_parses_issue_and_scope(self):
        args = _parse("o/r", "42", "infra")
        assert args._handler is coord_cli._coord_authorize
        assert args.targets == ["42", "infra"]

    def test_grants_in_the_current_directory(self, tmp_path, github, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        github({42: LABELLED})
        rc = coord_cli._coord_authorize(_parse("o/r", "42", "infra"))
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["scopes"] == ["infra"]
        assert json.loads(AUTH_REL.read_text())["issue"] == 42

    def test_rejection_exits_2(self, tmp_path, github, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        github({42: UNAUTHORIZED})
        assert coord_cli._coord_authorize(_parse("o/r", "42", "infra")) == 2
        assert "authorization rejected" in capsys.readouterr().err

    def test_non_integer_issue_is_a_usage_error(self):
        with pytest.raises(SystemExit) as exc:
            coord_cli._coord_authorize(_parse("o/r", "abc", "infra"))
        assert exc.value.code == 2

    def test_missing_scope_is_a_usage_error(self):
        with pytest.raises(SystemExit) as exc:
            coord_cli._coord_authorize(_parse("o/r", "42"))
        assert exc.value.code == 2


class TestCheckoutRepository:
    """Worktrees are matched by issue number, so a grant is written only when
    the checkout is the repository the issues were verified in, on the host
    gh queries for a bare owner/name."""

    def test_matching_repository_case_insensitive_writes(
        self, project, github, monkeypatch, capsys
    ):
        github({791: LABELLED})
        monkeypatch.setattr(
            authorize_batch, "checkout_repo", lambda: ("github.com", "O/R")
        )
        rc = coord_cli._coord_authorize(_parse("o/r", "--issues", "791", "infra"))
        assert rc == 0
        assert _grant(project[791])["issue"] == 791
        assert "no grant written" not in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("here", "gh_host", "reason"),
        [
            (("github.com", "other/repo"), None, "this checkout is not o/r"),
            (("ghe.corp", "o/r"), None, "this checkout is on ghe.corp, not github.com"),
            (("github.com", "o/r"), "ghe.corp", "this checkout is on github.com, not ghe.corp"),
            (None, None, "could not determine this checkout's repository"),
        ],
    )
    def test_other_or_unknown_repository_writes_nothing(
        self, project, github, monkeypatch, capsys, here, gh_host, reason
    ):
        fake = github({791: LABELLED, 808: UNAUTHORIZED})
        monkeypatch.setattr(authorize_batch, "checkout_repo", lambda: here)
        if gh_host:
            monkeypatch.setenv("GH_HOST", gh_host)
        rc = coord_cli._coord_authorize(
            _parse("o/r", "--issues", "791,808", "infra", "--json")
        )
        assert rc == 3
        captured = capsys.readouterr()
        report = json.loads(captured.out)
        assert report["grants_written"] == 0
        assert report["results"][0] == {
            "issue": 791,
            "status": "verified",
            "worktree": None,
            "reason": reason,
        }
        assert report["results"][1]["status"] == "not_authorized"
        assert f"no grant written: {reason}" in captured.err
        assert not (project[791] / AUTH_REL).exists()
        assert fake.mirrored == [(791, ["infra"])]

    def test_matching_gh_host_writes(self, project, github, monkeypatch):
        github({791: LABELLED})
        monkeypatch.setenv("GH_HOST", "GHE.corp")
        monkeypatch.setattr(authorize_batch, "checkout_repo", lambda: ("ghe.corp", "o/r"))
        assert coord_cli._coord_authorize(_parse("o/r", "--issues", "791", "infra")) == 0
        assert _grant(project[791])["issue"] == 791

    @pytest.mark.parametrize(
        "repo", ["ghe.corp/o/r", "https://github.com/o/r", "o", "o/r/", "o r/x"]
    )
    def test_repo_must_be_owner_name(self, project, github, capsys, repo):
        fake = github({791: LABELLED})
        rc = coord_cli._coord_authorize(_parse(repo, "--issues", "791", "infra"))
        assert rc == 2
        assert "<repo> must be owner/name" in capsys.readouterr().err
        assert fake.calls == {}

    @pytest.mark.parametrize(
        "repo", ["-x/y", "o/-r", "./..", ".x/y", "o/.", "o/..", "", " ", "o/r\n"]
    )
    def test_repo_cannot_be_read_as_an_option_or_path(self, repo):
        with pytest.raises(authorize_batch.BatchRequestError):
            authorize_batch.validate_repo(repo)

    @pytest.mark.parametrize("repo", ["o/r", "Owner-1/name.js", "a_b/c-d.e", "acme/.github", "o/.r", "o/..x", "o/..."])
    def test_ordinary_repo_names_pass(self, repo):
        authorize_batch.validate_repo(repo)

    @pytest.mark.parametrize(
        ("url", "host"),
        [
            ("git@github.com:Owner/Name.git\n", "github.com"),
            ("ssh://git@GitHub.com:22/Owner/Name.git", "github.com"),
            ("https://github.com/Owner/Name", "github.com"),
            ("https://github.com/Owner/Name.git/", "github.com"),
            ("https://user:s3cret@ghe.corp/Owner/Name.git", "ghe.corp"),
        ],
    )
    def test_remote_url_forms(self, monkeypatch, url, host):
        def fake_run(cmd, **kwargs):
            assert cmd == ["git", "remote", "get-url", "origin"]
            return subprocess.CompletedProcess(cmd, 0, stdout=url)

        monkeypatch.setattr(authorize_batch.subprocess, "run", fake_run)
        monkeypatch.setattr(
            coordinator, "_gh", lambda *a, **k: pytest.fail("no gh fallback")
        )
        assert authorize_batch.checkout_repo() == (host, "Owner/Name")

    def test_credentials_never_reach_the_reason(self, project, github, monkeypatch, capsys):
        github({791: LABELLED})
        monkeypatch.setattr(authorize_batch, "checkout_repo", REAL_CHECKOUT_REPO)
        monkeypatch.setattr(
            authorize_batch.subprocess,
            "run",
            lambda cmd, **k: subprocess.CompletedProcess(
                cmd, 0, stdout="https://user:s3cret@ghe.corp/o/r.git"
            ),
        )
        coord_cli._coord_authorize(_parse("o/r", "--issues", "791", "infra", "--json"))
        captured = capsys.readouterr()
        assert "s3cret" not in captured.out + captured.err
        assert "ghe.corp" in captured.err

    def test_falls_back_to_gh_url_without_origin(self, monkeypatch):
        def no_origin(cmd, **kwargs):
            raise subprocess.CalledProcessError(2, cmd)

        seen = []

        def fake_gh(*args, **kwargs):
            seen.append(args)
            return json.dumps({"url": "https://ghe.corp/o/r"})

        monkeypatch.setattr(authorize_batch.subprocess, "run", no_origin)
        monkeypatch.setattr(coordinator, "_gh", fake_gh)
        assert authorize_batch.checkout_repo() == ("ghe.corp", "o/r")
        assert seen == [("repo", "view", "--json", "url")]

    def test_undeterminable_is_none(self, monkeypatch):
        monkeypatch.setattr(
            authorize_batch.subprocess,
            "run",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, stdout="/srv/x\n"),
        )

        def gh_fails(*args, **kwargs):
            raise subprocess.CalledProcessError(1, ["gh"], stderr="not a repo")

        monkeypatch.setattr(coordinator, "_gh", gh_fails)
        assert authorize_batch.checkout_repo() is None

    def test_gh_url_without_host_is_undeterminable(self, monkeypatch):
        monkeypatch.setattr(
            authorize_batch.subprocess,
            "run",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, stdout="../x\n"),
        )
        monkeypatch.setattr(coordinator, "_gh", lambda *a, **k: json.dumps({"url": ""}))
        assert authorize_batch.checkout_repo() is None


class TestWorktreeMatcher:
    @pytest.fixture
    def trees(self, tmp_path, monkeypatch):
        root = tmp_path / ".maverick" / "worktrees"

        def install(*pairs: tuple[str, str]) -> None:
            listing = [worktree.Worktree(path=tmp_path, branch="main", head="m")]
            listing += [
                worktree.Worktree(path=Path(path), branch=branch, head="x")
                for path, branch in pairs
            ]
            monkeypatch.setattr(worktree, "list_worktrees", lambda: listing)

        return root, install

    def test_prefix_collisions_do_not_match(self, trees):
        root, install = trees
        install(
            (str(root / "feat__170-x"), "feat/170-x"),
            (str(root / "feat__1717-x"), "feat/1717-x"),
        )
        found = authorize_batch._story_worktrees([17, 170])
        assert found == {170: [root / "feat__170-x"]}

    def test_issue_dash_branch_form(self, trees):
        root, install = trees
        install((str(root / "issue-42"), "issue-42"), (str(root / "a"), "fix/issue-43-y"))
        assert authorize_batch._story_worktrees([42, 43]) == {
            42: [root / "issue-42"],
            43: [root / "a"],
        }

    def test_paths_outside_the_worktrees_directory_are_excluded(self, trees, tmp_path):
        root, install = trees
        install(
            (str(tmp_path / "elsewhere" / "wt"), "feat/42-elsewhere"),
            (str(tmp_path / ".maverick" / "worktrees-old" / "wt"), "feat/42-old"),
            (str(tmp_path / "x" / ".maverick" / "worktrees" / "wt"), "feat/42-nested"),
            (str(root), "feat/42-root-itself"),
            (str(root / "detached"), ""),
        )
        assert authorize_batch._story_worktrees([42]) == {}

    def test_main_checkout_is_never_a_story_worktree(self, monkeypatch, tmp_path):
        listing = [worktree.Worktree(path=tmp_path, branch="feat/42-x", head="m")]
        monkeypatch.setattr(worktree, "list_worktrees", lambda: listing)
        assert authorize_batch._story_worktrees([42]) == {}

    def test_two_worktrees_for_one_issue_write_nothing(
        self, trees, github, monkeypatch, capsys
    ):
        root, install = trees
        a, b = root / "feat__42-a", root / "fix__42-b"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        install((str(a), "feat/42-a"), (str(b), "fix/42-b"))
        monkeypatch.setattr(
            authorize_batch, "checkout_repo", lambda: ("github.com", "o/r")
        )
        monkeypatch.delenv("GH_HOST", raising=False)
        github({42: LABELLED})
        rc = coord_cli._coord_authorize(_parse("o/r", "--issues", "42", "infra", "--json"))
        assert rc == 0
        (row,) = json.loads(capsys.readouterr().out)["results"]
        assert row["status"] == "verified"
        assert row["reason"] == "2 story worktrees match; none written"
        assert not (a / AUTH_REL).exists() and not (b / AUTH_REL).exists()

    def test_git_failure_matches_nothing(self, monkeypatch):
        def boom():
            raise subprocess.CalledProcessError(128, ["git"])

        monkeypatch.setattr(worktree, "list_worktrees", boom)
        assert authorize_batch._story_worktrees([42]) == {}


class TestRecordGrant:
    def test_non_object_grant_file_is_overwritten(self, tmp_path):
        path = tmp_path / AUTH_REL
        path.parent.mkdir(parents=True)
        path.write_text("[1, 2]")
        auth = coordinator.record_grant(path, "o/r", 42, "infra")
        assert auth["scopes"] == ["infra"]
        assert json.loads(path.read_text())["issue"] == 42
