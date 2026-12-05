# Ollama's Qwen 3.5 prompt, compared with the model's own template

Status: draft. It is in this repository only and was not posted anywhere else. Measured on 2026-12-02 and 2026-12-03 on Ollama
0.40.19, one MacBook Pro (Apple M5 Pro, 48 GB). Ollama's `main` branch at
commit `a80c70c30` (2026-12-02) was read, not run; the code in question is the
same there.

## Summary

Ollama does not run a model's chat template for Qwen 3.5. It builds the prompt
with its own Go code (the `qwen3.5` renderer). I compared the prompt that code
builds with the prompt the template in `Qwen/Qwen3.5-4B` builds, for the same
conversation. No text is generated in this comparison, so the model cannot be
the cause of a difference.

Three differences have no open issue that I could find. A maintainer's pull
request for the first one was closed (section 3):

1. `<`, `>` and `&` in a tool definition are rendered as `\u003c`, `\u003e`
   and `\u0026`.
2. The arguments of a past tool call, when a value is an object or a list, are
   written without spaces and with the same escaping.
3. In such an argument the keys of nested objects are sorted alphabetically;
   the template keeps the order the client sent.

llama.cpp 1.1.0 builds the same prompt as the template, character for character.

What this does not show: that the model answers worse. In the two cases I tried
the answer was the same (section 4).

## 1. Reproduce it without this tool

Needs Ollama with `qwen3.5:4b` pulled. `_debug_render_only` is an undocumented
request field that returns the prompt and generates nothing.

```bash
curl -s http://localhost:11434/v1/chat/completions -d @docs/evidence/ollama-escaping/request.json | python3 -c 'import json,sys; print(json.load(sys.stdin)["_debug_info"]["rendered_template"])'
```

The request ([request.json](evidence/ollama-escaping/request.json)) is a
three-message conversation: the user asks "Is 3 < 5?", the assistant calls a
tool `compare` with `{"expr": {"left": 3, "op": "<", "right": 5}}`, the tool
answers `true`. The tool's description is "Evaluate a comparison such as
a < b, a > b or a && b."

| | Tool description in the prompt | Past call's argument in the prompt | Tokens |
|---|---|---|---|
| Template (transformers 5.25.0) | `a < b, a > b or a && b.` | `{"left": 3, "op": "<", "right": 5}` | 344 |
| llama.cpp 1.1.0 | same as the template | same as the template | 344 |
| Ollama 0.40.19 | `a \u003c b, a \u003e b or a \u0026\u0026 b.` | `{"left":3,"op":"\u003c","right":5}` | 364 |

The three prompts are saved in [prompts.json](evidence/ollama-escaping/prompts.json).
Ollama also writes `required` before `properties` in the tool definition; a
reordered JSON key is reported by this tool as a warning, not a failure.

## 2. Reproduce it with this tool

```bash
uv sync --extra reference
uv run parity check --base-url http://localhost:11434/v1 --model qwen3.5:4b --reference path/to/Qwen3.5-4B --prompt-only
```

`path/to/Qwen3.5-4B` holds the tokenizer files and chat template from
`Qwen/Qwen3.5-4B` (no weights). The fixtures `tool-description-html-chars`
and `tool-history-nested-args` fail with these lines:

- `the server writes "&" as \u0026, "<" as \u003c, ">" as \u003e`
- `whitespace differs; first on line 45: reference has ' "celsius", "wind": ', server has '"celsius","wind":'`

## 3. Cause

Go's `json.Marshal` escapes `<`, `>` and `&` unless told not to, writes no
space after `:` and `,`, and sorts the keys of a map. Python's `json.dumps`,
which transformers uses for the template's `tojson` filter, does none of that.
(Stock Jinja's own `tojson` would escape the three characters too; transformers
replaces it, and llama.cpp's output equals transformers'.)

- Tool definitions: `marshalWithSpaces` in `model/renderers/json.go` adds the spaces back but calls `json.Marshal`, so the escaping stays.
- Past tool-call arguments: `formatToolCallArgument` in `model/renderers/qwen3coder.go` calls `json.Marshal` for objects and lists: no spaces, and escaped.

Both functions are unchanged on `main` at `a80c70c30`. The fix is not one line.
A maintainer tried to remove the same escaping in `api/types.go` (pull request
[18237](https://github.com/ollama/ollama/pull/18237), opened and closed on
2026-09-04) and closed it with the reason that the ordered-map library Ollama
uses calls `json.Marshal` on values, so order and no escaping cannot both be
kept there. `model/renderers/json.go` has a `PythonJSON` function that writes
`json.dumps`-style text; whether it can serve these two places I have not tried.

Key order: an object argument is decoded into a Go map, so its keys come out
sorted. Sent as `{"right": 5, "op": "<", "left": 3}`, it is rendered as
`{"left":3,"op":"\u003c","right":5}`
([key-order.json](evidence/ollama-escaping/key-order.json)). A string argument
is written as it is, without escaping.

## 4. Does it change the answer?

Measured in two cases only. Each prompt was given to the same model file
(Q4_K_M) through llama.cpp's raw completion route, `temperature: 0`, three
runs each; the three runs agreed every time.

| Case | Template's prompt | Ollama's prompt |
|---|---|---|
| First turn (the model must call the tool) | calls `compare` with `3 < 5` | the same call |
| After the tool result (conversation above) | "Yes, 3 < 5 is true." | the same answer; the reasoning text before it is worded differently |

So: the prompt differs, the model's reasoning text differs, and the answer did
not differ in these two cases. Two cases cannot show there is never an effect.
Outputs: [first-turn.json](evidence/ollama-escaping/first-turn.json),
[llamacpp-completions.json](evidence/ollama-escaping/llamacpp-completions.json).

## 5. Ollama issue 14493, retested

[Issue 14493](https://github.com/ollama/ollama/issues/14493) reported four
bugs against 0.17.4 and is still open. Tested on 0.17.4, 0.17.5, 0.17.6,
0.17.7, 0.30.7 and 0.40.19 ([details](week4-findings.md) for all but 0.30.7;
0.30.7 is in [WATCH.md](../WATCH.md) and in
[the edge run](evidence/ollama-14493/parity-ollama-0.30.7-edge.json)):

- Wrong tool-call layout, and reasoning not closed before a past call: present in 0.17.4 and 0.17.5, fixed from 0.17.6 on (thinking on).
- No new assistant turn after a tool call: still present, but only when the tool call is the last message of the request. With a tool result after it, every release tested opens the turn. llama.cpp refuses that request with HTTP 400.
- Penalties ignored: not reproduced on 0.40.19, but the runner the issue blames is not in that release, so the original claim is not tested.

## 6. Limits

- One model family (Qwen 3.5), the 4B size, one machine.
- Old releases were tested with a stand-in model that can only render prompts.
- The tracker search for existing reports was done on 2026-12-03 with GitHub's search; a report worded differently could have been missed. The closest found are the closed pull request 18237 (section 3) and issue 19877, the same escaping on the output side of another renderer.
- `_debug_render_only` is undocumented and can disappear.
- Every prompt and output above is saved under `docs/evidence/`. The token counts 344 and 364 are not saved; they are the length of each saved prompt under the model's tokenizer.
