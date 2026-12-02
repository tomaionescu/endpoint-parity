# Week 2 findings: prompt parity

Measured on 2026-12-02 on a MacBook Pro (Apple M5 Pro, 48 GB).

- Model: Qwen 3.5 4B.
- Reference: tokenizer files and `chat_template.jinja` from `Qwen/Qwen3.5-4B` on Hugging Face, rendered with transformers 5.25.0 `apply_chat_template`.
- Servers: llama.cpp 1.1.0 (Homebrew) with `ggml-org/Qwen3.5-4B-GGUF`, file `Qwen3.5-4B-Q4_K_M.gguf`; Ollama 0.40.19 with `qwen3.5:4b`.
- Input: the 12 core fixtures. Two of them (`tool-description-html-chars`, `tool-history-nested-args`) were added during the week because of sections 3 and 4.

To repeat: `parity check --base-url <url> --model <name> --reference <tokenizer dir>`.

## 1. llama.cpp builds exactly the reference prompt

All 12 fixtures, with thinking on and with `enable_thinking: false`: the prompt text from `POST /apply-template` is identical to the
reference, and the token ids from `POST /tokenize` are identical to the reference
tokenizer's. The template that `GET /props` reports is the same text as the
reference `chat_template.jinja`.

This is the known-good pair the plan asked for: zero differences.

## 2. Ollama reorders the keys of tool definitions

On the 8 original fixtures that offer tools, Ollama's prompt has the same length as the
reference but a different order of JSON keys inside the tool definitions:

- reference: `{"type": "object", "properties": {...}, "required": ["city"]}` (the order the client sent)
- Ollama: `{"type": "object", "required": ["city"], "properties": {...}}`
- nested properties are also reordered (`email` before `name`, where the client sent `name` first)

After sorting the keys on both sides the prompts are identical, so nothing else
differs. The two fixtures without tools match exactly.

What this means and does not mean:

- The model receives tool definitions in an order its reference template would not produce for the same request.
- The JSON is equivalent. I have no measurement showing this changes model behaviour, so the tool reports it as `warn`, not `fail`.
- I have not read Ollama's source to find the cause.

The prompt comes from an undocumented field: `"_debug_render_only": true` on
`/v1/chat/completions` returns `_debug_info.rendered_template` without
generating. The plan assumed Ollama had no render route. It has this one, but an
undocumented debug field can disappear in any release.

## 3. Ollama escapes `<`, `>` and `&` in tool descriptions

Fixture `tool-description-html-chars` has a tool description containing
`Returns <= 10 results & never more`. Ollama's prompt contains
`Returns \u003c= 10 results \u0026 never more`: six characters where the client
wrote one. The reference template writes the characters as they are.

This is not a reordering, so the tool reports `fail`. The escaping matches the
default of Go's JSON encoder; I have not read Ollama's source to confirm that is
the cause. I have no measurement of the effect on model behaviour.

## 4. Ollama writes past tool-call arguments without spaces

Fixture `tool-history-nested-args` has an earlier assistant tool call with a
nested argument. In the prompt:

- reference: `{"unit": "celsius", "wind": true}`
- Ollama: `{"unit":"celsius","wind":true}`

The reference tokenizer counts 408 tokens for the reference prompt and 406 for
Ollama's. Reported as `fail`.

## 5. With thinking off, Ollama drops the empty think block of past turns

With `enable_thinking: false` on the reference and `reasoning_effort: "none"` on
Ollama, the reference template still writes an empty `<think>\n\n</think>` block
before a past assistant tool call. Ollama's prompt does not have it (362 against
358 tokens on `tool-result-string`). The same two fixtures, `tool-result-string`
and `tool-result-parts`, only warn with thinking on.

Caveat: `reasoning_effort: "none"` is my mapping of the template option onto
Ollama's API. If it means something other than `enable_thinking: false`, this
difference is mine, not Ollama's.

## 6. Does `usage.prompt_tokens` track the reference token count?

Partly. Measured on the 10 original fixtures. On Ollama, `prompt_tokens` against the reference tokenizer's count for the reference prompt:

| Fixture | Ollama | Reference | Prompt differs? |
|---|---|---|---|
| plain-chat | 24 | 24 | no |
| system-prompt | 35 | 35 | no |
| tool-auto | 309 | 309 | yes (key order) |
| tool-named | 359 | 360 | yes (key order) |
| tool-nested-args | 421 | 422 | yes (key order) |
| tool-parallel | 314 | 314 | yes (key order) |
| tool-required | 304 | 304 | yes (key order) |
| tool-result-parts | 360 | 360 | yes (key order) |
| tool-result-string | 360 | 360 | yes (key order) |
| tool-unicode-args | 317 | 317 | yes (key order) |

- When the prompts were identical, the counts were identical (2 of 2).
- When the counts differed, the prompts really differed (2 of 2).
- But 6 of the 8 real differences left the count unchanged.

So a different count is good evidence of a different prompt, and an equal count
proves nothing. It is a weak fallback for servers with no render route. It is
not built into the tool.

## 7. Does vLLM's render server run without model weights?

Yes, according to its source. Not run here.

- `vllm launch render` builds a tokenizer and renderer and sets `engine_client = None`
  (`vllm/entrypoints/launchers/render/app_state.py`, commit `429733c`). No engine, no weights.
- vLLM's own test `tests/entrypoints/scale_out/render/test_launch_render.py` writes only
  a config and tokenizer files, starts the render server and asserts it returns `token_ids`.
- `POST /v1/chat/completions/render` returns `token_ids`, not text. `POST /detokenize` turns them into text.
- The render path uses the same preprocessing code as the real chat path, including the
  conversion of string content into content parts.
- The fix for tool-message content (PR #39899, merged 2026-04-16) first shipped in v0.20.0.
  Versions 0.18.0 to 0.19.1 have the render server without the fix, so the GLM-5.1
  tool-result bug should be reproducible there from tokenizer files alone.

Limits: it needs PyTorch. vLLM's CPU install documentation calls macOS support
experimental and build-from-source only. A Linux runner is the realistic place to
try it. Nobody in the docs or code says they ran the render server on macOS.

## 8. Decision for the plan

The week-2 decision point was: "if vLLM's render route needs weights and the
token-count proxy is too loose, drop GLM and Kimi for good".

- The render route does not need weights. GLM-5.1 and Kimi stay possible, on a Linux runner, after the MVP.
- The token-count proxy is too loose to be a check on its own.
