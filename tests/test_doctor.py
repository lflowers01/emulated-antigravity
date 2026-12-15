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
assert len(g.BAD) == 1 and len(calls) <= 14, (len(g.BAD), len(calls))  # both halves probed at once: <= 2/level + 2
# the confirming answer withholds only the bad output (a parallel probe may log after it, so search)
assert any(all(f"file {i}" in c for i in range(26)) and "POISON-A" not in c for c in calls)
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
assert g.doctor(b, "m") == "fine reply" and len(g.BAD) == 2 and len(calls) <= 32, len(calls)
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
_r = g.doctor(body(["a", "POISON-A", "b", "POISON-A", "c"]), "m")
assert _r == "fine reply" and len(g.BAD) == 1, (_r, g.BAD, calls)
assert len(calls) <= 8, len(calls)  # 2 probes a step (the loser may start before it is stopped) + check + answer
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


# the client hung up (user pressed Stop): the doctor stops at its next probe instead of bisecting for nobody
reset(["POISON-A"])
try:
    g.doctor(body(["a"] * 20 + ["POISON-A"]), "m", gone=lambda: True)
    raise AssertionError("expected ClientGone")
except g.ClientGone:
    assert not calls and not g.BAD
# client_gone on real sockets: open connection = False, closed by the peer = True
import socket
a, b = socket.socketpair()
assert not g.client_gone(a)
b.close()
assert g.client_gone(a)
a.close()
print("doctor stops when the client leaves ok")


# wall time: both halves of a step run at once, so one bad output among 64 takes ~log2(64) probe-waits, not ~1.5x
import time as _t
_pause = lambda sec: threading.Event().wait(sec)  # time.sleep is stubbed out above
reset(["POISON-A"])
_fake = g.assist
def slow(prompt, model=None, files=(), **kw):
    _pause(0.2)
    yield from _fake(prompt, model, files, **kw)
g.assist = slow
b = body([f"f{i}" for i in range(50)] + ["POISON-A"] + [f"g{i}" for i in range(13)])
t0 = _t.time()
assert g.doctor(b, "m") == "fine reply"
took = _t.time() - t0
assert took < 0.2 * (6 + 2) + 0.5, took  # 6 levels + the all-withheld check + the confirming answer
g.assist = _fake
print(f"bisection runs halves in parallel: {took:.2f}s for 64 outputs OK")

# a probe that is clearly answering (300+ chars, no block) passes at once instead of waiting PROBE_PASS
def chatty(prompt, model=None, files=(), **kw):
    yield "x" * 120
    yield "y" * 200
    _pause(5)  # never reached: the probe stops reading
    yield "z"
g.assist = chatty
t0 = _t.time()
assert g.probe("p", "m") is True and _t.time() - t0 < 1
def blocked_late(prompt, model=None, files=(), **kw):
    yield "Sorry, this reply was "
    yield g.BLOCKED
g.assist = blocked_late
assert g.probe("p", "m") is False
g.assist = _fake
print("probe passes on a real answer without waiting OK")

# the doctor has a time budget: past it, the step answers with a note instead of searching on
reset(["POISON-A"])
g.DOCTOR_BUDGET = -1
assert g.doctor(body(["a"] * 8 + ["POISON-A"]), "m") is None and not g.BAD
g.DOCTOR_BUDGET = 480
print("doctor budget stops the search OK")

# one network reset during the search is retried, not the end of the search (live 12/14: three false
# "couldn't get past the filter" reports from a single Wi-Fi blip)
reset(["POISON-A"])
_fake2 = g.assist
hiccup = [1]
def blip(prompt, model=None, files=(), **kw):
    if hiccup:
        hiccup.pop()
        raise ConnectionResetError(10054, "forcibly closed")
    yield from _fake2(prompt, model, files, **kw)
g.assist = blip
info = {}
assert g.doctor(body(["a"] * 6 + ["POISON-A"] + ["b"] * 6), "m", info=info) == "fine reply" and not info
g.assist = _fake2
# a search that does get cut short says so, so the handler answers RECOVERY_CUT without a report prompt
def down(prompt, model=None, files=(), **kw):
    raise ConnectionResetError(10054, "forcibly closed")
    yield
g.assist = down
info = {}
assert g.doctor(body(["a", "POISON-A"]), "m", info=info) is None and "10054" in info["error"]
g.assist = _fake2
print("network blip mid-search retried; cut-short search reported OK")

