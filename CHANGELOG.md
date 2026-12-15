# Changelog

## 0.7.0 (2026-12-15)

- `parity check` now flags changes in tool arguments between streamed and non-streamed answers, even when both pass their individual checks. Calling a weather tool for Paris twice differs from calling it once for Paris and once for Rome. Reordering those two calls is fine.
- `stream.arguments_differ` reports unmatched calls. `stream.arguments_uncompared` flags ambiguous JSON keys or comparison limits. Both results are `inconclusive` because the answers come from separate generations. Neither changes the exit code or prints argument values.
- Stream reassembly splits the events once and joins argument fragments once per tool call.

## 0.6.0 (2026-12-09)

Fixed:

- A request that timed out is no longer sent again. Before, `--timeout` counted per attempt and a timeout was tried 3 times, so a server that never answers cost about 6 minutes per request at the default 120 s. 429 and 5xx are still tried up to 3 times. The `--help` of `check`, `sample` and `bisect` now says "seconds per attempt".
- A streamed answer that the server cuts after its first bytes is now judged on what arrived (for example `stream.S002` for the missing `[DONE]`), not `skipped`. A server that cut every stream exited 0 before. A cut before the first byte is still a transport error.
- A tool call whose `function.name` is a JSON list or object crashed `check` and `sample` (exit 1, no report). It is now `tool.unknown_name` fail.
- `check` with an `--out` or `--record` that cannot be written ran every request and then crashed with exit 1. Both directories are now made and checked before the first request; on a problem it prints `error: cannot write --out: ...` and exits 2.
- The Action posted a `report.md` left in `out` by an earlier run when the new run wrote none (exit code 2). The check step now deletes `report.md` and `run.json` in `out` first.
- `--only` with an id that names no fixture is an error (exit 2) also when another `--only` id matches. Before, the unknown id was dropped without a word. Applies to `check`, `sample` and `bisect`.
- `--timeout` must be a finite number above 0 (exit 2). Before, `nan` crashed and `0` skipped every request.
- `parity zoo` on a port in use prints `error: cannot listen on ...` and exits 2, not a traceback. With a `--transcripts` directory that holds no `.json` file it exits 2; before, it started and answered 404 to every request. Its start line is flushed, so it shows in a log file.
- `check` exits 2 with an `error:` line on stderr when no request got an answer. Before, only the report said so.
- A carriage return (or another line separator than `\n`) in a verdict's detail, such as an error text quoted from the server, ended the row in `report.md` early, and the rest was read as Markdown in the job summary and the pull-request comment. Every line break in a detail is now a space.
- `compare` with a sample file nested too deep to parse, and `check`, `sample` or `bisect` with a fixture nested that deep, ended with a traceback and exit 1. They now print an `error:` line and exit 2.
- `--reference` with a path that is not a directory says so; before, the error came from transformers and spoke of repo ids.
- The errors for a missing extra told users to `pip install 'endpoint-parity[...]'`, a package that is not on PyPI. They now say `uv run --extra ...`.
- CONTRIBUTING.md and SECURITY.md said `report.md` and `run.json` hold the requests and answers. They hold verdicts with short quotes; the `--record` transcripts hold the full answers.
- One real-tokenizer test failed with the Qwen 3.5 0.8B files, whose template has thinking off by default. It now sets thinking on and passes with the 0.8B and the 4B files.

New:

