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

LAT_KEYS = ("prep_ms_avg", "prep_ms_p50", "prep_s_avg", "prep_s_p50",
            "proxy_ms_avg", "proxy_ms_p50", "ttft_ms_p50", "ttft_ms_avg", "web_extra_ms_p50", "reuse_pct")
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
    "prep_ms_avg": 4.5,
    "prep_ms_p50": 4.5,
    "prep_s_avg": 0.0045,
    "prep_s_p50": 0.0045,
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
    "prep_ms_avg": 6.0,
    "prep_ms_p50": 6.0,
    "prep_s_avg": 0.006,
    "prep_s_p50": 0.006,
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

    def fake_complete(prompt, model, files=(), out=None, **kw):
        t = getattr(g.TIMING, "request", None)
        if t is not None:
            t["first_thought"] = time.perf_counter()
            t["first"] = time.perf_counter()
        if out is not None:
            out["session"] = "sess-demo"
            out["file_ids"] = []
        return "ok reply"

    reuse_mode = {"hit": False}
    def fake_reuse(body, model, keys=None, summary=False):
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

# --- Hard ban on Flash models & remapping to Gemini 4 Carbon ---
import io, json, subprocess, tempfile, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer

# (b) web_model(), assist(), and api_cost() map all Flash / flash-lite / auto / empty / None variants to gemini-4-carbon
assert set(g.MODELS) == {"gemini-4-neon", "gemini-4-hydrogen", "gemini-4-carbon", "gemini-4-argon"}, g.MODELS
assert all("flash" not in k.lower() and "flash" not in v.lower() for k, v in g.MODELS.items())
assert all("flash" not in k.lower() for k in g.API_PRICES)
for variant in (
    "gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash",
    "gemini-3.1-flash-lite", "gemini-3.1-flash-lite-preview", "models/gemini-2.5-flash-preview",
    "models/gemini-3.8-flash-latest", "flash_lite", "flash", "FLASH", "Gemini 3.8 Flash",
    "gemini-auto", "auto", "gemini-3.1-pro", "gemini-3.1-pro-preview", "", "   ", None,
):
    assert g.web_model(variant) == "gemini-4-carbon", (variant, g.web_model(variant))
    assert abs(g.api_cost(variant, 15_000, 10_000, 1000) - exp) < 1e-9, variant

for keep_id, expected_id in (
    ("gemini-4-neon", "gemini-4-neon"),
    ("models/gemini-4-hydrogen-preview", "gemini-4-hydrogen"),
    ("gemini-4-carbon", "gemini-4-carbon"),
    ("gemini-4-argon", "gemini-4-argon"),
    ("GEMINI-4-NEON", "gemini-4-neon"),
    ("gemini-4-neon-xhigh", "gemini-4-neon"),
):
    assert g.web_model(keep_id) == expected_id, (keep_id, g.web_model(keep_id))
assert g.api_cost("gemini-4-neon", 15_000, 10_000, 1000) != exp
assert g.api_cost("gemini-4-hydrogen", 15_000, 10_000, 1000) != exp

# Verify assist() always populates assistGenerationConfig.modelId with a Gemini 4 model (even for None / auto / Flash)
captured_reqs = []
saved_hooks = g.HERE, g.CONFIG, g.call, g.discard, g.log
_tmp = pathlib.Path(tempfile.mkdtemp())
g.HERE = _tmp
g.CONFIG = _tmp / "config.json"
sess_seq = [0]
def _fake_upstream(method, payload, stream=False):
    if method == "widgetCreateSession":
        sess_seq[0] += 1
        return {"session": {"name": f"sessions/s-{sess_seq[0]}"}}
    req = payload["streamAssistRequest"]
    captured_reqs.append(req)
    reply = [{"streamAssistResponse": {"answer": {"replies": [
        {"groundedContent": {"content": {"text": "Carbon answer ok"}}}
    ]}}}]
    return io.BytesIO(json.dumps(reply).encode("utf-8"))

