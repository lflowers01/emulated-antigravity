"""No request hangs: retry chains stop at RETRY_BUDGET with a note, a client that left stops all work, and
probes give up waiting on a model that only thinks. Offline: assist is faked below the request gate."""
import json, pathlib, socket, sys, tempfile, threading, time, urllib.request
from http.server import ThreadingHTTPServer
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gemproxy as g
REAL_ASSIST = g.assist  # some checks below swap in fakes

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


# many requests hitting one expired token ask for one reload, not one each (each reload paused every request),
# and every one of them waits for the NEW headers before retrying (a retry on the old ones failed the step)
a = g.Auth.__new__(g.Auth)  # no browser thread
a.cmds, a.ready = g.queue.Queue(), threading.Event()
waits = []
def fake_page_reload_later(s):  # the browser thread: new headers arrive while the requests wait
    waits.append(s)
    if len(waits) == 3:
        a.gen += 1
_ts = g.time.sleep
g.time.sleep = fake_page_reload_later
a.refresh(0)
assert a.cmds.qsize() == 1 and a.gen == 1 and len(waits) == 3, (a.cmds.qsize(), a.gen, waits)
for _ in range(20):  # 401s on generation-0 headers after the reload: newer headers exist, nothing to do
    a.refresh(0)
assert a.cmds.qsize() == 1 and len(waits) == 3
# the browser thread drops a stale request for a reload (headers newer than the 401's) instead of reloading
assert ("refresh", 0)[1] < a.gen
g.time.sleep = _ts
print("auth refresh coalesced OK")

# 20 requests got a 401 on the same headers while the reloaded page takes over a second to send new ones: one
# reload, not 20 back to back (each reload aborted the page before it could send the new headers)
import queue
a = g.Auth.__new__(g.Auth)
a.headless = True
a.headers = {"authorization": "Bearer expired"}
a.key = "k"
a.cookie = "SID=1"
a.gen = 1
a.ready = threading.Event()
a.ready.set()
a.cmds = queue.Queue()
g.STATE["status"] = "ready"
_status = g.STATE["status"]

class FakeReq:
    url = "https://us-discoveryengine.clients6.google.com/v1alpha/widget?key=k2"
    headers = {"authorization": "Bearer fresh"}

class FakePage:
    def __init__(self):
        self.url = g.APP_HOST + "us/home/cid/x"
        self.handlers = []
        self.reloads = 0
        self.last_reload_at = None
        self.xhr_fired_for_reload = 0
        self.ticks = 0
    def on(self, ev, fn):
        self.handlers.append(fn)
    def goto(self, url):
        self.last_reload_at = self.ticks
        self.xhr_fired_for_reload = 1
        for fn in self.handlers:
            fn(FakeReq())
        # Token expires later while a.gen == 2; 20 in-flight requests all hit 401 and call refresh(2)
        for _ in range(20):
            if a.gen <= 2:
                a.cmds.put(("refresh", 2))
    def reload(self):
        self.reloads += 1
        self.last_reload_at = self.ticks
        self.xhr_fired_for_reload = 0
    def wait_for_timeout(self, ms):
        self.ticks += ms
        if self.last_reload_at is not None and not self.xhr_fired_for_reload and (self.ticks - self.last_reload_at) >= 1200:
            self.xhr_fired_for_reload = 1
            for fn in self.handlers:
                fn(FakeReq())
        if self.ticks >= 25_000:
            raise StopIteration("end watch")
    def content(self):
        return "user@purdue.edu"

class FakeCtx:
    def __init__(self, page):
        self.pages = [page]
    def cookies(self, api):
        return [{"name": "SID", "value": "1"}]

fp = FakePage()
fctx = FakeCtx(fp)
try:
    a._watch(fctx)
except StopIteration:
    pass
assert fp.reloads == 1, fp.reloads
print("401 storm: one reload OK")

# a probe that fails at once while the other is still running must not spin the CPU waiting for it
import concurrent.futures
calls = [0]
def slow_or_fail(sub, stop=None):
    if sub == ["a"]:
        raise RuntimeError("widgetStreamAssist 503: unavailable")
    _ts(0.3)
    return True
