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
img = {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(b"PNGDATA").decode()}}
body = {"contents": [{"role": "user", "parts": [{"text": "look"}, img]},
                     {"role": "user", "parts": [{"functionResponse": {"name": "screenshot", "response": {"ok": 1},
                                                                       "parts": [img]}}]}]}
prompt, files = g.build_prompt(body)
assert [f[0] for f in files] == ["file1.png", "file2.png"] and files[0][1] == b"PNGDATA", files
assert "[attached file file1.png (image/png)]" in prompt and "[attached file file2.png (image/png)]" in prompt
body["contents"] *= 8  # 16 images: only the newest 10 are sent, older ones are marked in the text
prompt, files = g.build_prompt(body)
assert len(files) == 10 and files[-1][0] == "file16.png" and "[older attachment file1.png" in prompt
assert "[attached file file16.png" in prompt
print("attachments OK")

# types the web app won't take: text-like inlined, image/audio/video converted (needs ffmpeg), others noted
files = []
assert "hello <svg" in g.attach({"mimeType": "image/svg+xml", "data": base64.b64encode(b"hello <svg").decode()}, files)
assert "not attached" in g.attach({"mimeType": "application/zip", "data": ""}, files) and not files
assert g.attach({"mimeType": "image/jpg", "data": ""}, files) == "[attached file file1.jpeg (image/jpeg)]"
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
