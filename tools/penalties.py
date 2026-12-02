"""Do sampling penalties change the output? Each request runs on a freshly loaded model.

    uv run python tools/penalties.py http://127.0.0.1:11434 qwen3.5:4b out.json

A model can set its own default penalties (ollama show), so "none" sends explicit zeros.
"""
import hashlib, json, sys, time, httpx
base, model, out = sys.argv[1:4]
PROMPT = "Write the word hello exactly 80 times, separated by single spaces. Output nothing else."
NONE = {"repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0}
CONDS = [("none", NONE), ("model defaults", {}), ("repeat_penalty=2.0", {**NONE, "repeat_penalty": 2.0}),
         ("presence_penalty=2.0", {**NONE, "presence_penalty": 2.0}), ("presence_penalty=100", {**NONE, "presence_penalty": 100.0}),
         ("frequency_penalty=2.0", {**NONE, "frequency_penalty": 2.0}), ("temperature=1.5 (control)", {**NONE, "temperature": 1.5})]
def unload():
    httpx.post(base + "/api/generate", json={"model": model, "keep_alive": 0}, timeout=60)
    for _ in range(40):
        if not any(m["name"].startswith(model) for m in httpx.get(base + "/api/ps", timeout=10).json().get("models", [])): return
        time.sleep(0.5)
    raise SystemExit("model did not unload")
rows = []
for rnd in range(3):
    for name, opts in CONDS:
        unload()
        r = httpx.post(base + "/api/chat", timeout=600, json={"model": model, "stream": False, "think": False,
            "messages": [{"role": "user", "content": PROMPT}], "options": {"temperature": 0, "seed": 0, "num_predict": 200, **opts}}).json()
        if "message" not in r:  # the server's refusal is a result too
            rows.append({"round": rnd, "cond": name, "error": r})
            print(rnd, f"{name:28}", "ERROR", r, flush=True)
            continue
        text = r["message"]["content"]
        rows.append({"round": rnd, "cond": name, "sha": hashlib.sha256(text.encode()).hexdigest()[:8], "tokens": r.get("eval_count"),
                     "hellos": text.lower().count("hello"), "done": r.get("done_reason"), "text": text})
        print(rnd, f"{name:28}", rows[-1]["sha"], rows[-1]["tokens"], rows[-1]["hellos"], rows[-1]["done"], repr(text[:50]), flush=True)
json.dump(rows, open(out, "w"), indent=1, ensure_ascii=False)
