"""Reads a raw chat-completions event stream and rebuilds the final message.

The OpenAI SDK hides the chunks. This module keeps them, because the bugs this
tool looks for live in single chunks.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

# Rules about the structure of the stream. "spec" fails a run, "compat" warns.
# A "spec" rule: the stream breaks the OpenAI API description, or cannot be put back together.
# A "compat" rule: the stream is allowed by the description, but a named client mishandles it.
RULES = {
    "S001": ("spec", "a data line is not JSON"),
    "S002": ("spec", "the stream ended without 'data: [DONE]'"),
    "S003": ("spec", "data arrived after 'data: [DONE]'"),
    "S004": ("spec", "a tool-call delta has no integer index"),
    "S007": ("spec", "content or tool-call data arrived after finish_reason"),
    "S008": ("spec", "the stream ended without a finish_reason"),
    "S009": ("spec", "one tool-call index received two different ids or names (two calls merged)"),
    "S010": ("spec", "a chunk field has the wrong JSON type"),
    "S011": ("spec", "a chunk's 'object' is not 'chat.completion.chunk'"),
    "C001": ("compat", "a tool call's function.name was sent again on a later delta"),
    "C002": ("compat", "a tool call's id was sent again on a later delta"),
    "C003": ("compat", "tool-call indexes do not arrive as 0, 1, 2, ..."),
    "C004": ("compat", "a tool-call delta has no 'function' object"),
    "C005": ("compat", "no delta of a tool call carries 'type'"),
    "C006": ("compat", "the first delta of a tool call has a function object with no name, or a blank one"),
    "C007": ("compat", "no delta of a tool call carries an id"),
    "C008": ("compat", "a tool call's id arrived after its first delta"),
    "C009": ("compat", "the deltas of two tool calls are interleaved"),
    "C010": ("compat", "no delta carries 'role'"),
}

_API = "https://github.com/openai/openai-openapi/blob/d3b6c987db260fc710b0266d97b82ec409d4dd67/openapi.yaml"
# Where each spec rule comes from. "stated": the description says it. "inferred": it does not say it
# in words; the reason is given.
BASIS = {
    "S001": ("stated", "a successful frame contains a JSON chat completion chunk", _API + "#L2563-L2598"),
    "S002": ("stated", "on normal completion the final frame is `data: [DONE]`; a stream without it was interrupted", _API + "#L2563-L2598"),
    "S003": ("stated", "`data: [DONE]` is the final frame, so nothing follows it", _API + "#L2563-L2598"),
    "S004": ("stated", "`index` is the one required field of a tool-call chunk, an integer", _API + "#L45195-L45221"),
    "S007": ("inferred", "finish_reason is the reason the model stopped generating tokens; tokens after it contradict it",
             _API + "#L47829-L47835"),
    "S008": ("inferred", "a finished choice has a finish_reason in the non-streamed response, so the stream must deliver one",
             _API + "#L47638-L47641"),
    "S009": ("inferred", "`index` is the only thing that says which call a delta belongs to; two ids or names under one "
             "index cannot be told apart", _API + "#L45195-L45221"),
    "S010": ("stated", "the types of the chunk's fields; the delta's own fields are at L45950-L46027", _API + "#L47780-L47835"),
    "S011": ("stated", "`object` is always `chat.completion.chunk`", _API + "#L47889-L47892"),
}

_PY = "https://github.com/openai/openai-python/blob/d1cf8971c47a24dc5f9165f080cefa3326b479df/src/openai/lib/"
_NODE = "https://github.com/openai/openai-node/blob/7381984531fa48d323e318b04360ead904f1d1d0/src/lib/"
_AI = "https://github.com/vercel/ai/blob/6a156f5d148ce0069e7867a2faafba513bca5f27/packages/"
_LC = "https://github.com/langchain-ai/langchain/blob/"
_LITELLM = "https://github.com/BerriAI/litellm/blob/acce1a113d2a36fa191446b468dbaa8de5187bc7/litellm/litellm_core_utils/"
# For each compat rule: (client and version, what it does with the stream, the source lines at that version's commit).
# tools/client_check.py reruns 18 of the 19 entries against the real library, on its plain streaming helper only.
# The blank-name entry of C006, and the parts about runTools and strict tools, come from the week-6 research runs.
COMPAT = {
    "C001": [
        ("openai-python 3.62.2, chat.completions.stream()", "the final function name is the name once per delta, "
         "such as 'get_timeget_time'", _PY + "streaming/_deltas.py#L29-L34"),
        ("langchain-core 1.8.5, through ChatOpenAI streaming", "the tool call's name is concatenated the same way",
         _LC + "a2d98c255a705e577019bd7b747c5073747e25b5/libs/core/langchain_core/utils/_merge.py#L59-L64"),
    ],
    "C002": [
        ("openai-python 3.62.2, chat.completions.stream()", "the final tool-call id is the id once per delta, "
         "such as 'call_1call_1'", _PY + "streaming/_deltas.py#L29-L34"),
    ],
    "C003": [
        ("openai-python 3.62.2, chat.completions.stream()", "raises IndexError", _PY + "streaming/chat/_completions.py#L537"),
        ("openai-node 7.68.0, chat.completions.stream() and runTools", "when an index is skipped, the final helpers "
         "reject and no tool runs", _NODE + "AbstractChatCompletionRunner.ts#L38-L48"),
    ],
    "C004": [
        ("langchain-openai 1.8.5, ChatOpenAI streaming", "raises AttributeError; the whole call fails",
         _LC + "71c30f2212abbf140b4b97d9c41184682db3696b/libs/partners/openai/langchain_openai/chat_models/base.py#L577-L588"),
        ("@ai-sdk/openai 4.0.128", "the chunk fails validation and is dropped with an error part; an id it carried is "
         "replaced by a generated one", _AI + "openai/src/chat/openai-chat-api.ts#L151-L161"),
        ("openai-node 7.68.0, chat.completions.stream() and runTools", "when the delta carries the type 'function' and the "
         "call has no function object yet, the stream fails with a TypeError", _NODE + "ChatCompletionStream.ts#L1484-L1495"),
        ("openai-python 3.62.2, chat.completions.stream()", "when the call's type is already 'function', it raises",
         _PY + "streaming/chat/_completions.py#L446-L451"),
        ("LiteLLM 1.112.1, completion(stream=True)", "the whole delta is replaced by an empty one; if it carried the "
         "call's only id, the rebuilt message has no tool call", _LITELLM + "streaming_handler.py#L2057-L2064"),
    ],
    "C005": [
        ("openai-node 7.68.0, chat.completions.stream() and runTools", "the stream fails with 'tool call snapshot "
         "missing `type`'", _NODE + "ChatCompletionStream.ts#L1520-L1531"),
        ("openai-python 3.62.2, chat.completions.stream()", "no argument events are emitted and the final tool call "
         "has type None", _PY + "streaming/chat/_completions.py#L532-L541"),
    ],
    "C006": [
        ("@ai-sdk/openai 4.0.128", "with no name: fails with \"Expected 'function.name' to be a string.\", "
         "or appends the arguments to another call", _AI + "provider-utils/src/streaming-tool-call-tracker.ts#L384-L389"),
        ("@ai-sdk/openai 4.0.128", "with a blank name: the delta is dropped without an error, so its arguments and "
         "the server's id are lost", _AI + "provider-utils/src/streaming-tool-call-tracker.ts#L147-L155"),
    ],
    "C007": [
        ("LiteLLM 1.112.1, stream_chunk_builder", "the whole tool call is dropped from the rebuilt message",
         _LITELLM + "streaming_chunk_builder_utils.py#L737-L738"),
    ],
    "C008": [
        ("@ai-sdk/openai 4.0.128", "keeps an id it generated itself and never adopts the server's",
         _AI + "provider-utils/src/streaming-tool-call-tracker.ts#L162-L167"),
    ],
    "C009": [
        ("openai-node 7.68.0, chat.completions.stream()", "emits 'arguments.done' events with partial arguments; with "
         "strict tools the stream fails", _NODE + "ChatCompletionStream.ts#L1465-L1476"),
        ("openai-python 3.62.2, chat.completions.stream()", "emits 'arguments.done' events early with empty arguments; "
         "with strict tools it raises JSONDecodeError", _PY + "streaming/chat/_completions.py#L625-L636"),
    ],
    "C010": [
        ("openai-node 7.68.0, chat.completions.stream() and runTools", "the final helpers fail with 'missing role for "
         "choice 0'", _NODE + "ChatCompletionStream.ts#L2261-L2264"),
    ],
}


def describe(rule: str) -> str:
    """The rule's text; for a compat rule also each client it breaks, what happens, and the source."""
    text = RULES[rule][1]
    return text + "".join(f"; {client}: {effect} ({url})" for client, effect, url in COMPAT.get(rule, []))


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
    last_call: int | None = None  # place in tool_calls of the call whose delta arrived last


