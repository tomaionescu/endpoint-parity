"""Sends each fixture to the endpoint, non-streamed and streamed, and keeps the raw answers."""

from __future__ import annotations

import asyncio
import json
import random
import time
from pathlib import Path

import httpx

from . import parity, triage
from .checks import Attempt, Verdict, evaluate
from .fixture import Fixture

RETRIES = 3


async def _once(client: httpx.AsyncClient, url: str, headers: dict, body: dict) -> tuple[int, bytes]:
    if not body["stream"]:
        response = await client.post(url, json=body, headers=headers)
        return response.status_code, response.content
    async with client.stream("POST", url, json=body, headers=headers) as response:
        # aiter_bytes undoes gzip from a proxy, as response.content does above.
        return response.status_code, b"".join([chunk async for chunk in response.aiter_bytes()])


async def _send(client: httpx.AsyncClient, url: str, headers: dict, fx: Fixture, model: str, mode: str,
                timeout: float) -> Attempt:
    attempt = Attempt(fixture=fx.id, mode=mode)
    body = fx.body(model, stream=mode == "stream")
    for attempt.retries in range(RETRIES):
        started = time.monotonic()
        try:
            # httpx timeouts are per read; a stream that trickles forever needs a total limit.
            attempt.status, raw = await asyncio.wait_for(_once(client, url, headers, body), timeout)
        except (httpx.HTTPError, asyncio.TimeoutError) as err:
            attempt.status, attempt.transport_error = None, f"{type(err).__name__}: {err}".rstrip(": ")
        else:
            attempt.raw = raw.decode("utf-8", "replace")
            # Overload is the network's fault, not a conformance failure.
            overloaded = attempt.status == 429 or attempt.status >= 500
            attempt.transport_error = f"HTTP {attempt.status}" if overloaded else None
        attempt.latency_ms = int((time.monotonic() - started) * 1000)
        if attempt.transport_error is None:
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

    async with httpx.AsyncClient(timeout=timeout, headers=auth) as client:  # the key also goes to the render routes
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
