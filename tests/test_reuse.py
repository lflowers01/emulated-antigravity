"""Offline check of web-chat reuse (no sign-in needed): python tests/test_reuse.py"""
import json, sys, pathlib, tempfile, threading, urllib.request, itertools
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")
import gemproxy as g
SUMMARY_SENDS = 4  # first try, newest withheld, then the doctor's probes: never one more fresh try
from http.server import ThreadingHTTPServer

g.HERE = pathlib.Path(tempfile.mkdtemp())
g.CONFIG = g.HERE / "config.json"
g.BAD_FILE = g.HERE / "bad_outputs.json"  # never the repo's: a leftover would change later runs
g.BAD.clear()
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
TOOLS = [{"functionDeclarations": [{"name": "read_file"}]}]  # agy declares its tools on every coding step
post = lambda b: json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps({"tools": TOOLS, **b}).encode(), {"content-type": "application/json"})))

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

# 2b. Demand-gated fileIds: pure-text follow-ups skip prior fileIds; visual cues / filename refs re-attach them at 0 upload cost
import base64
pic = {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "binary"},
       "parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(b"IMG").decode()}}]}}]}
post({"contents": [u, m, r, m, pic]})
assert sent[-1][0] == "S1" and known[-1] == []
post({"contents": [u, m, r, m, pic, m, r]})
img = "file-" + g.hashlib.sha1(b"IMG").hexdigest()[:8] + ".png"
assert sent[-1][0] == "S1" and known[-1] == [], known[-1]
vis = {"role": "user", "parts": [{"text": "check the screenshot layout"}]}
post({"contents": [u, m, r, m, pic, m, r, m, vis]})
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
# 9. Turn shapes from the same T3 thread (run 76): Antigravity sent update_steps results under the model's role,
#    and after each "OK" Carbon reworded its whole answer again (4 copies), then the web app's canned error.
UPD = "```call update_steps\n{\"steps\": [{\"status\": \"done\", \"title\": \"Draft roadmap\"}]}\n```"
answer = ("I'm Antigravity. Here is the proposed path: a headless local tool with an Electron and React front end, "
          "the existing Python suite as the backend over MCP, SQLite for storage, and a roadmap that finishes the "
          "footage-editing backend first. ") * 3
ask = {"role": "user", "parts": [{"text": "brainstorm how to turn this into a product"}]}
said = {"role": "model", "parts": [{"text": answer}, {"functionCall": {"name": "update_steps", "args": {"steps": []}}}]}
ok_as_model = {"role": "model", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]}
# a) tool results are never labelled as the assistant's own words, in the full prompt or a reused chat's delta
prompt, _ = g.build_prompt({"contents": [ask, said, ok_as_model]})
assert "[USER] ```result update_steps" in prompt and "[ASSISTANT] ```result" not in prompt, prompt[-400:]
assert "[USER] ```result" in g.build_delta({"contents": [ask, said, ok_as_model]}, 1)[0]
# b) a reworded restatement after a checklist "OK" is dropped; the checklist call itself goes through
restated = ("I am connected to this conversation by a full context handoff. To align our new path with your vision, "
            "we must build a headless desktop app with Electron and React, keep credentials local, and finish the "
            "footage-editing backend first. Which is the immediate priority?\n" + UPD)
replies[:] = [restated]
parts = post({"contents": [ask, said, ok_as_model]})["candidates"][0]["content"]["parts"]
assert parts == [{"text": g.END_TURN}], parts  # the turn ends at once, invisibly (no "Done.")
# c) ...but kept when the result is real work (read_file), or nothing substantial was said yet this turn
replies[:] = [restated]
rf = {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "x"}}}]}
parts = post({"contents": [ask, said, rf]})["candidates"][0]["content"]["parts"]
assert any("headless desktop app" in p.get("text", "") for p in parts), parts
short = {"role": "model", "parts": [{"text": "Planning."}, {"functionCall": {"name": "update_steps", "args": {"steps": []}}}]}
replies[:] = [restated]
parts = post({"contents": [ask, short, ok_as_model]})["candidates"][0]["content"]["parts"]
assert any("headless desktop app" in p.get("text", "") for p in parts), parts
# d) three checklist-only steps in a row after answering: the turn ends instead of looping
tick = {"role": "model", "parts": [{"functionCall": {"name": "update_steps", "args": {"steps": []}}}]}
replies[:] = [UPD]
parts = post({"contents": [ask, said, ok_as_model, tick, ok_as_model, tick, ok_as_model]})["candidates"][0]["content"]["parts"]
# (never an empty reply: agy rejects it with "model output must contain either output text or tool calls", seen live)
assert not any("functionCall" in p for p in parts) and "".join(p.get("text", "") for p in parts).strip(), parts
# e) the web app's canned failure is asked again instead of being shown
replies[:] = ["I couldn't complete this request. If it needs a file, please attach it in the chat.", "Here is the plan."]
n = len(sent)
txt = post({"contents": [ask]})["candidates"][0]["content"]["parts"][0]["text"]
assert txt == "Here is the plan." and len(sent) == n + 2, txt
# f) "I've read X" with only a checklist call is still a claim without a real tool call
replies[:] = ["I've read CLAUDE.md, AGENTS.md and README.md and updated my understanding.\n" + UPD,
              "```call read_file\n{\"Path\": \"C:/x/CLAUDE.md\"}\n```"]
parts = post({"contents": [ask]})["candidates"][0]["content"]["parts"]
assert parts[0]["functionCall"]["name"] == "read_file", parts
# 10. Announced the next step but made no tool call (live, fresh thread): asked again; the retry's calls go through.
live = ("Hello! I'm Antigravity. I'll read [CLAUDE.md](file:///C:/x/CLAUDE.md), [AGENTS.md](file:///C:/x/AGENTS.md), and "
        "[README.md](file:///C:/x/README.md) to understand the project first. Since we're about to do some creative "
        "planning, I'll also load our brainstorming skill to guide the session.")
for said_only in (live, "Let me check the tests first.", "I'm going to start by listing the files."):
    replies[:] = [said_only, "```call read_file\n{\"Path\": \"C:/x/CLAUDE.md\"}\n```"]
    n = len(sent)
    parts = post({"contents": [ask]})["candidates"][0]["content"]["parts"]
    assert parts[0]["functionCall"]["name"] == "read_file" and g.INTENT_NOTE.strip() in sent[-1][1], (said_only, parts)
# not re-asked: asking the user before acting, or announcing with the call attached
for fine_reply in ("I'll read the logs once you tell me which day. Which one?",
                   "I'll read CLAUDE.md first.\n```call read_file\n{\"Path\": \"C:/x/CLAUDE.md\"}\n```"):
    replies[:] = [fine_reply]
    n = len(sent)
    post({"contents": [ask]})
    assert len(sent) == n + 1, fine_reply
# 11. Live false alarm: the files really were read in the previous turn, then the user asked "did you read the project
#     files" and "Yes, I've read ..." was wrongly re-asked, so it read them all again. Not re-asked now.
call = {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "C:/x/README.md"}}}]}
res = {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "# ugc-mcp"}}}]}
done = {"role": "model", "parts": [{"text": "ugc-mcp is a content research suite. What should people be able to do?"}]}
q = {"role": "user", "parts": [{"text": "did you read the project files"}]}
replies[:] = ["Yes, I've read CLAUDE.md, AGENTS.md and README.md with my tools in the previous turn."]
n = len(sent)
three = [m for f in ("CLAUDE.md", "AGENTS.md", "README.md") for m in (
    {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": f"C:/x/{f}"}}}]},
    {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "x"}}}]})]
txt = post({"contents": [ask, *three, done, q]})["candidates"][0]["content"]["parts"][0]["text"]
assert len(sent) == n + 1 and txt.startswith("Yes, I've read"), (txt, sent[n:])
# ...but checklist results alone don't count as having read anything
tick_res = {"role": "user", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]}
replies[:] = ["I've read CLAUDE.md and README.md.", "```call read_file\n{\"Path\": \"C:/x/CLAUDE.md\"}\n```"]
parts = post({"contents": [ask, tick, tick_res, done, q]})["candidates"][0]["content"]["parts"]
assert parts[0]["functionCall"]["name"] == "read_file", parts
# 12. "read all the project files" (live): it read 3 docs, then summarized. Asked again until it lists and reads on.
everything = {"role": "user", "parts": [{"text": "read all the project files"}]}
def rd(path):
    return [{"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": path}}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "x"}}}]}]
def ls(n):
    return [{"role": "model", "parts": [{"functionCall": {"name": "run_command", "args": {"CommandLine": "git ls-files"}}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": "run_command",
                                                             "response": {"output": "\n".join(f"f{i}.py" for i in range(n))}}}]}]
three = rd("C:/x/README.md") + rd("C:/x/AGENTS.md") + rd("C:/x/CLAUDE.md")
listing = "```call run_command\n{\"CommandLine\": \"git ls-files\"}\n```"
replies[:] = ["I've completed reading README.md, AGENTS.md and CLAUDE.md. Here is a summary.", listing]
parts = post({"contents": [everything] + three})["candidates"][0]["content"]["parts"]
assert parts[0]["functionCall"]["name"] == "run_command" and "git ls-files" in sent[-1][1], parts
# listed 40 files but read only 3: asked again (no listing hint this time)
replies[:] = ["Done reading. Summary: ...", "```call read_file\n{\"Path\": \"C:/x/f4.py\"}\n```"]
parts = post({"contents": [everything] + ls(40) + three})["candidates"][0]["content"]["parts"]
assert parts[0]["functionCall"]["name"] == "read_file" and "stopped after reading 3 file(s)" in sent[-1][1], parts
assert "git ls-files" not in sent[-1][1].split("stopped after reading")[1][:200]
# enough read, or a tiny project fully read, or a question back: the summary goes through
for contents in ([everything] + ls(40) + sum((rd(f"C:/x/f{i}.py") for i in range(10)), []),
                 [everything] + ls(3) + rd("C:/x/f0.py") + rd("C:/x/f1.py")):
    replies[:] = ["Summary of the project: ..."]
    n = len(sent)
    assert post({"contents": contents})["candidates"][0]["content"]["parts"][0]["text"].startswith("Summary") and len(sent) == n + 1
replies[:] = ["I read 3 files. Do you want me to include the tests too?"]
n = len(sent)
post({"contents": [everything] + three})
assert len(sent) == n + 1
# 13. It stopped with steps of its own checklist still open (user: "shouldn't it continue through the tasks it made for
#     itself"): asked again to keep going. A question back to the user is fine (the step may need their answer).
plan = {"role": "model", "parts": [{"functionCall": {"name": "update_steps", "args": {"steps": [
    {"title": "Read the code", "status": "done"}, {"title": "Write the tests", "status": "in_progress"},
    {"title": "Run the tests", "status": "pending"}]}}}]}
work = {"role": "user", "parts": [{"text": "add tests for the parser"}]}
replies[:] = ["I've written the first test file.", "```call run_command\n{\"CommandLine\": \"pytest\"}\n```"]
parts = post({"contents": [work, plan, tick_res]})["candidates"][0]["content"]["parts"]
assert parts[0]["functionCall"]["name"] == "run_command", parts
assert "Write the tests; Run the tests" in sent[-1][1], sent[-1][1][-600:]
for fine_reply in ("Tests are written. Should I also cover the error paths?",
                   "All done.\n```call update_steps\n{\"steps\": [{\"title\": \"Run the tests\", \"status\": \"done\"}]}\n```"):
    replies[:] = [fine_reply]
    n = len(sent)
    post({"contents": [work, plan, tick_res]})
    assert len(sent) == n + 1, fine_reply
