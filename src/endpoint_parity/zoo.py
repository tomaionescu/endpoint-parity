"""The bug zoo: a mock server that replays saved answers and can inject known serving bugs.

It exists to test the checker. A checker that has never seen a bug cannot be trusted
to find one, and the real bugs need hardware and versions a laptop does not have.
"""

from __future__ import annotations

import copy
import json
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


def _markup_in_content(t: dict) -> dict:
    """The parser fails and the model's raw call stays in content (vLLM #22975 class)."""
    choice = t["nonstream"]["choices"][0]
    calls = choice["message"].pop("tool_calls", None)
    if calls:
        choice["message"]["content"] = "\n".join(
            "<tool_call>\n" + json.dumps({"name": c["function"]["name"], "arguments": json.loads(c["function"]["arguments"])})
            + "\n</tool_call>" for c in calls)
        choice["finish_reason"] = "stop"
        t["stream"] = to_stream(t["nonstream"])
    return t


def _args_truncated(t: dict) -> dict:
    """The tail of the arguments is lost, so the joined arguments are not JSON."""
    chunks = _chunks(t["stream"])
    for chunk in reversed(chunks):
        with_args = [tc for tc in _call_deltas(chunk) if (tc.get("function") or {}).get("arguments")]
        if with_args:
            fn = with_args[-1]["function"]
            fn["arguments"] = fn["arguments"][:-1]  # every JSON object ends in "}", so this always breaks it
            break
    t["stream"] = _dump(chunks)
    return t


def _no_done(t: dict) -> dict:
    t["stream"] = _dump([c for c in _chunks(t["stream"]) if not isinstance(c, str)])
    return t


def _merged_calls(t: dict) -> dict:
    """Two parallel calls are written under index 0 (vLLM #42696 class)."""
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


def _repeat(key: str):
    def edit(chunks: list) -> None:
        first = {tc["index"]: tc for _, tc in _first_deltas(chunks)}
        for chunk in chunks:
            for tc in _call_deltas(chunk):
                if key == "id":
                    tc["id"] = first[tc["index"]]["id"]
                else:
                    tc["function"]["name"] = first[tc["index"]]["function"]["name"]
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
        for at, tc in reversed(_first_deltas(chunks)):  # last first, so earlier positions stay valid
            if key == "function":
                _after(chunks, at, {"index": tc["index"], "function": tc.pop("function")})
            elif key == "name":
                _after(chunks, at, {"index": tc["index"], "function": {"name": tc["function"].pop("name")}})
            else:
                _after(chunks, at, {"index": tc["index"], "id": tc.pop("id"), "function": {"arguments": ""}})
    return edit


def _interleave(chunks: list) -> None:
    """The chunks of call 0 and call 1 alternate; each call's own chunks keep their order."""
    places = [at for at, chunk in enumerate(chunks) if _call_deltas(chunk)]
    by_index = [[chunks[at] for at in places if _call_deltas(chunks[at])[0]["index"] == index] for index in (0, 1)]
    mixed = [chunk for pair in zip(*by_index) for chunk in pair]
    mixed += by_index[0][len(by_index[1]):] + by_index[1][len(by_index[0]):]
    for at, chunk in zip(places, mixed):
        chunks[at] = chunk


def _no_role(chunks: list) -> None:
    for chunk in chunks:
        for choice in chunk.get("choices") or [] if isinstance(chunk, dict) else []:
            choice["delta"].pop("role", None)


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

FAULTS = {
    **{name: fault for name, (_, fault) in COMPAT_FAULTS.items()},
    "markup-in-content": _markup_in_content,
    "args-truncated": _args_truncated,
    "no-done": _no_done,
    "merged-calls": _merged_calls,
    "args-as-object": _args_as_object,
    "wrong-finish-reason": _wrong_finish_reason,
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


def make_server(directory: Path, fault: str | None = None, port: int = 0) -> ThreadingHTTPServer:
    if fault is not None and fault not in FAULTS:
        raise ValueError(f"unknown fault {fault!r}; choose from {sorted(FAULTS)}")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            try:
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            except (json.JSONDecodeError, ValueError):
                return self._send(400, "application/json", '{"error": {"message": "body is not JSON"}}')
            transcript = load_transcript(directory, self.headers.get("X-Parity-Fixture", ""), fault)
            if not self.path.endswith("/chat/completions") or transcript is None:
                return self._send(404, "application/json", '{"error": {"message": "no transcript for this fixture"}}')
            if request.get("stream"):
                self._send(200, "text/event-stream", transcript["stream"])
            else:
                self._send(200, "application/json", json.dumps(transcript["nonstream"]))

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

    def __init__(self, directory: Path, fault: str | None = None):
        self.server = make_server(directory, fault)

    def __enter__(self) -> str:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
