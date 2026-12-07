"""The ``gh api`` half of the pull-request rule, and what both halves share.

:mod:`.pr_guard` judges ``gh pr …``; this module judges ``gh api`` writes
and holds the pflag-style parser and the reason strings both use. It makes
no network call itself: lookups go through the ``lookup`` callable the
caller passes in.

A non-GET ``gh api`` call is routed by its endpoint's resource segment
(``repos/<o>/<r>/<resource>/…`` or ``repositories/<id>/<resource>/…``). A
literal resource outside the gated set (issues, statuses, labels, …) is
allowed whatever else the path holds; a gated one is judged; a resource the
guard cannot read asks. The rule guards against accidents: it does not try
to work out what a shell variable inside the path might contain.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

# ---------------------------------------------------------------------------
# Reasons
# ---------------------------------------------------------------------------

UNREADABLE = (
    "cannot fully read this gh command that may open, retarget or merge a "
    "pull request, so it is treated as targeting a protected branch"
)
GRAPHQL_MUTATION = (
    "gh api graphql runs a mutation that can merge, retarget or write a branch, "
    "whose target the guard cannot resolve"
)
MUTATIONS = (
    "mergePullRequest", "enablePullRequestAutoMerge", "updatePullRequest",
    "enqueuePullRequest", "mergeBranch", "createCommitOnBranch", "updateRef",
    "updateRefs", "createRef",
)

#: gh's own endpoint placeholders: gh substitutes them, the shell does not.
GH_PLACEHOLDER_RE = re.compile(r"\{(?:owner|repo|branch)\}")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*(?::\d+)?$")


def unresolved(action: str) -> str:
    return (
        f"cannot resolve the base branch of the pull request {action} acts on, "
        "so it is treated as a protected branch"
    )


def base_reason(action: str, base: str | None, protected: tuple[str, ...]) -> str | None:
    if base is None:
        return unresolved(action)
    if base in protected:
        return f"{action} targets protected branch {base!r}"
    return None


def _branch_reason(branch: str, protected: tuple[str, ...]) -> str | None:
    if branch in protected:
        return f"gh api writes to protected branch {branch!r}"
    return None


# ---------------------------------------------------------------------------
# Flag parsing (pflag rules: -Xv, -X=v, -X v, --long=v, --long v, clusters)
# ---------------------------------------------------------------------------


@dataclass
class Parsed:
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


#: The spellings pflag's ``strconv.ParseBool`` accepts.
_TRUE_VALUES = frozenset({"1", "t", "T", "TRUE", "true", "True"})
_FALSE_VALUES = frozenset({"0", "f", "F", "FALSE", "false", "False"})


def parse(args: list[str], value_flags: dict[str, str], bool_flags: dict[str, str]) -> Parsed:
    """Split *args* into positionals and flags; flags map to a canonical name."""
    out = Parsed()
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
                # pflag: --flag=false turns a boolean off; any other value is
                # not one the guard can trust to mean "on".
                if not eq or value in _TRUE_VALUES:
                    out.booleans.add(bool_flags[name])
                elif value not in _FALSE_VALUES:
                    out.unknown.append(name)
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


def flags(*specs: str) -> dict[str, str]:
    """``"-R/--repo"`` → {"-R": "repo", "--repo": "repo"}."""
    table: dict[str, str] = {}
    for spec in specs:
        names = spec.split("/")
        canonical = names[-1].lstrip("-")
        for name in names:
            table[name] = canonical
    return table


#: Long flags whose spelling must be exact; anything else starting with
#: one of these is a flag the parser did not understand.
_KEY_LONG_FLAGS = ("--repo", "--base", "--method", "--hostname")


def key_flag_confusion(parsed: Parsed) -> bool:
    return parsed.confused or any(name.startswith(_KEY_LONG_FLAGS) for name in parsed.unknown)


API_VALUES = flags(
    "-X/--method", "-H/--header", "-f/--raw-field", "-F/--field", "--input",
    "-q/--jq", "-t/--template", "--hostname", "--cache", "-p/--preview",
)
API_BOOLS = flags("-i/--include", "--paginate", "--silent", "--slurp", "--verbose", "-h/--help")

# ---------------------------------------------------------------------------
# gh api
# ---------------------------------------------------------------------------

Lookup = Callable[[list[str]], "str | None"]
Literal = Callable[[str], bool]


class LookupContext(Protocol):
    """What the commands around a ``gh api`` call allow its lookup to do."""

    @property
    def env(self) -> dict[str, str]:
        """Validated ``GH_REPO``/``GH_HOST`` values set inline on the call."""
        ...

    @property
    def lookup_allowed(self) -> bool:
        """False when earlier commands may have changed what a lookup sees."""
        ...

    @property
    def known_dir(self) -> bool:
        """False when the call may run in a directory other than the session's."""
        ...

