"""Property tests for the stream checker: each test states one claim and hypothesis tries it on generated streams.

The default run uses the same examples every time. To search wider:

    HYPOTHESIS_PROFILE=explore uv run pytest tests/test_properties.py
"""

import asyncio
import copy
import json
import os
import sys
from pathlib import Path

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from endpoint_parity import runner, sse, zoo
from endpoint_parity.checks import Attempt, evaluate
from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load_dir

settings.register_profile("default", deadline=None, max_examples=100, derandomize=True, database=None)
settings.register_profile("explore", deadline=None, max_examples=3000, database=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))

# A property that runs once per saved stream or per fault gets fewer examples each: 10 by default, 60 in the explore profile.
EACH = settings(max_examples=max(10, settings.default.max_examples // 50))
TRANSCRIPTS = Path(__file__).parent.parent / "zoo" / "transcripts"
FIXTURES = {fx.id: fx for fx in load_dir(CORE)}
RECORDED = [(directory.name, path.stem, zoo.load_transcript(directory, path.stem)["stream"])
            for directory in sorted(TRANSCRIPTS.iterdir()) for path in sorted(directory.glob("*.json"))]

TEXT = st.text(max_size=40)  # any Unicode, including line breaks, "data:" and U+2028
NAME = st.from_regex(r"[a-z_]{1,12}", fullmatch=True)
ARGUMENTS = st.dictionaries(st.text(max_size=8), st.one_of(st.integers(-10**6, 10**6), TEXT, st.booleans(), st.none()),
                            max_size=3).map(lambda value: json.dumps(value, ensure_ascii=False))
CALLS = st.lists(st.tuples(NAME, ARGUMENTS), max_size=3)


def pieces(draw, text: str, least: int = 1) -> list[str]:
    """`text` cut at random places; an empty piece is allowed, as an empty delta is."""
    cuts = sorted(draw(st.lists(st.integers(0, len(text)), min_size=least - 1, max_size=5)))
    return [text[a:b] for a, b in zip([0] + cuts, cuts + [len(text)])]


def chunk(delta: dict, finish=None, index: int = 0) -> dict:
    return {"id": "x", "object": "chat.completion.chunk", "choices": [{"index": index, "delta": delta, "finish_reason": finish}]}


def message(content: str, calls: list) -> dict:
    """What a correct client rebuilds."""
    out = {"role": "assistant", "content": content or None}
    if calls:
        out["tool_calls"] = [{"index": i, "id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": args}}
                             for i, (name, args) in enumerate(calls)]
    return out


def varied(draw, chunks: list) -> list:
    """The same message in the other layouts servers use: two deltas in one chunk, and the finish on the last one."""
    out = []
    for item in chunks:
        new, old = item["choices"][0]["delta"], out[-1]["choices"][0]["delta"] if out else None
        calls, before = new.get("tool_calls"), (old or {}).get("tool_calls")
        joins = old is not None and out[-1]["choices"][0]["finish_reason"] is None and (
            (set(new) == {"content"} and set(old) == {"role", "content"})  # text on the chunk that carries the role
            or (set(new) == {"tool_calls"} and set(old) == {"content"})  # text and a call in one delta
            or (set(new) == {"tool_calls"} and before and before[-1]["index"] != calls[0]["index"]))  # two calls in one delta
        if joins and draw(st.booleans()):
            if calls:
                old["tool_calls"] = (before or []) + calls
            else:
                old["content"] += new["content"]
        elif not new and len(out) > 1 and draw(st.booleans()):
            out[-1]["choices"][0]["finish_reason"] = item["choices"][0]["finish_reason"]  # no empty last delta
        else:
            out.append(item)
    return out


@st.composite
def streams(draw, calls=CALLS, least: int = 1, layouts: bool = False):
    """(content, calls, chunks): one message cut into deltas at random places; with `layouts`, also packed differently."""
    content, made = draw(TEXT), draw(calls)
    chunks = [chunk({"role": "assistant", "content": ""})]
    chunks += [chunk({"content": piece}) for piece in pieces(draw, content)]
    for i, (name, args) in enumerate(made):
        first, *rest = pieces(draw, args, least)
        chunks.append(chunk({"tool_calls": [{"index": i, "id": f"call_{i}", "type": "function",
                                             "function": {"name": name, "arguments": first}}]}))
        chunks += [chunk({"tool_calls": [{"index": i, "function": {"arguments": piece}}]}) for piece in rest]
    chunks.append(chunk({}, "tool_calls" if made else "stop"))
    if layouts:
        chunks = varied(draw, chunks)
    if draw(st.booleans()):
        chunks.append({"id": "x", "object": "chat.completion.chunk", "choices": [], "usage": {"total_tokens": 3}})
    return content, made, chunks


def plain(chunks: list, ensure_ascii: bool = True) -> str:
    return "".join("data: " + json.dumps(c, ensure_ascii=ensure_ascii) + "\n\n" for c in chunks) + "data: [DONE]\n\n"


def rules(result) -> list[str]:
    return [v.rule for v in result.violations]


@given(streams(layouts=True), st.booleans())
def test_a_message_reassembles_the_same_however_it_is_cut_into_deltas(stream, ensure_ascii):
    content, calls, chunks = stream
    result = sse.reassemble(plain(chunks, ensure_ascii))
    assert result.message == message(content, calls)
    assert rules(result) == [] and result.error is None
    assert result.finish_reason == ("tool_calls" if calls else "stop")


def resplit(draw, raw: str) -> str:
    """A recorded stream with some deltas cut in two and some neighbouring content deltas joined."""
    out = []
    for item in zoo._chunks(raw):
        choice = (item.get("choices") or [None])[0] if isinstance(item, dict) else None
        delta = (choice or {}).get("delta") or {}
        entries = delta.get("tool_calls") or []
        text = delta.get("content")
        args = (entries[0].get("function") or {}).get("arguments") if len(entries) == 1 else None
        last = out[-1]["choices"][0] if out and isinstance(out[-1], dict) and out[-1].get("choices") else None
        if (isinstance(text, str) and set(delta) == {"content"} and last and set(last["delta"]) == {"content"}
                and isinstance(last["delta"]["content"], str) and last["finish_reason"] is None and draw(st.booleans())):
            last["delta"]["content"] += text  # joined with the delta before it
            last["finish_reason"] = choice.get("finish_reason")
            continue
        which = "content" if isinstance(text, str) and len(text) > 1 else "arguments" if isinstance(args, str) and len(args) > 1 else None
        if which is None or not draw(st.booleans()):
            out.append(item)
            continue
        whole = text if which == "content" else args
        at = draw(st.integers(1, len(whole) - 1))
        first, second = copy.deepcopy(item), copy.deepcopy(item)
        second.pop("usage", None)
        first["choices"][0]["finish_reason"] = None  # the finish stays on the later half
        if which == "content":
            first["choices"][0]["delta"]["content"] = whole[:at]
            first["choices"][0]["delta"].pop("tool_calls", None)  # a call in the same delta moves to the later half
            second["choices"][0]["delta"] = {"content": whole[at:], **({"tool_calls": entries} if entries else {})}
        else:
            first["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = whole[:at]
            second["choices"][0]["delta"] = {"tool_calls": [{"index": entries[0]["index"], "function": {"arguments": whole[at:]}}]}
        out += [first, second]
    return zoo._dump(out)


EVERY_STREAM = pytest.mark.parametrize("recorded", RECORDED, ids=[f"{d}/{name}" for d, name, _ in RECORDED])


@EVERY_STREAM
@EACH
@given(st.data())
def test_a_recorded_stream_reassembles_the_same_when_its_deltas_are_cut_again(recorded, data):
    _, _, raw = recorded
    before, after = sse.reassemble(raw), sse.reassemble(resplit(data.draw, raw))
    assert (after.message, after.finish_reason, after.error) == (before.message, before.finish_reason, before.error)
    assert rules(after) == rules(before)


@st.composite
def framed(draw, chunks: list) -> str:
    """The same events written the other ways the event-stream format allows."""
    end = draw(st.sampled_from(["\n", "\r\n", "\r"]))
    out = []
    for item in [*chunks, "[DONE]"]:
        out += draw(st.lists(st.sampled_from([": ping", ":", "event: message", "id: 7", "retry: 100", "unknown"]), max_size=2))
        text = item if isinstance(item, str) else json.dumps(item, indent=draw(st.sampled_from([None, 1])),
                                                              ensure_ascii=draw(st.booleans()))
        space = draw(st.sampled_from(["", " "]))
        out += ["data:" + space + line for line in text.split("\n")]
        out += [""] * draw(st.integers(1, 2))
    return draw(st.sampled_from(["", "\ufeff"])) + end.join(out) + end  # a byte order mark at the start is ignored


@given(st.data())
def test_framing_does_not_change_the_result(data):
    content, calls, chunks = data.draw(streams())
    raw = data.draw(framed(chunks))
    assert [e if e == "[DONE]" else json.loads(e) for e in sse.data_events(raw)] == [*chunks, "[DONE]"]
    result = sse.reassemble(raw)
    assert result.message == message(content, calls) and rules(result) == []


def byte_cuts(data, body: bytes) -> list[int]:
    """Random cut positions, and always some in the middle of a character when the text has one of several bytes."""
    inside = [at for at, byte in enumerate(body) if byte & 0xC0 == 0x80]
    forced = data.draw(st.lists(st.sampled_from(inside), min_size=1, max_size=4)) if inside else []
    return sorted(data.draw(st.lists(st.integers(0, len(body)), max_size=8)) + forced)


@EVERY_STREAM
@EACH
@given(st.data())
def test_the_runner_reads_the_same_stream_however_the_bytes_arrive(recorded, data):
    _, _, raw = recorded
    body = raw.encode("utf-8")
    cuts = byte_cuts(data, body)

    async def parts():
        for a, b in zip([0] + cuts, cuts + [len(body)]):
            yield body[a:b]

    async def go():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=parts()))
        async with httpx.AsyncClient(transport=transport) as client:
            return await runner._send(client, "http://x/v1/chat/completions", {}, FIXTURES["plain-chat"], "m", "stream", 5.0)

    assert asyncio.run(go()).raw == raw


