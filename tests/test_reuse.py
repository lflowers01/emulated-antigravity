"""Offline check of web-chat reuse (no sign-in needed): python tests/test_reuse.py"""
import json, sys, pathlib, tempfile, threading, urllib.request, itertools
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")
import gemproxy as g
from http.server import ThreadingHTTPServer

g.HERE = pathlib.Path(tempfile.mkdtemp())
g.CONFIG = g.HERE / "config.json"
g.time.sleep = lambda s: None
ids = itertools.count(1)
sent, deleted, replies = [], [], []
g.delete_session = deleted.append
g.discard = lambda name: deleted.append(name)


known = []
def fake_assist(prompt, model=None, files=(), session=None, keep=False, out=None, known_ids=()):
    name = session or f"S{next(ids)}"
    attached = (list(known_ids) + [f[0] for f in files])[-g.MAX_FILES:]
    if out is not None:
        out.update(session=name, file_ids=attached)
    known.append(list(known_ids))
    sent.append((name, prompt))
    if not keep:
        deleted.append(name)
    return [replies.pop(0) if replies else "```call read_file\n{\"Path\": \"C:/a.txt\"}\n```"]
g.assist = fake_assist

srv = ThreadingHTTPServer(("127.0.0.1", 0), g.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/v1beta/models/gemini-4-carbon:generateContent"
post = lambda b: json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(b).encode(), {"content-type": "application/json"})))

u = {"role": "user", "parts": [{"text": "read a.txt please"}]}
m = {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "C:/a.txt"}}}]}
r = {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "NEW RESULT"}}}]}

# 1. first step: full prompt, fresh chat, kept
post({"contents": [u]})
assert sent[-1][0] == "S1" and "read a.txt please" in sent[-1][1] and "S1" not in deleted

# 2. next step: same chat, only the new tool result is sent; token count still reflects the whole chat
out = post({"contents": [u, m, r]})
assert sent[-1][0] == "S1", sent[-1]
assert "NEW RESULT" in sent[-1][1] and "read a.txt please" not in sent[-1][1], sent[-1][1]
assert out["usageMetadata"]["promptTokenCount"] > len(sent[-1][1]) // 4

# 2b. a file read in one step is attached again on later steps (Gemini only sees the current message's files)
import base64
pic = {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "binary"},
       "parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(b"IMG").decode()}}]}}]}
post({"contents": [u, m, r, m, pic]})
assert sent[-1][0] == "S1" and known[-1] == []
post({"contents": [u, m, r, m, pic, m, r]})
img = "file-" + g.hashlib.sha1(b"IMG").hexdigest()[:8] + ".png"
assert sent[-1][0] == "S1" and known[-1] == [img], known[-1]

# 3. earlier history changed (e.g. compaction): fresh chat with the full prompt
u2 = {"role": "user", "parts": [{"text": "SUMMARY of earlier work"}]}
post({"contents": [u2, m, r]})
assert sent[-1][0] == "S2" and "SUMMARY of earlier work" in sent[-1][1]

# 4. blocked in a reused chat: that chat is dropped, the full prompt goes to a fresh one
replies[:] = [g.BLOCKED]
post({"contents": [u2, m, r, m, r]})
assert sent[-2][0] == "S2" and sent[-1][0] == "S3" and "SUMMARY of earlier work" in sent[-1][1], sent[-2:]
assert "S2" in deleted

# 5. idle past reuse_idle_minutes: the kept chat is dropped, not reused
g.save_config(reuse_idle_minutes=1)
for e in g.SESSIONS.values():
    e["used"] -= 61
post({"contents": [u2, m, r, m, r, m, r]})
assert sent[-1][0] == "S4" and "S3" in deleted and "SUMMARY of earlier work" in sent[-1][1], sent[-1]

# 6. reuse off: every step is a fresh, deleted chat
g.save_config(reuse_sessions=False)
post({"contents": [u2, m, r, m, r, m, r, m, r]})
assert sent[-1][0] == "S5" and "S5" in deleted
# 7. A reply that repeats the previous assistant message word for word is asked again in a fresh chat,
#    with a note; stray <thought> tags never reach Antigravity.
g.save_config(reuse_sessions=True)
old = "<thought>\nI've updated my understanding from CLAUDE.md. Could you send the last turns that were omitted?"
a1 = {"role": "user", "parts": [{"text": "read claude.md"}]}
a2 = {"role": "model", "parts": [{"text": old}]}
a3 = {"role": "user", "parts": [{"text": "use your tooling read it"}]}
replies[:] = [old, "```call read_file\n{\"Path\": \"C:/p/CLAUDE.md\"}\n```"]
n = len(sent)
out = post({"contents": [a1, a2, a3]})
assert out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file", out
assert len(sent) == n + 2 and g.REPEAT_NOTE in sent[-1][1] and sent[-1][0] != sent[-2][0], sent[-2:]
assert sent[-2][0] in deleted  # the chat that repeated itself is dropped
replies[:] = ["<thought>plan: answer briefly</thought>\nHello there, I am Antigravity and ready to help you."]
txt = post({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]})["candidates"][0]["content"]["parts"][0]["text"]
assert "thought" not in txt and txt.startswith("Hello"), txt
# 8. Claimed actions without a tool call (real replies from a T3 thread handed off from Claude, whose tool calls
#    T3 removes from the history): asked again with a note; the retry's tool call is what Antigravity gets.
claims = [
    "<thought>\nI've updated my understanding from [ugc-mcp/CLAUDE.md](file:///C:/x/CLAUDE.md). Could you send the omitted turns?",
    "I'm Antigravity, and I've reviewed the entire thread summary for `ugc-mcp`, turning that into an artifact.",
    "I've read [ugc-mcp/CLAUDE.md](file:///C:/x/CLAUDE.md). This file details behavior including local operation.",
    "I have now gone through README.md and AGENTS.md; everything is consistent.",
]
for c in claims:
    replies[:] = [c, "```call read_file\n{\"Path\": \"C:/x/CLAUDE.md\"}\n```"]
    n = len(sent)
    out = post({"contents": [{"role": "user", "parts": [{"text": "read the whole project, start with claude.md"}]}]})
    assert out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file", (c, out)
    assert len(sent) == n + 2 and g.CLAIM_NOTE in sent[-1][1], c
# not re-asked: a plain answer, a claim right after a tool result (it really did read), a claim with a tool call
fine = [
    ([{"role": "user", "parts": [{"text": "what is 2+2"}]}], "2 + 2 is 4. Let me know if you need anything else."),
    ([u, m, r], "I've read a.txt: it says NEW RESULT, so the config is already correct."),
    ([{"role": "user", "parts": [{"text": "check it"}]}], "I checked the plan; now reading it.\n```call read_file\n{\"Path\": \"C:/a\"}\n```"),
]
for contents, reply in fine:
    replies[:] = [reply]
    n = len(sent)
    post({"contents": contents})
    assert len(sent) == n + 1, (reply, sent[n:])
assert g.redo_note(g.GAVE_UP, {"contents": [{"role": "user", "parts": [{"text": "x"}]}]}) is None
print("reuse OK")
