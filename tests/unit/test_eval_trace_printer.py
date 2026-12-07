"""evals/print_traces.py turns an eval trace into a compact transcript."""

from __future__ import annotations

import importlib.util
import json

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
