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
        timeout=15,
    )
    assert probe_run.returncode == 0 and "no-flash check OK" in probe_run.stdout, (probe_run.stdout, probe_run.stderr)
print("shim subprocess flash filter and remap ok")
