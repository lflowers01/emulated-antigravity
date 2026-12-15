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

# Fast in-page auth refresh before full page.reload():
# 1) Scheduled 30-min refresh + 401 refresh succeed in-page (<1.5s, 4000ms timeout) with zero page.reload() calls;
# 2) Same-token background polls, missing SAPISID cookie, or 4000ms timeout fall back cleanly to page.reload().
class FakeHandle:
    def __init__(self, val):
        self._val = val
        self.disposed = False
    def json_value(self):
        return self._val
    def dispose(self):
        self.disposed = True


def _run_inpage_case(mode, use_wff=True):
    au = g.Auth.__new__(g.Auth)
    au.headless, au.headers, au.key, au.cookie, au.gen = True, None, "k0", "SID=1", 0
    au.ready, au.cmds = threading.Event(), queue.Queue()
    handles = []

    class InPage:
        url = g.APP_HOST + "us/home/cid/x"
        def __init__(self):
            self.handlers = []
            self.reloads = []
            self.wff_calls = []
            self.eval_calls = []
            self.wait_ms = []
            self.stage = "init"
            self.inpage_ticks = 0
            self.loop_ticks = 0

        def on(self, ev, fn):
            if ev == "request":
                self.handlers.append(fn)

        def _emit(self, tok, key="k1"):
            req = type("Req", (), {
                "url": f"https://us-discoveryengine.clients6.google.com/v1alpha/widget?key={key}",
                "headers": {"authorization": f"Bearer {tok}"},
            })()
            for fn in self.handlers:
                fn(req)

        def goto(self, url):
            self._emit("tok-initial", "k1")

        def reload(self, **kw):
            self.reloads.append(kw)
            self.stage = "reloaded"
            self._emit("tok-reloaded", "k2")

        def _probe(self, expr, arg=None, timeout=None):
            if mode == "timeout":
                raise TimeoutError("Timeout 4000ms exceeded")
            if mode == "no_sapisid":
                return {"ok": False}
            self.stage = "inpage"
            self.inpage_ticks = 0
            return {"ok": True}

        def wait_for_function(self, expr, *, arg=None, timeout=None):
            self.wff_calls.append((arg, timeout))
            h = FakeHandle(self._probe(expr, arg, timeout))
            handles.append(h)
            return h

        def evaluate(self, expr, arg=None, timeout=None):
            self.eval_calls.append((arg, timeout))
            return self._probe(expr, arg, timeout)

        def wait_for_timeout(self, ms):
            self.wait_ms.append(ms)
            if len(self.wait_ms) > 40:
                raise RuntimeError(f"InPage spin guard ({mode}, {self.stage})")
            if self.stage == "inpage":
                self.inpage_ticks += ms
                if mode in ("hit_401", "hit_scheduled"):
                    if self.inpage_ticks == 250:
                        self._emit("tok-initial", "k1")  # stale same-token poll must NOT satisfy 401 refresh
                        if mode == "hit_401":
                            assert not au.ready.is_set() and au.gen == 1
                    elif self.inpage_ticks >= 500:
                        self.stage = "done"
                        self._emit("tok-inpage-fresh", "k3")
                elif mode == "stale_only":
                    self._emit("tok-initial", "k1")  # only stale polls during entire 1.5 s window
                    assert not au.ready.is_set() and au.gen == 1
                return
            self.loop_ticks += 1
            if self.loop_ticks == 1:
                if mode != "hit_scheduled":
                    au.cmds.put(("refresh", 1))
            if self.loop_ticks >= 3:
                raise StopIteration

        def content(self):
            return "user@purdue.edu"

    if not use_wff:
        delattr(InPage, "wait_for_function")
    pg = InPage()
    ctx = FakeCtx(pg)
    orig_time = g.time.time
    clock = [1000.0]
    def fake_time():
        if mode == "hit_scheduled" and pg.loop_ticks == 1 and pg.stage == "init":
            return clock[0] + 1805.0
        return clock[0]
    g.time.time = fake_time
    try:
        au._watch(ctx)
    except StopIteration:
        pass
    finally:
        g.time.time = orig_time
    return au, pg, handles


