"""End-to-end check through T3 Code's exact path: talk ACP to bin\\agy.cmd the way T3 does.

  python tests\\acp_probe.py [path\\to\\bin\\agy.cmd] --prompt
  env: PROBE_MODEL=gemini-3.5-flash  PROBE_PROMPT="Say only the word OK"
Prints the model list T3 will show, then the streamed reply."""
import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import json, os, subprocess, sys, threading

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # install root
home = os.path.join(HERE, "tests", "agyhome")
os.makedirs(os.path.join(home, "antigravity-acp"), exist_ok=True)
os.makedirs(os.path.join(HERE, "tests", "agytest"), exist_ok=True)
open(os.path.join(home, "antigravity-acp", "settings.json"), "w").write(
    os.environ.get("PROBE_SETTINGS", '{"auth":{"type":"gemini-api-key"}}') + "\n")
exe = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else os.path.join(HERE, "bin", "agy.cmd")
env = {**os.environ, "GEMINI_API_KEY": "local-proxy", "GEMINI_HOME": home, "AGY_ACP_FORCE_FILE_STORAGE": "1",
       "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
p = subprocess.Popen([exe, "acp", "--gemini-dir", home, "--app-data-dir", "antigravity-acp"], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=os.path.join(HERE, "tests", "agytest"))
pending, nid = {}, [0]


def reader():
    for line in p.stdout:
        m = json.loads(line)
        if "id" in m and m["id"] in pending:
            pending[m["id"]][1] = m
            pending[m["id"]][0].set()
        elif m.get("method") == "session/update":
            u = m["params"]["update"]
            if u.get("sessionUpdate") == "agent_message_chunk":
                print("  chunk:", u["content"].get("text", "")[:200])
        elif "id" in m and "method" in m:  # permission requests etc: allow
            opts = m["params"].get("options", [{}])
            p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"outcome": {"outcome": "selected", "optionId": opts[0].get("optionId")}}}) + "\n").encode()); p.stdin.flush()


threading.Thread(target=reader, daemon=True).start()


def rpc(method, params, timeout=600):
    nid[0] += 1
    ev = threading.Event(); pending[nid[0]] = [ev, None]
    p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": nid[0], "method": method, "params": params}) + "\n").encode()); p.stdin.flush()
    if not ev.wait(timeout):
        raise TimeoutError(method)
    return pending[nid[0]][1]


print("init:", json.dumps(rpc("initialize", {"protocolVersion": 1, "clientCapabilities": {}}))[:400])
s = rpc("session/new", {"cwd": os.path.join(HERE, "tests", "agytest"), "mcpServers": []})
opts = next((o for o in s.get("result", {}).get("configOptions", []) if o.get("id") == "model"), {})
print("models:", [o["name"] for o in opts.get("options", [])])
if "result" in s and "--prompt" in sys.argv:
    sid = s["result"]["sessionId"]
    if os.environ.get("PROBE_MODEL"):
        print("set model:", json.dumps(rpc("session/set_config_option", {"sessionId": sid, "configId": "model",
                                                                         "value": os.environ["PROBE_MODEL"]}))[:300])
    print("prompt:", json.dumps(rpc("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": os.environ.get("PROBE_PROMPT", "Say only the word OK")}]}))[:500])
p.kill()