done_plan = {"role": "model", "parts": [{"functionCall": {"name": "update_steps", "args": {"steps": [
    {"title": "Read the code", "status": "done"}, {"title": "Run the tests", "status": "skipped"}]}}}]}
replies[:] = ["All finished."]
n = len(sent)
post({"contents": [work, done_plan, tick_res]})
assert len(sent) == n + 1
# 14. Read 117 files in one step (live): 1.2M chars, over Gemini Enterprise's size limit, so every later step failed
#     with "exceeded the size limit". Now the biggest tool outputs are cut to fit, and the limit is remembered.
big = [everything] + sum(([{"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": f"C:/x/{i}.py"}}}]},
                           {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {
                               "output": f'def f{i}():\n    return "{i}"\n' * 1200}}}]}] for i in range(60)), [])
big += [{"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "tiny file"}}}]}]
real_assist, seen = g.assist, []
def sized_assist(prompt, *a, **k):
    seen.append(len(prompt))
    if len(prompt) > 300_000:
        raise RuntimeError('widgetStreamAssist 400: "Your request couldn\u2019t be completed because it exceeded the size limit."')
    return real_assist(prompt, *a, **k)
g.assist = sized_assist
replies[:] = ["Summary of all 60 files."]
txt = post({"contents": big})["candidates"][0]["content"]["parts"][0]["text"]
assert txt == "Summary of all 60 files." and seen[0] > 1_000_000 and seen[-1] <= 300_000, seen
assert "cut by the connector" in sent[-1][1] and "tiny file" in sent[-1][1] and "C:/x/59.py" in sent[-1][1]
n = len(seen)  # the next step fits on the first try: the limit was learned
replies[:] = ["Next."]
post({"contents": big + [{"role": "model", "parts": [{"text": "Summary."}]}, {"role": "user", "parts": [{"text": "thanks"}]}]})
assert len(seen) == n + 1 and seen[-1] <= 300_000, seen[n:]
# 14b. The cut chat is kept: the step that continues from its delivered reply sends only the new turn, even though
#      the full transcript is still over the learned limit (the limit is per message, not per chat).
cut_chat = sent[-1][0]
assert cut_chat not in deleted
replies[:] = ["Done."]
whole = big + [{"role": "model", "parts": [{"text": "Summary."}]}, {"role": "user", "parts": [{"text": "thanks"}]},
               {"role": "model", "parts": [{"text": "Next."}]}, {"role": "user", "parts": [{"text": "go on"}]}]
out = post({"contents": whole})
assert len(seen) == n + 2 and sent[-1][0] == cut_chat and seen[-1] < 1000, (sent[-1][0], seen[n:])
# usage reports the whole conversation, not a cut copy nobody sent: agy must still see when to compact
est = len(g.build_prompt({"contents": whole, "tools": TOOLS})[0]) // 4
assert out["usageMetadata"]["promptTokenCount"] == g.reported_tokens(est), (out["usageMetadata"], est)
assert out["usageMetadata"]["promptTokenCount"] > 300_000 // 4  # more than any cut copy (<= 300k chars) reports
g.assist, g.SIZE_LIMIT[0] = real_assist, 10 ** 9
# 14c. Side calls (one turn, no tools: titles) and compaction summaries are never kept: they never continue, and
#      keeping them evicted live chats and cost a delete each.
say = lambda t: {"role": "user", "parts": [{"text": t}]}
n = len(sent)
urllib.request.urlopen(urllib.request.Request(url, json.dumps({"contents": [say("title this chat")]}).encode(),
                                              {"content-type": "application/json"})).read()
assert len(sent) == n + 1 and sent[-1][0] in deleted, sent[-1][0]
before = set(e["session"] for e in g.SESSIONS.values())
replies[:] = ["x" * 300]
post({"contents": [say("hi"), {"role": "model", "parts": [{"text": "hello"}]}, say(g.COMPACT_ASK)]})
assert sent[-1][0] in deleted and sent[-1][0] not in {e["session"] for e in g.SESSIONS.values()} - before
# 15. Every reply opened "Hello! I'm Antigravity." because the header said it "introduces itself" (live, 2/2)
assert "introduces itself" not in g.HEADER and "never Gemini Enterprise" in g.HEADER
# 16. ...and it still greeted in a kept chat (old header + copies in history, live): cut from replies and history
for greet in ("Hello! I am Antigravity.\n\n", "Hello! I'm Antigravity. ", "Hi, I'm Antigravity, your coding agent. "):
    replies[:] = [greet + "I understand. What should a creator do first?"]
    txt = post({"contents": [ask]})["candidates"][0]["content"]["parts"][0]["text"]
    assert txt == "I understand. What should a creator do first?", txt
hello = {"role": "model", "parts": [{"text": "Hello! I'm Antigravity. I'll read README.md."}]}
assert "I'm Antigravity" not in g.build_prompt({"contents": [ask, hello, q]})[0]
for who in ("who are you?", "what's your name"):  # asked directly: the answer stays
    replies[:] = ["I'm Antigravity, an agentic coding assistant."]
    txt = post({"contents": [{"role": "user", "parts": [{"text": who}]}]})["candidates"][0]["content"]["parts"][0]["text"]
    assert txt.startswith("I'm Antigravity"), (who, txt)
# 17. Earlier turns' outputs are cut before this turn's: the conversation stays readable
g.SIZE_LIMIT[0] = 200_000
newest = {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "NEWEST " * 3000}}}]}
fit = g.shrink({"contents": big + [{"role": "user", "parts": [{"text": "now read b.py"}]}, call, newest]}, 200_000)
assert len(g.build_prompt(fit)[0]) <= 200_000 and "cut by the connector" not in json.dumps(fit["contents"][-1])
g.SIZE_LIMIT[0] = 10 ** 9
# 18. Live: it asked a question, then ticked its checklist 3x; the loop-stop "Done." was then sent back as "steps
#     unfinished", so it re-read the docs and asked the same question again. An answered turn is never sent back.
asked = {"role": "model", "parts": [{"text": "So what should creators get from it? " * 12},
                                    {"functionCall": {"name": "update_steps", "args": {"steps": [{"title": "Draft design", "status": "pending"}]}}}]}
open_tick = {"role": "model", "parts": [{"functionCall": {"name": "update_steps", "args": {"steps": [
    {"title": "Draft design", "status": "pending"}]}}}]}  # the checklist still has an open step
replies[:] = [UPD]
n = len(sent)
parts = post({"contents": [ask, asked, ok_as_model, open_tick, ok_as_model, open_tick, ok_as_model]})["candidates"][0]["content"]["parts"]
assert len(sent) == n and parts == [{"text": g.END_TURN}], (parts, sent[n:])
# 19. Live: it wrote a long message, asked via ask_question, the user answered "1", it ticked its checklist, then its
#     real reply to the answer was dropped as a "restatement" and the user got "Done.". A tool result is new input.
long_q = {"role": "model", "parts": [{"text": "Packaging this is hard. " * 20},
                                     {"functionCall": {"name": "ask_question", "args": {"questions": []}}}]}
answer = {"role": "user", "parts": [{"functionResponse": {"name": "ask_question", "response": {"output": "A1: 1"}}}]}
replies[:] = ["A native desktop app it is. First question: what should the installer set up?"]
txt = post({"contents": [ask, long_q, answer, tick, ok_as_model]})["candidates"][0]["content"]["parts"][0]["text"]
assert txt.startswith("A native desktop app"), txt
# 20. Mermaid labels with parentheses broke rendering (live): quoted; shapes and non-mermaid text untouched
src = ("```mermaid\ngraph TD\n    User[User (Browser)] -->|HTTPS| WebApp[Next.js App (Hosted)]\n"
       "    API --> DB[(SQLite)]\n    A --> B([pill (x)])\n    C[\"Already (quoted)\"] --> D[Plain]\n```\nSee arr[i (x)] here.")
out = g.fix_mermaid(src)
assert 'User["User (Browser)"]' in out and 'WebApp["Next.js App (Hosted)"]' in out, out
assert "DB[(SQLite)]" in out and "B([pill (x)])" in out and 'C["Already (quoted)"]' in out and "D[Plain]" in out, out
assert out.endswith("See arr[i (x)] here."), out
replies[:] = [src]  # and the connector applies it to real replies
txt = post({"contents": [ask]})["candidates"][0]["content"]["parts"][0]["text"]
assert 'User["User (Browser)"]' in txt, txt
# 21. Live, reused chat: every new message began by re-posting the finished checklist ("Read CLAUDE.md" ... all
#     done, then all skipped, then done). A fresh chat answered directly (2/2), so such a reply is asked again there.
fin = lambda st: {"role": "model", "parts": [{"functionCall": {"name": "update_steps", "args": {"steps": [
    {"title": "Read CLAUDE.md", "status": st}, {"title": "Brainstorm product ideas", "status": st}]}}}]}
said_it = {"role": "model", "parts": [{"text": "Here is the architecture."}]}
nxt = {"role": "user", "parts": [{"text": "what is the next step?"}]}
def repost(st):
    return ("```call update_steps\n" + json.dumps({"steps": [{"title": "Read CLAUDE.md", "status": st},
            {"title": "Brainstorm product ideas", "status": st}]}) + "\n```")
for st in ("skipped", "done"):
    replies[:] = [repost(st), "The next step is the design doc."]
    n = len(sent)
    txt = post({"contents": [ask, fin("done"), tick_res, said_it, nxt]})["candidates"][0]["content"]["parts"][0]["text"]
    assert txt == "The next step is the design doc." and len(sent) == n + 2, (st, txt)
# a new plan, or progress on an open checklist, is real work: not asked again
new_plan = "```call update_steps\n" + json.dumps({"steps": [{"title": "Write design doc", "status": "in_progress"}]}) + "\n```"
progress = "```call update_steps\n" + json.dumps({"steps": [{"title": "Read CLAUDE.md", "status": "done"},
           {"title": "Brainstorm product ideas", "status": "done"}]}) + "\n```"
for reply, before in ((new_plan, fin("done")), (progress, fin("in_progress"))):
    replies[:] = [reply]
    n = len(sent)
    post({"contents": [ask, before, tick_res, said_it, nxt]})
    assert len(sent) == n + 1, reply
# 22. Hallucinated tool use (live, thread b613e1fe): "$superpowers:brainstorming" was never read, yet it said "I have
#     read the brainstorming SKILL.md instructions" twice and skipped the skill's steps. Every fake below must be sent
#     back for a real tool call; every honest reply must go through untouched.
SKILLS = {"parts": [{"text": "Skills:\n- brainstorming (C:\\Users\\me\\.t3\\config\\skills\\brainstorming\\SKILL.md): "
                              "use before creative work\n- impeccable (C:\\Users\\me\\.t3\\config\\skills\\impeccable\\SKILL.md): UI"}]}
