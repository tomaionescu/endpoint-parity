"""Run real client libraries against every compat fault of the bug zoo and say whether each does what its rule claims.

    uv run --with openai==3.62.2 --with langchain-openai==1.8.5 --with litellm==1.112.1 \\
        python tools/client_check.py --js path/to/folder

--js is a folder where `npm install openai@7.68.0 @ai-sdk/openai@4.0.128` was run; without it only the
Python clients are checked. Nothing leaves this machine: the clients talk to the zoo on 127.0.0.1.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")  # no download of the price list

from endpoint_parity import sse, zoo  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
CLEAN = REPO / "zoo" / "transcripts" / "clean"
HEADERS = {"X-Parity-Fixture": "tool-parallel"}
MESSAGES = [{"role": "user", "content": "hi"}]


def said(err: Exception) -> str:
    return f"{type(err).__name__}: {str(err)[:160]}"


def openai_python(url: str) -> dict:
    import openai
    client = openai.OpenAI(base_url=url, api_key="test", max_retries=0, default_headers=HEADERS)
    done = []
    try:
        with client.chat.completions.stream(model="zoo", messages=MESSAGES) as stream:
            for event in stream:
                if event.type == "tool_calls.function.arguments.done":
                    done.append(event.arguments)
            calls = stream.get_final_completion().choices[0].message.tool_calls or []
        return {"calls": [[c.id, c.function.name, c.function.arguments] for c in calls], "types": [c.type for c in calls], "done": done}
    except Exception as err:  # the point is to see what the client raises
        return {"error": said(err), "done": done}


def langchain(url: str) -> dict:
    from langchain_openai import ChatOpenAI
    try:
        total = None
        for chunk in ChatOpenAI(model="zoo", base_url=url, api_key="test", max_retries=0, default_headers=HEADERS).stream(MESSAGES):
            total = chunk if total is None else total + chunk
        return {"calls": [[c.get("id"), c.get("name"), json.dumps(c.get("args"))] for c in total.tool_calls]}
    except Exception as err:
        return {"error": said(err)}


def litellm_builder(url: str) -> dict:
    import logging

    import litellm
    litellm.suppress_debug_info = True
    logging.getLogger("LiteLLM").setLevel(logging.CRITICAL)  # it logs a traceback for the chunk it drops
    try:
        chunks = list(litellm.completion(model="openai/zoo", api_base=url, api_key="test", messages=MESSAGES, stream=True,
                                         num_retries=0, extra_headers=HEADERS))
        message = litellm.stream_chunk_builder(chunks, messages=MESSAGES).choices[0].message
        return {"calls": [[c.id, c.function.name, c.function.arguments] for c in message.tool_calls or []]}
    except Exception as err:
        return {"error": said(err)}


def names(result: dict) -> list:
    return [call[1] for call in result.get("calls", [])]


# What each rule says the client does, as a test on the client's result. `good` is the result on the clean stream.
CLAIMS = {
    ("C001", "openai-python"): lambda r, good: all(n.startswith(g + g) for n, g in zip(names(r), names(good))) and names(r) != names(good),
    ("C001", "langchain"): lambda r, good: all(n.startswith(g + g) for n, g in zip(names(r), names(good))) and names(r) != names(good),
    ("C002", "openai-python"): lambda r, good: all(c[0].startswith(g[0] + g[0]) for c, g in zip(r["calls"], good["calls"])),
    ("C003", "openai-python"): lambda r, good: r.get("error", "").startswith("IndexError"),
    ("C003", "openai-node"): lambda r, good: "error" in r,
    ("C004", "langchain"): lambda r, good: r.get("error", "").startswith("AttributeError"),
    ("C004", "@ai-sdk/openai"): lambda r, good: bool(r.get("errors")) and [c[0] for c in r["calls"]] != [c[0] for c in good["calls"]],
    ("C004", "openai-python"): lambda r, good: r.get("error", "").startswith("AttributeError"),
    ("C004", "openai-node"): lambda r, good: "reading 'arguments'" in r.get("error", ""),
    ("C004", "litellm"): lambda r, good: r.get("calls") == [],
    ("C005", "openai-node"): lambda r, good: "missing `type`" in r.get("error", ""),
    ("C005", "openai-python"): lambda r, good: r.get("types") == [None, None] and r["done"] == [],
    ("C006", "@ai-sdk/openai"): lambda r, good: "Expected 'function.name' to be a string" in r.get("error", "") + " ".join(r.get("errors", [])),
    ("C007", "litellm"): lambda r, good: r.get("calls") == [] and len(good["calls"]) == 2,
    ("C008", "@ai-sdk/openai"): lambda r, good: len(r["calls"]) == 2 and not {c[0] for c in r["calls"]} & {c[0] for c in good["calls"]},
    ("C009", "openai-node"): lambda r, good: r["done"] != good["done"] and len(r["done"]) > len(good["done"]),
    ("C009", "openai-python"): lambda r, good: r["done"] != good["done"],
    ("C010", "openai-node"): lambda r, good: "missing role" in r.get("error", ""),
}
# The key each client has in sse.COMPAT, by the start of the client's name there.
CLIENTS = {"openai-python": "openai-python", "langchain": "langchain", "litellm": "LiteLLM", "openai-node": "openai-node",
           "@ai-sdk/openai": "@ai-sdk/openai"}


def run(url: str, js: Path | None) -> dict:
    out = {"openai-python": openai_python(url), "langchain": langchain(url), "litellm": litellm_builder(url)}
    if js:
        shutil.copy(REPO / "tools" / "client_check.mjs", js / "client_check.mjs")
        done = subprocess.run(["node", "client_check.mjs", url], cwd=js, capture_output=True, text=True, timeout=120)
        out.update(json.loads(done.stdout.strip().splitlines()[-1]))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--js", help="folder with the JavaScript packages installed")
    args = parser.parse_args()
    js = Path(args.js) if args.js else None
    with zoo.running(CLEAN) as url:
        good = run(url, js)
    for client, result in good.items():
        print(f"clean stream | {client}: {json.dumps(result)[:300]}")
        if len(result.get("calls", [])) != 2:
            print("  the client does not rebuild the clean stream; nothing below can be trusted")
            return 1
    wrong = 0
    for fault, (rule, _) in sorted(zoo.COMPAT_FAULTS.items(), key=lambda item: item[1][0]):
        with zoo.running(CLEAN, fault) as url:
            got = run(url, js)
        for client, result in got.items():
            claimed = any(name.startswith(CLIENTS[client]) for name, _, _ in sse.COMPAT[rule])
            if not claimed:
                print(f"{rule} {fault} | {client}: not named by the rule; {'same as clean' if result == good[client] else 'DIFFERS from clean: ' + json.dumps(result)[:200]}")
                continue
            holds = bool(CLAIMS[rule, client](result, good[client]))
            wrong += not holds
            print(f"{rule} {fault} | {client}: {'does what the rule says' if holds else 'DOES NOT do what the rule says'}: {json.dumps(result)[:260]}")
    named = {(rule, key) for rule, sources in sse.COMPAT.items() for key, start in CLIENTS.items()
             if any(name.startswith(start) for name, _, _ in sources) and (js or key in ("openai-python", "langchain", "litellm"))}
    missing = sorted(named - set(CLAIMS)) + sorted(set(CLAIMS) - {(r, k) for r, s in sse.COMPAT.items() for k in CLIENTS})
    print(f"{wrong} claims not confirmed; claims without a check here: {missing or 'none'}")
    return 1 if wrong or missing else 0


if __name__ == "__main__":
    sys.exit(main())