#: Resources that can merge, retarget or write a branch. A literal resource
#: outside this set is never gated.
_GATED_RESOURCES = frozenset({
    "pulls", "merges", "merge-upstream", "git", "branches", "contents", "graphql",
})
_RESOURCE_NAME_RE = re.compile(r"^[a-z][a-z_-]*$")


def _method(parsed: Parsed) -> str:
    """The HTTP method a ``gh api`` call uses (gh's own defaulting rules)."""
    method = parsed.one("method")
    if method:
        return method.upper()
    if any(parsed.values.get(k) for k in ("raw-field", "field", "input")):
        return "POST"
    return "GET"


def _normalise(endpoint: str) -> str | None:
    """``repos/o/r/pulls/1/merge`` from any spelling gh accepts; None if unreadable."""
    e = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://[^/]*", "", endpoint)
    e = re.split(r"[?#]", e, maxsplit=1)[0].lstrip("/")
    for prefix in ("api/v3/", "api/"):
        if e.startswith(prefix):
            e = e[len(prefix):]
            break
    e = e.rstrip("/")
    return None if not e or "://" in e else e


def _fields(parsed: Parsed) -> list[tuple[str, str]]:
    raw = parsed.values.get("raw-field", []) + parsed.values.get("field", [])
    return [(k, v) for k, _, v in (f.partition("=") for f in raw)]


def _field_value(parsed: Parsed, keys: tuple[str, ...], lit: Literal) -> tuple[str | None, bool]:
    """The one value of fields *keys*; unreadable on ``--input``, ``@file``,
    a non-literal value, or two different values."""
    if parsed.values.get("input"):
        return None, True
    values = [v for k, v in _fields(parsed) if k in keys]
    if any(v.startswith("@") or not lit(v) for v in values) or len(set(values)) > 1:
        return None, True
    return (values[0] if values else None), False


@dataclass
class _Call:
    """One ``gh api`` write being judged."""

    raw: str
    method: str
    head: Parsed
    parsed: Parsed
    ctx: LookupContext
    protected: tuple[str, ...]
    lit: Literal
    lookup: Lookup

    def hosts(self) -> list[str] | None:
        """The ``--hostname`` values, or None when unreadable or ambiguous."""
        hosts = self.head.values.get("hostname", []) + self.parsed.values.get("hostname", [])
        if len(set(hosts)) > 1 or any(not self.lit(h) or not HOST_RE.match(h) for h in hosts):
            return None
        return hosts

    def can_look_up(self, prefix: list[str]) -> bool:
        placeholders = any(GH_PLACEHOLDER_RE.search(p) for p in prefix)
        return self.ctx.lookup_allowed and (
            not placeholders or self.ctx.known_dir or "GH_REPO" in self.ctx.env
        )


def api_reason(
    head: Parsed, parsed: Parsed, ctx: LookupContext, protected: tuple[str, ...],
    lit: Literal, lookup: Lookup,
) -> str | None:
    """Why a ``gh api`` call needs consent, or ``None``."""
    if key_flag_confusion(parsed) or not all(lit(m) for m in parsed.values.get("method", [])):
        return UNREADABLE
    method = _method(parsed)
    if parsed.confused:
        return UNREADABLE
    if method == "GET":
        return None
    if len(parsed.positionals) != 1:
        return UNREADABLE
    raw = parsed.positionals[0]
    if "%" in raw:
        return UNREADABLE  # percent-encoding can hide a gated path
    endpoint = _normalise(raw)
    if endpoint is None:
        return UNREADABLE
    parts = endpoint.split("/")
    if any(p in ("", ".", "..") for p in parts) or not lit(parts[0]):
        return UNREADABLE
    if parts == ["graphql"]:
        return _graphql(parsed, lit)
    if parts[0] == "repos":
        # A variable owner may hold "owner/repo", which moves the resource left.
        positions = [2, 3] if not lit(parts[1]) else [3]
    elif parts[0] == "repositories":
        positions = [2]
    else:
        return None
    call = _Call(raw, method, head, parsed, ctx, protected, lit, lookup)
    candidates = [p for p in positions if p < len(parts)]
    if not candidates:
        return None if all(lit(p) for p in parts) else UNREADABLE
    gated = [p for p in candidates if lit(parts[p]) and parts[p] in _GATED_RESOURCES]
    if gated:
        p = gated[0]
        prefix = parts[:p] if p == positions[-1] and all(lit(x) for x in parts[:p]) else None
        return _route(parts[p:], prefix, call)
    if any(lit(parts[p]) and _RESOURCE_NAME_RE.match(parts[p]) for p in candidates):
        return None  # a literal, ungated resource: issues, statuses, labels, …
    return UNREADABLE


