// Run the JavaScript clients against one stream and print one JSON line per client.
// usage: node client_check.mjs <baseURL>     (started by tools/client_check.py, from a folder with the packages installed)
import OpenAI from 'openai';
import { createOpenAI } from '@ai-sdk/openai';

const baseURL = process.argv[2];
const headers = { 'X-Parity-Fixture': 'tool-parallel' };
const said = (e) => `${e?.constructor?.name}: ${String(e?.message ?? e).slice(0, 160)}`;

async function node() {
  const client = new OpenAI({ apiKey: 'test', baseURL, maxRetries: 0, defaultHeaders: headers });
  const done = [];
  const stream = client.chat.completions.stream({ model: 'zoo', messages: [{ role: 'user', content: 'hi' }] });
  stream.on('tool_calls.function.arguments.done', (e) => done.push(e.arguments));
  try {
    const final = await stream.finalChatCompletion();
    return { calls: (final.choices[0].message.tool_calls ?? []).map((c) => [c.id, c.function.name, c.function.arguments]), done };
  } catch (e) {
    return { error: said(e), done };
  }
}

async function aiSdk() {
  const model = createOpenAI({ baseURL, apiKey: 'test', headers }).chat('zoo');
  const calls = [];
  const errors = [];
  try {
    const { stream } = await model.doStream({ prompt: [{ role: 'user', content: [{ type: 'text', text: 'hi' }] }] });
    const reader = stream.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value.type === 'tool-call') calls.push([value.toolCallId, value.toolName, value.input]);
      if (value.type === 'error') errors.push(said(value.error));
    }
    return { calls, errors };
  } catch (e) {
    return { error: said(e), calls, errors };
  }
}

console.log(JSON.stringify({ 'openai-node': await node(), '@ai-sdk/openai': await aiSdk() }));
