"""evals/print_traces.py turns an eval trace into a compact transcript."""

from __future__ import annotations

import importlib.util
import json

import pytest

from maverick.registry import PROJECT_ROOT

_SPEC = importlib.util.spec_from_file_location(
    "print_traces", PROJECT_ROOT / "evals" / "print_traces.py"
)
assert _SPEC and _SPEC.loader
print_traces = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(print_traces)


def _line(obj: dict) -> str:
    return json.dumps(obj)


SAMPLE = [
    _line({"type": "system", "subtype": "init"}),
    _line(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": "Running the tests."},
                    {"type": "tool_use", "name": "Bash", "input": {"command": "make test"}},
                ]
            },
        }
    ),
    _line(
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "content": "x" * 400, "is_error": True},
                ]
            },
        }
    ),
    _line(
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "a.py"}}]
            },
        }
    ),
    _line({"type": "assistant", "message": {"content": [{"type": "text", "text": "Done."}]}}),
    "not json at all",
]


def test_formats_calls_results_and_final_text():
    out = print_traces.format_trace(SAMPLE)
    assert "CALL Bash: make test" in out
    assert "CALL Edit: a.py" in out
    result = next(line for line in out if line.startswith("  -> "))
    assert result.endswith("(error)") and len(result) < 320
    assert out[-1] == "FINAL Done."
    assert "RAW not json at all" in out


def test_unknown_shape_prints_raw_truncated():
    out = print_traces.format_trace([_line({"odd": "y" * 900})])
    assert len(out) == 1 and out[0].startswith("RAW ") and len(out[0]) <= 4 + 501


FAKE_KEY = "sk-ant-api03-" + "A1b2_C3d4-" * 8


def test_redacts_provider_key_and_assignments():
    text = f"x {FAKE_KEY} ANTHROPIC_API_KEY=abc123def GH_TOKEN=ghp_zzz Authorization: Bearer tok.en"
    out = print_traces.redact(text)
    assert "sk-ant" not in out and "abc123def" not in out and "ghp_zzz" not in out
    assert "tok.en" not in out
    assert "ANTHROPIC_API_KEY=***" in out and "Authorization: ***" in out


def test_redacts_before_truncating_a_straddling_secret():
    # The key starts just before the truncation boundary: truncating first
    # would leave a partial key that GitHub's masking no longer recognises.
    command = "y" * 490 + " " + FAKE_KEY
    line = json.dumps(
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "name": "Bash", "input": {"command": command}}]
            },
        }
    )
    out = print_traces.format_trace([line])
    assert len(out) == 1
    assert "sk-ant" not in out[0] and "A1b2" not in out[0]
    raw = print_traces.format_trace(["not json " + "z" * 488 + FAKE_KEY])
    assert "sk-ant" not in raw[0] and "A1b2" not in raw[0]


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('ANTHROPIC_API_KEY="abc123def"', "abc123def"),
        ("GH_TOKEN='ghp_quoted'", "ghp_quoted"),
        ('export API_KEY=\\"escaped1\\"', "escaped1"),
        ('{"api_key": "jsonkey1"}', "jsonkey1"),
        ('{"token":"jsontoken1"}', "jsontoken1"),
        ('{"authorization": "Bearer jsonauth1"}', "jsonauth1"),
        ('{\\"api_key\\": \\"escapedjson1\\"}', "escapedjson1"),
        ('{"x-api-key": "hyphenkey1"}', "hyphenkey1"),
        ('{\\"x-auth-token\\": \\"hyphentoken1\\"}', "hyphentoken1"),
        ("{'api_key': 'pydictkey1'}", "pydictkey1"),
        ("{'X-Api-Key': 'pydicthyphen1', 'n': 1}", "pydicthyphen1"),
        ('{"password": "it\'s-secret1"}', "s-secret1"),
    ],
)
def test_redacts_quoted_and_json_forms(text: str, secret: str):
    out = print_traces.redact(text)
    assert secret not in out and "***" in out


def test_leaves_ordinary_json_alone():
    text = '{"input_tokens": 12, "hook_id": "f063b53f", "command": "make test"}'
    assert print_traces.redact(text) == text


def test_leaves_ordinary_python_dict_alone():
    text = "{'input_tokens': 12, 'x-request-id': 'req_1', 'command': 'make test'}"
    assert print_traces.redact(text) == text


def test_python_dict_redaction_stops_at_the_value():
    out = print_traces.redact("{'api_key': 'pyk1', 'model': 'haiku'}")
    assert out == "{'api_key': '***', 'model': 'haiku'}"


def test_unreadable_trace_does_not_stop_the_rest(tmp_path, monkeypatch, capsys):
    good = tmp_path / "good.jsonl"
    good.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}})
    )
    bad = tmp_path / "bad.jsonl"
    bad.write_bytes(b"\xff\xfe\x00not utf-8")
    result = tmp_path / "result.json"
    result.write_text(
        json.dumps(
            {
                "cases": [
                    {"name": "a", "arms": {"with": [{"passed": False, "tracePath": str(bad)}]}},
                    {"name": "b", "arms": {"with": [{"passed": False, "tracePath": str(good)}]}},
                ]
            }
        )
    )
    monkeypatch.setattr("sys.argv", ["print_traces.py", str(result)])
    assert print_traces.main() == 0
    out = capsys.readouterr().out
    assert "cannot read trace" in out and "FINAL ok" in out
