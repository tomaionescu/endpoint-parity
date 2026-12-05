# Limitations

What a run of version 0.1.0 cannot tell you, and what was not built or not measured.
Most lines name the file where the behaviour is, or the findings document where the measurement is.

## What a pass does not mean

- A pass covers 13 core fixtures, one model, one server version and one answer per mode at `temperature: 0`. It says nothing about other conversations, models or releases.
- One run is one sample. Ollama 0.40.19 gave three different answers to one identical request at `temperature: 0`, depending on what ran before it ([docs/week3-findings.md](docs/week3-findings.md)). Run a fixture several times before you call a result near a limit stable.
- Exit code 0 includes `warn`, `inconclusive` and `skipped`: a run in which some requests timed out or were rate-limited still exits 0. Read the report, not only the exit code (`src/endpoint_parity/cli.py`).
- `inconclusive` means the tool cannot tell a server fault from a model choice. It is not a pass.
- The tool does not measure answer quality and does not detect quantized or swapped weights.
- Whether a prompt difference changes what the model answers was measured in two Qwen cases and on three Mistral prompts, with no rate ([KNOWN-BUGS.md](KNOWN-BUGS.md)).
- Nothing was tested under load or on more than one GPU. Every measurement ran on one Apple Silicon Mac. A load bug such as vLLM issue 42696 (the end of one tool call streamed under the next index) is only simulated, by the zoo fault `tail-leaked` (`src/endpoint_parity/zoo.py`).

## Servers and models covered

- Measured servers: llama.cpp 1.1.0 and Ollama 0.40.19, plus older Ollama releases in the watch. vLLM, SGLang, LM Studio and hosted providers were not measured. The vLLM render route was read in source, not run ([docs/week2-findings.md](docs/week2-findings.md)).
- Measured models: Qwen 3.5 4B, one Mistral 7B Instruct v0.3 GGUF file, and a random-weight stand-in for the watch. Qwen 3.5 27B, gpt-oss and Gemma: not done.
- A finding is about one model file on one machine. Do not read it as a claim about other files, sizes or families ([KNOWN-BUGS.md](KNOWN-BUGS.md)).
- Mistral was not tested on Ollama, and only the `v3` tokenizer name was run against a server ([docs/week7-findings.md](docs/week7-findings.md)).
- The core set has 13 fixtures; the plan asked for about 60. Fixtures that end with an assistant tool call are in `src/endpoint_parity/fixtures/edge`, because servers disagree on the right answer, and they need `--reference`.

## Prompt parity

- The tool itself needs no weights: the reference is the model's tokenizer files and chat template (`src/endpoint_parity/reference.py`). Token ids are compared only on llama.cpp, through `/tokenize`, and that server needs the model file loaded, as it does to answer at all.
- Ollama has no documented render route. The tool uses the undocumented `_debug_render_only` field, which returns prompt text but no token ids, and can disappear in any release (`src/endpoint_parity/parity.py`).
- That the text from `_debug_render_only` is what Ollama feeds the model was not verified. On llama.cpp, week 7 checked for one Mistral model that the chat route runs the prompt `/apply-template` shows.
- On Ollama, the only reference option that can be passed is `{"enable_thinking": false}`, sent as `reasoning_effort: "none"`. That mapping is the author's; any other option gives `parity.render_failed` (`src/endpoint_parity/parity.py`).
- `--reference-options` changes the reference and the render route, not the chat requests.
- Servers other than llama.cpp and Ollama get one `parity.no_render_route` line, outcome `skipped`.
- The token-count proxy (`usage.prompt_tokens`) is not used: on 8 prompts that differed only in JSON key order, 6 had the same count. It was not measured on other kinds of difference ([docs/week2-findings.md](docs/week2-findings.md)).
- The template that llama.cpp reports in `/props` is not compared by code, only its presence is used to detect the server.
- A `warn` (JSON key order only) gets no token-id comparison.
- With `mistral:` references only token ids are compared, there is no text diff, and 4 of the 13 core fixtures are refused by mistral-common and reported `skipped`.
- The diff explanation compares text. It does not know JSON or the template's structure, and above a size bound it reports only the first difference (`src/endpoint_parity/explain.py`).

## Triage

- Triage runs only with `--reference` and only on fixtures that expect a tool call (`src/endpoint_parity/triage.py`).
- Only the two `<tool_call>` layouts used by Qwen and Hermes-style templates are parsed. Other formats, including Mistral's `[TOOL_CALLS]`, get `skipped`.
- Not triaged: an ignored forced `tool_choice`, a call to another offered tool, and an answer cut off at `max_tokens`.
- Replay needs a raw completion route. Only llama.cpp `/completion` and Ollama `/api/generate` with `raw: true` are known; other servers get `skipped`.
- Replay also needs reasoning text in the non-streamed answer, identical in the raw run. A model that does not return reasoning text cannot be replayed. On Ollama the reasoning matched on 3 of 10 fixtures, on llama.cpp on 10 of 10, one request at a time. With concurrent requests, as the tool sends them, it differed on 1 of 12 fixtures on llama.cpp ([docs/week3-findings.md](docs/week3-findings.md)).
- Any `--reference-options` value makes replay `skipped`, because the chat requests do not carry the options.
- Replay has never met a real fault; it is tested against a mock server only. `triage.content` was shown on one deliberate fault (`--skip-chat-parsing`) on one model.
- A model can write `<tool_call>` as plain characters instead of its special token, and the server is then right not to parse it. On fixtures that expect a call this risk is not measured.
- On llama.cpp the chat route constrains calls with a grammar and the raw route does not, so the two can differ after identical reasoning.
- The arguments of a call the server did return are not compared with what the model wrote.
- Text over 20,000 characters is not parsed, and the schema check covers only type, required, properties, items and enum (`src/endpoint_parity/reference.py`, `src/endpoint_parity/checks.py`).

