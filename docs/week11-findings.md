# Week 11 findings: finding the release that changed a check

Measured on 2026-12-06 on one Mac with Apple Silicon, Python 3.14.7.
Section 1 says what was built and section 2 how it decides. Section 3 has the four bisections,
one of a planted regression and three of real releases, and one difference of defaults. Section 4 says what this means, section 5 what the review before release changed, and
section 6 what was not done. The outputs are in [docs/evidence/week11](evidence/week11/README.md).

## 1. What was built

- `parity bisect` (`src/endpoint_parity/bisect.py`). It takes a file of releases, oldest first, and a
  server command with `{release}` in it. For each release it needs, it starts a fresh server, runs the
  fixtures as `parity check` does, stops the server, and keeps the verdicts.
- The command is run without a shell. It is split into arguments first and `{release}` is replaced in
  each argument, so a release name with a space stays one argument.
- It takes `parity check`'s `--fixtures`, `--only`, `--api-key-env`, `--concurrency`, `--timeout`,
  `--reference`, `--reference-options` and `--prompt-only`, and `--on PREFIX` (repeatable) to choose
  which checks count.
- `src/endpoint_parity/server.py`: the code that starts a server, waits until it answers, stops it and
  handles signals (SIGTERM, SIGHUP, Ctrl-C and SIGQUIT; a signal the process was started to ignore stays
  ignored). It moved out of `tools/aa_rate.py`, which now imports it. POSIX only. When something
  already answers at the URL before the server is started, that is an error (exit code 2), not a
  release that could not be run.
- `tools/release.py`: official llama.cpp and Ollama release builds as the server command (section 3).
  An Ollama release gets a model folder and a home folder of its own, so the installed Ollama's files are
  not read. `--fetch-only` downloads and unpacks a release, then exits.
- `tools/planted.py`: a made-up line of releases. It becomes the `--good` or the `--bad` server command,
  depending on whether the release sorts before `--first-bad`. A `--broken` release exits with code 3.
- `tools/bisect_trials.py`: N trials of `parity bisect` on a planted regression.
- `tests/test_bisect.py`: 37 tests. A property test of the search with releases that cannot be run, a
  bound on plain binary search, the grouping of changes, the counted checks, the releases file, and 10
  whole runs against the bug zoo behind `tools/planted.py`. Since the review (section 5) it also tests
  releases that did not run a check, the `--out` rule and the signal handling.
