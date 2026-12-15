"""API-cost estimate and the usage T3 Code reads: cache = longest earlier prompt, range brackets the estimate."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gemproxy as g

m = "gemini-4-carbon"
turn = lambda i: {"role": "user" if i % 2 == 0 else "model", "parts": [{"text": f"turn {i} " + "y" * 400}]}
b1 = {"contents": [turn(0)], "systemInstruction": {"parts": [{"text": "sys"}]}}
b2 = {**b1, "contents": [turn(0), turn(1), turn(2)]}
keys = lambda b: g.prefix_keys(b, m, range(1, len(b["contents"]) + 1))

# first call: nothing cached
r1 = g.gemini_response("reply one", m, "p" * 40_000, keys=keys(b1))["usageMetadata"]
assert r1["cachedContentTokenCount"] == 0 and r1["promptTokenCount"] == 10_000
# second call extends the first: its whole 10k prompt is cached (expected value after the measured miss rate)
r2 = g.gemini_response("reply two", m, "p" * 60_000, keys=keys(b2))
u = r2["usageMetadata"]
assert u["cachedContentTokenCount"] == round(10_000 * (1 - g.CACHE_MISS)), u
assert u["thoughtsTokenCount"] == round(u["candidatesTokenCount"] * g.THINK)
assert u["totalTokenCount"] == u["promptTokenCount"] + u["candidatesTokenCount"]  # unchanged: compaction steering
assert len(r2["responseId"]) == 24 and r2["responseId"] != g.gemini_response("x", m, "p")["responseId"]
# an unrelated chat with the same length gets no cache
other = {**b1, "contents": [turn(5), turn(6), turn(7)]}
assert g.gemini_response("z", m, "q" * 60_000, keys=keys(other))["usageMetadata"]["cachedContentTokenCount"] == 0

# the estimate: price check for one known call, and the range brackets the middle
exp = (15_000 - 9_680) * 4 / 1e6 + 9_680 * .2 / 1e6 + 1000 * 1.54 * 20 / 1e6
assert abs(g.api_cost(m, 15_000, 10_000, 1000) - exp) < 1e-9
assert g.USAGE["est_low"] < g.USAGE["est_usd"] < g.USAGE["est_high"]
assert g.USAGE["est_input"] == 10_000 + 15_000 + 0 + 15_000
# a compaction summary is billed but reports no prompt (so agy doesn't compact again)
before = g.USAGE["est_usd"]
s = g.gemini_response("## summary " * 50, m, "p" * 80_000, summary=True)["usageMetadata"]
assert s["promptTokenCount"] == 0 and s["cachedContentTokenCount"] == 0 and g.USAGE["est_usd"] > before
print("usage estimate ok")


# a toolless side call (agy's titles) is never redone for not calling a tool
assert g.redo_note("I'll look at the files next.", {"contents": [{"role": "user", "parts": [{"text": "title this"}]}]}) is None
assert g.redo_note("I'll look at the files next.", {"tools": [{"functionDeclarations": [{"name": "read_file"}]}],
                   "contents": [{"role": "user", "parts": [{"text": "fix the bug"}]}]}) is not None
print("redo guard ok")


# rolling latency metrics: bounded deques, p50/avg math, main-step reuse %, and /health HTTP round-trip
import collections
import json
import threading
import time
import urllib.request

LAT_KEYS = ("proxy_ms_avg", "proxy_ms_p50", "ttft_ms_p50", "ttft_ms_avg", "web_extra_ms_p50", "reuse_pct")
g.reset_latency()
for dq in g.LATENCY.values():
    assert isinstance(dq, collections.deque) and dq.maxlen == 200
snap0 = g.latency_snapshot()
for k in LAT_KEYS:
    assert k in g.STATE and g.STATE[k] is None and snap0[k] is None

# step 1: first_thought beats later first_text; ttft < 1200 ms clamps extra_vs_api_ms at 0.0
g.record_step_latency(0.004, 0.006, started=100.0, first_thought=100.85, first_text=101.5, main_step=True, reused=False)
# step 2: fallback to first_text when first_thought is absent; 3000 ms ttft -> +1800 ms vs 1200 ms API baseline
g.record_step_latency(0.005, 0.009, started=200.0, first_thought=None, first_text=203.0, main_step=True, reused=True)
snap2 = g.latency_snapshot()
assert snap2 == {
    "proxy_ms_avg": 12.0,
    "proxy_ms_p50": 12.0,
    "ttft_ms_p50": 1925.0,
    "ttft_ms_avg": 1925.0,
    "web_extra_ms_p50": 900.0,
    "reuse_pct": 50.0,
}, snap2

# step 3: non-main step (title/summary) updates latency medians without changing main-step reuse_pct
g.record_step_latency(0.100, 0.400, started=300.0, first_thought=304.2, main_step=False, reused=False)
snap3 = g.latency_snapshot()
assert snap3["proxy_ms_p50"] == 14.0 and snap3["proxy_ms_avg"] == 174.7
assert snap3["ttft_ms_p50"] == 3000.0 and snap3["web_extra_ms_p50"] == 1800.0
assert snap3["reuse_pct"] == 50.0

# short-circuit step with no upstream activity updates proxy overhead and main_reuse without polluting ttft
g.record_step_latency(0.001, 0.001, started=400.0, first_thought=None, first_text=None, main_step=True, reused=False)
snap4 = g.latency_snapshot()
assert snap4["ttft_ms_p50"] == 3000.0 and snap4["web_extra_ms_p50"] == 1800.0 and snap4["reuse_pct"] == 33.3

# bounded rolling window (maxlen=200) evicts older samples cleanly under concurrent writes
g.reset_latency()
for _ in range(50):
    g.record_step_latency(0.450, 0.450, started=10.0, first_thought=15.0, main_step=True, reused=False)
threads = [
    threading.Thread(
        target=lambda: [g.record_step_latency(0.006, 0.006, started=20.0, first_thought=23.0, main_step=True, reused=True)
                        for _ in range(50)]
    )
    for _ in range(4)
]
for t in threads:
    t.start()
for t in threads:
    t.join()
for dq in g.LATENCY.values():
    assert len(dq) == 200
snap200 = g.latency_snapshot()
assert snap200 == {
    "proxy_ms_avg": 12.0,
    "proxy_ms_p50": 12.0,
    "ttft_ms_p50": 3000.0,
    "ttft_ms_avg": 3000.0,
    "web_extra_ms_p50": 1800.0,
    "reuse_pct": 100.0,
}, snap200

# live HTTP /health + generateContent end-to-end verification
g.reset_latency()
orig_complete, orig_reuse, orig_remember, orig_discard = g.complete, g.reuse, g.remember, g.discard
srv = g.ThreadingHTTPServer(("127.0.0.1", 0), g.H)
port = srv.server_address[1]
srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
srv_thread.start()
try:
    def get_health():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def post_gen(payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1beta/models/{m}:generateContent",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    h0 = get_health()
    for k in LAT_KEYS:
        assert k in h0 and h0[k] is None, (k, h0.get(k))

    def fake_complete(prompt, model, files=(), out=None):
        t = getattr(g.TIMING, "request", None)
        if t is not None:
            t["first_thought"] = time.perf_counter()
            t["first"] = time.perf_counter()
        if out is not None:
            out["session"] = "sess-demo"
            out["file_ids"] = []
        return "ok reply"

    reuse_mode = {"hit": False}
    def fake_reuse(body, model, keys=None):
        if not reuse_mode["hit"]:
            return None
        t = getattr(g.TIMING, "request", None)
        if t is not None:
            t["first"] = time.perf_counter()
        return ("reused reply", "sess-demo", 42, 0, [])

    g.complete = fake_complete
    g.reuse = fake_reuse
    g.remember = lambda *a, **kw: None
    g.discard = lambda *a, **kw: None

    main_body = {"tools": [{"functionDeclarations": [{"name": "read_file"}]}],
                 "contents": [{"role": "user", "parts": [{"text": "hello"}]}]}
    post_gen(main_body)
    h1 = get_health()
    assert h1["proxy_ms_avg"] is not None and h1["proxy_ms_avg"] >= 0.0
    assert h1["ttft_ms_p50"] is not None and h1["ttft_ms_p50"] >= 0.0
    assert h1["web_extra_ms_p50"] == max(0.0, round(h1["ttft_ms_p50"] - 1200.0, 1))
    assert h1["reuse_pct"] == 0.0

    reuse_mode["hit"] = True
    post_gen(main_body)
    h2 = get_health()
    assert h2["reuse_pct"] == 50.0

    # 1-turn toolless side call must not alter main-step reuse_pct
    reuse_mode["hit"] = False
    post_gen({"contents": [{"role": "user", "parts": [{"text": "short title"}]}]})
    h3 = get_health()
    assert h3["reuse_pct"] == 50.0
finally:
    srv.shutdown()
    srv.server_close()
    g.complete, g.reuse, g.remember, g.discard = orig_complete, orig_reuse, orig_remember, orig_discard
    g.reset_latency()
print("latency health metrics ok")
