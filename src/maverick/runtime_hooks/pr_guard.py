"""Pull requests into protected branches — the ``gh`` half of the scope guard.

Merging into a protected branch is gated like pushing to it (#187):
``gh pr merge``, ``gh pr create``/``gh pr edit`` with a protected base,
``gh api`` writes to ``…/pulls/<n>/merge`` or that set ``base`` on a pull
request, and ``gh api graphql`` merge/retarget mutations.

This module only reports *why* a command needs consent (a reason string, or
``None`` when it does not); :mod:`.scope_guard` turns that into an ASK, and
``resolve()`` into a DENY in autonomous mode.

It is a guard, so every doubt asks: a flag it cannot read, a base or repo
given twice, a hidden working-directory change, an inline environment that
could redirect the lookup, a lookup that fails, or any internal error. The
one network call it makes — resolving a pull request's base — goes through
:func:`_gh_output`, which runs the ``gh`` found on the hook's own PATH with
the hook's own environment.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# The one gh call
# ---------------------------------------------------------------------------

_GH_BINARY: list[str | None] = []


def _gh_binary() -> str | None:
    """``gh`` resolved once against the hook process's own PATH."""
    if not _GH_BINARY:
        _GH_BINARY.append(shutil.which("gh"))
    return _GH_BINARY[0]