with concurrent.futures.ThreadPoolExecutor(4) as pool:
    assert g.pick_half(pool, [], slow_or_fail, lambda: calls.__setitem__(0, calls[0] + 1), [], ["a"], ["b"]) == (["b"], [])
assert calls[0] < 5, calls[0]
print("no spin on a failed probe OK")

# the page's own polls resend the same token: that is not "new headers", so a 401 on it still reloads; and a burst
# of stale refresh requests is handled in one pass, not 0.5 s each
b = g.Auth.__new__(g.Auth)
b.headless, b.headers, b.key, b.cookie, b.gen = True, None, "k", "", 0
b.ready, b.cmds = threading.Event(), queue.Queue()
class Poll:
    url = "https://us-discoveryengine.clients6.google.com/v1alpha/x?key=k"
    headers = {"authorization": "Bearer same"}
class PollPage:
    url = g.APP_HOST + "us/home"
    def __init__(self): self.h, self.ticks, self.reloads = [], 0, 0
    def on(self, ev, fn): self.h.append(fn)
    def goto(self, url): [fn(Poll()) for fn in self.h]
    def reload(self): self.reloads += 1
    def wait_for_timeout(self, ms):
        self.ticks += 1
        [fn(Poll()) for fn in self.h]  # background poll, same token
        if self.ticks == 3:
            for _ in range(125):
                b.cmds.put(("refresh", 0))  # stale: a reload for gen 0 is asked 125 times
            b.cmds.put(("refresh", 1))
        if self.ticks >= 6:
            raise StopIteration
    def content(self): return ""
class PollCtx:
    def __init__(self, page): self.pages = [page]
    def cookies(self, api): return [{"name": "SID", "value": "1"}]
pp = PollPage()
try:
    b._watch(PollCtx(pp))
except StopIteration:
    pass
assert pp.reloads == 1, pp.reloads  # one reload for the whole burst, on the tick it arrived
assert b.cmds.empty() and b.gen == 2, (b.cmds.qsize(), b.gen)  # polls didn't bump gen; the reload's headers did
print("same-token polls and refresh bursts OK")

# 4 files uploaded in parallel on an expired token: deterministic Barrier + Event proof (one reload, gen==2)
class Done:
    def __init__(self): self.done = False
    def read1(self, n):
        if self.done: return b""
        self.done = True
        return b"[]"
    def close(self): pass

saved = g.AUTH, g._upload, g.call
all_started = threading.Barrier(4, timeout=5)
reloaded_to_2 = threading.Event()

class DetAuth:
    def __init__(self):
        self.gen, self.reloads, self.calls, self.lock = 1, 0, [], threading.Lock()
    def get(self, timeout=90):
        with self.lock:
            gen = self.gen
        return {"authorization": f"Bearer tok-{gen}"}, "k"
    def refresh(self, gen):
        with self.lock:
            self.calls.append(gen)
            if self.gen > gen:
                return
            self.reloads += 1
            self.gen += 1
            if self.gen == 2:
                reloaded_to_2.set()

g.AUTH = DetAuth()
def det_upload(session, name, data, mime, headers, key):
    if headers["authorization"] == "Bearer tok-1":
        all_started.wait()
        if name != "f0":
            assert reloaded_to_2.wait(timeout=5)
        raise urllib.error.HTTPError("http://x", 401, "Unauthorized", {}, None)
    return "fid-" + name
g._upload = det_upload
g.call = lambda method, body, stream=False: {"session": {"name": "s1"}} if method == "widgetCreateSession" else Done()
list(REAL_ASSIST("hi", files=[(f"f{i}", b"abc", "text/plain") for i in range(4)], keep=True))
assert g.AUTH.reloads == 1 and g.AUTH.gen == 2 and g.AUTH.calls == [1, 1, 1, 1], (g.AUTH.reloads, g.AUTH.gen, g.AUTH.calls)

