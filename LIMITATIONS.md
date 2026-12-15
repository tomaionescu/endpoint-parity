# Limitations

What a run of version 0.5.0 cannot tell you, and what was not built or not measured.
Most lines name the file where the behaviour is, or the findings document where the measurement is.

## What a pass does not mean

- A pass covers 13 core fixtures, one model, one server version and one answer per mode at `temperature: 0`. It says nothing about other conversations, models or releases.
- One run is one sample. Ollama 0.40.19 gave three different answers to one identical request at `temperature: 0`, depending on what ran before it ([docs/week3-findings.md](docs/week3-findings.md)). Run a fixture several times before you call a result near a limit stable; `parity sample` does that.
- Exit code 0 includes `warn`, `inconclusive` and `skipped`: a run in which some requests timed out or were rate-limited still exits 0. Read the report, not only the exit code (`src/endpoint_parity/cli.py`).
- `inconclusive` means the tool cannot tell a server fault from a model choice. It is not a pass.
- The tool does not measure answer quality and does not detect quantized or swapped weights.
- Whether a prompt difference changes what the model answers was measured in two Qwen cases and on three Mistral prompts, with no rate ([KNOWN-BUGS.md](KNOWN-BUGS.md)).
- Nothing was tested under load or on more than one GPU. Every measurement ran on one Mac with Apple Silicon. A load bug such as vLLM issue 42696 (the end of one tool call streamed under the next index) is only simulated, by the zoo fault `tail-leaked` (`src/endpoint_parity/zoo.py`).

## Servers and models covered

- Measured servers: llama.cpp b12774 (Homebrew 1.1.0) and Ollama 0.40.19, plus older Ollama releases in the watch, and in week 11 official llama.cpp builds b12774 to b13024 and Ollama releases v0.17.4 to v0.40.21, of which only the ones `parity bisect` needed were run ([docs/week11-findings.md](docs/week11-findings.md)). vLLM, SGLang, LM Studio and hosted providers were not measured. The vLLM render route was read in source, not run ([docs/week2-findings.md](docs/week2-findings.md)).
- Measured models: Qwen 3.5 4B, one Mistral 7B Instruct v0.3 GGUF file, one gpt-oss-20b GGUF file (on llama.cpp only), a random-weight stand-in for the watch, and in week 11 one Qwen 3.5 0.8B GGUF file (prompt parity on llama.cpp b13024 only). Qwen 3.5 27B and Gemma: not done.
- A finding is about one model file on one machine. Do not read it as a claim about other files, sizes or families ([KNOWN-BUGS.md](KNOWN-BUGS.md)).
- Mistral was not tested on Ollama, and only the `v3` tokenizer name was run against a server ([docs/week7-findings.md](docs/week7-findings.md)).
- The core set has 13 fixtures; the plan asked for about 60. There are 33 fixture files in all: 13 core, 1 edge, 3 Mistral, 16 prompt. Fixtures that end with an assistant tool call are in `src/endpoint_parity/fixtures/edge`, because servers disagree on the right answer, and they need `--reference`, as the `prompt` set does.

## Prompt parity

