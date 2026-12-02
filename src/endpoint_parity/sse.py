"""Reads a raw chat-completions event stream and rebuilds the final message.

The OpenAI SDK hides the chunks. This module keeps them, because the bugs this
tool looks for live in single chunks.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

# Rules about the structure of the stream. "spec" fails a run, "compat" warns.
RULES = {
    "S001": ("spec", "a data line is not JSON"),
    "S002": ("spec", "the stream ended without 'data: [DONE]'"),
    "S003": ("spec", "data arrived after 'data: [DONE]'"),
    "S004": ("spec", "a tool-call delta has no integer index"),
    "S007": ("spec", "content or tool-call data arrived after finish_reason"),
    "S008": ("spec", "the stream ended without a finish_reason"),
    "S009": ("spec", "one tool-call index received two different ids or names (two calls merged)"),
    "S010": ("spec", "a chunk field has the wrong JSON type"),
}


@dataclass
class Violation:
    rule: str
    event: int  # 0-based position of the data event in the stream
    detail: str = ""


@dataclass
class Reassembled:
    message: dict
    finish_reason: str | None
    violations: list[Violation] = field(default_factory=list)
    error: dict | None = None  # an {"error": ...} object the server sent mid-stream


def data_events(raw: str) -> list[str]:
    """Split a text/event-stream body into the payloads of its data events."""
    events, lines = [], []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line == "":
            if lines:
                events.append("\n".join(lines))
                lines = []
        elif line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
        # comment lines (": ping") and other fields carry no chunk
    if lines:
        events.append("\n".join(lines))
    return events


def reassemble(raw: str) -> Reassembled:
    content: list[str] = []
    calls: dict[int, dict] = {}
    out = Reassembled(message={"role": "assistant"}, finish_reason=None)
    done = False

    def bad(rule: str, event: int, detail: str = "") -> None:
        out.violations.append(Violation(rule, event, detail))

    for n, payload in enumerate(data_events(raw)):
        if done:
            bad("S003", n, payload[:80])
            continue
        if payload.strip() == "[DONE]":
            done = True
            continue
        try:
            chunk = json.loads(payload)
        except (json.JSONDecodeError, RecursionError):
            bad("S001", n, payload[:80])
            continue
        if not isinstance(chunk, dict):
            bad("S001", n, payload[:80])
            continue
        if chunk.get("error") and not chunk.get("choices"):
            out.error = chunk["error"] if isinstance(chunk["error"], dict) else {"message": str(chunk["error"])}
            continue
        choices = chunk.get("choices") or []
        if not isinstance(choices, list):
            bad("S010", n, "choices")
            continue
        for choice in choices:
            if not isinstance(choice, dict):
                bad("S010", n, "choice")
                continue
            if choice.get("index", 0) != 0:
                continue  # fixtures never ask for n > 1
            delta = choice.get("delta") or {}
            if not isinstance(delta, dict):
                bad("S010", n, "delta")
                continue
            text, deltas = delta.get("content"), delta.get("tool_calls") or []
            if text and not isinstance(text, str):
                bad("S010", n, "delta.content")
                text = None
            if not isinstance(deltas, list):
                bad("S010", n, "delta.tool_calls")
                deltas = []
            if (text or deltas) and out.finish_reason is not None:
                bad("S007", n)
            if text:
                content.append(text)
            for tc in deltas:
                if not isinstance(tc, dict):
                    bad("S010", n, "tool_calls entry")
                    continue
                index = tc.get("index")
                if not isinstance(index, int) or isinstance(index, bool):
                    bad("S004", n, json.dumps(tc)[:80])
                    continue
                call = calls.setdefault(index, {"id": None, "name": None, "arguments": ""})
                fn = tc.get("function") or {}
                if not isinstance(fn, dict):
                    bad("S010", n, "function")
                    continue
                for key, value in (("id", tc.get("id")), ("name", fn.get("name"))):
                    if not value:
                        continue
                    if not isinstance(value, str):
                        bad("S010", n, key)
                    elif call[key] is None:
                        call[key] = value
                    elif call[key] != value:
                        bad("S009", n, f"index {index}: {key} {call[key]!r} then {value!r}")
                args = fn.get("arguments")
                if args and not isinstance(args, str):
                    bad("S010", n, "function.arguments")
                elif args:
                    call["arguments"] += args
            finish = choice.get("finish_reason")
            if finish and not isinstance(finish, str):
                bad("S010", n, "finish_reason")
            elif finish:
                out.finish_reason = finish

    total = len(data_events(raw))
    if not done:
        bad("S002", total)
    if out.finish_reason is None and out.error is None:
        bad("S008", total)
    out.message["content"] = "".join(content) or None
    if calls:
        out.message["tool_calls"] = [
            {
                "index": index,
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
            for index, call in sorted(calls.items())
        ]
    return out