def test_some_saved_streams_have_characters_of_several_bytes():
    """Without them the property above would never cut inside a character."""
    assert sum(any(byte & 0xC0 == 0x80 for byte in raw.encode("utf-8")) for _, _, raw in RECORDED) >= 10


def test_an_event_without_its_blank_line_is_not_read():
    """The event-stream format drops it, and so do the clients; the checker then says what is missing."""
    last = chunk({"role": "assistant", "content": "hi"}, "stop")
    whole = "data: " + json.dumps(last) + "\n\ndata: [DONE]\n\n"
    assert rules(sse.reassemble(whole)) == []
    assert sse.data_events(whole[:-1]) == [json.dumps(last)] and rules(sse.reassemble(whole[:-1])) == ["S002"]
    assert rules(sse.reassemble("data: " + json.dumps(last) + "\n")) == ["S002", "S008"]
    assert sse.data_events("data: [DONE]") == []  # not even a line end


def test_a_data_line_without_a_colon_is_an_empty_event():
    """openai-python reads it as an event with empty data and fails on it; the checker reports it."""
    assert sse.data_events("data\n\n") == [""]
    assert rules(sse.reassemble("data\n\n" + plain([chunk({"role": "assistant", "content": "hi"}, "stop")]))) == ["S001"]


def call(index: int, name=None, arguments: str = "", **more) -> dict:
    return {"index": index, **more, "function": {**({"name": name} if name else {}), "arguments": arguments}}


