"""Prompt parity: does the server build the prompt the model's own tokenizer files describe?

No text is generated, so the model cannot be at fault. Any difference comes from
the serving layer or from the reference being configured differently.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date

import httpx

from .checks import Verdict
from .fixture import Fixture
from .explain import explain
from .reference import Reference, first_difference

_DECODER = json.JSONDecoder()


def sort_json_objects(text: str) -> str:
    """Rewrite every JSON object embedded in the text with its keys sorted.

    Two prompts that are equal after this differ only in the order of JSON keys,
    for example in the tool definitions.
    """
    out, i = [], 0
    while i < len(text):
        if text[i] == "{":
            try:
                value, end = _DECODER.raw_decode(text, i)
            except json.JSONDecodeError:
                value = None
            # Only touch objects written the way json.dumps writes them, so that sorting
            # cannot hide a change of escaping, spacing or number spelling.
            if isinstance(value, dict) and json.dumps(value, ensure_ascii=False) == text[i:end]:
                out.append(json.dumps(value, sort_keys=True, ensure_ascii=False))
                i = end
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def compare_prompts(want: str, got: str, **context) -> tuple[str, str]:
    """Return (outcome, detail) for the server's prompt against the reference prompt.

    `context` is what explain() can use to word the detail: messages, markers, generation_prompt, bos.
    """
    if want == got:
        return "pass", ""
    # Reordering keys keeps exactly the same characters; anything else is a real difference.
    if Counter(want) == Counter(got) and sort_json_objects(want) == sort_json_objects(got):
        return "warn", f"same prompt except for the order of JSON keys; {first_difference(want, got)}"
    return "fail", "; ".join(explain(want, got, **context))


async def detect(client: httpx.AsyncClient, root: str) -> str | None:
    """Find out which render route the server has: 'llamacpp', 'ollama' or None."""
    for path, key, kind in (("/props", "chat_template", "llamacpp"), ("/api/version", "version", "ollama")):
        try:
            response = await client.get(root + path)
            if response.status_code == 200 and key in response.json():
                return kind
        except (httpx.HTTPError, ValueError, TypeError):
            pass
    return None


async def server_prompt(client: httpx.AsyncClient, root: str, kind: str, model: str, fx: Fixture,
                        options: dict) -> str:
    """Ask the server for the prompt it builds, with the same template options the reference used."""
    body = fx.body(model, stream=False)
    if kind == "llamacpp":
        if options:
            body["chat_template_kwargs"] = options
        response = await client.post(root + "/apply-template", json=body)
        response.raise_for_status()
        prompt = response.json()["prompt"]
    else:
        # Ollama takes no template options; thinking off is the one it can express.
        if options == {"enable_thinking": False}:
            body["reasoning_effort"] = "none"
        elif options:
            raise ValueError(f"Ollama's render route cannot take the reference options {options}")
        # An undocumented debug field that returns the prompt instead of generating.
        response = await client.post(root + "/v1/chat/completions", json={**body, "_debug_render_only": True})
        response.raise_for_status()
        prompt = response.json()["_debug_info"]["rendered_template"]
    if not isinstance(prompt, str):
        raise TypeError(f"the prompt is {type(prompt).__name__}, not a string")
    return prompt


async def server_tokens_of(client: httpx.AsyncClient, root: str, text: str, add_special: bool) -> list[int]:
    """llama.cpp's token ids for a prompt; special tokens written in the text count as special tokens."""
    response = await client.post(root + "/tokenize", json={"content": text, "parse_special": True, "add_special": add_special})
    response.raise_for_status()
    tokens = response.json()["tokens"]
    if not isinstance(tokens, list) or not all(type(t) is int for t in tokens):
        raise TypeError("'tokens' is not a list of integers")
    return tokens


def said(err: Exception) -> str:
    """An error as a verdict detail. httpx puts the request URL, and with it a password in --base-url, into its message."""
    if isinstance(err, httpx.HTTPStatusError):
        return f"HTTP {err.response.status_code}: {err.response.text[:200]}"
    return re.sub(r"//[^/?#\s'\"]*@", "//", f"{type(err).__name__}: {err}")


