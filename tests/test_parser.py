"""Offline check of tool-call parsing (no proxy or sign-in needed): python tests/test_parser.py"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import gemproxy as g

md = '{"Path": "C:\\\\r\\\\README.md", "Content": "# Title\n\n```python\nprint(1)\n```\n\nend"}'
t = (f'Writing.\n\n```call write_file\n{md}\n```\n```call read_file\n{{"Path": "C:\\Users\\x"}}\n```\n'
     '```call read_file\n{"Path": broken}\n```')
r = g.to_parts(t)
assert r[1]["functionCall"]["args"]["Content"].endswith("```\n\nend"), "fences inside file content"
assert r[2]["functionCall"]["args"]["Path"] == "C:\\Users\\x", "unescaped Windows path"
assert "broken" in r[0]["text"] and "Connector note" in r[0]["text"] and len(r) == 3, "bad call stays visible"
assert g.to_parts('plain ```python\nx\n```') == [{"text": 'plain ```python\nx\n```'}], "normal code untouched"
assert g.to_parts('<tool_call>{"name":"x","args":{"a":1}}</tool_call>')[0]["functionCall"]["name"] == "x", "legacy"
print("parser OK")

# Windows path with \n and \t, which are valid JSON escapes: must stay a path, not gain a newline and a tab
r = g.to_parts('```call view_file\n{"Path": "C:\\new_app\\tests\\run.py", "Content": "a\\nb"}\n```\n')
args = [p for p in r if "functionCall" in p][0]["functionCall"]["args"]
assert args["Path"] == "C:\\new_app\\tests\\run.py", repr(args["Path"])
assert args["Content"] == "a\nb", "content newlines must survive"

# UTF-8 character split across two network reads
import io, json
class Resp:
    def __init__(self, b): self.b = io.BytesIO(b)
    def read1(self, n): return self.b.read(5)
data = json.dumps([{"t": "box ─ dash — emoji 🙂"}], ensure_ascii=False).encode()
assert list(g.iter_json_array(Resp(data)))[0]["t"] == "box ─ dash — emoji 🙂"

# shim renames ids in values that start with them, never mid-text
pairs = [("gemini-3.7-flash", "gemini-3.5-flash")]
o = g._rename({"modelId": "gemini-3.7-flash-low", "text": "I read gemini-3.7-flash in README"}, pairs)
assert o == {"modelId": "gemini-3.5-flash-low", "text": "I read gemini-3.7-flash in README"}, o
print("edge cases OK")

# attachments: inline images in user turns and in tool results are queued for upload, newest MAX_FILES kept
import base64
def img(i):
    return {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(b"PNG%d" % i).decode()}}
def label(i):
    return "file-" + g.hashlib.sha1(b"PNG%d" % i).hexdigest()[:8] + ".png"
body = {"contents": [{"role": "user", "parts": [{"text": "look"}, img(1)]},
                     {"role": "user", "parts": [{"functionResponse": {"name": "screenshot", "response": {"ok": 1},
                                                                       "parts": [img(2), img(1)]}}]}]}
prompt, files = g.build_prompt(body)  # img(1) twice: uploaded once, named by content so steps can't collide
assert [f[0] for f in files] == [label(1), label(2)] and files[0][1] == b"PNG1", files
assert f"[attached file {label(1)} (image/png)]" in prompt and f"[attached file {label(2)} (image/png)]" in prompt
body["contents"] = [{"role": "user", "parts": [img(i)]} for i in range(16)]  # only the newest 10 are sent
prompt, files = g.build_prompt(body)
assert len(files) == 10 and files[-1][0] == label(15) and f"[older attachment {label(0)}" in prompt
assert f"[attached file {label(15)}" in prompt
print("attachments OK")

# types the web app won't take: text-like inlined, image/audio/video converted (needs ffmpeg), others noted
files = []
assert "hello <svg" in g.attach({"mimeType": "image/svg+xml", "data": base64.b64encode(b"hello <svg").decode()}, files)
assert "not attached" in g.attach({"mimeType": "application/zip", "data": ""}, files) and not files
assert g.attach({"mimeType": "image/jpg", "data": ""}, files).endswith(".jpeg (image/jpeg)]")
if g.ffmpeg():
    import struct, zlib
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)) + \
          chunk(b"IDAT", zlib.compress(b"\x00" + b"\xff" * 6 + b"\x00" + b"\xff" * 6)) + chunk(b"IEND", b"")
    files = []
    assert g.attach({"mimeType": "image/webp", "data": base64.b64encode(png).decode()}, files).endswith("(image/png)]")
    assert files[0][1].startswith(b"\x89PNG")
    print("conversions OK")
else:
    print("conversions skipped (no ffmpeg)")

# a file the server refuses (type/size) is skipped with a note; the step still runs
import urllib.error
sent = {}
def fake_call(method, body, stream=False):
    if method == "widgetCreateSession":
        return {"session": {"name": "s1"}}
    sent.update(body["streamAssistRequest"])
    return io.BytesIO(json.dumps([{"streamAssistResponse": {"answer": {"replies": [
        {"groundedContent": {"content": {"text": "ok"}}}]}}}]).encode())
def fake_upload(session, name, data, mime):
    if name == "bad.mp4":
        raise urllib.error.HTTPError("u", 400, "Bad Request", {}, None)
    return "id-" + name
real = g.call, g.upload, g.discard
g.call, g.upload, g.discard = fake_call, fake_upload, lambda name: None
try:
    out = "".join(g.assist("hi", files=[("good.png", b"x", "image/png"), ("bad.mp4", b"y", "video/mp4")]))
finally:
    g.call, g.upload, g.discard = real
assert out == "ok" and sent["fileIds"] == ["id-good.png"]
assert "bad.mp4 (video/mp4) could not be attached" in sent["query"]["parts"][0]["text"]
print("refused upload OK")

# deletion is limited to chats this process created
calls = []
real_call = g.call
g.call = lambda method, body, stream=False: calls.append(body["deleteSessionRequest"]["name"]) or {}
try:
    g.delete_session("projects/p/locations/us/collections/c/engines/e/sessions/USERS_OWN_CHAT")
    assert calls == []
    g.CREATED.add("sessions/MINE")
    g.delete_session("sessions/MINE")
    assert calls == ["sessions/MINE"] and "sessions/MINE" not in g.CREATED
finally:
    g.call = real_call
print("delete guard OK")

# image generation is gone: its toolsSpec routed every request to gemini-3.1-flash-image instead of the chosen model
sent_req = {}
real_call = g.call
g.call = lambda method, payload, stream=False: sent_req.update(payload) or iter(())
g.iter_json_array = lambda r: iter(())
real_discard, g.discard = g.discard, lambda name: None
list(g.assist("hi", "gemini-4-carbon", session="S1", keep=True))
g.discard = real_discard
g.call = real_call
req = sent_req["streamAssistRequest"]
assert req["toolsSpec"] == {} and req["assistGenerationConfig"] == {"modelId": "gemini-4-carbon"}, req
assert "generate_images" not in g.DEFAULTS and "Image generation" not in g.build_prompt({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]})[0]
print("chosen model honored OK")


# Escape repair must not split an already-escaped backslash (live failures: \\delta -> \\\delta).
assert g.loads_lenient(r'{"a": "x \\delta \d C:\Users \u2013 \n"}')["a"] == "x \\delta \\d C:\\Users \u2013 \n"
assert g.loads_lenient(r'{"a": "\\\\server \q"}')["a"] == "\\\\server \\q"
# A closing fence glued to the brace still ends the call; a fence inside content does not.
calls = list(g.find_calls('```call write_file\n{"Path": "a.md", "Content": "x\\n```\\ny}```"}```'))
assert calls[0][2] == "write_file" and calls[0][3]["Content"] == "x\n```\ny}```", calls
print("escape/fence regressions ok")


# The web app's handoff note (live replies, Carbon 12/2026) is cut from replies and history, nothing else is.
real_cfg = g.load_config
g.load_config = lambda: {**g.DEFAULTS, "hide_routing": True}
notes = ["I will transfer the coding session and uploaded images to the file and coding agent to continue.",
         "I will hand off to the file and coding specialist to process the uploaded files and continue the session.",
         "I'll transfer this coding session and the uploaded images to the file and coding agent.",
         "I am transferring this session and its uploaded images to the file and coding specialist to continue.",
         "Handing off the session to the file and coding agent.",
         "I will pass the uploaded images and transcript to our file and coding specialist to generate the next message.",
         "I will route this session and its attached images to our file and coding specialist to write the next message."]
for n in notes:
    assert g.strip_routing(f"\n\n{n}\n\nChecking the log.\n```call x\n{{}}\n```") == "\n\nChecking the log.\n```call x\n{}\n```", n
    assert g.strip_routing(f"[ASSISTANT] {n}\nNext.") == "[ASSISTANT] Next.", n
    assert g.strip_routing(n) == n, "a reply that is only the note is kept, never emptied"
keep = "I will hand off the review to the reviewer subagent. Then the file and coding work continues."
assert g.strip_routing(keep) == keep, "ordinary handoffs stay"
assert g.strip_routing(f"Done. {notes[0]}") == f"Done. {notes[0]}", "only a note that opens a line"
out = g.gemini_response(f"{notes[0]}\n\nAll set.", "m")["candidates"][0]["content"]["parts"][0]["text"]
assert out == "All set.", out
g.load_config = lambda: {**g.DEFAULTS, "hide_routing": False}
assert g.strip_routing(notes[0] + "\nx") == notes[0] + "\nx", "toggle off keeps it"
g.load_config = real_cfg
print("routing notes ok")
g.load_config = lambda: {**g.DEFAULTS, "hide_routing": True}
cross = "I will hand off to the reviewer. The file and coding agent is idle."
assert g.strip_routing(cross) == cross, "no match across sentences"
g.load_config = real_cfg


# Raw stream shape with an image attached (live, 12/2026): root_agent writes the hand-off note, calls
# transfer_to_agent, then file_and_coding_agent answers. Only the answer reaches the agent.
def stream(*objs):
    return io.BytesIO(json.dumps([{"streamAssistResponse": {"answer": {"adkAuthor": a, "replies": [r]}}} for a, r in objs]).encode())
txt = lambda t, thought=False: {"groundedContent": {"content": {"text": t, **({"thought": True} if thought else {})}}}
handoff = [("root_agent", txt("Analyzing", True)), ("root_agent", txt("I will inspect the uploaded image to")),
           ("root_agent", txt(" compose the next message.\n\n")),
           ("root_agent", {"functionCall": {"functionName": "transfer_to_agent", "args": {"agent_name": "file_and_coding_agent"}}}),
           ("root_agent", {"functionResponse": {"functionName": "transfer_to_agent"}}),
           ("file_and_coding_agent", {"groundedContent": {"content": {"executableCode": {"code": "x"}}}}),
           ("file_and_coding_agent", txt("The image renders.")), ("file_and_coding_agent", txt(" Next."))]
plain = [("root_agent", txt("Plain ")), ("root_agent", txt("answer."))]
g.iter_json_array = lambda r: g._stream_objects(r)  # an earlier check stubs it out
def run(objs, files, hide=True):
    g.load_config = lambda: {**g.DEFAULTS, "hide_routing": hide}
    g.call = lambda m, b, stream=False: {"session": {"name": "s1"}} if m == "widgetCreateSession" else globals()["stream"](*objs)
    g.upload, g.discard = (lambda s, n, d, m: "id-" + n), (lambda name: None)
    try:
        return "".join(g.assist("hi", files=files))
    finally:
        g.call, g.upload, g.discard = real
        g.load_config = real_cfg
img = [("p.png", b"x", "image/png")]
assert run(handoff, img) == "The image renders. Next.", run(handoff, img)
assert run(handoff, img, hide=False).startswith("I will inspect"), "toggle off keeps the note"
assert run(plain, img) == "Plain answer.", "no hand-off: root agent's text is the answer"
assert run(plain, []) == "Plain answer."
print("hand-off stream ok")

# A reply that re-types the last [USER] turn (tool results) is cut back to the model's own words.
res = '```result edit_file\n{"output": "Applied 1 edit"}\n```\n```result run_command\n{"output": "ok"}\n```\n'
echo = "Applying fixes.\n\n[USER] " + res + "\n[ASSISTANT]\n\n\nCurrent time: 2026-12-13T00:17:04+0000 (Sunday)\nNext step."
assert g.strip_echo(echo) == "Applying fixes.\n\nNext step.", repr(g.strip_echo(echo))
call = "[USER] " + res + '```call read_file\n{"path": "a"}\n```'
assert g.strip_echo(call) == '```call read_file\n{"path": "a"}\n```', "calls after the echo are kept"
assert g.strip_echo("[USER] " + res) == "[USER] " + res, "never turn a reply into nothing"
assert g.strip_echo("Quote: [USER] said hi") == "Quote: [USER] said hi", "only a line-opening [USER] turn"
assert "Applied" not in g.gemini_response(echo, "m")["candidates"][0]["content"]["parts"][0]["text"]
print("transcript echo ok")

# Google's transient 500 is retried, not passed to the agent as a provider error.
_n = {"i": 0}
_real_assist, _real_sleep = g.assist, g.time.sleep
def _flaky(*a, **k):
    _n["i"] += 1
    if _n["i"] == 1:
        raise RuntimeError('{"code": 500, "message": "\\"WidgetService.WidgetStreamAssist\\" error: Internal error encountered.", "status": "INTERNAL"}')
    yield "ok"
g.assist, g.time.sleep = _flaky, lambda s: None
assert g.complete("p", "gemini-4-carbon") == "ok" and _n["i"] == 2
_n["i"] = 0
def _bad(*a, **k):
    _n["i"] += 1
    raise RuntimeError("WidgetStreamAssist 400: bad request")
    yield
g.assist = _bad
try:
    g.complete("p", "gemini-4-carbon"); raise AssertionError("400 must not be retried")
except RuntimeError as e:
    assert "400" in str(e) and _n["i"] == 1
g.assist, g.time.sleep = _real_assist, _real_sleep
print("transient 500 retry ok")

# Looser echo seen live (website thread): one-line [USER] result, then [ASSISTANT] + the web app's upload notice.
_live = ('Let us update posts.py.\n\n[USER] ```result update_steps {"output": "OK"}\n\n```result edit_file\n'
         '{"output": "Applied 3 edits"}\n```\n\n```result\n{"output": "Created file."}\n```\n\n'
         '[ASSISTANT] <start_of_user_uploaded_file: file-d495c98f.jpeg>File input_file_90.jpeg is now available in '
         'the current working directory for the code interpreter.\nNext step.')
_c = g.strip_echo(_live)
assert "[USER]" not in _c and "Applied" not in _c and "uploaded_file" not in _c, _c
assert _c.startswith("Let us update posts.py.") and _c.rstrip().endswith("Next step."), _c
assert g.strip_echo("[USER] ```result x\n{}\n```") == "[USER] ```result x\n{}\n```"  # nothing else: keep as is
assert g.strip_echo("I saw [USER] and [ASSISTANT] labels.") == "I saw [USER] and [ASSISTANT] labels."
print("loose echo ok")

# Compaction: agy (ACP) compacts once reported usage passes ~512k of its 1M window, whatever the tray says.
assert g.reported_tokens(100_000, 300_000) == 100_000
assert g.reported_tokens(299_999, 300_000) == 299_999
assert g.reported_tokens(300_000, 300_000) >= 515_000           # at the slider value: fire agy's compaction
assert g.reported_tokens(1_200_000, 300_000) == 1_200_000
assert g.reported_tokens(700_000, 900_000) <= 510_000            # under a high slider value: never fire early
assert g.reported_tokens(950_000, 900_000) >= 515_000
_r = g.gemini_response("hello there, done", "gemini-4-carbon", "x" * 4_000_000)["usageMetadata"]
assert _r["promptTokenCount"] >= 515_000 and _r["totalTokenCount"] > _r["promptTokenCount"]
print("compaction usage ok")


# agy's compaction request: note added, reply passed through as plain text, no repeat compaction, no note as summary
ask = {"role": "user", "parts": [{"text": "You have been working on the task described above but have not yet completed\nit. Write a continuation summary that will allow you..."}]}
cb = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}, ask]}
assert g.is_compaction(cb) and not g.is_compaction({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]})
noted = g.with_compact_note(cb)
assert noted["contents"][-1]["parts"][0]["text"].endswith(g.COMPACT_NOTE.rstrip()[-40:]) and g.COMPACT_NOTE not in cb["contents"][-1]["parts"][0]["text"]
summ = "## 1. Task Overview\n[USER] said keep PELICAN-42\n```call read_file\n{\"Path\": \"x\"}\n```\n" * 3
r = g.gemini_response(summ, "m", "x" * 4_000_000, summary=True)
assert r["candidates"][0]["content"]["parts"] == [{"text": summ}], "summary must pass through untouched"
assert r["usageMetadata"]["promptTokenCount"] < 510_000, "a summary must not trigger another compaction"
print("compaction summary ok")
