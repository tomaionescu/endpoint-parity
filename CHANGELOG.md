# Changelog

## 0.3.0 (2026-12-05)

New:

- `--reference harmony` (after `uv sync --extra harmony`): OpenAI's harmony library, `openai-harmony`, as the prompt reference for gpt-oss. Text, then token ids on llama.cpp. Its only option is `reasoning_effort` (`low`, `medium` or `high`). It downloads a 3.6 MB vocabulary on first use, or reads it from `TIKTOKEN_ENCODINGS_BASE`.
- `parity.date_adopted`: when the server's prompt has a `Current date:` line, the harmony reference is rendered with the same date, and one `(all)` line says so. `skipped`, or `warn` when the date is more than one day from today.
- `tool.markup_in_content` also fires on gpt-oss markup: `<|channel|>`, `<|message|>`, `<|call|>`, `<|constrain|>`, and `to=functions.` at the start of the text or after whitespace.
- A zoo fault `harmony-in-content` that writes each call into `content` the way gpt-oss writes it. 32 faults now.
- Recorded answers of gpt-oss-20b on llama.cpp build b12774, in `zoo/transcripts/llamacpp-b12774-gpt-oss-20b-mxfp4`.
- A GitHub Action (`action.yml` at the repository root): runs `parity check` against an endpoint started in the job, writes the report to the job summary, and posts or updates one comment on the pull request; only a comment by the bot named in `comment-author` is updated. See [README.md, Run it in CI](README.md#run-it-in-ci).
  Not yet run on GitHub; tested against mock servers. The tag `v0.3.0` does not exist until the self-test's first green run on GitHub; until then, use the commit SHA.
- `tools/harmony_vs_template.py`: compares the harmony library with the gpt-oss chat template, no server.
- Measured on llama.cpp with gpt-oss-20b: 7 of 13 prompts equal with `--reference harmony`, 12 of 13 with the chat template, and a named `tool_choice` not applied. See [docs/week10-findings.md](docs/week10-findings.md).

Changes that affect existing users:

- A `content` that contains `to=functions.` (at the start or after whitespace) or one of the four gpt-oss markers is now a `tool.markup_in_content` failure.
- `--reference harmony` means the harmony library. A tokenizer folder named `harmony` must be given as `./harmony`.

## 0.2.0 (2026-12-05)

New:

- `parity sample`: sends every fixture many times (default 10 per fixture and mode) at a temperature above 0 (default 0.7), each request with a seed of its own, in a shuffled order, and writes a sample file of verdicts and answer hashes. When it exits 2 it leaves no directory it made for `--out`, also when `--out` contains `..`.
- `parity compare`: compares a baseline and a target sample file in five check classes (`answered`, `call.made`, `call.valid`, `text.answer`, `stream.spec`) with an exact stratified one-sided test, strata fixture x mode, threshold 0.05 / 5. Exit code 1 on an alarm, 2 when the files cannot be compared. Writes `compare.md` and `compare.json` with `--out`.
- `parity zoo --fault-rate`: gives the fault to a share of seeds, decided per seed, so that a sampled run sees it on part of its requests.
- The zoo answers `GET /health`.
- `tools/rate_sim.py`: simulated false-alarm rate and power of `compare`.
- `tools/aa_rate.py`: repeat runs against a server it starts afresh for each run, and a summary of how often `compare` alarms between them, over every ordered pair of runs (12 runs give 132 comparisons). SIGTERM, SIGHUP and Ctrl-C stop the server it started, also when they come while it starts or stops the server. Its errors name the base URL without a user name and password. POSIX only.
- Measured on llama.cpp with Qwen 3.5 4B: with nothing changed, 2 of 132 ordered comparisons alarmed over 12 runs; with answers cut at 180 tokens, 4 of 132, all with the same run as the target. See [DESIGN.md](DESIGN.md#measured-false-alarm-behaviour).

Changes that affect existing users:

- `parity check` writes the base URL without a user name and password, in the report and in `run.json`.
- `parity check` refuses a `--base-url` that is not an http or https URL with a host, before it sends or writes anything. Exit code 2.
- The zoo answers 400 to a JSON body that is not an object; before, the request got no answer.
- `tools/aa_runs.py` prints the base URL without a user name and password.
- `tools/power.py` now imports the package: run it with `uv run python tools/power.py`.

See [DESIGN.md, section 6](DESIGN.md#6-statistics) for the test and [LIMITATIONS.md](LIMITATIONS.md#statistics) for what it cannot tell you.

## 0.1.0 (2026-12-05)

The first numbered version. It is a git tag, not a PyPI package; install it from a clone.

What it does:

- `parity check`: 13 core fixtures sent non-streamed and streamed to an OpenAI-compatible endpoint, with a Markdown report, a `run.json` and an exit code.
- Stream checks on the raw chunks: 9 rules that fail a run (`S001` to `S004` and `S007` to `S011`) and 10 warnings that name the client library that mishandles the stream (`C001` to `C010`). See [docs/stream-rules.md](docs/stream-rules.md).
- Prompt parity with `--reference`: the prompt the server builds is compared with the one the model's own chat template builds. Text and token ids on llama.cpp, text on Ollama. `--reference mistral:v3` compares token ids with mistral-common on llama.cpp.
- Triage of a missing tool call into a serving fault or a model fault, from the answer's text or one raw replay.
- `parity zoo`: a mock server that replays saved answers (51 in four sets ship with the repository) and can apply 31 known changes to them.
- `tools/watch.py`: one row of prompt parity per Ollama release, run by hand.

What it does not do is in [LIMITATIONS.md](LIMITATIONS.md). How it decides, and what was measured, is in [DESIGN.md](DESIGN.md).
