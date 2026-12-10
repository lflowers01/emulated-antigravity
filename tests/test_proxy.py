"""Smoke check against a running proxy: plain answer, tool call round-trip, big prompt."""
import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import json, sys, urllib.request

BASE = "http://127.0.0.1:48765/v1beta/models/"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "gemini-3.8-flash"


def gen(body):
    r = urllib.request.urlopen(urllib.request.Request(BASE + MODEL + ":generateContent", json.dumps(body).encode(),
                                                      {"content-type": "application/json"}), timeout=600)
    return json.loads(r.read())["candidates"][0]["content"]["parts"]


tools = [{"functionDeclarations": [{"name": "read_file", "description": "Read a file from disk",
                                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                                                   "required": ["path"]}}]}]
ask = {"role": "user", "parts": [{"text": "What is in notes.txt? Use the tool."}]}

parts = gen({"contents": [{"role": "user", "parts": [{"text": "Say only: OK"}]}]})
print("plain:", parts); assert "OK" in parts[0]["text"]

parts = gen({"tools": tools, "contents": [ask]})
print("call:", parts)
fc = next(p["functionCall"] for p in parts if "functionCall" in p)
assert fc["name"] == "read_file" and "notes.txt" in fc["args"]["path"]

parts = gen({"tools": tools, "contents": [ask, {"role": "model", "parts": [{"functionCall": fc}]},
             {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"content": "the secret word is avocado"}}}]}]})
print("result:", parts); assert "avocado" in json.dumps(parts).lower()

big = "filler line for size testing.\n" * 5000  # ~150k chars, roughly an agent system prompt
parts = gen({"systemInstruction": {"parts": [{"text": big + "\nAlways answer with the single word BANANA."}]},
             "contents": [{"role": "user", "parts": [{"text": "What word?"}]}]})
print("big:", parts); assert "BANANA" in parts[0]["text"].upper()
print("ALL OK")
