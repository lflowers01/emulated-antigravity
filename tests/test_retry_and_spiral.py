"""Offline unit/regression tests for router-reboot DNS retries, RETRY_BUDGET clamping, silent-hang vs active-thinking caps, and paraphrased thought spiral detection."""
import io
import json
import pathlib
import socket
import sys
import time
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gemproxy as g


def _stream(chunks, delay=0.0):
    parts = [b"["]
    for i, ch in enumerate(chunks):
        if i:
            parts.append(b",")
        parts.append(json.dumps(ch).encode())
    parts.append(b"]")
    idx = 0

    class Resp:
        def read1(self, n=8192):
            nonlocal idx
            if idx >= len(parts):
                return b""
            if delay:
                time.sleep(delay)
            out = parts[idx]
            idx += 1
            return out

        def close(self):
            pass

        def settimeout(self, t):
            self.timeout = t

    return Resp()


def _thought(text):
    return {"streamAssistResponse": {"answer": {"replies": [{"groundedContent": {"content": {"text": text, "thought": True}}}]}}}


def _text(text):
    return {"streamAssistResponse": {"answer": {"replies": [{"groundedContent": {"content": {"text": text}}}]}}}


class TestRouterRebootDNSRetry(unittest.TestCase):
    def test_presend_connect_error_classification(self):
        self.assertTrue(g._is_presend_connect_error(socket.gaierror(11001, "getaddrinfo failed")))
        self.assertTrue(g._is_presend_connect_error(urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))))
        self.assertTrue(g._is_presend_connect_error(ConnectionRefusedError("refused")))
        self.assertTrue(g._is_presend_connect_error(urllib.error.URLError(OSError(11001, "host not found"))))
        self.assertTrue(g._is_presend_connect_error(OSError("getaddrinfo failed")))
        self.assertFalse(g._is_presend_connect_error(TimeoutError("attempt exceeded 360s without visible output")))
        self.assertFalse(g._is_presend_connect_error(ConnectionResetError("peer reset mid-stream")))
        self.assertFalse(g._is_presend_connect_error(
            urllib.error.HTTPError("https://x", 503, "Unavailable", {}, io.BytesIO(b""))
        ))

    def test_complete_survives_150s_dns_outage(self):
        clock = [1000.0]
        sleeps = []
        calls = []

        def fake_monotonic():
            return clock[0]

        def fake_sleep(s):
            sleeps.append(s)
            clock[0] += s

        def fake_assist(*a, **kw):
            calls.append(clock[0])
            if clock[0] - 1000.0 < 150.0:
                raise urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
            yield "recovered after reboot"

        with mock.patch.object(g, "assist", side_effect=fake_assist), \
             mock.patch.object(g.HTTP_POOL, "clear") as clear_mock, \
             mock.patch.object(g.time, "monotonic", side_effect=fake_monotonic), \
             mock.patch.object(g.time, "sleep", side_effect=fake_sleep), \
             mock.patch.object(g, "log"):
            g.TIMING.request = {"t0": 1000.0, "attempts": 0, "input_chars": 0}
            try:
                out = g.complete("hi", "gemini-4-carbon")
            finally:
                g.TIMING.request = None
        self.assertEqual(out, "recovered after reboot")
        self.assertGreater(len(calls), 7)
        self.assertGreaterEqual(clear_mock.call_count, 7)
        self.assertTrue(all(0 < s <= g.DNS_BACKOFF_CAP_S + 5.0 for s in sleeps))

    def test_complete_fails_after_dns_retry_window_expires(self):
        clock = [2000.0]

        def fake_monotonic():
            return clock[0]

        def fake_sleep(s):
            clock[0] += s

        def fake_assist(*a, **kw):
            raise urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))

        with mock.patch.object(g, "assist", side_effect=fake_assist), \
             mock.patch.object(g.HTTP_POOL, "clear"), \
             mock.patch.object(g.time, "monotonic", side_effect=fake_monotonic), \
             mock.patch.object(g.time, "sleep", side_effect=fake_sleep), \
             mock.patch.object(g, "log"):
            with self.assertRaises(RuntimeError) as ctx:
                g.complete("hi", "gemini-4-carbon")
        self.assertIn("Can't reach Gemini Enterprise", str(ctx.exception))
        self.assertGreaterEqual(clock[0] - 2000.0, g.DNS_RETRY_WINDOW_S)

    def test_complete_aborts_dns_retry_on_client_gone(self):
        def fake_assist(*a, **kw):
            raise urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))

        with mock.patch.object(g, "assist", side_effect=fake_assist), \
             mock.patch.object(g.HTTP_POOL, "clear"), \
             mock.patch.object(g, "log"):
            g.TIMING.request = {"t0": time.monotonic(), "attempts": 1, "gone": lambda: True}
            try:
                with self.assertRaises(g.ClientGone):
                    g.complete("hi", "gemini-4-carbon")
            finally:
                g.TIMING.request = None