# a background probe whose answer is no longer needed (the other half already passed) is stopped at its next frame,
# not left running (it held a pool slot and an upstream chat for up to STALL)
reset(["POISON-A"])
alive = [0]
def hang(prompt, model=None, files=(), **kw):
    if any(p in prompt for p in POISON):  # a block that never comes: only a stop ends it
        alive[0] += 1
        try:
            for _ in range(200):  # 10 s of thinking frames unless stopped
                _pause(0.05)
                kw["tick"]()
                yield ""
        finally:
            alive[0] -= 1
        return
    yield from _fake2(prompt, model, files, **kw)
g.assist = hang
t0 = _t.time()
assert g.doctor(body(["POISON-A"] + ["a"] * 7), "m") == "fine reply"
_pause(0.3)
assert alive[0] == 0 and _t.time() - t0 < 3, (alive, _t.time() - t0)
g.assist = _fake2
print("abandoned probes stop at once OK")

# the request's retry deadline ends the search as a deadline (DEADLINE_NOTE), not as a cut-short search
def late(prompt, model=None, files=(), **kw):
    raise g.RequestDeadline("over budget")
    yield
g.assist = late
try:
    g.doctor(body(["a", "POISON-A"]), "m", info={})
    raise AssertionError("deadline swallowed")
except g.RequestDeadline:
    pass
g.assist = _fake2
# the connector's own notes are never asked again, and rate limits / gateway errors from call() are transient
for n in g.NOTES:
    assert g.redo_note(n, body(["a"])) is None
assert g.TRANSIENT.search("widgetStreamAssist 429: quota") and g.TRANSIENT.search("widgetStreamAssist 504: x")
assert not g.TRANSIENT.search("widgetStreamAssist 400: bad request")
print("deadline re-raised, notes not redone, 429 transient OK")

# blocks come back in seconds and passes take PROBE_PASS: a step whose trigger is in the first half is decided by the
# fast "second half withheld still blocked" answer instead of waiting out the slow pass (live 12/14: 147 outputs took
# 6.4 min at ~45 s a level)
def fast_block_slow_pass(prompt, model=None, files=(), **kw):
    if any(p in prompt for p in POISON):
        yield g.BLOCKED
        return
    _pause(0.4)
    yield "fine reply"
for where in (0, 63):  # trigger always in the first half / always in the second half
    reset(["POISON-A"])
    g.assist = fast_block_slow_pass
    outs = [f"o{i}" for i in range(64)]
    outs[where] = "POISON-A"
    t0 = _t.time()
    assert g.doctor(body(outs), "m") == "fine reply"
    took = _t.time() - t0
    print(f"trigger at {where}: {took:.2f}s")
    # 6 levels. First half: each decided by a fast block (~0 s) -> start check + confirm only (~0.8 s).
    # Second half: "first half withheld" blocks at once too, so the same.
    assert took < 1.4, took  # either half: each step ends at the first (fast) block
# two triggers, one per half: both are found (the fast path keeps h2 out of the way, then narrows it next round)
reset(["POISON-A", "POISON-B"])
outs = [f"o{i}" for i in range(16)]
outs[2], outs[13] = "POISON-A", "POISON-B"
assert g.doctor(body(outs), "m") == "fine reply"
g.assist = _fake2
print("fast-block bisection OK")

# a probe that fails (server error) doesn't end the search when the other half answered
import concurrent.futures
def ok_fail(sub, stop=None):
    if sub == ["a"]:
        raise RuntimeError("widgetStreamAssist 503: unavailable")
    return False  # withholding "b" still blocks: something is in "a"
pool = concurrent.futures.ThreadPoolExecutor(4)
assert g.pick_half(pool, [], ok_fail, lambda: None, [], ["a"], ["b"]) == (["a"], ["b"])
try:
    g.pick_half(pool, [], lambda sub, stop=None: (_ for _ in ()).throw(RuntimeError("both down")), lambda: None, [], ["a"], ["b"])
    raise AssertionError("both failing must raise")
except RuntimeError as e:
    assert "both down" in str(e)
print("probe failure handled OK")

# V1-AUDIT-3: doctor() intermediate rounds use complete(..., tries=1, fallback=False) instead of burning 4 attempts
reset(["POISON-A", "POISON-B"])
complete_calls = []
_real_complete = g.complete
def _spy_complete(prompt, model, tries=3, files=(), out=None, fallback=True, **kw):
    complete_calls.append((tries, fallback))
    return _real_complete(prompt, model, tries=tries, files=files, out=out, fallback=fallback, **kw)
g.complete = _spy_complete
try:
    b_two = body(["x"] * 4 + ["POISON-A"] + ["y"] * 8 + ["POISON-B"] + ["z"] * 4)
    assert g.doctor(b_two, "gemini-4-argon") == "fine reply" and len(g.BAD) == 2
    assert complete_calls[0] == (1, False), complete_calls
finally:
    g.complete = _real_complete
print("doctor intermediate single-try confirmation OK")

