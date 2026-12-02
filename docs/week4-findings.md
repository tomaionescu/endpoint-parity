# Week 4 findings: Ollama issue 14493, and the diff explainer

Measured on 2026-12-02 and 2026-12-03 on a MacBook Pro (Apple M5 Pro, 48 GB).

The issue: https://github.com/ollama/ollama/issues/14493 ("Qwen 3.5 27B: Tool
calling completely non-functional and repetition penalties silently ignored",
opened 2026-02-27 against Ollama 0.17.4, still open). It makes four claims.
This week tests each one on the release it was written against and on the
current release.

## 1. Result

| Claim in the issue | 0.17.4 | 0.17.5 | 0.17.6 | 0.17.7 | 0.40.19 (current) |
|---|---|---|---|---|---|
| Bug 2: the tool-call format the prompt asks for, and past calls, in a JSON layout the model was not trained on | present | present | fixed | fixed | fixed |
| Bug 3: reasoning not closed with `</think>` before a tool call in the history (thinking on) | present | present | fixed | fixed | fixed |
| Bug 4: no `<\|im_end\|>` and no new assistant turn when the conversation ends with a tool call | present | present | present | present | present |
| Bug 1: sampling penalties ignored | not tested | not tested | not tested | not tested | not reproduced, but on different runners (section 3) |

The rows for bugs 2 to 4 are with thinking on, Ollama's default for this model.
In bug 2 the tool definitions themselves were never the problem: they are JSON
in the model's template too.

Bug 3 has a second half that is not fixed. With thinking off (`reasoning_effort:
none`), 0.40.19 leaves the past turn's reasoning out of the prompt. The
template and llama.cpp keep it. The fixture `tool-history-reasoning` fails
there. Ollama also reads past reasoning only from the message field
`reasoning`. Sent as `reasoning_content`, the name the template and llama.cpp
read, it is dropped; no specification settles which name is right.

Bug 4 is narrower than the issue says. The issue says it "breaks the entire
tool call round-trip loop". In the normal loop a tool result follows the call,
and then every release tested opens the new assistant turn correctly. The
prompt stops early only when the assistant's tool call is the last message of
the request.

For that request there is no agreed answer:

- The model's chat template, with `add_generation_prompt`, closes the turn and opens a new one.
- transformers refuses to continue such a message (`continue_final_message`) when its content is null: "the final message has no content to continue". With content `""` or text it continues the text and leaves the tool call out.
- llama.cpp 1.1.0 answers HTTP 400: "Cannot continue an assistant message that contains tool calls."
- Ollama leaves the turn open after `</tool_call>`, as it does for a text prefill.

So this tool keeps that conversation out of the core fixtures. It is in
`fixtures/edge/tool-call-last.yaml` and runs only when asked for.

## 2. How it was measured

**Prompts (bugs 2, 3, 4).** Ollama has an undocumented request field,
`_debug_render_only`, that returns the prompt instead of generating. The same
conversations were rendered by the reference (the template in
`Qwen/Qwen3.5-4B`, transformers 5.25.0), by llama.cpp 1.1.0 and by each Ollama
release. The prompts are saved in `docs/evidence/ollama-14493/`.

**Old releases.** The official `ollama-darwin.tgz` of each release, checksum
compared with the one GitHub publishes, run on its own port with its own model
folder. These releases cannot load today's Qwen 3.5 files, and Ollama's
registry now refuses to serve the model to them. The renderer is chosen by the
model's configuration (`renderer: qwen3.5`), not by its weights, so the old
servers got a stand-in: a 115 KB random-weight model (`uv run --no-project --with gguf --with numpy python tools/tiny_gguf.py out.gguf`)
created with `RENDERER qwen3.5` and `PARSER qwen3.5`. It can render prompts and
nothing else.

**Model size.** The issue is about the 27B model; these runs use the 4B. The
registry configuration of `qwen3.5:27b`, `qwen3.5:27b-q4_K_M` and `qwen3.5:4b`
names the same renderer and parser (`qwen3.5`), read on 2026-12-02.

**Penalties (bug 1).** `tools/penalties.py`: one prompt that makes the model
repeat a word, `temperature: 0`, `seed: 0`, the model unloaded before every
request, three rounds per setting. The model sets a default `presence_penalty`
of 1.5 (`ollama show`), so "none" sends explicit zeros. On 0.40.19:

