# Week 6 findings: stream rules with two severities

Measured on 2026-12-03 on a MacBook Pro (Apple M5 Pro, 48 GB).

## 1. Result

The stream checker now has two kinds of rule.

- **9 spec rules** (`S001` to `S011`): the stream breaks the OpenAI API description or cannot be put back together. These fail a run.
- **10 client-compat warnings** (`C001` to `C010`): the stream is allowed by the description, but a named client library mishandles it. These never fail a run. Each warning names the client and its version, says what the client does, and links the source lines at that version's commit.

The full table is [stream-rules.md](stream-rules.md), generated from the code.

| Measure | Value |
|---|---|
| Rules | 19: 9 spec, 10 compat |
| Rules with a source | 19 of 19 |
| Client sources behind the 10 compat rules | 19, in 6 packages |
| Compat claims rerun against the real library with this tool's own test streams | 18 of 19, and only part of some claims (section 3) |
| Time to validate 10,000 recorded chunks | 20 to 23 ms (section 4) |
| Compat warnings on the recorded Ollama 0.40.19 and llama.cpp 1.1.0 streams | none |

## 2. The compat rules

| Rule | Warns when | Clients it breaks |
|---|---|---|
| C001 | a tool call's function name is sent again on a later delta | openai-python, LangChain: the name is concatenated (`get_weatherget_weather`) |
| C002 | a tool call's id is sent again on a later delta | openai-python: the id is concatenated |
| C003 | tool-call indexes do not arrive as 0, 1, 2, ... | openai-python raises IndexError; openai-node fails when an index is skipped |
| C004 | a tool-call delta has no `function` object | LangChain raises; openai-node and openai-python fail in most cases; Vercel AI SDK drops the chunk; LiteLLM drops the delta |
| C005 | no delta of a tool call carries `type` | openai-node fails; openai-python emits no argument events |
| C006 | the first delta of a tool call has no function name, or a blank one | Vercel AI SDK (`@ai-sdk/openai`): with no name it fails or merges two calls; a blank name is dropped without an error |
| C007 | no delta of a tool call carries an id | LiteLLM's `stream_chunk_builder` drops the call |
| C008 | a tool call's id arrives after its first delta | Vercel AI SDK keeps an id it made up |
| C009 | the deltas of two tool calls are interleaved | openai-node and openai-python emit "arguments done" too early; with strict tools they fail |
| C010 | no delta carries `role` | openai-node's final helpers fail |

Versions: openai-python 3.62.2, openai-node 7.68.0, `@ai-sdk/openai` 4.0.128,
langchain-core and langchain-openai 1.8.5, LiteLLM 1.112.1. Each was the newest
release on PyPI or npm on 2026-12-03.

## 3. How the rules were found and checked

1. Two researchers read the source of the client libraries at their newest release and replayed hand-written streams to the real libraries.
2. A second reviewer per client family tried to refute each finding: fetched the linked lines, checked the commit belongs to the release tag, checked the shape against the API description, and reproduced it from scratch. 30 findings, 29 confirmed, 1 rejected. The reports are in `docs/evidence/stream-compat/research.json`.
3. I made rules from 18 of the confirmed findings (several findings share a rule). The review (section 8) added a 19th source, for a blank name under C006.
4. The bug zoo got one fault per compat rule. `tools/client_check.py` runs the real libraries against the zoo with each fault and compares what the library does with what the rule claims: 18 of 18 checked claims hold. Output: `docs/evidence/stream-compat/client-check.txt`.

What that rerun covers, and what it does not:

- It calls each library's plain streaming helper, without tools in the request. The parts of a claim that say "with strict tools" or "runTools" (C003, C004, C005, C009, C010) were reproduced by the researchers only; their outputs are in `research.json`.
- For C006 it checks the error for a missing name. The "merges two calls" case and the blank-name source are from the researchers' runs only.

That last step also showed which clients are not affected: for every fault the
output lists each client the rule does not name, and whether its result equals
the clean stream's.

## 4. Speed

`tools/bench_stream.py`, median of 7 runs:

| Recorded streams | Chunks in the set | Time per 10,000 chunks |
|---|---|---|
| Ollama 0.40.19, 13 streams | 2,137 | 22.5 ms |
| llama.cpp 1.1.0, 13 streams | 1,724 | 21.0 ms |
| llama.cpp 1.1.0 with `--skip-chat-parsing`, 12 streams | 1,839 | 20.2 ms |
| hand-made clean set, 13 streams | 92 | 22.6 ms |

A chunk is a data event other than `[DONE]`. The recorded sets were repeated until they passed 10,000 chunks. One machine,
Python 3.14; this measures the checker only, not the network.