- `check`, `sample` and `compare` list their exit codes in `--help`; `parity zoo --help` sorts the faults into legal streams, legal streams some client mishandles, and serving bugs.
- `uv.lock` is in the repository, and every `uv run` in `action.yml` and the workflows has `--locked`. Up to 0.5.0 the lock was ignored by git and dependencies resolved fresh on every run. The build backend is not in the lock.
- Workflows: every action pinned by a commit SHA, a time limit on every job, and a newer push to the same branch cancels the older run (except on `main`). `real-server.yml` runs the real-tokenizer tests with the 0.8B files it already downloads. All three workflows ran green on GitHub on 2026-12-08 (commit 19b34d7).
- The Action installs uv 0.12.6. Before, `setup-uv` installed the latest uv, or the version the calling repository's `pyproject.toml` asks for.
- `pyproject.toml` has project URLs (source, issues, changelog), so the wheel's metadata links to the repository.
- Tests: 1064 (50 new). Run on 2026-12-09 on macOS, Python 3.14.7: 1046 passed and 18 skipped without tokenizer files; 1064 passed with the Qwen 3.5 4B files. On Python 3.10.4: 1042 passed and 22 skipped without them. `tools/zoo_matrix.py`: 1193 of 1193, unchanged.
- `.gitignore` lists the files the README examples write (`clean.json`, `faulty.json`, `releases.txt`, `bisect-out/` and others), so a source archive built in a used working tree leaves them out.

## 0.5.0 (2026-12-06)

Work after the plan and its [review](docs/week12-review.md).

New:

- A fixture set `prompt`: 16 prompt-only fixtures (`modes: []`, no chat request, so they need `--reference`). They cover a multi-turn chat, a system prompt with tools, whitespace and text parts in a user message, non-ASCII text and template markers as plain text, tools without parameters, schema keywords, a multi-line description, six tools, and past calls and results of several kinds. Fixture files are now 33: 13 core, 1 edge, 3 Mistral, 16 prompt. The default set of `parity check` is unchanged (13 fixtures, 26 chat requests).
- `--fixtures` (`check`, `sample`, `bisect`) takes a directory or the name of a set that comes with the tool: `core` (the default), `edge`, `mistral`, `prompt`. A directory of that name in the current folder wins. The error for a name that is neither lists the sets.
- The clean zoo answers (13 files, one per core fixture) are in the wheel, as `endpoint_parity/zoo_clean`. The four recorded server sets are not.
- CI: a job `wheel` in `.github/workflows/ci.yml` (Linux) runs the lint (`uvx ruff@0.17.6 check --isolated --select E9,F src tools tests`), builds the wheel with `uv build`, and runs the zoo demo from the built wheel in an empty folder (it expects exit code 1 and `stream.S009`). The test jobs have a 20-minute limit, and pytest prints where a test is stuck after 300 s. `.github/workflows/real-server.yml` got a step that runs the `prompt` set against llama.cpp b13024 with Qwen 3.5 0.8B and expects 14 equal prompts and the two differences below, and a manual trigger with an input `llamacpp` to try another release tag. The `wheel` job and the new step ran green on GitHub on 2026-12-06; the manual trigger has not been used.
- CONTRIBUTING.md and SECURITY.md.
- Measured with the `prompt` set on 2026-12-06: llama.cpp b13024 renders 14 of 16 prompts like the template, with Qwen 3.5 4B and 0.8B; one difference is in token ids only (an NFC-normalised accent, known upstream) and one is an added `"parameters": {}`. Ollama v0.40.21 (Qwen 3.5 renderer) still fails 3: a user message of two text parts becomes two user turns, a tool without `parameters` gets empty values, and `True`/`None` in a past call (where the template is the odd one). See [docs/prompt-set-findings.md](docs/prompt-set-findings.md).
- Measured: `parity bisect` over 87 Ollama releases with the `prompt` set names v0.17.6 again and v0.40.17 for tool schema keywords that were dropped before; v0.40.17 is the release of upstream pull request 19686. Evidence in `docs/evidence/week12`.

Changes in behaviour:

- `parity zoo` no longer requires `--transcripts`. Without it, it replays the clean set: `zoo/transcripts/clean` in a clone, the copy in the wheel otherwise.

Fixed:

- CI: the job on macOS with Python 3.14 never finished from the 0.4.0 push on. The runner's Homebrew Python gets no connection for about 35 seconds each time a new process of it listens on a port, and the week-11 tests start many servers. CI now uses uv's own Python (`UV_PYTHON_PREFERENCE: only-managed`), with which the same server answered within 1 s on that runner. With it all four test jobs ran green on GitHub on 2026-12-06 ([INCIDENTS.md](INCIDENTS.md)).

