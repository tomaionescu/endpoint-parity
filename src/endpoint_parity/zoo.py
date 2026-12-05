"""The bug zoo: a mock server that replays saved answers and can inject known serving bugs.

It exists to test the checker. A checker that has never seen a bug cannot be trusted
to find one, and the real bugs need hardware and versions a laptop does not have.
"""

from __future__ import annotations

import copy
import json
import random
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .sse import data_events


def to_stream(body: dict) -> str:
    """Build a well-formed event stream from a non-streamed response body."""
    message = body["choices"][0]["message"]
    base = {"id": body.get("id", "chatcmpl-zoo"), "object": "chat.completion.chunk", "model": body.get("model", "zoo")}

    def chunk(delta: dict, finish=None) -> str:
        return "data: " + json.dumps({**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"

    out = [chunk({"role": "assistant", "content": ""})]
    content = message.get("content") or ""
    out += [chunk({"content": content[i : i + 12]}) for i in range(0, len(content), 12)]
    for index, call in enumerate(message.get("tool_calls") or []):
        fn = call["function"]
        out.append(chunk({"tool_calls": [{"index": index, "id": call.get("id"), "type": "function",
                                          "function": {"name": fn["name"], "arguments": ""}}]}))
        args = fn["arguments"]
        out += [chunk({"tool_calls": [{"index": index, "function": {"arguments": args[i : i + 9]}}]})
                for i in range(0, len(args), 9)]
    out.append(chunk({}, body["choices"][0].get("finish_reason")))
    out.append("data: [DONE]\n\n")
    return "".join(out)


def _chunks(raw: str) -> list:
    return [p if p.strip() == "[DONE]" else json.loads(p) for p in data_events(raw)]


def _dump(chunks: list) -> str:
    return "".join("data: " + (c if isinstance(c, str) else json.dumps(c)) + "\n\n" for c in chunks)


def _call_deltas(chunk) -> list[dict]:
    if not isinstance(chunk, dict):
        return []
    return [tc for choice in chunk.get("choices") or [] for tc in (choice.get("delta") or {}).get("tool_calls") or []]


def _calls_in_content(write):
    """The parser fails and the model's raw calls stay in content; `write(name, arguments)` gives one call's text."""
    def fault(t: dict) -> dict:
        choice = t["nonstream"]["choices"][0]
        calls = choice["message"].pop("tool_calls", None)
        if calls:
            choice["message"]["content"] = "\n".join(write(c["function"]["name"], c["function"]["arguments"]) for c in calls)
            choice["finish_reason"] = "stop"
            t["stream"] = to_stream(t["nonstream"])
        return t
    return fault


# vLLM #22975 class: a Hermes-style block.
_markup_in_content = _calls_in_content(
    lambda name, arguments: "<tool_call>\n" + json.dumps({"name": name, "arguments": json.loads(arguments)}) + "\n</tool_call>")
# gpt-oss: a harmony call as the model writes it.
_harmony_in_content = _calls_in_content(
    lambda name, arguments: f"<|channel|>commentary to=functions.{name} <|constrain|>json<|message|>{arguments}<|call|>")


def _args_truncated(t: dict) -> dict:
    """The tail of the arguments is lost, so the joined arguments are not JSON."""
    chunks = _chunks(t["stream"])
    for chunk in reversed(chunks):
        with_args = [tc for tc in _call_deltas(chunk) if ((tc.get("function") or {}).get("arguments") or "").strip()]
        if with_args:
            fn = with_args[-1]["function"]
            fn["arguments"] = fn["arguments"].rstrip()[:-1]  # the closing "}" goes, not a space after it or in a later delta
            break
    t["stream"] = _dump(chunks)
    return t


def _no_done(t: dict) -> dict:
    t["stream"] = _dump([c for c in _chunks(t["stream"]) if not isinstance(c, str)])
    return t


def _merged_calls(t: dict) -> dict:
    """Two parallel calls are written under index 0."""
    chunks = _chunks(t["stream"])
    for chunk in chunks:
        for tc in _call_deltas(chunk):
            if tc.get("index") == 1:
                tc["index"] = 0
    t["stream"] = _dump(chunks)
    return t


def _args_as_object(t: dict) -> dict:
    for call in t["nonstream"]["choices"][0]["message"].get("tool_calls") or []:
        call["function"]["arguments"] = json.loads(call["function"]["arguments"])
    return t


def _wrong_finish_reason(t: dict) -> dict:
    choice = t["nonstream"]["choices"][0]
    if choice["message"].get("tool_calls"):
        choice["finish_reason"] = "stop"
        t["stream"] = to_stream(t["nonstream"])
    return t


# --- legal streams that a named client mishandles (the compat rules of sse.py) ---

def _streamed(edit):
    """A fault that edits the chunks of the stream; `edit` may return a new chunk list."""
    def fault(t: dict) -> dict:
        chunks = _chunks(t["stream"])
        t["stream"] = _dump(edit(chunks) or chunks)
        return t
    return fault


def _first_deltas(chunks: list) -> list[tuple[int, dict]]:
    """(position of the chunk, delta entry) for the first delta of every tool call."""
    seen, out = set(), []
    for at, chunk in enumerate(chunks):
        for tc in _call_deltas(chunk):
            if tc["index"] not in seen:
                seen.add(tc["index"])
                out.append((at, tc))
    return out


def _after(chunks: list, at: int, entry: dict) -> None:
    """Insert a chunk carrying one tool-call delta after position `at`."""
    chunk = copy.deepcopy(chunks[at])
    chunk["choices"][0]["delta"] = {"tool_calls": [entry]}
    if chunks[at]["choices"][0].get("finish_reason"):
        chunks[at]["choices"][0]["finish_reason"] = None  # the copy keeps it: nothing may follow a finish_reason
    chunks.insert(at + 1, chunk)


def _unpack(chunks: list) -> None:
    """Each tool-call delta gets a chunk of its own, so that a fault can put something between two of them."""
    for at in range(len(chunks) - 1, -1, -1):
        entries = _call_deltas(chunks[at])
        if len(entries) > 1:
            for entry in reversed(entries[1:]):
                _after(chunks, at, entry)
            chunks[at]["choices"][0]["delta"]["tool_calls"] = entries[:1]


def _fn(tc: dict) -> dict:
    """The delta's function object, to write to; a missing or null one becomes {}."""
    if not isinstance(tc.get("function"), dict):
        tc["function"] = {}
    return tc["function"]


def _repeat(key: str):
    def edit(chunks: list) -> None:
        first = {tc["index"]: tc for _, tc in _first_deltas(chunks)}
        for chunk in chunks:
            for tc in _call_deltas(chunk):
                head = first[tc["index"]]  # a first delta without the id or name has nothing to repeat
                if key == "id" and head.get("id") is not None:
                    tc["id"] = head["id"]
                elif key == "name" and (head.get("function") or {}).get("name") is not None:
                    _fn(tc)["name"] = head["function"]["name"]
    return edit


def _each_delta(change):
    def edit(chunks: list) -> None:
        for chunk in chunks:
            for tc in _call_deltas(chunk):
                change(tc)
    return edit


def _move_out_of_first(key: str):
    """The first delta of each call loses `key`; a delta right after it carries it."""
    def edit(chunks: list) -> None:
        before, size = copy.deepcopy(chunks), len(chunks)
        _unpack(chunks)
        unpacked = len(chunks)
        for at, tc in reversed(_first_deltas(chunks)):  # last first, so earlier positions stay valid
            if key == "function" and "function" in tc:
                _after(chunks, at, {"index": tc["index"], "function": tc.pop("function")})
            elif key == "name" and "name" in (tc.get("function") or {}):
                _after(chunks, at, {"index": tc["index"], "function": {"name": tc["function"].pop("name")}})
            elif key == "id" and "id" in tc:
                _after(chunks, at, {"index": tc["index"], "id": tc.pop("id"), "function": {"arguments": ""}})
        if len(chunks) == unpacked != size:
            chunks[:] = before  # nothing to move: the stream stays as it was
    return edit


def _interleave(chunks: list) -> None:
    """The chunks of call 0 and call 1 alternate; each call's own chunks keep their order."""
    count = [sum(tc["index"] == index for chunk in chunks for tc in _call_deltas(chunk)) for index in (0, 1)]
    if count[0] < 2 or not count[1]:
        return  # nothing of call 0 can come after call 1: the stream stays as it is
    _unpack(chunks)
    places = [at for at, chunk in enumerate(chunks) if _call_deltas(chunk) and _call_deltas(chunk)[0]["index"] in (0, 1)]
    by_index = [[chunks[at] for at in places if _call_deltas(chunks[at])[0]["index"] == index] for index in (0, 1)]
    mixed = [chunk for pair in zip(*by_index) for chunk in pair]
    mixed += by_index[0][len(by_index[1]):] + by_index[1][len(by_index[0]):]
    finish = [chunk["choices"][0].get("finish_reason") for chunk in mixed]
    if any(finish):  # a finish on the last call delta stays last: nothing may follow it
        for chunk in mixed:
            chunk["choices"][0]["finish_reason"] = None
        mixed[-1]["choices"][0]["finish_reason"] = next(filter(None, finish))
    for at, chunk in zip(places, mixed):
        chunks[at] = chunk


def _no_role(chunks: list) -> None:
    for chunk in chunks:
        for choice in chunk.get("choices") or [] if isinstance(chunk, dict) else []:
            (choice.get("delta") or {}).pop("role", None)


# Each of these keeps the stream legal: it reassembles to the same message (no-id: without ids).
COMPAT_FAULTS = {
    "name-repeated": ("C001", _streamed(_repeat("name"))),
    "id-repeated": ("C002", _streamed(_repeat("id"))),
    "index-from-one": ("C003", _streamed(_each_delta(lambda tc: tc.update(index=tc["index"] + 1)))),
    "no-function-key": ("C004", _streamed(_move_out_of_first("function"))),
    "no-type": ("C005", _streamed(_each_delta(lambda tc: tc.pop("type", None)))),
    "name-late": ("C006", _streamed(_move_out_of_first("name"))),
    "no-id": ("C007", _streamed(_each_delta(lambda tc: tc.pop("id", None)))),
    "id-late": ("C008", _streamed(_move_out_of_first("id"))),
    "interleaved": ("C009", _streamed(_interleave)),
    "no-role": ("C010", _streamed(_no_role)),
}

# --- streams that break a spec rule of sse.py ---

def _bad_json(chunks: list) -> None:
    """Half a chunk arrives as an event of its own, as a proxy that cuts a line leaves it. Nothing else is lost."""
    at = next(n for n, c in enumerate(chunks) if isinstance(c, dict))
    text = json.dumps(chunks[at])
    chunks.insert(at + 1, text[: len(text) // 2])


def _after_done(chunks: list) -> None:
    chunks.append(copy.deepcopy(next(c for c in reversed(chunks) if isinstance(c, dict))))


def _choices(chunks: list):
    return [choice for chunk in chunks if isinstance(chunk, dict) for choice in chunk.get("choices") or []]


def _after_finish(chunks: list) -> None:
    """Content for choice 0 after the chunk that finished choice 0."""
    at, done = next((n, ch) for n, c in enumerate(chunks) if isinstance(c, dict) for ch in c.get("choices") or []
                    if ch.get("finish_reason") and ch.get("index") in (0, None))
    late = copy.deepcopy(chunks[at])
    late["choices"] = [{**copy.deepcopy(done), "delta": {"content": "!"}, "finish_reason": None}]
    chunks.insert(at + 1, late)


def _args_object(chunks: list) -> None:
    for _, tc in _first_deltas(chunks):
        _fn(tc)["arguments"] = {}


def _tail_leaked(chunks: list) -> None:
    """The end of the first call's arguments arrives at the start of the second call's (the pattern of vLLM issue 42696)."""
    first = {tc["index"]: tc for _, tc in _first_deltas(chunks)}
    last = [tc for chunk in chunks for tc in _call_deltas(chunk) if tc.get("index") == 0 and ((tc.get("function") or {}).get("arguments") or "").strip()]
    if 1 in first and last:
        whole = last[-1]["function"]["arguments"].rstrip()  # a space lost would not show
        tail, last[-1]["function"]["arguments"] = whole[-1:], whole[:-1]
        fn = _fn(first[1])
        fn["arguments"] = tail + (fn.get("arguments") or "")


def _calls_glued(chunks: list) -> None:
    """The second call's deltas arrive under the first call's index, without its id and name."""
    for chunk in chunks:
        for tc in _call_deltas(chunk):
            if tc.get("index") == 1:
                tc.update(index=0)
                tc.pop("id", None), tc.pop("type", None), (tc.get("function") or {}).pop("name", None)


SPEC_FAULTS = {
    "bad-json": ("S001", _streamed(_bad_json)),
    "no-done": ("S002", _no_done),
    "data-after-done": ("S003", _streamed(_after_done)),
    "no-index": ("S004", _streamed(_each_delta(lambda tc: tc.pop("index", None)))),
    "content-after-finish": ("S007", _streamed(_after_finish)),
    "no-finish": ("S008", _streamed(lambda chunks: [choice.update(finish_reason=None) for choice in _choices(chunks)] and None)),
    "merged-calls": ("S009", _merged_calls),
    "args-object-stream": ("S010", _streamed(_args_object)),
    "wrong-object": ("S011", _streamed(lambda chunks: [c.update(object="chat.completion") for c in chunks if isinstance(c, dict)] and None)),
}


# --- other ways to write the same stream: none may give a warning or a failure ---

def _text(change):
    def variation(t: dict) -> dict:
        t["stream"] = change(t["stream"])
        return t
    return variation


def _one_character_deltas(chunks: list) -> list:
    """Every content and arguments delta is cut into deltas of one character."""
    out = []
    for chunk in chunks:
        choice = (chunk.get("choices") or [None])[0] if isinstance(chunk, dict) else None
        delta = (choice or {}).get("delta") or {}
        entries = delta.get("tool_calls") or []
        args = (entries[0].get("function") or {}).get("arguments") if len(entries) == 1 else None
        text = delta.get("content") if not entries else args
        if not isinstance(text, str) or len(text) < 2:
            out.append(chunk)
            continue
        for n, char in enumerate(text):
            part = copy.deepcopy(chunk)
            if n:
                part["choices"] = part["choices"][:1]  # other choices in the chunk are sent once, with the first part
            if n < len(text) - 1:
                part["choices"][0]["finish_reason"] = None  # the finish stays on the last part
                part.pop("usage", None)
            if entries:
                first = part["choices"][0]["delta"]["tool_calls"][0]
                if n:
                    part["choices"][0]["delta"] = {"tool_calls": [{"index": first["index"], "function": {"arguments": char}}]}
                else:
                    first["function"]["arguments"] = char
            else:
                part["choices"][0]["delta"] = {**(delta if n == 0 else {}), "content": char}
            out.append(part)
    return out


def _whole_calls(chunks: list) -> list:
    """Each tool call arrives in one delta."""
    first = {tc["index"]: tc for _, tc in _first_deltas(chunks)}
    out = []
    for chunk in chunks:
        deltas = _call_deltas(chunk)
        for tc in deltas:
            head, fn = first[tc["index"]], tc.get("function") or {}
            if tc is not head:  # everything a later delta carries moves into the first one
                whole = _fn(head)
                whole["arguments"] = (whole.get("arguments") or "") + (fn.get("arguments") or "")
                if fn.get("name") and not whole.get("name"):
                    whole["name"] = fn["name"]
                for key in ("id", "type"):
                    if tc.get(key) and not head.get(key):
                        head[key] = tc[key]
        late = [tc for tc in deltas if tc is not first[tc["index"]]]
        if late:
            delta = chunk["choices"][0]["delta"]
            delta["tool_calls"] = [tc for tc in deltas if tc is first[tc["index"]]]
            if not delta["tool_calls"]:
                del delta["tool_calls"]
                if not delta and not chunk["choices"][0].get("finish_reason") and "usage" not in chunk:
                    continue  # nothing left in this chunk
        out.append(chunk)
    return out


def _usage_chunk(chunks: list) -> None:
    last = next(c for c in reversed(chunks) if isinstance(c, dict))
    if last.get("choices"):
        chunks.insert(chunks.index(last) + 1, {**{k: v for k, v in last.items() if k != "choices"}, "choices": [],
                                               "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}})


LEGAL = {
    "crlf": _text(lambda raw: re.sub(r"\r\n|\r|\n", "\r\n", raw)),
    "no-space": _text(lambda raw: re.sub(r"(?m)^data: ", "data:", raw)),  # line starts only: content may say "data: " too
    "pings": _text(lambda raw: raw.replace("\n\n", "\n\n: ping\n\n")),
    "one-character-deltas": _streamed(_one_character_deltas),
    "whole-calls": _streamed(_whole_calls),
    "usage-chunk": _streamed(_usage_chunk),
}

FAULTS = {
    **{name: fault for name, (_, fault) in COMPAT_FAULTS.items()},
    **{name: fault for name, (_, fault) in SPEC_FAULTS.items()},
    **LEGAL,
    "markup-in-content": _markup_in_content,
    "harmony-in-content": _harmony_in_content,
    "args-truncated": _args_truncated,
    "args-as-object": _args_as_object,
    "wrong-finish-reason": _wrong_finish_reason,
    "calls-glued": _streamed(_calls_glued),
    "tail-leaked": _streamed(_tail_leaked),
}


def load_transcript(directory: Path, fixture_id: str, fault: str | None = None) -> dict | None:
    if not fixture_id or "/" in fixture_id or "\\" in fixture_id or fixture_id.startswith("."):
        return None
    path = directory / f"{fixture_id}.json"
    if not path.is_file():
        return None
    transcript = json.loads(path.read_text(encoding="utf-8"))
    if transcript.get("stream") is None:
        transcript["stream"] = to_stream(transcript["nonstream"])
    return FAULTS[fault](copy.deepcopy(transcript)) if fault else transcript


def applies(fault_rate: float, seed) -> bool:
    """Whether the fault hits a request with this seed: the same seed always gets the same answer, so a run repeats.

    The decision is per seed, not per request. A request without an integer seed counts as seed 0, and every
    `parity check` request has seed 0, so check gets the fault on all of its requests or on none."""
    return random.Random(seed if isinstance(seed, int) else 0).random() < fault_rate


def make_server(directory: Path, fault: str | None = None, port: int = 0, fault_rate: float = 1.0) -> ThreadingHTTPServer:
    if fault is not None and fault not in FAULTS:
        raise ValueError(f"unknown fault {fault!r}; choose from {sorted(FAULTS)}")
    if not 0 <= fault_rate <= 1:
        raise ValueError(f"the fault rate must be between 0 and 1, not {fault_rate}")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            try:
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            except (json.JSONDecodeError, ValueError):
                return self._send(400, "application/json", '{"error": {"message": "body is not JSON"}}')
            if not isinstance(request, dict):
                return self._send(400, "application/json", '{"error": {"message": "body is not a JSON object"}}')
            hit = fault if applies(fault_rate, request.get("seed")) else None  # random() < 1.0 always: rate 1 is every request
            transcript = load_transcript(directory, self.headers.get("X-Parity-Fixture", ""), hit)
            if not self.path.endswith("/chat/completions") or transcript is None:
                return self._send(404, "application/json", '{"error": {"message": "no transcript for this fixture"}}')
            if request.get("stream"):
                self._send(200, "text/event-stream", transcript["stream"])
            else:
                self._send(200, "application/json", json.dumps(transcript["nonstream"]))

        def do_GET(self) -> None:
            # Only a health route, so that a script that starts the zoo as a server can wait for it.
            if self.path == "/health":
                return self._send(200, "application/json", '{"status": "ok"}')
            self._send(404, "application/json", '{"error": {"message": "not found"}}')

        def _send(self, status: int, content_type: str, text: str) -> None:
            data = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args) -> None:
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


class running:
    """Context manager: start the zoo on a free port, yield its base URL."""

    def __init__(self, directory: Path, fault: str | None = None, fault_rate: float = 1.0):
        self.server = make_server(directory, fault, fault_rate=fault_rate)

    def __enter__(self) -> str:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