g.call = _fake_upstream
g.discard = lambda name: None
remap_logs = []
g.log = remap_logs.append
try:
    for arg in (None, "", "gemini-auto", "gemini-3.5-flash", "gemini-3.1-flash-lite"):
        captured_reqs.clear()
        assert "".join(g.assist("ping", arg)) == "Carbon answer ok"
        assert captured_reqs[-1].get("assistGenerationConfig") == {"modelId": "gemini-4-carbon"}, captured_reqs[-1]

    # (a) /v1beta/models exposes zero Flash models; /v1beta/models/<flash> returns 404
    # (c) H.do_POST on gemini-3.1-flash-lite:generateContent and gemini-3.8-flash:streamGenerateContent runs & prices as Carbon
    with ThreadingHTTPServer(("127.0.0.1", 0), g.H) as srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}/v1beta/models"
        listing = json.load(urllib.request.urlopen(base, timeout=10))["models"]
        listed_ids = [item["baseModelId"] for item in listing]
        assert listed_ids == ["gemini-4-neon", "gemini-4-hydrogen", "gemini-4-carbon", "gemini-4-argon"], listed_ids
        assert not any("flash" in json.dumps(item).lower() for item in listing), listing
        assert json.load(urllib.request.urlopen(f"{base}/gemini-4-carbon", timeout=10))["baseModelId"] == "gemini-4-carbon"
        for banned in ("gemini-3.8-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite"):
            try:
                urllib.request.urlopen(f"{base}/{banned}", timeout=10)
                raise AssertionError(f"expected 404 for {banned}")
            except urllib.error.HTTPError as err:
                assert err.code == 404, err.code

        # POST /v1beta/models/gemini-3.1-flash-lite:generateContent (like agy's title side-calls)
        g.PREFIX_TOKENS.clear()
        g.SESSIONS.clear()
        u0 = g.USAGE["est_usd"]
        title_body = {"contents": [{"role": "user", "parts": [{"text": "Generate a concise title for this thread"}]}]}
        req1 = urllib.request.Request(
            f"{base}/gemini-3.1-flash-lite:generateContent",
            json.dumps(title_body).encode("utf-8"),
            {"Content-Type": "application/json"},
        )
        out1 = json.load(urllib.request.urlopen(req1, timeout=10))
        assert out1["modelVersion"] == "gemini-4-carbon", out1
        assert g.STATE["last_model"] == "gemini-4-carbon", g.STATE["last_model"]
        assert captured_reqs[-1]["assistGenerationConfig"] == {"modelId": "gemini-4-carbon"}
        est1 = len(g.build_prompt(title_body)[0]) // 4
        out_tok1 = len("Carbon answer ok") // 4
        assert abs((g.USAGE["est_usd"] - u0) - g.api_cost("gemini-4-carbon", est1, 0, out_tok1)) < 1e-12

        # POST /v1beta/models/gemini-3.8-flash:streamGenerateContent (JSON array + ?alt=sse) and session-cache sharing with Carbon
        chat_tools = [{"functionDeclarations": [{"name": "read_file"}]}]
        chat_b1 = {"tools": chat_tools, "contents": [{"role": "user", "parts": [{"text": "start legacy flash thread"}]}]}
        u1 = g.USAGE["est_usd"]
        req2 = urllib.request.Request(
            f"{base}/gemini-3.8-flash:streamGenerateContent",
            json.dumps(chat_b1).encode("utf-8"),
            {"Content-Type": "application/json"},
        )
        arr2 = json.load(urllib.request.urlopen(req2, timeout=10))
        out2 = arr2[0]
        assert out2["modelVersion"] == "gemini-4-carbon", out2
        assert g.STATE["last_model"] == "gemini-4-carbon"
        assert captured_reqs[-1]["assistGenerationConfig"] == {"modelId": "gemini-4-carbon"}
        est2 = len(g.build_prompt(chat_b1)[0]) // 4
        assert abs((g.USAGE["est_usd"] - u1) - g.api_cost("gemini-4-carbon", est2, 0, out_tok1)) < 1e-12

        # Follow-up turn on gemini-4-carbon reuses the session started under gemini-3.8-flash without splitting caches
        first_sess = captured_reqs[-1]["session"]
        chat_b2 = {
            "tools": chat_tools,
            "contents": [
                *chat_b1["contents"],
                out2["candidates"][0]["content"],
                {"role": "user", "parts": [{"text": "second turn on carbon"}]},
            ],
        }
        req3 = urllib.request.Request(
            f"{base}/gemini-3.8-flash:streamGenerateContent?alt=sse",
            json.dumps(chat_b2).encode("utf-8"),
            {"Content-Type": "application/json"},
        )
        raw_sse = urllib.request.urlopen(req3, timeout=10).read().decode("utf-8")
        sse_events = [json.loads(chunk[6:]) for chunk in raw_sse.split("\r\n\r\n") if chunk.startswith("data: ")]
        assert sse_events[-1]["modelVersion"] == "gemini-4-carbon"
        assert captured_reqs[-1]["session"] == first_sess, (captured_reqs[-1]["session"], first_sess)
        assert any("remapped gemini-3.1-flash-lite -> gemini-4-carbon" in l for l in remap_logs)
        assert any("remapped gemini-3.8-flash -> gemini-4-carbon" in l for l in remap_logs)
        srv.shutdown()
finally:
    g.HERE, g.CONFIG, g.call, g.discard, g.log = saved_hooks
print("models endpoint, web_model, and H.do_POST flash remap ok")

