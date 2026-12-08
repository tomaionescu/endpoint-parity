"""Sends each fixture to the endpoint, non-streamed and streamed, and keeps the raw answers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import __version__, parity, sse, triage
from .checks import Attempt, Verdict, _parse_nonstream, evaluate
from .fixture import Fixture
from .stats import public_url

RETRIES = 3


async def _once(client: httpx.AsyncClient, url: str, headers: dict, body: dict) -> tuple[int, bytes]:
    if not body["stream"]:
        response = await client.post(url, json=body, headers=headers)
        return response.status_code, response.content
    async with client.stream("POST", url, json=body, headers=headers) as response:
        chunks = []
        try:
            # aiter_bytes undoes gzip from a proxy, as response.content does above.
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)
        except (httpx.RemoteProtocolError, httpx.ReadError):  # closed early, or reset
            # Cut after the server began to answer: what arrived is its answer, and the stream checks see the cut.
            if not chunks:
                raise
        return response.status_code, b"".join(chunks)


async def _send(client: httpx.AsyncClient, url: str, headers: dict, fx: Fixture, model: str, mode: str,
                timeout: float, temperature: float = 0, seed: int = 0) -> Attempt:
    attempt = Attempt(fixture=fx.id, mode=mode)
    body = fx.body(model, stream=mode == "stream", temperature=temperature, seed=seed)
    for attempt.retries in range(RETRIES):
        started, timed_out = time.monotonic(), False
        try:
            # httpx timeouts are per read; a stream that trickles forever needs a total limit.
            attempt.status, raw = await asyncio.wait_for(_once(client, url, headers, body), timeout)
        except (httpx.HTTPError, asyncio.TimeoutError) as err:
            attempt.status, attempt.transport_error = None, f"{type(err).__name__}: {err}".rstrip(": ")
            timed_out = isinstance(err, (asyncio.TimeoutError, httpx.TimeoutException))
        else:
            attempt.raw = raw.decode("utf-8", "replace")
            # Overload is the network's fault, not a conformance failure.
            overloaded = attempt.status == 429 or attempt.status >= 500
            attempt.transport_error = f"HTTP {attempt.status}" if overloaded else None
        attempt.latency_ms = int((time.monotonic() - started) * 1000)
        # A server that did not answer in time will not answer a retry either: --timeout is the whole wait.
        if attempt.transport_error is None or timed_out:
            break
        if attempt.retries < RETRIES - 1:
            await asyncio.sleep(0.5 * 2**attempt.retries + random.random() / 4)
    if attempt.status == 500:
        attempt.transport_error = None  # a 500 that survives the retries is the server's answer
    return attempt


async def run(
    fixtures: list[Fixture],
    base_url: str,
    model: str,
    api_key: str | None = None,
    concurrency: int = 2,
    timeout: float = 120.0,
    record_dir: Path | None = None,
    reference=None,
    prompt_only: bool = False,
    on_request=None,
) -> list[Verdict]:
    url = base_url.rstrip("/") + "/chat/completions"
    gate = asyncio.Semaphore(concurrency)
    auth = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    async def one(client: httpx.AsyncClient, fx: Fixture) -> tuple[list[Verdict], dict[str, Attempt]]:
        # The header lets the bug zoo pick its transcript; real servers ignore it.
        headers = {**auth, "X-Parity-Fixture": fx.id}
        attempts = {}
        for mode in () if prompt_only else fx.modes:
            async with gate:
                attempts[mode] = await _send(client, url, headers, fx, model, mode, timeout)
        if record_dir is not None:
            _record(record_dir, fx, attempts)
        return evaluate(fx, attempts), attempts

    hooks = {"request": [on_request]} if on_request else None  # an async function called before every request, retries included
    async with httpx.AsyncClient(timeout=timeout, headers=auth, event_hooks=hooks) as client:  # the key also goes to the render routes
        results = await asyncio.gather(*(one(client, fx) for fx in fixtures))
        verdicts = [verdict for verdicts, _ in results for verdict in verdicts]
        if reference is not None:
            verdicts += await parity.check(client, base_url, model, fixtures, reference)
            answers = {fx.id: attempts for fx, (_, attempts) in zip(fixtures, results)}
            verdicts += await triage.check(client, base_url, model, fixtures, reference, verdicts, answers)
    return verdicts


def _record(directory: Path, fx: Fixture, attempts: dict[str, Attempt]) -> None:
    """Save what the server sent, in the format the bug zoo replays. No request headers, so no key."""
    if any(a.transport_error or a.status != 200 for a in attempts.values()) or "nonstream" not in attempts:
        return
    try:
        nonstream = json.loads(attempts["nonstream"].raw)
    except (ValueError, RecursionError):  # ValueError: not JSON, or a number too long for Python to read
        return
    directory.mkdir(parents=True, exist_ok=True)
    transcript = {
        "fixture": fx.id,
        "source": "recorded",
        "nonstream": nonstream,
        "stream": attempts["stream"].raw if "stream" in attempts else None,
    }
    try:
        text = json.dumps(transcript, indent=1, ensure_ascii=False)
        text.encode("utf-8")
    except UnicodeEncodeError:  # half a surrogate pair in the answer: legal JSON as an escape only
        text = json.dumps(transcript, indent=1)
    (directory / f"{fx.id}.json").write_text(text + "\n", encoding="utf-8")


def digest(fx: Fixture) -> str:
    """sha256 of what the fixture sends and expects, in canonical JSON; not the model, seed or stream setting."""
    fields = {"expect": fx.expect, "messages": fx.messages, "tools": fx.tools, "tool_choice": fx.tool_choice,
              "max_tokens": fx.max_tokens, "modes": list(fx.modes)}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _answer(fx: Fixture, attempt: Attempt) -> tuple[str | None, object]:
    """A short hash of the answer's content and tool calls, and its finish_reason; None for both without an answer."""
    if attempt.transport_error or attempt.status != 200:
        return None, None
    if attempt.mode == "stream":
        if not _has_chunk(attempt.raw):
            return None, None
        result = sse.reassemble(attempt.raw)
        message, finish = result.message, result.finish_reason
    else:
        message, finish, _ = _parse_nonstream(fx, attempt)
        if message is None:
            return None, None
    calls = message.get("tool_calls")
    functions = [c.get("function") for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []
    calls = [[fn.get("name"), fn.get("arguments")] for fn in functions if isinstance(fn, dict)]
    text = json.dumps([message.get("content"), calls], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16], finish


def _has_chunk(raw: str) -> bool:
    """Whether any data event of a stream is a JSON object. A streamed 200 without one (empty, HTML, only [DONE])
    carried no answer, like a non-streamed 200 whose body is not JSON. A stream cut after its role chunk has one:
    it was answered, and the empty answer fails the content classes."""
    for payload in sse.data_events(raw):
        try:
            if isinstance(sse.strict_json(payload), dict):
                return True
        except (ValueError, RecursionError):
            pass
    return False


async def _server(client: httpx.AsyncClient, base_url: str) -> dict:
    """What the server says about itself, best effort and never fatal. Only the base name of the model file:
    its full path can contain a user name."""
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        kind = await parity.detect(client, root)
        if kind == "llamacpp":
            props = (await client.get(root + "/props")).json()
            settings = props.get("default_generation_settings") or {}
            out = {"server": "llama.cpp", "build_info": props.get("build_info"),
                   "model_file": re.split(r"[\\/]", props["model_path"])[-1] if props.get("model_path") else None,
                   "total_slots": props.get("total_slots"), "n_ctx": settings.get("n_ctx", props.get("n_ctx")),
                   "chat_template_sha256": hashlib.sha256(props["chat_template"].encode()).hexdigest()}
            return {key: value for key, value in out.items() if value is not None}
        if kind == "ollama":
            return {"server": "ollama", "version": (await client.get(root + "/api/version")).json()["version"]}
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return {}


def sample(fixtures: list[Fixture], base_url: str, model: str, samples: int, temperature: float, seed_base: int,
           api_key: str | None = None, concurrency: int = 2, timeout: float = 120.0) -> dict:
    """Send every fixture in every mode it lists `samples` times, each request with a seed of its own.

    Returns the sample file: per request its verdicts without the pass lines and a hash of the answer, no raw answers.
    Fixtures without modes (prompt parity only) are skipped.
    """
    return asyncio.run(_sample(fixtures, base_url, model, samples, temperature, seed_base, api_key, concurrency, timeout))


async def _sample(fixtures: list[Fixture], base_url: str, model: str, samples: int, temperature: float, seed_base: int,
                  api_key: str | None, concurrency: int, timeout: float) -> dict:
    url = base_url.rstrip("/") + "/chat/completions"
    gate = asyncio.Semaphore(concurrency)
    auth = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    fixtures = [fx for fx in fixtures if fx.modes]
    requests = [(fx, mode) for fx in fixtures for mode in fx.modes for _ in range(samples)]
    plan = [(fx, mode, seed_base + k) for k, (fx, mode) in enumerate(requests)]
    random.Random(seed_base).shuffle(plan)  # so that a drift during the run does not line up with fixtures

    async def one(client: httpx.AsyncClient, fx: Fixture, mode: str, seed: int) -> dict:
        async with gate:
            attempt = await _send(client, url, {"X-Parity-Fixture": fx.id}, fx, model, mode, timeout, temperature, seed)
        answer, finish = _answer(fx, attempt)
        # Each mode on its own: the two modes of one fixture are no longer one pair, so shape_differs cannot apply.
        verdicts = evaluate(fx, {mode: attempt})
        # A transport error with a status is overload (429 or 5xx) after the retries: not counted. Without one: no answer.
        answered = None if attempt.transport_error and attempt.status is not None else attempt.transport_error is None
        if answered and mode == "stream" and attempt.status == 200 and answer is None:
            answered = False  # no chunk at all; see _has_chunk. A non-streamed body like that fails answered as response.shape
        return {"fixture": fx.id, "mode": mode, "seed": seed, "answered": answered,
                "verdicts": [[v.check, v.outcome] for v in verdicts if v.outcome != "pass"],
                "answer": answer, "finish_reason": finish}

    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    async with httpx.AsyncClient(timeout=timeout, headers=auth) as client:
        server = await _server(client, base_url)
        results = await asyncio.gather(*(one(client, *request) for request in plan))
    return {
        "kind": "samples", "tool_version": __version__, "base_url": public_url(base_url), "model": model,
        "temperature": temperature, "seed_base": seed_base, "samples": samples, "started": started,
        "fixtures": {fx.id: digest(fx) for fx in fixtures},
        "expect": {fx.id: fx.expect["tool_call"] for fx in fixtures},
        "server": server, "results": list(results),
    }
