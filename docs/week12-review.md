# Week 12: review against the plan, and the decision

Written on 2026-12-06. The plan is the 12-step roadmap this repository was built along; its steps are
called weeks and are units of work, not calendar weeks. The first commit is from 2026-12-02 and the
repository has been public since 2026-12-05. Week 12 of the plan has three parts: a public launch post
(Show HN), a written review against the numbers the plan asked for, and a decision. This is the review and
the decision. The launch post is not part of this document and had not been posted when it was written.

## 1. The decision

The plan's rule for the end of week 12: go on towards a paid version (scheduled or private runs for
companies) only with at least one of

- three written requests from companies for scheduled or private runs,
- one paid report,
- five outside repositories running the tool.

Otherwise keep it as an open-source project at about 2 hours a week, and say so in the README.

On 2026-12-06 none of the three is met: no request, no report sold, no outside repository
(section 3). So the rule gives: **no paid or hosted version; the project stays open source and is
maintained at about 2 hours a week.** The README says so.

The rule was applied one day after the repository became public and before any announcement, so the
three conditions had no real chance to be met. That is a fact about the timing, not a reason to read the
rule differently: the plan's week-8 rule already pointed the same way (section 4), and nothing built
since needs a paid version to be useful.

## 2. What the plan asked for, and what exists