- The tool itself needs no weights: the reference is the model's tokenizer files and chat template (`src/endpoint_parity/reference.py`). Token ids are compared only on llama.cpp, through `/tokenize`, and that server needs the model file loaded, as it does to answer at all.
- Ollama has no documented render route. The tool uses the undocumented `_debug_render_only` field, which returns prompt text but no token ids, and can disappear in any release (`src/endpoint_parity/parity.py`).
- That the text from `_debug_render_only` is what Ollama feeds the model was not verified. On llama.cpp, week 7 checked for one Mistral model that the chat route runs the prompt `/apply-template` shows.
- On Ollama, the only reference option that can be passed is `{"enable_thinking": false}`, sent as `reasoning_effort: "none"`. That mapping is the author's; any other option gives `parity.render_failed` (`src/endpoint_parity/parity.py`).
- `--reference-options` changes the reference and the render route, not the chat requests.
- Servers other than llama.cpp and Ollama get one `parity.no_render_route` line, outcome `skipped`.
- The token-count proxy (`usage.prompt_tokens`) is not used: on 8 prompts that differed only in JSON key order, 6 had the same count. It was not measured on other kinds of difference ([docs/week2-findings.md](docs/week2-findings.md)).
- The template that llama.cpp reports in `/props` is not compared by code, only its presence is used to detect the server. For gpt-oss it differs from the Hugging Face file in one line, which llama.cpp patches on purpose ([docs/week10-findings.md](docs/week10-findings.md#the-template-llamacpp-reports)).
- A `warn` (JSON key order only) gets no token-id comparison.
- With `mistral:` references only token ids are compared, there is no text diff, and 4 of the 13 core fixtures are refused by mistral-common and reported `skipped`.
- The `prompt` set (16 prompt-only fixtures) compares token ids only on a server with a tokenize route, llama.cpp; on Ollama it compares text only, so a difference like the NFC one on llama.cpp (`unicode-system`) cannot show there ([docs/prompt-set-findings.md](docs/prompt-set-findings.md)).
- A `fail` can come from a reference template that is itself odd. On `history-argument-types` the Qwen 3.5 template writes `True` and `None` (Python's spelling) for a past call's arguments, Ollama writes `true` and `null`, and the fixture fails on Ollama although the template is the odd one; llama.cpp follows the template and passes. Read the line before you blame the server.
- The `prompt` set was not run with gpt-oss (the harmony reference), with the Mistral reference, or on a real Qwen model in Ollama: on Ollama only the random-weight stand-in was run. No difference it found was measured for its effect on a model's answers, and nothing was reported upstream.
- The diff explanation compares text. It does not know JSON or the template's structure, and above a size bound it reports only the first difference (`src/endpoint_parity/explain.py`).

## Triage

- Triage runs only with `--reference` and only on fixtures that expect a tool call (`src/endpoint_parity/triage.py`).
- Only the two `<tool_call>` layouts used by Qwen and Hermes-style templates are parsed. Other formats, including Mistral's `[TOOL_CALLS]` and a gpt-oss call left as text, get `skipped`.
- Not triaged: an ignored forced `tool_choice`, a call to another offered tool, and an answer cut off at `max_tokens`.
- Replay needs a raw completion route. Only llama.cpp `/completion` and Ollama `/api/generate` with `raw: true` are known; other servers get `skipped`.
- Replay also needs reasoning text in the non-streamed answer, identical in the raw run. A model that does not return reasoning text cannot be replayed. On Ollama the reasoning matched on 3 of 10 fixtures, on llama.cpp on 10 of 10, one request at a time. With concurrent requests, as the tool sends them, it differed on 1 of 12 fixtures on llama.cpp ([docs/week3-findings.md](docs/week3-findings.md)).
- Any `--reference-options` value makes replay `skipped`, because the chat requests do not carry the options.
- Replay has never met a real fault; it is tested against a mock server only. `triage.content` was shown on one deliberate fault (`--skip-chat-parsing`) on one model.
- A model can write `<tool_call>` as plain characters instead of its special token, and the server is then right not to parse it. On fixtures that expect a call this risk is not measured.
- On llama.cpp the chat route constrains calls with a grammar and the raw route does not, so the two can differ after identical reasoning.
- The arguments of a call the server did return are not compared with what the model wrote.
- Text over 20,000 characters is not parsed, and the schema check covers only type, required, properties, items and enum (`src/endpoint_parity/reference.py`, `src/endpoint_parity/checks.py`).

## gpt-oss and the harmony reference

- An answer that quotes harmony syntax, for example in a code block, is reported as tool-call markup.
- Measured on one model file (`gpt-oss-20b-MXFP4.gguf`), one server (llama.cpp build b12774) and one day ([docs/week10-findings.md](docs/week10-findings.md)).
- As this tool drives them, OpenAI's harmony library and OpenAI's chat template differ in four ways ([KNOWN-BUGS.md](KNOWN-BUGS.md#openai-references-for-gpt-oss)). Part of each difference may come from this tool's mapping or from transformers. A server that follows the template fails `--reference harmony` on those lines; that is a difference between the references, not a server fault. Which reference a server should follow is not decided here.
- The `Current date:` line is adopted from the server's prompt, not compared. A stale date gives a `warn`; a date written in another form is not read as a date and shows as a difference.
- Triage cannot read a gpt-oss call left as text. Such a fixture gets `tool.markup_in_content` and a `skipped` triage line.
- No prefill: harmony cannot continue a final assistant message, so such a fixture gets `parity.reference_error`.
- Harmony's built-in tools (browser, python), model identity and knowledge cutoff options are not used; no fixture needs them.
- Ollama with gpt-oss was not run. Its template layer writes tool calls in a third form (read in its source, not run).
- PyPI has no `openai-harmony` wheel for Intel Macs; there it is built from source, which needs Rust. Not tried.
- The library downloads a 3.6 MB vocabulary on first use. Without the network and without a cached copy or `TIKTOKEN_ENCODINGS_BASE`, the harmony tests skip and `--reference harmony` exits 2. A network that drops packets without an answer was not tried.
- The finding that llama.cpp ignores a named `tool_choice` for gpt-oss is from one request, one model file and build b12774. In week 11 the same request failed the same way on build b13024, once per mode ([docs/week11-findings.md](docs/week11-findings.md)); the builds between were not run for gpt-oss.

## The GitHub Action

- The comment path has run on GitHub on one pull request of this repository ([pull request 1](https://github.com/tomaionescu/endpoint-parity/pull/1)), against the bug zoo. A pull request from a fork, another repository using the Action, and a token other than the default one have run only against mock servers (`tests/test_action.py`, `tests/test_comment.py`).
- On a pull request from a fork, and from Dependabot, the token is read-only: the report goes to the job summary only, with a warning.
- Up to 0.5.0 the dependencies resolved when the job ran, in a step that holds the API key, so two runs could get different library versions. Since 0.6.0 `uv.lock` is in the repository and every `uv run` of the Action and the workflows has `--locked`, so a pinned SHA also pins the library versions. The build backend (hatchling and what it needs) is not in the lock and still resolves when the job runs, in that same step. The locked runs of the workflows and of the Action's self-test ran green on GitHub on 2026-12-08 (commit 19b34d7). `uv` itself and the Python it picks are not pinned by the lock.
- The self-test checks the job summary by reading runner internals (`$RUNNER_TEMP/_runner_file_commands`), which GitHub does not document and can change.
- The self-test (`uses: ./`) has run on Linux runners only.
- Never run on Windows runners, and never run against a real model server.
- One comment per pull request. Several jobs or matrix legs that use the Action on one pull request overwrite each other's comment.
- Only a comment by the bot named in `comment-author` is updated. With a personal access token the author is not a bot, so each run posts a new comment.
- The comment is cut at 60,000 characters. GitHub's own limit was not found in its documentation.

## Stream rules

- Matching arguments in two generations cannot establish what the model originally wrote. Different arguments can result from generation alone. The comparison ignores call IDs and call order, which can matter to an application that executes calls in sequence.
- S007, S008 and S009 are inferred from the API description, not stated in it ([docs/stream-rules.md](docs/stream-rules.md)). A server could dispute them.
- A compat warning is true for the client version it names. Rerun `tools/client_check.py` when you upgrade a client; it needs the libraries installed.
- Seven client packages were examined. A stream with no warning can still break a client that was not examined. `@ai-sdk/openai-compatible` is not run by `tools/client_check.py`.
- `tools/client_check.py` reruns 18 of the 19 client claims, on the plain streaming helpers without tools. The strict-tools and runTools parts were reproduced outside the tool only ([docs/week6-findings.md](docs/week6-findings.md)).
- `null` is read as "not sent" for every field, and a chunk without `choices` or `delta` is read as empty, not reported (`src/endpoint_parity/sse.py`).
- C005 (no `type`) and C007 (no id) only warn, although the streamed call lacks a field that the non-streamed form has.
- `id`, `created` and `model` on each chunk are not checked, and choices with an index other than 0 are ignored.
- Only one call per answer can count as cut off by `max_tokens`. A number of more than 4,300 digits or very deep nesting makes arguments `inconclusive` and a chunk or body a `fail`.
- The recorded streams trigger no warning, but they are 51 streams from two models (Qwen 3.5 4B, gpt-oss-20b) on one machine.
- Property tests are not proofs. They generate one choice per chunk, and the byte-split property covers httpx only.

## The zoo

- The faults assume one choice per chunk. Only `one-character-deltas` and `content-after-finish` were tried on a stream with two choices, on one example each (`tests/test_properties.py`).
- `whole-calls` removes existing C001, C002, C004, C006, C008 and C009 warnings, so on such a stream it is not "nothing new". `name-late` and `no-function-key` leave some streams unchanged.
- The answers in `zoo/transcripts/clean` are hand-made and written by `tools/synth_transcripts.py`.
- The zoo answers only `/chat/completions`, so prompt parity and replay cannot run against it.
- Only the clean answers (13 files) are in the wheel, so the one-minute demo runs without a clone; the four recorded server sets need a clone. It was checked from a locally built wheel, from the wheel of the v0.5.0 release and with `uvx --from git+https://github.com/tomaionescu/endpoint-parity@v0.5.0` on 2026-12-06, and in the `uvx` form again on 2026-12-08, on macOS only.

## The watch

- `tools/watch.py` checks Ollama only, on macOS only, prompt parity only, and is run by hand. Nothing is scheduled.
- It renders with a random-weight stand-in model, so it checks no generated output.
- Its time to detect a change was not measured. Every row of [WATCH.md](WATCH.md) was checked on 2026-12-02 as a backfill; the gap between Published and Checked is not detection time.
- It needs `gguf` and `numpy`, which it pulls with `uv run --with`; they are not a declared extra.

## Statistics

`parity sample` and `parity compare` are built (see [DESIGN.md, section 6](DESIGN.md#6-statistics)). What they cannot tell you:

- The false-alarm rate was measured on one model, one server and one machine, on one day: llama.cpp with Qwen 3.5 4B, 12 repeat runs in each of two arms ([DESIGN.md, Measured false-alarm behaviour](DESIGN.md#measured-false-alarm-behaviour)). 2 and 4 of 132 ordered comparisons alarmed, 6 of 264 in all (2.3 percent). The comparisons share 12 runs per arm and each arm's alarms all involve one run, so this is a count, not a rate with an error bar, and it is not a check of the simulated 0.0325, where every stratum varies. Ollama and other servers were not measured.
- One unlucky run can alarm against several others. In the arm with answers cut at 180 tokens, all 4 alarms had the same run as the target; as the baseline, that run alarmed against none. Repeat a comparison that alarms, with fresh samples, before you believe it.
- On a server like this one few strata vary. With the fixtures as they are, no stratum of `answered` or `stream.spec` varied over 12 runs, so those classes could not alarm, and the other three rested on 3 to 5 strata. The drift check did not reject "no drift" (lowest p 0.055), but with so few varying strata it is weak and rules nothing out.
- The power figures come from a simulation (`tools/rate_sim.py`), not from a server. The one known change measured, a cap of 180 tokens on every answer (a change to the requests, not the server), was large (`call.made` about 130 against about 100 of 140) and alarmed in all 132 comparisons; small changes were not measured.
- The null hypothesis includes "no drift between runs": each stratum's pass rate is the same in both runs and constant within each. A server restart, other load on the machine or anything else that moves the rates between the two runs can break it, and the test then alarms more often than its threshold says. In the simulation, a shift of each side's rate in each stratum by a normal draw with standard deviation 0.6 on the logit scale raised the rate of comparisons with an alarm from 0.0375 (0.0325 in a second draw of the same case) to 0.1350 at 10 samples, and from 0.0310 to 0.2385 at 20.
- The inference is about these 13 fixtures, in these two modes, and not about prompts in general.
- An `inconclusive` verdict counts as a failure in the rate classes. A change in how long the model thinks before it answers can alarm as a tool-call change (`call.made`) or a text change (`text.answer`).
- Only `temperature` and `seed` are set, besides the fixture's own `max_tokens`, tools and `tool_choice`. Every other sampler setting (top_p, top_k, penalties) is the server's default, and defaults can differ between servers and releases.
- A total failure of the target is not an alarm. When no request gets an accepted answer, `parity sample` exits 2 and writes no file, so there is nothing to compare.
- The test is one-sided. A class that gets better never alarms, and a class that gets worse in some fixtures and better in others can show nothing.
- A drop confined to a few fixtures is diluted by the others. "Strata worth a look" lists single strata with p below 0.01, without correction for the number of strata.
- `call.valid` is counted only on calls that were made, so when `call.made` drops, `call.valid` has fewer samples.
- Overload (429 or a 5xx other than 500, after the retries) is not counted. Above 5 percent of a class's samples on either side, `compare` refuses the pair. A timeout or network error is counted as a failure of `answered`.
- Two files can be compared only when they come from the same tool version, the same fixtures, the same temperature and the same number of samples, with seed ranges that do not overlap. A baseline must be sampled again after an upgrade of this tool.
- A different model name, base URL or server is reported, not refused. Which of the listed differences caused an alarm is not decided.
- What the server says about itself is read only from llama.cpp (`/props`) and Ollama (`/api/version`). Other servers give an empty server block.
- A sample file keeps verdicts and a hash of each answer, not the raw answers, so a sampled answer cannot be replayed in the zoo or read again.
- `parity sample` runs no prompt parity and no triage; it has no `--reference`.
- `tools/aa_rate.py` runs on POSIX only: it stops the server through its process group.
- The pooled arithmetic of `tools/power.py` is kept for comparison with the roadmap; `compare` does not use it.
- Repeat runs of `parity check` (week 8): 10 runs (5 without and 5 with `--reference`) on llama.cpp with Qwen 3.5 4B gave no spec failure and no warning, and in each set of 5 the other 4 runs had the same verdicts as the first; the detail text is not compared ([docs/evidence/week8](docs/evidence/week8)). The plan asked for 20. Ollama was not measured, and given its state-dependent answers this result must not be read as covering it. One of the 5 runs without `--reference` took 101.2 s against 44.8 to 57.0 s for the others; the cause is not known.

## Bisection

`parity bisect` is described in [DESIGN.md, section 10](DESIGN.md#10-bisection-across-releases) and measured in [docs/week11-findings.md](docs/week11-findings.md). What it cannot tell you:

- POSIX only: it stops each server through its process group. One server at a time, on one port.
- It assumes each check changes once between the two ends. A check that flips more than once gets one flip named, not all of them.
- A release marked "not run" does not say why unless you read its server log in `probes/`. A release that needs a newer model format looks the same as a broken build.
- Checks on generated text (`--on tool.` and the like) are in principle not deterministic across builds, even at temperature 0 and seed 0. The one real case, on llama.cpp, was checked against the upstream commit; the general case is not checked. A `tool.` check also does not fail when the model simply made no call.
- A check counts as run on a release only if there is a verdict for it: for prompt parity a verdict of that exact check that is not `skipped`, for other checks an answer to the fixture's request in that mode. A release that did not run a check is stepped over for it, so a change next to such releases can only be bracketed (exit code 1). A check that fails at one end and was not run at the other is not located: it is listed under `unchecked` in `bisect.json` and on a "Not located:" line in `bisect.md`.
- `tools/release.py` uses the macOS arm64 asset names by default. It trusts the SHA-256 digest GitHub publishes, which comes from the same place as the file: it protects against a corrupted download, not against a compromised release. Without `GITHUB_TOKEN`, GitHub's API allows 60 calls an hour. Its unit tests (tests/test_release.py) stub the network; the downloads themselves were exercised by the three real bisections of week 11.
- `tools/release.py` on a Python older than 3.10.12 or 3.11.4 refuses an archive that holds a link, because those versions cannot unpack links safely. The official macOS archives hold links (18 in llama.cpp b13024, 10 in Ollama v0.40.21), so fetching a release needs Python 3.10.12, 3.11.4 or newer; it was run on 3.14 only.
- The download of a release counts against the 900 s a server has to start. On a slow line, fill the cache first with `--fetch-only`.
- The cache refuses a different asset for a tag it has already unpacked, and a different Modelfile or model name for a model it has already created; use another `--cache` for those. The unpacked Ollama releases of week 11 took 3.6 GB.
- Measured on one machine, with one model per server. `.github/workflows/real-server.yml`, added in 0.4.0, runs a llama.cpp release build and a planted bisection on Linux, green on 2026-12-06.
- Not built: `--repeat` for noisy checks, probes in parallel, and resuming an interrupted bisection (it starts again; downloads are cached).

## Platforms and release

- Every measurement, and every run against a real server, was on one Mac with Apple Silicon. On Linux the test suite runs in CI, and one small case runs against a real server (next line).
- `.github/workflows/real-server.yml` (Linux: a llama.cpp release build with Qwen 3.5 0.8B, prompt parity and a planted bisection) and `.github/workflows/release.yml` (a GitHub release from a pushed version tag) were added in 0.4.0. The first ran green on GitHub on 2026-12-06 (Linux, Python 3.14): 13 of 13 prompts equal with thinking off and with thinking on, 13 of 13 different without an option, and the planted release named in 3 of 3 trials with 6 of 16 releases run each. That is one model of 0.8 billion weights on CPU, prompt parity only: no generated text is checked on Linux. The second ran for the first time on the tag `v0.5.0` (2026-12-06) and created that release with the wheel and the source archive. The `prompt` step added to the first in 0.5.0 ran green on GitHub on 2026-12-06 (14 pass and the two known differences); its manual trigger has not been used.
- `.github/workflows/ci.yml` (Linux and macOS, Python 3.10 and 3.14) runs the test suite without a model's tokenizer files, so the tests that need them are skipped there. Locally without them, 18 are skipped (991 of 1009 passed at 0.4.0; 996 of 1014 at 0.5.0; 1038 of 1056 at Unreleased, on 2026-12-08). Since 0.6.0 `.github/workflows/real-server.yml` runs the tests that need tokenizer files with the Qwen 3.5 0.8B files; that step ran green on GitHub on 2026-12-08 (commit 19b34d7): 18 passed. The four test jobs gave 1038 passed and 18 skipped each. CI ran version 0.5.0 green on 2026-12-06: 996 passed and 18 skipped on each of the four test jobs, and the job `wheel` (lint, wheel build, zoo demo from the wheel), added in 0.5.0. At 0.4.0 three of the four jobs passed and the macOS job with Python 3.14 never finished ([INCIDENTS.md](INCIDENTS.md)). CI ran version 0.2.0 green on its four jobs, each with 794 passed and 18 skipped. CI ran version 0.3.0 green on its four jobs on [pull request 1](https://github.com/tomaionescu/endpoint-parity/pull/1), each with 931 passed and 18 skipped. On Python 3.10.4, 4 more tests are skipped: they need the limit on the length of a number that Python added in 3.10.7. Without that limit a number of any length is read, and nothing crashes.
- Version 0.5.0 is not a PyPI package. Install it from a clone, run it with `uvx --from git+https://github.com/tomaionescu/endpoint-parity@v0.5.0`, install the wheel attached to the [v0.5.0 release](https://github.com/tomaionescu/endpoint-parity/releases/tag/v0.5.0), or use it as a GitHub Action.

## Terms of service

- Only point the tool at endpoints you own or are allowed to test. Some commercial providers forbid benchmarking in their terms of service. This project publishes no results for commercial providers.
- Read your provider's terms before you run it against a hosted API, and keep the results private unless the terms allow otherwise.
