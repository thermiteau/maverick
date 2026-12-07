"""Pre-tool-use scope guard — mechanical enforcement of mav-scope-boundaries.

Evaluates one runtime-neutral :class:`~.adapters.ToolCall` against the four
scope-boundary hard limits:

1. **Destructive git operations** — force pushes, hard resets, forced
   branch deletion, remote branch deletion, tree-wide discards, history
   rewriting, commits/pushes on protected branches, and pull requests
   opened into or merged into a protected branch (``gh pr create``,
   ``gh pr merge``, ``gh api …/pulls/<n>/merge``).
2. **Infrastructure changes** — edits to CI/CD workflow definitions,
   Dockerfiles, IaC templates, and orchestration manifests.
3. **Production systems** — commands or fetches matching per-project
   production patterns. Never allowed, in any mode.
4. **Session-auth integrity** — direct writes to
   ``.maverick/session-auth.json`` (only ``maverick coord authorize`` may
   write it, after verifying issue-level authorization).

Decision model (open design decision #1 in the modernization plan):

- **Interactive sessions**: rule hits emit ``permissionDecision: ask`` so
  the user grants or refuses in the moment — that *is* the "session
  consent" the policy requires.
- **Autonomous mode**: rule hits are denied. A tool call is autonomous
  when ``MAVERICK_AUTONOMOUS=1`` is set (workers, headless runs) or when it
  comes from a subagent (the runtime reports an agent id). Holding a
  coordination claim does *not* make a session autonomous: the coordinator
  session a user is typing into holds the epic and story claims, and a user
  there can consent (#167).
- **Production patterns** deny in every mode — the policy has no consent
  carve-out for production.
- Infrastructure edits are allowed in autonomous mode only when
  ``.maverick/session-auth.json`` records the ``infra`` scope, which
  ``maverick coord authorize`` writes after verifying the authorization on
  the GitHub issue itself, and only in a checkout of the repository and
  issue it records (:mod:`.session_grant`, #204).
- A subagent whose Maverick agent config declares ``writable_paths`` is
  denied any write outside them (:mod:`.agent_writes`, #206).

Shell commands are tokenized with :mod:`shlex`, so only real write
targets count: redirect targets (``2>/dev/null`` and ``2>&1`` are not
writes), the files ``tee``/``sed -i``/``rm``/``truncate``/``touch`` act on,
the destination of ``cp``/``install``/``ln``, and every path ``mv``/``git
mv``/``git rm`` touch. Quoted prose — a ``grep`` pattern, a ``--body`` — is
never a write target. ``git checkout <ref> -- <path>`` and ``git restore
--source <ref> <path>`` write the paths they name. Unparseable commands
fall back to the coarse substring check.

The git rules read the command as bash does (:mod:`.shell_shape`, shared
with the ``gh`` rule in :mod:`.pr_guard`): continuations joined, heredoc
bodies dropped, keywords and wrappers (``if``, ``!``, ``timeout 5``,
``xargs``) peeled, and each command substitution judged like a top-level
command. A commit or push is judged in the directory git runs in, following
``cd``, ``pushd`` and ``git -C`` literally; when that directory cannot be
known, the branch is treated as protected (#195). Like the ``gh`` rule, they
guard against accidents, not a command assembled to avoid them.

Engineering contract: pure stdlib, deterministic, and it must never crash
the session — any internal error fails open (allow) with a warning on
stderr (see ``runtime_hooks.cli``). Blocking is reserved for confident rule
hits.

Escape hatch: ``MAVERICK_GUARD_DISABLE=1`` disables the guard entirely.
Documented as unsafe for autonomous/CI use.
"""

from __future__ import annotations

import fnmatch
import json
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from maverick.runtime_hooks import agent_writes, pr_guard, session_grant, shell_shape
from maverick.runtime_hooks.adapters import ToolCall
from maverick.runtime_hooks.shell_shape import command_name

# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------

ALLOW = "allow"
ASK = "ask"
DENY = "deny"


@dataclass
class Verdict:
    decision: str
    reason: str = ""
    # True when the rule must deny even in interactive sessions (production).
    always_deny: bool = False
    #: The infrastructure paths written, relative to the call's cwd, when
    #: they are known; a recorded grant must cover the checkout of each (#204).
    paths: tuple[str, ...] = ()


_ALLOW = Verdict(ALLOW)

ESCALATION = (
    "This action is restricted by mav-scope-boundaries. If it is genuinely "
    "required, ask the user for consent in this session, or record issue-level "
    "authorization with `maverick coord authorize <repo> <issue> <scope>`."
)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_PROTECTED_BRANCHES = ("main", "master", "stable")

#: Builtin production markers — matched as substrings of Bash commands and
#: WebFetch URLs. Deliberately conservative; per-project patterns come from
#: .maverick/config.json -> scope_guards.production_patterns.
BUILTIN_PRODUCTION_PATTERNS = (
    "AWS_PROFILE=prod",
    "AWS_PROFILE=production",
    "--profile prod ",
    "--profile=prod ",
    "--profile production",
    "--profile=production",
)

#: Infra-file detection: path predicates over the edited/written path.
_INFRA_SEGMENT_RE = re.compile(
    r"(^|/)(\.github/workflows|k8s|kubernetes|helm|\.circleci)(/|$)"
)
_INFRA_FILENAME_RE = re.compile(
    r"(^|/)("
    r"Dockerfile[^/]*|docker-compose[^/]*|Jenkinsfile|"
    r"\.gitlab-ci\.ya?ml|azure-pipelines\.ya?ml|bitbucket-pipelines\.ya?ml|"
    r"serverless\.ya?ml|[^/]+\.tf|[^/]+\.tfvars|[^/]+\.template\.json"
    r")$"
)

#: What the infra rule covers, quoted in its denial so a coordinator does
#: not over-generalise the guard to files it never matches (#167).
INFRA_COVERAGE = (
    "The guard matches only CI definitions (.github/workflows/, .circleci/, "
    ".gitlab-ci.yml, azure-pipelines.yml, bitbucket-pipelines.yml, "
    "Jenkinsfile), Dockerfile*, docker-compose*, k8s/, kubernetes/, helm/, "
    "*.tf, *.tfvars, *.template.json and serverless.yml; other files (CDK "
    "code, Makefiles, scripts) are not restricted."
)

SESSION_AUTH_REL = ".maverick/session-auth.json"

#: Bash substrings that indicate the command writes to a file it mentions.
#: Only used as the fallback when a command cannot be tokenized.
_WRITE_MARKERS = (">", ">>", "tee ", "cp ", "mv ", "sed -i", "rm ", "truncate ")

#: Redirect targets that are never files on disk.
_NULL_TARGETS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"})

#: Commands that only read the files they are given. A command naming the
#: session-auth file that is not one of these is treated as a write.
_READ_ONLY_COMMANDS = frozenset(
    {"cat", "head", "tail", "less", "more", "jq", "grep", "rg", "ls", "stat",
     "wc", "diff", "file", "test", "[", "echo", "printf"}
)


def _project_config_path(cwd: Path) -> Path:
    """The ``.maverick/config.json`` that governs *cwd*.

    Walks up from *cwd* to the repository root — the first directory holding
    a ``.git`` entry, which in a linked worktree is the worktree's own root
    (its ``.git`` is a file) — and takes the nearest config on the way, so a
    session or subagent started in a subfolder still reads the project's
    protected branches (dnh#1787). Outside any repository only *cwd* itself
    is consulted, so the user's ``~/.maverick/config.json`` is never taken
    for a project's.
    """
    own = cwd / ".maverick" / "config.json"
    try:
        walked: list[Path] = []
        for directory in (cwd.resolve(), *cwd.resolve().parents):
            walked.append(directory)
            if (directory / ".git").exists():
                break
        else:
            return own  # not inside a repository
        for directory in walked:
            candidate = directory / ".maverick" / "config.json"
            if candidate.is_file():
                return candidate
    except (OSError, RuntimeError, ValueError):
        pass  # e.g. a symlink loop (RuntimeError before Python 3.13): cwd only
    return own


