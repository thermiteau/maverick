"""Pull requests into protected branches — the ``gh`` half of the scope guard.

Merging into a protected branch is gated like pushing to it (#187). The rule
is **literal-or-ask**: anything about a pull-request merge, creation or
retarget that the guard cannot read literally asks. It reports *why* a
command needs consent (a reason string, or ``None``); :mod:`.scope_guard`
turns that into an ASK, and ``resolve()`` into a DENY in autonomous mode.

Three passes over one command line:

1. **Structured.** Each simple command whose command word is ``gh`` is
   judged: its command path must be literal; for the gated verbs every value
   the decision depends on must be literal, or the call asks without a lookup.
   A pull request's base is resolved with one ``gh`` call (:func:`_gh_output`).
2. **Context.** Earlier commands on the same line that could change which
   pull request or repository the lookup sees (environment, ``source``,
   ``gh repo set-default``, a branch switch) mean no lookup: ask.
3. **Backstop.** A ``gh`` the structured pass could not judge — behind a
   wrapper or shell keyword (``timeout``, ``xargs``, ``if``, ``!``), inside a
   command substitution, or lost by the tokenizer — followed by a merge-like
   word asks. It does not try to parse these forms.

``gh`` aliases and extensions are not seen (their text lives in gh's config).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable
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
# Literal words
# ---------------------------------------------------------------------------

#: gh's own endpoint placeholders: gh substitutes them, the shell does not.
_GH_PLACEHOLDER_RE = re.compile(r"\{(?:owner|repo|branch)\}")


class _Literal:
    """Whether a shell-split word is exactly what the command passes.

    A word is non-literal when it holds ``$`` or a backtick, ``{ } * ? [``,
    a leading ``~``, or a backslash. Splitting loses the quoting, so the raw
    command decides which of those were live: a ``$`` counts only if some
    ``$`` or backtick in the command is outside single quotes, a glob or brace
    character only if one is unquoted. That keeps ``-f query='{ viewer }'``
    literal while ``-B {main,x}`` and ``"$PR"`` are not.
    """

    def __init__(self, command: str) -> None:
        self.live = _live_specials(_GH_PLACEHOLDER_RE.sub("", command))

    def __call__(self, word: str) -> bool:
        word = _GH_PLACEHOLDER_RE.sub("", word)
        if "\\" in word:
            return False
        if re.search(r"[$`]", word) and "$" in self.live:
            return False
        if re.search(r"[{}*?\[]", word) and "glob" in self.live:
            return False
        return not (word.startswith("~") and "~" in self.live)


def _live_specials(command: str) -> set[str]:
    """Which special characters occur where the shell would act on them."""
    live: set[str] = set()
    quote = None
    i = 0
    while i < len(command):
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = None
        elif ch == "\\":
            i += 1
        elif quote == '"':
            if ch == '"':
                quote = None
            elif ch in "$`":
                live.add("$")
        elif ch in "'\"":
            quote = ch
        elif ch in "$`":
            live.add("$")
        elif ch in "{}*?[":
            live.add("glob")
        elif ch == "~":
            live.add("~")
        i += 1
    return live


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
# Context: inline environment, working directory, earlier commands
# ---------------------------------------------------------------------------

_ASSIGNMENT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_REPO_RE = re.compile(r"^(?:[A-Za-z0-9.-]+/)?[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*(?::\d+)?$")

#: Variables that could point the lookup at another binary, account, config,
#: repository or checkout. GH_REPO/GH_HOST inline on the gh call itself are
#: the exception: validated, they are passed to the lookup.
_SENSITIVE_ENV_RE = re.compile(r"^(GH_|GITHUB_|GIT_|LD_|DYLD_)|^(PATH|HOME|XDG_CONFIG_HOME)$")

_CHDIR_FLAG_RE = re.compile(r"^(-[A-Za-z]*[CD].*|--chdir(=.*)?)$")

_ENV_BUILTINS = frozenset({"export", "declare", "typeset", "unset", "readonly", "local"})
_SOURCING = frozenset({"source", ".", "eval"})
_GH_STATE_PATHS = (["repo", "set-default"], ["auth", "switch"], ["auth", "login"], ["config", "set"])


@dataclass
class _Taint:
    """What earlier commands on the line may have changed for the lookup."""

    env: bool = False
    #: An earlier git or gh command: it may have changed the current branch
    #: (checkout, switch, `gh pr checkout`, clone, a git alias).
    branch: bool = False

    def update(self, words: list[str], stripped: list[str]) -> None:
        if not stripped:
            if any(_sensitive(w) for w in words):
                self.env = True
            return
        name = stripped[0] if stripped[0] == "." else Path(stripped[0]).name
        if name in _ENV_BUILTINS and any(_sensitive(w) for w in stripped[1:]):
            self.env = True
        elif name in _SOURCING:
            self.env = True
        call = _gh_call(stripped)
        if call is not None:
            self.branch = True
            if _command_path(call[0])[1][:2] in _GH_STATE_PATHS:
                self.env = True
        elif name == "git":
            self.branch = True


def _sensitive(word: str) -> bool:
    return bool(_SENSITIVE_ENV_RE.match(word.split("=", 1)[0]))


@dataclass
class _Context:
    env: dict[str, str]
    lookup_allowed: bool
    known_dir: bool
    branch_changed: bool = False


def _context(prefix: list[str], known_dir: bool, taint: _Taint) -> _Context:
    """What the words before ``gh``, and the commands before it, mean for the lookup."""
    env: dict[str, str] = {}
    lookup_allowed = not taint.env
    for word in prefix:
        match = _ASSIGNMENT_RE.match(word)
        if match:
            name, value = match.groups()
            if name == "GH_REPO" and _REPO_RE.match(value):
                env[name] = value
            elif name == "GH_HOST" and _HOST_RE.match(value):
                env[name] = value
            elif _sensitive(name):
                lookup_allowed = False
        elif _CHDIR_FLAG_RE.match(word):
            # env -C dir / env --chdir=dir / sudo -D dir: like a `cd`.
            known_dir = False
    return _Context(env, lookup_allowed, known_dir, taint.branch)


# ---------------------------------------------------------------------------
# Reasons
# ---------------------------------------------------------------------------

UNREADABLE = (
    "cannot fully read this gh command that may open, retarget or merge a "
    "pull request, so it is treated as targeting a protected branch"
)
_UNJUDGED = (
    "a gh command that may open, retarget or merge a pull request runs behind "
    "a wrapper, shell keyword or command substitution the guard does not "
    "parse, so it is treated as targeting a protected branch"
)
_UNPARSEABLE = (
    "cannot parse this command, and it runs gh, so it is treated as opening, "
    "retargeting or merging a pull request into a protected branch"
)
_GRAPHQL_MUTATION = (
    "gh api graphql runs a mutation that can merge, retarget or write a branch, "
    "whose target the guard cannot resolve"
)


def _unresolved(action: str) -> str:
    return (
        f"cannot resolve the base branch of the pull request {action} acts on, "
        "so it is treated as a protected branch"
    )


def _base_reason(action: str, base: str | None, protected: tuple[str, ...]) -> str | None:
    if base is None:
        return _unresolved(action)
    if base in protected:
        return f"{action} targets protected branch {base!r}"
    return None


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

_GH_TOKEN = r"(?<![\w.-])gh(?![\w-])"
_GH_TOKEN_RE = re.compile(_GH_TOKEN)
_MUTATIONS = (
    "mergePullRequest", "enablePullRequestAutoMerge", "updatePullRequest",
    "enqueuePullRequest", "mergeBranch", "createCommitOnBranch", "updateRef",
    "updateRefs", "createRef",
)
_MERGE_LIKE = (
    r"(?<![\w-])merge(?![\w-])|(?<![\w-])--base|(?<![\w-])-B|"
    r"(?<![\w-])set-default(?![\w-])|" + "|".join(_MUTATIONS)
)
_MERGE_LIKE_RE = re.compile(_MERGE_LIKE)
_GH_AFTER_MERGE_RE = re.compile(_GH_TOKEN + r".*?(?:" + _MERGE_LIKE + ")", re.S)
#: A word that runs gh without being a command word the parser judged:
#: ``gh`` after a keyword or wrapper, or opening a substitution (`` x=`gh ``).
_BARE_GH_WORD_RE = re.compile(r"^(?:.*[`(=!{\"'])?(?:[^\s`(=]*/)?gh[`\"');}]*$")


def command_reason(
    command: str,
    segments: list[list[str]] | None,
    strip: Callable[[list[str]], list[str]],
    cwd: Path,
    protected: tuple[str, ...],
    moves_dir: bool = False,
) -> str | None:
    """Why *command* needs consent for a pull request, or ``None``.

    *segments* are the words of each simple command in order (nested
    ``bash -c`` scripts included), or ``None`` when the command could not be
    tokenized. *strip* drops env assignments and wrappers. Never raises: an
    internal error is itself a reason to ask.
    """
    try:
        if segments is None:
            return _UNPARSEABLE if _GH_TOKEN_RE.search(command) else None
        return _judge(command, segments, strip, cwd, protected, moves_dir)
    except Exception:
        return UNREADABLE


def _gh_call(stripped: list[str]) -> tuple[list[str], int] | None:
    """The arguments of a gh invocation, and the index of its ``gh`` word.

    Plain ``gh``, or Maverick's App wrapper ``[uv run] maverick gh-app gh
    [--]``: it runs the same gh, in the same directory, with only
    ``GH_TOKEN`` set to the App's, so the guard's own lookup (as the user)
    resolves the same pull request.
    """
    if not stripped:
        return None
    if Path(stripped[0]).name == "gh":
        return stripped[1:], 0
    lead = 2 if stripped[:2] == ["uv", "run"] else 0
    if (
        len(stripped) > lead + 2
        and Path(stripped[lead]).name == "maverick"
        and stripped[lead + 1:lead + 3] == ["gh-app", "gh"]
    ):
        start = lead + 3
        if stripped[start:start + 1] == ["--"]:
            start += 1
        return stripped[start:], lead + 2
    return None


#: Commands that run code given inline as an argument.
_EXECUTOR_RE = re.compile(
    r"^(python[\d.]*|node|nodejs|deno|bun|perl|ruby|php|lua|tclsh|pwsh|osascript"
    r"|awk|gawk|mawk|ssh|su|parallel|script)$"
)


def _runs_hidden_gh(command: str, stripped: list[str]) -> bool:
    """A command word in a variable, or inline code, that may run a gh merge."""
    rest = " ".join(stripped[1:])
    if re.search(r"[$`]", stripped[0]):
        return bool(_GH_TOKEN_RE.search(command) and _MERGE_LIKE_RE.search(rest))
    if _EXECUTOR_RE.match(Path(stripped[0]).name):
        return any(_GH_AFTER_MERGE_RE.search(w) for w in stripped[1:])
    return False


def _raw_backstop(command: str) -> str | None:
    """A gh word followed, on the same line, by a merge-like word."""
    for line in command.split("\n"):
        if _GH_AFTER_MERGE_RE.search(line):
            return _UNJUDGED
    return None


def _judge(command, segments, strip, cwd, protected, moves_dir) -> str | None:
    lit = _Literal(command)
    taint = _Taint()
    saw_gh = False
    for words in segments:
        stripped = strip(words)
        for word in words:
            if _GH_TOKEN_RE.search(word):
                saw_gh = True
                if re.search(r"\$\(|`", word) and _GH_AFTER_MERGE_RE.search(word):
                    return _UNJUDGED  # gh inside a command substitution
        call = _gh_call(stripped)
        offset = len(words) - len(stripped)
        if call is not None:
            ctx = _context(words[:offset], not moves_dir, taint)
            why = _reason(call[0], ctx, cwd, protected, lit)
            if why:
                return why
        command_word = offset + call[1] if call is not None else -1
        if call is None and stripped and _runs_hidden_gh(command, stripped):
            return _UNJUDGED
        for i, word in enumerate(words):
            if i != command_word and _BARE_GH_WORD_RE.match(word) and _MERGE_LIKE_RE.search(
                " ".join(words[i + 1:])
            ):
                return _UNJUDGED  # gh behind a wrapper, keyword or substitution
        taint.update(words, stripped)
    if not saw_gh:
        return _raw_backstop(command)  # the tokenizer lost a gh word
    return None


# ---------------------------------------------------------------------------
# One gh invocation
# ---------------------------------------------------------------------------

_PATH_WORD_RE = re.compile(r"^[a-z][a-z0-9-]*$")


def _command_path(args: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Leading flags, the command path (``pr merge``, ``api``), and the rest.

    gh's inherited flags may sit before the path and between ``pr`` and its
    verb; a flag still wanting its value takes the next word.
    """
    head: list[str] = []
    path: list[str] = []
    i = 0
    while i < len(args) and len(path) < (2 if path[:1] == ["pr"] else 1):
        arg = args[i]
        if arg.startswith("-") and arg != "-":
            head.append(arg)
            if _parse([arg], _GLOBAL_VALUES, _GLOBAL_BOOLS).confused and i + 1 < len(args):
                head.append(args[i + 1])
                i += 1
        else:
            path.append(arg)
        i += 1
    rest = args[i:]
    if path and path[0] not in ("pr", "api"):
        sub = next((a for a in rest if not a.startswith("-")), None)
        if sub is not None:
            path.append(sub)
    return head, path, rest


def _reason(args: list[str], ctx: _Context, cwd: Path, protected: tuple[str, ...], lit) -> str | None:
    head_args, path, rest = _command_path(args)
    head = _parse(head_args, _GLOBAL_VALUES, _GLOBAL_BOOLS)
    if not all(lit(w) for w in path):
        return UNREADABLE
    if path and not _PATH_WORD_RE.match(path[0]):
        return UNREADABLE
    if path[:1] == ["pr"] and len(path) > 1 and not _PATH_WORD_RE.match(path[1]):
        return UNREADABLE
    mentions_pr = any(a in ("merge", "create", "edit") or "pulls/" in a or a == "graphql" for a in args)
    if head.unknown or _key_flag_confusion(head):
        return UNREADABLE if mentions_pr else None
    if any(not lit(v) for vals in head.values.values() for v in vals) and mentions_pr:
        return UNREADABLE

    if path == ["pr", "merge"]:
        return _merge(head, _parse(rest, _MERGE_VALUES, _MERGE_BOOLS), ctx, cwd, protected, lit)
    if path == ["pr", "create"]:
        return _create(head, _parse(rest, _CREATE_VALUES, _CREATE_BOOLS), ctx, cwd, protected, lit)
    if path == ["pr", "edit"]:
        parsed = _parse(rest, _EDIT_VALUES, _EDIT_BOOLS)
        base = parsed.one("base")
        if _key_flag_confusion(parsed) or (base is not None and not lit(base)):
            return UNREADABLE
        return None if base is None else _base_reason("gh pr edit --base", base, protected)
    if path == ["api"]:
        return _api(head, _parse(rest, _API_VALUES, _API_BOOLS), ctx, cwd, protected, lit)
    return None


def _key_flag_confusion(parsed: _Parsed) -> bool:
    return parsed.confused or any(
        name.startswith(_KEY_LONG_FLAGS) for name in parsed.unknown
    )


def _repo(head: _Parsed, parsed: _Parsed, lit) -> tuple[str | None, bool]:
    """The ``--repo`` given anywhere, and whether it was unreadable."""
    values = head.values.get("repo", []) + parsed.values.get("repo", [])
    if len(set(values)) > 1 or not all(lit(v) for v in values):
        return None, True
    return (values[-1] if values else None), False


def _merge(head, parsed, ctx, cwd, protected, lit) -> str | None:
    if "disable-auto" in parsed.booleans:
        return None
    repo, unreadable = _repo(head, parsed, lit)
    # An unknown flag may have swallowed the selector: ask.
    if unreadable or parsed.unknown or _key_flag_confusion(parsed) or len(parsed.positionals) > 1:
        return UNREADABLE
    selector = parsed.positionals[0] if parsed.positionals else None
    if selector is not None and not lit(selector):
        return _unresolved("gh pr merge")
    fixed = bool(selector and (re.fullmatch(r"#?\d+", selector) or "://" in selector))
    if ctx.branch_changed and not fixed:
        return _unresolved("gh pr merge")  # a branch switch earlier on the line
    explicit = bool(repo or "GH_REPO" in ctx.env or (selector and "://" in selector))
    if not ctx.lookup_allowed or not (ctx.known_dir or explicit):
        return _unresolved("gh pr merge")
    query = ["pr", "view", *(["-R", repo] if repo else [])]
    query += ["--json", "baseRefName", "--jq", ".baseRefName"]
    query += ["--", selector] if selector else []
    return _base_reason("gh pr merge", _gh_output(cwd, query, ctx.env), protected)


def _create(head, parsed, ctx, cwd, protected, lit) -> str | None:
    repo, unreadable = _repo(head, parsed, lit)
    base = parsed.one("base")
    if unreadable or _key_flag_confusion(parsed) or (base is not None and not lit(base)):
        return UNREADABLE
    if base is not None:
        return _base_reason("gh pr create", base, protected)
    # No --base: gh opens the pull request against the default branch.
    return _base_reason("gh pr create", _default_branch(ctx, cwd, repo), protected)


# ---------------------------------------------------------------------------
# gh api
# ---------------------------------------------------------------------------


def _method(parsed: _Parsed) -> str:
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


def _fields(parsed: _Parsed) -> list[tuple[str, str]]:
    raw = parsed.values.get("raw-field", []) + parsed.values.get("field", [])
    return [(k, v) for k, _, v in (f.partition("=") for f in raw)]


def _field_value(parsed, keys, lit) -> tuple[str | None, bool]:
    """The one value of fields *keys*; unreadable on ``--input``, ``@file``,
    a non-literal value, or two different values."""
    if parsed.values.get("input"):
        return None, True
    values = [v for k, v in _fields(parsed) if k in keys]
    if any(v.startswith("@") or not lit(v) for v in values) or len(set(values)) > 1:
        return None, True
    return (values[0] if values else None), False


#: ``repos/<o>/<r>/<resource>`` resources that can merge, retarget or write a
#: branch. A literal resource outside this set is never gated.
_RESOURCE_NAME_RE = re.compile(r"^[a-z][a-z_-]*$")
_GATED_RESOURCES = frozenset({
    "pulls", "merges", "merge-upstream", "git", "branches", "contents", "graphql",
})


def _api(head, parsed, ctx, cwd, protected, lit) -> str | None:
    if _key_flag_confusion(parsed):
        return UNREADABLE
    if not all(lit(m) for m in parsed.values.get("method", [])):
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
    if parts[0] != "repos":
        return None
    # A non-literal owner may hold "owner/repo", moving the resource one
    # segment left: judge every place the resource could be.
    positions = [2, 3] if not lit(parts[1]) else [3]
    candidates = [p for p in positions if p < len(parts)]
    if not candidates:
        return None if all(lit(p) for p in parts) else UNREADABLE
    gated = [p for p in candidates if lit(parts[p]) and parts[p] in _GATED_RESOURCES]
    if gated:
        literal_repo = all(lit(p) for p in parts[1:3]) and gated[0] == 3
        return _repo_route(parts[gated[0]:], parts[1:3] if literal_repo else None,
                           raw, head, parsed, ctx, cwd, protected, lit)
    if any(lit(parts[p]) and _RESOURCE_NAME_RE.match(parts[p]) for p in candidates):
        return None  # a literal, ungated resource: issues, statuses, labels, …
    return UNREADABLE


def _repo_route(tail, repo, raw, head, parsed, ctx, cwd, protected, lit) -> str | None:
    """One gated resource; *repo* is the literal ``[owner, repo]`` or None."""
    resource, rest = tail[0], tail[1:]
    if resource == "pulls":
        if not rest:
            base, unreadable = _field_value(parsed, ("base", "base[]"), lit)
            if unreadable or base is None:
                return UNREADABLE
            return _base_reason("gh api …/pulls base=", base, protected)
        if len(rest) == 1:
            if not lit(rest[0]):
                return UNREADABLE  # a non-literal number may hide "/merge"
            base, unreadable = _field_value(parsed, ("base", "base[]"), lit)
            if unreadable:
                return UNREADABLE
            return None if base is None else _base_reason("gh api …/pulls base=", base, protected)
        if not all(lit(p) for p in rest[1:]):
            return UNREADABLE
        if rest[1:] != ["merge"]:
            return None  # comments, reviews, requested_reviewers: not a merge
        if repo is None or not lit(rest[0]):
            return _unresolved("gh api …/merge")
        # A full URL keeps its host, so the lookup asks the same server.
        original = re.split(r"[?#]", raw, maxsplit=1)[0].rstrip("/")
        target = original if "://" in original else "/".join(["repos", *repo, *tail])
        return _api_merge(target, head, parsed, ctx, cwd, protected, lit)
    if not all(lit(p) for p in rest):
        return UNREADABLE
    if resource == "merges":
        return "gh api …/merges merges one branch into another without a pull request"
    if resource == "merge-upstream":
        branch, unreadable = _field_value(parsed, ("branch",), lit)
        if unreadable or branch is None:
            return UNREADABLE
        return _branch_reason(branch, protected)
    if resource == "git":
        return _api_ref(rest[1:], parsed, protected, lit) if rest[:1] == ["refs"] else None
    if resource == "branches":
        names = {"/".join(rest[:k]) for k in range(1, len(rest) + 1)}
        hit = sorted(names & set(protected))
        return _branch_reason(hit[0], protected) if hit else None
    if resource == "contents":
        return _api_contents(repo, head, parsed, ctx, cwd, protected, lit)
    return UNREADABLE  # graphql under a repository: not a real route, ask


def _branch_reason(branch: str, protected: tuple[str, ...]) -> str | None:
    if branch in protected:
        return f"gh api writes to protected branch {branch!r}"
    return None


def _api_contents(repo, head, parsed, ctx, cwd, protected, lit) -> str | None:
    """A file write commits to ``branch``, or to the default branch without one."""
    branch, unreadable = _field_value(parsed, ("branch",), lit)
    if unreadable:
        return UNREADABLE
    if branch is not None:
        return _branch_reason(branch, protected)
    hosts = head.values.get("hostname", []) + parsed.values.get("hostname", [])
    if repo is None or len(set(hosts)) > 1 or any(not lit(h) or not _HOST_RE.match(h) for h in hosts):
        return UNREADABLE
    placeholders = any(_GH_PLACEHOLDER_RE.search(p) for p in repo)
    if placeholders and hosts:
        return UNREADABLE
    spec = None if placeholders else "/".join([*hosts[-1:], *repo])
    default = _default_branch(ctx, cwd, spec)
    if default is None:
        return _unresolved("gh api …/contents")
    return _branch_reason(default, protected)


def _default_branch(ctx: _Context, cwd: Path, repo: str | None) -> str | None:
    """The repository's default branch with one gh call; None when unknowable."""
    if not ctx.lookup_allowed or not (ctx.known_dir or repo or "GH_REPO" in ctx.env):
        return None
    query = ["repo", "view", *([repo] if repo else [])]
    query += ["--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"]
    return _gh_output(cwd, query, ctx.env)


def _api_ref(rest, parsed, protected, lit) -> str | None:
    """Writes to ``git/refs`` (create) or ``git/refs/heads/<branch>``."""
    if not rest:
        ref, unreadable = _field_value(parsed, ("ref",), lit)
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
    return _branch_reason(branch, protected)


def _graphql(parsed, lit) -> str | None:
    if parsed.values.get("input") or any(v.startswith("@") for _, v in _fields(parsed)):
        return UNREADABLE  # the query comes from a file the guard cannot see
    values = [v for _, v in _fields(parsed)]
    if not all(lit(v) for v in values):
        return UNREADABLE
    if any(m in v for v in values for m in _MUTATIONS):
        return _GRAPHQL_MUTATION
    return None


def _api_merge(endpoint, head, parsed, ctx, cwd, protected, lit) -> str | None:
    hosts = head.values.get("hostname", []) + parsed.values.get("hostname", [])
    if len(set(hosts)) > 1 or any(not lit(h) or not _HOST_RE.match(h) for h in hosts):
        return UNREADABLE
    placeholders = bool(_GH_PLACEHOLDER_RE.search(endpoint))
    if not ctx.lookup_allowed or (placeholders and not (ctx.known_dir or "GH_REPO" in ctx.env)):
        return _unresolved("gh api …/merge")
    pull = re.sub(r"/merge$", "", endpoint)
    query = ["api", pull, *(["--hostname", hosts[-1]] if hosts else []), "--jq", ".base.ref"]
    return _base_reason("gh api …/merge", _gh_output(cwd, query, ctx.env), protected)
