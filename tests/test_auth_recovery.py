"""Tests for AuthSignedOutError fail-fast, bounded SSO recovery, signed-out delete short-circuit, and reuse propagation."""
import queue
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gemproxy as g


def _make_bare_auth():
    a = g.Auth(headless=True, start=False)
    a.headers = {"authorization": "SAPISIDHASH old"}
    a.key = "k1"
    a.cookie = "SAPISID=abc"
    a._cookie_dirty = False
    a.gen = 1
    return a


def test_auth_get_failfast_and_atomic_snapshot():
    old_status = g.STATE["status"]
    old_grace = g.SIGNED_OUT_FAILFAST_S
    try:
        a = _make_bare_auth()
        a.ready.set()
        hdrs, key, gen = a.get(timeout=1, with_gen=True)
        assert hdrs["authorization"] == "SAPISIDHASH old" and hdrs["cookie"] == "SAPISID=abc"
        assert key == "k1" and gen == 1
        hdrs2, key2 = a.get(timeout=1)
        assert hdrs2["cookie"] == "SAPISID=abc" and key2 == "k1"

        # Signed-out fail-fast past grace window
        a.ready.clear()
        g.STATE["status"] = "signed_out"
        g.SIGNED_OUT_FAILFAST_S = 0.05
        a.signed_out_since = time.monotonic() - 0.1
        t0 = time.monotonic()
        try:
            a.get(timeout=5)
            raise AssertionError("expected AuthSignedOutError")
        except g.AuthSignedOutError:
            elapsed = time.monotonic() - t0
            assert elapsed < 0.5, f"expected fast fail, took {elapsed:.2f}s"
    finally:
        g.STATE["status"] = old_status
        g.SIGNED_OUT_FAILFAST_S = old_grace
    print("auth fail-fast and atomic snapshot OK")


def test_watch_bounded_sso_recovery():
    old_status = g.STATE["status"]
    old_init = g.SIGNED_OUT_RECOVERY_INITIAL_S
    old_backoff = g.SIGNED_OUT_RECOVERY_BACKOFF_S
    try:
        g.STATE["status"] = "starting"
        g.SIGNED_OUT_RECOVERY_INITIAL_S = 0.05
        g.SIGNED_OUT_RECOVERY_BACKOFF_S = 60.0
        a = _make_bare_auth()
        a.headers = None
        a.cookie = None

        class FakeReq:
            def __init__(self, url, headers):
                self.url = url
                self.headers = headers

        class FakePage:
            def __init__(self):
                self.url = "https://accounts.google.com/v3/signin?secret=123"
                self.handlers = {}
                self.gotos = []
                self.ticks = 0

            def on(self, evt, fn):
                self.handlers[evt] = fn

            def goto(self, url, **kw):
                self.gotos.append(url)
                if len(self.gotos) >= 2:
                    # Simulate silent SSO recovery on bounded goto
                    self.url = g.APP_URL
                    self.handlers["request"](FakeReq(
                        "https://us-discoveryengine.clients6.google.com/v1alpha/test?key=k2",
                        {"authorization": "SAPISIDHASH fresh", "x-goog-authuser": "0"},
                    ))

            def wait_for_timeout(self, ms):
                self.ticks += 1
                time.sleep(0.03)
                if self.ticks >= 8:
                    raise StopIteration("done")

            def content(self):
                return "user@purdue.edu"

        class FakeCtx:
            def __init__(self, page):
                self.pages = [page]

            def cookies(self, url):
                return [{"name": "SAPISID", "value": "xyz"}]

        page = FakePage()
        try:
            a._watch(FakeCtx(page))
        except StopIteration:
            pass
        assert len(page.gotos) == 2, f"expected initial goto + 1 bounded recovery goto, got {len(page.gotos)}"
        assert a.ready.is_set(), "expected Auth.ready to recover after bounded goto"
        assert g.STATE["status"] == "ready", g.STATE["status"]
    finally:
        g.STATE["status"] = old_status
        g.SIGNED_OUT_RECOVERY_INITIAL_S = old_init
        g.SIGNED_OUT_RECOVERY_BACKOFF_S = old_backoff
    print("bounded SSO recovery OK")


def test_delete_session_short_circuit_when_signed_out():
    old_status = g.STATE["status"]
    old_auth = g.AUTH
    old_call = g.call
    called = []
    try:
        g.AUTH = _make_bare_auth()
        g.AUTH.ready.clear()
        g.STATE["status"] = "signed_out"
        g.call = lambda *a, **k: called.append(a)
        sess = "projects/p/locations/us/collections/c/engines/e/sessions/test-so-1"
        with g.CREATED_LOCK:
            g.CREATED.add(sess)
        g.delete_session(sess)
        assert called == [], f"expected delete_session to skip call() while signed out, got {called}"
    finally:
        g.STATE["status"] = old_status
        g.AUTH = old_auth
        g.call = old_call
        with g.CREATED_LOCK:
            g.CREATED.discard("projects/p/locations/us/collections/c/engines/e/sessions/test-so-1")
    print("delete_session signed-out short-circuit OK")