def _gh_output(cwd: Path, args: list[str], extra_env: dict[str, str]) -> str | None:
    """Run ``gh <args>`` in *cwd*; its stripped output, or ``None`` on any failure.

    *extra_env* holds only validated ``GH_REPO``/``GH_HOST`` values; nothing
    else from the judged command reaches this process.
    """
    binary = _gh_binary()
    if binary is None:
        return None
    try:
        result = subprocess.run(
            [binary, *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=10,
            env={**os.environ, **extra_env},
        )
    except Exception:
        return None
    out = result.stdout.strip()
    return out if result.returncode == 0 and out else None


# ---------------------------------------------------------------------------
# Flag parsing (pflag rules: -Xv, -X=v, -X v, --long=v, --long v, clusters)
# ---------------------------------------------------------------------------


@dataclass
class _Parsed:
    positionals: list[str] = field(default_factory=list)
    values: dict[str, list[str]] = field(default_factory=dict)
    booleans: set[str] = field(default_factory=set)
    unknown: list[str] = field(default_factory=list)
    confused: bool = False

    def one(self, name: str) -> str | None:
        """The single value of *name*; ``confused`` if given twice differently."""
        vals = self.values.get(name, [])
        if len(set(vals)) > 1:
            self.confused = True
        return vals[-1] if vals else None


def _parse(args: list[str], value_flags: dict[str, str], bool_flags: dict[str, str]) -> _Parsed:
    """Split *args* into positionals and flags; flags map to a canonical name."""
    out = _Parsed()
    i = 0
    end_of_flags = False
    while i < len(args):
        arg = args[i]
        i += 1
        if end_of_flags or arg == "-" or not arg.startswith("-"):
            out.positionals.append(arg)
            continue
        if arg == "--":
            end_of_flags = True
            continue
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if name in value_flags:
                if not eq:
                    if i >= len(args):
                        out.confused = True
                        break
                    value = args[i]
                    i += 1
                out.values.setdefault(value_flags[name], []).append(value)
            elif name in bool_flags:
                out.booleans.add(bool_flags[name])
            else:
                out.unknown.append(name)
            continue
        cluster = arg[1:]
        for pos, char in enumerate(cluster):
            short = "-" + char
            if short in value_flags:
                value = cluster[pos + 1:]
                if value.startswith("="):
                    value = value[1:]
                if not value:
                    if i >= len(args):
                        out.confused = True
                        break
                    value = args[i]
                    i += 1
                out.values.setdefault(value_flags[short], []).append(value)
                break
            if short in bool_flags:
                out.booleans.add(bool_flags[short])
            else:
                out.unknown.append(short)
    return out


def _flags(*specs: str) -> dict[str, str]:
    """``"-R/--repo"`` → {"-R": "repo", "--repo": "repo"}."""
    table: dict[str, str] = {}
    for spec in specs:
        names = spec.split("/")
        canonical = names[-1].lstrip("-")
        for name in names:
            table[name] = canonical
    return table


#: Flags gh accepts before ``pr``/``api`` or between ``pr`` and its verb.
_GLOBAL_VALUES = _flags("-R/--repo", "--hostname")
_GLOBAL_BOOLS = _flags("-h/--help")

_MERGE_VALUES = _flags(
    "-R/--repo", "-b/--body", "-F/--body-file", "-t/--subject",
    "-A/--author-email", "--match-head-commit",
)
_MERGE_BOOLS = _flags(
    "--admin", "--auto", "-d/--delete-branch", "--disable-auto", "-m/--merge",
    "-r/--rebase", "-s/--squash", "-h/--help",
)
_CREATE_VALUES = _flags(
    "-R/--repo", "-B/--base", "-H/--head", "-t/--title", "-b/--body",
    "-F/--body-file", "-a/--assignee", "-l/--label", "-m/--milestone",
    "-p/--project", "-r/--reviewer", "-T/--template", "--recover",
)
_CREATE_BOOLS = _flags(
    "-d/--draft", "--dry-run", "-e/--editor", "-f/--fill", "--fill-first",
    "--fill-verbose", "--no-maintainer-edit", "-w/--web", "-h/--help",
)
_EDIT_VALUES = _flags(
    "-R/--repo", "-B/--base", "-t/--title", "-b/--body", "-F/--body-file",
    "--add-assignee", "--remove-assignee", "--add-label", "--remove-label",
    "--add-project", "--remove-project", "--add-reviewer", "--remove-reviewer",
    "-m/--milestone",
)
_EDIT_BOOLS = _flags("--remove-milestone", "-h/--help")
_API_VALUES = _flags(
    "-X/--method", "-H/--header", "-f/--raw-field", "-F/--field", "--input",
    "-q/--jq", "-t/--template", "--hostname", "--cache", "-p/--preview",
)
_API_BOOLS = _flags("-i/--include", "--paginate", "--silent", "--slurp", "--verbose", "-h/--help")

#: Long flags whose spelling must be exact; anything else starting with
#: one of these is a flag the parser did not understand.
_KEY_LONG_FLAGS = ("--repo", "--base", "--method", "--hostname")

# ---------------------------------------------------------------------------
# Inline environment and working directory
# ---------------------------------------------------------------------------

_ASSIGNMENT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_REPO_RE = re.compile(r"^(?:[A-Za-z0-9.-]+/)?[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+(?::\d+)?$")
_EXPANSION_RE = re.compile(r"[$`]")

#: Inline variables that could point the lookup at another binary,
#: account, config or repository: the lookup is skipped and the call asks.
_UNSAFE_ENV = frozenset({
    "PATH", "HOME", "GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GIT_DIR", "GIT_WORK_TREE",
})

_CHDIR_FLAG_RE = re.compile(r"^(-[A-Za-z]*[CD].*|--chdir(=.*)?)$")


@dataclass
class _Context:
    env: dict[str, str]
    lookup_allowed: bool
    known_dir: bool


def _context(prefix: list[str], known_dir: bool) -> _Context:
    """What the words before ``gh`` mean for the base lookup."""
    env: dict[str, str] = {}
    lookup_allowed = True
    for word in prefix:
        match = _ASSIGNMENT_RE.match(word)
        if match:
            name, value = match.groups()
            if name in _UNSAFE_ENV or name.startswith("LD_") or name.startswith("DYLD_"):
                lookup_allowed = False
            elif name == "GH_REPO":
                if _REPO_RE.match(value):
                    env[name] = value
                else:
                    lookup_allowed = False
            elif name == "GH_HOST":
                if _HOST_RE.match(value):
                    env[name] = value
                else:
                    lookup_allowed = False
        elif _CHDIR_FLAG_RE.match(word):
            # env -C dir / env --chdir=dir / sudo -D dir: like a `cd`.
            known_dir = False
    return _Context(env, lookup_allowed, known_dir)


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

_PULL_MERGE_RE = re.compile(r"(?:^|/)repos/[^/]+/[^/]+/pulls/[^/?]+/merge/?(?:\?.*)?$")
_PULL_RE = re.compile(r"(?:^|/)repos/[^/]+/[^/]+/pulls/[^/?]+/?(?:\?.*)?$")
_GRAPHQL_MUTATIONS = ("mergePullRequest", "enablePullRequestAutoMerge", "updatePullRequest")
_PR_WORDS = frozenset({"merge", "create", "edit"})

UNREADABLE = (
    "cannot fully read this gh command that may open, retarget or merge a "
    "pull request, so it is treated as targeting a protected branch"
)


def _unresolved(action: str) -> str:
    return (
        f"cannot resolve the base branch of the pull request {action} acts on, "
        "so it is treated as a protected branch"
    )


def _base_reason(action: str, base: str | None, protected: tuple[str, ...]) -> str | None:
    if base is None or _EXPANSION_RE.search(base):
        return _unresolved(action)
    if base in protected:
        return f"{action} targets protected branch {base!r}"
    return None


def _key_flag_confusion(parsed: _Parsed) -> bool:
    return parsed.confused or any(
        name.startswith(_KEY_LONG_FLAGS) for name in parsed.unknown
    )


def reason(
    words: list[str], stripped: list[str], cwd: Path, protected: tuple[str, ...],
    known_dir: bool = True,
) -> str | None:
    """Why the ``gh`` command in *words* needs consent, or ``None``.

    *stripped* is *words* without env assignments and wrappers. Never
    raises: an internal error is itself a reason to ask.
    """
    try:
        if not stripped or Path(stripped[0]).name != "gh":
            return None
        prefix = words[: len(words) - len(stripped)]
        return _reason(stripped[1:], _context(prefix, known_dir), cwd, protected)
    except Exception:
        return UNREADABLE


def _reason(args: list[str], ctx: _Context, cwd: Path, protected: tuple[str, ...]) -> str | None:
    # Leading flags, then the command path (`pr merge`, `api`), with gh's
    # inherited flags allowed between `pr` and its verb.
    head_args: list[str] = []
    path: list[str] = []
    i = 0
    while i < len(args) and len(path) < (2 if path[:1] == ["pr"] else 1):
        arg = args[i]
        if arg.startswith("-") and arg != "-":
            head_args.append(arg)
            # A flag still wanting its value (`-R`, `--repo`, `-hR`) takes the next word.
            wants_value = _parse([arg], _GLOBAL_VALUES, _GLOBAL_BOOLS).confused
            if wants_value and i + 1 < len(args):
                head_args.append(args[i + 1])
                i += 1
        else:
            path.append(arg)
        i += 1
    rest = args[i:]
    head = _parse(head_args, _GLOBAL_VALUES, _GLOBAL_BOOLS)
    mentions_pr = any(a in _PR_WORDS or "pulls/" in a or a == "graphql" for a in args)
    if head.unknown or _key_flag_confusion(head):
        return UNREADABLE if mentions_pr else None

    if path == ["pr", "merge"]:
        return _merge(head, _parse(rest, _MERGE_VALUES, _MERGE_BOOLS), ctx, cwd, protected)
    if path == ["pr", "create"]:
        return _create(head, _parse(rest, _CREATE_VALUES, _CREATE_BOOLS), ctx, cwd, protected)
    if path == ["pr", "edit"]:
        parsed = _parse(rest, _EDIT_VALUES, _EDIT_BOOLS)
        if _key_flag_confusion(parsed):
            return UNREADABLE
        base = parsed.one("base")
        if parsed.confused:
            return UNREADABLE
        return None if base is None else _base_reason("gh pr edit --base", base, protected)
    if path == ["api"]:
        return _api(head, _parse(rest, _API_VALUES, _API_BOOLS), ctx, cwd, protected)
    return None


def _repo(head: _Parsed, parsed: _Parsed) -> tuple[str | None, bool]:
    """The ``--repo`` given anywhere, and whether it was ambiguous."""
    values = head.values.get("repo", []) + parsed.values.get("repo", [])
    if len(set(values)) > 1 or any(_EXPANSION_RE.search(v) for v in values):
        return None, True
    return (values[-1] if values else None), False


def _merge(head, parsed, ctx, cwd, protected) -> str | None:
    if "disable-auto" in parsed.booleans:
        return None
    repo, ambiguous = _repo(head, parsed)
    # An unknown flag may have swallowed the selector: ask.
    if ambiguous or parsed.unknown or _key_flag_confusion(parsed) or len(parsed.positionals) > 1:
        return UNREADABLE
    selector = parsed.positionals[0] if parsed.positionals else None
    if selector is not None and _EXPANSION_RE.search(selector):
        return _unresolved("gh pr merge")
    explicit = bool(repo or "GH_REPO" in ctx.env or (selector and "://" in selector))
    if not ctx.lookup_allowed or not (ctx.known_dir or explicit):
        return _unresolved("gh pr merge")
    query = ["pr", "view", *([selector] if selector else [])]
    query += ["-R", repo] if repo else []
    query += ["--json", "baseRefName", "--jq", ".baseRefName"]
    return _base_reason("gh pr merge", _gh_output(cwd, query, ctx.env), protected)


def _create(head, parsed, ctx, cwd, protected) -> str | None:
    repo, ambiguous = _repo(head, parsed)
    base = parsed.one("base")
    if ambiguous or _key_flag_confusion(parsed):
        return UNREADABLE
    if base is not None:
        return _base_reason("gh pr create", base, protected)
    # No --base: gh opens the pull request against the default branch.
    if not ctx.lookup_allowed or not (ctx.known_dir or repo or "GH_REPO" in ctx.env):
        return _unresolved("gh pr create")
    query = ["repo", "view", *([repo] if repo else [])]
    query += ["--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"]
    return _base_reason("gh pr create", _gh_output(cwd, query, ctx.env), protected)


def _method(parsed: _Parsed) -> str:
    """The HTTP method a ``gh api`` call uses (gh's own defaulting rules)."""
    method = parsed.one("method")
    if method:
        return method.upper()
    if any(parsed.values.get(k) for k in ("raw-field", "field", "input")):
        return "POST"
    return "GET"


def _api(head, parsed, ctx, cwd, protected) -> str | None:
    if _key_flag_confusion(parsed):
        return UNREADABLE if any("pulls/" in p or p == "graphql" for p in parsed.positionals) else None
    method = _method(parsed)
    fields = parsed.values.get("raw-field", []) + parsed.values.get("field", [])
    has_input = bool(parsed.values.get("input"))
    if parsed.confused:
        return UNREADABLE
    for endpoint in parsed.positionals:
        if endpoint.strip("/") == "graphql":
            text = " ".join(fields)
            if any(m in text for m in _GRAPHQL_MUTATIONS):
                return (
                    "gh api graphql runs a pull-request merge or retarget mutation, "
                    "whose base branch the guard cannot resolve"
                )
            if has_input or any("=@" in f for f in fields):
                return UNREADABLE  # the query comes from a file the guard cannot see
            continue
        if method == "GET":
            continue
        if _PULL_MERGE_RE.search(endpoint):
            return _api_merge(endpoint, head, parsed, ctx, cwd, protected)
        if _PULL_RE.search(endpoint):
            if has_input:
                return UNREADABLE  # the body may set base
            for f in fields:
                key, _, value = f.partition("=")
                if key == "base":
                    if value.startswith("@"):
                        return UNREADABLE
                    return _base_reason("gh api …/pulls/<n> base=", value, protected)
    return None


def _api_merge(endpoint, head, parsed, ctx, cwd, protected) -> str | None:
    hosts = head.values.get("hostname", []) + parsed.values.get("hostname", [])
    if len(set(hosts)) > 1 or _EXPANSION_RE.search(endpoint) or any(
        _EXPANSION_RE.search(h) or not _HOST_RE.match(h) for h in hosts
    ):
        return UNREADABLE
    placeholders = "{" in endpoint
    if not ctx.lookup_allowed or (placeholders and not (ctx.known_dir or "GH_REPO" in ctx.env)):
        return _unresolved("gh api …/merge")
    pull = re.sub(r"/merge/?(?:\?.*)?$", "", endpoint)
    query = ["api", pull, *(["--hostname", hosts[-1]] if hosts else []), "--jq", ".base.ref"]
    return _base_reason("gh api …/merge", _gh_output(cwd, query, ctx.env), protected)