SKILL_PATH = "C:/Users/me/.t3/config/skills/brainstorming/SKILL.md"
def user(text):
    return {"role": "user", "parts": [{"text": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>"}]}
def did(name, args, out="x"):
    return [{"role": "model", "parts": [{"functionCall": {"name": name, "args": args}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": name, "response": {"output": out}}}]}]
read_readme = did("read_file", {"Path": "C:/x/README.md"})
read_skill_win = did("read_file", {"Path": SKILL_PATH.replace("/", "\\")})
answer = {"role": "model", "parts": [{"text": "ugc-mcp is a content research suite."}]}
real_call = "```call read_file\n{\"Path\": \"%s\"}\n```" % SKILL_PATH
def check(reply, contents, should_reask, why):
    replies[:] = [reply, real_call]
    n = len(sent)
    parts = post({"systemInstruction": SKILLS, "contents": contents})["candidates"][0]["content"]["parts"]
    asked = len(sent) == n + 2
    assert asked == should_reask, (why, reply, sent[n:][-1][1][-400:] if asked else "", parts)
    if should_reask:
        assert parts[0].get("functionCall", {}).get("name") == "read_file", (why, parts)
brain = user("$superpowers:brainstorming I want to turn this into a product")
fakes = [
    ("I have read the [brainstorming SKILL.md](file:///%s) instructions. Here's a plan: build a web app." % SKILL_PATH,
     [user("hi"), *read_readme, answer, brain], "invoked skill never read, and claims it was"),
    ("Here's a full product plan: a Next.js app with a FastAPI backend.", [user("hi"), *read_readme, answer, brain],
     "invoked skill never read; skipped straight to a plan"),
    ("I am reading [brainstorming/SKILL.md](file:///%s) now." % SKILL_PATH, [user("hi"), *read_readme, answer, user("go on")],
     "present tense 'I am reading' with no call"),
    ("I'm now checking the tests to see what passes.", [user("hi"), *read_readme, answer, user("are tests ok")],
     "present tense 'I'm now checking' with no call"),
    ("I've checked suite/harness/tools.py and it enforces the policy tiers.", [user("hi"), *read_readme, answer,
     user("how is policy enforced")], "names a file no tool read (README was read, tools.py wasn't)"),
    ("Yes, I've read CLAUDE.md and AGENTS.md too.", [user("hi"), *read_readme, answer, user("did you read the rules")],
     "names files no tool read"),
    ("I ran the tests and all 112 pass.", [user("hi"), *read_readme, answer, user("do the tests pass")],
     "claims it ran something; no command ever ran"),
    ("I have executed the daily scan; briefs are ready.", [user("run the scan")], "claims a run in a fresh conversation"),
    ("I'll read README.md and the specs first.", [user("summarize the project")], "announces a step, takes none"),
    ("Let me look at the dashboard code.", [user("how does the dashboard work")], "announces a step, takes none"),
]
for reply, contents, why in fakes:
    check(reply, contents, True, why)
honest = [
    ("Yes, I've read README.md with my tools.", [user("hi"), *read_readme, answer, user("did you read the readme")],
     "the file it names really was read"),
    ("I have read the [brainstorming SKILL.md](file:///%s). What do you want creators to get from it?" % SKILL_PATH,
     [user("hi"), *read_skill_win, answer, brain], "skill read earlier (Windows path), claim is true"),
    ("What do you want creators to get out of it, and why now?", [brain, *read_skill_win],
     "skill read this turn; asks the first brainstorming question"),
    ("Your budget is $0, so I'd start with the desktop app. Sound right?", [user("we have a $0 budget, what next")],
     "'$0' is not a skill"),
    ("Which file should I read first: the spec or the plan?", [user("help me plan")], "asks the user instead of acting"),
    ("ugc-mcp finds content that works and drafts scripts.", [user("hi"), *read_readme, answer, user("what is it")],
     "plain answer, no claims"),
    ("I ran into the same question myself; the short answer is yes.", [user("hi"), *read_readme, answer,
     user("is it worth it")], "'ran into' is not running a command"),
    (real_call, [user("hi"), brain], "takes the action with a real tool call"),
]
for reply, contents, why in honest:
    check(reply, contents, False, why)
# 23. Live (thread b613e1fe): the web app's canned "I couldn't complete this request" came back in the fresh-chat
#     retry too, went to agy as the answer and ended the turn. Now: a third try with the newest output withheld,
#     and if that also fails, a plain note saying it was the web app's error, never the canned text.
FAIL = "I couldn't complete this request. If it needs a file, please attach it in the chat."
step = [user("build it"), *did("run_command", {"CommandLine": "git push"}, "pushed")]
replies[:] = [FAIL, FAIL, "Pushed. Next I'll build the auth tools."]
n = len(sent)
txt = post({"contents": step})["candidates"][0]["content"]["parts"][0]["text"]
assert txt.startswith("Pushed.") and len(sent) == n + 3, txt
assert g.WITHHELD in sent[-1][1] and g.WITHHELD not in sent[-2][1], "newest output withheld on the third try only"
replies[:] = [FAIL, FAIL, FAIL]
txt = post({"contents": step})["candidates"][0]["content"]["parts"][0]["text"]
assert txt == g.WEB_GAVE_UP and not g.WEB_FAILURE.match(txt), txt
# 24. A reply that stops early (announced a step, no tool call) is asked again IN THE SAME CHAT first: only the short
#     note is sent, the chat is kept for the next step, and no 0.5-2M char resend. If that answer still stops early,
#     it falls back to the fresh-chat redo exactly as before.
CALL = "```call read_file\n{\"Path\": \"C:/a.txt\"}\n```"
ask = [user("fix the bug in a.txt")]
post({"contents": ask})  # first step: fresh chat, kept
replies[:] = ["Done reading the task. I'll read a.txt next.", CALL]
n = len(sent)
nxt = ask + did("read_file", {"Path": "C:/a.txt"})  # continues from the call it delivered: the kept chat
out = post({"contents": nxt})
assert out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file", out
assert len(sent) == n + 2 and sent[-1][0] == sent[-2][0], sent[-2:]  # same chat both times
assert sent[-1][1].startswith("(Note from the connector") and len(sent[-1][1]) < 400, sent[-1][1][:80]
assert sent[-1][0] not in deleted  # kept for the next step
same = sent[-1][0]
replies[:] = ["I'll read a.txt next.", "I'll read it now.", CALL]  # the nudge in the chat doesn't help
n = len(sent)
out = post({"contents": nxt + did("read_file", {"Path": "C:/a.txt"})})
assert out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file", out
assert len(sent) == n + 3, sent[n:]
assert sent[n + 1][0] == sent[n][0] and sent[n + 2][0] != sent[n][0]  # in chat, then a fresh chat
assert g.INTENT_NOTE in sent[n + 2][1] and "fix the bug in a.txt" in sent[n + 2][1]  # full prompt + note
assert sent[n][0] in deleted  # the chat that didn't recover is dropped
# 25. A fresh-chat redo keeps its chat: the next step continues there with only the new turn.
ask = [user("fix the bug in b.txt")]
replies[:] = ["I'll read b.txt next.", "I'll read it now.", CALL]  # in-chat nudge fails, fresh redo works
n = len(sent)
post({"contents": ask})
assert len(sent) == n + 3 and g.INTENT_NOTE in sent[-1][1] and sent[-1][0] not in deleted, sent[n:]
step2 = ask + did("read_file", {"Path": "C:/a.txt"})
redo_chat = sent[-1][0]
post({"contents": step2})
assert sent[-1][0] == redo_chat and "fix the bug in b.txt" not in sent[-1][1], sent[-1]
# 26. Couldn't send (URLError: the request never reached Google): retried in the SAME kept chat, no full resend.
#     A reset after sending may have added the turn, so that still goes to a fresh chat.
import urllib.error
plain = g.assist
def flaky(errs):
    def f(prompt, *a, **k):
        if errs and k.get("session"):
            raise errs.pop(0)
        return plain(prompt, *a, **k)
    return f
chat = sent[-1][0]
step3 = step2 + did("read_file", {"Path": "C:/a.txt"})
g.assist = flaky([urllib.error.URLError(ConnectionResetError(10054, "reset"))])
n = len(sent)
post({"contents": step3})
assert len(sent) == n + 1 and sent[-1][0] == chat and "fix the bug in b.txt" not in sent[-1][1], sent[n:]
step4 = step3 + did("read_file", {"Path": "C:/a.txt"})
g.assist = flaky([ConnectionResetError(10054, "reset mid-reply")])
post({"contents": step4})
assert sent[-1][0] != chat and "fix the bug in b.txt" in sent[-1][1] and chat in deleted, sent[-1]
g.assist = plain
# 27. A nudge answered with nothing is not a fix: it falls back to the fresh-chat redo.
ask = [user("fix the bug in c.txt")]
post({"contents": ask})
replies[:] = ["I'll read c.txt next.", "", CALL]
n = len(sent)
out = post({"contents": ask + did("read_file", {"Path": "C:/a.txt"})})
assert len(sent) == n + 3 and g.INTENT_NOTE in sent[-1][1], sent[n:]
assert out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file"
# 28. A compaction summary answered in a kept chat: that chat is deleted afterwards, not kept under a dead key.
first = [user("start the summary test")]
post({"contents": first})
chat = sent[-1][0]
replies[:] = ["x" * 300]
post({"contents": first + did("read_file", {"Path": "C:/a.txt"}) + [user(g.COMPACT_ASK)]})
assert sent[-1][0] == chat and chat in deleted and chat not in {e["session"] for e in g.SESSIONS.values()}
# 29. A reused chat can grow past the size limit (only new turns are sent). When a step there must be asked again in
#     a fresh chat (web app error), the full prompt is too big: it is cut to fit and the limit learned, not a 502.
def sized(prompt, *a, **k):
    if len(prompt) > 300_000:
        raise RuntimeError('widgetStreamAssist 400: "Your request couldn\u2019t be completed because it exceeded the size limit."')
    return plain(prompt, *a, **k)
g.assist = sized
g.REJECTED_PREFIXES.clear()
grow = [user("review the big files")]
post({"contents": grow})
for i in range(2):
    grow = grow + did("read_file", {"Path": "C:/a.txt"}, f"part{i} " + "y" * 200_000)
    post({"contents": grow})  # reused: only the new 200k output is sent
grow = grow + did("read_file", {"Path": "C:/a.txt"}, "small")
replies[:] = [FAIL, FAIL, "Reviewed both parts."]
n = len(sent)
txt = post({"contents": grow})["candidates"][0]["content"]["parts"][0]["text"]
assert txt == "Reviewed both parts.", txt
assert g.REJECTED_PREFIXES and all(len(p) <= 300_000 for _, p in sent[n:]), [len(p) for _, p in sent[n:]]
g.assist = plain
# 30. A nudge answered with only <thought> tags is not a fix either (agy would get an empty reply).
ask = [user("fix the bug in d.txt")]
post({"contents": ask})
replies[:] = ["I'll read d.txt next.", "<thought>should read it</thought>", CALL]
n = len(sent)
out = post({"contents": ask + did("read_file", {"Path": "C:/a.txt"})})
assert len(sent) == n + 3 and out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file"
# 31. A summary that fails in the reused chat (web app error) is written in a fresh chat, not a 502.
first = [user("start summary test two")]
post({"contents": first})
chat = sent[-1][0]
replies[:] = [FAIL, "S" * 300]
out = post({"contents": first + did("read_file", {"Path": "C:/a.txt"}) + [user(g.COMPACT_ASK)]})
assert out["candidates"][0]["content"]["parts"][0]["text"] == "S" * 300 and sent[-1][0] != chat and chat in deleted
# 32. Out of time while retrying a send to the kept chat: the step answers with the deadline note, no fresh resend.
ask = [user("deadline test")]
post({"contents": ask})
g.assist, budget = flaky([urllib.error.URLError(ConnectionResetError(10054, "reset"))]), g.RETRY_BUDGET
g.RETRY_BUDGET = -1
n = len(sent)
txt = post({"contents": ask + did("read_file", {"Path": "C:/a.txt"})})["candidates"][0]["content"]["parts"][0]["text"]
g.assist, g.RETRY_BUDGET = plain, budget
assert txt == g.DEADLINE_NOTE and len(sent) == n, (txt[:60], sent[n:])
# 33. Over the size limit AND blocked: the cut copy gets blocked, so recovery (withhold newest, then the doctor) works
#     on that cut copy. It used to get the uncut conversation and every probe and answer failed as too big.
def sized_block(prompt, *a, **k):
    k.pop("tick", None)  # the doctor's probes pass a progress hook the plain fake doesn't take
    if len(prompt) > 300_000:
        raise RuntimeError('widgetStreamAssist 400: "Your request couldn\u2019t be completed because it exceeded the size limit."')
    if "POISON" in prompt:
        replies.insert(0, g.BLOCKED)  # through the normal fake, so the chat exists like a real blocked one
    return plain(prompt, *a, **k)
g.assist = sized_block
g.REJECTED_PREFIXES.clear()
step = [user("check the logs")] + did("read_file", {"Path": "C:/p.txt"}, "POISON here")
for i in range(3):
    step = step + did("read_file", {"Path": "C:/a.txt"}, f"log{i} " + "z" * 150_000)
step = step + did("read_file", {"Path": "C:/b.txt"}, "last small output")
replies[:] = ["Checked the logs."] * 40
n = len(sent)
txt = post({"contents": step})["candidates"][0]["content"]["parts"][0]["text"]
assert txt == "Checked the logs.", txt
assert all(len(p) <= 300_000 for _, p in sent[n:]), [len(p) for _, p in sent[n:]]
assert g.REJECTED_PREFIXES, "the limit learned before the block is remembered"
replies[:] = []
g.assist = plain
# 34. A summary is judged on what agy would get: thinking tags, the fallback banner and the web app's error don't count.
assert g.bad_summary("<thought>" + "x" * 300 + "</thought>")
assert g.bad_summary("(Your organization's security policy blocked gemini-4-neon's reply 3x; this step used gemini-4-carbon.)\n\n" + FAIL)
assert g.bad_summary(g.DEADLINE_NOTE) and not g.bad_summary("## Task\n" + "Detail. " * 40)
# ...and one failed summary in a FRESH chat gets one more try too
replies[:] = [FAIL, "T" * 300]
out = post({"contents": [user("summary fresh"), {"role": "model", "parts": [{"text": "ok"}]}, user(g.COMPACT_ASK)]})
assert out["candidates"][0]["content"]["parts"][0]["text"] == "T" * 300, out
# 35. Out of time when the nudge would go out: nothing was sent, so the first reply AND its kept chat stand.
ask = [user("deadline nudge test")]
post({"contents": ask})
def timed(prompt, *a, **k):  # the real assist() checks the step's budget before every attempt after the first
    t = getattr(g.TIMING, "request", None)
    if t is not None:
        g.check_request(t, again=t["attempts"] > 0)
        t["attempts"] += 1
    return plain(prompt, *a, **k)
budget, g.assist = g.RETRY_BUDGET, timed
g.RETRY_BUDGET = -1
replies[:] = ["I'll read a.txt next."]
n = len(sent)
txt = post({"contents": ask + did("read_file", {"Path": "C:/a.txt"})})["candidates"][0]["content"]["parts"][0]["text"]
g.RETRY_BUDGET, g.assist = budget, plain
assert txt == "I'll read a.txt next." and len(sent) == n + 1 and sent[-1][0] not in deleted, (txt, sent[n:])
assert sent[-1][0] in {e["session"] for e in g.SESSIONS.values()}
# 36. Newest output blocked, recovered with it withheld, then that answer needs asking again: the redo uses the
#     withheld copy too (it used to resend the blocked output and burn 3 more blocked tries).
def block_newest(prompt, *a, **k):
    if "NEWPOISON" in prompt:
        replies.insert(0, g.BLOCKED)
    return plain(prompt, *a, **k)
g.assist = block_newest
step = [user("new poison test")] + did("read_file", {"Path": "C:/n.txt"}, "NEWPOISON")
replies[:] = [g.BLOCKED] * 0 + ["I'll read n.txt again next.", CALL]
n = len(sent)
out = post({"contents": step})
g.assist = plain
assert out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file", out
assert sum("NEWPOISON" in p for _, p in sent[n:]) == 3, [("NEWPOISON" in p) for _, p in sent[n:]]
# 37. Cutting oversized outputs works on huge (over 500k) and structured (MCP content list) outputs.
huge = {"contents": [user("x")] + did("read_file", {"Path": "C:/h"}, "h" * 3_500_000) + [user("go")]}
mcp = {"contents": [user("x"), {"role": "model", "parts": [{"functionCall": {"name": "mcp", "args": {}}}]},
       {"role": "user", "parts": [{"functionResponse": {"name": "mcp", "response": {"content": [{"type": "text", "text": "m" * 420_000}]}}}]},
       user("go")]}
for b in (huge, mcp):
    assert len(g.build_prompt(g.shrink(b, 300_000))[0]) <= 300_000, len(g.build_prompt(g.shrink(b, 300_000))[0])
# 38. More cutting shapes: a short string next to a big structured field (cut the big one), escaping-heavy text at
#     the front, many small outputs beside one big one (only the big one is cut), and empty responses left alone.
def tool(name, resp):
    return [{"role": "model", "parts": [{"functionCall": {"name": name, "args": {}}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": name, "response": resp}}]}]
mixed = {"contents": [user("x")] + tool("mcp", {"status": "ok", "content": [{"type": "text", "text": "m" * 420_000}]}) + [user("go")]}
cut = g.shrink(mixed, 300_000)
assert len(g.build_prompt(cut)[0]) <= 300_000
assert cut["contents"][2]["parts"][0]["functionResponse"]["response"]["status"] == "ok"
for front in ("\U0001F600" * 60_000, "\x00" * 60_000, '"\\\n' * 30_000):
    b = {"contents": [user("x")] + tool("read_file", {"output": front + "a" * 400_000}) + [user("go")]}
    assert len(g.build_prompt(g.shrink(b, 300_000))[0]) <= 300_000
many = {"contents": [user("x")] + sum((tool("read_file", {"output": f"s{i} " + "q" * 170}) for i in range(1500)), [])
        + tool("read_file", {"output": "B" * 50_000}) + tool("read_file", {}) + [user("go")]}
limit = len(g.build_prompt(many)[0]) - 10_000
cut = g.shrink(many, limit)
assert len(g.build_prompt(cut)[0]) <= limit
small = [c for c in cut["contents"] if "functionResponse" in c["parts"][0]][:1500]
assert all("cut by the connector" not in json.dumps(c) for c in small)  # only the big one was cut
assert cut["contents"][-2]["parts"][0]["functionResponse"]["response"] == {}
# 39. The doctor found an older output that trips the filter; its answer then needed asking again: that redo must
#     not resend the output the doctor just withheld.
def old_poison(prompt, *a, **k):
    k.pop("tick", None)
    if "OLDPOISON" in prompt:
        replies.insert(0, g.BLOCKED)
    elif "(Note from the connector" in prompt:
        replies.insert(0, CALL)
    else:
        replies.insert(0, "I'll read a.txt next.")
    return plain(prompt, *a, **k)
g.assist = old_poison
step = [user("old poison test")] + did("read_file", {"Path": "C:/o.txt"}, "OLDPOISON") \
    + did("read_file", {"Path": "C:/c.txt"}, "clean") + did("read_file", {"Path": "C:/d.txt"}, "clean too")
n = len(sent)
out = post({"contents": step})
g.assist, replies[:] = plain, []
assert out["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "read_file", out
note_sends = [(c, p) for c, p in sent[n:] if "(Note from the connector" in p]
assert note_sends and not any("OLDPOISON" in p for _, p in note_sends), len(note_sends)
# ...and the redo's chat is kept under the keys the NEXT step has (its body loses OLDPOISON the same way)
redo_chat = note_sends[-1][0]
n = len(sent)
post({"contents": step + [{"role": "model", "parts": out["candidates"][0]["content"]["parts"]}]
      + [{"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "after doctor"}}}]}]})
assert len(sent) == n + 1 and sent[-1][0] == redo_chat and "old poison test" not in sent[-1][1], (sent[n:], redo_chat)
g.BAD.clear()
# 40. An empty tool response is left alone even when everything must go (it used to crash the cut); a summary that
#     is only long because of a greeting agy never sees is still too short.
tiny = {"contents": [user("x")] + tool("a", {}) + tool("b", {"output": "x" * 1000}) + [user("go")]}
cut = g.shrink(tiny, len(g.build_prompt(tiny)[0]) - 2000)
assert cut["contents"][2]["parts"][0]["functionResponse"]["response"] == {}
assert g.bad_summary("I'm Antigravity and this is the summary of the work. " + "d" * 170)
# 41. Per-field cutting: many small fields (flags, exit codes) beside big ones stay whole and are never grown into a
#     longer cut notice; a response with 20 big fields is cut evenly, not one field to nothing per pass.
flags = {"output": "F" * 400_000, **{f"flag{i}": True for i in range(30)}, "code": 0, "note": "ok"}
b = {"contents": [user("x")] + tool("run", flags) + [user("go")]}
cut = g.shrink(b, 300_000)
resp = cut["contents"][2]["parts"][0]["functionResponse"]["response"]
assert len(g.build_prompt(cut)[0]) <= 300_000 and resp["code"] == 0 and resp["note"] == "ok" and resp["flag7"] is True
wide = {"contents": [user("x")] + tool("mcp", {f"f{i}": "w" * 50_000 for i in range(20)}) + [user("go")]}
cut = g.shrink(wide, 300_000)
resp = cut["contents"][2]["parts"][0]["functionResponse"]["response"]
assert len(g.build_prompt(cut)[0]) <= 300_000
kept_lens = sorted(len(v) for v in resp.values())
assert kept_lens[0] > 5_000 and kept_lens[-1] - kept_lens[0] < 1_000, kept_lens  # every field keeps an even share
fine = {"contents": [user("x")] + tool("mcp", {f"k{i}": "v" * 150 for i in range(300)}) + [user("go")]}
before = len(g.build_prompt(fine)[0])
assert len(g.build_prompt(g.shrink(fine, before - 40_000))[0]) <= before  # fields shorter than the notice never grow
# 42. A compaction summary that comes back as one of the connector's own notes (blocked everywhere): no extra fresh
#     try (the doctor already tried everything), and the step fails so agy keeps the full chat.
def all_blocked(prompt, *a, **k):
    k.pop("tick", None)
    replies.insert(0, g.BLOCKED)
    return plain(prompt, *a, **k)
g.assist = all_blocked
first = [user("blocked summary test")] + did("read_file", {"Path": "C:/z.txt"}, "zz")
n = len(sent)
try:
    post({"contents": first + [user(g.COMPACT_ASK)]})
    raise AssertionError("a note was accepted as the summary")
except urllib.error.HTTPError as e:
    assert e.code >= 500, e.code
g.assist, replies[:] = plain, []
asks = sum(g.COMPACT_ASK[:40] in p for _, p in sent[n:])
print("summary sends when blocked everywhere:", asks)
assert asks == SUMMARY_SENDS, asks
g.BAD.clear()
# 43. Pre-call 3x bookkeeping loop short-circuits with 0 upstream calls and preserves the warm session + files.
g.SESSIONS.clear()
bk_u = user("design it")
replies[:] = ["A" * 350 + "\n```call update_steps\n" + json.dumps({"steps": [{"title": "T", "status": "in_progress"}]}) + "\n```"]
r_step1 = post({"contents": [bk_u]})
m_step1 = r_step1["candidates"][0]["content"]
warm_chat = sent[-1][0]
bk_ok = {"role": "model", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]}
bk_tick = {"role": "model", "parts": [{"functionCall": {"name": "update_steps", "args": {"steps": [{"title": "T", "status": "in_progress"}]}}}]}
replies[:] = ["```call update_steps\n" + json.dumps({"steps": [{"title": "T", "status": "in_progress"}]}) + "\n```"]
m_step2 = post({"contents": [bk_u, m_step1, bk_ok]})["candidates"][0]["content"]
replies[:] = ["```call update_steps\n" + json.dumps({"steps": [{"title": "T", "status": "in_progress"}]}) + "\n```"]
m_step3 = post({"contents": [bk_u, m_step1, bk_ok, m_step2, bk_ok]})["candidates"][0]["content"]
n = len(sent)
r_step4 = post({"contents": [bk_u, m_step1, bk_ok, m_step2, bk_ok, m_step3, bk_ok]})
m_step4 = r_step4["candidates"][0]["content"]
assert len(sent) == n and m_step4["parts"] == [{"text": g.END_TURN}] and warm_chat not in deleted
replies[:] = ["Continuing cleanly after loop."]
r_step5 = post({"contents": [bk_u, m_step1, bk_ok, m_step2, bk_ok, m_step3, bk_ok, m_step4, user("next question")]})
assert sent[-1][0] == warm_chat and "design it" not in sent[-1][1], sent[-1]
# 44. Tightened INTENT guard: long/formatted/conditional complete answers pass; short immediate stubs still redo.
tool_body = {"tools": TOOLS, "contents": [user("explain")]}
assert g.redo_note("Here is the full breakdown.\n\n" + ("Detailed explanation sentence. " * 25) + "I'll check logs if needed.", tool_body) is None
assert g.redo_note("| Col | Val |\n|---|---|\n| a | 1 |\n\nI'll check the next row.", tool_body) is None
assert g.redo_note("Summary:\n```python\nx = 1\n```\nI'll run this if you want.", tool_body) is None
assert g.redo_note("Done. If you want, I'll check the other module too.", tool_body) is None
assert g.redo_note("Let me review the options below.\n\nOption A is fastest and cleanest.", tool_body) is None
assert g.redo_note("I'll check `config.py` now.", tool_body) == g.INTENT_NOTE
# 45. Async reactive-wakeup guard: yielding after async launch skips redo and keeps chat; sync tools & daemons still redo.
open_st = {"functionCall": {"name": "update_steps", "args": {"steps": [{"title": "Wait", "status": "in_progress"}]}}}
ok_st = {"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}
async_turn = {"tools": TOOLS, "contents": [
    user("audit all files"),
    {"role": "model", "parts": [open_st, {"functionCall": {"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "R", "Prompt": "x"}}}]},
    {"role": "user", "parts": [ok_st, {"functionResponse": {"name": "invoke_subagent", "response": {"conversationId": "c1", "status": "running"}}}]},
]}
assert g.awaited_async_in_last_batch(async_turn) is True
assert g.redo_note("Scout launched; I'll review its report once it wakes this thread.", async_turn) is None
daemon_turn = {"tools": TOOLS, "contents": [
    user("start dev server"),
    {"role": "model", "parts": [open_st, {"functionCall": {"name": "run_command", "args": {"CommandLine": "npm start", "IsDaemon": True}}}]},
    {"role": "user", "parts": [ok_st, {"functionResponse": {"name": "run_command", "response": {"output": "Tool is running as a background task with task id: d1"}}}]},
]}
assert g.awaited_async_in_last_batch(daemon_turn) is False
assert g.redo_note("Started dev server.", daemon_turn).startswith(g.UNFINISHED_NOTE[:40])
assert g.awaited_async_in_last_batch({"contents": [
    {"role": "model", "parts": [{"functionCall": {"name": "run_workflow", "args": {"WaitMsBeforeAsync": True}}}]},
    {"role": "user", "parts": [{"functionResponse": {"name": "run_workflow", "response": {"output": "started"}}}]},
]}) is True
assert g.awaited_async_in_last_batch({"contents": [
    {"role": "model", "parts": [{"functionCall": {"name": "run_workflow", "args": {"WaitMsBeforeAsync": "5000"}}}]},
    {"role": "user", "parts": [{"functionResponse": {"name": "run_workflow", "response": {"output": "started"}}}]},
]}) is True
# 46. _shrink stuck-set invariant: unshrinkable multi-field outputs beside a shrinkable output fit limit cleanly.
unsh = {f"k{i}": "v" * 140 for i in range(50)}
stuck_body = {"contents": [user("x")] + sum((tool("mcp", dict(unsh)) for _ in range(15)), []) + tool("r", {"output": "W" * 500_000}) + [user("go")]}
lim_s = len(g.build_prompt(stuck_body)[0]) - 499_000
assert len(g.build_prompt(g.shrink(stuck_body, lim_s))[0]) <= lim_s
# 47. fresh_reason diagnostics classify first_turn, short_circuit, and reuse_blocked.
logs_fr = []
orig_log = g.log
g.log = logs_fr.append
replies[:] = ["First reply."]
post({"contents": [user("fresh reason check")]})
assert any("fresh_reason=first_turn" in l for l in logs_fr), logs_fr
g.log = orig_log

# 48. Demand-gated fileIds: filename/stem match, new-file turn, missing-file auto-retry, and backward-compat str entries
g.SESSIONS.clear()
pic2 = {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "binary"},
        "parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(b"IMG_A").decode()}}]}}]}
pic3 = {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "binary"},
        "parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(b"IMG_B").decode()}}]}}]}
img_a = "file-" + g.hashlib.sha1(b"IMG_A").hexdigest()[:8] + ".png"
img_b = "file-" + g.hashlib.sha1(b"IMG_B").hexdigest()[:8] + ".png"
dg_u = user("inspect the build")
post({"contents": [dg_u]})
dg_chat = sent[-1][0]
post({"contents": [dg_u, m, pic2]})
assert sent[-1][0] == dg_chat and known[-1] == []
# Pure-text turn: 0 prior fileIds attached, but metadata stays in SESSIONS
post({"contents": [dg_u, m, pic2, m, r]})
assert sent[-1][0] == dg_chat and known[-1] == []
assert any(g._file_id(x) == img_a for e in g.SESSIONS.values() if e["session"] == dg_chat for x in e["files"])
# Filename stem reference re-attaches img_a at 0 upload cost
stem_u = user(f"recheck {img_a[:-4]} now")
post({"contents": [dg_u, m, pic2, m, r, m, stem_u]})
assert sent[-1][0] == dg_chat and known[-1] == [img_a], known[-1]
# Missing-file cue on a pure-text turn triggers one automatic in-chat retry with all_known_ids
replies[:] = ["I cannot see the image you mentioned; please re-attach it.", "Got it, the chart shows 42%."]
n_before = len(sent)
res_retry = post({"contents": [dg_u, m, pic2, m, r, m, stem_u, m, user("what number is shown?")]})
assert res_retry["candidates"][0]["content"]["parts"][0]["text"] == "Got it, the chart shows 42%."
assert len(sent) == n_before + 2 and sent[-2][0] == dg_chat and sent[-1][0] == dg_chat
assert known[-2] == [] and known[-1] == [img_a], known[-2:]
# Uploading a new file on a reused turn attaches prior fileIds too
m_retry = res_retry["candidates"][0]["content"]
post({"contents": [dg_u, m, pic2, m, r, m, stem_u, m, user("what number is shown?"), m_retry, pic3]})
assert sent[-1][0] == dg_chat and known[-1] == [img_a], known[-1]
# Backward compatibility: plain str entries in SESSIONS[k]['files'] still normalize cleanly
assert g._normalize_files(["legacy-id-1", ("id-2", "diag.png", "image/png")]) == [("legacy-id-1", "legacy-id-1", ""), ("id-2", "diag.png", "image/png")]

# 49. trim_restatement 4 bug fixes
_long_ans = "This is a comprehensive final summary of all changes made across the repository. " * 6
_sm_ok = {"role": "user", "parts": [{"functionResponse": {"name": "send_message", "response": {"output": "Message sent."}}}]} 
_bk_body = {"contents": [user("do work"), {"role": "model", "parts": [{"text": _long_ans}, {"functionCall": {"name": "send_message", "args": {"Recipient": "c1", "Message": "done"}}}]}, _sm_ok]}
# (i) Never drop a real non-bookkeeping tool call
_real_tool_reply = "Running pytest now.\n```call run_command\n{\"CommandLine\": \"pytest\"}\n```"
assert g.trim_restatement(_real_tool_reply, _bk_body) == _real_tool_reply
# (ii) Never trim or pre-short-circuit when contents[-1] has bundled text ([Message]) or inlineData
_bundled_msg = {"role": "user", "parts": [_sm_ok["parts"][0], {"text": "[Message] timestamp=2026-12-15T03:21:56Z sender=p1 content=Run tests"}]}
_bundled_body = {"contents": _bk_body["contents"][:-1] + [_bundled_msg]}
assert g.trim_restatement("Running tests as requested.", _bundled_body) == "Running tests as requested."
assert g.pre_short_circuit(_bundled_body) is False
_bundled_img = {"role": "user", "parts": [_sm_ok["parts"][0], {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(b"X").decode()}}]}
assert g.pre_short_circuit({"contents": _bk_body["contents"][:-1] + [_bundled_img]}) is False
# (iii) Strip [label](file:///...) URLs when measuring said visible chars
_link_only = ("Updated [report.md](file:///C:/Users/example/very/long/path/to/brain/66015f91/scratch/zerg/report.md) "
              "and [gemproxy.py](file:///C:/Users/example/very/long/path/to/worktree/gemproxy.py).")
assert len(_link_only) > 150 and len(_link_only * 2) > 300
_link_body = {"contents": [user("fix it"), {"role": "model", "parts": [{"text": _link_only * 2}, {"functionCall": {"name": "update_steps", "args": {"steps": [{"title": "Done", "status": "done"}]}}}]}, tick_res]}
assert g.trim_restatement("Here is the full final answer.", _link_body) == "Here is the full final answer."
assert g.pre_short_circuit(_link_body) is False
# (iv) Never trim or pre-short-circuit (at streak < 3) when active_steps has pending/in_progress steps
_open_body = {"contents": [user("work"), {"role": "model", "parts": [{"text": _long_ans}, {"functionCall": {"name": "update_steps", "args": {"steps": [{"title": "Finish", "status": "in_progress"}]}}}]}, tick_res]}
assert g.trim_restatement("Continuing to finish.", _open_body) == "Continuing to finish."
assert g.pre_short_circuit(_open_body) is False

# 50. 0ms synced_n pre-upstream short-circuit for send_message preserves warm session & skips END_TURN in build_delta
g.SESSIONS.clear()
_sc_u = user("finish and notify parent")
replies[:] = [_long_ans + "\n```call send_message\n{\"Recipient\": \"parent\", \"Message\": \"done\"}\n```"]
_sc_r1 = post({"contents": [_sc_u]})
_sc_m1 = _sc_r1["candidates"][0]["content"]
_sc_chat = sent[-1][0]
_n_sc = len(sent)
_sc_r2 = post({"contents": [_sc_u, _sc_m1, _sm_ok]})
_sc_m2 = _sc_r2["candidates"][0]["content"]
assert len(sent) == _n_sc, "send_message bookkeeping turn must short-circuit with 0 upstream calls"
assert _sc_m2["parts"] == [{"text": g.END_TURN}] and _sc_chat not in deleted
# Next real turn reuses the exact same warm session and omits the END_TURN [ASSISTANT] turn from delta
replies[:] = ["Acknowledged follow-up."]
_sc_r3 = post({"contents": [_sc_u, _sc_m1, _sm_ok, _sc_m2, user("one more tweak")]})
assert sent[-1][0] == _sc_chat and "finish and notify parent" not in sent[-1][1], sent[-1]
assert "Message sent." in sent[-1][1] and "one more tweak" in sent[-1][1]
assert f"[ASSISTANT] {g.END_TURN}" not in sent[-1][1], repr(sent[-1][1])

# 51. OSError on last_prompt.txt / last_body.json / last_reply.txt debug writes never fails a request
_orig_here = g.HERE
g.HERE = _orig_here / "nonexistent_dir_for_oserror_test"
replies[:] = ["Still works despite unwritable HERE."]
try:
    _os_r = post({"contents": [user("hello under unwritable debug dir")]})
    assert _os_r["candidates"][0]["content"]["parts"][0]["text"] == "Still works despite unwritable HERE."
finally:
    g.HERE = _orig_here

# 48. sessions_state.json persistence: no-op when SESSIONS_FILE is None; round-trips non-expired SESSIONS + CREATED
assert g.SESSIONS_FILE is None and g.load_sessions_state() == 0
g.save_sessions_state()
assert not (g.HERE / "sessions_state.json").exists()
g.SESSIONS.clear()
with g.CREATED_LOCK:
    g.CREATED.clear()
p_u1 = user("persist warm session")
replies[:] = ["Persisted step 1."]
p_m1 = post({"contents": [p_u1]})["candidates"][0]["content"]
p_sess = sent[-1][0]
with g.CREATED_LOCK:
    g.CREATED.add(p_sess)
    g.CREATED.add("projects/p/locations/us/sessions/extra-created")
# Add an expired entry alongside the live one
exp_key = (2, b"\x01" * 32, b"\x02" * 32)
g.SESSIONS[exp_key] = {"session": "expired-sess", "n": 2, "used": g.time.time() - 99999, "files": []}
g.SESSIONS_FILE = g.HERE / "sessions_state.json"
g.save_sessions_state()
assert g.SESSIONS_FILE.exists()
g.SESSIONS.clear()
with g.CREATED_LOCK:
    g.CREATED.clear()
restored_n = g.load_sessions_state()
assert restored_n == 1, restored_n
assert exp_key not in g.SESSIONS
with g.CREATED_LOCK:
    assert p_sess in g.CREATED and "projects/p/locations/us/sessions/extra-created" in g.CREATED
p_r1 = {"role": "user", "parts": [{"text": "continue after restart"}]}
replies[:] = ["Persisted step 2."]
n_before = len(sent)
post({"contents": [p_u1, p_m1, p_r1]})
assert len(sent) == n_before + 1 and sent[-1][0] == p_sess and "persist warm session" not in sent[-1][1], sent[-1]
g.SESSIONS_FILE = None
# 49. Adaptive SessionPool target (3..12) scales with STATE['busy'] and respects adaptive=False / non-3 targets
old_busy = g.STATE["busy"]
try:
    pool_a = g.SessionPool(target=3)
    pool_f = g.SessionPool(target=3, adaptive=False)
    pool_2 = g.SessionPool(target=2)
    g.STATE["busy"] = 0
    assert pool_a._effective_target() == 3 and pool_f._effective_target() == 3 and pool_2._effective_target() == 2
    g.STATE["busy"] = 12
    assert pool_a._effective_target() == 4
    g.STATE["busy"] = 24
    assert pool_a._effective_target() == 8
    g.STATE["busy"] = 45
    assert pool_a._effective_target() == 12 and pool_f._effective_target() == 3 and pool_2._effective_target() == 2
finally:
    g.STATE["busy"] = old_busy
# 50. HTTPPool._acquire evicts half-closed/readable keep-alive sockets via select, while tolerating mock sockets without fileno()
import socket as _sock
hpool = g.HTTPPool()
s_cli, s_srv = _sock.socketpair()
try:
    class _DummyConn:
        def __init__(self, s): self.sock = s; self.timeout = None; self.closed = False
        def close(self): self.closed = True; self.sock.close() if hasattr(self.sock, "close") else None
    dead_conn = _DummyConn(s_cli)
    hpool._put(("http", "127.0.0.1", 1), dead_conn)
    s_srv.close()  # peer sends FIN -> s_cli becomes readable
    got_conn, reused_flag = hpool._acquire("http", "127.0.0.1", 1, 5)
    assert dead_conn.closed and not reused_flag and got_conn is not dead_conn
finally:
    try: s_cli.close()
    except OSError: pass
    try: s_srv.close()
    except OSError: pass
class _MockSock:
    def settimeout(self, t): pass
class _MockConn:
    def __init__(self): self.sock = _MockSock(); self.timeout = None
    def close(self): pass
mock_c = _MockConn()
hpool._put(("http", "127.0.0.1", 2), mock_c)
got_mock, reused_mock = hpool._acquire("http", "127.0.0.1", 2, 5)
assert got_mock is mock_c and reused_mock is True
# 51. proxy.log size rotation (10 MB x 3) under LOG_LOCK, including when sys.stderr holds the open log file
log_p = g.HERE / "proxy.log"
orig_stderr, orig_stdout = sys.stderr, sys.stdout
try:
    log_p.write_bytes(b"x" * (g.LOG_MAX_BYTES + 10))
    f_err = open(log_p, "a", buffering=1, encoding="utf-8")
    sys.stderr = sys.stdout = f_err
    g.log("after first rotation")
    assert (g.HERE / "proxy.log.1").exists() and log_p.exists()
    assert "after first rotation" in log_p.read_text(encoding="utf-8")
    assert log_p.stat().st_size < 1024
    sys.stderr.close()
    log_p.write_bytes(b"y" * (g.LOG_MAX_BYTES + 10))
    f_err2 = open(log_p, "a", buffering=1, encoding="utf-8")
    sys.stderr = sys.stdout = f_err2
    g.log("after second rotation")
    assert (g.HERE / "proxy.log.2").exists() and (g.HERE / "proxy.log.1").exists()
    assert "after second rotation" in log_p.read_text(encoding="utf-8")
    sys.stderr.close()
finally:
    sys.stderr, sys.stdout = orig_stderr, orig_stdout

# 48. V1-AUDIT-3: Warm-session compaction reuse via COMPACT_SESSIONS when agy strips tools
g.SESSIONS.clear()
g.COMPACT_SESSIONS.clear()
big_out = "X" * 25_000
c_u = user("start warm compaction test")
replies[:] = [CALL]
r1 = post({"contents": [c_u]})
warm_c = sent[-1][0]
assert warm_c not in deleted
c_hist = [c_u, r1["candidates"][0]["content"],
          {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": big_out}}}]}]
replies[:] = ["Read the large file."]
r2 = post({"contents": c_hist})
assert sent[-1][0] == warm_c
# Now agy sends compaction WITHOUT tools
comp_body = {"contents": c_hist + [r2["candidates"][0]["content"], user(g.COMPACT_ASK)]}
replies[:] = ["## Continuation Summary\n" + ("Exact details preserved. " * 20)]
comp_out = json.load(urllib.request.urlopen(urllib.request.Request(
    url, json.dumps(comp_body).encode(), {"content-type": "application/json"})))
assert comp_out["candidates"][0]["content"]["parts"][0]["text"].startswith("## Continuation Summary")
assert sent[-1][0] == warm_c, f"expected warm compaction reuse on {warm_c}, got {sent[-1][0]}"
assert len(sent[-1][1]) < 5000, f"compaction resent full history: {len(sent[-1][1])} chars"
assert warm_c in deleted and warm_c not in {e["session"] for e in g.SESSIONS.values()}
assert warm_c not in {e["session"] for e in g.COMPACT_SESSIONS.values()}
# 49. V1-AUDIT-3: Blocked fresh compaction shrinks to SAFE_SIZE before FALLBACK & counts FALLBACK blocks
argon_url = f"http://127.0.0.1:{srv.server_address[1]}/v1beta/models/gemini-4-argon:generateContent"
fb_seen = []
def argon_block_assist(prompt, model=None, files=(), session=None, keep=False, out=None, known_ids=(), **kw):
    fb_seen.append((model, len(prompt)))
    if model == "gemini-4-argon":
        return [g.BLOCKED]
    return ["## Fallback Summary\n" + ("Shrunk details. " * 20)]
g.assist = argon_block_assist
huge_comp = {"contents": [user("big job")] + did("read_file", {"Path": "C:/big.txt"}, "B" * 450_000) + [user(g.COMPACT_ASK)]}
out_fb = json.load(urllib.request.urlopen(urllib.request.Request(
    argon_url, json.dumps(huge_comp).encode(), {"content-type": "application/json"})))
assert "Fallback Summary" in out_fb["candidates"][0]["content"]["parts"][0]["text"]
assert fb_seen[-1][0] == g.FALLBACK and fb_seen[-1][1] <= g.SAFE_SIZE, fb_seen
# When FALLBACK itself blocks, STATE["blocked"] increments for the fallback block too
fb_blk_before = g.STATE["blocked"]
g.assist = lambda prompt, model=None, *a, **k: [g.BLOCKED]
try:
    g.complete("short prompt", "gemini-4-argon", tries=2, fallback=True)
    raise AssertionError("expected Blocked")
except g.Blocked:
    assert g.STATE["blocked"] == fb_blk_before + 3, (g.STATE["blocked"], fb_blk_before)
g.assist = plain
# 50. V1-AUDIT-3: redo_note() triggers in-chat chunked retry on a 0-call truncated write_file badcall
trunc_wf = 'Writing file.\n```call write_file\n{"Path": "C:/out.md", "Content": "hello... I reached my response limit'
assert g.redo_note(trunc_wf, {"tools": TOOLS, "contents": [user("write out.md")]}) == g.BADCALL_NOTE
assert g.BADCALL_NOTE.startswith(g.IN_CHAT_NOTES)
bad_u = user("write a long report")
replies[:] = [CALL]
post({"contents": [bad_u]})
bad_chat = sent[-1][0]
valid_wf = '```call write_file\n{"Path": "C:/out.md", "Overwrite": true, "Content": "chunk 1"}\n```'
replies[:] = [trunc_wf, valid_wf]
n = len(sent)
out_bc = post({"contents": [bad_u] + did("read_file", {"Path": "C:/a.txt"})})
assert out_bc["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "write_file", out_bc
assert len(sent) == n + 2 and sent[-1][0] == bad_chat and sent[-2][0] == bad_chat, sent[n:]
assert "15,000-character chunks" in sent[-1][1]
# 51. V1-AUDIT-3: Non-destructive ClientGone before send preserves the warm session
g.SESSIONS.clear()
g.COMPACT_SESSIONS.clear()
pres_u = user("preserve session test")
replies[:] = [CALL]
post({"contents": [pres_u]})
pres_chat = sent[-1][0]
g.assist = flaky([urllib.error.URLError(ConnectionResetError(10054, "reset"))])
g.TIMING.request = {"attempts": 0, "input_chars": 0, "t0": 0.0, "gone": lambda: True}
try:
    try:
        g.reuse({"tools": TOOLS, "contents": [pres_u] + did("read_file", {"Path": "C:/a.txt"})}, "gemini-4-carbon")
        raise AssertionError("expected ClientGone")
    except g.ClientGone:
        pass
    assert pres_chat not in deleted and pres_chat in {e["session"] for e in g.SESSIONS.values()}
finally:
    g.TIMING.request = None
    g.assist = plain
# 52. V1-AUDIT-3: pre_short_circuit >= 300 threshold + post-upstream trim_restatement preserves kept session
g.SESSIONS.clear()
g.COMPACT_SESSIONS.clear()
_ans350 = "Detailed summary of the fix and verification results. " * 7  # ~378 chars (>= 300, < 600)
_done_step = {"functionCall": {"name": "update_steps", "args": {"steps": [{"title": "Fix", "status": "done"}]}}}
_tr_u = user("fix the bug and report")
_tr_body_350 = {"tools": TOOLS, "contents": [_tr_u, {"role": "model", "parts": [{"text": _ans350}, _done_step]},
                                             {"role": "user", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]}]}
assert g.pre_short_circuit(_tr_body_350) is True, "single update_steps with said >= 300 should pre-short-circuit"
# Force post-upstream trim_restatement (e.g. a non-short-circuited bookkeeping step) and prove kept session is reused next turn
replies[:] = [_ans350 + '\n```call update_steps\n{"steps": [{"title": "Fix", "status": "done"}]}\n```']
_r1 = post({"contents": [_tr_u]})
_tr_chat = sent[-1][0]
_orig_pre = g.pre_short_circuit
g.pre_short_circuit = lambda b: False
try:
    _tr_hist = [_tr_u, _r1["candidates"][0]["content"],
                {"role": "user", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]}]
    replies[:] = ["Restating the entire fix and verification results again."]
    _r2 = post({"contents": _tr_hist})
    assert _r2["candidates"][0]["content"]["parts"][0]["text"] == g.END_TURN, _r2
    assert _tr_chat not in deleted
    assert any(e["session"] == _tr_chat for e in g.SESSIONS.values())
    assert any(e["session"] == _tr_chat for e in g.COMPACT_SESSIONS.values())
    replies[:] = ["Reused after post-upstream trim."]
    _r3 = post({"contents": _tr_hist + [_r2["candidates"][0]["content"], user("follow-up question")]})
    assert _r3["candidates"][0]["content"]["parts"][0]["text"] == "Reused after post-upstream trim."
    assert sent[-1][0] == _tr_chat, f"expected kept session {_tr_chat}, got {sent[-1][0]}"
finally:
    g.pre_short_circuit = _orig_pre
# 53. sessions_state.json v2 round-trip (synced_n, file_ids metadata, compact_key/COMPACT_SESSIONS) + v1/corrupt fallback
with tempfile.TemporaryDirectory() as _st_tmp:
    _st_path = pathlib.Path(_st_tmp) / "sessions_state.json"
    g.SESSIONS.clear()
    g.COMPACT_SESSIONS.clear()
    _st_body = {"tools": TOOLS, "contents": [user("persist v2"), {"role": "model", "parts": [{"text": "reply1"}]}, user("next")]}
    _st_reply = {"role": "model", "parts": [{"text": "reply2"}]}
    g.remember(_st_body, "gemini-4-carbon", "sess-v2", _st_reply,
               file_ids=[("fid-1", "shot.png", "image/png")], synced_n=1)
    g.save_sessions_state(_st_path)
    _raw_v2 = json.loads(_st_path.read_text(encoding="utf-8"))
    assert _raw_v2["version"] == 2 and _raw_v2["sessions"][0]["synced_n"] == 1
    assert "compact_key" in _raw_v2["sessions"][0]
    g.SESSIONS.clear()
    g.COMPACT_SESSIONS.clear()
    assert g.load_sessions_state(_st_path) == 1
    _restored_e = next(iter(g.SESSIONS.values()))
    assert _restored_e["session"] == "sess-v2" and _restored_e["n"] == 1
    assert _restored_e["files"] == [("fid-1", "shot.png", "image/png")], _restored_e["files"]
    assert len(g.COMPACT_SESSIONS) == 1 and next(iter(g.COMPACT_SESSIONS.values())) is _restored_e
    # Legacy v1 string-only files and missing synced_n/compact_key load cleanly
    _v1_path = pathlib.Path(_st_tmp) / "v1.json"
    _v1_path.write_text(json.dumps({
        "version": 1, "saved_at": g.time.time(), "created": ["sess-v1"],
        "sessions": [{"n": 2, "prefix": "aa" * 8, "reply": "bb" * 8, "session": "sess-v1",
                      "used": g.time.time(), "files": ["legacy-fid"]}]
    }), encoding="utf-8")
    g.SESSIONS.clear()
    g.COMPACT_SESSIONS.clear()
    assert g.load_sessions_state(_v1_path) == 1
    assert next(iter(g.SESSIONS.values()))["files"] == [("legacy-fid", "legacy-fid", "")]
    # Corrupt / unsupported version returns 0 without raising
    _bad_path = pathlib.Path(_st_tmp) / "bad.json"
    _bad_path.write_text("{not json", encoding="utf-8")
    assert g.load_sessions_state(_bad_path) == 0
    _bad_path.write_text(json.dumps({"version": 99, "sessions": []}), encoding="utf-8")
    assert g.load_sessions_state(_bad_path) == 0
# 54. L5 & LIVE-THREADS regressions: delegated subagent summary replay, mixed bookkeeping BADCALL_NOTE, and async status poll
_sub_prompt = {"role": "user", "parts": [{"text": "Act as the research sub-agent for this task.\n\nReturn ScoutBrief."}]}
_sub_summary = ("### ScoutBrief\n" + ("Verified finding with exact file:line evidence. " * 8)).strip()
_sub_body = {
    "tools": TOOLS,
    "contents": [
        _sub_prompt,
        {"role": "model", "parts": [{"text": _sub_summary}, _done_step]},
        {"role": "user", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]},
    ],
}
assert g.pre_short_circuit(_sub_body) is True
_sub_resp = post({"contents": _sub_body["contents"]})
assert _sub_resp["candidates"][0]["content"]["parts"][0]["text"] == _sub_summary
_trans_body = {
    "tools": TOOLS,
    "contents": [
        _sub_prompt,
        {"role": "model", "parts": [{"text": ("Verified all checks passed cleanly. " * 10) + "Returning the final summary next."}, _done_step]},
        {"role": "user", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]},
    ],
}
assert g.pre_short_circuit(_trans_body) is False
_mixed_bad = '```call update_steps\n{"steps": [{"title": "S", "status": "in_progress"}]}\n```\n```call write_file\n{"Path": "a.py", "Content": "cut'
assert g.redo_note(_mixed_bad, {"tools": TOOLS, "contents": [user("write a.py")]}) == g.BADCALL_NOTE
_async_poll_body = {
    "tools": TOOLS,
    "contents": [
        user("launch and wait"),
        {"role": "model", "parts": [{"functionCall": {"name": "manage_subagents", "args": {"Action": "list"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "manage_subagents", "response": {"output": '[{"conversationId":"c1","state":"running"}]'}}}]},
    ],
}
assert g.awaited_async_in_last_batch(_async_poll_body) is True
_cp_body = {
    "tools": TOOLS,
    "contents": [{
        "role": "user",
        "parts": [{"text": "# Resuming from a compaction\n<summary>Previously read C:/repo/gemproxy.py and $brainstorming.</summary>\n\nWhat is left?"}],
    }],
}
assert g.redo_note("I have read gemproxy.py earlier; one item remains.", _cp_body) is None

# 55. v0.7.0-beta: SHA-1 prior_meta upload dedup, read_file basename alias stem match, 800k file-token rotation, transient 500 retry, EMPTY_NOTE
_b64_chart = base64.b64encode(b"CHART_PNG_DATA_V070").decode()
_alias_body = {
    "tools": TOOLS,
    "contents": [
        user("inspect the chart"),
        {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"Path": "C:/plots/latency_comparison.png"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "read_file", "response": {"output": "ok"},
                                                         "parts": [{"inlineData": {"mimeType": "image/png", "data": _b64_chart}}]}}]},
    ],
}
_, _afiles = g.build_prompt(_alias_body)
assert len(_afiles) == 1 and g._get_file_alias(_afiles[0][0]) == "latency_comparison.png"
assert g._needs_prior_files("compare latency_comparison values", [], [("fid-1", _afiles[0][0], "image/png")]) is True

# SHA-1 upload dedup inside real assist()
_real_up_count = [0]
_sv_assist_deps = (g.upload, g.call, g.SESSION_POOL)
def _cnt_up(sess, name, data, mime):
    _real_up_count[0] += 1
    return f"srv-{_real_up_count[0]}"
def _ok_stream_call(method, body, stream=False, **kw):
    if method == "widgetCreateSession":
        return {"session": {"name": "s-dedup"}}
    class _R:
        _done = False
        def read1(self, n=8192):
            if self._done:
                return b""
            self._done = True
            return json.dumps([{"streamAssistResponse": {"answer": {"replies": [{"groundedContent": {"content": {"text": "ok"}}}]}}}]).encode()
        def close(self):
            pass
    return _R()
g.upload, g.call, g.SESSION_POOL = _cnt_up, _ok_stream_call, None
try:
    _o_first = {}
    list(g._REAL_ASSIST("first", "gemini-4-carbon", files=_afiles, keep=True, out=_o_first))
    assert _real_up_count[0] == 1 and _o_first["new_file_tokens"] > 0
    _o_reused = {"prior_meta": _o_first["file_meta"]}
    list(g._REAL_ASSIST("second", "gemini-4-carbon", files=_afiles, session="s-dedup", keep=True, out=_o_reused))
    assert _real_up_count[0] == 1 and _o_reused["new_file_tokens"] == 0 and _o_reused["file_ids"] == ["srv-1"]
finally:
    g.upload, g.call, g.SESSION_POOL = _sv_assist_deps

# 800k session file-token rotation + transient 500 in-session retry + EMPTY_NOTE
assert g.redo_note("<" + "thought>silent</" + "thought>", {"tools": TOOLS, "contents": [user("run check")]}) == g.EMPTY_NOTE
assert "(tool: read_file)" in json.dumps(g.without_last_results({"contents": [r]}))
_t500_tries = [0]
_sv_a2 = g.assist
def _flaky_500_assist(prompt, model=None, files=(), session=None, keep=False, out=None, known_ids=()):
    _t500_tries[0] += 1
    if session and _t500_tries[0] == 1:
        raise RuntimeError('{"code": 500, "status": "INTERNAL"}')
    if out is not None:
        out.update(session=session or "S-500", file_ids=list(known_ids))
    return ["recovered in warm chat"]
g.assist = _flaky_500_assist
g.save_config(reuse_sessions=True, reuse_idle_minutes=60)
try:
    _b500 = {"tools": TOOLS, "contents": [user("step a")]}
    _r500_1 = g.gemini_response("ans a", "gemini-4-carbon")["candidates"][0]["content"]
    g.remember(_b500, "gemini-4-carbon", "S-WARM-500", _r500_1, file_tokens=719_900)
    _b500_next = {"tools": TOOLS, "contents": [user("step a"), _r500_1, user("step b")]}
    _res_500 = g.reuse(_b500_next, "gemini-4-carbon")
    assert _res_500 is not None and _res_500[0] == "recovered in warm chat" and _t500_tries[0] == 2

    g.remember(_b500, "gemini-4-carbon", "S-NEAR-CAP", _r500_1, file_tokens=719_900)
    _b_cap = {"tools": TOOLS, "contents": [user("step a"), _r500_1, pic]}
    assert g.reuse(_b_cap, "gemini-4-carbon") is None
    assert "S-NEAR-CAP" in deleted
finally:
    g.assist = _sv_a2
print("reuse OK")

# 56. v0.8.0-beta: T3 delegate_task summary replay, eager mcp_* + [MCP-STEER] async wait, created pruning, warm-reuse prep_s
_t3_peer_banner = "[T3 Code: the agent in T3 " + 'thread "cf1fee37" sent this message, not the user.]'
_t3_child_prompt = {"role": "user", "parts": [{"text": (
    "## T3 Code interaction mode: Default\n\nPrefer reasonable assumptions.\n"
    + "x" * 3500 + "\n" + _t3_peer_banner + "\n\nAct as the review sub-agent for this task.\nReturn findings."
)}]}
_t3_child_body = {
    "tools": TOOLS,
    "contents": [
        _t3_child_prompt,
        {"role": "model", "parts": [{"text": _sub_summary}, _done_step]},
        {"role": "user", "parts": [{"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}}]},
    ],
}
assert g._is_delegated_subagent(_t3_child_body) is True
assert g.pre_short_circuit(_t3_child_body) is True
_t3_child_resp = post({"contents": _t3_child_body["contents"]})
assert _t3_child_resp["candidates"][0]["content"]["parts"][0]["text"] == _sub_summary

_eager_async_body = {
    "tools": TOOLS,
    "contents": [
        user("spawn worker"),
        {"role": "model", "parts": [{"functionCall": {"name": "mcp_t3-code_delegate_task", "args": {"task": "audit", "mode": "async"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "mcp_t3-code_delegate_task", "response": {"status": "accepted", "taskId": "t-99", "output": "Completion wakes this thread."}}}]},
        {"role": "model", "parts": [{"text": "Standing by for t-99."}]},
        user("Context from peer T3 thread:\n\n[" + "MCP-STEER] Tick update: keep cooking."),
    ],
}
assert g.awaited_async_in_last_batch(_eager_async_body) is True

_eager_status_body = {
    "tools": TOOLS,
    "contents": [
        user("check worker"),
        {"role": "model", "parts": [{"functionCall": {"name": "mcp_t3-code_task_status", "args": {"taskId": "t-99"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "mcp_t3-code_task_status", "response": {"output": '{"workState":"working"}'}}}]},
    ],
}
assert g.awaited_async_in_last_batch(_eager_status_body) is True

_mt_list_body = {
    "tools": TOOLS,
    "contents": [
        user("check bg tasks"),
        {"role": "model", "parts": [{"functionCall": {"name": "manage_task", "args": {"Action": "list"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "manage_task", "response": {"output": '[{"taskId":"t1","isDaemon":false}]'}}}]},
    ],
}
assert g.awaited_async_in_last_batch(_mt_list_body) is True

with tempfile.TemporaryDirectory() as _cap_td:
    _cap_p = pathlib.Path(_cap_td) / "sessions_state.json"
    g.SESSIONS.clear()
    g.COMPACT_SESSIONS.clear()
    with g.CREATED_LOCK:
        g.CREATED.clear()
        for _i in range(1200):
            g.CREATED.add(f"sessions/retired-{_i:04d}")
        g.CREATED.add("sessions/active-keep")
    g.remember({"tools": TOOLS, "contents": [user("keep")]}, "gemini-4-carbon", "sessions/active-keep", {"role": "model", "parts": [{"text": "ok"}]})
    g.save_sessions_state(_cap_p)
    _cap_json = json.loads(_cap_p.read_text(encoding="utf-8"))
    assert len(_cap_json["created"]) == 1025 and "sessions/active-keep" in _cap_json["created"]
    assert "sessions/retired-1199" in _cap_json["created"] and "sessions/retired-0000" not in _cap_json["created"]

# D1 & fenced-turn0 regressions: task_cancel / completed task_status / Status: DONE clear prior async launches
_cancel_seq = {
    "tools": TOOLS,
    "contents": [
        user("delegate then cancel"),
        {"role": "model", "parts": [{"functionCall": {"name": "mcp_t3-code_delegate_task", "args": {"task": "x", "mode": "async"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "mcp_t3-code_delegate_task", "response": {"status": "accepted", "taskId": "t-cancel-1", "output": "Completion wakes this thread."}}}]},
        {"role": "model", "parts": [{"functionCall": {"name": "mcp_t3-code_tool_call", "args": {"name": "task_cancel", "arguments": {"taskId": "t-cancel-1"}}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "mcp_t3-code_tool_call", "response": {"status": "cancelled", "output": "Cancelled"}}}]},
    ],
}
assert g.awaited_async_in_last_batch(_cancel_seq) is False

_done_status_seq = {
    "tools": TOOLS,
    "contents": [
        user("run bg then status done"),
        {"role": "model", "parts": [{"functionCall": {"name": "run_command", "args": {"CommandLine": "x"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "run_command", "response": {"output": "Tool is running as a background task with task id: conv/task-77"}}}]},
        {"role": "model", "parts": [{"functionCall": {"name": "manage_task", "args": {"Action": "status", "TaskId": "conv/task-77"}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "manage_task", "response": {"output": "Task: conv/task-77\nStatus: DONE\n"}}}]},
    ],
}
assert g.awaited_async_in_last_batch(_done_status_seq) is False

_fenced_interactive = {
    "contents": [{"role": "user", "parts": [{"text": "Look at this snippet:\n```text\nAct as the review sub-agent for this task.\n```"}]}]
}
assert g._is_delegated_subagent(_fenced_interactive) is False

# v1.0.0: stateless Turn-0 subagent classification & was_trimmed redo suppression
assert g._is_delegated_subagent({"contents": [user('[T3 Code: the agent in T3 thread "t1" sent this message, not the user.]\nCheck status')]}) is False
assert g._is_delegated_subagent({"contents": [{"role": "user", "parts": [{"text": "## T3 Code"}, {"text": "Act as the review sub-agent for this task."}]}]}) is True
assert g._is_delegated_subagent({"contents": [user("Quoted `Act as the review sub-agent for this task.` inline")]}) is False
_cs_open, _cs_close = "<" + "CONTEXT_SUMMARY>", "</" + "CONTEXT_SUMMARY>"
_greedy_compact = {
    "contents": [user(f"{_cs_open}old {_cs_close} nested\n```text\nAct as the review sub-agent for this task.\n{_cs_close}\nContinue top-level work")]
}
assert g._is_delegated_subagent(_greedy_compact) is False

_sm_open, _sm_close = "<" + "SYSTEM_MESSAGE>", "</" + "SYSTEM_MESSAGE>"
assert g._is_native_subagent({"contents": [user(f"{_sm_open}\n[Message] timestamp=2026-12-15T00:00:00Z sender=system content=Wake\n{_sm_close}")]}) is False
assert g._is_native_subagent({"contents": [user(f"{_sm_open}\n[Message] timestamp=2026-12-15T00:00:00Z sender=40f18414-21a1-4cde-8f44-e22d5161a4b8/task-22 content=Done\n{_sm_close}")]}) is False
assert g._is_native_subagent({"contents": [user(f"{_sm_open}\n[Message] timestamp=2026-12-15T00:00:00Z sender=40f18414-21a1-4cde-8f44-e22d5161a4b8 content=Audit repo\n{_sm_close}")]}) is True

with tempfile.TemporaryDirectory() as _wt_td:
    _wt_saved = (g.HERE, g.CONFIG, g.assist, g.discard, g.log)
    g.HERE = pathlib.Path(_wt_td)
    g.CONFIG = g.HERE / "config.json"
    g.discard = lambda name: None
    g.log = lambda *a: None
    _wt_calls = []
    _summary_line = ("Verified all modules and tests across the repository. " * 7).strip()
    def _wt_assist(prompt, model=None, files=(), **kw):
        _wt_calls.append(prompt)
        if kw.get("out") is not None:
            kw["out"]["session"] = "sessions/wt-1"
        return ["All steps are now complete and verified."]
    g.assist = _wt_assist
    _wt_srv = g.ThreadingHTTPServer(("127.0.0.1", 0), g.H)
    threading.Thread(target=_wt_srv.serve_forever, daemon=True).start()
    try:
        _wt_body = {
            "tools": [{"functionDeclarations": [{"name": "update_steps"}, {"name": "manage_task"}]}],
            "contents": [
                user("Act as the implementation sub-agent for this task.\nFinish step."),
                {"role": "model", "parts": [
                    {"text": _summary_line},
                    {"functionCall": {"name": "update_steps", "args": {"steps": [{"title": "Finish step", "status": "done"}]}}},
                    {"functionCall": {"name": "manage_task", "args": {"Action": "list"}}},
                ]},
                {"role": "user", "parts": [
                    {"functionResponse": {"name": "update_steps", "response": {"output": "OK"}}},
                    {"functionResponse": {"name": "manage_task", "response": {"output": "No running tasks."}}},
                ]},
            ],
        }
        _wt_req = urllib.request.Request(
            f"http://127.0.0.1:{_wt_srv.server_address[1]}/v1beta/models/gemini-4-carbon:generateContent",
            json.dumps(_wt_body).encode(),
            {"content-type": "application/json"},
        )
        _wt_out = json.load(urllib.request.urlopen(_wt_req, timeout=5))
        assert len(_wt_calls) == 1, len(_wt_calls)
        assert _wt_out["candidates"][0]["content"]["parts"][0]["text"] == _summary_line
    finally:
        _wt_srv.shutdown()
        _wt_srv.server_close()
        g.HERE, g.CONFIG, g.assist, g.discard, g.log = _wt_saved
print("v1.0.0 reuse, eager async & created bound OK")
