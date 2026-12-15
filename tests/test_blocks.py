"""Offline check of block / network handling (no sign-in needed): python tests/test_blocks.py"""
import json, sys, pathlib, tempfile, threading, urllib.request
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")
import gemproxy as g
from http.server import ThreadingHTTPServer

g.HERE = pathlib.Path(tempfile.mkdtemp())
g.CONFIG = g.HERE / "config.json"
g.discard = lambda name: None
g.time.sleep = lambda s: None  # no real backoff in tests
calls = []


def fake(behaviour):
    def assist(prompt, model=None, files=(), **kw):
        if kw.get("out") is not None:
            kw["out"]["session"] = "S"
        calls.append(model)
        return behaviour(prompt)
    g.assist = assist


# 1. Wi-Fi blip: a few network errors, then success. Not reported as a block.
n = iter(range(100))
def blip(p):
    if next(n) < 3:
        raise OSError("getaddrinfo failed")
    return ["ok"]
fake(blip)
assert g.complete("p", "gemini-4-carbon") == "ok"

# 2. Long outage: a network error, never "blocked by policy".
def down(p):
    raise OSError("getaddrinfo failed")
fake(down)
try:
    g.complete("p", "gemini-4-carbon")
    raise AssertionError("should fail")
except g.Blocked:
    raise AssertionError("a network outage was reported as a policy block")
except RuntimeError as e:
    assert "network" in str(e), e

# 3. Always blocked: Blocked is raised (the HTTP layer turns it into a note, not an error).
fake(lambda p: [g.BLOCKED])
try:
    g.complete("p", "gemini-4-carbon")
    raise AssertionError("should raise Blocked")
except g.Blocked:
    pass

# 4. Through HTTP: blocked until the newest tool output is withheld -> 200 with a normal reply.
fake(lambda p: ["```call read_file\n{\"Path\": \"C:/b.txt\"}\n```"] if g.WITHHELD in p else [g.BLOCKED])
srv = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/v1beta/models/gemini-4-carbon:generateContent"
body = {"contents": [{"role": "user", "parts": [{"text": "read a.txt"}]},
                     {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "C:/a.txt"}}}]},
                     {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "BAD"}}}]}]}
post = lambda b: json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(b).encode(), {"content-type": "application/json"})))
out = post(body)
assert out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file", out

# 5. Blocked even with output withheld (or nothing to withhold): still 200, with an explanation.
fake(lambda p: [g.BLOCKED])
before = g.STATE["gave_up"]
for b in (body, {"contents": body["contents"][:1]}):
    out = post(b)
    t = out["candidates"][0]["content"]["parts"][0]["text"]; assert g.GAVE_UP in t or t == g.GAVE_UP_TEXT, out
# ...and /health counts it so the tray can offer a report (model + saved prompt path).
assert g.STATE["gave_up"] == before + 2 and g.STATE["gave_up_model"] == "gemini-4-carbon", g.STATE
assert g.STATE["gave_up_file"] and g.STATE["gave_up_file"].endswith(".txt"), g.STATE

# 6. v0.8.0-beta: recoverable block does NOT clobber STATE["gave_up_file"]
pinned_gave_up = g.STATE["gave_up_file"]
fake(lambda p: ["recovered"] if g.WITHHELD in p else [g.BLOCKED])
out_rec = post(body)
assert out_rec["candidates"][0]["content"]["parts"][0]["text"] == "recovered"
assert g.STATE["gave_up_file"] == pinned_gave_up, (g.STATE["gave_up_file"], pinned_gave_up)

# 7. v0.8.0-beta: blocked >SAFE_SIZE compaction with poisoned tool output runs doctor() before 340K truncation
seen_comp_lens = []
def _comp_doctor_assist(p):
    seen_comp_lens.append(len(p))
    if "POISON_BLOB" in p:
        return [g.BLOCKED]
    return ["## Continuation Summary\n" + ("Preserved unshrunk context cleanly. " * 15)]
fake(_comp_doctor_assist)
comp_body = {"contents": [
    {"role": "user", "parts": [{"text": "start"}]},
    {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "C:/clean.txt"}}}]},
    {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "CLEAN_DATA " * 36_000}}}]},
    {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "C:/poison.txt"}}}]},
    {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "POISON_BLOB"}}}]},
    {"role": "model", "parts": [{"text": "ok"}]},
    {"role": "user", "parts": [{"text": g.COMPACT_ASK}]},
]}
out_cd = post(comp_body)
assert "Preserved unshrunk context cleanly." in out_cd["candidates"][0]["content"]["parts"][0]["text"]
assert seen_comp_lens[-1] > g.SAFE_SIZE, seen_comp_lens
# 8. D3 & D4: save_blocked keep=20 preserves STATE['gave_up_file'] on disk; resultless >SAFE_SIZE Carbon compaction skips dead retries
assert pathlib.Path(pinned_gave_up).exists(), pinned_gave_up
for _i in range(25):
    fake(lambda p: ["recovered"] if g.WITHHELD in p else [g.BLOCKED])
    post(body)
assert pathlib.Path(pinned_gave_up).exists() and g.STATE["gave_up_file"] == pinned_gave_up

no_res_calls = [0]
def _no_res_block(p):
    no_res_calls[0] += 1
    return [g.BLOCKED]
fake(_no_res_block)
no_res_comp = {"contents": [
    {"role": "user", "parts": [{"text": "huge text " * 42_000}]},
    {"role": "model", "parts": [{"text": "reply"}]},
    {"role": "user", "parts": [{"text": g.COMPACT_ASK}]},
]}
try:
    post(no_res_comp)
except urllib.error.HTTPError as _he:
    assert _he.code == 502
assert no_res_calls[0] == 3, f"expected 3 upstream calls without dead shrink retries, got {no_res_calls[0]}"
print("blocks OK")