# (d) Subprocess test of `gemproxy.py shim` with a mock agy child process
mock_agy = (
    "import json, sys\n"
    "for raw in sys.stdin.buffer:\n"
    "    m = json.loads(raw.decode('utf-8'))\n"
    "    if m.get('method') == 'session/new':\n"
    "        resp = {\n"
    "            'jsonrpc': '2.0', 'id': m['id'],\n"
    "            'result': {\n"
    "                'sessionId': 'S-mock',\n"
    "                'configOptions': [{\n"
    "                    'id': 'model', 'name': 'Model', 'currentValue': 'gemini-3.8-flash',\n"
    "                    'options': [\n"
    "                        {'value': 'gemini-4-neon', 'name': 'Gemini 4 Neon'},\n"
    "                        {'value': 'gemini-4-carbon', 'name': 'Gemini 4 Carbon'},\n"
    "                        {'value': 'gemini-3.8-flash', 'name': 'Gemini 3.8 Flash'},\n"
    "                        {'value': 'gemini-3.7-flash', 'name': 'Gemini 3.7 Flash'},\n"
    "                        {'value': 'gemini-3.6-flash', 'name': 'Gemini 3.6 Flash'},\n"
    "                        {'value': 'gemini-3.5-flash', 'name': 'Gemini 3.5 Flash'},\n"
    "                        {'value': 'gemini-3.1-flash-lite', 'name': 'Gemini 3.1 Flash Lite'},\n"
    "                        {'value': 'gemini-3.1-pro', 'name': 'Gemini 3.1 Pro'},\n"
    "                    ],\n"
    "                }],\n"
    "                'models': {\n"
    "                    'currentModelId': 'gemini-3.7-flash',\n"
    "                    'availableModels': [\n"
    "                        {'modelId': 'gemini-4-carbon', 'name': 'Gemini 4 Carbon'},\n"
    "                        {'modelId': 'gemini-3.8-flash', 'name': 'Gemini 3.8 Flash'},\n"
    "                        {'modelId': 'gemini-3.5-flash', 'name': 'Gemini 3.5 Flash'},\n"
    "                    ],\n"
    "                },\n"
    "                'text': 'gemini-3.5-flash inside stdout ACP_PAYLOAD stays untouched',\n"
    "            },\n"
    "        }\n"
    "    else:\n"
    "        resp = {'jsonrpc': '2.0', 'id': m['id'], 'result': {'data': m['params']}}\n"
    "    sys.stdout.buffer.write((json.dumps(resp) + '\\n').encode('utf-8'))\n"
    "    sys.stdout.buffer.flush()\n"
)
repo_root = pathlib.Path(__file__).resolve().parents[1]
shim_proc = subprocess.Popen(
    [sys.executable, str(repo_root / "gemproxy.py"), "shim", sys.executable, "-c", mock_agy],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
)
try:
    def _shim_rpc(req_id, method, params):
        shim_proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n").encode("utf-8"))
        shim_proc.stdin.flush()
        line = shim_proc.stdout.readline().decode("utf-8")
        assert line, shim_proc.stderr.read().decode("utf-8", "replace")
        return json.loads(line)

    new_res = _shim_rpc(1, "session/new", {"cwd": str(repo_root)})["result"]
    cfg_opt = new_res["configOptions"][0]
    assert cfg_opt["currentValue"] == "gemini-4-carbon", cfg_opt
    assert [(o["value"], o["name"]) for o in cfg_opt["options"]] == [
        ("gemini-4-neon", "Gemini 4 Neon"),
        ("gemini-4-carbon", "Gemini 4 Carbon"),
        ("gemini-auto", "Auto"),
    ], cfg_opt["options"]
    assert new_res["models"]["currentModelId"] == "gemini-4-carbon", new_res["models"]
    assert new_res["models"]["availableModels"] == [{"modelId": "gemini-4-carbon", "name": "Gemini 4 Carbon"}]
    assert new_res["text"] == "gemini-3.5-flash inside stdout ACP_PAYLOAD stays untouched"

    for idx, flash_id in enumerate(
        ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite"),
        start=2,
    ):
        got = _shim_rpc(idx, "session/set_config_option", {"sessionId": "S-mock", "configId": "model", "value": flash_id})
        assert got["result"]["data"]["value"] == "gemini-4-carbon", (flash_id, got)

    got_auto = _shim_rpc(20, "session/set_config_option", {"sessionId": "S-mock", "configId": "model", "value": "gemini-auto"})
    assert got_auto["result"]["data"]["value"] == "gemini-3.1-pro", got_auto

    prompt_params = {
        "sessionId": "S-mock",
        "prompt": [{"type": "text", "text": "gemini-3.5-flash and gemini-3.8-flash in prompt text must stay untouched"}],
        "arguments": {"model": "gemini-3.5-flash"},
    }
    got_prompt = _shim_rpc(21, "session/prompt", prompt_params)["result"]["data"]
    assert got_prompt == prompt_params, got_prompt

    shim_proc.stdin.close()
    assert shim_proc.wait(timeout=5) == 0
finally:
    if shim_proc.poll() is None:
        shim_proc.kill()

# Verify acp_probe.py --check-no-flash through a mock launcher wrapping `gemproxy.py shim`
with tempfile.TemporaryDirectory() as probe_dir:
    mock_script = pathlib.Path(probe_dir) / "mock_agy.py"
    mock_script.write_text(mock_agy, encoding="utf-8")
    mock_cmd = pathlib.Path(probe_dir) / "mock_agy.cmd"
    mock_cmd.write_text(
        f'@"{sys.executable}" "{repo_root / "gemproxy.py"}" shim "{sys.executable}" "{mock_script}"\r\n',
        encoding="utf-8",
    )
    probe_run = subprocess.run(
        [sys.executable, str(repo_root / "tests" / "acp_probe.py"), str(mock_cmd), "--check-no-flash"],
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=45,
    )
    assert probe_run.returncode == 0 and "no-flash check OK" in probe_run.stdout, (probe_run.stdout, probe_run.stderr)
print("shim subprocess flash filter and remap ok")

import json
import os
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

assert g.VERSION == "1.0.0", g.VERSION


class _QueueServer(ThreadingHTTPServer):
    request_queue_size = 128


