"""End-to-end check through T3 Code's exact path: talk ACP to bin\\agy.cmd the way T3 does.

  python tests\\acp_probe.py [path\\to\\bin\\agy.cmd] [--check-no-flash] [--prompt]
  env: PROBE_MODEL=gemini-4-carbon  PROBE_PROMPT="Say only the word OK"
Prints the model list T3 will show, then the streamed reply."""
import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import json, os, subprocess, sys, threading

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # install root
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def resolve_agy_cmd():
    if len(sys.argv) > 1 and not sys.argv[1].startswith("--"):
        return sys.argv[1]
    local_cmd = os.path.join(HERE, "bin", "agy.cmd")
    if os.path.exists(local_cmd):
        return local_cmd
    installed_cmd = os.path.join(os.environ.get("LOCALAPPDATA", ""), "EmulatedAntigravity", "bin", "agy.cmd")
    if installed_cmd and os.path.exists(installed_cmd):
        return installed_cmd
    return local_cmd


home = os.path.join(HERE, "tests", "agyhome")
os.makedirs(os.path.join(home, "antigravity-acp"), exist_ok=True)
os.makedirs(os.path.join(HERE, "tests", "agytest"), exist_ok=True)
with open(os.path.join(home, "antigravity-acp", "settings.json"), "w", encoding="utf-8") as f:
    f.write(os.environ.get("PROBE_SETTINGS", '{"auth":{"type":"gemini-api-key"}}') + "\n")
exe = resolve_agy_cmd()
env = {**os.environ, "GEMINI_API_KEY": "local-proxy", "GEMINI_HOME": home, "AGY_ACP_FORCE_FILE_STORAGE": "1",
       "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
p = subprocess.Popen([exe, "acp", "--gemini-dir", home, "--app-data-dir", "antigravity-acp"], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=os.path.join(HERE, "tests", "agytest"),
                     creationflags=NO_WINDOW)
pending, nid = {}, [0]


def reader():
    for line in p.stdout:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if "id" in m and m["id"] in pending:
            pending[m["id"]][1] = m
            pending[m["id"]][0].set()
        elif m.get("method") == "session/update":
            u = m["params"]["update"]
            if u.get("sessionUpdate") == "agent_message_chunk":
                print("  chunk:", u["content"].get("text", "")[:200])
        elif "id" in m and "method" in m:  # permission requests etc: allow
            opts = m["params"].get("options", [{}])
            p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"outcome": {"outcome": "selected", "optionId": opts[0].get("optionId")}}}) + "\n").encode())
            p.stdin.flush()


threading.Thread(target=reader, daemon=True).start()


def rpc(method, params, timeout=600):
    nid[0] += 1
    ev = threading.Event()
    pending[nid[0]] = [ev, None]
    p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": nid[0], "method": method, "params": params}) + "\n").encode())
    p.stdin.flush()
    if not ev.wait(timeout):
        raise TimeoutError(method)
    return pending[nid[0]][1]


try:
    print("init:", json.dumps(rpc("initialize", {"protocolVersion": 1, "clientCapabilities": {}}))[:400])
    s = rpc("session/new", {"cwd": os.path.join(HERE, "tests", "agytest"), "mcpServers": []})
    res = s.get("result", {})
    opts = next((o for o in res.get("configOptions", []) if o.get("id") == "model"), {})
    models = opts.get("options", [])
    avail = res.get("models", {}).get("availableModels", [])
    print("models:", [o["name"] for o in models])
    assert models, f"expected non-empty ACP model list, got: {s}"
    leaked = [o for o in (*models, *avail)
              if any("flash" in str(o.get(k, "")).lower() for k in ("name", "value", "modelId"))]
    cur_val = str(opts.get("currentValue", ""))
    cur_mid = str(res.get("models", {}).get("currentModelId", ""))
    assert not leaked and "flash" not in cur_val.lower() and "flash" not in cur_mid.lower(), (
        f"Flash model exposed over ACP: {leaked or cur_val or cur_mid}"
    )
    if "--check-no-flash" in sys.argv:
        print("no-flash check OK")
    if "result" in s and "--prompt" in sys.argv:
        sid = res["sessionId"]
        if os.environ.get("PROBE_MODEL"):
            print("set model:", json.dumps(rpc("session/set_config_option", {"sessionId": sid, "configId": "model",
                                                                             "value": os.environ["PROBE_MODEL"]}))[:300])
        print("prompt:", json.dumps(rpc("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": os.environ.get("PROBE_PROMPT", "Say only the word OK")}]}))[:500])
finally:
    try:
        if p.stdin:
            p.stdin.close()
    except OSError:
        pass
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    else:
        p.kill()
    try:
        p.wait(timeout=5)
    except Exception:
        p.kill()
    try:
        if p.stdout:
            p.stdout.close()
    except OSError:
        pass
