# Changelog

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
