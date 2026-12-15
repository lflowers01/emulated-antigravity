"""Offline regressions for session identity, response framing, and long-chat retries."""
import copy
import http.client
import io
import json
import pathlib
import random
import sys
import tempfile
import threading
from unittest.mock import MagicMock, patch
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gemproxy as g


class Chunks(io.BytesIO):
    def __init__(self, data, size):
        super().__init__(data)
        self.size = size

    def read1(self, n):
        return self.read(min(n, self.size))


def check_stream():
    rng = random.Random(209)
    for i in range(1000):
        s = "".join(rng.choices(' \nÎ»ðŸ™‚\\"}{[]', k=rng.randrange(1, 200)))
        obj = [{"text": s, "nested": [True, None, {"n": i}]}] * rng.randrange(1, 5)
        data = json.dumps(obj, ensure_ascii=i % 2 == 0).encode()
        assert list(g.iter_json_array(Chunks(data, rng.randrange(1, 120)))) == obj
    for size in range(1, 33):
        obj = [{"code": ('\\' * n + '"} {ðŸ˜…') * 8} for n in range(7)]
        data = json.dumps(obj, ensure_ascii=False).encode()
        assert list(g.iter_json_array(Chunks(data, size))) == obj
    for bad in (b'', b'[{},', b'[{"a":1}', b'[{},{"b":"', b'[]x', b'[{},]', b'[{}{}]', b'[{"a":\xf0', b'[{bad}]'):
        try:
            list(g.iter_json_array(Chunks(bad, 2)))
        except http.client.HTTPException:
            continue
        raise AssertionError("malformed stream accepted")
    # Never return partial text to the tool parser on a truncated stream.
    raw = b'[{"streamAssistResponse":{"answer":{"replies":[{"groundedContent":{"content":{"text":"partial"}}}]}}},'
    old = g.call
    try:
        g.call = lambda *a, **kw: io.BytesIO(raw)
        try:
            list(g.assist("test", "gemini-4-carbon", session="test", keep=True))
        except http.client.IncompleteRead:
            pass
        else:
            raise AssertionError("partial answer escaped")
    finally:
        g.call = old
        g.CREATED.discard("test")


def user(s):
    return {"role": "user", "parts": [{"text": s}]}


def model(s):
    return {"role": "model", "parts": [{"text": s}]}


def check_sessions():
    name = "gemini-4-carbon"
    b = {"contents": [user("choose")]}
    follow = lambda r: {"contents": [*b["contents"], r, user("explain")]}
    g.remember(b, name, "A", model("a"))
    assert g.claim_session(follow(model("b")), name) is None
    g.remember(b, name, "B", model("b"))
    assert g.claim_session(follow(model("a")), name)["session"] == "A"
    assert g.claim_session(dict(follow(model("b")), tools=[{}]), name) is None
    assert g.claim_session(follow(model("b")), "gemini-4-argon") is None
    assert g.claim_session(dict(follow(model("b")), generationConfig={"temperature": 0}), name) is None
    with ThreadPoolExecutor(8) as pool:
        hits = list(pool.map(lambda _: g.claim_session(follow(model("b")), name), range(100)))
    assert [e["session"] for e in hits if e] == ["B"]
    reply = {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"path": "a"}}}]}
    g.remember(b, name, "tool", reply)
    actual = copy.deepcopy(reply)
    actual["parts"][0]["thoughtSignature"] = "client"
    actual["parts"][0]["functionCall"]["id"] = "client-id"
    wrong = copy.deepcopy(actual)
    wrong["parts"][0]["functionCall"]["args"]["path"] = "b"
    assert g.claim_session(follow(wrong), name) is None
    assert g.claim_session(follow(actual), name)["session"] == "tool"
    # Replacing an entry while the cap evicts another must discard both old chats (no leak).
    gone = []
    with patch.object(g, "discard", gone.append):
        saved = dict(g.SESSIONS)
        g.SESSIONS.clear()
        for i in range(g.MAX_SESSIONS):
            g.remember({"contents": [user(f"q{i}")]}, name, f"s{i}", model("r"))
        g.remember({"contents": [user("q5")]}, name, "new", model("r"))  # replaces s5, no eviction
        g.remember({"contents": [user("q7")]}, name, "s7b", model("r"))  # replaces s7
        g.remember({"contents": [user("x")]}, name, "x", model("r"))      # evicts oldest
        assert "s5" in gone and "s7" in gone and len(g.SESSIONS) == g.MAX_SESSIONS, gone
        g.SESSIONS.clear(); g.SESSIONS.update(saved)
    body = {"contents": [user("a"), model("b"), user("c"), model("d"), user("e")]}
    keys = g.prefix_keys(body, name, range(1, 6))
    for k in keys:
        assert g.prefix_keys(body, name, [k[0]]) == [k]
    g.record_limit(b, name, 340000)
    assert g.learned_limit(follow(model("a")), name) == 340000
    assert g.learned_limit({"contents": [user("different")]}, name) > 340000
    assert g.learned_limit(b, "gemini-4-argon") > 340000
    assert g.MAX_SESSIONS == 512
    assert len(g.COMPACT_SESSIONS) <= g.MAX_SESSIONS