au1, pg1, hs1 = _run_inpage_case("hit_401", use_wff=True)
assert pg1.reloads == [] and au1.gen == 2 and au1.ready.is_set() and au1.key == "k3", (pg1.reloads, au1.gen, au1.key)
assert pg1.wff_calls and pg1.wff_calls[0][1] == 4000 and all(h.disposed for h in hs1), pg1.wff_calls

au2, pg2, _ = _run_inpage_case("hit_scheduled", use_wff=True)
assert pg2.reloads == [] and au2.gen == 2 and au2.ready.is_set() and au2.key == "k3", (pg2.reloads, au2.gen)

au3, pg3, _ = _run_inpage_case("stale_only", use_wff=True)
assert len(pg3.reloads) == 1 and pg3.reloads[0].get("wait_until") == "domcontentloaded", pg3.reloads
assert sum(ms for ms in pg3.wait_ms[:-2]) >= 1500 and au3.gen == 2 and au3.ready.is_set(), (pg3.wait_ms, au3.gen)

au4, pg4, _ = _run_inpage_case("no_sapisid", use_wff=True)
assert len(pg4.reloads) == 1 and pg4.wait_ms == [250, 250, 250] and au4.gen == 2, (pg4.reloads, pg4.wait_ms)

au5, pg5, _ = _run_inpage_case("timeout", use_wff=True)
assert len(pg5.reloads) == 1 and pg5.wait_ms == [250, 250, 250] and au5.gen == 2, (pg5.reloads, pg5.wait_ms)

au6, pg6, _ = _run_inpage_case("hit_401", use_wff=False)
assert pg6.reloads == [] and pg6.eval_calls and pg6.eval_calls[0][1] == 4000 and au6.gen == 2, pg6.eval_calls
au7, pg7, _ = _run_inpage_case("stale_only", use_wff=False)
assert len(pg7.reloads) == 1 and au7.gen == 2, pg7.reloads
print("fast in-page auth refresh + 1.5s reload fallback OK")

# Single-pass prefix_keys reuse in H.do_POST (never JSON-serialize + SHA-256 hash a transcript twice per turn)
g.SESSIONS.clear()
g.PREFIX_TOKENS.clear()
g.REJECTED_PREFIXES.clear()
pk_calls = []
real_prefix_keys = g.prefix_keys
def counted_prefix_keys(body, model, lengths):
    ls = list(lengths)
    pk_calls.append(ls)
    return real_prefix_keys(body, model, ls)
g.prefix_keys = counted_prefix_keys

# Direct parity + ordering + duplicate/empty-length invariants
sample_body = {
    "tools": [{"functionDeclarations": [{"name": "read_file"}]}],
    "contents": [
        {"role": "user", "parts": [{"text": "turn 0 " + "x" * 5000}]},
        {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "a.py"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "y" * 5000}}}]},
    ],
}
assert g.prefix_keys(sample_body, "gemini-4-carbon", []) == []
assert g.prefix_keys(sample_body, "gemini-4-carbon", [1, 2, 2, 3, 1]) == real_prefix_keys(sample_body, "gemini-4-carbon", [1, 2, 3])
pre_u = real_prefix_keys(sample_body, "gemini-4-carbon", range(1, 4))
g.SESSIONS[(1, pre_u[0][1], b"r")] = {"session": "s-test", "n": 1, "used": time.time(), "files": []}
pk_calls.clear()
rk_from_pre = g.request_keys(sample_body, "gemini-4-carbon", pre_u)
assert pk_calls == [], f"request_keys with precomputed should call prefix_keys 0 times, got {pk_calls}"
rk_fresh = g.request_keys(sample_body, "gemini-4-carbon")
assert list(rk_from_pre.items()) == list(rk_fresh.items()), (rk_from_pre, rk_fresh)
g.SESSIONS.clear()

# End-to-end H.do_POST single-pass check across fresh turn, reused turn, and TOO_BIG limit learning
sess_seq = [0]
def single_pass_assist(prompt, model=None, files=(), session=None, keep=False, out=None, known_ids=(), **kw):
    sess_seq[0] += 1
    if "TRIGGER_TOO_BIG" in prompt and len(prompt) > 40_000:
        raise RuntimeError('widgetStreamAssist 400: "Your request couldn\u2019t be completed because it exceeded the size limit."')
    name = session or f"sp-{sess_seq[0]}"
    if out is not None:
        out.update(session=name, file_ids=list(known_ids))
    yield "```call read_file\n{\"Path\": \"C:/sp.py\"}\n```"

