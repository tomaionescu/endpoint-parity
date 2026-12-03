"""Measure what llama.cpp's extra prompt tokens do to the answer, and which prompt the chat route runs for a prefilled answer.

    uv run --extra mistral python tools/mistral_effect.py http://127.0.0.1:8086 http://127.0.0.1:8087 docs/evidence/mistral

The first server runs Mistral's chat template and nothing else; the second also has the prepend_scheme override.
Writes effect-on-output.json and the chat_route_check of prefill.json, each with the settings used.
"""

import asyncio
import json
import sys
from pathlib import Path

import httpx

from endpoint_parity import parity
from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load_dir
from endpoint_parity.reference import MistralReference

SETTINGS = {"temperature": 0, "seed": 0, "n_predict": 64, "cache_prompt": False}
RUNS = 3


async def server_ids(client, root, fx) -> list[int]:
    prompt = await parity.server_prompt(client, root, "llamacpp", "", fx, {})
    return await parity.server_tokens_of(client, root, prompt, add_special=True)


async def completion(client, root, ids, **settings) -> dict:
    response = await client.post(root + "/completion", json={"prompt": ids, **settings})
    response.raise_for_status()
    return response.json()


async def effect(client, plain, fixtures, reference) -> dict:
    out = {"settings": {**SETTINGS, "runs": RUNS, "route": "/completion with a list of token ids", "server": "chat template only, no override"}}
    for name in ("plain-chat", "tool-auto", "mistral-tool-result"):
        out[name] = {}
        for label, ids in (("mistral_common_ids", reference.ids(fixtures[name])),
                           ("llamacpp_official_template_ids", await server_ids(client, plain, fixtures[name]))):
            answers = [await completion(client, plain, ids, **SETTINGS) for _ in range(RUNS)]
            texts = [a["content"] for a in answers]
            out[name][label] = {"runs_agree": len(set(texts)) == 1, "prompt_tokens": answers[0]["tokens_evaluated"], "sent": len(ids), "text": texts[0]}
    chat = await client.post(plain + "/v1/chat/completions", json={"messages": fixtures["plain-chat"].messages, "max_tokens": 1})
    out["chat_prompt_tokens_plain_chat"] = chat.json()["usage"]["prompt_tokens"]
    return out


async def chat_route(client, root, fx, reference) -> dict:
    """After a chat request, how many prompt tokens the same slot must read again for each id list: 1 means the same prompt."""
    out = {}
    for label, ids in (("prompt_n_with_apply_template_ids", await server_ids(client, root, fx)), ("prompt_n_with_reference_ids", reference.ids(fx))):
        chat = await client.post(root + "/v1/chat/completions", json={"messages": fx.messages, "max_tokens": 1, "id_slot": 0, "cache_prompt": True})
        chat.raise_for_status()
        answer = await completion(client, root, ids, n_predict=1, id_slot=0, cache_prompt=True, temperature=0, seed=0)
        out[label] = answer["timings"]["prompt_n"]
    return out


async def main(plain: str, override: str, directory: Path) -> None:
    fixtures = {fx.id: fx for fx in load_dir(CORE) + load_dir(CORE.parent / "mistral")}
    reference = MistralReference("v3")
    async with httpx.AsyncClient(timeout=300) as client:
        (directory / "effect-on-output.json").write_text(json.dumps(await effect(client, plain, fixtures, reference), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        prefill = json.loads((directory / "prefill.json").read_text(encoding="utf-8"))
        prefill["chat_route_check"] = {
            "how": "chat request with max_tokens 1, then /completion with an id list on the same slot with cache_prompt; "
                   "prompt_n is the number of prompt tokens the server could not reuse (1 when the prompt is the same)",
            "server_with_prepend_scheme_first": await chat_route(client, override, fixtures["mistral-prefill"], reference),
            "server_without_override": await chat_route(client, plain, fixtures["mistral-prefill"], reference),
        }
        (directory / "prefill.json").write_text(json.dumps(prefill, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1].rstrip("/"), sys.argv[2].rstrip("/"), Path(sys.argv[3])))