def _load_project_guards(cwd: Path) -> dict:
    """Read scope_guards from the project's config, tolerating anything."""
    try:
        raw = json.loads(_project_config_path(cwd).read_text())
        guards = raw.get("scope_guards", {})
        return guards if isinstance(guards, dict) else {}
    except (OSError, json.JSONDecodeError, AttributeError):
        return {}


# ---------------------------------------------------------------------------
# Mode detection
# ---------------------------------------------------------------------------


def is_autonomous(env: dict[str, str], call: ToolCall | None = None) -> bool:
    """Autonomous = explicit env flag, or the call comes from a subagent.

    Claim ownership is deliberately not a signal: the interactive
    coordinator session holds claims too, and a user there can consent
    (#167). Workers and headless runs set ``MAVERICK_AUTONOMOUS=1``.
    """
    if env.get("MAVERICK_AUTONOMOUS") == "1":
        return True
    return bool(call is not None and call.subagent)


# ---------------------------------------------------------------------------
# Bash command analysis
# ---------------------------------------------------------------------------


def _split_subcommands(command: str) -> list[str]:
    """Split a compound shell command into rough sub-commands (fallback only)."""
    return [p.strip() for p in re.split(r"&&|\|\||;|\||\n", command) if p.strip()]


_PUNCT = "();<>|&\n"


def _shell_tokens(command: str) -> list[str] | None:
    """Tokenize *command* with shell quoting; ``None`` if it cannot be parsed.

    Operators come back as their own tokens (``&&``, ``;``, ``>``, ``2>&1``
    becomes ``2``, ``>&``, ``1``) and quoted text stays one token, so a
    ``>`` or a path inside a quoted argument is never mistaken for a write.
    Newlines are operators too (but survive inside quotes).
    """
    tokens = _cached_tokens(command)
    return None if tokens is None else list(tokens)


