"""The `tool-named` request with each `tool_choice`, at temperature 0, seeds 0, 1 and 2, non-streamed.
Then POST /apply-template for `auto`, `required` and named `get_time`, to see whether the prompts differ.

    uv run python docs/evidence/week10/tool-choice/tool_choice.py http://127.0.0.1:8081 [MODEL] > output.txt

BASE is the server root, without /v1. The request body is the one `parity check` sends for the fixture."""

import hashlib
import json
import re
import sys

import httpx

from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load

CHOICES = {
    "absent": None,
    "auto": "auto",
    "none": "none",
    "required": "required",
    "named get_time": {"type": "function", "function": {"name": "get_time"}},
    "named get_weather": {"type": "function", "function": {"name": "get_weather"}},
}


def request(fx, model, choice, **extra):
    body = fx.body(model, stream=False, **extra)
    body.pop("tool_choice", None)
    if CHOICES[choice] is not None:
        body["tool_choice"] = CHOICES[choice]
    return body


def last_sentence(text):
    sentences = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    return sentences[-1] if sentences[-1] else "(no reasoning)"


def main():
    base = sys.argv[1].rstrip("/")
    model = sys.argv[2] if len(sys.argv) > 2 else "gpt-oss-20b"
    fx = load(CORE / "tool-named.yaml")
    with httpx.Client(timeout=300) as client:
        print("| tool_choice | seed | finish_reason | calls | content | last sentence of the reasoning |")
        print("|---|---|---|---|---|---|")
        for choice in CHOICES:
            for seed in (0, 1, 2):
                answer = client.post(f"{base}/v1/chat/completions", json=request(fx, model, choice, seed=seed)).raise_for_status().json()
                choice0 = answer["choices"][0]
                message = choice0["message"]
                calls = ", ".join(c["function"]["name"] for c in message.get("tool_calls") or []) or "none"
                content = "text" if (message.get("content") or "").strip() else "empty"
                print(f"| {choice} | {seed} | {choice0['finish_reason']} | {calls} | {content} | "
                      f"{last_sentence(message.get('reasoning_content'))} |")
        print()
        prompts = {}
        for choice in ("auto", "required", "named get_time"):
            body = request(fx, model, choice)
            prompts[choice] = client.post(f"{base}/apply-template", json=body).raise_for_status().json()["prompt"]
            print(f"apply-template, {choice}: {len(prompts[choice])} characters, "
                  f"sha256 {hashlib.sha256(prompts[choice].encode()).hexdigest()}")
        print(f"All three prompts identical: {len(set(prompts.values())) == 1}")
        print()
        print("The prompt for `auto`:")
        print(json.dumps(prompts["auto"]))


if __name__ == "__main__":
    main()
