# Endpoint Parity (working name)

Checks that an OpenAI-compatible endpoint serving an open-weight model returns
tool calls and streams the way a client expects.

Servers such as llama.cpp, Ollama and vLLM sit between your request and the
model. They build the prompt and parse the model's output back into structured
`tool_calls`. When that goes wrong the request still returns HTTP 200. The only
symptom is an agent that loops, or a tool call printed as text.

**Status: version 0.1.0, week 8 of a 12-week plan. Early and incomplete.** See [What works today](#what-works-today), [DESIGN.md](DESIGN.md) for how it decides and what was measured, and [LIMITATIONS.md](LIMITATIONS.md) for what it cannot tell you.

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
were streamed under one index. The merged call also fails
`tool.arguments_invalid_json` and gives a `stream.C001` warning and a
`stream.shape_differs` line. The exit code is 1.

## Check your own endpoint

```bash
uv run parity check --base-url http://localhost:8080/v1 --model your-model --out parity-out
```

- The API key, if any, is read from the `PARITY_API_KEY` environment variable. It is never written to disk.
- Requests use `temperature: 0`, `seed: 0` and `max_tokens: 1024`. A full run is 26 chat requests: 13 fixtures, each non-streamed and streamed.
- Exit code 0: no failure. 1: at least one failure. 2: bad arguments, no request got an answer, or the endpoint rejected every request (wrong URL, model or key). Code 2 is checked first.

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
- `--reference mistral:v3` (after `uv sync --extra mistral`) compares token ids with Mistral's own tokenizer library, mistral-common, in place of a chat template. llama.cpp only. See [week 7](docs/week7-findings.md).
- `--reference-options '{"enable_thinking": false}'` passes template options to the reference and to the server's render route. The chat requests are not changed. On Ollama only `enable_thinking: false` can be passed; other options skip prompt parity.

A prompt that differs only in the order of JSON keys is a `warn`. Any other difference is a `fail`.

A failure says what differs, for example `generation prompt missing`,
`</think> appears 1 times in the reference and 0 in the server's prompt` or
`the server writes "<" as \u003c`. These lines compare text; they do not know
JSON or the template's structure.

`--prompt-only` sends no chat request, so nothing is generated:

```bash
uv run parity check --base-url http://localhost:11434/v1 --model qwen3.5:4b --reference path/to/tokenizer-files --prompt-only
```

`--fixtures src/endpoint_parity/fixtures/edge` runs the one conversation
servers disagree about so far: one that ends with a tool call. It is not in the
default set because no answer is agreed to be right. It sends no chat request,
so it needs `--reference`.

## Serving fault or model fault

With `--reference`, a fixture that expects a tool call and whose answer has no
usable one, or a call with arguments that are not JSON, can get a `triage` line. The attribution is the start of the line's
text, `serving:` or `model:`; it is not an outcome of its own.

- `triage.content`: the server left the model's call as text in `content`. The
  tool parses that text the way the model's template writes calls. A well-formed
  call is a `fail` starting `serving:`: the server returned a call as text.
  Anything else is `inconclusive` and starts `model:`. One line per mode. This
  needs no extra request and works on any server.
- `triage.replay`: every mode's answer ended by itself with no call, or with at
  least one call whose arguments are not JSON, and no call was left as text. The
  reference prompt is sent once to the server's raw completion route
  (llama.cpp, Ollama). If the raw run never finishes thinking, it is
  `inconclusive` with `model:`. Otherwise, if its reasoning text is not
  identical to the chat answer's, it is `skipped`. If it is, the token limit or
  anything short of a well-formed call (no call, a malformed or a wrong call) gives
  `inconclusive` with `model:`, and a well-formed call
  gives `serving:` (a `fail` when the chat answer failed, a `warn` otherwise). It is also
  `skipped` when the answer has no reasoning text, when `--reference-options` is
  set, or when the server has no known raw route.

Not triaged: an ignored forced `tool_choice`, a call to another offered tool, and
an answer cut off at `max_tokens` ([src/endpoint_parity/triage.py](src/endpoint_parity/triage.py)).
Only the `<tool_call>` formats of Qwen and Hermes-style templates are parsed so
far; other formats get `skipped`.

## What the outcomes mean

| Outcome | Meaning |
|---|---|
| `fail` | The response is broken for a client: unparsed tool-call markup in `content`, arguments that are not JSON (`inconclusive` when the answer was cut off at `max_tokens` inside that call, or when Python's parser gives up on a huge number or deep nesting), a malformed stream, or an HTTP error for a valid request. |
| `warn` | Legal, but risky for a client. A `stream.C…` warning names the client library that mishandles it. A warning never changes the exit code. |
| `inconclusive` | The model may simply have chosen this (for example, it did not call the tool). Not evidence of a server bug. |
| `skipped` | The check could not run. For a chat request: a network error, a timeout, or a 429 or any 5xx other than 500 that three tries did not get past (a 500 that survives the tries is the server's answer, and a `fail`). For prompt parity and triage: the server has no route for it, the route or the reference refused the conversation or returned an error, or the comparison does not apply. |

A `fail` says the response is broken. With `--reference`, a `triage` line
adds who caused a missing tool call, when that can be shown: its text starts with
`serving:` or `model:`. A `skipped` triage line has neither. See [Serving fault or model fault](#serving-fault-or-model-fault).

## What works today

- 13 fixtures: plain chat, a system prompt, tool calls (auto, required, named, nested arguments, non-ASCII arguments, parallel), tool results sent back as a string and as content parts, a tool description with `<`, `>` and `&`, a past tool call with nested arguments, and a past tool call with reasoning before it.
- Each fixture runs non-streamed and streamed. The raw stream is read chunk by chunk, not through an SDK.
- 9 stream rules that fail a run (`S001` to `S004` and `S007` to `S011`) and 10 client-compat warnings (`C001` to `C010`), each with its source: [docs/stream-rules.md](docs/stream-rules.md).
- The bug zoo with 31 injectable changes: 9 that break a stream rule, 10 that trigger a client warning, 6 that are legal and must change nothing, 6 others. Each is applied to every saved answer as a test ([table](docs/week7-findings.md#3-zoo-faults)).
- Property tests for the stream checker: a message must come out the same however the stream is cut ([week 7](docs/week7-findings.md#2-property-tests)).
- Prompt parity against the reference template, for llama.cpp and Ollama, and against mistral-common for llama.cpp.
- Triage of a missing tool call into serving fault or model fault.
- A prompt difference explained in words.
- A per-release log of prompt parity for Ollama ([WATCH.md](WATCH.md)).

Not built yet: prompt parity for vLLM, rate statistics, bisecting
across runtime releases.

## First real run

Ollama 0.40.19 with `qwen3.5:4b`, on 2026-12-02, on the 10 fixtures of week 1:
8 fixtures pass, 1 is inconclusive, 1 fails. The raw answers are saved in
`zoo/transcripts/ollama-0.40.19-qwen3.5-4b` and replayed by the tests. Answers
for 3 more fixtures were added later; replaying all 13 today gives 11 pass,
1 inconclusive, 1 fail.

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

## First triage result

Same model and date, details in [docs/week3-findings.md](docs/week3-findings.md):

- llama.cpp started with `--skip-chat-parsing` (its output parser off): 6 fixtures
  come back with the call as text, and triage reports `serving` on all 6.
- llama.cpp with default settings: 12 of 12 pass, no triage line.
- Ollama gave three different answers to one identical request at
  `temperature: 0`, depending on what ran before it. One run on Ollama is one sample.

## A reported issue, tested on old and current releases

Ollama issue [14493](https://github.com/ollama/ollama/issues/14493), details in [docs/week4-findings.md](docs/week4-findings.md):

- Two of its prompt bugs (wrong tool-call layout, reasoning not closed before a
  call) reproduce on 0.17.4 and 0.17.5 and are fixed from 0.17.6 on, with
  thinking on. With thinking off, 0.40.19 still drops past reasoning.
- The third (no new assistant turn) is still in 0.40.19, but only for a
  conversation that ends with a tool call. With a tool result after the call,
  every release tested opens the new turn.
- Penalties are applied by both runners of 0.40.19. The runner the issue blames
  is no longer in that release, so this does not test the original claim.

## Stream rules with two severities

Details in [docs/week6-findings.md](docs/week6-findings.md).

- A spec rule fails the run: the stream breaks the OpenAI API description or cannot be put back together.
- A compat rule only warns: the stream is allowed, but a named client mishandles it. The warning names the client and its version and links the source lines, for example `stream.C001` for a function name sent twice, which openai-python 3.62.2 joins into `get_weatherget_weather`.
- Clients examined: openai-python, openai-node, the Vercel AI SDK, LangChain, LiteLLM (seven packages; six are behind a rule). `tools/client_check.py` reruns 18 of the 19 claims against the real library, on its plain streaming helper; the findings say what that leaves out.
- Validating 10,000 chunks takes 25.7 to 28.5 ms (recorded and hand-made streams) on an Apple Silicon Mac with Python 3.14 (`uv run python tools/bench_stream.py`, 2026-12-05).
- The recorded Ollama 0.40.19 and llama.cpp 1.1.0 streams trigger no compat warning.

## Watching upstream releases

`tools/watch.py` downloads one Ollama release, checks its checksum, runs it on
its own port with its own model folder, and appends one row to
[WATCH.md](WATCH.md): prompt parity on the core fixtures and what changed since
the last row for the same renderer. macOS only. It is run by hand; nothing is scheduled.

```bash
uv run --extra reference python tools/watch.py --reference path/to/tokenizer-files
```

- [KNOWN-BUGS.md](KNOWN-BUGS.md): the differences found so far, the fixture that shows each, and the upstream report if there is one.
- [INCIDENTS.md](INCIDENTS.md): times this tool or its documents were wrong.
- [DESIGN.md](DESIGN.md): how the tool decides, and what was measured.
- [LIMITATIONS.md](LIMITATIONS.md): what a run cannot tell you.
- [CHANGELOG.md](CHANGELOG.md): what each version contains.
- [docs/week5-writeup.md](docs/week5-writeup.md): the first write-up, with a reproducer that needs `curl` and `python3` but not this tool.

## Run it in CI

A GitHub Actions job that starts your server, checks it and keeps the report.
Version 0.1.0 is not on PyPI, so the job installs from a checkout: replace
`OWNER/endpoint-parity` with where your copy of this repository lives, and the
two `your-...` placeholders with your server command and model name. This
example has not been run on a hosted runner.

```yaml
name: endpoint parity

on: [push, workflow_dispatch]

permissions:
  contents: read

jobs:
  parity:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          repository: OWNER/endpoint-parity
          path: endpoint-parity
      - uses: astral-sh/setup-uv@v10.4.2
      - name: Start the endpoint
        run: |
          your-server-command --port 8080 &
          for i in $(seq 90); do curl -sf http://127.0.0.1:8080/v1/models && break; sleep 2; done
      - name: Check the endpoint
        env:
          PARITY_API_KEY: ${{ secrets.PARITY_API_KEY }}
        run: uv run --project endpoint-parity parity check --base-url http://127.0.0.1:8080/v1 --model your-model --out parity-out
      - uses: actions/upload-artifact@v7
        if: always()
        with:
          name: parity-out
          path: parity-out
```

The check step fails the job on exit code 1 (a failure) or 2 (bad arguments, no
answer, or the endpoint rejected every request). The report is uploaded when one
was written: a run that exits 2 because of bad arguments or because every
request was rejected leaves no report. Add `--extra reference` after
`uv run` and `--reference path/to/tokenizer-files` to the command for prompt
parity; the tokenizer files must then be in the job.

## How this differs from Model Serving Minefield

[Model Serving Minefield](https://github.com/Blackwellboy/model-serving-minefield)
is a larger, established registry of serving traps with a live probe. Use it
for ignored settings, output caps, sampling defaults and reasoning-channel
problems. This project aims only at what it does not describe: token-level
prompt parity against a reference renderer, chunk-level validation of streamed
tool calls, and attribution of a failure to the server or the model.

## Development

```bash
uv run --extra reference --extra mistral pytest
HYPOTHESIS_PROFILE=explore uv run --extra reference --extra mistral pytest tests/test_properties.py   # 3,000 random examples per property, 60 per saved stream or fault
uv run python tools/zoo_matrix.py   # every zoo fault on every saved answer
uv run --extra mistral python tools/mistral_effect.py URL URL_WITH_OVERRIDE docs/evidence/mistral   # the Mistral output and prefill measurements; needs two running llama.cpp servers
python tools/synth_transcripts.py   # regenerate the hand-made transcripts
uv run --extra reference python tools/aa_runs.py URL MODEL 5 [path/to/tokenizer-files]   # run the core fixtures 5 times against one endpoint; prints requests, wall time and whether the verdicts agree (the detail text is not compared)
python tools/power.py   # the Fisher exact test arithmetic for the planned rate check; nothing is measured
```

The tests that compare with a real tokenizer run only when `PARITY_REFERENCE_DIR` names a directory with a model's
tokenizer files (they were written for Qwen 3.5); without it they are skipped. The Mistral tests are skipped without
the `mistral` extra.

To save real answers as zoo transcripts: `parity check ... --record some/dir`.

## Licence

Apache-2.0.