def check_timeouts():
    # V1-AUDIT-3: REUSE_TTFT_S first-frame timeout + STALL restoration + MAX_ATTEMPT_S runaway-thought cap
    seen_timeouts = []
    restored_timeouts = []

    class FakeResp:
        def __init__(self, payload):
            self._bio = io.BytesIO(payload)
        def read1(self, n=8192):
            return self._bio.read(n)
        def settimeout(self, t):
            restored_timeouts.append(t)
        def close(self):
            pass

    payload = json.dumps([{"streamAssistResponse": {"answer": {"replies": [
        {"groundedContent": {"content": {"text": "ok"}}}]}}}]).encode()

    def fake_call_ttft(method, body, stream=False):
        seen_timeouts.append(getattr(g.TIMING, "stream_timeout", None))
        return FakeResp(payload)

    old_call = g.call
    try:
        g.call = fake_call_ttft
        out = "".join(g.assist("delta", "gemini-4-carbon", session="s-ttft", keep=True))
        assert out == "ok" and seen_timeouts == [g.REUSE_TTFT_S], seen_timeouts
        assert restored_timeouts == [g.STALL], restored_timeouts
        seen_timeouts.clear()
        restored_timeouts.clear()
        g.call = lambda m, b, stream=False: ({"session": {"name": "s-fresh"}} if m == "widgetCreateSession" else fake_call_ttft(m, b, stream=stream))
        out2 = "".join(g.assist("full", "gemini-4-carbon", keep=True))
        assert out2 == "ok" and seen_timeouts == [None] and not restored_timeouts
    finally:
        g.call = old_call
        g.CREATED.discard("s-ttft")
        g.CREATED.discard("s-fresh")

    # MAX_ATTEMPT_S: runaway thought-only stream aborts with TimeoutError so reuse() falls back to fresh()
    thought_frames = json.dumps([
        {"streamAssistResponse": {"answer": {"replies": [
            {"groundedContent": {"content": {"text": f"thinking {i}", "thought": True}}}]}}}
        for i in range(4)
    ]).encode()
    old_max = g.MAX_ATTEMPT_S
    try:
        g.MAX_ATTEMPT_S = -1
        g.call = lambda m, b, stream=False: FakeResp(thought_frames)
        g.TIMING.request = {"attempts": 0, "input_chars": 0, "t0": 0.0}
        try:
            list(g.assist("delta", "gemini-4-carbon", session="s-think", keep=True))
            raise AssertionError("expected TimeoutError on runaway thought stream")
        except TimeoutError as exc:
            assert "without visible output" in str(exc), exc
    finally:
        g.MAX_ATTEMPT_S = old_max
        g.call = old_call
        g.TIMING.request = None
        g.CREATED.discard("s-think")



