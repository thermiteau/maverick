"""Pull requests into protected branches — the ``gh`` half of the scope guard.

Merging into a protected branch is gated like pushing to it (#187). It
reports *why* a command needs consent (a reason string, or ``None``);
:mod:`.scope_guard` turns that into an ASK, and ``resolve()`` into a DENY in
autonomous mode.

**Threat model: accidents, not attacks.** The rule stops an agent from
merging, opening or retargeting a pull request into a protected branch by
mistake. It does not see a command assembled to avoid it. These are the
documented limits, the same list as in ``mav-scope-boundaries``:

- a value hidden in a shell variable inside an API path;
- the command word held in a variable (``$G pr merge``);
- split quoting (``g"h" pr merge``) on a line the tokenizer cannot read;
- a ``gh`` alias or extension (``gh mymerge 1``);
- a merge run from a script or interpreter.

Where an honest command is ambiguous (``gh pr merge "$PR"``, a non-literal
base, a GraphQL query built from a variable) it asks.

The command line is first read as bash reads it (:mod:`.pr_guard_shell`:
continuations joined, heredoc bodies removed). Then:

1. **Structured.** Each simple command whose command word is ``gh`` (or
   Maverick's ``maverick gh-app gh`` wrapper), after any shell keyword or
   wrapper (``if``, ``!``, ``timeout 5``, ``xargs``), is judged. A pull
   request's base is resolved with one ``gh`` call (:func:`_gh_output`).
2. **Substitutions.** The command inside each double-quoted ``$( … )`` or
   backticks is judged the same way, recursively.
3. **Context.** Earlier commands on the same line that could change which
   pull request the lookup sees (environment, ``source``, gh state, a
   directory or branch change) mean no lookup: ask.
4. **Fallback.** A line the tokenizer cannot read asks only if it runs
   ``gh pr merge``, ``create``, ``edit`` or ``gh api`` in command position.

``gh api`` writes are judged in :mod:`.pr_guard_api`.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from maverick.runtime_hooks.pr_guard_api import (
    API_BOOLS,
    API_VALUES,
    GH_PLACEHOLDER_RE,
    HOST_RE,
    UNREADABLE,
    Parsed,
    api_reason,
    base_reason,
    flags,
    key_flag_confusion,
    parse,
    unresolved,
)
from maverick.runtime_hooks.pr_guard_shell import executable_text, prepare, substitutions

__all__ = ["UNREADABLE", "command_reason"]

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
        self.live = _live_specials(GH_PLACEHOLDER_RE.sub("", command))

    def __call__(self, word: str) -> bool:
        word = GH_PLACEHOLDER_RE.sub("", word)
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
# Context: inline environment, working directory, earlier commands
# ---------------------------------------------------------------------------

_ASSIGNMENT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_REPO_RE = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9.-]*/)?[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+$")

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
    #: An earlier git or gh command: it may have changed the current branch.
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
            elif name == "GH_HOST" and HOST_RE.match(value):
                env[name] = value
            elif _sensitive(name):
                lookup_allowed = False
        elif _CHDIR_FLAG_RE.match(word):
            # env -C dir / env --chdir=dir / sudo -D dir: like a `cd`.
            known_dir = False
    return _Context(env, lookup_allowed, known_dir, taint.branch)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

_UNREAD_GH = (
    "a gh command that may open, retarget or merge a pull request runs where "
    "the guard cannot read it, so it is treated as targeting a protected branch"
)
_UNPARSEABLE = (
    "cannot parse this command, and it runs gh pr merge, create, edit or api, "
    "so it is treated as opening, retargeting or merging a pull request into "
    "a protected branch"
)

#: For lines the tokenizer cannot read: gh in command position (after a
#: separator, a substitution, or a known wrapper or keyword) running a verb
#: that can merge, open or retarget a pull request.
_FALLBACK_RE = re.compile(
    r"(?:^|[;&|(\n`]|\$\()\s*"
    r"(?:(?:[A-Za-z_]\w*=\S*|timeout(?:\s+-\S+)*\s+\S+|env|sudo|nice|xargs|if|then|do|"
    r"!|time|nohup|command|exec|(?:uv\s+run\s+)?(?:\S*/)?maverick\s+gh-app)\s+(?:-\S+\s+)*)*"
    r"(?:\S*/)?gh(?:\s+--)?(?:\s+-\S+(?:\s+[^\s-]\S*)?)*?\s+(?:pr\s+(?:merge|create|edit)|api)\b"
)

#: Shell keywords, and wrappers that run the rest of their words as a
#: command (with the options that take a value). They are peeled off so
#: ``timeout 5 gh pr merge 5`` is judged as ``gh pr merge 5``.
_KEYWORDS = frozenset({"if", "then", "do", "else", "elif", "while", "until", "!", "{"})
_WRAPPERS: dict[str, tuple[str, ...]] = {
    "timeout": ("-s", "--signal", "-k", "--kill-after"),
    "nice": ("-n", "--adjustment"),
    "xargs": ("-n", "-I", "-L", "-P", "-d", "-s", "-E", "-a", "--max-args", "--replace",
              "--max-lines", "--max-procs", "--delimiter", "--arg-file", "--eof"),
    "stdbuf": ("-i", "-o", "-e", "--input", "--output", "--error"),
    "watch": ("-n", "--interval"),
    "exec": ("-a",),
}
#: Stands for the arguments ``xargs`` appends: unknown, and never literal.
_XARGS_INPUT = "\\xargs-input"
_GATED_PATHS = (["pr", "merge"], ["pr", "create"], ["pr", "edit"])
_MAX_DEPTH = 3

Tokenize = Callable[[str], "list[list[str]] | None"]
Strip = Callable[[list[str]], list[str]]


def command_reason(
    command: str,
    tokenize: Tokenize,
    strip: Strip,
    cwd: Path,
    protected: tuple[str, ...],
    moves_dir: bool = False,
) -> str | None:
    """Why *command* needs consent for a pull request, or ``None``.

    *tokenize* splits a command into the words of each simple command (nested
    ``bash -c`` scripts included), or returns ``None`` when it cannot.
    *strip* drops env assignments and transparent wrappers. Never raises: an
    internal error is itself a reason to ask.
    """
    try:
        return _judge_text(command, tokenize, strip, cwd, protected, moves_dir, 0)
    except Exception:
        return UNREADABLE


def _judge_text(
    command: str, tokenize: Tokenize, strip: Strip, cwd: Path,
    protected: tuple[str, ...], moves_dir: bool, depth: int,
) -> str | None:
    """Judge *command*, and each command substitution inside it, the same way."""
    text = prepare(command)
    segments = tokenize(text)
    if segments is None:
        return _UNPARSEABLE if _FALLBACK_RE.search(executable_text(text)) else None
    for inner in substitutions(text):
        if depth >= _MAX_DEPTH:
            if _FALLBACK_RE.search(executable_text(inner)):
                return _UNREAD_GH
            continue
        why = _judge_text(inner, tokenize, strip, cwd, protected, moves_dir, depth + 1)
        if why:
            return why
    return _judge(text, segments, strip, cwd, protected, moves_dir)


def _peel(words: list[str], strip: Strip) -> tuple[list[str], bool]:
    """*words* without leading keywords and wrappers; True if xargs feeds them."""
    from_xargs = False
    while words:
        name = Path(words[0]).name
        if words[0] in _KEYWORDS:
            words = words[1:]
        elif name in _WRAPPERS:
            takes_value = _WRAPPERS[name]
            words = words[1:]
            while words and words[0].startswith("-") and words[0] != "-":
                flag = words.pop(0)
                if flag in takes_value and words:
                    words.pop(0)
            if name == "timeout" and words:
                words = words[1:]  # the duration
            from_xargs = from_xargs or name == "xargs"
            words = strip(words)
        else:
            break
    return words, from_xargs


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


def _judge(
    command: str, segments: list[list[str]], strip: Strip, cwd: Path,
    protected: tuple[str, ...], moves_dir: bool,
) -> str | None:
    lit = _Literal(command)
    taint = _Taint()
    for words in segments:
        peeled, from_xargs = _peel(strip(words), strip)
        call = _gh_call(peeled)
        offset = len(words) - len(peeled)
        if call is not None:
            args = call[0] + ([_XARGS_INPUT] if from_xargs else [])
            ctx = _context(words[:offset], not moves_dir, taint)
            why = _reason(args, ctx, cwd, protected, lit)
            if why:
                return why
        gh_word = offset + call[1] if call is not None else -1
        for i, word in enumerate(words):
            # A gh the peeling did not reach (an unknown wrapper): ask only
            # if it runs a verb that can merge, open or retarget.
            if i != gh_word and Path(word).name == "gh":
                path = _command_path(words[i + 1:])[1]
                if path[:2] in _GATED_PATHS or path[:1] == ["api"]:
                    return _UNREAD_GH
        taint.update(words, peeled)
    return None


# ---------------------------------------------------------------------------
# One gh invocation
# ---------------------------------------------------------------------------

_PATH_WORD_RE = re.compile(r"^[a-z][a-z0-9-]*$")

#: Flags gh accepts before ``pr``/``api`` or between ``pr`` and its verb.
_GLOBAL_VALUES = flags("-R/--repo", "--hostname")
_GLOBAL_BOOLS = flags("-h/--help")
_MERGE_VALUES = flags(
    "-R/--repo", "-b/--body", "-F/--body-file", "-t/--subject",
    "-A/--author-email", "--match-head-commit",
)
_MERGE_BOOLS = flags(
    "--admin", "--auto", "-d/--delete-branch", "--disable-auto", "-m/--merge",
    "-r/--rebase", "-s/--squash", "-h/--help",
)
_CREATE_VALUES = flags(
    "-R/--repo", "-B/--base", "-H/--head", "-t/--title", "-b/--body",
    "-F/--body-file", "-a/--assignee", "-l/--label", "-m/--milestone",
    "-p/--project", "-r/--reviewer", "-T/--template", "--recover",
)
_CREATE_BOOLS = flags(
    "-d/--draft", "--dry-run", "-e/--editor", "-f/--fill", "--fill-first",
    "--fill-verbose", "--no-maintainer-edit", "-w/--web", "-h/--help",
)
_EDIT_VALUES = flags(
    "-R/--repo", "-B/--base", "-t/--title", "-b/--body", "-F/--body-file",
    "--add-assignee", "--remove-assignee", "--add-label", "--remove-label",
    "--add-project", "--remove-project", "--add-reviewer", "--remove-reviewer",
    "-m/--milestone",
)
_EDIT_BOOLS = flags("--remove-milestone", "-h/--help")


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
            if parse([arg], _GLOBAL_VALUES, _GLOBAL_BOOLS).confused and i + 1 < len(args):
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


def _reason(
    args: list[str], ctx: _Context, cwd: Path, protected: tuple[str, ...], lit: _Literal,
) -> str | None:
    head_args, path, rest = _command_path(args)
    head = parse(head_args, _GLOBAL_VALUES, _GLOBAL_BOOLS)
    if not all(lit(w) for w in path):
        return UNREADABLE
    if path and not _PATH_WORD_RE.match(path[0]):
        return UNREADABLE
    if path[:1] == ["pr"] and len(path) > 1 and not _PATH_WORD_RE.match(path[1]):
        return UNREADABLE
    mentions_pr = any(a in ("merge", "create", "edit") or "pulls/" in a or a == "graphql" for a in args)
    if head.unknown or key_flag_confusion(head):
        return UNREADABLE if mentions_pr else None
    if any(not lit(v) for vals in head.values.values() for v in vals) and mentions_pr:
        return UNREADABLE

    if path == ["pr", "merge"]:
        return _merge(head, parse(rest, _MERGE_VALUES, _MERGE_BOOLS), ctx, cwd, protected, lit)
    if path == ["pr", "create"]:
        return _create(head, parse(rest, _CREATE_VALUES, _CREATE_BOOLS), ctx, cwd, protected, lit)
    if path == ["pr", "edit"]:
        parsed = parse(rest, _EDIT_VALUES, _EDIT_BOOLS)
        base = parsed.one("base")
        if key_flag_confusion(parsed) or (base is not None and not lit(base)):
            return UNREADABLE
        return None if base is None else base_reason("gh pr edit --base", base, protected)
    if path == ["api"]:
        return api_reason(
            head, parse(rest, API_VALUES, API_BOOLS), ctx, protected, lit,
            lambda query: _gh_output(cwd, query, ctx.env),
        )
    return None


def _repo(head: Parsed, parsed: Parsed, lit: _Literal) -> tuple[str | None, bool]:
    """The ``--repo`` given anywhere, and whether it was unreadable.

    It is passed to the guard's own lookup, so it must look like
    ``[HOST/]OWNER/REPO``.
    """
    values = head.values.get("repo", []) + parsed.values.get("repo", [])
    if len(set(values)) > 1 or not all(lit(v) and _REPO_RE.match(v) for v in values):
        return None, True
    return (values[-1] if values else None), False


def _merge(
    head: Parsed, parsed: Parsed, ctx: _Context, cwd: Path,
    protected: tuple[str, ...], lit: _Literal,
) -> str | None:
    if "disable-auto" in parsed.booleans:
        return None
    repo, unreadable = _repo(head, parsed, lit)
    # An unknown flag may have swallowed the selector: ask.
    if unreadable or parsed.unknown or key_flag_confusion(parsed) or len(parsed.positionals) > 1:
        return UNREADABLE
    selector = parsed.positionals[0] if parsed.positionals else None
    if selector is not None and not lit(selector):
        return unresolved("gh pr merge")
    fixed = bool(selector and (re.fullmatch(r"#?\d+", selector) or "://" in selector))
    if ctx.branch_changed and not fixed:
        return unresolved("gh pr merge")  # an earlier git or gh command on the line
    explicit = bool(repo or "GH_REPO" in ctx.env or (selector and "://" in selector))
    if not ctx.lookup_allowed or not (ctx.known_dir or explicit):
        return unresolved("gh pr merge")
    query = ["pr", "view", *(["-R", repo] if repo else [])]
    query += ["--json", "baseRefName", "--jq", ".baseRefName"]
    query += ["--", selector] if selector else []
    return base_reason("gh pr merge", _gh_output(cwd, query, ctx.env), protected)


def _create(
    head: Parsed, parsed: Parsed, ctx: _Context, cwd: Path,
    protected: tuple[str, ...], lit: _Literal,
) -> str | None:
    repo, unreadable = _repo(head, parsed, lit)
    base = parsed.one("base")
    if unreadable or key_flag_confusion(parsed) or (base is not None and not lit(base)):
        return UNREADABLE
    if base is not None:
        return base_reason("gh pr create", base, protected)
    # No --base: gh opens the pull request against the default branch.
    if not ctx.lookup_allowed or not (ctx.known_dir or repo or "GH_REPO" in ctx.env):
        return unresolved("gh pr create")
    query = ["repo", "view", "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"]
    query += ["--", repo] if repo else []
    return base_reason("gh pr create", _gh_output(cwd, query, ctx.env), protected)
