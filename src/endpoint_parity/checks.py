"""Checks: pure functions from (fixture, what the server sent) to verdicts. No network.

Outcomes, worst first:
  fail          the response is broken for a client, whatever the cause
  warn          legal, but risky for a client; stream.C* warnings name the client
  inconclusive  the model may simply have chosen this; not evidence of a server bug
  skipped       the request never got an answer (network, rate limit)
  pass
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation

from . import sse
from .fixture import Fixture

OUTCOMES = ("fail", "warn", "inconclusive", "skipped", "pass")

# Tool-call syntax of common model families. In `content` it means the server
# did not turn the model's call into structured `tool_calls`.
_MARKUP = re.compile(
    r"</?tool_call>|</?tool_calls>|<\|tool_call|<｜tool▁call|\[TOOL_CALLS\]|<function=|<\|python_tag\|>"
    # Harmony (gpt-oss): its markers, and the header a server leaves when it strips them.
    r"|<\|channel\|>|<\|message\|>|<\|call\|>|<\|constrain\|>|(?:^|\s)to=functions\."
)


@dataclass
class Attempt:
    fixture: str
    mode: str
    status: int | None = None
    raw: str = ""
    transport_error: str | None = None
    latency_ms: int = 0
    retries: int = 0


@dataclass
class Verdict:
    fixture: str
    mode: str  # "nonstream", "stream" or "both"
    check: str
    outcome: str
    detail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def schema_errors(value, schema: dict, path: str = "arguments") -> list[str]:
    """Check a value against the JSON Schema subset tool definitions use.

    shortcut: covers type, required, properties, items and enum only;
    switch to the jsonschema package when a fixture needs more.
    """
    types = {
        "object": dict, "array": list, "string": str, "boolean": bool,
        "integer": int, "number": (int, float), "null": type(None),
    }
    if not isinstance(schema, dict):
        return []
    expected = schema.get("type")
    # A list of types, as in ["string", "null"], accepts any of them.
    names = [n for n in (expected if isinstance(expected, list) else [expected]) if isinstance(n, str) and n in types]
    if names and not any(
        isinstance(value, types[n]) and not (n in ("integer", "number") and isinstance(value, bool)) for n in names
    ):
        return [f"{path}: expected {' or '.join(names)}, got {type(value).__name__}"]
    # A keyword of the wrong shape is skipped, like a malformed sub-schema: never a crash.
    if isinstance(schema.get("enum"), list) and value not in schema["enum"]:
        return [f"{path}: {value!r} is not one of {schema['enum']}"]
    errors = []
    if isinstance(value, dict):
        required, properties = schema.get("required"), schema.get("properties")
        for key in required if isinstance(required, list) else []:
            if key not in value:
                errors.append(f"{path}: missing required '{key}'")
        for key, sub in (properties if isinstance(properties, dict) else {}).items():
            if key in value:
                errors += schema_errors(value[key], sub, f"{path}.{key}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            errors += schema_errors(item, schema["items"], f"{path}[{i}]")
    return errors


def cut_off(text: str) -> bool:
    """Whether broken JSON is the start of valid JSON, which is what an answer stopped by max_tokens looks like.

    Two values in a row, or text that starts wrong, are not: more tokens would not have repaired them.
    It is decided by finishing the text: close the open string and brackets, and try the few things that can be missing between.
    """
    closers, quote, at, fix = [], False, 0, ""
    while at < len(text):
        ch = text[at]
        if quote and ch == "\\":
            size = 6 if text[at + 1:at + 2] == "u" else 2  # the length of the whole escape
            if at + size > len(text):  # the text stops inside it
                fix = "n" if at + 1 == len(text) else "0" * (at + size - len(text))
            at += size
            continue
        if quote:
            quote = ch != '"'
        elif ch == '"':
            quote = True
        elif ch in "{[":
            closers.append("}" if ch == "{" else "]")
        elif ch in "}]" and closers:
            closers.pop()  # a wrong or extra closer makes every attempt below fail
        at += 1
    start, end = text + fix + ('"' if quote else ""), "".join(reversed(closers))
    # nothing; a value or the rest of a number; a key's value; a member; the rest of true, false or null
    for missing in ("", "0", ":0", '"k":0', "e", "ue", "rue", "se", "lse", "alse", "l", "ll", "ull"):
        try:
            sse.strict_json(start + missing + end)
            return True
        except (ValueError, RecursionError):  # also a number or a nesting too large for this parser: not called cut off
            pass
    return False


def _message_checks(fx: Fixture, mode: str, message: dict, finish: str | None, last: int | None = None) -> list[Verdict]:
    """`last`: the place of the call that was being written when the answer ended; the last one when not given."""
    out: list[Verdict] = []

    def add(check: str, outcome: str, detail: str = "") -> None:
        out.append(Verdict(fx.id, mode, check, outcome, detail))

    content = message.get("content")
    content = content if isinstance(content, str) else ""
    calls = message.get("tool_calls")
    calls = [] if calls is None else calls  # only null is "no calls"; {} or "" is a wrong shape
    if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
        add("response.shape", "fail", f"tool_calls is not a list of objects: {json.dumps(calls)[:120]}")
        return out
    truncated = finish == "length"
    forced = fx.tool_choice == "required" or isinstance(fx.tool_choice, dict)
    markup = _MARKUP.search(content)
    if markup:
        # A call cut off by max_tokens is correctly left in content.
        add("tool.markup_in_content", "inconclusive" if truncated else "fail",
            f"content holds raw tool-call markup {markup.group(0)!r}: the call was not parsed into tool_calls"
            + (" (output hit max_tokens, the call may be unfinished)" if truncated else ""))

    names = []
    offered = {tool["function"]["name"] for tool in fx.tools}
    for i, call in enumerate(calls):
        fn = call.get("function")
        fn = {} if fn is None else fn
        if not isinstance(fn, dict):
            add("response.shape", "fail", f"call {i}: function is not an object")
            continue
        name = fn.get("name")
        names.append(name)
        if not isinstance(name, str) or not name.strip():
            add("tool.unknown_name", "fail", f"call {i}: the call has no usable name ({name!r})")
        elif name not in offered:
            # Under tool_choice auto, servers pass through whatever name the model wrote.
            add("tool.unknown_name", "fail" if forced else "inconclusive",
                f"call {i}: name {name!r} is not one of the offered tools")
        if not call.get("id"):
            add("tool.missing_id", "warn", f"call {i} has no id; clients cannot send its result back")
        args = fn.get("arguments")
        if not isinstance(args, str):
            add("tool.arguments_not_string", "fail",
                f"call {i}: arguments must be a JSON-encoded string, got {type(args).__name__}")
            continue
        try:
            parsed = sse.strict_json(args)
        except json.JSONDecodeError as err:
            cut = truncated and i == (len(calls) - 1 if last is None else last) and cut_off(args)  # max_tokens stops one call only
            add("tool.arguments_invalid_json", "inconclusive" if cut else "fail",
                f"call {i}: {err.msg} at {err.pos}" + (" (output hit max_tokens)" if cut else ""))
            continue
        except (ValueError, RecursionError) as err:  # Python's limits (4300 digits, nesting), not a fault of the arguments
            add("tool.arguments_invalid_json", "inconclusive", f"call {i}: this parser gave up: {type(err).__name__}: {str(err)[:120]}")
            continue
        if not isinstance(parsed, dict):
            add("tool.arguments_not_object", "fail" if forced else "inconclusive",
                f"call {i}: arguments decode to {type(parsed).__name__}, not an object")
            continue
        schema = fx.tool_schema(name) if isinstance(name, str) else None
        if schema:
            errors = schema_errors(parsed, schema)
            if errors:
                # Without constrained decoding a model can break the schema by itself.
                add("tool.arguments_schema", "inconclusive", f"call {i}: " + "; ".join(errors[:3]))

    # OpenAI and vLLM report "stop" when tool_choice names one function.
    named_stop = isinstance(fx.tool_choice, dict) and finish == "stop"
    if calls and finish not in ("tool_calls", "length", None) and not named_stop:
        add("finish_reason.mismatch", "warn",
            f"tool_calls present but finish_reason is {finish!r}")

    want = fx.expect["tool_call"]
    if want == "none" and calls:
        if not fx.tools:
            add("tool.unexpected_call", "fail", "a tool call was returned although no tools were offered")
        else:
            add("tool.unexpected_call", "inconclusive",
                f"expected a text answer, got a call to {names}; after a tool result this often means the result was rendered empty")
    elif want != "none" and not calls and not markup:
        if want == "required" and forced and not truncated:
            add("tool.required_missing", "fail", f"tool_choice {fx.tool_choice!r} forces a call; the server answered 200 without one, so it accepted the setting and ignored it")
        else:
            add("tool.not_called", "inconclusive", "the model did not call a tool")
    wanted_name = fx.expect.get("tool_name")
    named = isinstance(fx.tool_choice, dict)  # a named tool_choice allows calls to that tool only
    wrong = any(n != wanted_name for n in names) if named else wanted_name not in names
    if wanted_name and calls and wrong and all(isinstance(n, str) and n in offered for n in names):
        add("tool.wrong_name", "fail" if named else "inconclusive",
            f"expected a call to {wanted_name!r}{' and to no other tool' if named else ''}, got {names}")

    if not calls and not content.strip():
        # A reasoning model can spend its whole answer thinking, or stop right after.
        add("content.empty", "inconclusive", f"no content and no tool calls (finish_reason {finish!r})")
    needle = fx.expect.get("content_contains")
    if needle and not calls and needle not in content:
        add("content.missing_fact", "inconclusive", f"the answer does not mention {needle!r}")
    return out


def _parse_nonstream(fx: Fixture, attempt: Attempt) -> tuple[dict | None, str | None, list[Verdict]]:
    try:
        body = sse.strict_json(attempt.raw)
        choice = body["choices"][0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise TypeError("message is not an object")
        return message, choice.get("finish_reason"), []
    except (ValueError, RecursionError, KeyError, IndexError, TypeError) as err:
        # a body this parser cannot read (not JSON, NaN, a number of more than 4300 digits, nesting too deep) cannot be checked at all
        what = f"the body cannot be read as JSON ({type(err).__name__}: {str(err)[:80]})" if isinstance(err, (ValueError, RecursionError)) \
            else f"no choices[0].message in the body ({type(err).__name__})"
        detail = f"{what}: {attempt.raw[:120]!r}"
        return None, None, [Verdict(fx.id, "nonstream", "response.shape", "fail", detail)]


def _argument_key(text: str) -> frozenset:
    """Hashable JSON value for an already checked argument object (RFC 6902 section 4.6)."""
    def freeze(value):
        if isinstance(value, list):
            return tuple(freeze(v) for v in value)
        if isinstance(value, bool):
            return (bool, value)  # Python otherwise matches true with 1 and false with 0.
        if isinstance(value, Decimal) and not value.is_finite():
            raise InvalidOperation  # Unsupported exponent with decimal traps disabled.
        return value

    def object_key(pairs):
        # A normal dict silently keeps only the last occurrence, which some other clients do not.
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate key")
        return frozenset((k, freeze(v)) for k, v in pairs)

    # Keep the original JSON numbers exact even when two would round to the same float.
    return json.loads(text, parse_float=Decimal, object_pairs_hook=object_key)


def _compare_arguments(fx: Fixture, messages: dict[str, dict]) -> list[Verdict]:
    # IDs belong to one generation. Pair by name and value, keeping the count of each call.
    try:
        calls = {
            mode: Counter((c["function"]["name"], _argument_key(c["function"]["arguments"]))
                          for c in m["tool_calls"])
            for mode, m in messages.items()
        }
        missing = calls["nonstream"] - calls["stream"]
    except (ValueError, InvalidOperation, RecursionError) as err:
        why = "repeated JSON object key" if isinstance(err, ValueError) else "number or nesting outside comparison limits"
        return [Verdict(fx.id, "both", "stream.arguments_uncompared", "inconclusive", why)]
    if not missing:
        return []
    name, _ = next(iter(missing))
    return [Verdict(fx.id, "both", "stream.arguments_differ", "inconclusive",
                    f"same tool names, but {missing.total()} of {calls['nonstream'].total()} calls unmatched by arguments "
                    f"in each mode (first unmatched tool {name!r}). Separate generations can differ.")]


def evaluate(fx: Fixture, attempts: dict[str, Attempt]) -> list[Verdict]:
    verdicts: list[Verdict] = []
    messages: dict[str, dict] = {}
    finished = True
    for mode, attempt in attempts.items():
        if attempt.transport_error:
            verdicts.append(Verdict(fx.id, mode, "transport", "skipped", attempt.transport_error))
            continue
        if attempt.status != 200:
            verdicts.append(Verdict(fx.id, mode, "http.rejected", "fail",
                                    f"HTTP {attempt.status} for a valid request: {attempt.raw[:200]!r}"))
            continue
        before = len(verdicts)
        if mode == "stream":
            result = sse.reassemble(attempt.raw)
            if result.error is not None:
                verdicts.append(Verdict(fx.id, mode, "stream.error_event", "fail",
                                        f"the server sent an error inside the stream: {json.dumps(result.error)[:200]}"))
            for v in result.violations:
                severity = sse.RULES[v.rule][0]
                verdicts.append(Verdict(fx.id, mode, f"stream.{v.rule}", "fail" if severity == "spec" else "warn",
                                        f"{sse.describe(v.rule)} (event {v.event}{': ' + v.detail if v.detail else ''})"))
            message, finish, last = result.message, result.finish_reason, result.last_call
        else:
            (message, finish, shape), last = _parse_nonstream(fx, attempt), None
            verdicts += shape
        if message is not None:
            finished = finished and finish in ("tool_calls", "stop")
            verdicts += _message_checks(fx, mode, message, finish, last)
            if not any(v.check == "response.shape" for v in verdicts[before:]):
                messages[mode] = message
        if len(verdicts) == before:
            verdicts.append(Verdict(fx.id, mode, "ok", "pass"))

    if len(messages) == 2:
        shapes = {
            mode: sorted(str((c.get("function") or {}).get("name") or "") for c in m.get("tool_calls") or [])
            for mode, m in messages.items()
        }
        if shapes["stream"] != shapes["nonstream"]:
            # The same request at temperature 0 gave a different kind of answer.
            # Evidence of a streaming-parser bug only if markup leaked, which is reported above.
            verdicts.append(Verdict(fx.id, "both", "stream.shape_differs", "inconclusive",
                                    f"non-streamed tool calls {shapes['nonstream']}, streamed {shapes['stream']}"))
        elif shapes["stream"] and finished and all(v.outcome in ("pass", "warn") for v in verdicts):
            verdicts += _compare_arguments(fx, messages)
    return verdicts


def worst(verdicts: list[Verdict]) -> str:
    return min((v.outcome for v in verdicts), key=OUTCOMES.index, default="pass")
