# Week 7 findings: property tests, zoo faults, a Mistral reference

Measured on 2026-12-03 on one Mac with Apple Silicon.

## 1. Result

| Part | Result |
|---|---|
| Property tests for the stream checker | 14 properties. They found 1 bug in the checker; the review found 2 more in the same function (section 2). |
| Zoo faults | 31 at that time, was 16. Applied to every saved transcript of that time (51): the checker reacted as it should in 906 of 906 cases. The table in section 3 is regenerated and now shows 32 faults on 64 transcripts (week 10). |
| Reference from Mistral's own tokenizer | `--reference mistral:v3` compares token ids with mistral-common (section 4). |
| First run of it: llama.cpp with a 2024 GGUF file of Mistral 7B Instruct v0.3 | With Mistral's chat template, the server's prompt has 1 to 6 extra tokens on each of the 11 conversations compared. llama.cpp's tokenizer acts on the setting that removes them since 2026-11-25, but reads it from the model file, and this file is too old to have it. With the setting given by hand, 11 of 11 are equal. A twelfth, with a prefilled answer, differs either way (sections 5 to 7). |

## 2. Property tests

`tests/test_properties.py`, with Hypothesis. A property is a statement that
must hold for every input the library generates, not for one example.

| Property | What is generated |
|---|---|
| A message reassembles the same however it is cut into deltas | content, 0 to 3 tool calls, every cut position, and four layouts: text on the role chunk, text and a call in one delta, two calls in one delta, the finish on the last delta |
| A recorded stream reassembles the same when its deltas are cut again | each saved stream (51 at that time), cut at random places |
| Framing does not change the result | CRLF, CR, a byte order mark, comment lines, other fields, `data:` without the space, data split over lines |
| The runner reads the same stream however the bytes arrive | each saved stream (51 at that time), split at random byte positions; in the 15 streams (at that time) that have characters of several bytes, always also inside one |
| No text crashes the checker | any text |
| No JSON crashes the checker | any JSON values as events |
| One wrong value anywhere does not crash the checker | a valid stream with one value replaced by any JSON value |
| A stream cut short is reported and keeps what arrived | a valid stream cut after any event |
| The zoo streams a body back to the same message | any non-streamed answer |
| A compat fault warns and leaves the message alone | each of the 10 compat faults on generated streams |
| A spec fault is reported as its rule | each of the 9 spec faults |
| A legal variation changes nothing | each of the 6 legal variations |
| Two calls glued under one index are a failure | two or three generated calls |
| Only the start of valid JSON counts as cut off | a generated JSON object, stopped at every position |

A property over all inputs runs 100 examples. A property that runs once per
saved stream or once per fault runs 10 examples for each. The examples are the
same every time, so a failure can be repeated. `HYPOTHESIS_PROFILE=explore`
runs 3,000 random examples (60 per stream or fault); it passes.

**Bugs in the event reader (`sse.data_events`).** All three are older than this week.

1. A stream that starts with a byte order mark lost its first event. The event-stream format says one leading byte order mark is dropped. Found by the framing property.
2. An event with no blank line after it was read. The format says such an event is never dispatched, and openai-python does not yield it. So a stream that ends `data: [DONE]` and one line end was accepted as finished. Now it is not read, and `S002` (and `S008` if the lost event carried the finish) reports it. Found by the review: the framing property had the same mistake in its generator, so it could not see it.
3. A line that is only `data`, with no colon, was ignored. The format reads it as an event with empty data, and openai-python fails on that. Now it is `S001`. Found by the review.

No recorded stream of Ollama or llama.cpp has any of the three shapes.

## 3. Zoo faults

In week 7 the zoo could change a saved answer in 31 ways, in four groups (week 10 added a seventh other fault, `harmony-in-content`):

