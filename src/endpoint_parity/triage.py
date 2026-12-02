"""Triage: when the chat route returns no usable tool call, did the server lose it or did the model not write it?

Two kinds of evidence, strongest first:

1. The answer itself. Tool-call markup left in `content` is the model's own text.
   If the reference parser reads a well-formed call there, the server had the
   call and did not return it. No second request, so nothing to go wrong.
2. Replay. The reference prompt is sent to the server's raw completion route,
   where the server neither builds the prompt nor parses the output. Two runs at
   temperature 0 are not always the same generation, so the replay only counts
   when its reasoning text is identical to the chat answer's.
"""

from __future__ import annotations

import asyncio
import json

import httpx

from . import parity, sse
from .checks import Attempt, Verdict, schema_errors
from .fixture import Fixture
from .reference import _BLOCK, Reference, parse_tool_calls

MARKUP = "tool.markup_in_content"
# Findings that leave no text to read: the call is broken or absent in the answer.
REPLAYED = {"tool.arguments_invalid_json", "tool.not_called"}


def well_formed_call(fx: Fixture, text: str, layout: str) -> tuple[bool, str]:
    """Does the model's text hold a call a correct server must return? Returns (yes, names or the reason why not)."""
    calls, problems = parse_tool_calls(text, fx.tools, layout)
    if problems:
        return False, f"the model itself wrote a malformed call ({problems[0]})"
    if not calls:
        return False, "the model did not write a tool call"
    answer = text.split("</think>", 1)[-1]
    if _BLOCK.sub("", answer[answer.index("<tool_call>"):]).strip():  # text before the first call is allowed
        return False, "the model wrote text after a call, which the format forbids"
    schemas = {t["function"]["name"]: t["function"].get("parameters") or {} for t in fx.tools}
    errors = [f"unknown tool {c['name']!r}" for c in calls if c["name"] not in schemas]
    errors += [e for c in calls if c["name"] in schemas for e in schema_errors(c["arguments"], schemas[c["name"]])]
    names = [c["name"] for c in calls]
    wanted = fx.expect.get("tool_name")
    if not errors and wanted and wanted not in names:
        errors = [f"it called {names}, not {wanted!r}"]
    if errors:
        return False, f"the model's own call is wrong ({errors[0]})"
    return True, str(names)


async def raw_completion(client: httpx.AsyncClient, root: str, kind: str, model: str, prompt: str,
                         max_tokens: int) -> tuple[str, bool]:
    """Return the model's raw text for a ready-made prompt, and whether it ended by itself."""
    if kind == "llamacpp":
        response = await client.post(root + "/completion", json={
            "prompt": prompt, "temperature": 0, "seed": 0, "n_predict": max_tokens, "cache_prompt": False})
        response.raise_for_status()
        body = response.json()
        # Only a known "ended by itself" value counts; an older build without the field must not look finished.
        text, complete = body["content"], body.get("stop_type") in ("eos", "word")
    else:
        # `raw` makes Ollama skip its own template; /v1/completions does not.
        response = await client.post(root + "/api/generate", json={
            "model": model, "prompt": prompt, "raw": True, "stream": False,
            "options": {"temperature": 0, "seed": 0, "num_predict": max_tokens}})
        response.raise_for_status()
        body = response.json()
        text, complete = body["response"], body.get("done_reason") == "stop"
    if not isinstance(text, str):
        raise TypeError(f"the raw text is {type(text).__name__}, not a string")
    return text, complete


