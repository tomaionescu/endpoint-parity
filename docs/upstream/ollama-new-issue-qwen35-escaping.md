# Draft: new issue for ollama/ollama

Not posted. Toma posts it himself if he wants to. Before posting: search the
tracker once more for `<` and `qwen3.5`, and rerun the curl command on the
newest release.

---

**Title:** qwen3.5 renderer: `<`, `>`, `&` in tool definitions and in object/list arguments of past tool calls reach the model as `\u003c`, `\u003e`, `\u0026`

### What is the issue?

The `qwen3.5` renderer writes tool definitions, and object and list arguments
of past tool calls, with Go's `json.Marshal`, which escapes `<`, `>` and `&`.
The model's chat template (`Qwen/Qwen3.5-4B`) as rendered by transformers
(`apply_chat_template`, whose `tojson` is `json.dumps`) and by llama.cpp writes
them as they are. So the prompt differs from what those two renderers build.
Object and list arguments of a past tool call are also written without spaces,
and the keys of nested objects are sorted alphabetically. A string argument is
written as it is.

This is the prompt side. #19877 reports the same escaping on the output side of
another parser. #18237 (closed) tried to remove the escaping in `api/types.go`
and was closed because the ordered-map library calls `json.Marshal` on values.

I did not measure a wrong answer because of this: in the two cases I tried, the
model's answer was the same with both prompts (its reasoning text differed). I
am reporting the prompt difference, not a failure.

### Reproduce

No generation needed; `_debug_render_only` returns the prompt.

```bash
cat > req.json <<'EOF'
{"model": "qwen3.5:4b", "_debug_render_only": true,
 "messages": [
  {"role": "user", "content": "Is 3 < 5?"},
  {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
    "function": {"name": "compare", "arguments": "{\"expr\": {\"left\": 3, \"op\": \"<\", \"right\": 5}}"}}]},
  {"role": "tool", "tool_call_id": "c1", "content": "true"}],
 "tools": [{"type": "function", "function": {"name": "compare",
   "description": "Evaluate a comparison such as a < b, a > b or a && b.",
   "parameters": {"type": "object", "properties": {"expr": {"type": "object"}}, "required": ["expr"]}}}]}
EOF
curl -s http://localhost:11434/v1/chat/completions -d @req.json | python3 -c 'import json,sys; print(json.load(sys.stdin)["_debug_info"]["rendered_template"])'
```

Ollama 0.40.19 writes:

```
"description": "Evaluate a comparison such as a \u003c b, a \u003e b or a \u0026\u0026 b."
...
{"left":3,"op":"\u003c","right":5}
```

The chat template (transformers 5.25.0, `apply_chat_template`) and llama.cpp
1.1.0 (`/apply-template`) both write:

```
"description": "Evaluate a comparison such as a < b, a > b or a && b."
...
{"left": 3, "op": "<", "right": 5}
```

For this conversation the template's prompt is 344 tokens and Ollama's is 364.

### Cause

On `main` at a80c70c30ca724414fbaa6e00bac66b83e9dba6f:

- `marshalWithSpaces` (`model/renderers/json.go`, line 16) calls `json.Marshal`. It adds the spaces back but keeps the escaping. `qwen35.go` line 238 uses it for tool definitions.
- `formatToolCallArgument` (`model/renderers/qwen3coder.go`, line 235) calls `json.Marshal` for maps and slices. `qwen35.go` line 326 uses it for past tool-call arguments.

I do not have a fix. An encoder with `SetEscapeHTML(false)` in these two
functions would not be enough: nested property values go through
`ToolPropertiesMap.MarshalJSON`, which escapes before the outer encoder sees
them (the reason #18237 was closed), and nested argument objects are Go maps,
so their key order is already lost. `PythonJSON` in `model/renderers/json.go`
writes `json.dumps`-style text and may be the place to start. Other renderers
call the same helpers; I have not checked their templates.

### Relevant log output

None.

### OS / GPU / CPU

macOS, Apple M5 Pro.

### Ollama version

0.40.19 (also read on `main` at a80c70c30, 2026-12-02).