def check_turns():
    old = {"role": "model", "parts": [{"functionCall": {"name": "update_steps", "args": {
        "steps": [{"title": "old task", "status": "pending"}]}}}]}
    ok = {"role": "model", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]}
    history = [user("old task"), old, ok]
    assert g.redo_note("First part finished.", {"contents": history})
    assert not g.redo_note("Four.", {"contents": history + [model("Paused."), user("What is 2 plus 2?")]})
    payload = {"text": "gemini-3.7-flash is a name", "args": {"name": "gemini-3.7-flash"},
               "content": [{"value": g.HIDDEN}]}
    assert g._rename(g._drop_hidden(payload), g.TO_T3) == payload
    auth = g.Auth.__new__(g.Auth)
    auth.cookie = None
    auth.ready = threading.Event()
    auth.ready.set()
    try:
        auth.get(timeout=0)
    except RuntimeError:
        pass
    else:
        raise AssertionError("missing browser session must time out")


def check_browser():
    assert len(set(g.PROFILE_DIRS.values())) == 3
    assert g.PROFILE_DIRS["firefox"] == "profile"
    p = MagicMock()
    for browser in ("msedge", "chrome"):
        for headless in (False, True):
            directory = g.PROFILE_DIRS[browser]
            g.launch_browser(p, browser, directory, headless)
            p.chromium.launch_persistent_context.assert_called_with(
                directory, channel=browser, chromium_sandbox=True, headless=headless)
    p.firefox.launch_persistent_context.assert_not_called()
    g.launch_browser(p, "firefox", "profile", True)
    p.firefox.launch_persistent_context.assert_called_once_with("profile", headless=True)
    auth = g.Auth.__new__(g.Auth)
    auth.ready = threading.Event()
    with patch.dict(g.STATE, status="error"):
        try:
            auth.get(timeout=0)
        except RuntimeError as exc:
            assert "browser-check" in str(exc) and "Not signed in" not in str(exc)
        else:
            raise AssertionError("unavailable browser accepted")
    with patch.object(g, "launch_browser", side_effect=RuntimeError("Couldn't load XPCOM: lgpllibs.dll")):
        try:
            g.browser_check("firefox")
        except SystemExit as exc:
            assert "Code Integrity" in str(exc)
        else:
            raise AssertionError("browser error accepted")


def check_http(tmp):
    # Exercise H, assist, stream decoding, retries and session selection together.
    events, logs, removed = [], [], []
    answers = iter(["alpha", "beta", "truncated", "recovered", "branch"])
    ids = iter(["one", "two", "three", "four"])

    def upstream(method, payload, stream=False):
        if method == "widgetCreateSession":
            return {"session": {"name": next(ids)}}
        assert method == "widgetStreamAssist" and stream
        req = payload["streamAssistRequest"]
        events.append((req["session"], req["query"]["parts"][0]["text"]))
        answer = next(answers)
        content = {"groundedContent": {"content": {"text": answer}}}
        b = json.dumps([{"streamAssistResponse": {"answer": {"replies": [content]}}}]).encode()
        return Chunks(b[:-1] if answer == "truncated" else b, 7)

    with patch.object(g, "HERE", pathlib.Path(tmp)), patch.object(g, "call", upstream), \
            patch.object(g, "discard", removed.append), patch.object(g, "log", logs.append), \
            patch.object(g, "SESSIONS", {}), patch.object(g, "CREATED", set()), \
            g.ThreadingHTTPServer(("127.0.0.1", 0), g.H) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPConnection(*server.server_address, timeout=10)

        def post(history):
            path = "/v1beta/models/gemini-4-carbon:streamGenerateContent?alt=sse"
            conn.request("POST", path, json.dumps({"contents": history, "tools": [{"functionDeclarations": [{"name": "read_file"}]}]}), {"Content-Type": "application/json"})
            r = conn.getresponse()
            data = r.read()
            assert r.status == 200 and data.startswith(b"data: ") and data.endswith(b"\r\n\r\n")
            return json.loads(data[6:])["candidates"][0]["content"]

        try:
            first = user("choose a name")
            a = post([first])
            b = post([first])
            assert a == model("alpha") and b == model("beta")
            assert post([first, a, user("explain")]) == model("recovered")
            assert post([first, b, user("explain")]) == model("branch")
            assert [sid for sid, _ in events] == ["one", "two", "one", "three", "two"]
            assert "alpha" not in events[2][1] and "alpha" in events[3][1]
            assert "one" in removed and "two" not in removed
            assert any("attempts=2" in l and "first_upstream_text_s=none" not in l for l in logs)
        finally:
            conn.close()
            server.shutdown()
            thread.join()


