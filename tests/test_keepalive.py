"""The ACP shim tells T3 a turn is still thinking while this session's connector request is in flight, and stops after."""
import sys, os, json, threading, subprocess, time, http.server
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
busy = [1]

class Proxy(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        b = json.dumps({"busy": busy[0] if self.path == "/inflight/tagx" else 0}).encode()
        self.send_response(200); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def log_message(self, *a): pass

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
threading.Thread(target=srv.serve_forever, daemon=True).start()
fake = ("import sys,json,time\n"
        "for l in sys.stdin:\n"
        " o=json.loads(l); time.sleep(4)\n"
        " print(json.dumps({'jsonrpc':'2.0','id':o['id'],'result':{'stopReason':'end_turn'}}),flush=True)\n")
code = (f"import sys; sys.path.insert(0, {ROOT!r}); import gemproxy as g; g.PORT={srv.server_port}; g.KEEPALIVE_S=1; "
        f"g.shim([sys.executable, '-c', {fake!r}], 'tagx')")
p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
p.stdin.write(b'{"jsonrpc":"2.0","id":7,"method":"session/prompt","params":{"sessionId":"S1","prompt":[]}}\n'); p.stdin.flush()
lines = []
for l in p.stdout:
    lines.append(json.loads(l))
    if lines[-1].get("id") == 7:
        break
time.sleep(2.5)  # no keep-alives once the prompt has answered
p.stdin.close(); rest = p.stdout.read(); p.wait(5)
ticks = [o for o in lines if o.get("method") == "session/update"]
assert len(ticks) >= 2 and all(o["params"]["sessionId"] == "S1" and
       o["params"]["update"]["sessionUpdate"] == "agent_thought_chunk" for o in ticks), lines
assert b"session/update" not in rest, rest
print(f"keep-alive OK ({len(ticks)} ticks while waiting, none after)")