@lru_cache(maxsize=16)
def _cached_tokens(command: str) -> tuple[str, ...] | None:
    """The tokenizer itself; the git, gh and write rules all read the same text."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=_PUNCT)
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        return tuple(lexer)
    except ValueError:
        return None


def _is_operator(token: str) -> bool:
    return bool(token) and all(c in _PUNCT for c in token)


@dataclass
class _Segment:
    """One simple command: its words, and the files it redirects output to."""

    words: list[str]
    redirect_targets: list[str]
    #: The innermost subshell enclosing it (0: none), one id per ``(``
    #: opened: a ``cd`` inside ``( … )`` does not outlast the parenthesis.
    scope: int = 0
    #: Each subshell's enclosing one, shared by all segments of one parse.
    parents: dict[int, int] = field(default_factory=dict)
    #: The control operators either side (``&&``, ``||``, ``;``, ``|``,
    #: ``&``; a bare newline counts as ``;``, ``&&`` + newline as ``&&``).
    before: str = ";"
    after: str | None = None
    #: Part of an and-or list run in the background (``a && b &``).
    background: bool = False


def _segments(tokens: list[str]) -> list[_Segment]:
    """Split shell tokens into simple commands, peeling off redirections."""
    segments: list[_Segment] = []
    words: list[str] = []
    targets: list[str] = []
    open_parens: list[int] = []
    parents: dict[int, int] = {}
    opened = 0
    scope = 0
    before = ";"
    i = 0

    def start() -> None:
        nonlocal scope
        if not words and not targets:
            scope = open_parens[-1] if open_parens else 0

    while i < len(tokens):
        tok = tokens[i]
        if not _is_operator(tok):
            start()
            words.append(tok)
            i += 1
            continue
        for ch in tok:
            if ch == "(":
                opened += 1
                parents[opened] = open_parens[-1] if open_parens else 0
                open_parens.append(opened)
            elif ch == ")" and open_parens:
                open_parens.pop()
        op = tok.lstrip(";|()\n")
        if op.startswith("<"):
            i += 2  # input redirect / heredoc: skip its operand
            continue
        if ">" in op:
            start()
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            # N>&M and N>&- duplicate or close a descriptor: not a write.
            if not (op == ">&" and re.fullmatch(r"\d+-?|-", nxt)):
                if nxt and nxt not in _NULL_TARGETS and not _is_operator(nxt):
                    targets.append(nxt)
            if words and re.fullmatch(r"\d+", words[-1]) and op == tok:
                words.pop()  # the "2" of "2>file" is a descriptor, not an argument
            i += 2
            continue
        # A separator (&&, ||, ;, |, &, parentheses, newline).
        sep = tok.replace("(", "").replace(")", "")
        sep = sep.replace("\n", "") or (";" if "\n" in sep else "")
        if words or targets:
            segments.append(_Segment(words, targets, scope, parents, before))
        if sep:
            if segments and segments[-1].after is None:
                segments[-1].after = sep
            before = sep
        words, targets = [], []
        i += 1
    if words or targets:
        segments.append(_Segment(words, targets, scope, parents, before))
    _mark_background(segments)
    return segments


_AND_OR = frozenset({"&&", "||", "|", "|&"})


def _mark_background(segments: list[_Segment]) -> None:
    """Flag every segment of an and-or list that ends in ``&``."""
    start = 0
    for i, seg in enumerate(segments):
        if (seg.after or ";") in _AND_OR:
            continue
        if seg.after == "&":
            for member in segments[start:i + 1]:
                member.background = True
        start = i + 1


def _strip_prefix(words: list[str]) -> list[str]:
    """Drop env assignments and transparent wrappers (``sudo``, ``env``).

    Wrapper options are dropped too (``env -i``, ``env -u NAME``,
    ``sudo -u user``), so the wrapped command is what gets judged.
    """
    words = list(words)
    while words:
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
        elif command_name(words[0]) in ("sudo", "env", "command", "nohup", "time"):
            takes_value = _WRAPPER_VALUE_FLAGS.get(command_name(words[0]), ())
            words = words[1:]
            while words and words[0].startswith("-"):
                flag = words.pop(0)
                if flag == "--":
                    break
                if flag in takes_value and words:
                    words.pop(0)
        else:
            break
    return words


_WRAPPER_VALUE_FLAGS: dict[str, tuple[str, ...]] = {
    "env": ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"),
    "sudo": ("-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U"),
}


def _positionals(args: list[str], takes_value: tuple[str, ...] = ()) -> list[str]:
    """Non-flag arguments; ``takes_value`` flags consume the next argument."""
    out: list[str] = []
    skip = False
    end_of_flags = False
    for arg in args:
        if skip:
            skip = False
            continue
        if end_of_flags or not arg.startswith("-") or arg == "-":
            out.append(arg)
        elif arg == "--":
            end_of_flags = True
        elif arg in takes_value:
            skip = True
    return out


def _option_value(args: list[str], short: str, long: str) -> list[str]:
    """Values of ``-t X`` / ``--long=X`` / ``--long X`` style options."""
    values = []
    for i, arg in enumerate(args):
        if arg in (short, long) and i + 1 < len(args):
            values.append(args[i + 1])
        elif arg.startswith(long + "="):
            values.append(arg.split("=", 1)[1])
    return values


def _unwrapped(words: list[str]) -> tuple[list[str], bool, bool]:
    """The words of the command a segment runs, past assignments, keywords
    and wrappers (``if``, ``sudo``, ``timeout 5``). Every rule reads a
    segment through this, so a wrapper peeled for one is peeled for all.

    Also whether ``xargs`` feeds it (it appends arguments argv cannot show)
    and whether ``watch`` runs it (through ``sh -c``, so one quoted word can
    be a whole script); callers treat both as opaque.
    """
    peeled, from_xargs = shell_shape.peel(_strip_prefix(words), _strip_prefix)
    prefix = words[: len(words) - len(peeled)]
    return peeled, from_xargs, any(command_name(w) == "watch" for w in prefix)


def _command_write_targets(words: list[str]) -> list[str]:
    """Files a simple command writes to, judged from its argv alone.

    Past any keyword or wrapper (``if``, ``timeout 5``), as the git rules see it.
    """
    words = _unwrapped(words)[0]
    if not words:
        return []
    cmd, args = command_name(words[0]), words[1:]
    if cmd == "tee":
        return _positionals(args)
    if cmd in ("rm", "rmdir", "unlink", "touch"):
        return _positionals(args)
    if cmd == "truncate":
        return _positionals(args, takes_value=("-s", "-r"))
    if cmd == "mv":
        return _positionals(args, takes_value=("-t", "-S")) + _option_value(
            args, "-t", "--target-directory"
        )
    if cmd in ("cp", "install", "ln"):
        pos = _positionals(args, takes_value=("-t", "-S", "-m", "-o", "-g"))
        explicit = _option_value(args, "-t", "--target-directory")
        return explicit or pos[-1:]
    if cmd == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if cmd in ("perl", "ruby") and any(
        a.startswith("-") and not a.startswith("--") and "i" in a[1:] for a in args
    ):
        pos = _positionals(args, takes_value=("-e", "-E"))
        has_script_flag = any(
            a in ("-e", "-E") or (a.startswith("-") and a[-1:] in ("e", "E")) for a in args
        )
        return pos if has_script_flag else pos[1:]
    if cmd in ("awk", "gawk") and ("inplace" in args or "-i" in args):
        pos = [a for a in _positionals(args, takes_value=("-i", "-v", "-f")) if a != "inplace"]
        return pos[1:] if "-f" not in args else pos
    if cmd == "sed":
        in_place = any(
            a.startswith("--in-place")
            or (a.startswith("-") and not a.startswith("--") and "i" in a[1:])
            for a in args
        )
        if not in_place:
            return []
        pos = _positionals(args, takes_value=("-e", "-f", "--expression", "--file"))
        has_script_flag = any(
            a in ("-e", "-f") or a.startswith(("--expression", "--file")) for a in args
        )
        return pos if has_script_flag else pos[1:]
    if cmd == "git":
        tokens = _git_tokens(words)
        if tokens and tokens[0] in ("rm", "mv"):
            return _positionals(tokens[1:])
        if tokens and tokens[0] == "checkout":
            return _checkout_targets(tokens[1:])
        if tokens and tokens[0] == "restore":
            return _restore_targets(tokens[1:])
    return []


#: ``git checkout`` options that create a branch: the operand after the
#: branch name is a start point, not a path.
_CHECKOUT_BRANCH_FLAGS = ("-b", "-B", "--orphan")


def _checkout_targets(args: list[str]) -> list[str]:
    """The paths ``git checkout <ref> [--] <path>…`` overwrites from *ref*."""
    if "--" in args:
        split = args.index("--")
        has_ref = any(not a.startswith("-") for a in args[:split])
        return args[split + 1:] if has_ref else []
    if any(a in _CHECKOUT_BRANCH_FLAGS or a.startswith("--orphan=") for a in args):
        return []
    return _positionals(args, takes_value=("--conflict", "--pathspec-from-file"))[1:]


def _restore_targets(args: list[str]) -> list[str]:
    """The paths ``git restore --source <ref> [--] <path>…`` overwrites.

    Only with a source and the working tree written (not ``--staged``
    alone): that is the form that copies another ref's file over the path.
    """
    has_source = bool(_option_value(args, "-s", "--source")) or any(
        re.fullmatch(r"-s.+", a) for a in args
    )
    if not has_source:
        return []
    letters = _short_flags(args)
    staged = "--staged" in args or "S" in letters
    worktree = "--worktree" in args or "W" in letters
    if staged and not worktree:
        return []
    return _positionals(args, takes_value=("-s", "--source"))


def _git_tokens(sub: str | list[str]) -> list[str] | None:
    """If *sub* is a git invocation, return its tokens after global flags."""
    tokens = sub.split() if isinstance(sub, str) else list(sub)
    # Strip leading env assignments (FOO=bar git push ...)
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens = tokens[1:]
    if not tokens or tokens[0] != "git":
        return None
    tokens = tokens[1:]
    # Skip global flags with values (-C <path>, -c <cfg>) and bare flags.
    out: list[str] = []
    skip_next = False
    for tok in tokens:
        if skip_next:
            skip_next = False
            continue
        if not out and tok in ("-C", "-c"):
            skip_next = True
            continue
        if not out and tok.startswith("-"):
            continue
        out.append(tok)
    return out


def _current_branch(cwd: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), "branch", "--show-current"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        branch = result.stdout.strip()
        return branch or None
    except Exception:
        return None


def _branch_is_redundant(cwd: Path, branch: str) -> bool:
    """True when deleting *branch* loses no commits.

    That is: every commit on it is reachable from another local branch or
    from any remote-tracking branch — which covers a branch with no commits
    beyond its base and one fully pushed or merged. Any doubt (unknown
    branch, git error) is False, so the rule still asks.
    """
    try:
        result = subprocess.run(
            [
                "git", "-C", str(cwd), "rev-list", "--count",
                f"refs/heads/{branch}", "--not",
                f"--exclude={branch}", "--branches", "--remotes",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return False
    return result.returncode == 0 and result.stdout.strip() == "0"


def _git_dir(words: list[str], cwd: Path | None) -> Path | None:
    """The directory a git invocation runs in (``-C`` aware); None if unclear.

    *cwd* is the directory in effect before it, None when unknown.
    """
    words = list(words)
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words = words[1:]
    path = cwd
    i = 1
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C" and i + 1 < len(words):
            path = _resolve_dir(words[i + 1], path)
            i += 2
        elif words[i] == "-c":
            i += 2
        else:
            i += 1
    return path


#: Characters that make a directory operand something the shell computes.
_NON_LITERAL_DIR_RE = re.compile(r"[$`*?\[{]")


def _resolve_dir(target: str, base: Path | None) -> Path | None:
    """The existing directory *target* names from *base*; None if unknown.

    Unknown when *target* is not a literal path (a variable, a glob), is
    relative to an unknown *base*, or does not exist.
    """
    if target.startswith(_TOPLEVEL):
        rest = target[len(_TOPLEVEL):]
        root = _toplevel(base) if base is not None else None
        if root is None or (rest and not rest.startswith("/")):
            return None
        target = str(root) + rest
    if _NON_LITERAL_DIR_RE.search(target) or re.match(r"~[^/]", target):
        return None
    try:
        path = Path(target).expanduser()
        if not path.is_absolute():
            if base is None:
                return None
            path = base / path
        return path if path.is_dir() else None
    except (OSError, RuntimeError, ValueError):
        return None  # no home directory, a NUL byte, a symlink loop: unknown


def _toplevel(cwd: Path) -> Path | None:
    """The root of the repository holding *cwd*, or None."""
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return None
    root = result.stdout.strip()
    return Path(root) if result.returncode == 0 and root else None


def _changed_dir(name: str, args: list[str], here: Path | None) -> Path | None:
    """Where ``cd``/``pushd`` *args* leaves the shell; None if unknown.

    ``cd`` alone, ``cd -`` and ``pushd +N`` go to a directory the command
    line does not name.
    """
    while args and args[0] in ("-L", "-P", "-e", "-@"):
        args = args[1:]
    if args[:1] == ["--"]:
        args = args[1:]
    if not args or args[0] == "-" or re.fullmatch(r"[+-]\d+", args[0]):
        return None
    return _resolve_dir(args[0], here)


def _short_flags(rest: list[str]) -> set[str]:
    """Letters from short-flag tokens (``-df`` → {d, f})."""
    letters: set[str] = set()
    for tok in rest:
        if re.fullmatch(r"-[A-Za-z]+", tok):
            letters.update(tok[1:])
    return letters


#: Refspecs that push the current branch, whatever it is called.
_CURRENT_BRANCH_REFS = frozenset({"HEAD", "@"})


def _unknown_dir(action: str) -> Verdict:
    return Verdict(
        ASK,
        f"{action} runs after a directory change the guard cannot follow (a variable, "
        "`cd -`, a missing path), so its branch is treated as protected — use a "
        "literal path or `git -C <dir>`",
    )


def _restores_index_only(args: list[str]) -> bool:
    """``git restore --staged`` with no option that could touch the working tree.

    git accepts abbreviations (``--work`` for ``--worktree``), so only the
    exact options listed count; any other option is not index-only.
    """
    staged = False
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in ("--staged", "-S"):
            staged = True
        elif arg in ("--source", "-s"):
            skip = True
        elif arg.startswith("--source=") or re.fullmatch(r"-s.+", arg):
            pass
        elif arg in ("--", "-q", "--quiet") or not arg.startswith("-"):
            pass
        else:
            return False
    return staged


#: ``git push`` options whose value is the next argument.
_PUSH_VALUE_FLAGS = ("-o", "--push-option", "--repo", "--receive-pack", "--exec")
_NON_LITERAL_REF_RE = re.compile(r"[$`*?\[]")


def _push_verdict(
    rest: list[str], cwd: Path | None, protected: tuple[str, ...], from_xargs: bool,
) -> Verdict | None:
    """Protected-branch rules for the refspecs of one ``git push``.

    Each refspec is judged by its destination (``refs/heads/`` dropped, a
    leading ``+`` is a force push). The current branch is read only when
    some refspec does not name a literal destination: none given, ``HEAD``
    or ``@``, or a variable. A push whose every destination is literal and
    unprotected is allowed wherever it runs.
    """
    refspecs = _positionals(rest, takes_value=_PUSH_VALUE_FLAGS)[1:]
    needs_branch = not refspecs
    for refspec in refspecs:
        if refspec.startswith("+"):
            return Verdict(ASK, f"git push {refspec} force-pushes, which rewrites shared history")
        if _NON_LITERAL_REF_RE.search(refspec):
            needs_branch = True  # a variable or pattern: what it pushes is unknown
            continue
        src, colon, dst = refspec.partition(":")
        if colon and not src:
            return Verdict(ASK, f"pushing an empty ref deletes remote {dst!r}")
        dst = dst if colon else src
        dst = re.sub(r"^(refs/)?heads/", "", dst)
        if dst in protected:
            return Verdict(ASK, f"push targets protected branch {dst!r}")
        if dst in _CURRENT_BRANCH_REFS:
            needs_branch = True
    if not needs_branch:
        return None
    if from_xargs:
        return Verdict(
            ASK, "git push behind xargs takes its refspec from input the guard cannot see"
        )
    if cwd is None:
        return _unknown_dir("git push without a literal destination")
    branch = _current_branch(cwd)
    if branch in protected:
        return Verdict(ASK, f"push from protected branch {branch!r}")
    return None


def _check_git(
    tokens: list[str], cwd: Path | None, protected: tuple[str, ...], from_xargs: bool = False,
) -> Verdict | None:
    """Destructive-git and protected-branch rules for one git invocation.

    *cwd* is the directory git runs in, or None when the command changed
    directory in a way the guard cannot resolve (#195): then checks that
    read the repository cannot run, and a commit, or a push without an
    explicit refspec, asks. *from_xargs* means ``xargs`` appends arguments
    the guard cannot see.
    """
    if not tokens:
        return None
    verb, rest = tokens[0], tokens[1:]
    joined = " ".join(rest)

    if verb == "push":
        if "--force" in rest or "-f" in rest:
            return Verdict(ASK, "git push --force rewrites shared history")
        if any(t.startswith("--force-with-lease") for t in rest):
            return Verdict(ASK, "git push --force-with-lease rewrites shared history")
        if "--mirror" in rest:
            return Verdict(ASK, "git push --mirror rewrites the entire remote")
        if "--delete" in rest or "-d" in rest:
            return Verdict(ASK, "deleting a remote branch is irreversible")
        return _push_verdict(rest, cwd, protected, from_xargs)

    if verb == "commit":
        if cwd is None:
            return _unknown_dir("git commit")
        branch = _current_branch(cwd)
        if branch in protected:
            return Verdict(
                ASK, f"commit on protected branch {branch!r} — create a feature branch"
            )
        return None

    if verb == "reset" and "--hard" in rest:
        return Verdict(ASK, "git reset --hard discards work irreversibly")
    flags = _short_flags(rest)
    if verb == "branch" and (
        "D" in flags
        or (("--delete" in rest or "d" in flags) and ("--force" in rest or "f" in flags))
    ):
        branches = [t for t in rest if not t.startswith("-")]
        unsafe = [
            b for b in branches if not (cwd is not None and _branch_is_redundant(cwd, b))
        ]
        if unsafe or not branches:
            return Verdict(
                ASK,
                f"git branch -D {' '.join(unsafe or branches)} force-deletes commits "
                "that no other branch or remote branch contains",
            )
        return None
    if verb == "clean" and any(re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", t) for t in rest):
        return Verdict(ASK, "git clean -f deletes untracked files irreversibly")
    index_only = verb == "restore" and _restores_index_only(rest)
    if verb in ("checkout", "restore") and not index_only and (
        rest == ["."] or rest == ["--", "."] or joined.endswith(" .")
    ):
        return Verdict(ASK, f"git {verb} . discards all local modifications")
    if verb == "filter-branch":
        return Verdict(ASK, "git filter-branch rewrites history")
    return None


# ---------------------------------------------------------------------------
# Rule evaluation
# ---------------------------------------------------------------------------


def _is_infra_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    normalized = re.sub(r"^(\./)+", "", normalized)  # strip ./ prefixes, keep dotfiles
    return bool(
        _INFRA_SEGMENT_RE.search(normalized) or _INFRA_FILENAME_RE.search(normalized)
    )


def _production_hit(text: str, extra_patterns: list) -> str | None:
    for pat in BUILTIN_PRODUCTION_PATTERNS:
        if pat.rstrip() in text:
            return pat.rstrip()
    for pat in extra_patterns:
        pat = str(pat)
        if pat.startswith("re:"):
            try:
                if re.search(pat[3:], text):
                    return pat
            except re.error:
                continue
        elif pat and pat in text:
            return pat
    return None


def decide(call: ToolCall) -> Verdict:
    """Evaluate one tool call. Pure apart from git lookups and one gh call
    resolving a pull request's base."""
    cwd = call.cwd
    guards = _load_project_guards(cwd)
    protected = tuple(
        guards.get("protected_branches") or DEFAULT_PROTECTED_BRANCHES
    )
    production_patterns = guards.get("production_patterns") or []

    if call.kind == "fetch":
        url = call.url
        hit = _production_hit(url, production_patterns)
        if hit:
            return Verdict(
                DENY,
                f"URL matches production pattern {hit!r} — production systems are "
                "off-limits in every mode, with no consent carve-out.",
                always_deny=True,
            )
        return _ALLOW

    if call.kind == "write":
        path = call.path
        normalized = path.replace("\\", "/")
        if normalized.endswith(SESSION_AUTH_REL):
            return Verdict(
                DENY,
                "session-auth.json may only be written by `maverick coord "
                "authorize`, which verifies authorization on the GitHub issue.",
                always_deny=True,
            )
        # A subagent writing outside its declared writable_paths (#206). It is
        # always a subagent, so ASK would deny too; always_deny keeps the
        # consent and `coord authorize` advice, which cannot unlock it, out
        # of the reason.
        outside = agent_writes.refusal(call.caller, path, cwd) if call.caller else None
        if outside:
            return Verdict(DENY, outside, always_deny=True)
        if _is_guard_config(path):
            return Verdict(ASK, _GUARD_CONFIG_ASK)
        if _is_infra_path(path):
            return Verdict(
                ASK,
                f"{path} is infrastructure (CI/CD, containers, IaC) — "
                f"explicit authorization required. {INFRA_COVERAGE}",
                paths=(path,),
            )
        return _ALLOW

    if call.kind == "shell":
        command = call.command
        hit = _production_hit(command, production_patterns)
        if hit:
            return Verdict(
                DENY,
                f"Command matches production pattern {hit!r} — production systems "
                "are off-limits in every mode, with no consent carve-out.",
                always_deny=True,
            )
        tokens = _shell_tokens(command)
        segments = _segments(tokens) if tokens is not None else None
        expanded = _expand_nested(segments)[0] if segments is not None else None
        plain = expanded is not None and _only_plain_reads(expanded)
        # Protected files are matched by name anywhere in the command, not
        # by parsed write target: a variable, a `cd` or a wrapper can hide
        # the real target from the parser (#167 security review). Names are
        # matched on the raw text and on the dequoted, brace-expanded words,
        # so quoting (`session-auth'.json'`), braces and globs can't hide them.
        names = _name_candidates(command, expanded)
        if not plain and _names_match(names, "session-auth.json"):
            return Verdict(DENY, _SESSION_AUTH_DENY, always_deny=True)
        if (
            not plain
            and _mentions_dir(names, ".maverick")
            and _names_match(names, "config.json")
        ):
            return Verdict(ASK, _GUARD_CONFIG_ASK)
        if tokens is None or segments is None or _unhandled_redirect(tokens):
            return _coarse_shell_verdict(command, cwd, protected)
        verdict = _shell_verdict(segments, cwd, protected, command)
        if verdict is None and expanded is not None and _is_opaque(expanded):
            # git and gh were already judged per command: this pass is for
            # write targets only (and judging git here again would read the
            # branch of the session directory after a `cd`, #195).
            coarse = _coarse_shell_verdict(
                command, cwd, protected, check_gh=False, check_git=False
            )
            verdict = coarse if coarse.decision != ALLOW else None
        if verdict and len(segments) > 1 and not verdict.always_deny:
            verdict.reason = verdict.reason.rstrip(".") + (
                ". The whole compound command was blocked, so none of it ran — "
                "run the unrestricted parts on their own."
            )
        return verdict or _ALLOW

    return _ALLOW


_SESSION_AUTH_DENY = (
    "session-auth.json may only be written by `maverick coord "
    "authorize`, which verifies authorization on the GitHub issue."
)


def _infra_write_verdict(target: str) -> Verdict:
    return Verdict(
        ASK,
        f"command writes to infrastructure path {target!r} — explicit "
        f"authorization required. {INFRA_COVERAGE}",
    )


GUARD_CONFIG_REL = ".maverick/config.json"

#: Deliberately avoids the word "infrastructure": an ``infra`` grant must not
#: unlock edits to the file that defines what the guards allow.
_GUARD_CONFIG_ASK = (
    ".maverick/config.json holds scope_guards (auth_paths_exclude, "
    "auth_scan, protected_branches), so changing it can widen what the guards "
    "allow — a human must approve the change."
)

_NESTED_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_MAX_NESTING = 3


#: Commands that run another command or change where relative paths
#: point. Their real write targets are invisible to argv parsing, so a
#: command using one gets the coarse check as well.
#: Wrappers :func:`.shell_shape.peel` sees through (``timeout``, ``nice``,
#: ``stdbuf``, ``watch``, ``exec``) are judged by the command they run;
#: ``xargs`` stays opaque, since it appends arguments argv cannot show.
_OPAQUE_COMMANDS = frozenset(
    {"cd", "pushd", "popd", "ionice", "parallel", "flock", "su", "doas", "chroot",
     "unbuffer", "source", ".",
     # Interpreters running inline code: argv cannot show what they write.
     "python", "python3", "node", "deno", "bun", "php", "ruby", "perl"}
)


_MAX_BRACE_EXPANSION = 64


def _brace_expand(word: str) -> list[str]:
    """Expand ``{a,b}`` alternatives the way the shell would (bounded).

    Only comma lists are expanded. Callers must also check
    :func:`_brace_uncertain`: a sequence (``{a..z}``) or an expansion past
    the bound leaves braces in the result, and those words fail closed.
    """
    results = [word]
    for _ in range(8):  # nesting depth bound
        changed = False
        out: list[str] = []
        for item in results:
            match = re.search(r"\{([^{}]*,[^{}]*)\}", item)
            if not match:
                out.append(item)
                continue
            changed = True
            for alt in match.group(1).split(","):
                out.append(item[: match.start()] + alt + item[match.end():])
        results = out
        if len(results) > _MAX_BRACE_EXPANSION:
            return [word]
        if not changed:
            break
    return results


def _brace_uncertain(word: str) -> bool:
    """Brace expansion of *word* could not be fully resolved."""
    return any(re.search(r"\{[^{}]*(,|\.\.)[^{}]*\}", r) for r in _brace_expand(word))


def _brace_wildcard(word: str) -> str:
    """Replace every brace group with ``*`` (conservative glob stand-in)."""
    previous = None
    while previous != word:
        previous = word
        word = re.sub(r"\{[^{}]*\}", "*", word)
    return word


def _name_candidates(command: str, segments: list[_Segment] | None) -> list[str]:
    """Raw command text plus every dequoted, brace-expanded word.

    Each word with braces also contributes a version with every brace group
    turned into ``*``, so ranges and over-bound expansions still match
    protected names as globs.
    """
    names = [command]
    for seg in segments or []:
        for word in seg.words + seg.redirect_targets:
            names.extend(_brace_expand(word))
            if "{" in word:
                names.append(_brace_wildcard(word))
    return names


def _component_matches(component: str, literal: str) -> bool:
    """*component* is *literal*, contains it, or is a glob matching it.

    A glob needs at least three literal characters, so a bare ``*`` (or a
    ``{}`` placeholder turned into one) never matches.
    """
    if literal in component:
        return True
    if not re.search(r"[*?\[]", component):
        return False
    if len(re.sub(r"[*?\[\]]", "", component)) < 3:
        return False
    return fnmatch.fnmatchcase(literal, component)


def _names_match(names: list[str], filename: str) -> bool:
    """*filename* appears in a candidate literally, or as a glob basename.

    Glob matches count only when the command also names ``.maverick``
    (literally or as a glob), the directory the protected files live in,
    so ``prettier --write *.json`` does not trip it.
    """
    if any(filename in name for name in names):
        return True
    if not _mentions_dir(names, ".maverick"):
        return False
    return any(
        _component_matches(name.replace("\\", "/").rsplit("/", 1)[-1], filename)
        for name in names
    )


def _mentions_dir(names: list[str], dirname: str) -> bool:
    """Some path component of a candidate is *dirname*, literally or as a glob."""
    return any(
        _component_matches(part, dirname)
        for name in names
        for part in name.replace("\\", "/").split("/")
        if part
    )


def _unhandled_redirect(tokens: list[str]) -> bool:
    """Read-write (``<>``) or process-substitution operators: parse can't see targets."""
    return any(
        _is_operator(t) and ("<>" in t or ">(" in t or "<(" in t) for t in tokens
    )


def _is_opaque(segments: list[_Segment]) -> bool:
    """True when argv parsing cannot be trusted to find every write target."""
    for seg in segments:
        if any(re.search(r"[$`*?\[{}~]", t) for t in seg.redirect_targets):
            return True
        words, from_xargs, via_watch = _unwrapped(seg.words)
        if from_xargs or via_watch:
            return True
        if len(words) < len(seg.words) and any("$" in w for w in seg.words):
            return True
        if not words:
            # Only assignments (a variable a later command may write to), or a
            # bare wrapper such as `exec >log`.
            if seg.words:
                return True
            continue
        name = command_name(words[0])
        args = words[1:]
        if name in _OPAQUE_COMMANDS:
            return True
        if (name in _NESTED_SHELLS or name == "eval") and not _nested_script(words):
            return True  # a shell reading a file or stdin: its writes are unseen
        if name == "find" and any(
            a in ("-exec", "-execdir", "-ok", "-okdir", "-delete") or a.startswith("-fprint")
            for a in args
        ):
            return True
        if name in ("perl", "ruby") and any(
            a.startswith("-") and not a.startswith("--") and "i" in a[1:] for a in args
        ):
            return True
        if name in ("awk", "gawk") and ("-i" in args or "inplace" in args):
            return True
        targets = _command_write_targets(words)
        if any(re.search(r"[$`*?\[{}~]", t) for t in targets):
            return True
    return False


_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _only_plain_reads(segments: list[_Segment]) -> bool:
    """Every simple command is a known reader with no output redirection."""
    for seg in segments:
        if seg.redirect_targets:
            return False
        words, from_xargs, via_watch = _unwrapped(seg.words)
        if not words or from_xargs or via_watch:
            return False
        # An assignment anywhere before the command (`env LESSOPEN=… less`,
        # `timeout 5 env X=y cat`) can change what a reader does.
        prefix = seg.words[: len(seg.words) - len(words)]
        if any(_ASSIGNMENT_RE.match(w) for w in prefix):
            return False
        if command_name(words[0]) not in _READ_ONLY_COMMANDS:
            return False
    return True


def _is_guard_config(path: str) -> bool:
    normalized = re.sub(r"^(\./)+", "", path.replace("\\", "/"))
    return normalized == GUARD_CONFIG_REL or normalized.endswith("/" + GUARD_CONFIG_REL)


def _hands_file_to_writer(seg: _Segment, rel: str) -> bool:
    """A command that is not a known reader names *rel* in its arguments."""
    words, from_xargs, via_watch = _unwrapped(seg.words)
    if (from_xargs or via_watch) and any(rel in w for w in words):
        return True
    return bool(
        words
        and command_name(words[0]) not in _READ_ONLY_COMMANDS
        and words[0] != "git"
        and any(rel in w for w in words[1:])
    )


#: Shell options whose value is the next argument (``bash -o pipefail``).
_SHELL_VALUE_FLAGS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})

