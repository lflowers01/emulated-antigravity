"""Doctor: an older tool output that trips the content filter is found, withheld, and remembered. Offline: a fake
Gemini blocks any prompt that still contains a poison string."""
import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gemproxy as g

calls = []


def fake_assist(prompt, model=None, files=(), **kw):
    if kw.get("out") is not None:
        kw["out"]["session"] = "S"
    calls.append(prompt)
    yield g.BLOCKED if any(p in prompt for p in POISON) else "fine reply"


g.assist = fake_assist
g.log = lambda *a: None
g.save_blocked = lambda *a, **k: "x"
g.BAD_FILE = Path(tempfile.mkdtemp()) / "bad.json"


def body(outputs, user="please continue"):
    contents = [{"role": "user", "parts": [{"text": user}]}]
    for i, o in enumerate(outputs):
        contents.append({"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"n": i}}}]})
        contents.append({"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": o}}}]})
    return {"contents": contents}


def reset(poison):
    global POISON
    POISON = poison
    g.BAD.clear()
    calls.clear()


# one bad output among 40: found in ~log2(40) probes, answer has only it withheld, and it's remembered
reset(["POISON-A"])
b = body([f"file {i}" for i in range(40)][:13] + ["has POISON-A in it"] + [f"file {i}" for i in range(26)])
assert g.doctor(b, "m") == "fine reply"
assert len(g.BAD) == 1 and len(calls) <= 13, (len(g.BAD), len(calls))
assert "file 0" in calls[-1] and "POISON-A" not in calls[-1]
print("single bad output found in", len(calls), "requests OK")

# the next step in that thread: strip_bad removes it before sending, no doctor needed
b2 = body([f"file {i}" for i in range(13)] + ["has POISON-A in it"] + [f"file {i}" for i in range(27)])
assert "POISON-A" not in g.build_prompt(g.strip_bad(b2))[0]
assert "file 26" in g.build_prompt(g.strip_bad(b2))[0]
print("remembered output withheld on later steps OK")

# remembered across a restart (reloaded from disk)
import json
assert set(json.loads(g.BAD_FILE.read_text())) == g.BAD
print("persisted OK")

# two bad outputs: both found
reset(["POISON-A", "POISON-B"])
b = body(["x"] * 5 + ["POISON-A"] + ["y"] * 20 + ["POISON-B"] + ["z"] * 5)
assert g.doctor(b, "m") == "fine reply" and len(g.BAD) == 2
print("two bad outputs found OK")

# the real COM114 case: outputs 2 and 3 each trip it; round 2 narrows the half round 1 set aside
reset(["POISON-A", "POISON-B"])
b = body(["x", "y", "POISON-A", "POISON-B"] + ["z"] * 155)
assert g.doctor(b, "m") == "fine reply" and len(g.BAD) == 2 and len(calls) <= 16, len(calls)
print("adjacent pair found in", len(calls), "calls OK")

# trigger in the user's own text: doctor gives up (returns None) after one probe
reset(["POISON-U"])
b = body(["a", "b", "c"], user="POISON-U please")
assert g.doctor(b, "m") == g.GAVE_UP_TEXT and len(calls) == 1 and not g.BAD
print("trigger in conversation text: says so, after one probe OK")

# probes never count a fallback-model answer as a pass
reset(["POISON-A"])
try:
    g.complete("POISON-A", "gemini-4-carbon", tries=1, fallback=False)
    raise AssertionError("should have raised Blocked")
except g.Blocked:
    pass
print("probe without fallback OK")

# the same bad output read twice: one search covers both copies
reset(["POISON-A"])
assert g.doctor(body(["a", "POISON-A", "b", "POISON-A", "c"]), "m") == "fine reply" and len(g.BAD) == 1
assert len(calls) <= 6, len(calls)
print("re-read copies withheld together OK")

# a probe stops reading once it's clearly an answer (doesn't wait out a long reply), and its chat is closed
import time
closed = []
def slow_assist(prompt, model=None, files=(), **kw):
    try:
        for _ in range(100):
            time.sleep(0.05)
            yield "word "
    finally:
        closed.append(1)
g.assist, g.PROBE_PASS = slow_assist, 0.2
t = time.time()
assert g.probe("anything", "m") is True and time.time() - t < 1 and closed
g.assist, g.PROBE_PASS = fake_assist, 45
print("probe cut short and closed OK")

# nothing is remembered unless a full answer with it withheld actually passed
reset(["POISON-A"])
real_complete = g.complete
def always_blocked(*a, **k):
    raise g.Blocked("x")
g.complete = always_blocked
assert g.doctor(body(["a", "POISON-A", "b"]), "m") is None and not g.BAD
g.complete = real_complete
print("unconfirmed finding not saved OK")

# network trouble mid-search: falls back (None), no exception escapes
reset(["POISON-A"])
def net_down(*a, **k):
    raise OSError("connection reset")
    yield
g.assist = net_down
assert g.doctor(body(["a", "POISON-A"]), "m") is None
g.assist = fake_assist
print("network error falls back OK")

# end to end through the HTTP handler: an old bad output blocks every retry and the newest-output fallback;
# the doctor recovers the step, and the next step goes straight through with it withheld
import threading, urllib.request
from http.server import ThreadingHTTPServer
g.HERE = Path(tempfile.mkdtemp())
g.CONFIG = g.HERE / "config.json"
g.discard = lambda name: None
g.time.sleep = lambda s: None
reset(["POISON-A"])
srv = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/v1beta/models/gemini-4-carbon:generateContent"
post = lambda b: json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(b).encode(),
                                                                        {"content-type": "application/json"})))
gave = g.STATE["gave_up"]
out = post(body(["a", "POISON-A"] + [f"f{i}" for i in range(10)]))
assert out["candidates"][0]["content"]["parts"][0]["text"] == "fine reply", out
assert len(g.BAD) == 1 and g.STATE["gave_up"] == gave
calls.clear()
out = post(body(["a", "POISON-A"] + [f"f{i}" for i in range(11)]))  # next step
assert out["candidates"][0]["content"]["parts"][0]["text"] == "fine reply" and len(calls) == 1, len(calls)
print("end to end: recovered, then next step in 1 request OK")

# trigger in the user's text, end to end: the thread gets the explanation, counted as a give-up
reset(["POISON-U"])
out = post(body(["a", "b"], user="POISON-U please"))
assert out["candidates"][0]["content"]["parts"][0]["text"] == g.GAVE_UP_TEXT and g.STATE["gave_up"] == gave + 1
print("end to end: text trigger explained OK")
srv.shutdown()