def _message(attempt: Attempt, mode: str) -> dict:
    """The assistant message of an answer; an empty dict when it cannot be read."""
    try:
        message = sse.reassemble(attempt.raw).message if mode == "stream" else json.loads(attempt.raw)["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        return {}
    return message if isinstance(message, dict) else {}


def _ended_by_itself(attempt: Attempt, mode: str) -> bool:
    """False for an answer cut off by max_tokens: a raw run that ends inside the same limit is another generation."""
    try:
        finish = sse.reassemble(attempt.raw).finish_reason if mode == "stream" else json.loads(attempt.raw)["choices"][0]["finish_reason"]
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        return False
    return finish in ("stop", "tool_calls")


def judge_replay(fx: Fixture, layout: str, reasoning: str, text: str, complete: bool, chat_failed: bool) -> tuple[str, str]:
    """Return (outcome, detail) for a raw run against the chat answer's reasoning."""
    if "</think>" not in text:
        return "inconclusive", "model: on the raw route the model never finished thinking"
    if text.split("</think>", 1)[0].strip() != reasoning.strip():
        return "skipped", "the chat run and the raw run are different generations: their reasoning text differs"
    if not complete:
        return "inconclusive", "model: on the raw route the output hit the token limit"
    yes, what = well_formed_call(fx, text, layout)
    if not yes:
        return "inconclusive", f"model: on the raw route, with the reference prompt, {what}"
    return ("fail" if chat_failed else "warn"), (
        f"serving: with the reference prompt on the raw route the model reasoned word for word as in the chat answer "
        f"and then wrote a well-formed call to {what}; the chat answer has none. The two are separate runs")


async def check(client: httpx.AsyncClient, base_url: str, model: str, fixtures: list[Fixture], reference: Reference,
                verdicts: list[Verdict], attempts: dict[str, dict[str, Attempt]]) -> list[Verdict]:
    """Add triage verdicts for the fixtures whose chat answers had no usable tool call."""
    out: list[Verdict] = []
    kind = None
    for fx in fixtures:
        mine = [v for v in verdicts if v.fixture == fx.id]
        # tool_choice none, or a text answer expected: call-shaped text is then a correct answer, nothing was lost.
        if fx.tool_choice == "none" or not fx.tools or fx.expect.get("tool_call") == "none":
            continue
        marked = [v for v in mine if v.check == MARKUP and v.outcome == "fail"]
        modes = [m for m in fx.modes if m in attempts.get(fx.id, {})]
        # Replay only when no mode got a usable call: if one did, the chat route can return it.
        replayed = [v for v in mine if v.check in REPLAYED]
        replay = (bool(modes) and all(any(v.mode == m for v in replayed) for m in modes) and not marked
                  and all(_ended_by_itself(attempts[fx.id][m], m) for m in modes))
        if not marked and not replay:
            continue
        if reference.call_layout is None:
            out.append(Verdict(fx.id, "replay" if replay else marked[0].mode, "triage.replay" if replay else "triage.content",
                               "skipped", "no reference parser for this model's tool-call format"))
            continue
        try:
            for v in marked:
                content = _message(attempts[fx.id][v.mode], v.mode).get("content")
                yes, what = well_formed_call(fx, content if isinstance(content, str) else "", reference.call_layout)
                out.append(Verdict(fx.id, v.mode, "triage.content", "fail" if yes else "inconclusive",
                                   f"serving: the answer's content reads as a well-formed call to {what}; the server returned "
                                   "it as text instead of tool_calls" if yes else f"model: in the answer's content, {what}"))
            if not replay:
                continue

            def verdict(outcome: str, detail: str) -> None:
                out.append(Verdict(fx.id, "replay", "triage.replay", outcome, detail))

            if reference.template_options:
                verdict("skipped", "the chat requests do not carry the reference options, so the reference prompt is not the chat prompt")
                continue
            message = _message(attempts[fx.id].get("nonstream") or Attempt(fx.id, "nonstream"), "nonstream")
            reasoning = message.get("reasoning_content") or message.get("reasoning")
            if not isinstance(reasoning, str) or not reasoning.strip():
                verdict("skipped", "the non-streamed answer carries no reasoning text to recognise the same generation by")
                continue
            if kind is None:
                root = base_url.rstrip("/").removesuffix("/v1")
                kind = await parity.detect(client, root) or ""
            if not kind:
                verdict("skipped", "the server has no known raw completion route")
                continue
            prompt = reference.prompt(fx)
            # httpx timeouts are per read; the total limit is the one the chat requests had.
            text, complete = await asyncio.wait_for(
                raw_completion(client, root, kind, model, prompt, fx.max_tokens), client.timeout.read)
            verdict(*judge_replay(fx, reference.call_layout, reasoning, text, complete,
                                  chat_failed=any(v.outcome == "fail" for v in replayed)))
        except Exception as err:  # triage is extra information; it must never take the run's other verdicts down
            out.append(Verdict(fx.id, "replay" if replay else "both", "triage.replay" if replay else "triage.content",
                               "skipped", f"{type(err).__name__}: {err}"))
    return out