## Stream rules

- S007, S008 and S009 are inferred from the API description, not stated in it ([docs/stream-rules.md](docs/stream-rules.md)). A server could dispute them.
- A compat warning is true for the client version it names. Rerun `tools/client_check.py` when you upgrade a client; it needs the libraries installed.
- Seven client packages were examined. A stream with no warning can still break a client that was not examined. `@ai-sdk/openai-compatible` is not run by `tools/client_check.py`.
- `tools/client_check.py` reruns 18 of the 19 client claims, on the plain streaming helpers without tools. The strict-tools and runTools parts were reproduced outside the tool only ([docs/week6-findings.md](docs/week6-findings.md)).
- `null` is read as "not sent" for every field, and a chunk without `choices` or `delta` is read as empty, not reported (`src/endpoint_parity/sse.py`).
- C005 (no `type`) and C007 (no id) only warn, although the streamed call lacks a field that the non-streamed form has.
- `id`, `created` and `model` on each chunk are not checked, and choices with an index other than 0 are ignored.
- Only one call per answer can count as cut off by `max_tokens`. A number of more than 4,300 digits or very deep nesting makes arguments `inconclusive` and a chunk or body a `fail`.
- The recorded streams trigger no warning, but they are 38 streams from one model on one machine.
- Property tests are not proofs. They generate one choice per chunk, and the byte-split property covers httpx only.

## The zoo

- The faults assume one choice per chunk. Only `one-character-deltas` and `content-after-finish` were tried on a stream with two choices, on one example each (`tests/test_properties.py`).
- `whole-calls` removes existing C001, C002, C004, C006, C008 and C009 warnings, so on such a stream it is not "nothing new". `name-late` and `no-function-key` leave some streams unchanged.
- The answers in `zoo/transcripts/clean` are hand-made and written by `tools/synth_transcripts.py`.
- The zoo answers only `/chat/completions`, so prompt parity and replay cannot run against it.
- The zoo transcripts are not in the wheel. The one-minute demo needs a clone.

## The watch

- `tools/watch.py` checks Ollama only, on macOS only, prompt parity only, and is run by hand. Nothing is scheduled.
- It renders with a random-weight stand-in model, so it checks no generated output.
- Its time to detect a change was not measured. Every row of [WATCH.md](WATCH.md) was checked on 2026-12-02 as a backfill; the gap between Published and Checked is not detection time.
- It needs `gguf` and `numpy`, which it pulls with `uv run --with`; they are not a declared extra.

## Statistics

- Rate checks are not built: there is no pooled test, no `compare` command and no sampling above `temperature: 0`. They were planned for weeks 9 and 10.
- `tools/power.py` gives the arithmetic only, for a two-sided Fisher exact test at a threshold of 0.01 with a perfect baseline: 100 samples a side alarm at 92 of 100 but not 93; 200 a side at 192 of 200 but not 193; 400 a side at 392 of 400 but not 393. So about 200 samples per class see a drop of 4 points and miss smaller ones, and they see less when the baseline is not perfect.
- Samples from one fixture are correlated, so the Fisher test would be optimistic.
- A/A runs: 10 runs (5 without and 5 with `--reference`) on llama.cpp with Qwen 3.5 4B gave no spec failure and no warning, and in each set of 5 the other 4 runs had the same verdicts as the first; the detail text is not compared ([docs/evidence/week8](docs/evidence/week8)). The plan asked for 20. Ollama was not measured, and given its state-dependent answers this result must not be read as covering it.
- One of the 5 runs without `--reference` took 101.2 s against 44.8 to 57.0 s for the others; the cause is not known.

## Platforms and release

- Everything was run on macOS on Apple Silicon. Linux is untested.
- `.github/workflows/ci.yml` (Linux and macOS, Python 3.10 and 3.14) has never run on a hosted runner, because the repository has no remote yet. The same commands were run locally on macOS only.
- Version 0.1.0 is not on PyPI and has no git tag. Install it from a clone.
- The README's GitHub Actions example has not been run.
- Three older commits hold a full local file path in a saved transcript. The history has to be rewritten before the repository is made public.

## Terms of service

- Only point the tool at endpoints you own or are allowed to test. Some commercial providers forbid benchmarking in their terms of service. This project publishes no results for commercial providers.
- Read your provider's terms before you run it against a hosted API, and keep the results private unless the terms allow otherwise.
