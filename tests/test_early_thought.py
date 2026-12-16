"""Tests for the delayed pre-thinking SSE acknowledgment mechanism."""
import http.client
import json
import os
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gemproxy as g


def _parse_sse_events(raw_text):
    events = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        block = block.strip()
        if block.startswith("data: "):
            events.append(json.loads(block[6:]))
    return events


def _tool_body(text="check files"):
    return {
        "tools": [{"functionDeclarations": [{"name": "read_file", "description": "read", "parameters": {"type": "object", "properties": {"Path": {"type": "string"}}}}]}],
        "contents": [{"role": "user", "parts": [{"text": text}]}],
    }


def test_early_thought_suite():
    old_assist = g.assist
    old_cfg = g.load_config
    old_delay = os.environ.get("GEMPROXY_EARLY_THOUGHT_DELAY_S")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        g.load_config = lambda: {**g.DEFAULTS, "reuse_sessions": False, "upstream_url": None}

        # 0. Default config has early_thought_delay_s == 0 (disabled by default)
        os.environ.pop("GEMPROXY_EARLY_THOUGHT_DELAY_S", None)
        assert g.DEFAULTS["early_thought_delay_s"] == 0.0
        assert g._early_thought_delay(g.DEFAULTS) == 0.0

        # 1. Slow tool-enabled SSE (> delay_s) emits early thought + valid tool call + keep-alive reuse
        os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "0.05"
        def slow_tool_assist(*a, **kw):
            time.sleep(0.22)
            yield '```call read_file\n{"Path": "C:/a.txt"}\n```'
        g.assist = slow_tool_assist

        usd_before = g.USAGE["est_usd"]
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("POST", "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
                  body=json.dumps(_tool_body()).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 200
        events = _parse_sse_events(r.read().decode())
        assert len(events) == 2, f"expected early thought + final frame, got {len(events)}: {events}"
        first_parts = events[0]["candidates"][0]["content"]["parts"]
        assert first_parts == [{"text": g.EARLY_THOUGHT_TEXT, "thought": True}], first_parts
        assert "finishReason" not in events[0]["candidates"][0]
        assert "usageMetadata" not in events[0]
        final_parts = events[1]["candidates"][0]["content"]["parts"]
        assert any("functionCall" in p for p in final_parts), final_parts
        assert events[1]["candidates"][0]["finishReason"] == "STOP"
        slow_thoughts_tok = events[1]["usageMetadata"].get("thoughtsTokenCount", 0)
        assert g.latency_snapshot()["ttft_ms_p50"] is None, g.latency_snapshot()

        # Second request on same HTTP/1.1 keep-alive connection succeeds cleanly
        os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "1.0"
        g.assist = lambda *a, **kw: iter(["fast reply"])
        c.request("POST", "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
                  body=json.dumps(_tool_body("fast")).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 200
        events_fast = _parse_sse_events(r.read().decode())
        assert len(events_fast) == 1, f"fast SSE should emit 1 frame, got {len(events_fast)}"

        # 2. Real thought arrives before delay_s -> no duplicate early thought
        os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "0.20"
        def real_thought_assist(*a, **kw):
            t = getattr(g.TIMING, "request", None)
            if t and t.get("on_thought"):
                t["on_thought"]("real reasoning")
            time.sleep(0.28)
            yield "done"
        g.assist = real_thought_assist
        c.request("POST", "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
                  body=json.dumps(_tool_body("think")).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        events_rt = _parse_sse_events(r.read().decode())
        thoughts = [p["text"] for ev in events_rt for p in ev["candidates"][0]["content"]["parts"] if p.get("thought")]
        assert thoughts == ["real reasoning"], thoughts

        # 3. Disabled (0.0), non-SSE generateContent, and 1-turn toolless side-call -> zero early thoughts
        os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "0.05"
        g.assist = slow_tool_assist
        # Side-call (1 turn, no tools)
        side_body = {"contents": [{"role": "user", "parts": [{"text": "title this chat"}]}]}
        c.request("POST", "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
                  body=json.dumps(side_body).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        events_side = _parse_sse_events(r.read().decode())
        assert len(events_side) == 1, events_side

        # Non-SSE generateContent
        c.request("POST", "/v1beta/models/gemini-4-neon:generateContent",
                  body=json.dumps(_tool_body("non-sse")).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 200
        out_ns = json.loads(r.read().decode())
        assert out_ns["candidates"][0]["finishReason"] == "STOP"

        # Disabled via 0 -> identical thoughtsTokenCount (early thought adds zero telemetry inflation)
        os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "0"
        c.request("POST", "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
                  body=json.dumps(_tool_body()).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        events_dis = _parse_sse_events(r.read().decode())
        assert len(events_dis) == 1, events_dis
        assert events_dis[0]["usageMetadata"].get("thoughtsTokenCount", 0) == slow_thoughts_tok

        # 4. Fatal error before delay_s -> HTTP 502; fatal error after delay_s -> SSE error frame
        os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "2.0"
        def fast_fail(*a, **kw):
            raise g.AuthSignedOutError("signed out fast")
        g.assist = fast_fail
        c.request("POST", "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
                  body=json.dumps(_tool_body("fail-fast")).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 502, r.status
        r.read()

        os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "0.04"
        def slow_fail(*a, **kw):
            time.sleep(0.15)
            raise g.AuthSignedOutError("signed out slow")
        g.assist = slow_fail
        c.request("POST", "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
                  body=json.dumps(_tool_body("fail-slow")).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 200, r.status
        events_err = _parse_sse_events(r.read().decode())
        assert len(events_err) == 2 and "error" in events_err[1] and events_err[1]["error"]["code"] == 502, events_err
        c.close()

        # 5. Client disconnect during wait -> no unhandled error, busy returns to 0
        os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = "0.05"
        g.assist = slow_tool_assist
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        payload = json.dumps(_tool_body("drop")).encode()
        req = (f"POST /v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse HTTP/1.1\r\n"
               f"Host: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n").encode() + payload
        s.sendall(req)
        time.sleep(0.02)
        s.close()
        deadline = time.monotonic() + 3.0
        while g.STATE["busy"] != 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert g.STATE["busy"] == 0, g.STATE["busy"]

        # 6. reply_digest ignores echoed thought parts
        d1 = g.reply_digest({"role": "model", "parts": [{"text": "answer"}]})
        d2 = g.reply_digest({"role": "model", "parts": [{"text": g.EARLY_THOUGHT_TEXT, "thought": True}, {"text": "answer"}]})
        assert d1 == d2, "reply_digest must ignore thought parts"
    finally:
        srv.shutdown()
        srv.server_close()
        g.assist = old_assist
        g.load_config = old_cfg
        if old_delay is None:
            os.environ.pop("GEMPROXY_EARLY_THOUGHT_DELAY_S", None)
        else:
            os.environ["GEMPROXY_EARLY_THOUGHT_DELAY_S"] = old_delay
    print("all early thought checks passed")


if __name__ == "__main__":
    test_early_thought_suite()
