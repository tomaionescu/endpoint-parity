"""Apply every zoo fault to every saved transcript and say whether the checker reacts as it should.

    uv run python tools/zoo_matrix.py

A fault that leaves a transcript unchanged (a tool-call fault on a plain chat answer) is not counted for it.
"""

import json
from pathlib import Path

from endpoint_parity import sse, zoo
from endpoint_parity.checks import Attempt, evaluate
from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load_dir

TRANSCRIPTS = Path(__file__).resolve().parent.parent / "zoo" / "transcripts"
# The verdict the checker must add for the faults that are not stream rules.
OTHER = {"markup-in-content": ("tool.markup_in_content", "fail"), "harmony-in-content": ("tool.markup_in_content", "fail"),
         "args-truncated": ("tool.arguments_invalid_json", "fail"),
         "args-as-object": ("tool.arguments_not_string", "fail"), "calls-glued": ("tool.arguments_invalid_json", "fail"),
         "tail-leaked": ("tool.arguments_invalid_json", "fail"),
         "wrong-finish-reason": ("finish_reason.mismatch", "warn")}
TEXT_ONLY = {"crlf", "no-space", "pings"}  # these change how events are written, not the events


def verdicts(fx, transcript: dict) -> set:
    attempts = {"nonstream": Attempt(fx.id, "nonstream", 200, json.dumps(transcript["nonstream"])),
                "stream": Attempt(fx.id, "stream", 200, transcript["stream"])}
    return {(v.mode, v.check, v.outcome) for v in evaluate(fx, attempts)}


def reacts(fault: str, before: set, after: set) -> bool:
    new = after - before
    if fault in zoo.LEGAL:
        return after == before
    if fault in zoo.COMPAT_FAULTS:
        rule = zoo.COMPAT_FAULTS[fault][0]
        return ("stream", f"stream.{rule}", "warn") in new and not any(outcome == "fail" for _, _, outcome in new)
    if fault in zoo.SPEC_FAULTS:
        return ("stream", f"stream.{zoo.SPEC_FAULTS[fault][0]}", "fail") in new
    return any((check, outcome) == OTHER[fault] for _, check, outcome in new)


def events(raw: str) -> list:
    out = []
    for event in sse.data_events(raw):
        try:
            out.append(json.loads(event))
        except ValueError:
            out.append(event)
    return out


def named(fx) -> bool:
    """With a named tool_choice a finish_reason of "stop" is what OpenAI itself sends, so it is no fault there."""
    return isinstance(fx.tool_choice, dict)


def matrix() -> list[tuple[str, str, int, int]]:
    """(fault, kind, transcripts it changes, transcripts where the checker reacts as it should)."""
    fixtures = {fx.id: fx for fx in load_dir(CORE)}
    rows = []
    for fault in sorted(zoo.FAULTS):
        kind = ("legal variation" if fault in zoo.LEGAL else "compat warning" if fault in zoo.COMPAT_FAULTS
                else "spec failure" if fault in zoo.SPEC_FAULTS else "response " + OTHER[fault][1])
        changed = right = 0
        for directory in sorted(TRANSCRIPTS.iterdir()):
            for path in sorted(directory.glob("*.json")):
                clean, faulty = zoo.load_transcript(directory, path.stem), zoo.load_transcript(directory, path.stem, fault)
                if fault in TEXT_ONLY:
                    same = faulty["stream"] == clean["stream"]
                else:  # compare the events: writing a stream out again changes its spacing
                    same = (events(faulty["stream"]), faulty["nonstream"]) == (events(clean["stream"]), clean["nonstream"])
                if same or (fault == "wrong-finish-reason" and named(fixtures[path.stem])):
                    continue
                changed += 1
                right += reacts(fault, verdicts(fixtures[path.stem], clean), verdicts(fixtures[path.stem], faulty))
        rows.append((fault, kind, changed, right))
    return rows


def table(rows) -> str:
    out = ["| Fault | The checker must | Transcripts it changes | Reacts as it should |", "|---|---|---|---|"]
    for fault, kind, changed, right in rows:
        must = {"legal variation": "say nothing new", "compat warning": "warn, not fail", "spec failure": "fail with its rule"}.get(
            kind, f"add `{OTHER.get(fault, ('',))[0]}` as a {kind.split()[-1]}")
        out.append(f"| `{fault}` | {must} | {changed} | {right} |")
    out.append(f"| **Total** | | **{sum(row[2] for row in rows)}** | **{sum(row[3] for row in rows)}** |")
    return "\n".join(out)


if __name__ == "__main__":
    print(table(matrix()))