## 0.4.0 (2026-12-06)

Not tagged; its code is in the tag `v0.5.0`. The version was set in commit fb5a1d6.

New:

- `parity bisect`: finds the release at which a check starts or stops failing. It reads releases oldest first from `--releases`, starts a fresh server for each one it needs from `--server-cmd` (with `{release}` in it), runs the first and the last, and locates every counted check that fails at only one end by binary search. Counted by default: `parity.*` and the 9 stream spec rules; `--on PREFIX` counts others. A release whose server does not start, or where no request got an answer, is stepped over; a release that did not run a check is stepped over for that check. A check that fails at one end and was not run at the other is not located: it is listed under `unchecked` in `bisect.json` and on a "Not located:" line in `bisect.md`. Writes `bisect.md`, `bisect.json` and, per release, the verdicts and the server log, into an `--out` that holds no earlier bisection. In the releases file `#` starts a comment, also after a name. Exit code 0; 1 when a change could only be bracketed because the releases between could not be run or did not run its check; 2 when there is nothing to locate, an end could not be run, `--out` already holds a bisection, or on a setup error. POSIX only. See [README.md](README.md#find-the-release-that-changed-a-check) and [DESIGN.md, section 10](DESIGN.md#10-bisection-across-releases).
- `src/endpoint_parity/server.py`: starting, waiting for and stopping a server, moved out of `tools/aa_rate.py`. A server that already answers at the URL before the command starts is an error. SIGTERM, SIGHUP, Ctrl-C and SIGQUIT (`Ctrl-\`) stop the server; a signal the process was started to ignore (nohup, a background job) stays ignored.
- `tools/release.py`: lists official llama.cpp and Ollama releases that have a given build, and starts one as the server command of `parity bisect`, after downloading it once and checking its SHA-256 against the digest GitHub publishes. macOS arm64 asset names by default. An Ollama release gets a model folder and a home folder of its own, so nothing of an installed Ollama is read or changed. `--fetch-only` downloads and unpacks, then exits. The cache refuses a different asset for a tag already unpacked, and a different Modelfile or model name for a model already created.
- `tools/planted.py` (a made-up line of releases with a regression at a known one) and `tools/bisect_trials.py` (N bisections of such a regression).
- Measured: a planted regression found in 10 of 10 trials over 64 made-up releases; on llama.cpp a named `tool_choice` with Qwen 3.5 4B fixed from b12999, the release of upstream PR 33701; on Ollama two fixes in the Qwen 3.5 renderer, at 0.17.6 and 0.20.0. Evidence in `docs/evidence/week11`; see [docs/week11-findings.md](docs/week11-findings.md).
- Measured: llama.cpp b13024 with Qwen 3.5 0.8B renders the generation prompt with thinking on when no option is sent; the model's own template leaves it off. A difference of defaults, not a rendering fault ([KNOWN-BUGS.md](KNOWN-BUGS.md#llamacpp)).
- Added: `.github/workflows/real-server.yml` (prompt parity and a planted bisection against a llama.cpp release build with Qwen 3.5 0.8B, on Linux) and `.github/workflows/release.yml` (a pushed tag `vX.Y.Z` builds the wheel and the source archive and creates a GitHub release with that version's section of this file). The first ran green on the push of this version; the second runs on a tag.

Changes in behaviour:

- `tool.wrong_name` is stricter with a named `tool_choice`: it now fails when any call goes to another offered tool, also when the named tool is called as well (before, only when the named tool was missing). The detail says `expected a call to 'get_time' and to no other tool, got [...]`. With any other `tool_choice` nothing changed.
- `tools/aa_rate.py` imports its server code from `endpoint_parity.server`. Its behaviour is unchanged, except that SIGQUIT (`Ctrl-\`) now also stops the server, and a signal the process was started to ignore stays ignored.

Fixed:

- A password in `--base-url` (`http://user:pass@host`) could be written into verdict details when the tokenize route or the render or replay request failed with an httpx error that quotes the URL (`parity.tokenize_failed`, `skipped` triage lines), and so into `run.json`, `report.md` and the probe files of `parity bisect`. Present in 0.1.0 to 0.3.0; found by the week-11 review. Such details now leave out the user name and password.

## 0.3.0 (2026-12-05)

New:

- `--reference harmony` (after `uv sync --extra harmony`): OpenAI's harmony library, `openai-harmony`, as the prompt reference for gpt-oss. Text, then token ids on llama.cpp. Its only option is `reasoning_effort` (`low`, `medium` or `high`). It downloads a 3.6 MB vocabulary on first use, or reads it from `TIKTOKEN_ENCODINGS_BASE`.
- `parity.date_adopted`: when the server's prompt has a `Current date:` line, the harmony reference is rendered with the same date, and one `(all)` line says so. `skipped`, or `warn` when the date is more than one day from today.
- `tool.markup_in_content` also fires on gpt-oss markup: `<|channel|>`, `<|message|>`, `<|call|>`, `<|constrain|>`, and `to=functions.` at the start of the text or after whitespace.
- A zoo fault `harmony-in-content` that writes each call into `content` the way gpt-oss writes it. 32 faults now.
- Recorded answers of gpt-oss-20b on llama.cpp build b12774, in `zoo/transcripts/llamacpp-b12774-gpt-oss-20b-mxfp4`.
- A GitHub Action (`action.yml` at the repository root): runs `parity check` against an endpoint started in the job, writes the report to the job summary, and posts or updates one comment on the pull request; only a comment by the bot named in `comment-author` is updated. See [README.md, Run it in CI](README.md#run-it-in-ci).
  Run on GitHub only in this repository's self-test, against the bug zoo.
- `tools/harmony_vs_template.py`: compares the harmony library with the gpt-oss chat template, no server.
- Measured on llama.cpp with gpt-oss-20b: 7 of 13 prompts equal with `--reference harmony`, 12 of 13 with the chat template, and a named `tool_choice` not applied. See [docs/week10-findings.md](docs/week10-findings.md).

Changes in behaviour:

- A `content` that contains `to=functions.` (at the start or after whitespace) or one of the four gpt-oss markers is now a `tool.markup_in_content` failure.
- `--reference harmony` means the harmony library. A tokenizer folder named `harmony` must be given as `./harmony`.

## 0.2.0 (2026-12-05)

Not tagged; its code is in the tag `v0.3.0`. The version was set in commit ae55e1e.

New:

- `parity sample`: sends every fixture many times (default 10 per fixture and mode) at a temperature above 0 (default 0.7), each request with a seed of its own, in a shuffled order, and writes a sample file of verdicts and answer hashes. When it exits 2 it leaves no directory it made for `--out`, also when `--out` contains `..`.
- `parity compare`: compares a baseline and a target sample file in five check classes (`answered`, `call.made`, `call.valid`, `text.answer`, `stream.spec`) with an exact stratified one-sided test, strata fixture x mode, threshold 0.05 / 5. Exit code 1 on an alarm, 2 when the files cannot be compared. Writes `compare.md` and `compare.json` with `--out`.
- `parity zoo --fault-rate`: gives the fault to a share of seeds, decided per seed, so that a sampled run sees it on part of its requests.
- The zoo answers `GET /health`.
- `tools/rate_sim.py`: simulated false-alarm rate and power of `compare`.
- `tools/aa_rate.py`: repeat runs against a server it starts afresh for each run, and a summary of how often `compare` alarms between them, over every ordered pair of runs (12 runs give 132 comparisons). SIGTERM, SIGHUP and Ctrl-C stop the server it started, also when they come while it starts or stops the server. Its errors name the base URL without a user name and password. POSIX only.
- Measured on llama.cpp with Qwen 3.5 4B: with nothing changed, 2 of 132 ordered comparisons alarmed over 12 runs; with answers cut at 180 tokens, 4 of 132, all with the same run as the target. See [DESIGN.md](DESIGN.md#measured-false-alarm-behaviour).

Changes in behaviour:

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