def strict_json(text: str):
    """json.loads without the NaN and Infinity that Python accepts and JSON does not have."""
    def constant(name: str):
        outside = [m.start(1) for m in re.finditer(r'"(?:\\.|[^"\\])*"|(-?Infinity|NaN)', text) if m.group(1)]  # not one inside a string
        raise json.JSONDecodeError(f"{name} is not JSON", text, outside[0] if outside else 0)
    return json.loads(text, parse_constant=constant)


def data_events(raw: str) -> list[str]:
    """Split a text/event-stream body into the payloads of its data events."""
    events, lines = [], []
    # One byte order mark at the very start is not part of the stream (the event-stream format says so).
    for line in raw.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")[:-1]:  # what follows the last line end is an unfinished line
        if line == "":
            if lines:
                events.append("\n".join(lines))
                lines = []
        elif line == "data" or line.startswith("data:"):  # a bare "data" is a data line with an empty value
            lines.append(line[5:].removeprefix(" "))
        # comment lines (": ping") and other fields carry no chunk
    # An event with no blank line after it is never dispatched: the format says so and clients drop it.
    return events


def reassemble(raw: str) -> Reassembled:
    content: list[str] = []
    calls: dict[int, dict] = {}
    out = Reassembled(message={"role": "assistant"}, finish_reason=None)
    done = False
    typed: set[int] = set()  # tool-call indexes that received a 'type'
    previous: int | None = None  # index of the tool-call delta before this one
    role = deltas_seen = False
    warned: set = set()

    def once(rule: str, event: int, key=None, detail: str = "") -> None:
        # A compat shape usually repeats on every chunk; one warning per call is enough.
        if (rule, key) not in warned:
            warned.add((rule, key))
            bad(rule, event, detail)

    def bad(rule: str, event: int, detail: str = "") -> None:
        out.violations.append(Violation(rule, event, detail))

    events = data_events(raw)
    for n, payload in enumerate(events):
        if done:
            bad("S003", n, payload[:80])
            continue
        if payload.strip() == "[DONE]":
            done = True
            continue
        try:
            chunk = strict_json(payload)
        except (ValueError, RecursionError):  # ValueError: not JSON (NaN included), or a number too long for Python to read
            bad("S001", n, payload[:80])
            continue
        if not isinstance(chunk, dict):
            bad("S001", n, payload[:80])
            continue
        if chunk.get("error") and not chunk.get("choices"):
            out.error = chunk["error"] if isinstance(chunk["error"], dict) else {"message": str(chunk["error"])}
            continue
        if chunk.get("object") != "chat.completion.chunk":
            once("S011", n, None, f"object is {chunk.get('object')!r}")
        # null is read as "not sent" everywhere below; any other wrong type is S010, also when it is falsy ([] or 0).
        choices = chunk.get("choices")
        if choices is None:
            choices = []
        if not isinstance(choices, list):
            bad("S010", n, "choices")
            continue
        for choice in choices:
            if not isinstance(choice, dict):
                bad("S010", n, "choice")
                continue
            place = choice.get("index")
            if place is not None and (not isinstance(place, int) or isinstance(place, bool)):
                bad("S010", n, "choice.index")
                continue
            if place:
                continue  # fixtures never ask for n > 1
            delta = choice.get("delta")
            if delta is None:
                delta = {}
            if not isinstance(delta, dict):
                bad("S010", n, "delta")
                continue
            text, deltas = delta.get("content"), delta.get("tool_calls")
            deltas_seen = True
            if not isinstance(delta.get("role"), (str, type(None))):
                bad("S010", n, "delta.role")
            role = role or bool(delta.get("role"))
            if not isinstance(text, (str, type(None))):
                bad("S010", n, "delta.content")
                text = None
            if not isinstance(deltas, (list, type(None))):
                bad("S010", n, "delta.tool_calls")
            if not isinstance(deltas, list):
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
                first = index not in calls
                if first and index != len(calls):
                    once("C003", n, None, f"index {index} arrived as tool call number {len(calls) + 1}")
                if not first and previous != index:
                    once("C009", n, None, f"index {index} continues after index {previous}")
                previous = index
                if first:
                    calls[index] = {"id": None, "name": None, "pieces": []}
                call = calls[index]
                fn = tc.get("function")
                if fn is None:
                    once("C004", n, index, f"index {index}")
                elif not isinstance(fn, dict):
                    bad("S010", n, "function")
                if not isinstance(tc.get("type"), (str, type(None))):
                    bad("S010", n, "type")
                if tc.get("type"):
                    typed.add(index)
                name = fn.get("name") if isinstance(fn, dict) else None
                if first and isinstance(fn, dict) and (name is None or isinstance(name, str) and not name.strip()):
                    once("C006", n, index, f"index {index}")
                for key, value, repeated in (("id", tc.get("id"), "C002"), ("name", name, "C001")):
                    if value is None or value == "":
                        continue
                    if not isinstance(value, str):
                        bad("S010", n, key)
                    elif call[key] is None:
                        call[key] = value
                        if key == "id" and not first:  # so the first delta had none
                            once("C008", n, index, f"index {index}")
                    elif call[key] != value:
                        bad("S009", n, f"index {index}: {key} {call[key]!r} then {value!r}")
                    else:
                        once(repeated, n, index, f"index {index}: {value!r}")
                args = fn.get("arguments") if isinstance(fn, dict) else None
                if not isinstance(args, (str, type(None))):
                    bad("S010", n, "function.arguments")
                elif args:
                    # Join once per index. Copying the growing prefix on every delta is quadratic.
                    call["pieces"].append(args)
            finish = choice.get("finish_reason")
            if not isinstance(finish, (str, type(None))):
                bad("S010", n, "finish_reason")
            elif finish:
                out.finish_reason = finish

    total = len(events)
    if not done:
        bad("S002", total)
    if out.finish_reason is None and out.error is None:
        bad("S008", total)
    for index, call in sorted(calls.items()):
        if index not in typed:
            bad("C005", total, f"index {index}")
        if call["id"] is None:
            bad("C007", total, f"index {index}")
    if deltas_seen and not role:
        bad("C010", total)
    out.message["content"] = "".join(content) or None
    out.last_call = sorted(calls).index(previous) if previous in calls else None
    if calls:
        out.message["tool_calls"] = [
            {
                "index": index,
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": "".join(call["pieces"])},
            }
            for index, call in sorted(calls.items())
        ]
    return out