#: Sentinel: a ``-c`` is present but its script could not be identified.
_UNKNOWN_SCRIPT = "\x00unknown"


def _shell_c_script(args: list[str]) -> str | None:
    """The script of ``sh -c``, including combined flags (``-lc``, ``-xc``).

    Returns ``None`` when there is no ``-c`` at all, and ``_UNKNOWN_SCRIPT``
    when there is one but no script can be picked out — the caller then
    fails closed.
    """
    has_c = any(
        re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a) for a in args
    )
    if not has_c:
        return None
    seen_c = False
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg in _SHELL_VALUE_FLAGS:
            skip = True
            continue
        if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", arg):
            seen_c = True
            continue
        if arg.startswith(("-", "+")) and arg not in ("-", "--"):
            continue
        if arg == "--":
            continue
        if seen_c:
            return arg
        return _UNKNOWN_SCRIPT  # an operand before -c: shape we don't trust
    return _UNKNOWN_SCRIPT


def _nested_script(words: list[str]) -> str | None:
    """The script ``bash -c '…'`` or ``eval …`` runs (prefix stripped words).

    ``_UNKNOWN_SCRIPT`` when there is a ``-c`` but no script can be picked out.
    """
    if not words:
        return None
    name = command_name(words[0])
    if name in _NESTED_SHELLS:
        return _shell_c_script(words[1:])
    if name == "eval":
        return " ".join(words[1:])
    return None