class TestBudgetClampingAndSilentHang(unittest.TestCase):
    def test_constants_sane(self):
        self.assertEqual(g.SILENT_HANG_S, 120)
        self.assertEqual(g.REUSE_MAX_ATTEMPT_S, 360)
        self.assertEqual(g.MAX_ATTEMPT_S, 360)
        self.assertEqual(g.RETRY_BUDGET, 600)
        self.assertEqual(g.MIN_RETRY_ATTEMPT_S, 180)
        self.assertEqual(g.DNS_RETRY_WINDOW_S, 270.0)

    def test_check_request_rejects_retry_below_min_remaining(self):
        t_ok = {"t0": time.monotonic() - (g.RETRY_BUDGET - g.MIN_RETRY_ATTEMPT_S - 10), "attempts": 1}
        g.check_request(t_ok, again=True)
        t_low = {"t0": time.monotonic() - (g.RETRY_BUDGET - g.MIN_RETRY_ATTEMPT_S + 10), "attempts": 1}
        with self.assertRaises(g.RequestDeadline):
            g.check_request(t_low, again=True)

    def test_attempt_cap_and_socket_timeout_clamp_to_remaining_budget(self):
        chunks = [_thought("deep reasoning " * 6) for _ in range(10)] + [_text("done")]
        resp = _stream(chunks)
        with mock.patch.object(g, "call", return_value=resp), \
             mock.patch.object(g, "_create_session_now", return_value="s/clamp"), \
             mock.patch.object(g, "SESSION_POOL", None), \
             mock.patch.object(g, "discard"), \
             mock.patch.object(g, "RETRY_BUDGET", 10.0), \
             mock.patch.object(g, "MAX_ATTEMPT_S", 360):
            g.TIMING.request = {"t0": time.monotonic() - 5.0, "attempts": 0, "input_chars": 0}
            try:
                out = "".join(g.assist("hi", model="gemini-4-carbon"))
            finally:
                g.TIMING.request = None
                g.CREATED.discard("s/clamp")
        self.assertEqual(out, "done")
        self.assertLessEqual(getattr(resp, "timeout", 999), 5.5)

    def test_silent_hang_fails_fast_while_active_reused_thinking_continues(self):
        empty_chunks = [{"streamAssistResponse": {"answer": {"replies": []}}} for _ in range(20)]
        with mock.patch.object(g, "call", side_effect=lambda *a, **kw: _stream(empty_chunks, delay=0.01)), \
             mock.patch.object(g, "discard"), \
             mock.patch.object(g, "SILENT_HANG_S", 0.03), \
             mock.patch.object(g, "REUSE_MAX_ATTEMPT_S", 5.0), \
             mock.patch.object(g, "MAX_ATTEMPT_S", 5.0):
            g.TIMING.request = {"t0": time.monotonic(), "attempts": 0, "input_chars": 0}
            try:
                with self.assertRaises(TimeoutError) as ctx:
                    list(g.assist("hi", model="gemini-4-carbon", session="s/reused-silent", keep=True))
            finally:
                g.TIMING.request = None
                g.CREATED.discard("s/reused-silent")
        self.assertIn("without thoughts or visible output", str(ctx.exception))

        active_chunks = [_thought("analyzing module details carefully " * 3) for _ in range(8)] + [_text("done")]
        with mock.patch.object(g, "call", side_effect=lambda *a, **kw: _stream(active_chunks, delay=0.01)), \
             mock.patch.object(g, "discard"), \
             mock.patch.object(g, "SILENT_HANG_S", 0.03), \
             mock.patch.object(g, "REUSE_MAX_ATTEMPT_S", 5.0), \
             mock.patch.object(g, "MAX_ATTEMPT_S", 5.0):
            g.TIMING.request = {"t0": time.monotonic(), "attempts": 0, "input_chars": 0}
            try:
                out = "".join(g.assist("hi", model="gemini-4-carbon", session="s/reused-active", keep=True))
            finally:
                g.TIMING.request = None
                g.CREATED.discard("s/reused-active")
        self.assertEqual(out, "done")


class TestParaphrasedThoughtSpiral(unittest.TestCase):
    def test_detects_paraphrased_paragraph_loop(self):
        paras = [
            f"Wait, let me double-check step {i} of the authentication token refresh handler and verify whether the retry loop handles stale cookies properly."
            for i in range(1, 9)
        ]
        self.assertTrue(g._has_thought_spiral("\n\n".join(paras)))

    def test_detects_single_paragraph_sentence_spiral(self):
        sents = [
            f"Actually, I need to re-read section {i} of the configuration schema carefully to confirm that every timeout threshold matches the proxy budget."
            for i in range(1, 9)
        ]
        self.assertTrue(g._has_thought_spiral(" ".join(sents)))

    def test_ignores_five_repeats_and_distinct_long_thoughts(self):
        para = "Let me double-check the configuration file and verify every single field in the schema carefully."
        self.assertFalse(g._has_thought_spiral("\n\n".join([para] * 5 + ["trailing"])))
        distinct = [
            "First, inspect the HTTP keep-alive connection pool in gemproxy.py to see how idle sockets are evicted after fifty-five seconds.",
            "Second, trace the Playwright Firefox cookie extraction path when Purdue SSO redirects to Microsoft Entra login screens.",
            "Third, verify that the ACP shim strips unsupported thought_level options from session config payloads without mutating tool names.",
            "Fourth, review the RelayHandler streaming proxy to confirm chunked transfer encoding and SSE flush timing preserve low latency.",
            "Fifth, check the Windows scheduled task wrapper that restarts the boss fast-lane daemon on port 48766 after a crash.",
            "Sixth, audit the test suite in tests/test_auth_recovery.py so mocked auth refreshes never touch live browser profiles.",
            "Seventh, measure memory usage during large 1.2MB JSON request payloads to ensure garbage collection frees raw byte buffers promptly.",
            "Eighth, summarize the deployment checklist for staging gemproxy.py and version.txt onto both local AppData directories cleanly.",
        ]
        self.assertFalse(g._has_thought_spiral("\n\n".join(distinct)))


if __name__ == "__main__":
    unittest.main()
