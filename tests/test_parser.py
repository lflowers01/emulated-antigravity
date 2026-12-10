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
