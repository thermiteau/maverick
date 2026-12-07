"""Tests for the ``gh api`` half of the pull-request rule (pr_guard_api)."""

from __future__ import annotations

import pytest

from maverick.runtime_hooks import scope_guard

from .hook_calls import asks_then_denies as _asks_then_denies
from .hook_calls import bash_call as _bash


@pytest.fixture(scope="module")
def guard():
    return scope_guard


class TestPullRequestApiCoverage:
    @pytest.mark.parametrize(
        "command",
        [
            "gh api graphql -f query='mutation { mergePullRequest(input: {pullRequestId: \"x\"}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { clientMutationId } }'",
            "gh api graphql -F query='mutation { updatePullRequest(input: {baseRefName: \"main\"}) { clientMutationId } }'",
            "gh api graphql --input mutation.json",
            "gh api graphql -F query=@mutation.graphql",
        ],
    )
    def test_graphql_merge_mutations_ask_without_a_call(self, guard, gh_base, command):
        calls = gh_base("develop")
        assert guard.decide(_bash(command)).decision == guard.ASK, command
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "gh api -X PATCH repos/o/r/pulls/5 -f base=main",
            "gh api --method PATCH repos/o/r/pulls/5 -F base=main",
            "gh api -X PATCH repos/o/r/pulls/5 --input body.json",
            "gh api -X PATCH repos/o/r/pulls/5 -F base=@base.txt",
            "gh api -X PATCH repos/o/r/pulls/5 -f base=$BASE",
        ],
    )
    def test_api_retarget_to_protected_or_unknown_asks(self, guard, gh_base, command):
        calls = gh_base("develop")
        assert guard.decide(_bash(command)).decision == guard.ASK, command
        assert calls == []

    def test_api_retarget_to_unprotected_allowed(self, guard, gh_base):
        calls = gh_base("main")
        verdict = guard.decide(_bash("gh api -X PATCH repos/o/r/pulls/5 -f base=develop"))
        assert verdict.decision == guard.ALLOW
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr view 5",
            "gh -R o/r pr view 5",
            "gh pr -R o/r list --base main",
            "gh pr checks 5",
            "gh pr diff 5",
            "gh pr status",
            "gh pr edit 5 --title x --add-label bug",
            "gh api repos/o/r/pulls/5",
            "gh api repos/o/r/pulls/5/merge",
            "gh api graphql -f query='{ viewer { login } }'",
            "gh api -X PATCH repos/o/r/pulls/5 -f title=x",
            "gh issue create --title x --body y",
            "gh pr create --base develop --fill",
        ],
    )
    def test_ordinary_gh_use_allowed_without_a_call(self, guard, gh_base, command):
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []


