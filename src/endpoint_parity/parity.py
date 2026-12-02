"""Prompt parity: does the server build the prompt the model's own tokenizer files describe?

No text is generated, so the model cannot be at fault. Any difference comes from
the serving layer or from the reference being configured differently.
"""

from __future__ import annotations

import json
from collections import Counter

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


async def check(client: httpx.AsyncClient, base_url: str, model: str, fixtures: list[Fixture],
                reference: Reference) -> list[Verdict]:
    root = base_url.rstrip("/").removesuffix("/v1")
    kind = await detect(client, root)
    if kind is None:
        return [Verdict("(all)", "render", "parity.no_render_route", "skipped",
                        "the server has no known route that returns the prompt it builds")]
    verdicts = []
    for fx in fixtures:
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
            said = f"HTTP {err.response.status_code}: {err.response.text[:200]}" if isinstance(err, httpx.HTTPStatusError) else f"{type(err).__name__}: {err}"
            verdicts.append(Verdict(fx.id, "render", "parity.render_failed", "skipped", f"{kind} render route: {said}"))
            continue
        outcome, detail = compare_prompts(want, got, messages=fx.messages, **reference.context(fx))
        verdicts.append(Verdict(fx.id, "render", "parity.prompt", outcome, detail))
        if outcome != "pass" or kind != "llamacpp":
            continue
        # Same text; now check the server's tokenizer splits it like the reference tokenizer.
        try:
            response = await client.post(root + "/tokenize", json={"content": got, "parse_special": True, "add_special": False})
            response.raise_for_status()
            server_tokens = response.json()["tokens"]
            if not isinstance(server_tokens, list) or not all(type(t) is int for t in server_tokens):
                raise TypeError("'tokens' is not a list of integers")
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as err:
            verdicts.append(Verdict(fx.id, "render", "parity.tokenize_failed", "skipped", f"{type(err).__name__}: {err}"))
            continue
        difference = first_difference(reference.tokens(want), server_tokens, context=8, show=reference.show)
        verdicts.append(Verdict(fx.id, "render", "parity.tokens", "fail" if difference else "pass",
                                str(difference) if difference else ""))
    return verdicts
