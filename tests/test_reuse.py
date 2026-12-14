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
    assert parts[0]["functionCall"]["name"] == "read_file" and g.INTENT_NOTE in sent[-1][1], (said_only, parts)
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
g.assist, g.SIZE_LIMIT[0] = real_assist, 10 ** 9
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
assert len(sent) == n + 1 and parts == [{"text": g.END_TURN}], (parts, sent[n:])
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
print("reuse OK")
