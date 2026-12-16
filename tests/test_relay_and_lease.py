"""Tests for fail-closed bind, remote bearer auth, loopback admin isolation, relay mode, and account lease."""
import http.client
import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gemproxy as g


class _RemoteH(g.H):
    """Simulate a non-loopback remote caller (e.g. Tailscale 100.x.y.z)."""

    def _is_loopback(self):
        return False


def test_validate_bind_config():
    assert g._validate_bind_config({"bind_host": "127.0.0.1", "relay_token": None}) == "127.0.0.1"
    try:
        g._validate_bind_config({"bind_host": "100.64.0.1", "relay_token": None})
        raise AssertionError("expected RuntimeError for non-loopback without token")
    except RuntimeError:
        pass
    try:
        g._validate_bind_config({"bind_host": "100.64.0.1", "relay_token": "short"})
        raise AssertionError("expected RuntimeError for short token")
    except RuntimeError:
        pass
    tok = "a" * 32
    assert g._validate_bind_config({"bind_host": "100.64.0.1", "relay_token": tok}) == "100.64.0.1"
    print("validate_bind_config OK")


def test_remote_auth_and_admin_isolation():
    tok = "relay-secret-token-0123456789abcdef"
    old_cfg = g.load_config
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _RemoteH)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        g.load_config = lambda: {**g.DEFAULTS, "relay_token": tok, "upstream_url": None}

        # Missing token -> 401
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/health")
        r = c.getresponse()
        assert r.status == 401, r.status
        r.read()

        # Wrong token -> 401
        c.request("GET", "/health", headers={"Authorization": "Bearer wrong-token"})
        r = c.getresponse()
        assert r.status == 401, r.status
        r.read()

        # Valid Bearer token -> 200 with dir & app_url redacted
        c.request("GET", "/health", headers={"Authorization": f"Bearer {tok}"})
        r = c.getresponse()
        assert r.status == 200, r.status
        data = json.loads(r.read().decode())
        assert "dir" not in data and "app_url" not in data, data

        # Valid x-goog-api-key header -> 200
        c.request("GET", "/v1beta/models", headers={"x-goog-api-key": tok})
        r = c.getresponse()
        assert r.status == 200, r.status
        r.read()

        # Admin routes blocked with 403 even with valid token
        for admin_path in ("/shutdown", "/browser", "/debug/raw"):
            c.request("POST", admin_path, body=b"{}",
                      headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
            r = c.getresponse()
            assert r.status == 403, (admin_path, r.status)
            r.read()
        c.close()
    finally:
        srv.shutdown()
        srv.server_close()
        g.load_config = old_cfg
    print("remote auth and admin isolation OK")


def test_tailscale_serve_proxy_headers_enforce_auth():
    tok = "relay-secret-token-tailscale-01234567"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
    port = srv.server_address[1]
    srv.cfg_override = {**g.DEFAULTS, "relay_token": tok, "upstream_url": None}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        # Loopback WITH X-Forwarded-For or Tailscale-User-Login must require relay_token
        c.request("GET", "/health", headers={"X-Forwarded-For": "100.64.0.9"})
        r = c.getresponse()
        assert r.status == 401, r.status
        r.read()

        c.request("GET", "/health", headers={"Tailscale-User-Login": "peer@example.com",
                                             "Authorization": f"Bearer {tok}"})
        r = c.getresponse()
        assert r.status == 200, r.status
        h = json.loads(r.read().decode())
        assert "dir" not in h and "app_url" not in h, h

        # Admin route rejected with 403 over reverse-proxy loopback even with valid token
        c.request("POST", "/shutdown", body=b"{}",
                  headers={"X-Forwarded-For": "100.64.0.9", "Authorization": f"Bearer {tok}",
                           "Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 403, r.status
        r.read()
        c.close()
    finally:
        srv.shutdown()
        srv.server_close()
    print("tailscale serve proxy-header auth enforcement OK")


def test_relay_mode_passthrough_and_sse():
    tok = "relay-secret-token-fedcba9876543210"
    old_assist = g.assist
    old_delay = os.environ.get("GEMPROXY_EARLY_THOUGHT_DELAY_S")
    os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "0"

    primary = ThreadingHTTPServer(("127.0.0.1", 0), _RemoteH)
    p_port = primary.server_address[1]
    primary.cfg_override = {**g.DEFAULTS, "relay_token": tok, "upstream_url": None}
    threading.Thread(target=primary.serve_forever, daemon=True).start()

    relay = ThreadingHTTPServer(("127.0.0.1", 0), g.RelayHandler)
    r_port = relay.server_address[1]
    relay.cfg_override = {**g.DEFAULTS, "relay_token": tok, "upstream_url": f"http://127.0.0.1:{p_port}"}
    threading.Thread(target=relay.serve_forever, daemon=True).start()

    try:
        def fake_assist(*a, **kw):
            yield "relay hello world"

        g.assist = fake_assist

        c = http.client.HTTPConnection("127.0.0.1", r_port, timeout=10)
        c.request("GET", "/health")
        r = c.getresponse()
        assert r.status == 200, r.status
        h = json.loads(r.read().decode())
        assert h.get("mode") == "relay" and h.get("upstream") == f"http://127.0.0.1:{p_port}", h

        body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "say hi"}]}]}).encode()
        c.request("POST", "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse", body=body,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 200, r.status
        raw = r.read().decode()
        assert "relay hello world" in raw, raw

        # Relay rejects local /browser and /debug/raw with 400
        for rpath in ("/browser", "/debug/raw"):
            c.request("POST", rpath, body=b"{}", headers={"Content-Type": "application/json"})
            r = c.getresponse()
            assert r.status == 400, (rpath, r.status)
            r.read()
        # POST /health is not misclassified as GET /health
        c.request("POST", "/health", body=b"{}", headers={"Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 404, r.status
        r.read()
        c.close()

        # Relay blocks URL authority injection and HTTP framing smuggling
        import socket as _sock
        for raw_req, expect in (
            (b"GET @127.0.0.1:9999/pwn HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", b"400"),
            (b"GET .attacker.tld/pwn HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", b"400"),
            (b"GET :9999/pwn HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", b"400"),
            (b"GET /health#frag HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", b"400"),
            (b"GET //evil.tld/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", b"400"),
            (b"GET /v1beta//models HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", b"400"),
            (b"GET /%2e%2e/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", b"400"),
            (b"GET /../health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", b"400"),
            (b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 5\r\n\r\nhello", b"400"),
            (b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n", b"411"),
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: +2\r\n\r\n{}", b"400"),
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 0_2\r\n\r\n{}", b"400"),
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: " + b"9" * 5000 + b"\r\n\r\n", b"413"),
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n", b"411"),
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\nContent-Length: 2\r\n\r\n{}", b"400"),
            (b"POST /v1beta/models/gemini-4-neon:generateContent HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}", b"400"),
        ):
            s = _sock.create_connection(("127.0.0.1", r_port), timeout=5)
            s.sendall(raw_req)
            head = s.recv(512)
            s.close()
            assert expect in head.splitlines()[0], (raw_req, head)
    finally:
        relay.shutdown()
        relay.server_close()
        primary.shutdown()
        primary.server_close()
        g.assist = old_assist
        if old_delay is None:
            os.environ.pop("GEMPROXY_EARLY_THOUGHT_DELAY_S", None)
        else:
            os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = old_delay
    print("relay mode passthrough + SSE OK")


def test_concurrency_backpressure():
    old_assist = g.assist
    old_delay = os.environ.get("GEMPROXY_EARLY_THOUGHT_DELAY_S")
    os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "0"
    gate = threading.Event()
    entered = threading.Event()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
    port = srv.server_address[1]
    srv.cfg_override = {**g.DEFAULTS, "max_concurrent_requests": 1, "max_queue_wait_s": 0.15, "reuse_sessions": False}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        def slow_assist(*a, **kw):
            entered.set()
            gate.wait(timeout=5)
            yield "done"

        g.assist = slow_assist
        body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}).encode()

        res1 = []
        def worker1():
            c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c1.request("POST", "/v1beta/models/gemini-4-neon:generateContent", body=body,
                       headers={"Content-Type": "application/json"})
            r1 = c1.getresponse()
            res1.append(r1.status)
            r1.read()
            c1.close()

        t1 = threading.Thread(target=worker1)
        t1.start()
        assert entered.wait(timeout=3), "first request did not enter assist"

        # Second request exceeds max_queue_wait_s -> 503 with Retry-After
        c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c2.request("POST", "/v1beta/models/gemini-4-neon:generateContent", body=body,
                   headers={"Content-Type": "application/json"})
        r2 = c2.getresponse()
        assert r2.status == 503, r2.status
        assert r2.getheader("Retry-After") == "5"
        r2.read()
        c2.close()

        gate.set()
        t1.join(timeout=5)
        assert res1 == [200], res1

        # Malformed nested JSON must not leak concurrency slot or STATE["busy"]
        c3 = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        bad_body = json.dumps({"systemInstruction": "not-a-dict", "contents": ["not-a-dict"]}).encode()
        c3.request("POST", "/v1beta/models/gemini-4-neon:generateContent", body=bad_body,
                   headers={"Content-Type": "application/json"})
        r3 = c3.getresponse()
        r3.read()
        assert r3.status in (200, 400, 502), r3.status
        assert g.STATE["busy"] == 0, g.STATE["busy"]
        assert g._CONC_ACTIVE == 0, g._CONC_ACTIVE
        c3.close()
    finally:
        gate.set()
        srv.shutdown()
        srv.server_close()
        g.assist = old_assist
        if old_delay is None:
            os.environ.pop("GEMPROXY_EARLY_THOUGHT_DELAY_S", None)
        else:
            os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = old_delay
    print("concurrency back-pressure OK")


def test_account_lease_mutual_exclusion():
    old_dir = os.environ.get("GEMPROXY_LEASE_DIR")
    with tempfile.TemporaryDirectory() as td:
        os.environ["GEMPROXY_LEASE_DIR"] = td
        try:
            l1 = g._AccountLease("cid-test-1", meta={"cmd": "serve"})
            l2 = g._AccountLease("cid-test-1", meta={"cmd": "serve"})
            try:
                ok1, _ = l1.acquire()
                assert ok1, "first lease acquire must succeed"
                ok2, owner = l2.acquire()
                assert not ok2, "second concurrent lease acquire must fail"
                assert str(os.getpid()) in owner, owner
                l1.release()
                ok3, _ = l2.acquire()
                assert ok3, "lease acquire after release must succeed"
            finally:
                l1.release()
                l2.release()
        finally:
            if old_dir is None:
                os.environ.pop("GEMPROXY_LEASE_DIR", None)
            else:
                os.environ["GEMPROXY_LEASE_DIR"] = old_dir
    print("account lease mutual exclusion OK")


if __name__ == "__main__":
    test_validate_bind_config()
    test_remote_auth_and_admin_isolation()
    test_tailscale_serve_proxy_headers_enforce_auth()
    test_relay_mode_passthrough_and_sse()
    test_concurrency_backpressure()
    test_account_lease_mutual_exclusion()
    print("all relay and lease checks passed")