| Group | Count | The checker must |
|---|---|---|
| Spec faults, one per spec rule (`S001` to `S004`, `S007` to `S011`; there is no `S005` or `S006`) | 9 | fail with that rule |
| Compat faults, one per warning (`C001` to `C010`) | 10 | warn with that rule and add no failure |
| Legal variations | 6 | say nothing new |
| Other faults: tool-call markup left in `content`, arguments cut short, arguments as an object, a wrong `finish_reason`, two calls glued under one index, the tail of one call under the next index | 6 | add one named check as a failure (a warning for `finish_reason`) |

Before this week there were 16. New: 7 of the 9 spec faults (`no-done` and
`merged-calls` existed), the 6 legal variations, `calls-glued` and `tail-leaked`. The legal
variations are CRLF line ends, `data:` without a space, comment lines between
events, one character per delta, a whole tool call in one delta, and a final
chunk with `usage` and empty `choices`.

`tools/zoo_matrix.py` applies every fault to every saved transcript (51 at that
time: the hand-made set and the recorded Ollama and llama.cpp sets) and checks the
reaction. Two rules decide what is counted:

- A fault that leaves the events of a transcript as they were is not counted for it. A tool-call fault does nothing to a plain chat answer. The three variations that only change how events are written (`crlf`, `no-space`, `pings`) are counted when the text changes; they never change an event.
- `wrong-finish-reason` is not counted for the two transcripts of a named `tool_choice`: there `stop` is what OpenAI itself sends.

The table is the tool's output of today, so it is not the week-7 count. Week 10
added the fault `harmony-in-content` and 13 recorded gpt-oss answers: 32 faults
on 64 transcripts. In week 7 it was 31 faults on 51 transcripts, 906 of 906.

| Fault | The checker must | Transcripts it changes | Reacts as it should |
|---|---|---|---|
| `args-as-object` | add `tool.arguments_not_string` as a fail | 27 | 27 |
| `args-object-stream` | fail with its rule | 27 | 27 |
| `args-truncated` | add `tool.arguments_invalid_json` as a fail | 27 | 27 |
| `bad-json` | fail with its rule | 64 | 64 |
| `calls-glued` | add `tool.arguments_invalid_json` as a fail | 4 | 4 |
| `content-after-finish` | fail with its rule | 64 | 64 |
| `crlf` | say nothing new | 64 | 64 |
| `data-after-done` | fail with its rule | 64 | 64 |
| `harmony-in-content` | add `tool.markup_in_content` as a fail | 27 | 27 |
| `id-late` | warn, not fail | 27 | 27 |
| `id-repeated` | warn, not fail | 21 | 21 |
| `index-from-one` | warn, not fail | 27 | 27 |
| `interleaved` | warn, not fail | 3 | 3 |
| `markup-in-content` | add `tool.markup_in_content` as a fail | 27 | 27 |
| `merged-calls` | fail with its rule | 4 | 4 |
| `name-late` | warn, not fail | 27 | 27 |
| `name-repeated` | warn, not fail | 21 | 21 |
| `no-done` | fail with its rule | 64 | 64 |
| `no-finish` | fail with its rule | 64 | 64 |
| `no-function-key` | warn, not fail | 27 | 27 |
| `no-id` | warn, not fail | 27 | 27 |
| `no-index` | fail with its rule | 27 | 27 |
| `no-role` | warn, not fail | 64 | 64 |
| `no-space` | say nothing new | 64 | 64 |
| `no-type` | warn, not fail | 27 | 27 |
| `one-character-deltas` | say nothing new | 63 | 63 |
| `pings` | say nothing new | 64 | 64 |
| `tail-leaked` | add `tool.arguments_invalid_json` as a fail | 4 | 4 |
| `usage-chunk` | say nothing new | 64 | 64 |
| `whole-calls` | say nothing new | 21 | 21 |
| `wrong-finish-reason` | add `finish_reason.mismatch` as a warn | 24 | 24 |
| `wrong-object` | fail with its rule | 64 | 64 |
| **Total** | | **1193** | **1193** |

The test suite compares this table with the tool's output, so it cannot go
stale without a test failing.

Three faults look alike and are caught differently:

- `merged-calls`: a second call starts under an index that already has a call, with its own id and name. The checker sees the second id and reports `S009`.
- `calls-glued`: the second call's argument deltas arrive under the first call's index, with no id and no name. Nothing in the stream says a second call began, so no stream rule fires. The run fails because the joined arguments are two JSON objects in a row, which is not JSON.
- `tail-leaked`: the end of the first call's arguments arrives at the start of the second call's. This is what vLLM issue 42696 describes, and the roadmap's "two boundaries in one delta" pattern. Every delta is well formed, so again no stream rule fires; the run fails because neither call's arguments are JSON.

The roadmap asked for that pattern to be "reported as a spec violation". It
fails the run, through the arguments check and not through a stream rule: the
form of the stream is correct, only its content is wrong.

Broken arguments used to become "inconclusive" whenever the answer ended with
`finish_reason: length`. Now they do only when the text is the start of valid
JSON, which is what a cut-off answer looks like. Two values in a row, or text
that starts wrong, fail. A property test checks the rule on generated JSON.

Two delta entries in one chunk (the end of one call and the start of the next)
are legal and give no warning. A test shows it.

## 4. A reference from Mistral's own tokenizer

```bash
uv sync --extra mistral
uv run parity check --base-url http://localhost:8080/v1 --model m --reference mistral:v3 --prompt-only
```

Mistral publishes a tokenizer library, mistral-common, that builds the token
ids of a conversation without a chat template. `--reference mistral:v3` uses
it. The names are `v1`, `v2`, `v3`, `v3-tekken`, `v7`, or the path of a
tokenizer file whose name carries the version (`tokenizer.model.v3`,
`tekken.json`). A file named only `tokenizer.model` is refused: the library
would read it as v1.

- The comparison is by token id only. mistral-common has no prompt text to compare.
- It needs a server that returns token ids for a text with control tokens. Today that is llama.cpp (`/apply-template`, then `/tokenize`). On other servers the check is `skipped`.
- mistral-common refuses some conversations. It wants tool-call ids of exactly 9 letters or digits, and it refuses reasoning in a past assistant message. 4 of the 13 core fixtures are refused for that; they are reported as `skipped` with the library's message. Three fixtures for Mistral are in `fixtures/mistral`: two tool conversations with ids in Mistral's form, and one prefilled answer.
- The name must fit the model, and a wrong name does not always show. Of the 12 conversations `v3` can encode, `v3-tekken` gives other ids on all 12 and `v1` on 10 (it refuses the 2 with a tool result), but `v2` gives the same ids on 10 and `v7` on 9. This was compared offline, without a server. Ids the reference does not know are shown as `<id N>`.

## 5. First run: llama.cpp with Mistral 7B Instruct v0.3

- Model file: `Mistral-7B-Instruct-v0.3-Q4_K_M.gguf` from `bartowski/Mistral-7B-Instruct-v0.3-GGUF`, revision `61fd4167`, sha256 `1270d22c0fbb3d092fb725d4d96c457b7b687a5f5a715abe1e818da303e562b6`. A third party converted it on 2024-05-22; Mistral did not.
- Server: llama.cpp 1.1.0 (build 12774, commit `171527522`, 2026-11-26).
- References: mistral-common 1.13.1 (`v3`), and transformers with the tokenizer files and chat template of `mistralai/Mistral-7B-Instruct-v0.3` at revision `c170c708`.
- 12 fixtures can be encoded by mistral-common: 9 core and the 3 Mistral ones. The prefilled one is treated apart, below. The other 11:

| Server start | Equal to mistral-common | What differs |
|---|---|---|
| As downloaded | 0 of 9 core; the 2 tool fixtures get HTTP 400 | The template inside the file is an old one. It knows user and assistant turns only. Tool definitions are left out without an error: `tool-auto` is 18 tokens, the reference has 108. A conversation with a tool result is refused. |
| `--chat-template-file` with Mistral's template | 0 of 11 | The prompt text is right. The ids have 1 to 6 extra tokens. |
| The same, and `--override-kv tokenizer.ggml.metaspace.prepend_scheme=str:first` | 11 of 11 | nothing |
| The same, and `--override-kv tokenizer.ggml.add_space_prefix=bool:false` | 11 of 11 | nothing here, but see the table of four texts |