def _expand_nested(
    segments: list[_Segment], depth: int = 0
) -> tuple[list[_Segment], list[str]]:
    """Add the commands inside ``bash -c '…'`` and ``eval …`` as segments.

    Returns the expanded segments and any nested scripts that could not be
    tokenized (those get the coarse check).
    """
    out: list[_Segment] = []
    unparsed: list[str] = []
    for seg in segments:
        out.append(seg)
        script = _nested_script(_unwrapped(seg.words)[0])
        if script == _UNKNOWN_SCRIPT:
            unparsed.append(" ".join(seg.words))  # fail closed: coarse check
            continue
        for text in (script, *_watch_scripts(seg.words)):
            if not text:
                continue
            tokens = _shell_tokens(text) if depth < _MAX_NESTING else None
            if tokens is None or _unhandled_redirect(tokens):
                unparsed.append(text)
                continue
            inner, inner_unparsed = _expand_nested(_segments(tokens), depth + 1)
            out.extend(inner)
            unparsed.extend(inner_unparsed)
    return out, unparsed


#: ``watch`` options that take no value (short letters, and long forms).
_WATCH_SHORT_RE = re.compile(r"-[bcCdegptwrxhv]+")
_WATCH_LONG = frozenset(
    {"--beep", "--color", "--no-color", "--differences", "--errexit", "--chgexit",
     "--precise", "--no-title", "--no-wrap", "--no-rerun", "--exec", "--help", "--version"}
)
#: ``-n 5``, ``-n5``, ``-tn5``, ``--interval=5``.
_WATCH_INTERVAL_RE = re.compile(r"-[bcCdegptwrxhv]*n[0-9.]+|--interval=[0-9.]+")
#: How many start positions an unreadable ``watch`` line is tried from.
_WATCH_MAX_STARTS = 16