with tempfile.TemporaryDirectory() as _td:
    _saved = (g.HERE, g.CONFIG, g.discard, g.log, g.assist, g.time.sleep, getattr(g.TIMING, "request", None))
    g.HERE = pathlib.Path(_td)
    g.CONFIG = g.HERE / "config.json"
    g.discard = lambda name: None
    g.log = lambda *a: None
    g.time.sleep = lambda s: None
    _srv = _QueueServer(("127.0.0.1", 0), g.H)
    threading.Thread(target=_srv.serve_forever, daemon=True).start()
    _base = f"http://127.0.0.1:{_srv.server_address[1]}"
    try:
        # 1. /health exposes version
        _h = json.load(urllib.request.urlopen(f"{_base}/health"))
        assert _h["version"] == "1.0.0" == g.VERSION, _h

        # 2. short_circuit (0 upstream attempts): 0 est_usd / SPREAD_SUMS / PREFIX_TOKENS, identical compaction usageMetadata
        _snap_u = dict(g.USAGE)
        _snap_s = {k: list(v) for k, v in g.SPREAD_SUMS.items()}
        _snap_p = dict(g.PREFIX_TOKENS)
        _b_sc = {"contents": [{"role": "user", "parts": [{"text": "unseen short circuit prompt " + "z" * 20_000}]}]}
        g.TIMING.request = {"attempts": 0}
        try:
            _sc1 = g.gemini_response(g.END_TURN, m, "q" * 80_000, keys=keys(_b_sc))["usageMetadata"]
        finally:
            g.TIMING.request = None
        assert _sc1["promptTokenCount"] == g.reported_tokens(20_000), _sc1
        assert g.USAGE == _snap_u and g.SPREAD_SUMS == _snap_s and g.PREFIX_TOKENS == _snap_p

        _sc2 = g.gemini_response(g.END_TURN, m, "q" * 4_400_000, bill=False)["usageMetadata"]
        assert _sc2["promptTokenCount"] == max(1_100_000, g.AGY_COMPACTS_AT), _sc2
        assert g.USAGE == _snap_u and g.SPREAD_SUMS == _snap_s and g.PREFIX_TOKENS == _snap_p

        # End-to-end HTTP short_circuit (3x checklist-only streak after >=300 chars prose)
        def _forbid_assist(*a, **kw):
            raise AssertionError("short_circuit must not call upstream assist")
        g.assist = _forbid_assist
        _chk_call = {"role": "model", "parts": [{"functionCall": {"name": "update_steps", "args": {"steps": []}}}]}
        _chk_resp = {"role": "user", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]}
        _sc_http_body = {
            "tools": [{"functionDeclarations": [{"name": "update_steps"}]}],
            "contents": [
                {"role": "user", "parts": [{"text": "run checklist"}]},
                {"role": "model", "parts": [{"text": "Working on task details. " * 20},
                                            {"functionCall": {"name": "update_steps", "args": {"steps": []}}}]},
                _chk_resp, _chk_call, _chk_resp, _chk_call, _chk_resp,
            ],
        }
        assert g.trim_restatement("", _sc_http_body) == g.END_TURN
        _sc_req = urllib.request.Request(
            f"{_base}/v1beta/models/{m}:generateContent",
            json.dumps(_sc_http_body).encode(),
            {"content-type": "application/json"},
        )
        _sc_http = json.load(urllib.request.urlopen(_sc_req))
        _sc_est = len(g.build_prompt(g.strip_bad(_sc_http_body))[0]) // 4
        assert _sc_http["usageMetadata"]["promptTokenCount"] == g.reported_tokens(_sc_est), _sc_http
        assert g.USAGE == _snap_u and g.SPREAD_SUMS == _snap_s and g.PREFIX_TOKENS == _snap_p
        print("short_circuit zero billing ok")

        # 3. FALLBACK Carbon pricing while keeping modelVersion == requested model
        def _fallback_assist(prompt, model=None, files=(), **kw):
            if kw.get("out") is not None:
                kw["out"]["session"] = "S"
            if model == "gemini-4-neon":
                return [g.BLOCKED]
            assert model == g.FALLBACK, model
            return ["carbon fallback answer " * 20]
        g.assist = _fallback_assist
        _fb_body = {"contents": [{"role": "user", "parts": [{"text": "fallback pricing check " + "w" * 16_000}]}]}
        _u_before_fb = dict(g.USAGE)
        _fb_req = urllib.request.Request(
            f"{_base}/v1beta/models/gemini-4-neon:generateContent",
            json.dumps(_fb_body).encode(),
            {"content-type": "application/json"},
        )
        _fb_out = json.load(urllib.request.urlopen(_fb_req))
        assert _fb_out["modelVersion"] == "gemini-4-neon", _fb_out
        _fb_in = len(g.build_prompt(g.strip_bad(_fb_body))[0]) // 4
        _fb_cand = _fb_out["usageMetadata"]["candidatesTokenCount"]
        _fb_delta = g.USAGE["est_usd"] - _u_before_fb["est_usd"]
        assert abs(_fb_delta - g.api_cost("gemini-4-carbon", _fb_in, 0, _fb_cand)) < 1e-9, _fb_delta
        assert abs(_fb_delta - g.api_cost("gemini-4-neon", _fb_in, 0, _fb_cand)) > 1e-6, _fb_delta
        print("fallback carbon pricing ok")

        # 4. Synthetic connector error/recovery notes bill out = 0 output tokens
        for _note in g.NOTES:
            _u_note = dict(g.USAGE)
            _nr = g.gemini_response(_note, "gemini-4-carbon", "n" * 40_000)
            assert g.USAGE["est_output"] == _u_note["est_output"], (_note, g.USAGE, _u_note)
            assert _nr["usageMetadata"]["candidatesTokenCount"] == 0 and _nr["usageMetadata"]["thoughtsTokenCount"] == 0
            assert abs((g.USAGE["est_usd"] - _u_note["est_usd"]) - g.api_cost("gemini-4-carbon", 10_000, 0, 0)) < 1e-9
        g.assist = lambda prompt, model=None, files=(), **kw: [g.BLOCKED]
        _out_before_http_note = g.USAGE["est_output"]
        _gn_body = {"contents": [{"role": "user", "parts": [{"text": "always blocked note check"}]}]}
        _gn_req = urllib.request.Request(
            f"{_base}/v1beta/models/gemini-4-carbon:generateContent",
            json.dumps(_gn_body).encode(),
            {"content-type": "application/json"},
        )
        _gn_resp = json.load(urllib.request.urlopen(_gn_req))
        assert _gn_resp["candidates"][0]["content"]["parts"][0]["text"] in g.NOTES
        assert g.USAGE["est_output"] == _out_before_http_note
        print("synthetic note zero output billing ok")

        # 5. Concurrent STATE counter increments across 32 threads
        def _concurrent_assist(prompt, model=None, files=(), **kw):
            if kw.get("out") is not None:
                kw["out"]["session"] = "S"
            if "MODE_BLOCK" in prompt:
                return [g.BLOCKED]
            if "MODE_ERR" in prompt:
                raise RuntimeError("synthetic upstream boom")
            return ["ok reply"]
        g.assist = _concurrent_assist
        _state0 = dict(g.STATE)
        _bar = threading.Barrier(32, timeout=10)
        _errs = []

        def _worker(tid):
            try:
                _bar.wait()
                for mode, expect_502 in (("MODE_OK", False), ("MODE_BLOCK", False), ("MODE_ERR", True)):
                    req = urllib.request.Request(
                        f"{_base}/v1beta/models/gemini-4-carbon:generateContent",
                        json.dumps({"contents": [{"role": "user", "parts": [{"text": f"{mode}-{tid}"}]}]}).encode(),
                        {"content-type": "application/json"},
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=10) as r:
                            json.load(r)
                        assert not expect_502
                    except urllib.error.HTTPError as e:
                        assert expect_502 and e.code == 502, e
            except BaseException as ex:
                _errs.append(ex)

        _threads = [threading.Thread(target=_worker, args=(i,)) for i in range(32)]
        for _t in _threads:
            _t.start()
        for _t in _threads:
            _t.join(timeout=20)
        assert not _errs, _errs
        assert g.STATE["requests"] == _state0["requests"] + 96, (g.STATE, _state0)
        assert g.STATE["blocked"] == _state0["blocked"] + 96, (g.STATE, _state0)
        assert g.STATE["gave_up"] == _state0["gave_up"] + 32, (g.STATE, _state0)
        assert g.STATE["errors"] == _state0["errors"] + 32, (g.STATE, _state0)
        assert g.STATE["busy"] == 0, g.STATE
        assert g.STATE["last_model"] == "gemini-4-carbon" and g.STATE["last_request"] is not None
        assert g.STATE["last_error"] and "synthetic upstream boom" in g.STATE["last_error"]
        assert g.STATE["gave_up_file"] and g.STATE["gave_up_file"].endswith(".txt")
        print("32-thread STATE locking ok")

        # 6. Atomic thread-safe save_config()
        g.save_config(sentinel="keep")
        _replaced = []
        _real_replace = os.replace
        def _spy_replace(src, dst):
            sp, dp = pathlib.Path(src), pathlib.Path(dst)
            staged = json.loads(sp.read_text(encoding="utf-8"))
            assert isinstance(staged, dict) and staged.get("sentinel") == "keep", staged
            _replaced.append((sp, dp))
            return _real_replace(src, dst)
        os.replace = _spy_replace
        try:
            _cfg_bar = threading.Barrier(24, timeout=10)
            _cfg_errs = []

            def _cfg_writer(idx):
                try:
                    _cfg_bar.wait()
                    for step in range(4):
                        g.save_config(**{f"key_{idx}": idx * 10 + step})
                except BaseException as ex:
                    _cfg_errs.append(ex)

            def _cfg_reader():
                try:
                    _cfg_bar.wait()
                    for _ in range(25):
                        cfg = g.load_config()
                        assert isinstance(cfg, dict) and cfg.get("sentinel") == "keep", cfg
                except BaseException as ex:
                    _cfg_errs.append(ex)

            _c_threads = ([threading.Thread(target=_cfg_writer, args=(i,)) for i in range(16)]
                          + [threading.Thread(target=_cfg_reader) for _ in range(8)])
            for _t in _c_threads:
                _t.start()
            for _t in _c_threads:
                _t.join(timeout=15)
            assert not _cfg_errs, _cfg_errs
            assert len(_replaced) == 64
            assert all(s.parent == g.HERE and s.suffix == ".tmp" and d == g.CONFIG for s, d in _replaced)
            _final_cfg = g.load_config()
            for _i in range(16):
                assert _final_cfg[f"key_{_i}"] == _i * 10 + 3, _final_cfg
            assert [p for p in g.HERE.iterdir() if p.suffix == ".tmp"] == []
        finally:
            os.replace = _real_replace
        print("atomic save_config ok")

        # 7. v0.7.0-beta: measured thought_chars billing, THINK_BY_MODEL ratios, and note zero-thought override
        for _mod_id, _exp_ratio in (("gemini-4-carbon", 0.54), ("gemini-4-argon", 0.30),
                                    ("gemini-4-neon", 0.20), ("gemini-4-hydrogen", 0.17)):
            assert abs(g.think_ratio(_mod_id) - _exp_ratio) < 1e-9, (_mod_id, g.think_ratio(_mod_id))
            _um_est = g.gemini_response("x" * 400, _mod_id, "p" * 4000, bill=True)["usageMetadata"]
            assert _um_est["thoughtsTokenCount"] == round(100 * _exp_ratio), (_mod_id, _um_est)
            assert _um_est["totalTokenCount"] == _um_est["promptTokenCount"] + _um_est["candidatesTokenCount"]

        _u0 = dict(g.USAGE)
        g.TIMING.request = {"attempts": 1, "thought_chars": 2000, "billed_model": "gemini-4-neon"}
        try:
            _um_meas = g.gemini_response("v" * 400, "gemini-4-neon", "p" * 8000, bill=True)["usageMetadata"]
        finally:
            g.TIMING.request = None
        assert _um_meas["candidatesTokenCount"] == 100 and _um_meas["thoughtsTokenCount"] == 500, _um_meas
        assert _um_meas["totalTokenCount"] == 2000 + 100
        assert g.USAGE["est_output"] - _u0["est_output"] == 600
        _exp_meas_usd = (2000 * 3 + 600 * 15) / 1e6
        assert abs((g.USAGE["est_usd"] - _u0["est_usd"]) - _exp_meas_usd) < 1e-9
        assert g.USAGE["est_low"] < g.USAGE["est_usd"] < g.USAGE["est_high"]

        _u1 = dict(g.USAGE)
        g.TIMING.request = {"attempts": 2, "thought_chars": 4800, "billed_model": "gemini-4-carbon"}
        try:
            _um_note = g.gemini_response(g.DEADLINE_NOTE, "gemini-4-carbon", "p" * 8000, bill=True)["usageMetadata"]
        finally:
            g.TIMING.request = None
        assert _um_note["candidatesTokenCount"] == 0 and _um_note["thoughtsTokenCount"] == 0, _um_note
        assert g.USAGE["est_output"] == _u1["est_output"]
        assert g.USAGE["est_low"] < g.USAGE["est_usd"] < g.USAGE["est_high"]
        # L5-CARBON regression: speculative redo/missing-file fallback restores Attempt 1's thought_chars
        _redo_calls = [0]
        def _redo_block_assist(prompt, model=None, files=(), session=None, keep=False, out=None, known_ids=(), **kw):
            _redo_calls[0] += 1
            t_r = getattr(g.TIMING, "request", None)
            if _redo_calls[0] == 1:
                if t_r is not None:
                    t_r["thought_chars"] = 1600
                    t_r["attempts"] = 1
                if out is not None:
                    out["session"] = "s-redo-snap"
                return ["I will check the config next."]
            if t_r is not None:
                t_r["thought_chars"] = 8000
                t_r["attempts"] += 1
            return [g.BLOCKED]
        g.assist = _redo_block_assist
        _b_rs = {"tools": [{"functionDeclarations": [{"name": "read_file"}]}],
                 "contents": [{"role": "user", "parts": [{"text": "fix bug"}]}]}
        _req_rs = urllib.request.Request(f"{_base}/v1beta/models/gemini-4-carbon:generateContent",
                                         json.dumps(_b_rs).encode(), {"content-type": "application/json"})
        _resp_rs = json.load(urllib.request.urlopen(_req_rs, timeout=10))
        assert _resp_rs["usageMetadata"]["thoughtsTokenCount"] == 400, _resp_rs["usageMetadata"]
        # 8. v0.8.0-beta: /health & /inflight/<id> settle-safety telemetry (streaming -> tool_call -> side-call -> end_turn)
        g.reset_conv_telemetry()
        _cid = "92a67420-b91d-4e1a-a769-c3d0795f7236"
        _stream_gate, _in_stream = threading.Event(), threading.Event()
        def _telem_assist(prompt, model=None, files=(), **kw):
            if kw.get("out") is not None:
                kw["out"]["session"] = "s-telem"
            if "HOLD_STREAM" in prompt:
                _in_stream.set()
                _stream_gate.wait(timeout=5)
                return ['```call read_file\n{"Path": "C:/x.py"}\n```']
            return ["Final plain text answer."]
        g.assist = _telem_assist
        _sub_body = {
            "systemInstruction": {"parts": [{"text": f"Conversation ID: {_cid}"}]},
            "tools": [{"functionDeclarations": [{"name": "read_file"}]}],
            "contents": [{"role": "user", "parts": [{"text": "Act as the review sub-agent for this task.\nHOLD_STREAM"}]}],
        }
        _th_res = []
        def _run_sub_step():
            rq = urllib.request.Request(f"{_base}/s/tagabc123456/v1beta/models/gemini-4-carbon:generateContent",
                                        json.dumps(_sub_body).encode(), {"content-type": "application/json"})
            _th_res.append(json.load(urllib.request.urlopen(rq, timeout=10)))
        _th = threading.Thread(target=_run_sub_step)
        _th.start()
        assert _in_stream.wait(timeout=5)
        _h_live = json.load(urllib.request.urlopen(f"{_base}/health", timeout=5))
        assert _h_live["busy_subagents"] >= 1 and _h_live["inflight_tags"].get("tagabc123456") == 1, _h_live
        assert _h_live["inflight_conversations"][_cid]["last_stop_kind"] == "streaming", _h_live
        _if_tag_live = json.load(urllib.request.urlopen(f"{_base}/inflight/tagabc123456", timeout=5))
        _if_cid_live = json.load(urllib.request.urlopen(f"{_base}/inflight/{_cid}", timeout=5))
        assert _if_tag_live["busy"] == 1 and _if_cid_live["busy"] == 1 and _if_cid_live["subagent"] is True
        _stream_gate.set()
        _th.join(timeout=10)
        assert _th_res and "functionCall" in _th_res[0]["candidates"][0]["content"]["parts"][0]
        _h_tc = json.load(urllib.request.urlopen(f"{_base}/health", timeout=5))
        assert _cid not in _h_tc["inflight_conversations"]
        assert _h_tc["recent_conversations"][_cid]["last_stop_kind"] == "tool_call"
        assert _h_tc["recent_conversations"][_cid]["tool_calls"] == 1
        assert _cid in _h_tc["tag_conversations"]["tagabc123456"]
        assert _h_tc["prep_ms_p50"] is not None and _h_tc["prep_s_p50"] is not None
        # Async title side-call sharing _cid must NOT clobber tool_call state
        _side_body = {
            "systemInstruction": {"parts": [{"text": f"Conversation ID: {_cid}\nYou are a conversation title generator."}]},
            "contents": [{"role": "user", "parts": [{"text": "title me"}]}],
        }
        json.load(urllib.request.urlopen(urllib.request.Request(
            f"{_base}/s/tagabc123456/v1beta/models/gemini-4-carbon:generateContent",
            json.dumps(_side_body).encode(), {"content-type": "application/json"}), timeout=5))
        _if_after_side = json.load(urllib.request.urlopen(f"{_base}/inflight/{_cid}", timeout=5))
        assert _if_after_side["last_stop_kind"] == "tool_call" and _if_after_side["tool_calls"] == 1, _if_after_side
        # Side-call ending in error also preserves active tool_call state
        _prev_a = g.assist
        def _err_side_assist(*a, **kw):
            raise RuntimeError("side call failed")
        g.assist = _err_side_assist
        try:
            urllib.request.urlopen(urllib.request.Request(
                f"{_base}/s/tagabc123456/v1beta/models/gemini-4-carbon:generateContent",
                json.dumps(_side_body).encode(), {"content-type": "application/json"}), timeout=5)
        except urllib.error.HTTPError as _e500:
            assert _e500.code >= 500
        finally:
            g.assist = _prev_a
        assert g.inflight_detail(_cid)["last_stop_kind"] == "tool_call"
        # /shutdown without ?force=1 returns 409 while tool_call (<600s) is active
        try:
            urllib.request.urlopen(urllib.request.Request(f"{_base}/shutdown", b"", method="POST"), timeout=5)
            raise AssertionError("expected 409 on active tool_call")
        except urllib.error.HTTPError as _e409:
            assert _e409.code == 409
            _j409 = json.loads(_e409.read().decode("utf-8"))
            assert _j409["ok"] is False and _cid in _j409["active_tool_calls"], _j409
        # Final plain-text main turn transitions last_stop_kind -> end_turn
        _end_body = {**_sub_body, "contents": [_sub_body["contents"][0],
                                               {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "C:/x.py"}}}]},
                                               {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "ok"}}}]}]}
        json.load(urllib.request.urlopen(urllib.request.Request(
            f"{_base}/s/tagabc123456/v1beta/models/gemini-4-carbon:generateContent",
            json.dumps(_end_body).encode(), {"content-type": "application/json"}), timeout=5))
        _if_done = json.load(urllib.request.urlopen(f"{_base}/inflight/{_cid}", timeout=5))
        assert _if_done["busy"] == 0 and _if_done["last_stop_kind"] == "end_turn", _if_done
        # 36-stream burst: /health responds fast without head-of-line lock starvation
        _burst_gate, _burst_ready = threading.Barrier(37, timeout=10), threading.Event()
        def _burst_assist(prompt, model=None, files=(), **kw):
            _burst_gate.wait()
            _burst_ready.wait(timeout=5)
            return ["ok"]
        g.assist = _burst_assist
        _b_threads = [threading.Thread(target=lambda i=i: json.load(urllib.request.urlopen(urllib.request.Request(
            f"{_base}/s/tagb{i:02d}/v1beta/models/gemini-4-carbon:generateContent",
            json.dumps({"contents": [{"role": "user", "parts": [{"text": f"b-{i}"}]}]}).encode(),
            {"content-type": "application/json"}), timeout=10))) for i in range(36)]
        for _bt in _b_threads:
            _bt.start()
        _burst_gate.wait()
        _t_hp = time.perf_counter()
        _h_burst = json.load(urllib.request.urlopen(f"{_base}/health", timeout=2))
        _hp_ms = (time.perf_counter() - _t_hp) * 1000.0
        _burst_ready.set()
        for _bt in _b_threads:
            _bt.join(timeout=10)
        assert _h_burst["busy"] >= 36 and _hp_ms < 250.0, (_h_burst["busy"], _hp_ms)
        # /shutdown returns 409 on active inflight tag, 200 on ?force=1
        g.inflight("taghold99", 1)
        try:
            try:
                urllib.request.urlopen(urllib.request.Request(f"{_base}/shutdown", b"", method="POST"), timeout=5)
                raise AssertionError("expected 409 on inflight tag")
            except urllib.error.HTTPError as _e_busy:
                assert _e_busy.code == 409
            _orig_exit = g.os._exit
            _exit_ev = threading.Event()
            g.os._exit = lambda code: _exit_ev.set()
            try:
                _sh_ok = json.load(urllib.request.urlopen(
                    urllib.request.Request(f"{_base}/shutdown?force=1", b"", method="POST"), timeout=5))
                assert _sh_ok == {"ok": True} and _exit_ev.wait(timeout=2)
            finally:
                g.os._exit = _orig_exit
        finally:
            g.inflight("taghold99", -1)
        # Zero-slop invariant + installer helpers (save_blocked normcase, _spawn_detached_daemon, setup_t3 BOM, logout lock)
        for _slop in ("drain_until_idle", "revive_daemon", "_SUBAGENT_ROLES", "UNRUN_SCRIPT_NOTE", "_LAST_HEALTH_USAGE"):
            assert not hasattr(g, _slop), _slop
        _first_blk = g.save_blocked("blocked-0", "gemini-4-carbon", keep=2)
        g.STATE["gave_up_file"] = str(_first_blk).swapcase()
        try:
            for _bi in range(1, 5):
                g.save_blocked(f"blocked-{_bi}", "gemini-4-carbon", keep=2)
            assert _first_blk.exists()
        finally:
            g.STATE["gave_up_file"] = None
        _popen_flags = []
        _orig_popen = subprocess.Popen
        def _fake_popen(cmd, **kw):
            _popen_flags.append(kw.get("creationflags"))
            if len(_popen_flags) == 1:
                raise OSError("breakaway denied")
            return "ok-proc"
        subprocess.Popen = _fake_popen
        try:
            assert g._spawn_detached_daemon(_td) == "ok-proc"
            assert _popen_flags == [0x01000000 | 0x08000008, 0x08000008], _popen_flags
        finally:
            subprocess.Popen = _orig_popen
        _old_up = os.environ.get("USERPROFILE")
        os.environ["USERPROFILE"] = _td
        try:
            if pathlib.Path.home() == pathlib.Path(_td):
                _t3_set = pathlib.Path(_td) / ".t3" / "userdata" / "settings.json"
                _t3_set.parent.mkdir(parents=True, exist_ok=True)
                _t3_set.write_bytes(b"\xef\xbb\xbf{\"providerInstances\": {}}")
                g.setup_t3()
                _t3_parsed = json.loads(_t3_set.read_text(encoding="utf-8"))
                assert "emulated_antigravity" in _t3_parsed["providerInstances"]
                assert not _t3_set.read_bytes().startswith(b"\xef\xbb\xbf")
        finally:
            if _old_up is None:
                os.environ.pop("USERPROFILE", None)
            else:
                os.environ["USERPROFILE"] = _old_up
        _orig_prof, _orig_rmtree, _orig_argv = g.PROFILE, g.shutil.rmtree, sys.argv[:]
        g.PROFILE = pathlib.Path(_td) / "locked-profile"
        g.PROFILE.mkdir(parents=True, exist_ok=True)
        g.save_config(app_url="https://vertexaisearch.cloud.google.com/u/0/")
        g.shutil.rmtree = lambda *a, **k: None
        sys.argv = ["gemproxy.py", "logout"]
        try:
            try:
                g.main()
                raise AssertionError("expected non-zero SystemExit when PROFILE remains")
            except SystemExit as _se:
                assert _se.code not in (0, None)
            assert g.load_config()["app_url"] is not None
        finally:
            g.PROFILE, g.shutil.rmtree, sys.argv = _orig_prof, _orig_rmtree, _orig_argv
        # browser_check 2-try + CHROMIUM_HEADLESS_ARGS + category, login try/finally ctx.close, inflight_detail snap
        import types
        _orig_pw_mod = sys.modules.get("playwright.sync_api")
        _orig_lb = g.launch_browser
        _orig_prof2 = g.PROFILE
        class _FakeCM:
            def __enter__(self): return "pw"
            def __exit__(self, *a): return False
        sys.modules["playwright.sync_api"] = types.SimpleNamespace(sync_playwright=lambda: _FakeCM())
        _bc_calls, _ctx_closed = [], []
        class _FakePage:
            url = "about:blank"
            def on(self, *a): pass
            def goto(self, u, **kw):
                if "vertexaisearch" in u:
                    raise RuntimeError("window closed")
            def evaluate(self, js): return "complete"
        class _FakeCtx:
            pages = [_FakePage()]
            def close(self): _ctx_closed.append(True)
        def _stub_lb(p, br, folder, headless, **opts):
            _bc_calls.append((br, headless, opts))
            if len(_bc_calls) == 1:
                raise TimeoutError("cold launch timed out")
            return _FakeCtx()
        g.launch_browser = _stub_lb
        g.PROFILE = pathlib.Path(_td) / "login-prof"
        try:
            g.browser_check("chrome")
            assert len(_bc_calls) == 2 and _bc_calls[0][2].get("args") == list(g.CHROMIUM_HEADLESS_ARGS)
            _xp_calls = []
            def _xp_lb(p, br, folder, headless, **opts):
                _xp_calls.append(1)
                raise RuntimeError("Couldn't load XPCOM lgpllibs.dll")
            g.launch_browser = _xp_lb
            try:
                g.browser_check("firefox")
                raise AssertionError("expected browser_check exit")
            except SystemExit as _bse:
                assert len(_xp_calls) == 1 and "[policy_or_dll_block: RuntimeError]" in str(_bse.code), _bse.code
            _ctx_closed.clear()
            g.launch_browser = lambda *a, **kw: _FakeCtx()
            _orig_lease_dir = os.environ.get("GEMPROXY_LEASE_DIR")
            os.environ["GEMPROXY_LEASE_DIR"] = str(pathlib.Path(_td) / "leases")
            try:
                try:
                    g.login()
                    raise AssertionError("expected login exit on closed window")
                except SystemExit:
                    assert _ctx_closed == [True]
            finally:
                if _orig_lease_dir is None:
                    os.environ.pop("GEMPROXY_LEASE_DIR", None)
                else:
                    os.environ["GEMPROXY_LEASE_DIR"] = _orig_lease_dir
        finally:
            g.launch_browser = _orig_lb
            g.PROFILE = _orig_prof2
            if _orig_pw_mod is None:
                sys.modules.pop("playwright.sync_api", None)
            else:
                sys.modules["playwright.sync_api"] = _orig_pw_mod
        _lk_acq, _lk_rel = threading.Event(), threading.Event()
        def _hold_inflight():
            with g.INFLIGHT_LOCK:
                _lk_acq.set()
                _lk_rel.wait(timeout=2)
        _lkt = threading.Thread(target=_hold_inflight)
        _lkt.start()
        assert _lk_acq.wait(timeout=2)
        try:
            _snap_det = g.inflight_detail(_cid)
            assert _snap_det["last_stop_kind"] == "end_turn"
        finally:
            _lk_rel.set()
            _lkt.join(timeout=2)
        print("measured thought_chars, THINK_BY_MODEL, and settle-safety /health telemetry ok")
    finally:
        _srv.shutdown()
        _srv.server_close()
        g.HERE, g.CONFIG, g.discard, g.log, g.assist, g.time.sleep, _req = _saved
        g.TIMING.request = _req

