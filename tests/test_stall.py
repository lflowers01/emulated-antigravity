"""A stream that goes silent is dropped after STALL seconds and retried, not left hanging."""
import sys, os, threading, time, http.server
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gemproxy as g

class Slow(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(200); self.end_headers()
        self.wfile.write(b'[{"x":1},'); self.wfile.flush(); time.sleep(3)  # then silence
    def log_message(self, *a): pass

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
threading.Thread(target=srv.serve_forever, daemon=True).start()
g.API, g.STALL = f"http://127.0.0.1:{srv.server_port}", 1
g.AUTH = type("A", (), {"gen": 0, "get": lambda self: ({}, "k")})()
t = time.time()
try:
    list(g.iter_json_array(g.call("m", {}, stream=True)))
    raise AssertionError("should have timed out")
except OSError as e:  # complete() retries OSError
    assert isinstance(e, TimeoutError) and time.time() - t < 2.5, (e, time.time() - t)
print("stalled stream dropped OK")
