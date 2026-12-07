"""Print a compact transcript of every eval run that did not pass.

Usage: python3 -I evals/print_traces.py <result.json>

Reads each failed run's ``tracePath`` (kept by ``claude plugin eval
--keep-temp``) and prints tool calls, the start of each tool result and the
final assistant text. CI prints this to the job log, where GitHub masks
secrets; traces are never uploaded. Lines whose shape is not recognised are
printed raw, truncated.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

RESULT_CHARS = 300
RAW_CHARS = 500


_SECRETS = [
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]+"), "***"),
    # NAME=value, NAME="value", NAME='value' and the JSON-escaped NAME=\"value\".
    (
        re.compile(r"(?i)\b(\w*(?:KEY|TOKEN|SECRET|PASSWORD))=(\\?[\"']?)[^\s\"'\\]+"),
        r"\1=\2***",
    ),
    # "api_key": "value", "x-api-key": "value", "authorization": "value", raw
    # or escaped, and the Python-dict 'api_key': 'value'. The value runs to
    # its own closing quote, so an apostrophe inside a "…" value is masked too.
    (
        re.compile(
            r"""(?i)(\\?(["'])(?:[\w-]*(?:key|token|secret|password)|authorization)\\?\2"""
            r"""\s*:\s*\\?(["']))(?:(?!\3)[^\\])+"""
        ),
        r"\1***",
    ),
    (re.compile(r"(?i)(Authorization:\s*)(?:(?:Bearer|Basic|token)\s+)?[^\s\"']+"), r"\1***"),
]


def redact(text: str) -> str:
    """Mask secrets before truncation: a cut-off secret escapes log masking."""
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


def _short(text: str, limit: int) -> str:
    text = redact(text).replace("\n", "\\n")
    return text if len(text) <= limit else text[:limit] + "…"


def _tool_input(data: object) -> str:
    if isinstance(data, dict):
        if "command" in data:
            return str(data["command"])
        if "file_path" in data:
            return str(data["file_path"])
    return json.dumps(data)


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
        )
    return json.dumps(content)


def format_trace(lines: list[str]) -> list[str]:
    """Turn trace lines (one JSON message each) into compact transcript lines."""
    out: list[str] = []
    last_text = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            out.append("RAW " + _short(line, RAW_CHARS))
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            if isinstance(entry, dict) and entry.get("type") == "result":
                out.append("RESULT " + _short(str(entry.get("result", "")), RAW_CHARS))
            else:
                out.append("RAW " + _short(line, RAW_CHARS))
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind == "tool_use":
                name = str(part.get("name", "?"))
                out.append(f"CALL {name}: {_short(_tool_input(part.get('input')), RAW_CHARS)}")
            elif kind == "tool_result":
                error = " (error)" if part.get("is_error") else ""
                text = _short(_result_text(part.get("content")), RESULT_CHARS)
                out.append(f"  -> {text}{error}")
            elif kind == "text" and entry.get("type") == "assistant":
                last_text = str(part.get("text", ""))
                out.append("SAY " + _short(last_text, RESULT_CHARS))
    if last_text:
        out.append("FINAL " + _short(last_text, RAW_CHARS * 4))
    return out


def main() -> int:
    result = json.loads(Path(sys.argv[1]).read_text())
    for case in result.get("cases", []):
        for arm, runs in case.get("arms", {}).items():
            for run in runs:
                if run.get("passed"):
                    continue
                print(f"===== {case.get('name')} [{arm}] turns={run.get('turns')}")
                trace = Path(str(run.get("tracePath") or ""))
                if not trace.is_file():
                    print(f"(no trace at {trace})")
                    continue
                try:
                    lines = trace.read_text().splitlines()
                except (OSError, UnicodeDecodeError) as error:
                    print(f"(cannot read trace at {trace}: {error})")
                    continue
                for line in format_trace(lines):
                    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