The full table, row by row, is in [DESIGN.md, section 9](../DESIGN.md#9-plan-versus-repository). In short:

| Week | Planned | State |
|---|---|---|
| 1 | Fixture format, runner, 10 fixtures, zoo skeleton | Done: 13 core fixtures, runner, zoo |
| 2 | Text and token parity for llama.cpp; two written answers (vLLM's render route, `prompt_tokens` as a proxy) | Done; the vLLM answer is from its source, not from a run |
| 3 | Replay triage on Ollama; Qwen 3.5 27B locally | Triage built; the 27B model was never run, 4B was used |
| 4 | Ollama issue 14493 on old and current releases; diff explainer | Done on 4B and a stand-in model ([week 4](week4-findings.md)) |
| 5 | First public result, upstream comment if new; watch running | Write-up exists as a draft here; nothing posted upstream; the watch is run by hand |
| 6 | Stream state machine with two severities | Done: 9 spec rules, 10 client warnings ([rules](stream-rules.md)) |
| 7 | Property tests, zoo faults, mistral-common adapter | Done ([week 7](week7-findings.md)) |
| 8 | DESIGN.md with measured numbers, limitations, v0.1.0 | Done |
| 9 | Rate test, `compare`, A/A numbers | Done: `parity sample`, `parity compare` (DESIGN.md, section 6) |
| 10 | harmony adapter with gpt-oss-20b; pull-request Action; first messages | Adapter and Action done ([week 10](week10-findings.md)); no message was sent |
| 11 | Bisection across llama.cpp and Ollama releases, tested on a planted regression | Done ([week 11](week11-findings.md)) |
| 12 | Show HN, review, decision | Review and decision: this file. Show HN: not posted |

Planned and not done: Qwen 3.5 27B and a Gemma 4 build; vLLM and SGLang; gpt-oss on Ollama; about 60
fixtures (there are 17); results in SQLite and Minefield trap ids; a scheduled watch; a PyPI release;
every public message (upstream comments, e-mails, the launch post).

Done and not planned: a self-test workflow for the pull-request Action; `tools/release.py`, which fetches
official release builds and checks their digest; a CI job that runs the tool against a real llama.cpp
server on Linux; a review of each week's work before its release, with the mistakes it found listed in
[INCIDENTS.md](../INCIDENTS.md).

## 3. The numbers

### Numbers the plan wanted measured in the repository

| Number | Value | Where |
|---|---|---|
| Spec-violation alarms in repeat runs of the same server (plan: 0 in 5; later 20 runs) | 0 in 10 runs of `parity check`, llama.cpp with Qwen 3.5 4B. Not run on Ollama. 20 runs were not done | DESIGN.md, section 7 |
| False alarms of the rate test | With run 0 as the baseline, 0 of 11 comparisons in each of two arms; over every ordered pair, 2 and 4 of 132 | DESIGN.md, section 6 |
| Zoo faults detected | 1193 of 1193 (fault applied to saved answer, expected reaction) | `tools/zoo_matrix.py` |
| Requests and wall time of a full run | 26 chat requests; 44.8 to 101.2 s on llama.cpp with Qwen 3.5 4B | DESIGN.md, section 7 |
| Stream checker throughput | about 26 to 29 ms per 10,000 chunks | DESIGN.md, section 7 |
| Bisection on a planted regression, 10 trials | 10 of 10 right; 8 of 64 releases run per trial; 138 to 190 requests per trial | DESIGN.md, section 10 |
| The watch's time to detect a release | Not measurable: the watch is run by hand and its 6 rows were filled in one day | [WATCH.md](../WATCH.md) |
| Tests | 1009; CI on Linux and macOS, Python 3.10 and 3.14 | DESIGN.md, section 7 |

### Numbers the plan wanted counted every week

Read on 2026-12-06.

| Count | Value |
|---|---|
| Upstream issues or comments filed | 0 |
| Of those, confirmed by a maintainer | 0 |
| Outside repositories whose workflows call the tool (GitHub code search for the repository name) | 0 |
| Fixtures contributed by others | 0 |
| False alarms reported by others | 0 |
| Written requests for scheduled or private runs | 0 |
| Stars, forks, issues opened by others | 0, 0, 0 |

Every zero in this table has the same cause: nothing was announced or sent. They say nothing about
whether anyone would want the tool.

### What the tool found

All of it is in [KNOWN-BUGS.md](../KNOWN-BUGS.md) with versions and commands. The rows that are more than
a reproduction of someone else's report:

- Ollama issue 14493: bugs 2 and 3 are gone from v0.17.6; a nested `required` list was dropped from the
  prompt up to v0.19.0 and is rendered from v0.20.0; two escaping differences are still there in v0.40.21.
  v0.17.6 was found by hand in week 4 and again by `parity bisect` in week 11; v0.20.0 was found by
  `parity bisect` only.
- llama.cpp ignored the name in a named `tool_choice`. For Qwen 3.5 4B, `parity bisect` over 139 releases
  named b12999 as the first release that honours it; that tag is the commit of the upstream fix. For
  gpt-oss-20b the fault is still there on b13024.
- OpenAI's harmony library and the gpt-oss chat template differ in four places, with no server involved.
- llama.cpp b13024 renders Qwen 3.5 0.8B with thinking on by default; the model's own template leaves it off.

None of these was reported upstream, so none was confirmed or rejected by a maintainer.

## 4. The plan's earlier decision points, read again

- **Week 2** (drop GLM and Kimi if vLLM's render route needs weights and the token count is too loose a
  proxy): the route does not need weights, per vLLM's source; the token count is too loose. vLLM was
  never run, so the tool covers llama.cpp and Ollama only, and the README says "Not built yet: prompt
  parity for vLLM".
- **Week 5** (stop adding features if issue 14493 gives nothing reproducible or repeat runs raise
  alarms): both came out well, so work went on.
- **Week 8** ("if the tool has found nothing a maintainer did not already know, it is a regression suite
  ... skip the commercial test"): nothing was sent to a maintainer, so nothing was confirmed as new. By
  this rule the project was already a regression suite at week 8. Weeks 9 to 11 were built anyway, as
  engineering work, not as steps towards a product.

## 5. The plan's stop signs, checked on 2026-12-06

| Stop sign | State | What was looked at |
|---|---|---|
| Model Serving Minefield adds reference-token parity or streamed tool-call validation | Not found | Its main branch and five open pull requests. The closest pieces: a check that compares the token ids of two marker strings with ids the user supplies, and one streaming request without tools |
| vLLM or SGLang publish cross-model template and parser conformance from their own CI | Partly | vLLM's `tests/tool_use` runs one tool-call suite against about 10 models, each with its own template and parser, in its CI. The results are in CI logs; no table is published. Nothing comparable was found in SGLang's CI |
| Inferact, Promptfoo, OpenRouter or Artificial Analysis ship conformance tests for private endpoints | Partly | OpenRouter's Private Endpoints (2026-10-14, Enterprise) validates a customer's own endpoint once when it is registered: accepted key, response shape, streaming, usage fields, model id. Its documentation lists no check of tool-call correctness or chat templates. Artificial Analysis publishes an accuracy index of public endpoints. Promptfoo can target a local server and has tool-call assertions. Nothing found from Inferact |
| The tool cannot tell a weak model from a broken server on the models the machine can run | Not shown either way | Triage is built and tested on recorded and injected answers; it has never met a real serving fault ([LIMITATIONS.md](../LIMITATIONS.md)) |
| A maintainer says twice that a filed issue was noise | No | Nothing was filed |
| At week 12, none of the continue conditions is met | Yes | Section 1 |

Other tools, found in the same search. Going by their README files, small projects now do parts
of what this one does:
[template-studio](https://github.com/ranjankumar-gh/template-studio) compares token ids from llama.cpp
and vLLM with the reference template and reports the first index that differs;
[eleanity](https://github.com/TheusHen/eleanity) compares runtimes layer by layer;
[toolcall-conformance](https://github.com/LeeGyeongPil/toolcall-conformance),
[oaiconform](https://github.com/thousand-ships/oaiconform) and
[oaiprobe](https://github.com/Yi-111-a/oaiprobe) check streamed tool calls of an OpenAI-compatible
endpoint. Only their README files and, for the first, one source file were read; none was run. No tool
was found that bisects server releases for a change in tool-calling behaviour; the ones found bisect for
speed. So the gap this project was started for has narrowed since the plan was written, which is one
more reason not to build a paid version on it.

## 6. What happens next, at about 2 hours a week

In this order, and only as far as the time goes:

1. The launch post and the upstream messages. The facts for the gpt-oss
   named `tool_choice` report and for issue 14493 are in the findings documents.
2. Keep CI green; rerun the watch and the two real bisections when llama.cpp or Ollama change something
   the fixtures cover.
3. Fix wrong verdicts that anyone reports, each with an INCIDENTS.md row.
4. From the list of what was planned and not done, in the order of what a user asks for first. Without a
   user asking: vLLM prompt parity, then more fixtures.

The rule will be read again if one of its three conditions is met.

Work after this review is in CHANGELOG.md from 0.5.0 on.