def _route(tail: list[str], prefix: list[str] | None, call: _Call) -> str | None:
    """One gated resource; *prefix* is the literal ``repos/<o>/<r>`` or
    ``repositories/<id>`` part, or None when it holds a variable."""
    resource, rest = tail[0], tail[1:]
    if resource == "pulls":
        return _pulls(rest, prefix, call)
    if not all(call.lit(p) for p in rest):
        return UNREADABLE
    if resource == "merges":
        return "gh api …/merges merges one branch into another without a pull request"
    if resource == "merge-upstream":
        branch, unreadable = _field_value(call.parsed, ("branch",), call.lit)
        if unreadable or branch is None:
            return UNREADABLE
        return _branch_reason(branch, call.protected)
    if resource == "git":
        return _ref(rest[1:], call) if rest[:1] == ["refs"] else None
    if resource == "branches":
        names = {"/".join(rest[:k]) for k in range(1, len(rest) + 1)}
        hit = sorted(names & set(call.protected))
        return _branch_reason(hit[0], call.protected) if hit else None
    if resource == "contents":
        return _contents(prefix, call)
    return UNREADABLE  # graphql under a repository: not a real route, ask


def _pulls(rest: list[str], prefix: list[str] | None, call: _Call) -> str | None:
    if len(rest) <= 1:
        # POST …/pulls opens a pull request; PATCH …/pulls/<n> may retarget it.
        base, unreadable = _field_value(call.parsed, ("base", "base[]"), call.lit)
        if unreadable or (base is None and not rest):
            return UNREADABLE
        if base is not None:
            return base_reason("gh api …/pulls base=", base, call.protected)
        # No base: a PATCH only edits the pull request. Any other write to a
        # non-literal pulls/<x> could be …/merge in disguise.
        return None if call.method == "PATCH" or call.lit(rest[0]) else UNREADABLE
    if not all(call.lit(p) for p in rest[1:]):
        return UNREADABLE
    if rest[1:] != ["merge"]:
        return None  # comments, reviews, requested_reviewers: not a merge
    hosts = call.hosts()
    if prefix is None or not call.lit(rest[0]) or hosts is None:
        return unresolved("gh api …/merge")
    if not call.can_look_up(prefix):
        return unresolved("gh api …/merge")
    # A full URL keeps its host, so the lookup asks the same server.
    original = re.split(r"[?#]", call.raw, maxsplit=1)[0].rstrip("/")
    target = re.sub(r"/merge$", "", original) if "://" in original else "/".join(
        [*prefix, "pulls", rest[0]]
    )
    query = ["api", target, *(["--hostname", hosts[-1]] if hosts else []), "--jq", ".base.ref"]
    return base_reason("gh api …/merge", call.lookup(query), call.protected)


def _ref(rest: list[str], call: _Call) -> str | None:
    """Writes to ``git/refs`` (create) or ``git/refs/heads/<branch>``."""
    if not rest:
        ref, unreadable = _field_value(call.parsed, ("ref",), call.lit)
        if unreadable or ref is None:
            return UNREADABLE
        if not ref.startswith("refs/heads/"):
            return None
        branch = ref[len("refs/heads/"):]
    elif rest[0] == "heads":
        branch = "/".join(rest[1:])
        if not branch:
            return UNREADABLE
    else:
        return None
    return _branch_reason(branch, call.protected)


def _contents(prefix: list[str] | None, call: _Call) -> str | None:
    """A file write commits to ``branch``, or to the default branch without one."""
    branch, unreadable = _field_value(call.parsed, ("branch",), call.lit)
    if unreadable:
        return UNREADABLE
    if branch is not None:
        return _branch_reason(branch, call.protected)
    hosts = call.hosts()
    if prefix is None or hosts is None or not call.can_look_up(prefix):
        return unresolved("gh api …/contents")
    query = ["api", "/".join(prefix), *(["--hostname", hosts[-1]] if hosts else [])]
    default = call.lookup([*query, "--jq", ".default_branch"])
    if default is None:
        return unresolved("gh api …/contents")
    return _branch_reason(default, call.protected)


def _graphql(parsed: Parsed, lit: Literal) -> str | None:
    if parsed.values.get("input") or any(v.startswith("@") for _, v in _fields(parsed)):
        return UNREADABLE  # the query comes from a file the guard cannot see
    values = [v for _, v in _fields(parsed)]
    if not all(lit(v) for v in values):
        return UNREADABLE
    if any(m in v for v in values for m in MUTATIONS):
        return GRAPHQL_MUTATION
    return None