# generation-advance race during upload AUTH.get(): reading gen AFTER AUTH.get() triggers the needed reload
in_get, gen_bumped = threading.Event(), threading.Event()
class RaceAuth:
    def __init__(self):
        self.gen, self.reloads, self.calls, self.gets, self.lock = 1, 0, [], 0, threading.Lock()
    def get(self, timeout=90):
        with self.lock:
            self.gets += 1
            first = self.gets == 1
        if first:
            in_get.set()
            assert gen_bumped.wait(timeout=5)
        with self.lock:
            gen = self.gen
        return {"authorization": f"Bearer tok-{gen}"}, "k"
    def refresh(self, gen):
        with self.lock:
            self.calls.append(gen)
            if self.gen > gen:
                return
            self.reloads += 1
            self.gen += 1

g.AUTH = RaceAuth()
seen_tokens = []
def race_upload(session, name, data, mime, headers, key):
    seen_tokens.append(headers["authorization"])
    if headers["authorization"] != "Bearer tok-3":
        raise urllib.error.HTTPError("http://x", 401, "Unauthorized", {}, None)
    return "fid-" + name
g._upload = race_upload
def _bump():
    assert in_get.wait(timeout=5)
    with g.AUTH.lock:
        g.AUTH.gen = 2
    gen_bumped.set()
bt = threading.Thread(target=_bump, daemon=True)
bt.start()
list(REAL_ASSIST("hi", files=[("f0", b"abc", "text/plain")], keep=True))
bt.join(timeout=5)
assert g.AUTH.reloads == 1 and g.AUTH.gen == 3 and seen_tokens == ["Bearer tok-2", "Bearer tok-3"], (g.AUTH.reloads, seen_tokens)

# an upload that fails outright (network): the chat assist() just created is deleted, not left in the Recent list
gone = []
saved_discard = g.discard
g.discard = gone.append
def broken(*a):
    raise urllib.error.URLError("reset")
g._upload = broken
try:
    list(REAL_ASSIST("hi", files=[("f1", b"abc", "text/plain")]))
    raise AssertionError("upload failure was swallowed")
except urllib.error.URLError:
    pass
assert gone == ["s1"], gone
g.discard = saved_discard
g.AUTH, g._upload, g.call = saved

# headless Auth._watch blocks image/media/font routes and only fetches cookies on dirty events
c = g.Auth.__new__(g.Auth)
c.headless, c.headers, c.key, c.cookie, c.gen = True, None, "k", None, 0
c.ready, c.cmds = threading.Event(), queue.Queue()
cookie_fetches, route_decisions = [0], []
class RoutePage:
    url = g.APP_HOST + "us/home"
    main_frame = object()
    def __init__(self):
        self.ev, self.ticks, self.route_fn = {}, 0, None
    def route(self, pat, fn):
        self.route_fn = fn
    def on(self, ev, fn):
        self.ev.setdefault(ev, []).append(fn)
    def goto(self, url):
        for rtype in ("image", "font", "media", "script", "xhr"):
            act = []
            r = type("R", (), {"request": type("Q", (), {"resource_type": rtype})(),
                               "abort": lambda _s, a=act: a.append("abort"),
                               "continue_": lambda _s, a=act: a.append("cont")})()
            if self.route_fn:
                self.route_fn(r)
            route_decisions.append((rtype, act[0] if act else "none"))
        for fn in self.ev.get("request", ()):
            fn(FakeReq())
    def reload(self, **kw): pass
    def wait_for_timeout(self, ms):
        self.ticks += 1
        if self.ticks == 4:
            for fn in self.ev.get("response", ()):
                fn(type("Resp", (), {"headers": {"Set-Cookie": "SID=2"}})())
        if self.ticks >= 6:
            raise StopIteration
    def content(self): return ""
class RouteCtx:
    def __init__(self, p): self.pages = [p]
    def cookies(self, api):
        cookie_fetches[0] += 1
        return [{"name": "SID", "value": str(cookie_fetches[0])}]
rp = RoutePage()
try:
    c._watch(RouteCtx(rp))
except StopIteration:
    pass
assert route_decisions == [("image", "abort"), ("font", "abort"), ("media", "abort"), ("script", "cont"), ("xhr", "cont")], route_decisions
assert cookie_fetches[0] == 2 and c.cookie == "SID=2", (cookie_fetches[0], c.cookie)
print("parallel upload 401s, gen-advance race, failed-upload cleanup, and headless route/cookie_dirty OK")