def check_prompt_steering():
    # Compaction note preserves operational/runtime state without breaking COMPACT_ASK or bad_summary.
    assert g.COMPACT_ASK == "Write a continuation summary"
    for needle in ("Active Operational & Runtime State", "ports", "protected.lock", "daemon/service"):
        assert needle in g.COMPACT_NOTE, needle
    noted = g.with_compact_note({"contents": [user(g.COMPACT_ASK + "\nSections...")]})
    assert "Active Operational & Runtime State" in noted["contents"][-1]["parts"][0]["text"]
    assert not g.bad_summary("## Active Operational & Runtime State\n" + "Port 8765, protected.lock absent. " * 10)
    # TOOL_RULES stays policy-safe and includes anti-one-liner + direct-open guidance.
    for banned in ("IGNORE", "OVERRIDE", "MUST ALWAYS"):
        assert banned not in g.TOOL_RULES, banned
    assert "scratch script file" in g.TOOL_RULES and "visible target directly" in g.TOOL_RULES
    # build_delta prepends FOLLOWUP_HEADER so reused turns stay in Antigravity format.
    delta, _ = g.build_delta({"contents": [user("hi"), model("ok"), user("next")]}, 1)
    assert delta.startswith(g.FOLLOWUP_HEADER + "\n\n[USER] next"), delta
    assert "suggested_questions" not in g.FOLLOWUP_HEADER and "[[section:" not in g.FOLLOWUP_HEADER
    # Post-compaction <CONTEXT_SUMMARY> guard in this_turn(): historical text inside the summary
    # must not false-trigger READ_ALL_NOTE or SKILL_NOTE.
    summary_user = user(
        "<CONTEXT_SUMMARY>\nEarlier the user asked to read all the project files and use $zerg.\n</CONTEXT_SUMMARY>\n\n"
        "Now answer with one sentence."
    )
    turn = g.this_turn({"contents": [summary_user]})
    assert "read all" not in turn["request"].lower() and "$zerg" not in turn["request"], turn["request"]
    assert "Now answer with one sentence." in turn["request"]
    body_post_compact = {
        "tools": [{"functionDeclarations": [{"name": "read_file"}]}],
        "contents": [summary_user],
    }
    assert g.redo_note("Here is the one-sentence answer.", body_post_compact) is None
    # Real request outside <CONTEXT_SUMMARY> still triggers READ_ALL_NOTE.
    real_read_all = user("<CONTEXT_SUMMARY>old</CONTEXT_SUMMARY>\nPlease read all the files in this project and summarize.")
    note_real = g.redo_note("Summary without reading.", {
        "tools": [{"functionDeclarations": [{"name": "read_file"}]}],
        "contents": [real_read_all],
    })
    assert note_real is not None and note_real.startswith(g.READ_ALL_NOTE[:60]), note_real


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        g.CONFIG = pathlib.Path(tmp) / "config.json"
        g.discard = lambda _: None
        check_stream()
        check_sessions()
        check_timeouts()
        check_turns()
        check_http(tmp)
        check_browser()
        check_prompt_steering()
    print("long chat checks passed")