ROLE = chunk({"role": "assistant", "content": ""})


def test_shapes_the_generated_streams_cannot_show():
    """Each line was checked by breaking the branch of the checker it names."""
    done = chunk({"tool_calls": [call(0, "f", "{}", id="a", type="function")]}, "tool_calls")
    late = sse.reassemble(plain([ROLE, done, chunk({"tool_calls": [call(0, arguments="x")]})]))
    assert rules(late) == ["S007"]  # tool-call data after the finish, not only content
    names = sse.reassemble(plain([ROLE, chunk({"tool_calls": [call(0, "f", "{}")]}), chunk({"tool_calls": [call(0, "g", "{}")]}),
                                  chunk({}, "tool_calls")]))
    assert "S009" in rules(names)  # a second name under one index, with no id to tell the calls apart
    other = sse.reassemble(plain([ROLE, chunk({"content": "a"}), chunk({"content": "ZZ"}, index=1), chunk({}, "stop")]))
    assert other.message["content"] == "a" and rules(other) == []  # another choice is not part of this message
    packed = sse.reassemble(plain([ROLE, chunk({"tool_calls": [call(0, "f", "{", id="a", type="function")]}),
                                   chunk({"tool_calls": [call(0, arguments="}"), call(1, "g", "{}", id="b", type="function")]}),
                                   chunk({}, "tool_calls")]))
    assert [c["function"] for c in packed.message["tool_calls"]] == [{"name": "f", "arguments": "{}"}, {"name": "g", "arguments": "{}"}]
    assert rules(packed) == []  # the end of one call and the start of the next in one delta is allowed


LATE_ID = [ROLE, chunk({"tool_calls": [{"index": 0, "type": "function", "function": {"name": "f", "arguments": ""}}]}),
           chunk({"tool_calls": [{"index": 0, "id": "a", "function": {"arguments": "{}"}}]}), chunk({}, "tool_calls")]
NO_FUNCTION = [ROLE, chunk({"tool_calls": [{"index": 0, "id": "a", "type": "function"}]}),
               chunk({"tool_calls": [call(0, "f", "{}")]}), chunk({}, "tool_calls")]
NAME_ONLY = [ROLE, chunk({"tool_calls": [{"index": 0, "id": "a", "type": "function", "function": {"name": "f"}}]}),
             chunk({"tool_calls": [call(0, arguments="{}")]}), chunk({}, "tool_calls")]
ONE_CHUNK = [chunk({"role": "assistant", "content": "hi"}, "stop")]
# "function": null is read as "not sent" (a C004 warning), on a first delta, a later one, or the second call's first.
NULL_FUNCTION = [ROLE, chunk({"tool_calls": [{"index": 0, "id": "a", "type": "function", "function": None}]}),
                 chunk({"tool_calls": [call(0, "f", "{}")]}), chunk({}, "tool_calls")]
NULL_LATER = [ROLE, chunk({"tool_calls": [call(0, "f", "{", id="a", type="function")]}), chunk({"tool_calls": [{"index": 0, "function": None}]}),
              chunk({"tool_calls": [call(0, arguments="}")]}), chunk({}, "tool_calls")]
NULL_SECOND = [ROLE, chunk({"tool_calls": [call(0, "f", "{}", id="a", type="function")]}),
               chunk({"tool_calls": [{"index": 1, "id": "b", "type": "function", "function": None}]}),
               chunk({"tool_calls": [call(1, "g", "{}")]}), chunk({}, "tool_calls")]