def test_reuse_propagates_auth_signed_out():
    old_assist = g.assist
    old_cfg = g.load_config
    old_discard = g.discard
    discarded = []
    try:
        g.discard = lambda s: discarded.append(s)
        g.load_config = lambda: {**g.DEFAULTS, "reuse_sessions": True}
        body = {
            "contents": [
                {"role": "user", "parts": [{"text": "hi"}]},
                {"role": "model", "parts": [{"text": "hello"}]},
                {"role": "user", "parts": [{"text": "next"}]},
            ]
        }
        model = "gemini-4-neon"
        prev = {"contents": body["contents"][:1]}
        keys_prev = g.request_keys(prev, model)
        g.remember(prev, model, "projects/p/locations/us/collections/c/engines/e/sessions/re-so",
                   body["contents"][1], [], keys_prev)

        def fail_signed_out(*a, **k):
            raise g.AuthSignedOutError("Not signed in")

        g.assist = fail_signed_out
        keys = g.request_keys(body, model)
        try:
            g.reuse(body, model, keys)
            raise AssertionError("expected AuthSignedOutError to propagate out of reuse()")
        except g.AuthSignedOutError:
            pass
        assert discarded == [], f"warm session should be preserved on AuthSignedOutError, not discarded: {discarded}"
        with g.SESS_LOCK:
            assert len(g.SESSIONS) == 1, "warm session must remain in SESSIONS after AuthSignedOutError"
    finally:
        g.assist = old_assist
        g.load_config = old_cfg
        g.discard = old_discard
        with g.SESS_LOCK:
            g.SESSIONS.clear()
            g.COMPACT_SESSIONS.clear()
    print("reuse AuthSignedOutError propagation OK")


def test_do_post_memory_error_and_empty_exc_message():
    import http.client
    import json
    import threading
    from http.server import ThreadingHTTPServer

    srv = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
    srv.relay_mode = False
    srv.cfg_override = {**g.DEFAULTS, "max_concurrent_requests": 0, "early_thought_delay_s": 0}
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    old_loads = g.json.loads
    old_assist = g.assist
    try:
        # 1. json.loads raises MemoryError -> HTTP 503 + Retry-After: 5 (no dropped socket)
        def boom_loads(*a, **k):
            raise MemoryError()
        g.json.loads = boom_loads
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/v1beta/models/gemini-4-neon:generateContent", body=b'{"contents":[]}',
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = old_loads(resp.read())
        conn.close()
        assert resp.status == 503, f"expected 503 on MemoryError, got {resp.status}: {data}"
        assert resp.getheader("retry-after") == "5", f"missing retry-after: {resp.getheaders()}"
        assert data["error"]["status"] == "RESOURCE_EXHAUSTED"

        # 2. Upstream raises bare MemoryError() -> HTTP 502 with non-empty type name message
        g.json.loads = old_loads
        def boom_assist(*a, **k):
            raise MemoryError()
        g.assist = boom_assist
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/v1beta/models/gemini-4-neon:generateContent",
                     body=b'{"contents":[{"role":"user","parts":[{"text":"hi"}]}]}',
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = old_loads(resp.read())
        conn.close()
        assert resp.status == 502, f"expected 502, got {resp.status}: {data}"
        assert data["error"]["message"] == "MemoryError", f"expected MemoryError message, got {data}"

        # 3. Invalid/negative/oversized Content-Length and missing /debug/raw prompt return clean 400/413
        import socket as _sock
        for raw_req, expected_code in (
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: -1\r\n\r\n{}", b"400"),
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: abc\r\n\r\n{}", b"400"),
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 9999999999999999999999\r\n\r\n", b"413"),
        ):
            s = _sock.create_connection(("127.0.0.1", port), timeout=3)
            s.sendall(raw_req)
            head = s.recv(512)
            s.close()
            assert expected_code in head.splitlines()[0], f"expected {expected_code} for {raw_req!r}, got {head!r}"

        old_auth = g.AUTH
        g.AUTH = _make_bare_auth()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("POST", "/debug/raw", body=b"{}", headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            data = old_loads(resp.read())
            conn.close()
            assert resp.status == 400, f"expected 400 for /debug/raw missing prompt, got {resp.status}: {data}"
        finally:
            g.AUTH = old_auth
    finally:
        g.json.loads = old_loads
        g.assist = old_assist
        srv.shutdown()
        srv.server_close()
    print("do_POST MemoryError & empty-message error OK")


if __name__ == "__main__":
    test_auth_get_failfast_and_atomic_snapshot()
    test_watch_bounded_sso_recovery()
    test_delete_session_short_circuit_when_signed_out()
    test_reuse_propagates_auth_signed_out()
    test_do_post_memory_error_and_empty_exc_message()
    print("all auth recovery checks passed")
