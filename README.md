# Endpoint Parity (working name)

Checks that an OpenAI-compatible endpoint serving an open-weight model returns
tool calls and streams the way a client expects.

Servers such as llama.cpp, Ollama and vLLM sit between your request and the
model. They build the prompt and parse the model's output back into structured
`tool_calls`. When that goes wrong the request still returns HTTP 200. The only
symptom is an agent that loops, or a tool call printed as text.

**Status: week 2 of 12. Early and incomplete.** See [What works today](#what-works-today).

## Try it in one minute, without a model

The repository ships a mock server (the "bug zoo") that replays saved answers
and can inject known serving bugs.

```bash
uv sync
uv run parity zoo --transcripts zoo/transcripts/clean --fault merged-calls
```

In a second terminal:

```bash
uv run parity check --base-url http://127.0.0.1:8089/v1 --model zoo
```

The report shows `stream.S009` on the `tool-parallel` fixture: two tool calls
were streamed under one index. The exit code is 1.

## Check your own endpoint

```bash
uv run parity check --base-url http://localhost:8080/v1 --model your-model --out parity-out
```

- The API key, if any, is read from the `PARITY_API_KEY` environment variable. It is never written to disk.
- Requests use `temperature: 0`, `seed: 0` and `max_tokens: 1024`. A full run is 24 requests.
- Exit code 0: no failure. 1: at least one failure. 2: bad arguments, or no request got an answer.

**Only point this at endpoints you own or are allowed to test.** Some commercial
providers forbid benchmarking in their terms of service.

## Compare the server's prompt with the model's own template

```bash
uv sync --extra reference
uv run parity check --base-url http://localhost:8080/v1 --model your-model --reference path/to/tokenizer-files
```

`--reference` is a directory with the tokenizer files and chat template the
model's authors published (no weights). The tool asks the server for the prompt
it builds for each fixture and compares it with what the reference template
builds. No text is generated, so the model cannot be the cause of a difference.

- llama.cpp: uses `/apply-template` and `/tokenize`; text and token ids are compared.
- Ollama: uses an undocumented debug field, `_debug_render_only`; text only. It can disappear in any release.
- Other servers: reported as `skipped`.
- `--reference-options '{"enable_thinking": false}'` passes template options to both sides.

A prompt that differs only in the order of JSON keys is a `warn`. Any other difference is a `fail`.

## What the outcomes mean

| Outcome | Meaning |
|---|---|
| `fail` | The response is broken for a client: unparsed tool-call markup in `content`, arguments that are not JSON, a malformed stream. |
| `warn` | Legal, but known to break strict clients. |
| `inconclusive` | The model may simply have chosen this (for example, it did not call the tool). Not evidence of a server bug. |
| `skipped` | The request got no answer (network error, 429, 5xx). |

A `fail` today says the response is broken. It does not yet say whether the
server or the model caused it. That is planned (replay triage).

## What works today

- 12 fixtures: plain chat, a system prompt, tool calls (auto, required, named, nested arguments, non-ASCII arguments, parallel), tool results sent back as a string and as content parts, a tool description with `<`, `>` and `&`, and a past tool call with nested arguments.
- Each fixture runs non-streamed and streamed. The raw stream is read chunk by chunk, not through an SDK.
- Stream rules `S001` to `S010`, listed in [`sse.py`](src/endpoint_parity/sse.py).
- The bug zoo with six injectable faults, used as the test suite.
- Prompt parity against the reference template, for llama.cpp and Ollama.

Not built yet: prompt parity for vLLM, telling a server fault from a model fault, rate statistics, bisecting
across runtime releases.

## First real run

Ollama 0.40.19 with `qwen3.5:4b`, on 2026-12-02: 8 fixtures pass, 1 is
inconclusive, 1 fails. The raw answers are saved in
`zoo/transcripts/ollama-0.40.19-qwen3.5-4b` and replayed by the tests.

- `tool-named` fails: the request sets `tool_choice` to a named function, and
  Ollama answers 200 with plain text. Ollama's documentation lists `tool_choice`
  as unsupported, so this is a known limit, not a new bug. The point is that the
  setting is accepted silently.
- `plain-chat` is inconclusive: the model spent all 1024 tokens reasoning and
  returned no content.

The answers in `zoo/transcripts/clean` are hand-made and stand for a perfect server.

## First prompt-parity result

Qwen 3.5 4B on 2026-12-02, details in [docs/week2-findings.md](docs/week2-findings.md):

- llama.cpp 1.1.0: all 12 prompts identical to the reference, text and token ids.
- Ollama 0.40.19: tool definitions have their JSON keys reordered (`warn`); `<`, `>`
  and `&` in a tool description become `\u003c`, `\u003e`, `\u0026` (`fail`); past
  tool-call arguments are written without spaces (`fail`).

Whether these differences change what the model answers is not measured.

## How this differs from Model Serving Minefield

[Model Serving Minefield](https://github.com/Blackwellboy/model-serving-minefield)
is a larger, established registry of serving traps with a live probe. Use it
for ignored settings, output caps, sampling defaults and reasoning-channel
problems. This project aims only at what it does not describe: token-level
prompt parity against a reference renderer, chunk-level validation of streamed
tool calls, and attribution of a failure to the server or the model.

## Development

```bash
uv run pytest
python tools/synth_transcripts.py   # regenerate the hand-made transcripts
```

To save real answers as zoo transcripts: `parity check ... --record some/dir`.

## Licence

Apache-2.0.