BODY_OF_ONE_CALL = {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
    "role": "assistant", "content": None, "tool_calls": [{"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}}]}}]}


NULL_DELTA = [ROLE, chunk({"content": "hi"}), {"id": "x", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": None, "finish_reason": "stop"}]}]


@pytest.mark.parametrize("fault", sorted(zoo.FAULTS))
@pytest.mark.parametrize("shape", [LATE_ID, NO_FUNCTION, NAME_ONLY, ONE_CHUNK, NULL_FUNCTION, NULL_LATER, NULL_SECOND, NULL_DELTA],
                         ids=["late-id", "no-function", "name-only", "one-chunk", "null-function", "null-later", "null-second", "null-delta"])
def test_no_fault_crashes_on_a_legal_stream_in_an_unusual_layout(fault, shape):
    """A server may send the id, the name or the arguments on a later delta, or everything in one chunk."""
    out = zoo.FAULTS[fault]({"stream": plain(copy.deepcopy(shape)), "nonstream": copy.deepcopy(BODY_OF_ONE_CALL)})
    sound(sse.reassemble(out["stream"]))


def test_faults_on_unusual_layouts_do_what_their_name_says():
    whole = sse.reassemble(zoo.LEGAL["whole-calls"]({"stream": plain(copy.deepcopy(LATE_ID))})["stream"])
    assert whole.message["tool_calls"][0]["id"] == "a" and rules(whole) == []  # the late id moves along with the arguments
    named = sse.reassemble(zoo.LEGAL["whole-calls"]({"stream": plain(copy.deepcopy(NO_FUNCTION))})["stream"])
    assert named.message["tool_calls"][0]["function"] == {"name": "f", "arguments": "{}"} and rules(named) == []  # and a late name
    untyped = [ROLE, chunk({"tool_calls": [call(0, "f", id="a")]}), chunk({"tool_calls": [call(0, arguments="{}", type="function")]}),
               chunk({}, "tool_calls")]
    assert '"type": "function"' in zoo._dump(zoo._chunks(zoo.LEGAL["whole-calls"]({"stream": plain(untyped)})["stream"])[1:2])  # and a late type
    broken = sse.reassemble(zoo.FAULTS["bad-json"]({"stream": plain(copy.deepcopy(ONE_CHUNK))})["stream"])
    assert rules(broken) == ["S001"] and broken.message["content"] == "hi"  # nothing but the rule it is named for
    after = sse.reassemble(zoo.FAULTS["content-after-finish"]({"stream": plain(copy.deepcopy(ONE_CHUNK))})["stream"])
    assert rules(after) == ["S007"]
    two = {"id": "x", "object": "chat.completion.chunk", "choices": [
        {"index": 0, "delta": {"content": "ab"}, "finish_reason": None}, {"index": 1, "delta": {"content": "Q"}, "finish_reason": "stop"}]}
    raw = plain([ROLE, two, chunk({"content": "c"}, "stop")])
    assert zoo.LEGAL["one-character-deltas"]({"stream": raw})["stream"].count('"Q"') == 1  # the other choice is not repeated
    assert rules(sse.reassemble(zoo.FAULTS["content-after-finish"]({"stream": raw})["stream"])) == ["S007"]  # after choice 0's finish
    multi = "data: {\r\ndata: " + json.dumps(ONE_CHUNK[0])[1:] + "\r\n\r\ndata: [DONE]\r\n\r\n"  # one event on two lines
    assert sse.data_events(zoo.LEGAL["crlf"]({"stream": multi})["stream"]) == sse.data_events(multi)


KEYS = ["choices", "delta", "tool_calls", "index", "id", "type", "function", "name", "arguments", "content", "role",
        "finish_reason", "error", "object", "usage", "message"]
JSON = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False, allow_infinity=False), st.text(max_size=8),
              st.sampled_from(["function", "assistant", "chat.completion.chunk", "stop", "tool_calls", "{}", ""])),
    lambda inner: st.one_of(st.lists(inner, max_size=3), st.dictionaries(st.sampled_from(KEYS), inner, max_size=5)),
    max_leaves=12)


def sound(result) -> None:
    """What every result must look like, whatever the stream was."""
    assert all(rule in sse.RULES and sse.describe(rule) for rule in rules(result))
    assert isinstance(result.message.get("content"), (str, type(None)))
    for call in result.message.get("tool_calls") or []:
        assert isinstance(call["index"], int) and isinstance(call["function"]["arguments"], str)
        assert isinstance(call["id"], (str, type(None))) and isinstance(call["function"]["name"], (str, type(None)))
    assert isinstance(result.finish_reason, (str, type(None)))


def judged(raw: str) -> None:
    for fixture in ("plain-chat", "tool-parallel"):
        verdicts = evaluate(FIXTURES[fixture], {"stream": Attempt(fixture, "stream", 200, raw)})
        assert verdicts and all(v.outcome in ("pass", "warn", "fail", "inconclusive", "skipped") for v in verdicts)


@given(st.text())
def test_no_text_crashes_the_checker(raw):
    sound(sse.reassemble(raw))
    judged(raw)


@given(st.lists(JSON, max_size=6))
def test_no_json_crashes_the_checker(events):
    raw = plain(events)
    sound(sse.reassemble(raw))
    judged(raw)


def paths(value, here=()):
    yield here
    for key, inner in (value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()):
        yield from paths(inner, here + (key,))


@given(streams(layouts=True), st.data())
def test_one_wrong_value_anywhere_does_not_crash_the_checker(stream, data):
    _, _, chunks = stream
    where = data.draw(st.sampled_from(sorted(paths(chunks), key=repr)[1:]))
    target = chunks
    for key in where[:-1]:
        target = target[key]
    target[where[-1]] = data.draw(JSON)
    raw = plain(chunks)
    sound(sse.reassemble(raw))
    judged(raw)


@given(streams(layouts=True), st.data())
def test_a_stream_cut_short_is_reported_and_keeps_what_arrived(stream, data):
    content, calls, chunks = stream
    events = [json.dumps(c) for c in chunks] + ["[DONE]"]
    kept = data.draw(st.integers(0, len(events) - 1))
    result = sse.reassemble("".join(f"data: {event}\n\n" for event in events[:kept]))
    finished = any(c["choices"] and c["choices"][0]["finish_reason"] for c in chunks[:kept])
    assert [r for r in rules(result) if r.startswith("S")] == ["S002"] + ([] if finished else ["S008"])
    assert (content or "").startswith(result.message["content"] or "")
    for got, (name, args) in zip(result.message.get("tool_calls") or [], calls):
        assert got["function"]["name"] == name and args.startswith(got["function"]["arguments"])


BODY = st.tuples(TEXT, CALLS).map(lambda pair: {"choices": [{"index": 0, "message": message(*pair),
                                                            "finish_reason": "tool_calls" if pair[1] else "stop"}]})


@given(BODY)
def test_the_zoo_streams_a_body_back_to_the_same_message(body):
    result = sse.reassemble(zoo.to_stream(body))
    assert result.message == body["choices"][0]["message"] and rules(result) == []


TWO_CALLS = st.lists(st.tuples(NAME, ARGUMENTS), min_size=2, max_size=3)


@pytest.mark.parametrize("fault", sorted(zoo.COMPAT_FAULTS))
@EACH
@given(streams(TWO_CALLS, least=2, layouts=True))
def test_a_compat_fault_warns_and_leaves_the_message_alone(fault, stream):
    content, calls, chunks = stream
    rule, apply = zoo.COMPAT_FAULTS[fault]
    result = sse.reassemble(apply({"stream": plain(chunks)})["stream"])
    assert set(rules(result)) == {rule}  # its own warning and no spec rule
    want = message(content, calls)
    for call in want["tool_calls"]:
        call["id"] = None if fault == "no-id" else call["id"]
        call["index"] += fault == "index-from-one"
    assert result.message == want and result.finish_reason == "tool_calls"


@pytest.mark.parametrize("fault", sorted(zoo.SPEC_FAULTS))
@EACH
@given(streams(TWO_CALLS, least=2, layouts=True))
def test_a_spec_fault_is_reported_as_its_rule(fault, stream):
    content, calls, chunks = stream
    rule, apply = zoo.SPEC_FAULTS[fault]
    result = sse.reassemble(apply({"stream": plain(chunks)})["stream"])
    assert rule in rules(result)
    assert [r for r in rules(result) if r.startswith("S") and r != rule] == []


@pytest.mark.parametrize("variation", sorted(zoo.LEGAL))
@EACH
@given(streams(TWO_CALLS, least=2, layouts=True))
def test_a_legal_variation_changes_nothing(variation, stream):
    content, calls, chunks = stream
    result = sse.reassemble(zoo.LEGAL[variation]({"stream": plain(chunks)})["stream"])
    assert result.message == message(content, calls) and rules(result) == [] and result.finish_reason == "tool_calls"


def test_one_character_deltas_keep_the_finish_on_the_last_one():
    """A server may put the finish reason on the chunk that carries the last text."""
    raw = plain([chunk({"role": "assistant", "content": ""}), chunk({"content": "abc"}, "stop")])
    result = sse.reassemble(zoo.LEGAL["one-character-deltas"]({"stream": raw})["stream"])
    assert (result.message["content"], result.finish_reason, rules(result)) == ("abc", "stop", [])


@given(streams(TWO_CALLS, least=2, layouts=True))
def test_arguments_of_two_calls_glued_under_one_index_are_a_failure(stream):
    """The second call's deltas arrive under the first call's index, with no id and no name of their own."""
    _, calls, chunks = stream
    raw = zoo.FAULTS["calls-glued"]({"stream": plain(chunks)})["stream"]
    result = sse.reassemble(raw)
    assert len(result.message["tool_calls"]) == len(calls) - 1
    assert result.message["tool_calls"][0]["function"]["arguments"] == calls[0][1] + calls[1][1]
    assert "S009" not in rules(result)  # no second id or name arrives, so only the joined arguments give it away
    for finish in ("tool_calls", "length"):  # two values in a row are not what a cut-off answer looks like
        raw = raw.replace('"finish_reason": "tool_calls"', f'"finish_reason": "{finish}"')
        verdicts = evaluate(FIXTURES["tool-parallel"], {"stream": Attempt("tool-parallel", "stream", 200, raw)})
        assert ("tool.arguments_invalid_json", "fail") in {(v.check, v.outcome) for v in verdicts}


def test_every_zoo_fault_changes_a_saved_transcript_and_the_checker_reacts_as_it_should():
    import importlib.util
    spec = importlib.util.spec_from_file_location("zoo_matrix", Path(__file__).parent.parent / "tools" / "zoo_matrix.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = module.matrix()
    assert sorted(fault for fault, *_ in rows) == sorted(zoo.FAULTS) and len(rows) == 32
    assert [(fault, changed, right) for fault, _, changed, right in rows if changed == 0 or right != changed] == []
    findings = (Path(__file__).parent.parent / "docs" / "week7-findings.md").read_text(encoding="utf-8")
    assert module.table(rows) in findings  # the document shows these numbers, so it cannot go stale


@pytest.mark.parametrize("fault, rule", [("id-late", "C008"), ("name-late", "C006"), ("no-function-key", "C004")])
def test_a_fault_on_calls_that_start_in_one_delta_adds_only_its_own_warning(fault, rule):
    both = [ROLE, chunk({"tool_calls": [call(i, name, "{}", id=name, type="function") for i, name in enumerate("fgh")]}),
            chunk({}, "tool_calls")]
    assert rules(sse.reassemble(plain(both))) == []
    result = sse.reassemble(zoo.FAULTS[fault]({"stream": plain(both)})["stream"])
    assert set(rules(result)) == {rule}  # not also "the calls are interleaved", and the three keep their order
    assert [c["function"] for c in result.message["tool_calls"]] == [{"name": name, "arguments": "{}"} for name in "fgh"]


def test_the_tail_of_one_call_under_the_next_index_fails_both_calls():
    """vLLM issue 42696: under load, the end of call 0's arguments was sent at the start of call 1's."""
    one, two = '{"city": "Paris"}', '{"city": "Tokyo"}'
    raw = plain([ROLE, chunk({"tool_calls": [call(0, "get_weather", one, id="a", type="function")]}),
                 chunk({"tool_calls": [call(1, "get_weather", two, id="b", type="function")]}), chunk({}, "tool_calls")])
    leaked = zoo.FAULTS["tail-leaked"]({"stream": raw})["stream"]
    result = sse.reassemble(leaked)
    assert [c["function"]["arguments"] for c in result.message["tool_calls"]] == [one[:-1], "}" + two]
    assert rules(result) == []  # each delta is well formed: only the joined arguments show it
    for finish in ("tool_calls", "length"):
        verdicts = evaluate(FIXTURES["tool-parallel"], {"stream": Attempt("tool-parallel", "stream", 200, leaked.replace(
            '"finish_reason": "tool_calls"', f'"finish_reason": "{finish}"'))})
        fails = [v.detail for v in verdicts if (v.check, v.outcome) == ("tool.arguments_invalid_json", "fail")]
        assert len(fails) == 2  # also with "length": max_tokens stops the last call, never one that another call follows
    cut = plain([ROLE, chunk({"tool_calls": [call(0, "get_weather", one, id="a", type="function")]}),
                 chunk({"tool_calls": [call(1, "get_weather", two[:-5], id="b", type="function")]}), chunk({}, "length")])
    verdicts = evaluate(FIXTURES["tool-parallel"], {"stream": Attempt("tool-parallel", "stream", 200, cut)})
    assert [v.outcome for v in verdicts if v.check == "tool.arguments_invalid_json"] == ["inconclusive"]  # the last call may be cut off


@given(st.dictionaries(st.text(max_size=5), st.recursive(st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False, allow_infinity=False), TEXT),
                                                         lambda inner: st.lists(inner, max_size=2), max_leaves=4), max_size=3), st.data())
def test_only_a_start_of_valid_json_counts_as_cut_off(value, data):
    from endpoint_parity.checks import cut_off
    whole = json.dumps(value, ensure_ascii=data.draw(st.booleans()))
    for stop in range(len(whole)):  # every place max_tokens can stop it
        assert cut_off(whole[:stop]), whole[:stop]
    for text, want in ((whole + whole, False), ("}" + whole, False), (whole + " x", False), (whole + "}", False)):
        assert cut_off(text) is want, text
    for text in ("1.", "-", "1e", '{"a": tru', '{"a": 1,', "[1, ", '"\\', ""):  # a number, a word, a member and an escape cut short
        assert cut_off(text), text
    for word in ("true", "false", "null"):
        for stop in range(1, len(word)):
            assert cut_off('{"a": ' + word[:stop]) and cut_off("[" + word[:stop]), word[:stop]
    for text in ('{"a": NaN', "[-Infinity", "NaN", '{"a": N', '{"a": tx'):  # Python reads NaN and Infinity; JSON has neither
        assert not cut_off(text), text


def test_the_detection_table_wants_the_named_check():
    import importlib.util
    spec = importlib.util.spec_from_file_location("zoo_matrix", Path(__file__).parent.parent / "tools" / "zoo_matrix.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.reacts("markup-in-content", set(), {("stream", "tool.markup_in_content", "fail")})
    assert not module.reacts("markup-in-content", set(), {("stream", "tool.required_missing", "fail")})  # another failure is not it
    warned = {("stream", "stream.C007", "warn")}
    assert module.reacts("no-id", set(), warned) and not module.reacts("no-id", set(), warned | {("stream", "stream.S009", "fail")})
    assert module.reacts("crlf", warned, warned) and not module.reacts("crlf", set(), warned)  # a legal variation adds nothing, not even a warning


def test_only_one_space_after_the_colon_belongs_to_the_format():
    assert sse.data_events("data:  x \n\ndata:y\n\n") == [" x ", "y"]



def test_interleaving_leaves_a_third_call_and_a_stream_it_cannot_mix_alone():
    def head(i, args=""):
        return call(i, "fgh"[i], args, id="fgh"[i], type="function")
    packed = [ROLE, chunk({"tool_calls": [head(0), head(1), head(2)]})] + [
        chunk({"tool_calls": [call(i, arguments=args)]}) for i, args in enumerate(['{"a": 1}', '{"b": [1, 2]}', "{}"])] + [chunk({}, "tool_calls")]
    between = [ROLE, chunk({"tool_calls": [head(0, "{")]}), chunk({"tool_calls": [head(1, "{")]}), chunk({"tool_calls": [head(2, "{}")]}),
               chunk({"tool_calls": [call(0, arguments="}")]}), chunk({"tool_calls": [call(1, arguments="}")]}), chunk({}, "tool_calls")]
    for stream in (packed, between):
        clean = sse.reassemble(plain(stream))
        mixed = sse.reassemble(zoo.FAULTS["interleaved"]({"stream": plain(stream)})["stream"])
        assert mixed.message == clean.message and set(rules(mixed)) == {"C009"}  # no call lost or doubled
    whole = plain([ROLE, chunk({"tool_calls": [head(0, "{}"), head(1, "{}")]}), chunk({}, "tool_calls")])
    assert sse.data_events(zoo.FAULTS["interleaved"]({"stream": whole})["stream"]) == sse.data_events(zoo._dump(zoo._chunks(whole)))  # nothing to mix: unchanged


def test_a_byte_order_mark_is_dropped_only_at_the_start():
    mark = chr(0xFEFF)
    raw = plain([chunk({"role": "assistant", "content": mark + "a" + mark}), chunk({}, "stop")], ensure_ascii=False)
    assert sse.reassemble(mark + raw).message["content"] == mark + "a" + mark


def _deep_parses() -> bool:
    try:
        json.loads("[" * 100000 + "]" * 100000)
    except RecursionError:
        return False
    return True


DEEP_PARSES = _deep_parses()  # CPython 3.14.4 reads 100,000 nested lists; 3.10.21 and 3.14.7 raise RecursionError


@pytest.mark.skipif(not hasattr(sys, "get_int_max_str_digits"), reason="this Python (before 3.10.7) reads numbers of any length")
def test_nan_is_not_json_and_a_value_too_large_for_this_parser_is_no_crash():
    def stream_of(arguments, finish="tool_calls"):
        raw = plain([ROLE, chunk({"tool_calls": [call(0, "get_weather", arguments, id="a", type="function")]}), chunk({}, finish)])
        return [(v.check, v.outcome) for v in evaluate(FIXTURES["tool-auto"], {"stream": Attempt("tool-auto", "stream", 200, raw)})]
    assert ("tool.arguments_invalid_json", "fail") in stream_of('{"city": NaN}')  # JSON.parse in a client rejects it
    assert ("tool.arguments_invalid_json", "fail") in stream_of('{"city": NaN', "length")  # and it is not the start of valid JSON
    for huge in ['{"city": "Paris", "n": ' + "1" * 5000 + "}"] + ([] if DEEP_PARSES else ['{"city": ' + "[" * 100000 + "]" * 100000 + "}"]):
        assert ("tool.arguments_invalid_json", "inconclusive") in stream_of(huge)  # valid JSON that Python refuses: not the server's fault
    assert not [v for v in stream_of('{"city": ' + "[" * 100000 + "]" * 100000 + "}") if v[1] == "fail"]  # read or not, never the server's fault
    assert rules(sse.reassemble('data: {"id": "x", "object": "chat.completion.chunk", "choices": [], "n": NaN}\n\ndata: [DONE]\n\n'))[0] == "S001"
    for body in ('{"choices": [{"message": {"content": "hi", "n": Infinity}}]}', '{"choices": [], "n": ' + "1" * 5000 + "}"):
        verdicts = evaluate(FIXTURES["tool-auto"], {"nonstream": Attempt("tool-auto", "nonstream", 200, body)})
        assert [(v.check, v.outcome) for v in verdicts] == [("response.shape", "fail")]


def test_a_lost_closing_brace_shows_also_when_a_space_follows_it():
    spaced = plain([ROLE, chunk({"tool_calls": [call(0, "get_weather", '{"city": "Paris"} ', id="a", type="function")]}),
                    chunk({"tool_calls": [call(1, "get_weather", '{"city": "Tokyo"} ', id="b", type="function")]}), chunk({}, "tool_calls")])
    for fault, broken in (("tail-leaked", 2), ("args-truncated", 1)):
        raw = zoo.FAULTS[fault]({"stream": spaced, "nonstream": copy.deepcopy(BODY_OF_ONE_CALL)})["stream"]
        verdicts = evaluate(FIXTURES["tool-parallel"], {"stream": Attempt("tool-parallel", "stream", 200, raw)})
        assert [v.outcome for v in verdicts if v.check == "tool.arguments_invalid_json"] == ["fail"] * broken


@pytest.mark.skipif(not hasattr(sys, "get_int_max_str_digits"), reason="this Python (before 3.10.7) reads numbers of any length")
def test_a_number_too_long_for_python_does_not_stop_a_recording_or_the_cut_off_rule(tmp_path):
    from endpoint_parity import runner
    from endpoint_parity.checks import cut_off
    body = '{"choices": [], "n": ' + "1" * 5000 + "}"
    runner._record(tmp_path / "out", FIXTURES["tool-auto"], {"nonstream": Attempt("tool-auto", "nonstream", 200, body)})
    assert not (tmp_path / "out").exists()  # not saved, and no crash
    assert not cut_off("[" + "1" * 5000)  # a real start of JSON that this parser cannot read: not called cut off
    assert cut_off("[" * 100000) == DEEP_PARSES  # the same for nesting, on a Python that cannot read it


def invalid(raw: str, fixture: str = "tool-parallel") -> list[str]:
    """The outcomes of the arguments check for a stream, one per call that has one."""
    return [v.outcome for v in evaluate(FIXTURES[fixture], {"stream": Attempt(fixture, "stream", 200, raw)}) if v.check == "tool.arguments_invalid_json"]


def test_a_lost_closing_brace_shows_also_when_the_space_after_it_is_a_delta_of_its_own():
    """A saved llama.cpp stream (tool-unicode-args) has a delta that is one space."""
    spaced = plain([ROLE, chunk({"tool_calls": [call(0, "get_weather", '{"city": "Paris"}', id="a", type="function")]}),
                    chunk({"tool_calls": [call(0, arguments=" ")]}),
                    chunk({"tool_calls": [call(1, "get_weather", '{"city": "Tokyo"}', id="b", type="function")]}),
                    chunk({"tool_calls": [call(1, arguments="\n")]}), chunk({}, "tool_calls")])
    assert invalid(zoo.FAULTS["tail-leaked"]({"stream": spaced})["stream"]) == ["fail", "fail"]
    assert invalid(zoo.FAULTS["args-truncated"]({"stream": spaced, "nonstream": copy.deepcopy(BODY_OF_ONE_CALL)})["stream"]) == ["fail"]


def test_the_call_that_may_be_cut_off_is_the_one_written_last_in_the_stream():
    def stream(*deltas):
        return plain([ROLE] + [chunk({"tool_calls": [d]}) for d in deltas] + [chunk({}, "length")])
    def head(i, args):
        return call(i, "get_weather", args, id="ab"[i] if i < 2 else "c", type="function")
    whole = '{"city": "Tokyo"}'
    assert invalid(stream(head(0, '{"city": "Pa'), head(1, whole), call(0, arguments="ri"))) == ["inconclusive"]  # interleaved: call 0 was being written
    assert invalid(stream(head(1, whole), head(0, '{"city": "Pa'))) == ["inconclusive"]  # index 1 arrived first
    assert invalid(stream(head(0, '{"city": '), head(1, whole[:-1]), call(0, arguments='"Paris"}'))) == ["fail"]  # call 1 lost its brace before call 0 ended
    assert invalid(stream(head(0, whole), head(1, whole[:-1]), head(2, whole[:-3]))) == ["fail", "inconclusive"]  # of three, only the last
    assert invalid(stream(head(1, whole), head(2, whole[:-3]))) == ["inconclusive"]  # indexes from 1: the place in the list counts, not the index
    body = {"choices": [{"index": 0, "finish_reason": "length", "message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "get_weather", "arguments": args}} for args in (whole[:-1], whole[:-3])]}}]}
    verdicts = evaluate(FIXTURES["tool-parallel"], {"nonstream": Attempt("tool-parallel", "nonstream", 200, json.dumps(body))})
    assert [v.outcome for v in verdicts if v.check == "tool.arguments_invalid_json"] == ["fail", "inconclusive"]  # no stream order: the last in the list


def test_faults_on_a_null_function_object_still_do_what_their_name_says():
    assert "S010" in rules(sse.reassemble(zoo.FAULTS["args-object-stream"]({"stream": plain(copy.deepcopy(NULL_FUNCTION))})["stream"]))
    leaked = sse.reassemble(zoo.FAULTS["tail-leaked"]({"stream": plain(copy.deepcopy(NULL_SECOND))})["stream"])
    assert [c["function"]["arguments"] for c in leaked.message["tool_calls"]] == ["{", "}{}"]
    packed = plain([ROLE, chunk({"tool_calls": [{"index": 0, "id": "a", "type": "function"}, {"index": 1, "id": "b", "type": "function"}]}),
                    chunk({"tool_calls": [call(0, "f", "{}")]}), chunk({"tool_calls": [call(1, "g", "{}")]}), chunk({}, "tool_calls")])
    assert zoo.FAULTS["name-late"]({"stream": packed})["stream"] == zoo._dump(zoo._chunks(packed))  # no name to move: the stream is left alone


def test_a_body_that_cannot_be_read_says_why_and_a_recording_survives_it(tmp_path):
    from endpoint_parity import runner
    def shape(body):
        return [v.detail for v in evaluate(FIXTURES["plain-chat"], {"nonstream": Attempt("plain-chat", "nonstream", 200, body)}) if v.check == "response.shape"]
    assert "NaN is not JSON" in shape('{"choices": [{"message": {"content": "hi"}}], "timings": {"x": NaN}}')[0]
    assert "no choices[0].message" in shape('{"choices": []}')[0]
    half = '{"choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "x' + chr(92) + 'ud83d"}}]}'
    assert shape(half) == []  # half a surrogate pair, escaped, is JSON
    runner._record(tmp_path, FIXTURES["plain-chat"], {"nonstream": Attempt("plain-chat", "nonstream", 200, half)})
    assert json.loads((tmp_path / "plain-chat.json").read_text(encoding="utf-8"))["nonstream"] == json.loads(half)
    runner._record(tmp_path / "deep", FIXTURES["plain-chat"], {"nonstream": Attempt("plain-chat", "nonstream", 200, "[" * 100000)})
    assert not (tmp_path / "deep").exists()
    try:
        sse.strict_json('{"city": "NaN", "n": NaN}')
    except json.JSONDecodeError as err:
        assert err.pos == 21  # the NaN outside the string


def test_a_null_choice_index_is_read_as_a_missing_one():
    stream = [ROLE, chunk({"content": "hi"}), chunk({}, "stop")]
    nulled = copy.deepcopy(stream)
    for c in nulled:
        c["choices"][0]["index"] = None
    assert sse.reassemble(plain(nulled)).message == sse.reassemble(plain(stream)).message == message("hi", [])
    assert zoo.FAULTS["content-after-finish"]({"stream": plain(nulled)})["stream"]  # the zoo reads it the same way
    for wrong in ([], "0", True, 0.0):
        odd = copy.deepcopy(stream)
        odd[1]["choices"][0]["index"] = wrong
        assert "S010" in [v.rule for v in sse.reassemble(plain(odd)).violations], wrong
