"""No request hangs: retry chains stop at RETRY_BUDGET with a note, a client that left stops all work, and
probes give up waiting on a model that only thinks. Offline: assist is faked below the request gate."""
import json, pathlib, socket, sys, tempfile, threading, time, urllib.request
from http.server import ThreadingHTTPServer
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gemproxy as g

g.log = lambda *a: None
g.HERE = pathlib.Path(tempfile.mkdtemp())
g.CONFIG = g.HERE / "config.json"
g.discard = lambda name: None

# the gate itself
t = {"attempts": 0, "t0": time.monotonic()}
g.check_request(t, again=True)  # fresh request: fine
t["t0"] -= g.RETRY_BUDGET + 1
g.check_request(t)  # an attempt already streaming is never cut off
try:
    g.check_request(t, again=True)
    raise AssertionError("expected RequestDeadline")
except g.RequestDeadline:
    pass
try:
    g.check_request({"gone": lambda: True})
    raise AssertionError("expected ClientGone")
except g.ClientGone:
    pass
assert not issubclass(g.RequestDeadline, OSError)  # complete() retries OSError as a network drop
print("request gate ok")

# assist runs the gate before each attempt: a fake upstream that always errors with a retryable network error
real_call = g.call
attempts = []
def flaky_call(method, body, stream=False):
    if method == "widgetCreateSession":
        return {"session": {"name": "s"}}
    attempts.append(time.monotonic())
    raise ConnectionResetError(10054, "forcibly closed")
g.call = flaky_call
g.time.sleep = lambda s: None
g.TIMING.request = {"attempts": 0, "input_chars": 0, "t0": time.monotonic() - g.RETRY_BUDGET + 0.05}
threading.Event().wait(0.1)  # now past the budget: the first attempt runs, the retry is refused
try:
    g.complete("p", "gemini-4-carbon")
    raise AssertionError("expected RequestDeadline")
except g.RequestDeadline:
    assert len(attempts) == 1, attempts
g.TIMING.request = None
print("retries stop at the budget ok")

# end to end: a step whose retries run out of budget answers 200 with the note, and busy/inflight return to 0
srv = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
g.RETRY_BUDGET = 0  # every retry is past the budget
url = f"http://127.0.0.1:{srv.server_address[1]}/s/tag1/v1beta/models/gemini-4-carbon:generateContent"
b = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}
out = json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(b).encode(), {"content-type": "application/json"})))
assert out["candidates"][0]["content"]["parts"][0]["text"] == g.DEADLINE_NOTE, out
assert g.STATE["busy"] == 0 and not g.INFLIGHT, (g.STATE["busy"], g.INFLIGHT)
print("deadline answers with a note ok")

# end to end: the client leaves mid-request; the handler stops (no more attempts) and releases busy/inflight
g.RETRY_BUDGET = 600
attempts.clear()
started = threading.Event()
def slow_call(method, body, stream=False):
    if method == "widgetCreateSession":
        return {"session": {"name": "s"}}
    attempts.append(1)
    started.set()
    threading.Event().wait(0.3)
    raise ConnectionResetError(10054, "forcibly closed")
g.call = slow_call
host, port = srv.server_address
s = socket.create_connection((host, port))
data = json.dumps(b).encode()
s.sendall(b"POST /s/tag2/v1beta/models/gemini-4-carbon:generateContent HTTP/1.1\r\nHost: x\r\ncontent-type: application/json\r\n"
          + f"content-length: {len(data)}\r\n\r\n".encode() + data)
started.wait(5)
s.close()
deadline = time.time() + 10
while (g.STATE["busy"] or g.INFLIGHT) and time.time() < deadline:
    threading.Event().wait(0.05)
assert g.STATE["busy"] == 0 and not g.INFLIGHT and len(attempts) <= 2, (g.STATE["busy"], g.INFLIGHT, len(attempts))
print(f"client gone stops retrying after {len(attempts)} attempt(s) ok")
srv.shutdown()
g.call = real_call

# a probe on a model that only streams thinking passes after PROBE_PASS instead of waiting for STALL
def thinking_assist(prompt, model=None, files=(), tick=None, **kw):
    while True:
        threading.Event().wait(0.05)
        tick()  # a thinking frame
        yield from ()
g.assist = thinking_assist
g.PROBE_PASS = 0.3
t0 = time.time()
assert g.probe("p", "m") is True and time.time() - t0 < 2
print("thinking probe passes on time ok")

# a 4xx from Gemini Enterprise is not a network drop: no six retries with backoff
import io, urllib.error
g.assist = lambda *a, **k: (_ for _ in ()).throw(urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO()))
n = []
real_log = g.log
g.log = lambda m: n.append(m)
try:
    g.complete("p", "gemini-4-carbon")
    raise AssertionError("expected HTTPError")
except urllib.error.HTTPError:
    assert not any("retrying" in m for m in n), n
g.log = real_log
print("4xx fails fast ok")
