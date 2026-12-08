# Endpoint Parity

[![tests](https://github.com/tomaionescu/endpoint-parity/actions/workflows/ci.yml/badge.svg)](https://github.com/tomaionescu/endpoint-parity/actions/workflows/ci.yml)
[![real server](https://github.com/tomaionescu/endpoint-parity/actions/workflows/real-server.yml/badge.svg)](https://github.com/tomaionescu/endpoint-parity/actions/workflows/real-server.yml)

Checks that an OpenAI-compatible endpoint serving an open-weight model returns
tool calls and streams the way a client expects.

Servers such as llama.cpp, Ollama and vLLM sit between your request and the
model. They build the prompt and parse the model's output back into structured
`tool_calls`. When that goes wrong the request still returns HTTP 200. The only
symptom is an agent that loops, or a tool call printed as text.

**Status: version 0.5.0. The 12-step plan it was built along is finished and [reviewed](docs/week12-review.md). It is an open-source project maintained at about 2 hours a week; there is no hosted or paid version and none is planned. Early and incomplete.** See [What works today](#what-works-today), [DESIGN.md](DESIGN.md) for how it decides and what was measured, and [LIMITATIONS.md](LIMITATIONS.md) for what it cannot tell you.

## What it has found

- llama.cpp ignored the function named in `tool_choice`; for Qwen 3.5 4B, `parity bisect` over 139 releases named b12999, the release of upstream PR 33701, which fixed it. Already known upstream ([week 11](docs/week11-findings.md)).
- With gpt-oss-20b the same `tool_choice` fault is still present on llama.cpp b13024. No issue of its own found; the description of PR 33701 names gpt-oss among the parsers with the same loop ([KNOWN-BUGS.md](KNOWN-BUGS.md#llamacpp)).
- Ollama: bugs 2 and 3 of issue 14493 are gone from v0.17.6, found by hand and twice by `parity bisect`; tool schema keywords dropped from the prompt up to v0.40.16 are kept from v0.40.17, the release of upstream PR 19686. Both already known upstream ([docs/prompt-set-findings.md](docs/prompt-set-findings.md)).
- llama.cpp b13024 tokenizes "e" plus a combining accent as two tokens where the model's NFC normalizer gives one; the text is equal, only the token-id step sees it. Known upstream, issue 30747 ([docs/prompt-set-findings.md](docs/prompt-set-findings.md)).
- Ollama renders a user message of two text parts as two user turns. Intended upstream: a comment on a merged upstream pull request calls the split intended ([KNOWN-BUGS.md](KNOWN-BUGS.md#ollama)).
- OpenAI's harmony library and the gpt-oss chat template render the same conversation differently in four places, with no server involved. Whether OpenAI knows of it was not looked up ([KNOWN-BUGS.md](KNOWN-BUGS.md#openai-references-for-gpt-oss)).

None of these was reported upstream by this project.

## Try it in one minute, without a model

The repository ships a mock server (the "bug zoo") that replays saved answers
and can inject known serving bugs. The commands need [uv](https://docs.astral.sh/uv/getting-started/installation/);
the package needs Python 3.10 or newer.

```bash
uv sync
uv run parity zoo --fault merged-calls
```

Without `--transcripts` the zoo replays the clean answers, which ship in the wheel, so once the
package is installed the demo needs no clone. There is no PyPI package; without a clone, put
`uvx --from git+https://github.com/tomaionescu/endpoint-parity@v0.5.0` in place of `uv run` in both
commands (checked on 2026-12-06 in that form and with the wheel of the
[0.5.0 release](https://github.com/tomaionescu/endpoint-parity/releases/tag/v0.5.0)).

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
- `--timeout` (default 120) is the seconds one attempt may take. An answer of 429 or 5xx is tried up to 3 times; a request that timed out is not tried again.
- Exit code 0: no failure. 1: at least one failure. 2: bad arguments, no request got an answer, or the endpoint rejected every request (wrong URL, model or key). Code 2 is checked first, and an `error:` line on stderr says which.

**Only point this at endpoints you own or are allowed to test.** Some commercial
providers forbid benchmarking in their terms of service.

## Compare two servers or two releases

`parity check` sends each request once, so it cannot tell you whether a server
now fails more often than before. `parity sample` sends every fixture many
times at a temperature above 0, each request with a seed of its own, and saves
the verdicts in a sample file. `parity compare` reads two sample files, a
baseline and a target, and says for each class of checks whether the target
passes less often than chance can explain.

```bash
uv run parity sample --base-url http://localhost:8080/v1 --model your-model --out baseline.json
# change one thing: the server release, a build flag, the chat template
uv run parity sample --base-url http://localhost:8080/v1 --model your-model --out target.json
uv run parity compare baseline.json target.json --out compare-out
```

- At the default of 10 samples, temperature 0.7, a run is 260 chat requests: 13 fixtures, each non-streamed and streamed, 10 times.
- The seed base is drawn at random and printed. Two files whose seed ranges overlap cannot be compared; pass `--seed-base` to choose one.
- Both files must come from the same version of this tool, the same fixtures, the same temperature and the same number of samples. A different model name or server is allowed and listed in the report.

The five classes. A sample passes, fails or is not counted in each class it belongs to.

| Class | A sample fails it when |
|---|---|
| `answered` | No accepted answer came back: an HTTP error (a 500 included), a body that is not a valid response, a stream without one readable chunk, an error event in the stream, a timeout or a network error. A 429 or other 5xx that three tries did not get past is not counted. |
| `call.made` | A fixture that expects a tool call got none, or got it as text in `content`. |
| `call.valid` | A call that was made has a name or arguments that are wrong. Counted only when `call.made` passed. |
| `text.answer` | A fixture that expects text got a call, call markup in `content`, empty content, or content without the expected fact. |
| `stream.spec` | A streamed answer broke a spec rule (`S001` to `S004`, `S007` to `S011`). |

Every class but `answered` counts a sample only when `answered` passed. An `inconclusive` verdict counts as a failure here: a model that thinks until `max_tokens` fails `call.made` or `text.answer`.

Exit codes. `parity sample`: 0 when the file was written; 2 for bad arguments,
a path that cannot be written, or no accepted answer at all (no file is then
written). `parity compare`: 0 no alarm; 1 at least one class alarms; 2 the files
cannot be read or compared, or `--out` cannot be written.

Before you act on the result:

- An alarm says the two runs differ, not why. The report lists the server fields that differ and the fixtures worth a look.
- No alarm is not proof of no regression. In a simulation, a drop in a class from a pass rate of 0.95 to 0.85 in every fixture was caught in 54 to 63 percent of comparisons at 10 samples (92 percent for `answered`), and in 90 to 95 percent at 20 samples (100 percent for `answered`) (`uv run python tools/rate_sim.py`). When only 70 percent of calls are made, `call.valid` caught the same drop in 41 percent at 10 samples and 81 percent at 20. A drop in only a few fixtures is diluted by the others and caught less often.
- False alarms were counted on one server, one model and one day (below).

On llama.cpp with Qwen 3.5 4B, 12 repeat runs with nothing changed, each on a
freshly started server, were compared with each other in both directions (132
comparisons, because the test is one-sided). 2 alarmed, both with the same run
as the baseline. With answers cut at 180 tokens, so that more fixtures pass
only part of the time, 4 of 132 alarmed, all with the same run as the target:
that one run alarmed against 4 of the 11 others. In both cases `answered` and
`stream.spec` never failed, so only three of the five classes could alarm. The
comparisons share runs, so these are counts, not a false-alarm rate with an
error bar. Details are in
[DESIGN.md, Measured false-alarm behaviour](DESIGN.md#measured-false-alarm-behaviour).

To see an alarm without a model, sample the bug zoo clean, then with a fault
on part of the seeds. `--fault-rate 0.4` gives the fault to about 40 percent of
seeds, decided per seed, so a rerun with the same seeds gets the same answers.

```bash
uv run parity zoo
uv run parity sample --base-url http://127.0.0.1:8089/v1 --model zoo --out clean.json --seed-base 1000
# stop the zoo and start it again with a fault
uv run parity zoo --fault markup-in-content --fault-rate 0.4
uv run parity sample --base-url http://127.0.0.1:8089/v1 --model zoo --out faulty.json --seed-base 5000
uv run parity compare clean.json faulty.json
```

`call.made` alarms and the exit code is 1; the test suite runs the same steps
(tests/test_stats.py). `parity check` sends seed 0 with every request, so it
gets the fault on all of its requests or on none.

How the test works, and what it cannot see: [DESIGN.md, section 6](DESIGN.md#6-statistics).

## Find the release that changed a check

`parity bisect` takes a list of releases, oldest first, and a command that
starts the server of one release. It runs the first and the last release, and
for every counted check that fails on only one of them it finds, by binary
search, the last release before the change and the first one after it. Each
release it needs gets a fresh server, which is stopped afterwards.

To see it without a model, make 20 releases of the bug zoo in which a stream
fault (`no-done`) appears at `r13`. `tools/planted.py` starts the clean zoo for
releases before `--first-bad` and the faulty one from there on:

```bash
printf 'r%02d\n' $(seq 0 19) > releases.txt
uv run parity bisect --releases releases.txt \
  --server-cmd "python tools/planted.py {release} --first-bad r13 --good 'python -m endpoint_parity.cli zoo --transcripts zoo/transcripts/clean --port 8089' --bad 'python -m endpoint_parity.cli zoo --transcripts zoo/transcripts/clean --port 8089 --fault no-done'" \
  --base-url http://127.0.0.1:8089/v1 --model zoo --out bisect-out
```

It runs 7 of the 20 releases, names `r12` and `r13` with `stream.S002` on the
13 streamed fixtures, and exits 0.

On real releases, `tools/release.py` downloads an official llama.cpp or Ollama
build when it is first needed, checks its SHA-256 against the digest GitHub
publishes, and starts it:

```bash
uv run python tools/release.py list ggml-org/llama.cpp b12774 b13024 --asset 'llama-{tag}-bin-macos-arm64.tar.gz' > releases.txt
uv run parity bisect --releases releases.txt \
  --server-cmd "python tools/release.py llamacpp {release} --cache path/to/cache -- -m path/to/model.gguf --alias my-model --port 8081 --jinja" \
  --base-url http://127.0.0.1:8081/v1 --model my-model --only tool-named --on tool. --out bisect-out
```

- Counted by default: prompt parity (`parity.*`), which needs no generated text, and the 9 stream spec rules. Of those, `S004`, `S009` and part of `S010` can only fire on a streamed tool call, so they are as repeatable as the model's decision to call a tool. `--on PREFIX` (repeatable) counts other checks; a check on generated text is only as repeatable as the model.
- A release whose server does not start, or where no request got an answer, is "not run" and stepped over. A release that did not run a check (for example, its server refused that fixture's request) is stepped over for that check. A check that fails at one end and was not run at the other is not located; `bisect.md` lists it on a "Not located:" line.
- Exit code 0: every change lies between two neighbouring releases. 1: a change could only be bracketed: the releases between could not be run or did not run its check. 2: nothing to locate (both ends fail the same counted checks), an end could not be run, or a setup error.
- `--out` must be a directory that holds no earlier bisection (no `bisect.json`, no `probes/`); otherwise exit code 2.
- It assumes each check changes once between the two ends. POSIX only.
- The download of a release counts against the 900 s a server has to start. On a slow line, fill the cache first: `uv run python tools/release.py llamacpp TAG --cache path/to/cache --fetch-only` for each release.

Two real results, on 2026-12-06. On llama.cpp, a named `tool_choice` with Qwen
3.5 4B is fixed from b12999, found by running 9 of 139 releases; that is the release of
the upstream fix, PR 33701. On Ollama, prompt parity of the Qwen 3.5 renderer
over 87 releases names the fix of issue 14493 at 0.17.6 and a fix at 0.20.0
for a nested `required` list. Details in [docs/week11-findings.md](docs/week11-findings.md).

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

`--fixtures` takes a directory or the name of a set that comes with the tool:
`core` (the default), `edge`, `mistral`, `prompt`. A directory of that name in
the current folder wins.

- `--fixtures prompt`: 16 prompt-only fixtures for conversations the core set does not hold (whitespace, text parts, non-ASCII text, tools without parameters, schema keywords, many tools, past calls with every JSON value type, and more). On llama.cpp b13024 14 of 16 pass (one of the two that fail has equal text and different token ids); on Ollama v0.40.21 (Qwen 3.5 renderer, a stand-in model), 7 pass, 6 warn and 3 fail ([docs/prompt-set-findings.md](docs/prompt-set-findings.md)). Token ids are compared only on llama.cpp; on Ollama the text only.
- `--fixtures edge` runs the one conversation servers disagree about so far: one that ends with a tool call. It is not in the default set because no answer is agreed to be right.

Both send no chat request, so they need `--reference`.

### gpt-oss

gpt-oss has two references, both from OpenAI. As this tool feeds a chat request to each, they render 7 of 14 fixtures differently:

```bash
uv sync --extra harmony
uv run parity check --base-url http://localhost:8080/v1 --model gpt-oss-20b --reference harmony
uv run --extra reference parity check --base-url http://localhost:8080/v1 --model gpt-oss-20b --reference path/to/gpt-oss-tokenizer-files
```

- `--reference harmony` renders with OpenAI's harmony library, `openai-harmony`. Its only option is `--reference-options '{"reasoning_effort": "low"}'` (`low`, `medium` or `high`; default `medium`).
- `--reference path/to/gpt-oss-tokenizer-files` renders with the chat template OpenAI publishes on Hugging Face, as for any other model.
- The two differ in four ways: the developer message ending, past tool calls, tool results, and nested tool parameters ([KNOWN-BUGS.md](KNOWN-BUGS.md#openai-references-for-gpt-oss)). With the GGUF file measured, llama.cpp's prompt equals the template's on 12 of 13 fixtures. So with `--reference harmony` a `fail` on these lines is a difference between the two references, not shown to be a server fault.
- The library downloads a 3.6 MB vocabulary on first use and caches it. To work offline, put `o200k_base.tiktoken` in a folder and set `TIKTOKEN_ENCODINGS_BASE` to that folder.
- PyPI has no `openai-harmony` wheel for Intel Macs; there it is built from source, which needs Rust.
- Harmony writes no date unless given one; the template writes today's. When the server's prompt has a `Current date:` line, the reference is rendered with the same date and one `parity.date_adopted` line says so (`skipped`, or `warn` when the date is more than one day from today). The date itself is not compared.

Measured once, on llama.cpp build b12774 with gpt-oss-20b: 7 of 13 prompts equal with `--reference harmony`, 12 of 13 with the template ([docs/week10-findings.md](docs/week10-findings.md)).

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
far; other formats get `skipped`, a gpt-oss call left as text included.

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

- 33 fixture files. The default `core` set has 13: plain chat, a system prompt, tool calls (auto, required, named, nested arguments, non-ASCII arguments, parallel), tool results sent back as a string and as content parts, a tool description with `<`, `>` and `&`, a past tool call with nested arguments, and a past tool call with reasoning before it. Also `edge` (1), `mistral` (3) and `prompt` (16 prompt-only fixtures), chosen with `--fixtures NAME`.
- Each fixture runs non-streamed and streamed. The raw stream is read chunk by chunk, not through an SDK.
- 9 stream rules that fail a run (`S001` to `S004` and `S007` to `S011`) and 10 client-compat warnings (`C001` to `C010`), each with its source: [docs/stream-rules.md](docs/stream-rules.md).
- The bug zoo with 32 injectable changes: 9 that break a stream rule, 10 that trigger a client warning, 6 that are legal and must change nothing, 7 others. Each is applied to every saved answer as a test ([table](docs/week7-findings.md#3-zoo-faults)).
- Property tests for the stream checker: a message must come out the same however the stream is cut ([week 7](docs/week7-findings.md#2-property-tests)).
- Prompt parity against the reference template, for llama.cpp and Ollama, against mistral-common for llama.cpp, and against OpenAI's harmony library for gpt-oss ([gpt-oss](#gpt-oss)).
- Tool-call markup in `content` is also found in the gpt-oss form (`<|channel|>`, `<|message|>`, `<|call|>`, `<|constrain|>`, `to=functions.`).
- A GitHub Action that runs the check and posts the report on the pull request; run on GitHub against the bug zoo only ([Run it in CI](#run-it-in-ci)).
- Triage of a missing tool call into serving fault or model fault.
- A prompt difference explained in words.
- A per-release log of prompt parity for Ollama ([WATCH.md](WATCH.md)).
- Rate statistics: `parity sample` and `parity compare`, an exact stratified test of pass rates in five check classes, baseline run against target run ([Compare two servers or two releases](#compare-two-servers-or-two-releases)).
- `parity bisect`: the release at which a check starts or stops failing, with official llama.cpp and Ollama builds fetched by `tools/release.py` ([Find the release that changed a check](#find-the-release-that-changed-a-check)).

Not built yet: prompt parity for vLLM.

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
  thinking on. With thinking off, 0.40.19 still drops past reasoning. In week 11,
  `parity bisect` over 87 releases named 0.17.6 again ([docs/week11-findings.md](docs/week11-findings.md)).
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
- Validating 10,000 chunks takes 25.7 to 28.5 ms (recorded and hand-made streams) on one Mac with Apple Silicon, with Python 3.14 (`uv run python tools/bench_stream.py`, 2026-12-05).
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

The repository is also a GitHub Action. It runs `parity check` against an
endpoint you started earlier in the same job, writes the report to the job
summary, and posts it as a comment on the pull request.

```yaml
name: endpoint parity
on: [pull_request, workflow_dispatch]
permissions:
  contents: read
  pull-requests: write
jobs:
  parity:
    runs-on: ubuntu-latest
    steps:
      - name: Start the endpoint
        run: |
          your-server-command --port 8080 &
          for i in $(seq 90); do curl -sf http://127.0.0.1:8080/v1/models && break; sleep 2; done
      - uses: tomaionescu/endpoint-parity@v0.5.0
        with:
          base-url: http://127.0.0.1:8080/v1
          model: your-model
          api-key: ${{ secrets.PARITY_API_KEY }}
      - uses: actions/upload-artifact@v7
        if: always()
        with:
          name: parity-out
          path: parity-out
```

The `v0.5.0` tag marks a commit whose self-test ran green on GitHub.

Replace the two `your-...` placeholders with your server command and model name.

| Input | Required | Default | What it does |
|---|---|---|---|
| `base-url` | yes | | The endpoint, for example `http://127.0.0.1:8080/v1` |
| `model` | yes | | The model name the endpoint expects |
| `api-key` | no | `""` | API key, if the endpoint needs one. Only the check step gets it, as `PARITY_API_KEY` |
| `reference` | no | `""` | Passed as `--reference` (a tokenizer directory, `mistral:VERSION` or `harmony`); turns on prompt parity |
| `reference-options` | no | `""` | Passed as `--reference-options` (a JSON object) |
| `extras` | no | `""` | Optional dependencies to install, separated by spaces: `reference`, `mistral`, `harmony` |
| `out` | no | `parity-out` | Report directory, relative to the workspace |
| `comment` | no | `"true"` | `"true"` to post or update the pull-request comment |
| `github-token` | no | `${{ github.token }}` | Used only for the comment |
| `comment-author` | no | `github-actions[bot]` | Login of the bot that posts the comment with `github-token`; only its own comment is updated |

Outputs: `exit-code` (0, 1 or 2, as for `parity check`) and `report` (the path of `report.md`).

- The step posts one comment per pull request and updates it on later runs. The job fails on exit code 1 or 2, after the comment is posted.
- Only a comment whose author is the bot named in `comment-author` is updated. A comment that someone else starts with the same hidden marker, `<!-- endpoint-parity -->`, is left alone. With a GitHub App token, set `comment-author` to the app's bot login. With a personal access token the author is not a bot, so each run posts a new comment.
- On a pull request from a fork the token is read-only. The report is then in the job summary only, and a warning says so. The same holds for Dependabot.
- Do not switch the workflow to `pull_request_target` to get the comment on forks: the job would start a server from the fork's code with a write token and your secrets.
- A problem with the comment or the job summary never changes the job result. It shows as a warning, and the job result is still the check's exit code.
- Pin a commit SHA instead of the tag if you want this repository's code not to move. Up to 0.5.0 its dependencies still moved: they were resolved when the job ran, in a step that holds your API key. Since Unreleased the Action runs with `uv run --locked` against the `uv.lock` in this repository, so a SHA also pins the library versions; the Action's self-test ran green on GitHub on 2026-12-08 (commit 19b34d7) this way. The build backend (hatchling and what it needs) is not in the lock and still resolves when the job runs, in that same step.
- The step deletes `report.md` and `run.json` in `out` before the check, so a report from an earlier run in the same workspace is never posted.
- For prompt parity, add `reference: path/to/tokenizer-files` and `extras: reference`; the tokenizer files must then be in the job. For gpt-oss, `reference: harmony` and `extras: harmony`.

What was run: the self-test in `.github/workflows/action-selftest.yml` starts the bug zoo and runs the Action from this repository (`uses: ./`), once clean and once with a fault. It ran green on GitHub on [pull request 1](https://github.com/tomaionescu/endpoint-parity/pull/1), where the Action posted its comment; a step of the self-test fails if the pull request ever holds more than one such comment. Everything else about the comment path is tested against mock servers (`tests/test_action.py`, `tests/test_comment.py`). The Action has not been run against a real model server, on a pull request from a fork, or from another repository.

`.github/workflows/real-server.yml`, added in 0.4.0, runs `parity check` and a planted bisection against a llama.cpp release build on Linux, without the Action. It ran green on 2026-12-06. In 0.5.0 it got a step that runs the `prompt` set against llama.cpp b13024 and expects 14 equal prompts and the two known differences, and a manual trigger (`workflow_dispatch`) with an input `llamacpp` for another release tag. The step ran green on GitHub on 2026-12-06; the manual trigger has not been used.

## How this differs from Model Serving Minefield

[Model Serving Minefield](https://github.com/Blackwellboy/model-serving-minefield)
is a larger, established registry of serving traps with a live probe. Use it
for ignored settings, output caps, sampling defaults and reasoning-channel
problems. This project aims only at what it does not describe: token-level
prompt parity against a reference renderer, chunk-level validation of streamed
tool calls, and attribution of a failure to the server or the model.

Going by their README files, small projects now do parts of this too:
[template-studio](https://github.com/ranjankumar-gh/template-studio) compares token ids from llama.cpp and vLLM with the reference template, and
[toolcall-conformance](https://github.com/LeeGyeongPil/toolcall-conformance),
[oaiconform](https://github.com/thousand-ships/oaiconform) and
[oaiprobe](https://github.com/Yi-111-a/oaiprobe) check streamed tool calls of an OpenAI-compatible endpoint.
None was run; no tool was found that bisects server releases for a change in tool-calling behaviour ([docs/week12-review.md, section 5](docs/week12-review.md#5-the-plans-stop-signs-checked-on-2026-12-06)).

## Development

```bash
uv run --extra reference --extra mistral --extra harmony pytest
HYPOTHESIS_PROFILE=explore uv run --extra reference --extra mistral --extra harmony pytest tests/test_properties.py   # 3,000 random examples per property, 60 per saved stream or fault
uv run python tools/zoo_matrix.py   # every zoo fault on every saved answer
uv run --extra mistral python tools/mistral_effect.py URL URL_WITH_OVERRIDE docs/evidence/mistral   # the Mistral output and prefill measurements; needs two running llama.cpp servers
python tools/synth_transcripts.py   # regenerate the hand-made transcripts
uv run --extra reference --extra harmony python tools/harmony_vs_template.py path/to/gpt-oss-tokenizer-files OUT.json   # harmony against the gpt-oss chat template, no server
uv run --extra reference python tools/aa_runs.py URL MODEL 5 [path/to/tokenizer-files]   # run the core fixtures 5 times against one endpoint; prints requests, wall time and whether the verdicts agree (the detail text is not compared)
uv run python tools/power.py   # the pooled Fisher exact test arithmetic the roadmap planned; nothing is measured
uv run python tools/rate_sim.py   # simulated false-alarm rate and power of `parity compare`; no network, about 30 seconds
uv run python tools/aa_rate.py --server-cmd "llama-server -m FILE --port 8081 --jinja -c 16384 -np 4" --base-url http://127.0.0.1:8081/v1 --model NAME --out DIR   # sample one server 12 times, each on a freshly started server, and count how often compare alarms; POSIX only
uv run --extra reference python tools/bisect_trials.py --good "SERVER COMMAND" --bad "SERVER COMMAND WITH A FAULT" --base-url URL --model NAME --out DIR -- --reference path/to/tokenizer-files --prompt-only   # 10 bisections of a planted regression over 64 made-up releases, through tools/planted.py
uvx ruff@0.17.6 check --isolated --select E9,F src tools tests   # the lint CI runs
uv run python tools/release.py list ggml-org/llama.cpp FIRST LAST --asset 'llama-{tag}-bin-macos-arm64.tar.gz'   # official releases with that build, lowest version first; `llamacpp TAG` and `ollama TAG` download one, check its digest and start it; with `--fetch-only` they only download and unpack
```

The tests that compare with a real tokenizer run only when `PARITY_REFERENCE_DIR` names a directory with a model's
tokenizer files; without it they are skipped. They were written for Qwen 3.5 and pass with the files of Qwen/Qwen3.5-4B
(revision 851bf6e) and Qwen/Qwen3.5-0.8B (revision 2fc0636), run on 2026-12-08. Up to 0.5.0 one of them failed with the
0.8B files, whose template has thinking off by default; it now sets thinking on. The Mistral tests are skipped without
the `mistral` extra, and the harmony tests without the `harmony` extra or without the vocabulary download.

`tools/power.py`, `tools/rate_sim.py`, `tools/aa_rate.py` and `tools/bisect_trials.py` import the package, and `tools/release.py` imports httpx, so run them with `uv run python`, not a bare `python`.

To save real answers as zoo transcripts: `parity check ... --record some/dir`.

CI (`.github/workflows/ci.yml`) runs the test suite on Linux and macOS, Python 3.10 and 3.14, with a 20-minute limit per job. In 0.5.0 it got a job `wheel` (Linux) that runs the lint above, builds the wheel with `uv build`, and runs the zoo demo from the built wheel in an empty folder, expecting exit code 1 and `stream.S009`. All five jobs ran green on GitHub on 2026-12-06 at 0.5.0. At 0.4.0 the macOS job with Python 3.14 did not finish ([INCIDENTS.md](INCIDENTS.md)).
Since Unreleased every `uv run` in the workflows has `--locked`, every action is pinned by a commit SHA, every job has a
time limit, a newer push to the same branch cancels the older run (except on `main`), and `real-server.yml` also runs
the real-tokenizer tests with the Qwen 3.5 0.8B files it downloads. All three workflows ran green on GitHub on 2026-12-08 (commit 19b34d7);
the real-tokenizer tests were run locally with the same three files.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) (wrong verdicts, fixtures, code changes) and [SECURITY.md](SECURITY.md) (what the tool writes to disk, and how to report a vulnerability).

## Licence

Apache-2.0.