| Setting | mlx runner (`qwen3.5:4b`, nvfp4) | GGUF, runner `llamacpp` (same base model, Q4_K_M) |
|---|---|---|
| none | 200 repeats, hits the token limit | server aborts: "token repeat limit reached" |
| model defaults | same output as none | same abort |
| `repeat_penalty: 2.0` | different output, 4 repeats | different output, 2 repeats |
| `frequency_penalty: 2.0` | different output, stops after 6 repeats | different output, 5 repeats |
| `presence_penalty: 2.0` | same output as none | same abort |
| `presence_penalty: 100` | different output | different output |

All three rounds agreed for every setting; the rows are in
`docs/evidence/ollama-14493/penalties-*.json`. So penalties are applied on both
runners. A presence penalty of 1.5 or 2.0 was too small to change this prompt;
that is not the same as being ignored.

## 3. Limits

- The stand-in model shows what the `qwen3.5` renderer of each old release writes. It does not show that the registry served that renderer name in February 2026; that part rests on the issue's own text.
- Bug 1 is a claim about Ollama's own Go runner. Its 0.17.4 source (`sample/samplers.go`) has a sampler that takes no penalty parameter, which supports the claim for that release. The `runner/` and `sample/` directories are not in the 0.40.19 source tree, and the issue itself says the llama.cpp runner applied penalties. So "not reproduced" here means: the two runners 0.40.19 offers apply penalties. It does not mean the claim was wrong.
- Bug 1 could not be tested on the old releases: nothing that generates text loads there.
- The GGUF test used a GGUF converted by llama.cpp's tools and imported with `ollama create`; `ollama ps` reported its runner as `llamacpp`. The model Ollama's registry serves today was not downloaded.
- Which release fixed bugs 2 and 3 was found by testing 0.17.5, 0.17.6 and 0.17.7, chosen from a comment in the issue. Releases between 0.17.7 and 0.40.19 were not tested.
- One model family, one machine.

## 4. The diff explainer

Until this week a prompt difference was reported as the first differing
character. Now `explain.py` says what differs. Each line is a fact about the
two strings; it does not decide pass or fail.

- `double BOS at position 0`
- `generation prompt missing: the reference ends with ...`
- `</think> appears 1 times in the reference and 0 in the server's prompt` (for every special token of the model)
- `the content of message 3 (tool) is in the reference prompt but not, as written, in the server's`
- `the server writes "<" as \u003c`
- `whitespace differs; first on line 45: ...`
- `text is in a different place`, for example a reordered JSON key
- `the reference ends with the generation prompt ..., the server's prompt ends with ...`, when the server opened the turn and wrote more after it
- otherwise: the line number and both texts

Differences close together are reported as one, so a rewritten sentence is
one line and not one line per word.

What it is not: it does not know JSON or the template's structure. It compares
text. On a prompt that was rewritten from top to bottom (0.17.4's tool section)
the lines are correct but long. A line longer than a few thousand characters, or a prompt where more than about 500 lines differ, is compared more coarsely so that one comparison stays under about a second.

## 5. Other changes

- `Reference.prompt` no longer treats a final assistant tool call as a prefill. Before, such a fixture could not be rendered at all.
- A fixture may set `modes: []`: prompt parity only, no chat request.
- `parity check --prompt-only` sends no chat request. With it, the prompt findings reproduce without generating a token.
- When a render route refuses a conversation, the report quotes the server's answer.
- New core fixture `tool-history-reasoning` (bug 3 as a regression test). llama.cpp passes it; Ollama 0.40.19 differs only in JSON key order with thinking on and fails with thinking off.
- A fixture set where every fixture is prompt-only now stops with an error unless `--reference` is given, instead of printing an empty report.

## 6. Already known upstream

Searched in Ollama's tracker on 2026-12-03:

- The week-3 finding that Ollama's MLX runner gives different output for the same request depending on what ran before is known: issue 16860, closed 2026-06-26. A maintainer explains it by prompt caching changing the batch size. It still happens on 0.40.19.
- Ignored `tool_choice` (the `tool-named` failure since week 1) is known: issue 17921, open.
- The week-2 finding that tool descriptions reach the prompt with `<`, `>`, `&` written as `\u003c`, `\u003e`, `\u0026` was not found as a report for the `qwen3.5` renderer. Issue 19877 (open) reports the same escaping on the output side of another renderer.

## 7. Review

One round of independent review, each finding reproduced by a second reviewer
before I acted on it: 20 confirmed, none rejected. Six were in the explainer
(the largest: it took minutes on prompts with many tools, and three of its
sentences could be false), six in the other code and the tests, eight in this
document. All are fixed. Sections 1 to 3 above are the corrected text.

After the review the new code was broken on purpose in 41 ways, one at a
time. The tests noticed 37; four needed a new test, and with those all 41 are
noticed. One of the 41 (removing the explainer's speed bound) is noticed by
the suite not finishing in 150 seconds.
