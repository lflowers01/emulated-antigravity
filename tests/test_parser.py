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