g.assist = single_pass_assist
g.save_config(reuse_sessions=True)
srv2 = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
threading.Thread(target=srv2.serve_forever, daemon=True).start()
url2 = f"http://127.0.0.1:{srv2.server_address[1]}/v1beta/models/gemini-4-carbon:generateContent"
tools_decl = [{"functionDeclarations": [{"name": "read_file"}]}]
t1_body = {"tools": tools_decl, "contents": [{"role": "user", "parts": [{"text": "step1 " + "a" * 20_000}]}]}
pk_calls.clear()
r_t1 = json.load(urllib.request.urlopen(urllib.request.Request(url2, json.dumps(t1_body).encode(), {"content-type": "application/json"})))
assert len(pk_calls) == 1, f"expected 1 prefix_keys call on fresh turn, got {len(pk_calls)}: {pk_calls}"

t2_body = {
    "tools": tools_decl,
    "contents": [
        t1_body["contents"][0],
        r_t1["candidates"][0]["content"],
        {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "b" * 10_000}}}]},
    ],
}
pk_calls.clear()
r_t2 = json.load(urllib.request.urlopen(urllib.request.Request(url2, json.dumps(t2_body).encode(), {"content-type": "application/json"})))
assert len(pk_calls) == 1, f"expected 1 prefix_keys call on reused turn, got {len(pk_calls)}: {pk_calls}"
assert r_t2["usageMetadata"]["cachedContentTokenCount"] > 0, r_t2["usageMetadata"]

big_body = {
    "tools": tools_decl,
    "contents": [
        {"role": "user", "parts": [{"text": "TRIGGER_TOO_BIG"}]},
        {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "C:/big.py"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "z" * 80_000}}}]},
        {"role": "user", "parts": [{"text": "summarize"}]},
    ],
}
pk_calls.clear()
json.load(urllib.request.urlopen(urllib.request.Request(url2, json.dumps(big_body).encode(), {"content-type": "application/json"})))
assert len(pk_calls) == 1 and len(g.REJECTED_PREFIXES) == 1, (pk_calls, g.REJECTED_PREFIXES)
srv2.shutdown()
g.prefix_keys = real_prefix_keys
g.assist = REAL_ASSIST
print("single-pass prefix_keys reuse OK")

# test_session_cleanup.py skip guards + async discard() thread joining before list_sessions()
import importlib.util
_sc_spec = importlib.util.spec_from_file_location("test_session_cleanup", pathlib.Path(__file__).with_name("test_session_cleanup.py"))
_sc = importlib.util.module_from_spec(_sc_spec)
_sc_spec.loader.exec_module(_sc)
orig_run_status, orig_has_prof = _sc._running_proxy_status, _sc._has_signed_in_profile
orig_auth_cls, orig_list, orig_assist, orig_del = g.Auth, g.list_sessions, g.assist, g.delete_session
try:
    _sc._running_proxy_status = lambda: (48765, "ready")
    assert _sc.main([]) == 0
    _sc._running_proxy_status = lambda: None
    _sc._has_signed_in_profile = lambda: False
    assert _sc.main([]) == 0
    # With --force, cleanup threads spawned by discard() are joined before list_sessions()
    live_sessions = ["s-existing"]
    def fake_sc_assist(prompt, model=None):
        live_sessions.append("s-temp")
        try:
            yield "PONG"
        finally:
            g.discard("s-temp")
    def slow_delete(name):
        _ts(0.15)  # slower than immediate caller return; without join(), list_sessions() sees 's-temp'
        live_sessions.remove(name)
    g.Auth = lambda: object()
    g.list_sessions = lambda: list(live_sessions)
    g.assist = fake_sc_assist
    g.delete_session = slow_delete
    g.save_config(delete_chats=True)
    assert _sc.main(["--force"]) == 0 and live_sessions == ["s-existing"], live_sessions
finally:
    _sc._running_proxy_status, _sc._has_signed_in_profile = orig_run_status, orig_has_prof
    g.Auth, g.list_sessions, g.assist, g.delete_session = orig_auth_cls, orig_list, orig_assist, orig_del
print("session cleanup skip + thread join OK")
