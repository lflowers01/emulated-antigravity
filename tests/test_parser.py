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