class TestApiRouting:
    """Round 4: a non-literal endpoint asks only if it could reach a gated route."""

    @pytest.mark.parametrize(
        "command",
        [
            'gh api -X POST "repos/o/r/statuses/$SHA" -f state=success -f context=story-gate',
            'gh api -X POST "repos/$REPO/issues/$N/comments" -f body=hello',
            'gh api -X POST "repos/$REPO/issues/$N/labels" -f "labels[]=bug"',
            'gh api -X POST "repos/$OWNER/$NAME/issues/$N/comments" -f body=x',
            'gh api -X POST "repos/$REPO/check-runs" -f name=x -f head_sha=y',
            'gh api -X POST "repos/$REPO/releases" -f tag_name=v1',
            'gh api -X POST "repos/$REPO/pulls/$N/comments" -f body=x',
            'gh api -X POST "repos/$REPO/pulls/$N/reviews" -f event=COMMENT',
            'gh api -X POST "repos/$REPO/pulls/$N/requested_reviewers" -f "reviewers[]=a"',
            'gh api -X POST "user/repos" -f name=x',
        ],
    )
    def test_routine_writes_allowed(self, guard, gh_base, command):
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            'gh api -X PUT "repos/$REPO/pulls/$N/merge"',
            'gh api -X PUT "repos/o/r/pulls/$N/merge"',
            'gh api -X PATCH "repos/o/r/pulls/$N" -f base=main',
            'gh api -X POST "repos/$REPO/pulls" -f base=main -f head=x',
            'gh api -X POST "repos/$REPO/$RESOURCE/1"',
            'gh api -X PUT "repos/o/r/pulls/1/$TAIL"',
            'gh api -X PUT "$ENDPOINT"',
            'gh api -X POST "repos/$REPO"',
            'gh api -X PUT "repos/$REPO/merges" -f base=develop',
        ],
    )
    def test_open_gated_routes_ask(self, guard, gh_base, command):
        calls = gh_base("develop")
        _asks_then_denies(guard, command)
        assert calls == []

    @pytest.mark.parametrize(
        "endpoint",
        [
            "repos/o/r/pulls/1/%6Derge",
            "repos/o/r/pulls/1/./merge",
            "repos/o/r/issues/../pulls/1/merge",
            "repos/o/r//pulls/1/merge",
            "repos/o/r/issues/1%2F..%2F..%2Fpulls%2F1%2Fmerge",
        ],
    )
    def test_encoded_or_dotted_endpoints_ask(self, guard, gh_base, endpoint):
        calls = gh_base("develop")
        _asks_then_denies(guard, f"gh api -X PUT {endpoint}")
        assert calls == []

    @pytest.mark.parametrize(
        ("command", "answer", "decision", "lookups"),
        [
            ("gh api -X PUT repos/o/r/contents/a.txt -f message=m -f content=Zg== -f branch=main",
             "develop", scope_guard.ASK, 0),
            ("gh api -X PUT repos/o/r/contents/a.txt -f message=m -f content=Zg== -f branch=feat/x",
             "main", scope_guard.ALLOW, 0),
            ("gh api -X PUT repos/o/r/contents/a.txt -f message=m -f content=Zg==",
             "main", scope_guard.ASK, 1),
            ("gh api -X PUT repos/o/r/contents/a.txt -f message=m -f content=Zg==",
             "develop", scope_guard.ALLOW, 1),
            ("gh api -X DELETE repos/o/r/contents/a.txt -f message=m -f sha=1 -f branch=$B",
             "develop", scope_guard.ASK, 0),
            ("gh api -X PUT repos/o/r/contents/a.txt --input body.json",
             "develop", scope_guard.ASK, 0),
            ("gh api -X POST repos/o/r/merge-upstream -f branch=main", "develop", scope_guard.ASK, 0),
            ("gh api -X POST repos/o/r/merge-upstream -f branch=feat/x", "main", scope_guard.ALLOW, 0),
            ("gh api -X POST repos/o/r/merge-upstream", "develop", scope_guard.ASK, 0),
        ],
    )
    def test_contents_and_merge_upstream(self, guard, gh_base, command, answer, decision, lookups):
        calls = gh_base(answer)
        assert guard.decide(_bash(command)).decision == decision, command
        assert len(calls) == lookups, command

    def test_contents_default_branch_lookup_names_the_repository(self, guard, gh_base):
        calls = gh_base("develop")
        guard.decide(_bash("gh api -X PUT repos/o/r/contents/a.txt -f message=m -f content=Zg=="))
        assert calls == [["api", "repos/o/r", "--jq", ".default_branch"]]


class TestRepositoriesById:
    """``repositories/<id>/…`` is routed like ``repos/<o>/<r>/…``."""

    @pytest.mark.parametrize(
        "command",
        [
            "gh api -X PUT repositories/123/pulls/5/merge",
            "gh api -X POST repositories/123/merges -f base=develop -f head=x",
            "gh api -X PATCH repositories/123/git/refs/heads/main -f sha=a",
            "gh api -X PUT repositories/123/contents/x -f message=m -f content=Zg==",
            "gh api -X PATCH repositories/123/pulls/5 -f base=main",
            "gh api -X PUT repositories/123/branches/main/protection --input p.json",
        ],
    )
    def test_repositories_by_id_are_routed(self, guard, gh_base, command):
        gh_base("main")
        _asks_then_denies(guard, command)

    def test_repositories_merge_looks_up_by_id(self, guard, gh_base):
        calls = gh_base("develop")
        assert guard.decide(_bash("gh api -X PUT repositories/123/pulls/5/merge")).decision == guard.ALLOW
        assert calls == [["api", "repositories/123/pulls/5", "--jq", ".base.ref"]]

    @pytest.mark.parametrize(
        "command",
        [
            "gh api -X POST repositories/123/issues/5/comments -f body=x",
            'gh api -X PATCH "repos/$REPO/pulls/$N" -f body=x',
            'gh api -X PATCH "repos/$REPO/pulls/$N" -f title="merge later"',
        ],
    )
    def test_writes_that_cannot_merge_are_allowed(self, guard, gh_base, command):
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            'gh api -X PUT "repos/$REPO/pulls/$N" -f body=x',
            'gh api -X POST "repos/o/r/pulls/$N" -f body=x',
            'gh api --method PUT "repos/o/r/pulls/$N"',
        ],
    )
    def test_only_patch_relaxes_a_non_literal_pull(self, guard, gh_base, command):
        gh_base("develop")
        _asks_then_denies(guard, command)