transformers and mistral-common give the same ids on all 11. With Mistral's
template, llama.cpp's prompt text equals the text transformers builds on all
11, apart from the leading `<s>`, which llama.cpp adds as a token. So the
second row is a tokenizer difference, not a template difference.

The extra token is always id 29473, a lone space (`▁`), after a control token
that is followed by a space:

```text
text         [INST] Reply with one short sentence ...
reference    <s> [INST] ▁Rep ly ▁with ▁one ...          19 tokens
llama.cpp    <s> [INST] ▁ ▁Rep ly ▁with ▁one ...        20 tokens
```

The server's `usage.prompt_tokens` for the chat request is 20, so the model
does read the extra token. With either override it is 19. The data for every
fixture is in `docs/evidence/mistral/`.

### Cause

The `tokenizer.json` in Mistral's repository says `prepend_scheme: first`: a
space goes in front of the first piece of text only. llama.cpp's converter
writes that setting into a model file, as the key
`tokenizer.ggml.metaspace.prepend_scheme`, since 2026-10-22 (pull request
23343), and llama.cpp reads it since then (`src/llama-vocab.cpp` at commit
`4c0ad42e`, lines 3033 to 3043). Its tokenizer for this kind of vocabulary
acts on it since 2026-11-25, pull request
[31986](https://github.com/ggml-org/llama.cpp/pull/31986), "honor
metaspace_prepend_scheme for SPM". The build measured here contains both.

This file is from 2024 and has no such key; no file converted before
2026-10-22 can have it. Without the key llama.cpp keeps its old behaviour: a
space before every piece of text that follows a control token, also when the
text already starts with one (lines 3838 to 3862).

So two things come together: an old file, and a default that stays wrong for
old files. It is not an open llama.cpp bug in the sense of something left to
fix in the tokenizer. I read in the source that the converter writes the key;
I did not run a conversion.

### Four short texts

Tokenized with `/tokenize` (`docs/evidence/mistral/four-texts.json`):

| Text | transformers | llama.cpp default | `add_space_prefix=false` | `prepend_scheme=first` |
|---|---|---|---|---|
| `Hello world` | `1 23325 2294` | same | `1 16998 2294` (differs) | same |
| ` Hello world` | `1 23325 2294` | `1 29473 23325 2294` (differs) | same | same |
| `[INST]Hello[/INST]` | `1 3 16998 4` | `1 3 23325 4` (differs) | same | same |
| `[INST] Hello[/INST]` | `1 3 23325 4` | `1 3 29473 23325 4` (differs) | same | same |

`prepend_scheme=first` equals transformers on all four. `add_space_prefix=false`
is the wrong tool: it also removes the space at the very start, so a completion
prompt that starts with text gets a wrong first token.

The two references do not agree on raw text. For ` Hello world` mistral-common
gives `1 29473 23325 2294`, the same as llama.cpp's default and not the same as
transformers. They agree on every chat prompt measured, which is what this
tool compares.

### A prefilled answer

The fixture `mistral-prefill` ends with the start of the assistant's answer
("The colour is"). It differs on every server start, also with the overrides:

```text
reference    ... [/INST] ▁The ▁colour ▁is
llama.cpp    ... [/INST] The ▁colour ▁is      (with either override)
```

`/apply-template` returns `[INST] Name a colour.[/INST]The colour is`: the
answer's start is appended with no space. transformers with
`continue_final_message` writes `[/INST] The colour is`, and mistral-common
gives the same ids as transformers. Without an override llama.cpp's added space
hides this difference at that position (the fixture still fails there, on the
extra token after `[INST]`; as downloaded the server has 12 tokens against 10).

The chat route runs the prompt that `/apply-template` shows. I sent the chat
request, then asked the same slot to continue from a list of ids. With the
ids of `/apply-template` the server reused the whole prompt, on both servers.
With the reference ids it had to read tokens again: 3 on the server with the
`prepend_scheme` override, 8 on the server without one. So with the override
the model reads `The`, not `▁The`; without it the model reads `▁The` and the
extra token after `[INST]` (`docs/evidence/mistral/prefill.json`,
written by `tools/mistral_effect.py`).

This one is llama.cpp's own doing and not the file's. I found no report of it
in llama.cpp's tracker (title searches for "prefill" in issues and pull
requests). I did not measure whether it changes the answer.