- `tests/test_release.py`: 13 tests of `tools/release.py`, with the network stubbed.
- Two workflows. The first ran green on GitHub on 2026-12-06, after this document's measurements; the second runs on a version tag: `.github/workflows/real-server.yml` (section 3.5) and
  `.github/workflows/release.yml` (a pushed tag `vX.Y.Z` builds the wheel and the source archive and
  creates a GitHub release with that version's section of CHANGELOG.md).

One check changed. With a named `tool_choice`, `tool.wrong_name` now fails when any call goes to another
offered tool, not only when the named tool is missing. The detail reads
`expected a call to 'get_time' and to no other tool, got ['get_weather', 'get_time']`. The reason: on
llama.cpp b12774, Qwen 3.5 4B answered a named `get_time` with calls to `get_weather` and `get_time`,
and that passed before. With any other `tool_choice` nothing changed.

## 2. How bisect decides

1. Run the first and the last release. If either cannot be run, stop with exit code 2.
2. Every counted failing (fixture, mode, check) that only one end has is a change to locate. "appears":
   only the last release fails it. "disappears": only the first does, so it is a fix. One that fails at
   one end and was not run at the other cannot be located: it is listed under `unchecked` in
   `bisect.json` and on a "Not located:" line in `bisect.md`.
3. Locate each one by binary search over the releases between. A release that did not run the check is
   stepped over for that check. A release is run once however many changes need it.
4. Group the results into rows by boundary and direction.

Counted by default are the checks that start with `parity.` and the 9 stream spec rules (`stream.S001` to
`S004`, `S007` to `S011`). Prompt parity needs no generated text. Of the 9 rules, `S004`, `S009` and part
of `S010` can only fire on a streamed tool call, so they are as repeatable as the model's decision to call
a tool. `--on tool.` and similar widen the set. A check on what the model wrote is only as repeatable
as the model: each build gets temperature 0 and seed 0, but two builds can still write different text.

A release is "not run" when its server does not start (the command exits, is not found, or is not
ready within 900 s), or when no request got an answer that could be checked. The search steps over it
to the nearest release that can be run. If no release between two can be run, the row brackets them
and says how many between could not be run.

A release that was run can still not have run one check. A check counts as run on a release only if
there is a verdict for it: for prompt parity, a verdict of that exact check that is not `skipped` (the
token comparison runs only after the text passed); for other checks, the fixture's request in that mode
got an answer (no `transport`, `http.rejected`, `response.shape`, `stream.error_event` or `skipped`
verdict). Such a release is stepped over for that check in the same way, and the row can end up
bracketed. A `tool.` check does not fail when the model simply made no call; that is the
repeatability of the model, above.

The search assumes that each check changes once between the two ends. A check that flips more than once
gets one of its flips named. The report says so.

| Exit code | When |
|---|---|
| 0 | Every change is between two neighbouring releases |
| 1 | A change could only be bracketed: the releases between could not be run or did not run its check |
| 2 | Nothing to locate (both ends fail the same counted checks), an end could not be run, `--out` already holds a bisection, or a setup error |

`--out` must be a directory that holds no earlier bisection (no `bisect.json`, no `probes/`). It gets
`bisect.md`, `bisect.json` (tool version, base URL without a password, model, releases, counted checks,
changes, `unchecked`, and per release the requests and seconds) and, per release,
`probes/NNN-RELEASE.json` (the verdicts) and `probes/NNN-RELEASE.log` (the server's output). Requests
are counted by an httpx hook: every HTTP request the checker sends, retries and render and tokenize
calls included, but not the readiness polls.

## 3. Measurements

Each bisection was run twice: first with the week-11 code before the review, then with the fixed code
(section 5). The results were the same. The numbers below and the files in the evidence folder are from
the second run, in which the release builds were already in the cache. `unchecked` is empty in the three
real bisections.

### 3.1 A planted regression, 10 trials

Server: Homebrew llama.cpp 1.1.0 build b12774 with `Qwen3.5-4B-Q4_K_M.gguf`. The good command was
`llama-server -m FILE --alias qwen3.5-4b --port 8081 --jinja -c 16384`. The bad one added
`--chat-template-file planted.jinja`: the model's template without the newline after the final
`<|im_start|>assistant` ([template.diff](evidence/week11/planted/template.diff)). 64 made-up releases,
`r000` to `r063`; each trial's first bad release was drawn with seed 0. Each trial ran with
`--reference <Qwen tokenizer files> --prompt-only`.

| Result | Value |
|---|---|
| Trials that named the planted release | 10 of 10 (r055 r025 r049 r057 r027 r003 r017 r062 r033 r032) |
| Releases run per trial | 8 of 64 (the 2 ends and 6 more) |
| Requests per trial | 138 to 190; 1653 in total |
| Seconds per trial | 9.2 to 11.5; 95.4 in total, model file already in the page cache |

A good release costs 27 requests and a bad one 14: when the text differs, the token step does not run.

### 3.2 llama.cpp, a named `tool_choice` with Qwen 3.5 4B

139 official releases, b12774 to b13024, listed on 2026-12-06 (`llamacpp-releases.txt`). The macOS
arm64 builds, about 17 MB each, were fetched when needed by `tools/release.py`. Options:
`--only tool-named --on tool.`.

- 9 releases run (b12774, b12903, b12948, b12991, b12997, b12999, b13000, b13004, b13024), 18 requests,
  121.6 s (the first run, with 7 downloads: 146.9 s).
- One row: `tool-named` `tool.wrong_name`, both modes, fails up to b12997 and passes from b12999
  ("disappears | b12997 | b12999"). There is no release b12998.

Independent check. Upstream PR [33701](https://github.com/ggml-org/llama.cpp/pull/33701), "chat : apply
named tool_choice in the qwen3-coder parser", was merged on 2026-12-04 at 19:34 UTC as commit
`66f43d51f`. GitHub's compare API says tag b12999 is that commit and b12997 is 2 commits behind it; the
other commit is a UI change (#32929). So bisect named the first release that contains the fix.

This closes the Qwen half of the week-10 note in KNOWN-BUGS.md ("Qwen 3.5 4B on this build also
ignored the name").

### 3.3 llama.cpp, the same with gpt-oss-20b

The same 139 releases and options, with `gpt-oss-20b-MXFP4.gguf`. Both ends fail `tool.wrong_name` in
both modes (got `['get_weather']`), so there is nothing to locate: exit code 2, 2 releases run,
4 requests, 10.7 s. On b13024 (2026-12-06) the gpt-oss fault of week 10 is still there.

### 3.4 Ollama, prompt parity of the Qwen 3.5 renderer

87 official releases, v0.17.4 to v0.40.21 (`ollama-releases.txt`; release candidates left out), the
`ollama-darwin.tgz` archive fetched when needed. Model: the 115 KB random-weight stand-in of week 4
(`tools/tiny_gguf.py`) with a Modelfile that sets `RENDERER qwen3.5` and `PARSER qwen3.5`. It can render
prompts and nothing else, hence `--prompt-only --reference <Qwen tokenizer files>`. Each release ran on
port 11500 with a model folder of its own.

- 11 releases run (v0.17.4, v0.17.5, v0.17.6, v0.18.1, v0.18.3, v0.19.0, v0.20.0, v0.20.2, v0.23.0,
  v0.32.4, v0.40.21), 165 requests, 14.7 s with the releases cached (the first run, with downloads:
  117.0 s).
- Counted failures: 11 at v0.17.4 and v0.17.5, 3 from v0.17.6 to v0.19.0, 2 from v0.20.0 on.

| Change | Last before | First after | Checks |
|---|---|---|---|
| disappears | v0.17.5 | v0.17.6 | `parity.prompt` of 8 fixtures: tool-auto, tool-history-reasoning, tool-named, tool-parallel, tool-required, tool-result-parts, tool-result-string, tool-unicode-args |
| disappears | v0.19.0 | v0.20.0 | `parity.prompt` of tool-nested-args |

The first row is the release that week 4 found by hand for bugs 2 and 3 of Ollama issue 14493. The second
is the nested `required` list dropped from the prompt (and nested keys reordered). KNOWN-BUGS.md said
"0.17.4 to 0.17.7; not in 0.30.7"; it now says "0.17.4 to 0.19.0; fixed in 0.20.0". Still failing at
v0.40.21: tool-description-html-chars and tool-history-nested-args, both already in KNOWN-BUGS.md.

### 3.5 llama.cpp b13024 with Qwen 3.5 0.8B: a difference of defaults

Measured on 2026-12-06 on macOS: llama.cpp build b13024 from the official release,
`Qwen3.5-0.8B-Q4_0.gguf`. The chat template of Qwen 3.5 0.8B turns thinking off unless `enable_thinking`
is true; the 4B template is the other way round, on unless it is false. The model card says
"Qwen3.5-0.8B operates in non-thinking mode by default".

- With no option, llama.cpp renders the generation prompt with thinking on
  (`<|im_start|>assistant\n<think>\n`). The template alone (transformers, no option) writes
  `<think>\n\n</think>\n\n`. `parity check --prompt-only`: 13 of 13 fail without `--reference-options`.
- With `--reference-options '{"enable_thinking": false}'` and with `'{"enable_thinking": true}'`, 13 of
  13 pass, text and token ids, because the option is then sent to the server too.

So there is no rendering fault: the server's default for this model differs from the model's own
default. It is in KNOWN-BUGS.md as a difference of defaults. Upstream, the open llama.cpp issue
[33743](https://github.com/ggml-org/llama.cpp/issues/33743) (opened 2026-12-04, about the Qwen4 template
and `reasoning_effort`) says the server passes `enable_thinking=true` whenever the request gives none,
which would explain this; its fix under review (pull request 33760) does not change that default. No
issue about the 0.8B default was found in a search of issue titles and text on 2026-12-06. Not reported;
whether it is intended is not known. It is not saved as an
evidence folder. `.github/workflows/real-server.yml` is written to repeat it on Linux (it expects 13 fail without an
option and 13 pass with each), together with a planted bisection. Its first run on GitHub, on 2026-12-06, gave exactly that, and named the planted
release in 3 of 3 trials.

## 4. What this means

- On a planted change that does not depend on the model, bisect named the right release in 10 of 10
  trials, running 8 of 64 releases each time.
- On real releases it re-found two results that were known by other means: the 0.17.6 fix of week 4,
  found by hand, and the llama.cpp fix, which matches the upstream commit. It found one date that was
  not known: the nested `required` list is fixed from Ollama 0.20.0.
- The llama.cpp result rests on a check of generated text (`--on tool.`). It held here because it
  matched the upstream commit. A bisection on generated text in general is not checked that way.
- The two bisections of real releases that located a change took 14.7 s (87 releases, 11 run) and
  121.6 s (139 releases, 9 run) on this machine with the builds already downloaded; the first runs,
  downloads included, took 117.0 s and 146.9 s.
- A server's default can differ from the model's own (section 3.5). Prompt parity shows it only when
  `--reference-options` is left out, so a run with an option can hide it.

## 5. The review before release

Three independent reviews of the week-11 code, each finding checked by a second reader. Then tests were
written and checked by breaking the code on purpose. Confirmed and fixed before release:

1. bisect read "the check was not run on this release" as "the check passes". A build that rejects or
   crashes on one fixture would have been named as the release that fixed that fixture's failure, with
   exit code 0. The same held for `parity.tokens`, which runs only after `parity.prompt` passes. Now a
   release that did not run a check is stepped over for it (section 2), and a check that fails at one end
   and was not run at the other is listed as not located.
2. A password in `--base-url` (`http://user:pass@host`) could be written into verdict details when the
   tokenize route or the render or replay request failed with an httpx error that quotes the URL
   (`parity.tokenize_failed`, `skipped` triage lines), and so into `run.json`, `report.md` and bisect's
   probe files. It was in the released versions 0.1.0 to 0.3.0. Fixed with one helper, `parity.said`.
3. `server.py`: a signal that had been handled once made every later server start in the same process
   exit. The list of signals was never cleared; it showed only in tests, in one file order.
4. `server.signals()`: a signal the process was started to ignore (nohup, a background job) is now left
   ignored, and SIGQUIT (`Ctrl-\`) also stops the server instead of leaving it running.
5. `--out` must hold no earlier bisection, or bisect exits with code 2 ("choose a new --out"). Before, a
   failed rerun left the old report next to new probe files.
6. In the releases file, `#` after a name also starts a comment.
7. The help text and these documents: exit code 1 and the repeatability of the default checks, as in
   section 2.
8. `tools/release.py`: the Ollama server gets a home folder of its own, so the installed Ollama's key
   file is not read (its modification time was unchanged after a run). The cache refuses a different
   asset for a tag already unpacked and a different Modelfile or model name for a model already created.
   `--fetch-only` was added, because the download counts against the 900 s a server has to start. The
   setup server is killed if it does not stop in 30 s, and SIGTERM during the setup runs the cleanup.
9. `tools/release.py`, found while its tests were checked: on a Python without tarfile's data filter
   (before 3.10.12 and 3.11.4) the tool's own path check let a chain of links write outside the folder
   (`d` to `.`, `s` to `d/..`, then the file `s/escaped`). Reaching it needs an archive whose digest
   matches the one GitHub publishes. On those versions an archive with any link is now refused.
   `tools/release.py` now has unit tests, with the network stubbed.

The four bisections of section 3 were run again with the fixed code and gave the same results.

## 6. What was not done

- Reading Ollama's source to find the commit behind the v0.20.0 change.
- Releases missing from the lists, such as Ollama v0.20.1, have no `ollama-darwin.tgz` or do not exist.
  The lists are what the GitHub API returned.
- Linux or another platform: `tools/release.py` uses the macOS arm64 asset names by default. The
  workflow `.github/workflows/real-server.yml` runs a Linux llama.cpp release build; its first run was green
  on 2026-12-06 (prompt parity and a planted bisection only).
- `--repeat` for noisy checks, probes in parallel, and resuming an interrupted bisection (it starts
  again; downloads are cached).
- `tools/release.py`'s unit tests stub the network; the downloads themselves were exercised only by the
  three bisections of real releases above.
- Reading llama.cpp's source for where the thinking default is set, and reporting the Qwen 3.5 0.8B difference.