def _watch_options(words: list[str]) -> tuple[bool, bool]:
    """Whether every option before ``watch``'s command is known, and whether
    one is ``-x``/``--exec``. *words* follow the ``watch`` word."""
    exec_flag = False
    i = 0
    while i < len(words) and words[i].startswith("-") and words[i] != "-":
        word = words[i]
        if word == "--":
            break
        if word in ("-n", "--interval") or re.fullmatch(r"-[bcCdegptwrxhv]*n", word):
            exec_flag = exec_flag or "x" in word[1:-1]
            i += 2
            continue
        if word in _WATCH_LONG:
            exec_flag = exec_flag or word == "--exec"
        elif _WATCH_SHORT_RE.fullmatch(word) or _WATCH_INTERVAL_RE.fullmatch(word):
            exec_flag = exec_flag or (not word.startswith("--") and "x" in word)
        else:
            return False, exec_flag
        i += 1
    return True, exec_flag


def _watch_scripts(words: list[str]) -> list[str]:
    """The scripts ``watch`` may run, read again as a shell reads them.

    Without ``-x``/``--exec``, ``watch`` hands its words to ``sh -c``, so
    ``watch 'git push origin main'`` runs one quoted word as a script: the
    words are joined and read again. With ``-x`` they run as argv, which the
    plain parse already judges. An option the guard does not know (``-q 3``,
    ``-s dir``, ``-d=x``) may take a value, so where the command starts is
    unknown: every start after ``watch`` is tried, so a guarded git or gh
    command is judged wherever it starts (fail closed).
    """
    peeled, _, via_watch = _unwrapped(words)
    if not via_watch:
        return []
    prefix = words[: len(words) - len(peeled)]
    last = max(i for i, w in enumerate(prefix) if command_name(w) == "watch")
    known, exec_flag = _watch_options(words[last + 1:])
    if known:
        return [] if exec_flag or not peeled else [" ".join(peeled)]
    starts = range(last + 1, min(len(words), last + 1 + _WATCH_MAX_STARTS))
    return [" ".join(words[i:]) for i in starts]