## 6. Does it change the answer?

Three prompts, each sent to `/completion` as a list of token ids, once with the
reference ids and once with the ids of the server without an override.
Temperature 0, seed 0, 64 new tokens, 3 runs each; the 3 runs agreed every time.

| Fixture | With the reference ids | With the server's ids |
|---|---|---|
| `plain-chat` | "The color of a clear daytime sky is blue." | "The clear daytime sky is typically blue." |
| `tool-auto` | the tool call `get_weather(city: Paris, unit: celsius)` and nothing else | the same call, then two sentences that say the weather is not available |
| `mistral-tool-result` | "The weather in Paris is clear with a temperature of 22 degrees Celsius." | the same |

So the extra tokens change the output in 2 of 3 cases. In the tool case the
call itself is the same; the model adds text after it. The chat route agrees:
for `plain-chat` the server without an override answers the second sentence,
and with either override the first. Three prompts on one quantized file say
that an effect exists. They do not say how often or how large. Data:
`docs/evidence/mistral/effect-on-output.json` (with its settings; written by
`tools/mistral_effect.py`) and `four-texts.json`.

## 7. Upstream

- The extra space tokens are fixed in llama.cpp for files that carry the key: the converter writes it and llama.cpp reads it since pull request 23343 (merged 2026-10-22), and the tokenizer acts on it since pull request [31986](https://github.com/ggml-org/llama.cpp/pull/31986) (merged 2026-11-25). The description of 31986 shows the same symptom on another model: two unwanted space tokens after control tokens.
- Issue [23840](https://github.com/ggml-org/llama.cpp/issues/23840) (opened 2026-05-28, closed by the stale bot on 2026-07-13) reported the code path earlier, with Mistral 7B in its list of affected families. Its example is a different symptom on TinyLlama.
- The model file's page has 4 discussions. None is about prompt tokens. One from 2025-03-31 asks whether the file supports function calling and has no answer; the old template is why it does not.

The extra space tokens are not a new llama.cpp bug. The missing space before a
prefilled answer (section 5) is llama.cpp's behaviour and I found no report of
it; one fixture on one model is not enough for me to call it a bug yet.
Nothing was posted. What a user of
this file can do today is start the server with Mistral's template and the
`prepend_scheme` override. A note for the file's page is drafted in
[docs/upstream](upstream/bartowski-mistral-7b-v0.3-gguf.md); it has not been posted.

The first version of this section said the cause was not fixed upstream and
proposed a comment on issue 23840. The review found pull request 31986. See
section 9.

## 8. Limits

- One model file, from one third-party converter, at one quantization (Q4_K_M), on one machine, with one llama.cpp build.
- Whether other Mistral GGUF files lack the key was not checked. A file converted after the converter learned to write it should not show the difference; I did not test one.
- The old template inside the file is a property of that file, not of llama.cpp.
- The effect on output is 3 prompts. No rate was measured.
- 4 core fixtures are refused by mistral-common, so tool history with OpenAI-style ids and past reasoning are not compared.
- Ollama was not tested with Mistral: it has no route that returns token ids.
- The triage step (serving fault or model fault) does not know Mistral's tool-call layout, so with a Mistral reference it gives no verdict.
- Only `v3` was run against a server. The other four names were compared with `v3` offline only (section 4).
- A property test shows no counterexample among the inputs generated. It is not a proof. The generated streams have one choice per chunk; a second choice is covered by single examples only.
- The byte-split property covers the reader this tool uses (httpx). It says nothing about another HTTP client.
- The zoo faults assume one choice per chunk. With several, `one-character-deltas` and `content-after-finish` were fixed for the cases the review found; no other fault was tried on such streams.
- `whole-calls` puts everything a call's later deltas carry into its first delta. On a stream that already has a warning about those deltas it removes the warning: a late id, name or `function` object (`C008`, `C006`, `C004`), a repeated name or id (`C001`, `C002`), interleaved calls (`C009`). On such a stream it is not "nothing new".
- The rule for cut-off arguments tries to finish the text with a fixed list of endings. The test stops generated objects at every position, and `true`, `false` and `null` after every letter. Two real starts of JSON are not called cut off, because Python cannot read them: a number of more than 4,300 digits and nesting deeper than Python's limit. Complete arguments of that kind are reported as `inconclusive`, not as a failure.
- Only one call of an answer can be "cut off by max_tokens": in a stream the call whose delta arrived last, in a non-streamed answer the last in the list. Broken arguments in any other call fail the run, also with `finish_reason: length`.
- `NaN` and `Infinity` are not JSON, and the checker now says so for arguments, stream chunks and bodies. Python's own parser accepts them; `JSON.parse` in a client does not.
- A stream chunk or a body that Python cannot read (a number of more than 4,300 digits, nesting beyond its limit) is a failure, because nothing in it can be checked; the detail names the reason. That is stricter than for arguments, where the rest of the answer can still be checked.
- The zoo faults were tried on streams with a `null` function object and with three and four calls after the third review. Streams with several choices were not. `name-late` and `no-function-key` leave a stream alone when the first delta of no call has what they move.

## 9. Review

One round of independent review by three reviewers, each finding reproduced by
a second reviewer before I acted on it: 32 confirmed (2 of them twice, from two
reviewers), 1 more added by a second reviewer. What changed:

- **The upstream story was wrong.** The text said the extra tokens were an unfixed llama.cpp problem and that no setting gives the right ids everywhere. Pull request 31986 had fixed it eight days before, in the build I measured, for files that carry a key this file lacks. Sections 1, 5, 7 and 8, the row in KNOWN-BUGS.md and the draft for upstream are rewritten, and the override was measured.
- The override I had proposed (`add_space_prefix=false`) is wrong for text at the start, and neither override gives the reference ids for a prefilled answer. A fixture for that was added.
- The event reader accepted an event with no blank line after it, and ignored a bare `data` line (section 2).
- `calls-glued` did not fail a run when the answer ended with `finish_reason: length`. Fixed in the arguments check.
- Seven zoo faults crashed on legal streams in which the id, the name or the arguments arrive on a later delta. `bad-json` did nothing on a stream of one chunk and could also remove the finish. `crlf` broke a stream that already used CRLF. `whole-calls` dropped an id that arrived late. All fixed, with a test over every fault and four unusual layouts.
- The detection table counted a transcript as changed when only the spacing of its JSON changed (934 then; 902 for the 30 faults of that moment, 906 for 31 when this document was written), accepted any new failure as the right reaction, and was not compared with this document. Fixed.
- The byte-split property never cut inside a character, in 3,000 examples. It now always does where the stream has one. I checked it by making the reader decode each piece on its own: the property fails.
- The default run did not reach every saved stream or every fault. Those properties now run once for each.
- The generated streams had one layout. Four layouts were added, and single tests for the shapes they still cannot show (tool-call data after the finish, two names under one index, a second choice).
- The Mistral reference crashed the run when the server returned an id outside its vocabulary, read a file named `tokenizer.model` as v1 without saying so, and crashed on a file that is not a tokenizer. A failed `/tokenize` call was reported as a failed render. All fixed.
- Smaller corrections to this document: the fault count before this week (16, not 19), the wording of three table rows, the `<s>` in the text comparison, and a comment that named the wrong vLLM issue.

A second round reviewed the fixes: 15 findings confirmed, 13 different ones.
None was a false claim of the size of the first. What changed:

- Four compat faults broke streams in the new layouts (a spec failure from `interleaved`, an extra warning from three others). They now give each call delta its own chunk first, and the four fault properties draw all layouts.
- `merged-calls` was called the roadmap's "two boundaries in one delta" pattern; it is not. The fault `tail-leaked` was added for it (section 3).
- The rule for cut-off arguments was too coarse (a number cut after its dot failed). It is now "the text is the start of valid JSON".
- "With a wrong name every prompt differs" was not measured and is false for `v2` and `v7` (section 4).
- The dates of the upstream change were one step short: the key is read since 2026-10-22, acted on since 2026-11-25.
- The prefill difference was called unchecked on the chat route; it is checked now. The file as downloaded was measured for it too.
- Smaller: the counting rule of the table, three untested parts of earlier fixes, a README comment.

Before the review the new code was broken on purpose in 30 ways, one at a
time, on a copy of the repository. The tests noticed 28. The two they missed
got a test each and are noticed now. After the review's fixes the same was done
again with 29 new changes, in the fixed code and in the detection table: the
tests noticed 29 of 29. One of them makes the stream reader decode each piece
of bytes on its own; the byte property fails on it, which it did not before.
After the second round, 12 more changes in its fixes: the tests noticed 10. One of the two others was a line that
changed no result, and it was removed; the other got a test and is noticed now.

A third reviewer checked the second round's fixes and ran the whole week again
on a copy. All 13 were fixed or partly fixed; it found 18 more points, none in
the Mistral numbers. What changed:

- Four zoo faults crashed on a legal stream whose `function` object is `null` (`args-object-stream`, `whole-calls`, `name-repeated`, and the new `tail-leaked`). The sentence above, "a test over every fault and four unusual layouts", was true and not enough. There are eight layouts now.
- With `finish_reason: length`, broken arguments in the first of two calls were called "maybe cut off". Only the last call can be.
- `interleaved` lost and doubled deltas on a stream with three calls, and rewrote a stream it could not interleave.
- `NaN` in arguments passed as JSON, and `{"a": NaN` counted as cut off. A number of more than 4,300 digits in arguments or in a body, or very deep nesting in arguments, crashed the checker (older than this week).
- `tail-leaked` and `args-truncated` changed nothing visible when the arguments ended in a space in the same delta as the closing brace.
- In this document: the property count (14, not 13), a stale total, `v1` (it refuses 2 of the 12 conversations and differs on 10), a limit that contradicted section 4, the limit of `whole-calls`, and the prefill paragraph, which held only for the server with the override. The same error was in the prefill row of KNOWN-BUGS.md.
- The evidence files for the effect on output and for the prefill check did not record their settings. Both were measured again with `tools/mistral_effect.py`, which writes the settings; every value came out the same.
- Four changes to the code that no test noticed got a test each.
- One saved transcript (`llamacpp-1.1.0-qwen3.5-4b-q4_k_m/tool-history-reasoning`) held the full path of the model file on my machine as its model name, 49 times. It now has the relative path the other 12 have; nothing else in it changed.

After the third round, 32 more changes in its fixes, on a copy: the tests
noticed 32 of 32.

A fourth reviewer checked the third round's fixes on a copy and found 3
defects in them and 5 smaller points. What changed:

- The fix for a trailing space in `tail-leaked` and `args-truncated` did not work when the space is a delta of its own, which a saved llama.cpp stream has. They now take the last delta that has more than white space.
- "Only the last call can be cut off" used the highest index. In a stream with interleaved calls or indexes out of order that blamed the call that was being written and could excuse another. It now uses the call whose delta arrived last.
- Recording an answer that holds half a surrogate pair as an escape crashed the run (older than this week).
- A body that could not be read was reported as "no message in the body". The detail now gives the reason.
- The position given for a `NaN` could point inside a string. `no-role` crashed on a chunk whose `delta` is `null` (week 6 code). `name-late` rewrote a stream in which it had nothing to move.
- This section said deep nesting in a body crashed the checker; it did not, a week 6 test covers it. Corrected above.
- Three changes to the fixes that no test noticed got a test each.

After the fourth round, 19 more changes in its fixes, on a copy: the tests
noticed 18. The other one (the index of a call used where its place in the list
is meant) got a test and is noticed now.