## 5. Confirmed, but not made a rule

| Shape | Client | Why it is not a rule |
|---|---|---|
| A tool call whose joined arguments are the empty string | openai-python and openai-node, only with strict tools | Already a failure here: the joined arguments are not JSON. |
| A new tool call first appears in the chunk that carries `finish_reason` | openai-python, openai-node | Only one event is not emitted; the final message is right. |
| Content arrives before the delta that carries the role | openai-node | Only one event is skipped; the final message is right. |
| A `role` other than `assistant` in a delta | openai-node, Vercel AI SDK | No server is known to send it. |
| A blank function name (`""`) that is replaced later | `@ai-sdk/openai-compatible` | Covered by C006 when it is on the first delta. |
| The id arrives after the name | `@ai-sdk/openai-compatible` | Covered by C008. |
| A tool-call delta with no `function` key | `@ai-sdk/openai-compatible` | Covered by C004, which names `@ai-sdk/openai` for the same effect. |
| The checker cannot see whether a client uses strict tools | | So rules that depend on it say "with strict tools" in their text. |

Rejected by the second reviewer: "reasoning text in a non-standard delta field
is not concatenated by openai-node". True, but the API description does not
define that field, so the client breaks no described shape.

## 6. Shapes that are fine

These give no warning (each is a test): a whole tool call in one delta; role,
content and a tool call in one delta; a final chunk with empty `choices`
carrying `usage`; `finish_reason: "stop"` on a stream with tool calls (that is
a separate, non-stream check); `content: null` or `""` next to tool calls;
chunks without top-level `id`, `created` or `model`; a non-standard reasoning
field.

No client examined mishandles the first five. The last two are different:

- The API description requires `id`, `created` and `model` on every chunk. The checker does not enforce that, and no client examined needed them.
- A reasoning field is not in the API description, so nothing is said about it. openai-node keeps only its last fragment.

## 7. Limits

- Three of the nine spec rules (S007, S008, S009) are not stated in words in the API description. The table marks them "inferred" and gives the reason. A server could argue with them.
- A compat rule is true for the client version named. Clients change; the rules do not update themselves. `tools/client_check.py` is the way to recheck, and it needs the libraries installed.
- Seven packages were examined; six are behind a rule (openai-python, openai-node, `@ai-sdk/openai`, langchain-core, langchain-openai, LiteLLM). A stream with no warning can still break another client.
- `null` is read as "not sent" for every field. The API description allows `null` only for some of them (`content`, `finish_reason`). So `"name": null` is treated like a missing name, not as a wrong type.
- C005 (no `type`) and C007 (no id) only warn, because the chunk description requires neither. The call a client rebuilds from such a stream does lack a field the non-streamed description requires. The checker's own rebuilt message always says `type: function`.
- The description requires `choices` on every chunk and `delta` in every choice. A chunk without them is read as empty, not reported.
- The recorded streams of two servers trigger no warning. That is 38 streams from one model on one machine.
- Property tests for the stream checker are week 7 and are not in this week.
- `@ai-sdk/openai-compatible` was examined by the researchers but `tools/client_check.py` runs `@ai-sdk/openai` only.

## 8. Review

One round of independent review, each finding reproduced by a second reviewer
before I acted on it: 18 confirmed (two of them the same finding from both
reviewers), 1 more added by a second reviewer. What changed:

- New spec rule S011: a chunk whose `object` is not `chat.completion.chunk`. The description states it, and openai-python's streaming helper fails on such chunks (in `research.json`). Before, nothing checked it.
- S010 missed a wrong type when the value was empty or zero (`content: []`, `finish_reason: 0`). Fixed.
- A `function` that is `null` was reported as C006 or not at all; it is C004 now. A `type` of `""` now counts as no type.
- A wrong-typed `function` no longer adds false C005 and C007 warnings.
- A number too long for Python to read crashed the checker; it is S001 now. This was older than week 6.
- The sources of S001 to S003 pointed at the description of the older completions route. They point at the chat-completions text now.
- Three zoo faults could break a spec rule on a stream where the call starts in the last chunk, and one crashed on a chunk with empty `choices`. Fixed.
- The speed script printed its fastest and slowest run in a different unit from the median, and counted `[DONE]` as a chunk. Fixed; section 4 has the new numbers.
- Sections 1, 3, 5, 6 and 7 of this document said more than the evidence shows in several places. They are the corrected text.

Not changed, by decision: C005 and C007 stay warnings, and `null` stays "not
sent" (both in section 7).

After the fixes the new code was broken on purpose in 22 ways, one at a time.
The tests noticed 21. The last one (reading only the first choice of a chunk in
one zoo fault) changes nothing for any stream with one choice per chunk.