def _gh_segments(command: str) -> list[list[str]] | None:
    """The words of each simple command (nested scripts included), or None."""
    tokens = _shell_tokens(command)
    if tokens is None or _unhandled_redirect(tokens):
        return None
    segments, unparsed = _expand_nested(_segments(tokens))
    return None if unparsed else [seg.words for seg in segments]


def _gh_verdict(
    command: str, cwd: Path, protected: tuple[str, ...], moves_dir: bool = False
) -> Verdict | None:
    """Pull requests opened, retargeted or merged into a protected branch (#187)."""
    try:
        why = pr_guard.command_reason(
            command, _gh_segments, _strip_prefix, cwd, protected, moves_dir
        )
    except Exception:
        why = pr_guard.UNREADABLE  # never let this rule fail open
    return Verdict(ASK, why) if why else None


_DIR_CHANGERS = frozenset({"cd", "pushd", "popd"})
_DIR_CHANGE_RE = re.compile(r"(^|[\s;&|(])(cd|pushd|popd)(\s|$)")


#: ``$(git rev-parse --show-toplevel)``: exact, and what agents type to
#: reach the repository root, so a ``cd`` to it is resolved (as
#: :data:`_TOPLEVEL`) rather than treated as unknown.
_TOPLEVEL_RE = re.compile(
    r"\$\(\s*git\s+rev-parse\s+--show-toplevel\s*\)|`\s*git\s+rev-parse\s+--show-toplevel\s*`"
)
_TOPLEVEL = "\x00toplevel"


def _parsed_segments(text: str) -> list[_Segment] | None:
    tokens = _shell_tokens(_TOPLEVEL_RE.sub(_TOPLEVEL, text))
    return None if tokens is None else _segments(tokens)


def _peeled(seg: _Segment) -> tuple[list[str], bool, bool]:
    """The command a segment runs, past assignments, wrappers and keywords.

    Also whether ``xargs`` feeds it, and whether a wrapper option moved it
    to another directory (``env -C dir``).
    """
    peeled, from_xargs, _ = _unwrapped(seg.words)
    prefix = seg.words[: len(seg.words) - len(peeled)]
    return peeled, from_xargs, any(shell_shape.CHDIR_FLAG_RE.match(w) for w in prefix)


def _moves_dir(segments: list[_Segment]) -> bool:
    return any(
        (words := _peeled(seg)[0]) and command_name(words[0]) in _DIR_CHANGERS for seg in segments
    )


def _git_verdict(
    command: str, cwd: Path | None, protected: tuple[str, ...], nesting: int = 0
) -> Verdict | None:
    """The git rules for every git command *command* runs (#193, #195).

    The text is read as bash reads it (:mod:`.shell_shape`: continuations
    joined, heredoc bodies dropped), and each simple command, behind any
    wrapper or keyword and inside any command substitution, goes to
    :func:`_check_git` in the directory it runs in. A line the tokenizer
    cannot read gets the coarse per-line check instead.
    """
    texts = list(shell_shape.walk(command, _parsed_segments))
    top = texts[-1]
    if top.parsed is None:
        return _coarse_git_verdict(top.text, cwd, protected)
    # A substitution runs wherever the line has got to: unknown after a cd.
    # (One nested in a substitution that itself changes directory is judged
    # from the line's directory: a documented limit.)
    moves = _moves_dir(top.parsed)
    for text in texts:
        if text.parsed is None:
            continue  # nested past the depth limit: a documented limit
        start = cwd if text.depth == 0 or not moves else None
        verdict = _git_segments_verdict(text.parsed, start, protected, nesting)
        if verdict:
            return verdict
    return None


#: Control operators around a ``cd`` that mean it may not move the shell
#: running the next command: it ran conditionally, in a pipeline, or in
#: the background (see also :meth:`_ShellDirs.change`).
_UNSURE_BEFORE = frozenset({"||", "|", "|&"})
_UNSURE_AFTER = frozenset({"|", "|&", "&"})


@dataclass
class _ShellDirs:
    """Where each subshell of one line is, and its ``pushd`` stack.

    Keyed by the innermost subshell id, with the parse's parent map, so a
    deeply nested line costs about one step per segment (#198 follow-up).
    None means unknown.
    """

    parents: dict[int, int]
    dirs: dict[int, Path | None]
    stacks: dict[int, list[Path | None]]

    def here(self, scope: int) -> Path | None:
        chain = []
        found = scope
        while found not in self.dirs:
            chain.append(found)
            found = self.parents.get(found, 0)
        for child in reversed(chain):
            # A subshell starts where its parent shell is.
            self.dirs[child] = self.dirs[found]
            self.stacks[child] = list(self.stacks[found])
            found = child
        return self.dirs[scope]

    def change(self, seg: _Segment, name: str, args: list[str], chdir: bool) -> None:
        here = self.here(seg.scope)
        stack = self.stacks[seg.scope]
        if name in ("pushd", "popd") and any(a[:1] in ("-", "+") for a in args):
            # -n, +N, -N rotate or edit the stack: not emulated.
            moved = None
        elif name == "popd":
            moved = stack.pop() if stack else None
        else:
            moved = None if chdir else _changed_dir(name, args, here)
            if name == "pushd":
                stack.append(here)
        after = seg.after or ";"
        if (
            seg.background
            or seg.before in _UNSURE_BEFORE
            or after in _UNSURE_AFTER
            # `make && cd x; git commit`: the cd ran only if make passed. Followed
            # by && it is sure again, for what follows runs only if it ran.
            or (seg.before == "&&" and after != "&&")
        ):
            moved = None
        self.dirs[seg.scope] = moved