async def _by_ids(client: httpx.AsyncClient, root: str, kind: str, model: str, fx: Fixture, reference) -> Verdict:
    """Parity for a reference that gives token ids (mistral-common): compare with the ids the server makes of its prompt."""
    try:
        want = reference.ids(fx)
    except Exception as err:  # mistral-common validates the conversation; a refusal is the reference's answer
        return Verdict(fx.id, "render", "parity.reference_error", "skipped",
                       f"the reference tokenizer could not encode this fixture: {type(err).__name__}: {str(err)[:200]}")
    if kind != "llamacpp":
        return Verdict(fx.id, "render", "parity.no_token_route", "skipped",
                       "this reference gives token ids, and only llama.cpp has a route that returns the server's ids")
    try:
        prompt = await server_prompt(client, root, kind, model, fx, {})
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as err:
        return Verdict(fx.id, "render", "parity.render_failed", "skipped", f"{kind} render route: {said(err)}")
    try:
        # add_special: llama.cpp adds the BOS token itself when it generates, so the ids it would run include it.
        got = await server_tokens_of(client, root, prompt, add_special=True)
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as err:
        return Verdict(fx.id, "render", "parity.tokenize_failed", "skipped", said(err))
    difference = first_difference(want, got, context=8, show=reference.show)
    if difference is None:
        return Verdict(fx.id, "render", "parity.tokens", "pass", "")
    return Verdict(fx.id, "render", "parity.tokens", "fail",
                   f"the reference has {len(want)} tokens, the server {len(got)}; first difference at token {difference.index}: "
                   f"reference has {difference.expected}, server has {difference.actual}")


async def check(client: httpx.AsyncClient, base_url: str, model: str, fixtures: list[Fixture],
                reference: Reference) -> list[Verdict]:
    root = base_url.rstrip("/").removesuffix("/v1")
    kind = await detect(client, root)
    if kind is None:
        return [Verdict("(all)", "render", "parity.no_render_route", "skipped",
                        "the server has no known route that returns the prompt it builds")]
    verdicts, days = [], set()
    for fx in fixtures:
        if hasattr(reference, "ids"):
            verdicts.append(await _by_ids(client, root, kind, model, fx, reference))
            continue
        try:
            want = reference.prompt(fx)
        except Exception as err:  # a template can reject a conversation; that is the reference's answer
            verdicts.append(Verdict(fx.id, "render", "parity.reference_error", "skipped",
                                    f"the reference template could not render this fixture: {err}"))
            continue
        try:
            got = await server_prompt(client, root, kind, model, fx, reference.template_options)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as err:
            # The server's own words say why it refused, for example a conversation it will not continue.
            verdicts.append(Verdict(fx.id, "render", "parity.render_failed", "skipped", f"{kind} render route: {said(err)}"))
            continue
        # A reference that prints no date unless given one takes the server's, so only its place and spelling are compared.
        day = reference.server_date(got) if hasattr(reference, "server_date") else None
        if day:
            want = reference.prompt(fx, date=day)
            days.add(day)
        outcome, detail = compare_prompts(want, got, messages=fx.messages, **reference.context(fx))
        verdicts.append(Verdict(fx.id, "render", "parity.prompt", outcome, detail))
        if outcome != "pass" or kind != "llamacpp":
            continue
        # Same text; now check the server's tokenizer splits it like the reference tokenizer.
        try:
            server_tokens = await server_tokens_of(client, root, got, add_special=False)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as err:
            verdicts.append(Verdict(fx.id, "render", "parity.tokenize_failed", "skipped", said(err)))
            continue
        difference = first_difference(reference.tokens(want), server_tokens, context=8, show=reference.show)
        verdicts.append(Verdict(fx.id, "render", "parity.tokens", "fail" if difference else "pass",
                                str(difference) if difference else ""))
    if days:
        today = date.today()
        stale = [d for d in sorted(days) if abs((date.fromisoformat(d) - today).days) > 1]
        detail = (f"the server's prompts carry {', '.join(repr('Current date: ' + d) for d in sorted(days))}; openai-harmony prints "
                  "no date unless given one, so the reference was rendered with the same date and the date itself was not compared")
        if stale:
            detail += f"; {', '.join(stale)} is more than one day from today, {today.isoformat()}"
        verdicts.append(Verdict("(all)", "render", "parity.date_adopted", "warn" if stale else "skipped", detail))
    return verdicts