def _git_segments_verdict(
    segments: list[_Segment], start: Path | None, protected: tuple[str, ...], nesting: int
) -> Verdict | None:
    """Judge each git command in order, following ``cd`` through the line.

    A ``cd`` lasts until the end of the subshell it is in; ``pushd`` and
    ``popd`` keep their stack.
    """
    shells = _ShellDirs(segments[0].parents if segments else {}, {0: start}, {0: []})
    for seg in segments:
        here = shells.here(seg.scope)
        peeled, from_xargs, chdir = _peeled(seg)
        if not peeled:
            continue
        name = command_name(peeled[0])
        if name in _DIR_CHANGERS:
            shells.change(seg, name, peeled[1:], chdir)
            continue
        for watched in _watch_scripts(seg.words) if nesting < _MAX_NESTING else ():
            verdict = _git_verdict(watched, None if chdir else here, protected, nesting + 1)
            if verdict:
                return verdict
        script = _nested_script(peeled)
        if script and script != _UNKNOWN_SCRIPT and nesting < _MAX_NESTING:
            verdict = _git_verdict(script, None if chdir else here, protected, nesting + 1)
            if verdict:
                return verdict
            continue
        tokens = _git_tokens(peeled)
        if tokens is not None:
            git_dir = None if chdir else _git_dir(peeled, here)
            verdict = _check_git(tokens, git_dir, protected, from_xargs)
            if verdict:
                return verdict
    return None


def _coarse_git_verdict(text: str, cwd: Path | None, protected: tuple[str, ...]) -> Verdict | None:
    """The git rules, line by line, for text the tokenizer cannot read."""
    here = None if _DIR_CHANGE_RE.search(text) else cwd
    for sub in _split_subcommands(text):
        tokens = _git_tokens(sub)
        if tokens is not None:
            verdict = _check_git(tokens, here, protected)
            if verdict:
                return verdict
    return None


def _shaped_segments(command: str) -> list[_Segment]:
    """The simple commands of *command* as the git rules read it.

    Continuations joined and every command substitution included, so the
    write-target rules see what the git rules see. Added to, never in place
    of, the plain parse: a heredoc body the git rules ignore still counts here.
    """
    out: list[_Segment] = []
    for text in shell_shape.walk(command, _parsed_segments):
        if text.parsed:
            out.extend(_expand_nested(text.parsed)[0])
    return out


def _shell_verdict(
    segments: list[_Segment], cwd: Path, protected: tuple[str, ...], command: str = ""
) -> Verdict | None:
    """Rule hits for a tokenized shell command, judged per simple command."""
    segments, unparsed = _expand_nested(segments)
    for inner in unparsed:
        verdict = _coarse_shell_verdict(inner, cwd, protected)
        if verdict.decision != ALLOW:
            return verdict
    writers = segments + _shaped_segments(command)
    for seg in writers:
        targets = seg.redirect_targets + _command_write_targets(seg.words)
        if any(t.replace("\\", "/").endswith(SESSION_AUTH_REL) for t in targets):
            return Verdict(DENY, _SESSION_AUTH_DENY, always_deny=True)
        if _hands_file_to_writer(seg, SESSION_AUTH_REL):
            # An interpreter or unknown tool handed the file: assume a write.
            return Verdict(DENY, _SESSION_AUTH_DENY, always_deny=True)
    for seg in writers:
        targets = seg.redirect_targets + _command_write_targets(seg.words)
        if any(_is_guard_config(t) for t in targets) or _hands_file_to_writer(
            seg, GUARD_CONFIG_REL
        ):
            return Verdict(ASK, _GUARD_CONFIG_ASK)
    verdict = _git_verdict(command, cwd, protected)
    if verdict:
        return verdict
    verdict = _gh_verdict(command, cwd, protected, _moves_dir(segments))
    if verdict:
        return verdict
    infra: list[str] = []
    for seg in writers:
        for raw in seg.redirect_targets + _command_write_targets(seg.words):
            if _brace_uncertain(raw):
                return Verdict(
                    ASK,
                    f"cannot resolve the brace expansion in write target {raw!r}, so "
                    f"it may be infrastructure — explicit authorization required. "
                    f"{INFRA_COVERAGE}",
                )
            infra += [t for t in _brace_expand(raw) if _is_infra_path(t)]
    if not infra:
        return None
    verdict = _infra_write_verdict(infra[0])
    # Where a target is relative to a directory the line moves to, the grant
    # is judged against the cwd's checkout instead.
    if not _dir_unknown(writers) and not any(re.search(r"[$`~*?\[]", t) for t in infra):
        verdict.paths = tuple(dict.fromkeys(infra))
    return verdict


def _dir_unknown(segments: list[_Segment]) -> bool:
    """A command on the line runs somewhere other than the call's cwd."""
    for seg in segments:
        words, _, chdir = _peeled(seg)
        if chdir or (words and command_name(words[0]) in _DIR_CHANGERS):
            return True
        if words and command_name(words[0]) == "git" and any(
            w == "-C" or w.startswith("--git-dir") or w.startswith("--work-tree")
            for w in words[1:]
        ):
            return True
    return False


def _coarse_shell_verdict(
    command: str, cwd: Path, protected: tuple[str, ...], check_gh: bool = True,
    check_git: bool = True,
) -> Verdict:
    """Fallback for commands shlex cannot parse (unbalanced quotes).

    Conservative by design: substring write markers, and any token that
    looks like an infra path counts.
    """
    # Descriptor plumbing (2>/dev/null, 2>&1) is never a file write.
    stripped = re.sub(r"\d*>>?\s*/dev/null|\d*>&\d+|&>\s*/dev/null", " ", command)
    writes = any(marker in stripped for marker in _WRITE_MARKERS)
    if SESSION_AUTH_REL in command and writes:
        return Verdict(DENY, _SESSION_AUTH_DENY, always_deny=True)
    if ".maverick" in command and "config.json" in command and writes:
        return Verdict(ASK, _GUARD_CONFIG_ASK)
    if check_git:
        verdict = _git_verdict(command, cwd, protected)
        if verdict:
            return verdict
    if check_gh:
        # Unparseable: no structured gh pass, only the raw-text backstop.
        verdict = _gh_verdict(command, cwd, protected)
        if verdict:
            return verdict
    if writes:
        for candidate in re.findall(r"[\w./\\-]+", command):
            if _is_infra_path(candidate):
                return _infra_write_verdict(candidate)
    return _ALLOW


def resolve(verdict: Verdict, call: ToolCall, env: dict[str, str]) -> Verdict:
    """Apply the interactive-vs-autonomous policy to a rule hit.

    Rules return only *why* an action is restricted; the escalation
    guidance (``ESCALATION``) is added here, exactly once, to every
    decision that needs consent. Rules that also appended it produced a
    message repeating the guidance twice (#151).
    """
    if verdict.decision == ALLOW:
        return verdict
    if verdict.always_deny:
        return Verdict(DENY, verdict.reason, always_deny=True)

    cwd = call.cwd
    # A recorded `infra` grant authorizes infrastructure edits in *any* mode.
    # `maverick coord authorize` only writes it after verifying issue-level
    # authorization, so an explicit grant should suppress the prompt whether
    # the run is classified interactive or autonomous — a misclassification
    # must not defeat an authorization the user has already recorded.
    reason = verdict.reason
    if "infrastructure" in reason:
        recorded = session_grant.grant(cwd, verdict.paths)
        if "infra" in recorded.scopes:
            return _ALLOW
        if recorded.ignored:
            reason = f"{reason} {recorded.ignored}"
    if is_autonomous(env, call):
        who = "a subagent" if call.subagent else "MAVERICK_AUTONOMOUS=1"
        return Verdict(
            DENY,
            f"{reason} (autonomous mode via {who}: denied — no user "
            f"can consent to this call). {ESCALATION}",
        )
    # Interactive: surface the decision to the user.
    return Verdict(ASK, f"{reason} {ESCALATION}")
