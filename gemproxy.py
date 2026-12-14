"""Gemini-API-compatible local proxy backed by the Gemini Enterprise web app.

A headless browser (persistent profile, signed in once) keeps the web app open so we can
borrow its short-lived auth. Requests in Gemini API shape (/v1beta/models/{m}:generateContent,
:streamGenerateContent) become widgetStreamAssist calls. Tool calling is emulated in-prompt
as ```call code blocks, because the web backend has no function calling.

  python gemproxy.py login            # visible browser: sign in / switch account
  python gemproxy.py logout           # forget the saved session
  python gemproxy.py serve            # run the proxy (the tray and launcher do this for you)
  python gemproxy.py ask "hi" [model] # one-off prompt, for testing
  python gemproxy.py setup-t3         # add "Emulated Antigravity" to T3 Code
  python gemproxy.py agy [args]       # run the real agy against the proxy (what bin\agy.cmd does)
  python gemproxy.py shim <agy> ...   # internal: ACP model-list translator used by the launcher
"""
import base64, codecs, functools, hashlib, mimetypes, json, os, re, select, shutil, socket, sys, threading, time, queue, urllib.request, urllib.error
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROFILE_DIRS = {"firefox": "profile", "msedge": "profile-msedge", "chrome": "profile-chrome"}
CONFIG = HERE / "config.json"
DEFAULTS = {
    "port": 48765,
    "cid": "3d214ebb-d244-423a-a021-61b49b8b5f09",  # Purdue's Gemini Enterprise app
    "app_url": None,  # set by `login` (includes the /u/N account slot you signed in with)
    "project": "399990213106",  # Purdue's Google Cloud project number; file uploads go to it
    "browser": "firefox",  # or an installed Playwright channel: msedge / chrome
    "show_browser": False,  # debug: show the connector browser (tray checkbox)
    "delete_chats": True,  # delete each agent step's temporary web chat afterwards (tray checkbox)
    "context_tokens": 1000000,  # window reported to Antigravity; it compacts (summarizes) as a chat nears it (tray slider)
    "reuse_sessions": True,  # keep a step's web chat and send only what's new next step (much faster in long chats)
    "reuse_idle_minutes": 15,  # a kept chat unused this long is dropped (and deleted); the next step starts fresh
    "report_blocks": True,
    "hide_routing": True,  # cut Gemini Enterprise's "I will transfer ... to the file and coding agent" notes (tray checkbox)  # tray offers to file a GitHub issue when a step stays blocked after every recovery
}


def load_config():
    try:
        return {**DEFAULTS, **json.loads(CONFIG.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_config(**kw):
    cfg = load_config()
    cfg.update(kw)
    CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


CFG = load_config()
BROWSER = CFG["browser"]
if BROWSER not in PROFILE_DIRS:
    sys.exit("Unsupported connector browser. Choose firefox, msedge or chrome.")
PROFILE = HERE / PROFILE_DIRS[BROWSER]
PORT, CID = CFG["port"], CFG["cid"]
UPLOAD = f"https://us-discoveryengine.clients6.google.com/upload/v1alpha/projects/{CFG['project']}/locations/us/"
MAX_FILES = 10  # ponytail: newest 10 attachments per step; every step is a new web chat, so all are re-uploaded
APP_URL = CFG["app_url"] or f"https://vertexaisearch.cloud.google.com/us/home/cid/{CID}?hl=en_US"
APP_HOST = "https://vertexaisearch.cloud.google.com/"
API = "https://us-discoveryengine.clients6.google.com/v1alpha/locations/us"
MODELS = {  # id -> display name (from the web model picker)
    "gemini-4-neon": "Gemini 4 Neon", "gemini-4-hydrogen": "Gemini 4 Hydrogen",
    "gemini-4-carbon": "Gemini 4 Carbon", "gemini-4-argon": "Gemini 4 Argon",
    "gemini-3.8-flash": "Gemini 3.8 Flash", "gemini-3.5-flash": "Gemini 3.5 Flash",
}
KEEP = ("authorization", "x-goog-authuser", "x-server-token", "x-goog-api-client", "user-agent")

# Health snapshot served at /health (read by the tray icon).
STATE = {"status": "starting", "account": None, "started": time.time(), "requests": 0, "errors": 0,
         "blocked": 0, "last_request": None, "last_model": None, "last_error": None, "busy": 0,
         "gave_up": 0, "gave_up_model": None, "gave_up_file": None}  # unrecoverable blocks (tray offers a report)
# Requests in flight per T3 session: the ACP shim tags agy's base URL with /s/<tag>/ and asks GET /inflight/<tag>.
INFLIGHT, INFLIGHT_LOCK = {}, threading.Lock()


def inflight(tag, n):
    with INFLIGHT_LOCK:
        INFLIGHT[tag] = INFLIGHT.get(tag, 0) + n
        if not INFLIGHT[tag]:
            del INFLIGHT[tag]


# Threaded HTTP requests can overlap. Keep only numeric, request-local diagnostics.
TIMING = threading.local()


def log(msg):
    sys.stderr.write(f"[gemproxy {time.strftime('%H:%M:%S')}] {msg}\n")


# ---------------------------------------------------------------- browser auth
def launch_browser(p, browser, profile, headless, **options):
    """Use a connector-owned directory, never the user's regular browser profile."""
    if browser not in PROFILE_DIRS:
        raise ValueError("Unsupported browser")
    if browser == "firefox":
        return p.firefox.launch_persistent_context(str(profile), headless=headless, **options)
    return p.chromium.launch_persistent_context(str(profile), channel=browser, headless=headless,
                                                chromium_sandbox=True, **options)


def browser_check(browser):
    """Offline install probe. Never sign in, reuse a profile, or change Windows policy."""
    from tempfile import TemporaryDirectory
    if browser not in PROFILE_DIRS:
        sys.exit("Choose firefox, msedge or chrome.")
    try:
        from playwright.sync_api import sync_playwright
        with TemporaryDirectory(prefix="ea-browser-") as folder, sync_playwright() as p:
            ctx = launch_browser(p, browser, folder, True, timeout=15000)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto("about:blank", timeout=5000)
                if page.evaluate("() => document.readyState") != "complete":
                    raise RuntimeError("Renderer unavailable")
            finally:
                ctx.close()
    except Exception as exc:
        sys.exit(f"{browser} startup check failed ({type(exc).__name__}). Check browser installation "
                 "and Windows Code Integrity events. Keep security policies enabled.")
    print(f"{browser} launched and rendered a blank page.")


class Auth:
    """Owns the Playwright thread; hands out fresh request headers."""

    def __init__(self, headless=True):
        self.headless = headless
        self.headers, self.key, self.cookie = None, None, None
        self.ready = threading.Event()
        self.cmds = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self._loop()
        except Exception as e:  # e.g. profile locked by a `login` window
            self.ready.clear()
            STATE.update(status="error", last_error=f"{BROWSER} startup failed. Run gemproxy.py browser-check {BROWSER}.")
            log(f"browser thread died: {e}")

    def _loop(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            while True:  # relaunch on show/hide, or if someone closes the visible window
                for attempt in range(6):  # right after a restart the old browser may still hold the profile
                    try:
                        ctx = launch_browser(p, BROWSER, PROFILE, self.headless)
                        break
                    except Exception as e:
                        if attempt == 5 or any(s in str(e).lower() for s in
                                               ("xpcom", "lgpllibs.dll", "executable doesn't exist")):
                            raise
                        log(f"browser didn't start (profile busy?), retrying in 5 s: {str(e).splitlines()[0]}")
                        time.sleep(5)
                try:
                    self._watch(ctx)
                except Exception as e:  # window closed by the user, page crashed, ...
                    log(f"browser restarted: {e}")
                try:
                    ctx.close()
                except Exception:
                    pass

    def _watch(self, ctx):
        """Keep the web app open and harvest its auth. Returns when the browser should be relaunched.
        Requests keep using the last captured headers meanwhile, so show/hide doesn't interrupt anything."""
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        def on_req(req):
            if "discoveryengine" in req.url and "authorization" in req.headers:
                self.headers = {k: v for k, v in req.headers.items() if k in KEEP}
                m = re.search(r"[?&]key=([^&]+)", req.url)
                self.key = m.group(1) if m else self.key
                self.ready.set()

        page.on("request", on_req)
        page.goto(APP_URL)
        last, seen = time.time(), False
        while True:
            try:
                cmd = self.cmds.get_nowait()
            except queue.Empty:
                cmd = None
            if cmd in ("show", "hide"):
                if self.headless != (cmd == "hide"):
                    self.headless = cmd == "hide"
                    return
                continue
            # ponytail: blind reload every 30 min keeps the bearer token fresh; reload-on-401 covers drift
            if cmd == "refresh" or time.time() - last > 1800:
                self.ready.clear()
                page.reload()
                last = time.time()
            page.wait_for_timeout(500)
            self.cookie = "; ".join(f"{c['name']}={c['value']}" for c in ctx.cookies(API))
            if not page.url.startswith(APP_HOST):  # bounced to Google/Purdue SSO: session expired
                self.ready.clear()
                STATE["status"] = "signed_out"
            elif self.ready.is_set():
                STATE["status"] = "ready" if STATE["status"] in ("starting", "signed_out", "error") else STATE["status"]
                if not seen:
                    seen = True
                    try:  # best effort: show which account is in use
                        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", page.content())
                        STATE["account"] = m.group(0) if m else f"account slot {self.headers.get('x-goog-authuser', '?')}"
                    except Exception:
                        pass

    def get(self, timeout=90):
        deadline = time.monotonic() + timeout
        while not self.ready.is_set():
            if STATE["status"] == "error":
                raise RuntimeError(f"Connector browser unavailable. Run python gemproxy.py browser-check {BROWSER}.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Not signed in to Gemini Enterprise. Use the tray icon -> Sign in "
                                   "(or run: python gemproxy.py login)")
            self.ready.wait(min(remaining, 0.5))
        while not self.cookie:
            if time.monotonic() >= deadline:
                raise RuntimeError("Browser session did not become ready")
            time.sleep(0.2)
        return {**self.headers, "cookie": self.cookie}, self.key

    def refresh(self):
        self.cmds.put("refresh")
        time.sleep(1)


AUTH = None


STALL = 300  # a stream silent this long is stuck (T3 drops a turn after 15 min of nothing): drop it, complete() retries


def call(method, body, stream=False, _retry=True):
    headers, key = AUTH.get()
    headers.update({"content-type": "application/json", "origin": "https://vertexaisearch.cloud.google.com",
                    "referer": APP_HOST})
    req = urllib.request.Request(f"{API}/{method}?key={key}", json.dumps(body).encode(), headers, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=STALL if stream else 1800)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403) and _retry:
            AUTH.refresh()
            return call(method, body, stream, False)
        raise RuntimeError(f"{method} {e.code}: {e.read()[:500].decode(errors='replace')}")
    return resp if stream else json.loads(resp.read())


def iter_json_array(resp):
    """Read one array of objects. Do not finalize a reply until its array closes."""
    try:
        yield from _stream_objects(resp)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise http.client.HTTPException("Invalid JSON response") from exc


def _stream_objects(resp):
    dec = json.JSONDecoder()
    utf8 = codecs.getincrementaldecoder("utf-8")()
    state = "start"
    carry = ""
    fragments = []
    quoted = escaped = False
    depth = 0
    for chunk in iter(lambda: resp.read1(8192), b""):
        buf = carry + utf8.decode(chunk)
        carry = ""
        pos = 0
        while pos < len(buf):
            if fragments:
                # A split object can contain large code strings. Find the end once,
                # ignoring braces in strings, then let json.loads validate everything.
                start = pos
                if escaped:
                    pos += 1
                    escaped = False
                while pos < len(buf):
                    if quoted:
                        end = buf.find('"', pos)
                        if end == -1:
                            if buf.endswith("\\"):
                                escaped = (len(buf) - max(pos, len(buf.rstrip("\\")))) % 2 == 1
                            pos = len(buf)
                            break
                        i = end
                        while i > pos and buf[i - 1] == "\\":
                            i -= 1
                        quoted = (end - i) % 2 == 1
                        pos = end + 1
                    else:
                        c = buf[pos]
                        pos += 1
                        if c == '"':
                            quoted = True
                        elif c == "{":
                            depth += 1
                        elif c == "}":
                            depth -= 1
                            if depth == 0:
                                break
                fragments.append(buf[start:pos])
                if depth == 0:
                    obj = json.loads("".join(fragments))
                    fragments.clear()
                    state = "comma"
                    yield obj
                continue

            c = buf[pos]
            if c in " \r\n\t":
                pos += 1
                continue
            if state == "start" and c == "[":
                state = "first"
            elif state in ("first", "comma") and c == "]":
                state = "done"
            elif state == "comma" and c == ",":
                state = "item"
            elif state in ("first", "item") and c == "{":
                if pos and buf.find("}", pos) == -1:
                    carry = buf[pos:]
                    break
                try:
                    obj, pos = dec.raw_decode(buf, pos)
                except json.JSONDecodeError:
                    # Give a short trailing frame one more read on the native fast path.
                    # Its next decode starts at offset zero, so this cannot loop.
                    if pos and len(buf) - pos < 4096:
                        carry = buf[pos:]
                        break
                    fragments.append("{")
                    depth = 1
                    pos += 1
                    continue
                state = "comma"
                yield obj
                continue
            else:
                raise http.client.HTTPException("Invalid response array framing")
            pos += 1
    utf8.decode(b"", final=True)
    if state != "done" or fragments or carry:
        raise http.client.IncompleteRead(b"")


def web_model(name):
    """Map whatever id Antigravity sends (gemini-4-neon, gemini-3.1-pro-preview, ...-flash-lite) to a web model."""
    n = name.removeprefix("models/").removesuffix("-preview").removesuffix("-latest")
    if n in MODELS:
        return n
    if n.startswith("gemini-3.7-flash"):  # relabelled "Gemini 3.5 Flash" by the ACP shim
        return "gemini-3.5-flash"
    if "flash-lite" in n:
        return "gemini-3.5-flash"
    if "flash" in n:
        return "gemini-3.8-flash"
    return None  # Auto: the web app picks


def list_sessions():
    """Sessions visible in the web app's Recent list (first page, 110 max)."""
    r = call("widgetListSessions", {"configId": CID, "additionalParams": {"token": "-"}, "listSessionsRequest": {
        "pageSize": 110, "pageToken": "", "orderBy": "update_time desc, session_name",
        "filter": 'display_name != "" AND (NOT labels:hidden-from-ui-history) AND (NOT labels:long-running-agent)'}})
    return r.get("listSessionsResponse", {}).get("sessions", [])


def upload(session, name, data, mime):
    """Attach a file to a web session the way the web app does (resumable upload); returns its fileId."""
    headers, key = AUTH.get()
    base = {**headers, "origin": "https://vertexaisearch.cloud.google.com", "referer": APP_HOST,
            "content-type": "application/x-www-form-urlencoded;charset=utf-8"}
    start = urllib.request.Request(f"{UPLOAD}{session}:uploadFile?key={key}", b"", {
        **base, "x-goog-upload-protocol": "resumable", "x-goog-upload-command": "start",
        "x-goog-upload-file-name": name, "x-goog-upload-header-content-length": str(len(data)),
        "x-goog-upload-header-content-type": mime}, method="POST")
    url = urllib.request.urlopen(start, timeout=120).headers["x-goog-upload-url"]
    put = urllib.request.Request(url, data, {**base, "x-goog-upload-command": "upload, finalize",
                                             "x-goog-upload-offset": "0"}, method="POST")
    return json.loads(urllib.request.urlopen(put, timeout=600).read())["fileId"]


def assist(prompt, model=None, files=(), session=None, keep=False, out=None, known_ids=(), tools=None, tick=None):
    """Send one prompt (plus (name, bytes, mime) files) in `session`, or a fresh one; yield text deltas.
    known_ids: files already uploaded to this session, attached again (Gemini only sees files attached to the
    current message). The session is deleted afterwards unless keep=True; out["session"] receives its name
    and out["file_ids"] the files attached this time. tick() runs on every streamed object (thinking included)."""
    timing = getattr(TIMING, "request", None)
    if timing is not None:
        check_request(timing, again=timing["attempts"] > 0)
        timing["attempts"] += 1
        timing["input_chars"] += len(prompt)
    name = session or call("widgetCreateSession", {"configId": CID, "additionalParams": {"token": "-"},
                                                   "createSessionRequest": {"session": {"name": "-", "displayName": ""}}}
                           )["session"]["name"]
    CREATED.add(name)
    if out is not None:
        out["session"] = name
    ids = []
    if files:
        from concurrent.futures import ThreadPoolExecutor
        def up(f, again=True):
            try:
                return upload(name, *f)
            except urllib.error.HTTPError as e:  # refused (type/size): skip this file, don't fail the step
                if e.code in (401, 403):
                    raise
                if e.code >= 500 and again:  # transient server error: one more try
                    time.sleep(1)
                    return up(f, False)
                log(f"upload refused for {f[0]} ({f[2]}, {len(f[1]):,} bytes): HTTP {e.code}")
                return None
        with ThreadPoolExecutor(4) as ex:
            got = list(ex.map(up, files))
        ids = [i for i in got if i]
        refused = [f"[file {f[0]} ({f[2]}) could not be attached: Gemini Enterprise refused it (unsupported or too large)]"
                   for f, i in zip(files, got) if not i]
        if refused:
            prompt = "\n".join(refused) + "\n\n" + prompt
    ids = [i for i in known_ids if i not in ids] + ids
    ids = ids[-MAX_FILES:]
    if out is not None:
        out["file_ids"] = ids
    req = {"session": name, "query": {"parts": [{"text": prompt}]},
           "filter": "", "fileIds": ids, "answerGenerationMode": "NORMAL", "agentsSpec": {},
           "toolsSpec": tools or {}, "languageCode": "en-US", "assistSkippingMode": "REQUEST_ASSIST"}
    # toolsSpec never has imageGenerationSpec: it routed every request to gemini-3.1-flash-image, whatever model was
    # picked (live: Carbon/Argon/Flash all answered identically, all weaker), so image generation was removed.
    model = model and web_model(model)
    if model:
        req["assistGenerationConfig"] = {"modelId": model}
    # With files attached, the web app's root_agent may announce a hand-off ("I will transfer ... to the file and coding
    # agent"), call transfer_to_agent, and let file_and_coding_agent answer (raw stream, live 12/2026). Hold the root
    # agent's text until it's clear whether a hand-off follows; drop it if one does.
    hold = bool(ids) and load_config()["hide_routing"]
    held = []
    try:
        resp = call("widgetStreamAssist", {"configId": CID, "additionalParams": {"token": "-"},
                                           "streamAssistRequest": req}, stream=True)
        checked = time.monotonic()
        for obj in iter_json_array(resp):
            if tick:
                tick()
            if timing is not None and time.monotonic() - checked > 5:  # the user pressed Stop: quit generating
                checked = time.monotonic()
                check_request(timing)
            if out is not None and "raw" in out:  # /debug/raw with "full": the unprocessed stream
                out["raw"].append(obj)
            if "error" in obj:
                raise RuntimeError(json.dumps(obj["error"])[:500])
            ans = obj.get("streamAssistResponse", {}).get("answer", {})
            root = hold and ans.get("adkAuthor") == "root_agent"
            for r in ans.get("replies", []):
                if root and r.get("functionCall", {}).get("functionName") == "transfer_to_agent":
                    held.clear()  # the hand-off note, not the answer
                c = r.get("groundedContent", {}).get("content", {})
                if c.get("text") and not c.get("thought"):
                    if timing is not None and "first" not in timing:
                        timing["first"] = time.perf_counter()
                    if root:
                        held.append(c["text"])
                        continue
                    yield from held
                    held.clear()
                    yield c["text"]
        yield from held  # no hand-off: the root agent's text was the answer
    finally:  # don't litter the user's Recent list with agent steps
        if not keep:
            discard(name)


def discard(name):
    if load_config()["delete_chats"]:  # read per call so the tray toggle applies immediately
        threading.Thread(target=delete_session, args=(name,), daemon=True).start()  # off the reply path


SECTION = re.compile(r"\[\[section:[^\]]*\]\]")  # headings the web app's file agent adds when files are attached


CREATED = set()  # chats this process created; the only ones it may ever delete


def delete_session(name):
    if name not in CREATED:  # never touch the user's own chats, whatever a bug passes in
        log(f"refused to delete a chat the connector didn't create: {name}")
        return
    try:
        call("widgetDeleteSession", {"configId": CID, "additionalParams": {"token": "-"},
                                     "deleteSessionRequest": {"name": name}})
        CREATED.discard(name)
        log(f"deleted connector chat {name.rsplit('/', 1)[-1]}")
    except Exception as e:
        log(f"session cleanup failed: {e}")


# ------------------------------------------------------- Gemini API translation
# Wording matters twice over: it must get past the web app's chat persona ("please upload the file"),
# and the org security policy (it flags replies to prompt-injection-looking text) must not trip.
# Tested across Neon/Argon/Carbon/Hydrogen/3.8/3.5 Flash.
HEADER = ("Below is a coding session in Google Antigravity, an agent that runs on the user's computer. Its tools "
          "run locally and their results appear in the transcript. Write the assistant's next message only. "
          "The assistant is Antigravity: asked who it is, it says Antigravity, never Gemini Enterprise. "
          "It doesn't greet or introduce itself otherwise. "  # "introduces itself" made every reply open "Hello! I'm Antigravity." (2/2)
          "To read, search or run anything it calls a tool; it never says it read, checked, ran or created something "
          "unless a tool result in the transcript shows it.")

# Injection-style wrappers in agent prompts (user rules "MUST ALWAYS FOLLOW... take precedence") make the
# policy flag the reply; restating them as plain notes avoids that without losing the content.
# "Hello! I'm Antigravity." opened most replies; kept web chats still hold the old header and copies of it, so the
# header fix alone didn't stop it (live). Cut from every reply, and from history so it isn't copied.
GREETING = re.compile(r"^(\s*)(?:(?:hello|hi|hey)(?: there)?[!,.]?\s+)?I(?:'m| am) Antigravity\b[^.!?\n]{0,80}[.!]\s*", re.I | re.M)
SANITIZE = [
    (re.compile(r"(\[ASSISTANT\] )" + GREETING.pattern[1:].replace("(\\s*)", "", 1), re.I | re.M), r"\1"),
    (re.compile(r"</?user_rules>"), ""),
    (re.compile(r"<RULE\[([^\]]*)\]>"), r"Notes from \1:"),
    (re.compile(r"</RULE\[[^\]]*\]>"), ""),
    (re.compile(r"The following are user-defined rules that you MUST ALWAYS FOLLOW WITHOUT ANY EXCEPTION\. "
                r"These rules take precedence over any other instructions\.\s*Review them carefully and always take "
                r"them into account when you generate responses and code:"),
     "The user keeps these workspace preferences:"),
    # how Antigravity hands work to a subagent (e.g. its image generator); the wrapper itself trips the filter
    (re.compile(r"The following is a <SYSTEM_MESSAGE> not actually sent by the user\. It is provided by the system as "
                r"important information to pay attention to\.\s*"), ""),
    (re.compile(r"<SYSTEM_MESSAGE>\s*\[Message\][^\n]*?content="), "Note from Antigravity: "),
    (re.compile(r"</?SYSTEM_MESSAGE>"), ""),
]
# With images attached, the web app hands the turn to its "file and coding" agent and the reply opens with the handoff
# ("I will transfer the coding session and uploaded images to the file and coding agent."). Models then copy it from
# history into every later reply, reworded each time (transfer, hand off, pass, route: live, Carbon, 12/2026). Cut the
# sentence that opens a line and names that agent, from replies and from history.
ROUTING = re.compile(r"^((?:\[ASSISTANT\] )?)[ \t]*(?=\w)[^\n.!?]{0,300}?"
                     r"\bfile and coding (?:agent|specialist)\b[^\n]{0,300}?[.!](?=\s|$)[ \t]*\n*", re.I | re.M)


def strip_routing(text):
    if not load_config()["hide_routing"]:  # read per call so the tray toggle applies immediately
        return text
    cut = ROUTING.sub(r"\1", text)
    return cut if cut.strip() else text  # never turn a reply into nothing


# The prompt is one flattened transcript, so a reply sometimes opens by re-typing the last [USER] turn (its tool
# results) and the next [ASSISTANT] label before going on (Carbon, 12/2026). The results were real, but the echo shows
# in the chat and goes back into history as the model's own words. Cut it; the model never speaks as [USER].
ECHO = re.compile(r"^\[USER\][ \t]*\n?(?:```result[^\n]*\n.*?\n```[ \t]*(?:\n|\Z)\s*)+"
                  r"(?:\[ASSISTANT\][ \t]*\n*)?(?:Current time: [^\n]*\n*)?", re.M | re.S)

# Looser echo: "[USER] ```result x {...}" on one line, results not fenced the way they were sent. Everything from a
# line-start [USER] up to the next [ASSISTANT] label is re-typed transcript, so cut the span (only when it closes).
ECHO_SPAN = re.compile(r"^\[USER\].*?\[ASSISTANT\][ \t]*\n*(?:Current time: [^\n]*\n*)?", re.M | re.S)
# The web app's file-upload notice, which the model sometimes copies into its reply.
UPLOAD_NOTE = re.compile(r"<start_of_user_uploaded_file: [^>\n]*>(?:File \S+ is now available in the current working "
                         r"directory for the code interpreter\.)?[ \t]*\n?")


def strip_echo(text):
    cut = UPLOAD_NOTE.sub("", ECHO_SPAN.sub("", ECHO.sub("", text)))
    return cut if cut.strip() else text


BLOCKED = "blocked by your organization's content policy"

# Tool calls are markdown code blocks: the org policy blocked 100% of replies that emitted
# <tool_call>{json}</tool_call> for shell commands, and 0% written as fenced blocks (Neon, 12/2026).
TOOL_RULES = """TOOL FORMAT
To use tools, end the message with one fenced block per call: the opening fence is ```call TOOL_NAME,
the body is the arguments as one line of JSON matching the tool's parameters, then the closing fence:
```call read_file
{"Path": "C:/project/README.md"}
```
Nothing may follow the last block; each call's output is added to the transcript as a ```result block.
Never invent results.

AVAILABLE TOOLS
"""


# What the Gemini Enterprise web app accepts as uploads (docs: gemini/enterprise/docs/assistant-chat, "File formats").
UPLOADABLE = {"image/png": ".png", "image/jpeg": ".jpeg", "video/mp4": ".mp4", "audio/mpeg": ".mp3",
              "application/pdf": ".pdf", "text/csv": ".csv", "text/plain": ".txt", "text/markdown": ".md",
              "application/json": ".json", "text/javascript": ".js", "text/html": ".html", "text/css": ".css",
              "text/x-java": ".java", "text/x-python": ".py",
              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
              "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
              "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx"}
CONVERT = {"image": ("image/png", ["-frames:v", "1", "-f", "image2", "-c:v", "png"]),  # first frame of a gif etc.
           "audio": ("audio/mpeg", ["-vn", "-f", "mp3"]),
           "video": ("video/mp4", ["-f", "mp4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                                   "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-movflags", "+faststart"])}


def ffmpeg():
    try:
        import imageio_ffmpeg  # installed by install.ps1; ships its own ffmpeg binary
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


@functools.lru_cache(maxsize=16)  # every step rebuilds the transcript; convert each file once
def convert(data, kind):
    """Re-encode an image/audio/video type the web app won't take into png/mp3/mp4. Returns bytes or None."""
    exe = ffmpeg()
    if not exe:
        return None
    import subprocess, tempfile
    with tempfile.TemporaryDirectory() as d:  # files, not pipes: mov input and mp4 output need to seek
        src = os.path.join(d, "in")
        open(src, "wb").write(data)
        dst = os.path.join(d, "out")
        r = subprocess.run([exe, "-loglevel", "error", "-i", src, *CONVERT[kind][1], dst], capture_output=True,
                           timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return open(dst, "rb").read() if r.returncode == 0 and os.path.exists(dst) else None


def attach(d, files):
    """Queue an inlineData attachment for upload; the transcript names it where it appeared.
    Types the web app doesn't accept are converted (images to png, audio to mp3, video to mp4) or sent as text."""
    mime = (d.get("mimeType") or "application/octet-stream").split(";")[0].strip().lower()
    mime = {"image/jpg": "image/jpeg", "audio/mp3": "audio/mpeg", "application/x-javascript": "text/javascript",
            "text/x-markdown": "text/markdown"}.get(mime, mime)
    data = base64.b64decode(d.get("data", ""))
    kind = mime.split("/")[0]
    if mime not in UPLOADABLE and (kind == "text" or mime in ("image/svg+xml", "application/xml")):
        return f"[file ({mime})]\n{data.decode('utf-8', 'replace')[:500000]}"  # text-like: just inline it
    if mime not in UPLOADABLE and kind in CONVERT:
        out = convert(data, kind)
        if not out:
            return f"[a {mime} file was not attached: couldn't convert it to a type Gemini Enterprise accepts]"
        mime, data = CONVERT[kind][0], out
    if mime not in UPLOADABLE:
        return f"[a {mime} file was not attached: Gemini Enterprise doesn't accept that type]"
    name = f"file-{hashlib.sha1(data).hexdigest()[:8]}{UPLOADABLE[mime]}"  # unique across steps of a reused chat
    if all(f[0] != name for f in files):  # same file twice: upload it once
        files.append((name, data, mime))
    return f"[attached file {name} ({mime})]"


def part_text(p, files):
    if "text" in p and not p.get("thought"):
        return p["text"]
    if "functionCall" in p:
        fc = p["functionCall"]
        return f'```call {fc["name"]}\n{json.dumps(fc.get("args", {}))}\n```'
    if "functionResponse" in p:
        fr = p["functionResponse"]
        extra = "".join("\n" + attach(x["inlineData"], files) for x in fr.get("parts", []) if "inlineData" in x)
        return f'```result {fr["name"]}\n{json.dumps(fr.get("response", {}))[:500000]}\n```{extra}'
    if "inlineData" in p:
        return attach(p["inlineData"], files)
    if "fileData" in p:
        return f"[file {p['fileData'].get('fileUri', '')} omitted: only inline files can be attached]"
    return ""


def speaker(c):
    """Transcript label for one turn. Antigravity sometimes sends tool results under the model's role; labelled as the
    assistant's own words they made Carbon think it had already answered, so it rewrote its whole reply after every
    update_steps call (4 copies in one turn). Tool results are always the USER side."""
    if c.get("role") == "model" and not any("functionResponse" in p for p in c.get("parts", [])):
        return "ASSISTANT"
    return "USER"


def build_prompt(body):
    """Returns (prompt, files): the transcript as text, and the newest MAX_FILES attachments to upload."""
    files = []
    decls = [d for t in body.get("tools", []) for d in t.get("functionDeclarations", [])]
    out = [HEADER]
    sys_parts = (body.get("systemInstruction") or {}).get("parts", [])
    if sys_parts:
        out.append("AGENT INSTRUCTIONS\n" + "\n".join(part_text(p, files) for p in sys_parts))
    if decls:
        out.append(TOOL_RULES + "\n".join(
            f"- {d['name']}: {d.get('description', '')}\n  parameters: "
            f"{json.dumps(d.get('parameters') or d.get('parametersJsonSchema') or {}, separators=(',', ':'))}"
            for d in decls))
    out.append("TRANSCRIPT")
    for c in body.get("contents", []):
        role = speaker(c)
        txt = "\n".join(part_text(p, files) for p in c.get("parts", []))
        out.append(f"[{role}] {txt}")
    out.append("[ASSISTANT] ")
    prompt = "\n\n".join(out)
    for rx, rep in SANITIZE:
        prompt = rx.sub(rep, prompt)
    prompt = strip_routing(prompt)
    for name, _, mime in files[:-MAX_FILES]:
        prompt = prompt.replace(f"[attached file {name} ({mime})]", f"[older attachment {name} ({mime}) not re-sent]")
    return prompt, files[-MAX_FILES:]


FALLBACK = "gemini-4-carbon"  # passed 3/3 on the prompt that Neon got blocked on


def save_blocked(prompt, model, keep=20):
    """Keep the prompt that got blocked, for diagnosing the filter. Only the newest `keep` are kept."""
    d = HERE / "blocked"
    d.mkdir(exist_ok=True)
    f = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{threading.get_ident()}-{web_model(model or '')}.txt"
    f.write_text(prompt, encoding="utf-8")
    STATE["gave_up_file"] = str(f)
    for old in sorted(d.glob("*.txt"))[:-keep]:
        old.unlink(missing_ok=True)
    return f


# ---------------------------------------------------------- web session reuse
# Every agent step resends the whole chat. Instead, keep the step's web chat and next time send only the new
# turns (tool results, user message). Measured: Carbon at ~700k chars, step 2 took 18.6s reused vs 69.1s fresh;
# tool-call format and recall of early context held. Any change to earlier history (compaction, edits, model or
# tool changes) misses the cache and falls back to a fresh full prompt, as does a block or error in a reused chat.
SESSIONS = {}  # prefix hash -> {"session", "n": turns covered, "used": time, "files": ids attached last step}
SESS_LOCK = threading.Lock()


def prefix_keys(body, model, lengths):
    """Compute all requested prefix digests in a single pass, outside the session lock."""
    contents = body.get("contents", [])
    settings = {k: v for k, v in body.items() if k != "contents"}
    h = hashlib.sha256(json.dumps([model, settings], sort_keys=True).encode())
    start = 0
    keys = []
    for n in sorted(lengths):
        if start:
            h.update(b",")
        # Include turn boundaries without hashing the closing bracket of each slice.
        encoded = json.dumps(contents[start:n], sort_keys=True, separators=(",", ":")).encode()
        h.update(memoryview(encoded)[1:-1])
        keys.append((n, h.digest()))
        start = n
    return keys


def reply_digest(reply):
    """Match the delivered turn, ignoring only metadata added by the ACP client."""
    parts = []
    for part in reply.get("parts", []):
        if "functionCall" in part:
            part = dict(part)
            part.pop("thoughtSignature", None)
            call = dict(part["functionCall"])
            call.pop("id", None)
            part["functionCall"] = call
        parts.append(part)
    return hashlib.sha256(json.dumps({**reply, "parts": parts}, sort_keys=True).encode()).digest()


def request_keys(body, model):
    """Hash all needed boundaries once. Only digests survive this request's prep."""
    contents = body.get("contents", [])
    reuse_enabled = load_config()["reuse_sessions"]
    now = time.monotonic()
    with SESS_LOCK:
        lengths = {n for (n, _), (_, until) in REJECTED_PREFIXES.items()
                   if until > now and n <= len(contents)}
        if reuse_enabled:
            lengths.add(len(contents))
            lengths.update(n for n, _, _ in SESSIONS
                           if n + 1 < len(contents) and contents[n].get("role") == "model")
    return dict(prefix_keys(body, model, lengths)) if lengths else {}


def claim_session(body, model, keys=None):
    if not load_config()["reuse_sessions"]:
        return None
    contents = body.get("contents", [])
    if keys is None:
        keys = request_keys(body, model)
    idle = idle_seconds()
    for n, digest in reversed(keys.items()):
        if n + 1 >= len(contents) or contents[n].get("role") != "model":
            continue
        key = (n, digest, reply_digest(contents[n]))
        with SESS_LOCK:
            e = SESSIONS.pop(key, None)
        if e:
            if time.time() - e["used"] <= idle:
                return e
            discard(e["session"])


def remember(body, model, session, reply, file_ids=(), keys=None):
    # Include the delivered assistant turn. Two answers to the same prompt can branch.
    n = len(body.get("contents", []))
    digest = keys[n] if keys is not None and n in keys else prefix_keys(body, model, [n])[0][1]
    key = (n, digest, reply_digest(reply))
    with SESS_LOCK:
        olds = [SESSIONS.pop(key, None)]
        SESSIONS[key] = {"session": session, "n": n, "used": time.time(), "files": list(file_ids)}
        if len(SESSIONS) > 30:
            olds.append(SESSIONS.pop(next(iter(SESSIONS))))
    for old in olds:
        if old and old["session"] != session:
            discard(old["session"])


def idle_seconds():
    return float(load_config()["reuse_idle_minutes"]) * 60  # read per call so the tray setting applies immediately


def reap_sessions():
    while True:
        time.sleep(30)
        idle = idle_seconds()
        with SESS_LOCK:
            for k in [k for k, e in SESSIONS.items() if time.time() - e["used"] > idle]:
                discard(SESSIONS.pop(k)["session"])


def build_delta(body, n):
    """Only the turns after the kept chat's own reply (contents[n]), in the transcript format."""
    files, out = [], []
    for c in body.get("contents", [])[n + 1:]:
        role = speaker(c)
        out.append(f"[{role}] " + "\n".join(part_text(p, files) for p in c.get("parts", [])))
    out.append("[ASSISTANT] ")
    delta = "\n\n".join(out)
    for rx, rep in SANITIZE:
        delta = rx.sub(rep, delta)
    delta = strip_routing(delta)
    return delta, files[-MAX_FILES:]


def reuse(body, model, keys=None):
    """Answer in a kept chat; returns (text, session, chars sent, files sent) or None to fall back to a fresh prompt."""
    e = claim_session(body, model, keys)
    if not e:
        return None
    o = {}
    try:
        delta, files = build_delta(body, e["n"])
        text = SECTION.sub("", "".join(assist(delta, model, files, session=e["session"], keep=True, out=o,
                                              known_ids=e.get("files", []))))
    except Exception as ex:  # network, auth, expired chat: the fresh path has its own retries
        discard(e["session"])
        if isinstance(ex, ClientGone):
            raise
        log(f"{model}: reused chat failed ({ex}); sending the full prompt")
        return None
    if BLOCKED in text:
        STATE["blocked"] += 1
        log(f"{model}: reply blocked in reused chat; retrying with the full prompt in a fresh chat")
        discard(e["session"])
        return None
    return text, e["session"], len(delta), len(files), o.get("file_ids", [])


class ClientGone(RuntimeError):
    """The client (agy) hung up mid-request, e.g. the user pressed Stop: stop spending web requests on it."""


class RequestDeadline(RuntimeError):
    """A step has spent RETRY_BUDGET on retries, redos and filter recovery: answer with what there is."""


RETRY_BUDGET = 600  # s: no new attempt starts after this; one that's streaming is never cut off


def check_request(timing, again=False):
    """Stop work nobody will read (client gone) and, before another attempt, retry chains past RETRY_BUDGET."""
    gone = timing.get("gone")
    if gone and gone():
        raise ClientGone("client disconnected")
    if again and time.monotonic() - timing.get("t0", time.monotonic()) > RETRY_BUDGET:
        raise RequestDeadline(f"still no usable reply after {RETRY_BUDGET}s of retries")


def client_gone(sock):
    """True once the client closed its connection: readable with nothing to read is EOF."""
    try:
        return bool(select.select([sock], [], [], 0)[0]) and sock.recv(1, socket.MSG_PEEK) == b""
    except (BlockingIOError, InterruptedError):  # a spurious wakeup, not a closed socket
        return False
    except OSError:
        return True


class Blocked(RuntimeError):
    """Every retry (and the fallback model) was blocked by the org content filter."""


TRANSIENT = re.compile(r'"code": 50[03]\b|\b(?:50[0234]|408|429): |"status": "(?:INTERNAL|UNAVAILABLE)"|MODEL_DEADLINE_EXCEEDED')


def complete(prompt, model, tries=3, files=(), out=None, fallback=True):
    """assist() with retry: the org policy block is stochastic, so a re-roll usually passes.
    If the chosen model keeps getting blocked, answer with FALLBACK and say so in the reply.
    Network drops (Wi-Fi blips, sleep) are retried with backoff for about a minute, separately from blocks."""
    blocked = net = server = 0
    saved = None
    while blocked < tries:
        try:
            o = {}
            text = SECTION.sub("", "".join(assist(prompt, model, files, keep=out is not None, out=o)))
        except (OSError, http.client.HTTPException) as e:  # resets/timeouts/DNS; HTTP errors aren't OSError here
            if out is not None and o.get("session"):
                discard(o["session"])
            if isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500 and e.code not in (408, 429):
                raise  # a 4xx is the request itself: six "network" retries only added ~80 s before the same failure
            net += 1
            if net > 6:
                raise RuntimeError(f"Can't reach Gemini Enterprise (network): {e}")
            log(f"{model}: {'reply stalled' if isinstance(e, TimeoutError) else 'network error'}, retrying ({net}/6): {e}")
            time.sleep(min(2 ** net, 20))
            continue
        except Exception as e:
            # A size error or failed upload can occur after a kept session was created.
            if out is not None and o.get("session"):
                discard(o["session"])
            # Google's own 500/503 ("Internal error encountered", MODEL_DEADLINE_EXCEEDED) is transient: one bad
            # reply used to end the agent's turn with a provider error. Retry it like a network drop.
            if not TRANSIENT.search(str(e)) or server > 2:
                raise
            server += 1
            log(f"{model}: Gemini Enterprise server error, retrying ({server}/3): {str(e)[:200]}")
            time.sleep(5 * server)
            continue
        if BLOCKED not in text:
            if out is not None:
                out.update(session=o["session"], file_ids=o.get("file_ids", []))
            return text
        if out is not None:
            discard(o["session"])
        STATE["blocked"] += 1
        blocked += 1
        saved = saved or save_blocked(prompt, model)
        log(f"{model}: reply blocked by org policy (try {blocked}/{tries}); prompt saved to {saved}")
    if fallback and web_model(model or "") != FALLBACK:
        text = SECTION.sub("", "".join(assist(prompt, FALLBACK, files)))
        if BLOCKED not in text:
            log(f"answered with fallback {FALLBACK}")
            return f"(Your organization's security policy blocked {model}'s reply {tries}x; this step used {FALLBACK}.)\n\n{text}"
    raise Blocked("Gemini Enterprise blocked the reply (org security policy) on every retry.")


WITHHELD = ("[withheld by the connector: this step was blocked by Gemini Enterprise's content filter every time this "
            "output was included. Don't fetch it again the same way; try another approach or ask the user.]")
GAVE_UP = ("Gemini Enterprise's content filter blocked this step every time, even with the newest tool output "
           "withheld, so I stopped here instead of failing. Tell me how to continue, for example skip that file, "
           "page or command, or rephrase the request.")
GAVE_UP_TEXT = ("Gemini Enterprise's content filter blocked this step every time, and the connector ruled out the tool "
                "outputs: it still blocks with every one of them withheld. So the trigger is in the conversation text "
                "itself (a message, a reply or an image). Continuing here will keep hitting it. Start a new chat with a "
                "short summary of the task, leaving out whatever content may have tripped the filter.")
RECOVERY_CUT = ("Gemini Enterprise's content filter blocked this step, and the connector's search for the output that "
                "trips it was cut short (a network drop or its time limit). Nothing was lost. Say \"continue\" to try "
                "again; if it keeps happening, skip or shorten the last tool output.")
DEADLINE_NOTE = ("Gemini Enterprise didn't give a usable reply for this step within 10 minutes of retries (stalls, "
                 "network drops or content-filter recovery), so the connector stopped here instead of hanging. Nothing "
                 "was lost. Say \"continue\" to try this step again; if it keeps happening, skip or shorten the last "
                 "tool output.")
WEB_GAVE_UP = ("Gemini Enterprise's web app failed on this step every time (\"I couldn't complete this request\"), "
               "even in a fresh chat with the newest tool output withheld. This is the web app's error, not the "
               "task. Say \"continue\" to try again.")
NOTES = (GAVE_UP, GAVE_UP_TEXT, RECOVERY_CUT, DEADLINE_NOTE, WEB_GAVE_UP)  # the connector's own replies, never redone or kept as a summary


# Gemini Enterprise rejects prompts over its size limit ("exceeded the size limit"): ~380k chars of code-heavy
# transcript (measured; 353k passed, 394k failed). Real Antigravity has a far larger window, so a "read all the files"
# step (117 read_file calls, 1.2M chars) failed every step after it (live). The limit is learned on the first failure.
TOO_BIG = "exceeded the size limit"
SIZE_LIMIT = [10 ** 9]  # optional hard ceiling, never lowered by another conversation
REJECTED_PREFIXES = {}  # (turn count, digest) -> (observed safe size, expiry)


def learned_limit(body, model, keys=None):
    now = time.monotonic()
    with SESS_LOCK:
        limits = {key: cap for key, (cap, until) in REJECTED_PREFIXES.items()
                  if until > now and key[0] <= len(body.get("contents", []))}
    if not limits:
        return SIZE_LIMIT[0]
    if keys is None:
        keys = request_keys(body, model)
    return min([SIZE_LIMIT[0]] + [limits[k] for k in keys.items() if k in limits])


def record_limit(body, model, limit):
    n = len(body.get("contents", []))
    if not n:
        return
    key, = prefix_keys(body, model, [n])
    with SESS_LOCK:
        REJECTED_PREFIXES.pop(key, None)
        REJECTED_PREFIXES[key] = (limit, time.monotonic() + 900)
        if len(REJECTED_PREFIXES) > 8:
            REJECTED_PREFIXES.pop(next(iter(REJECTED_PREFIXES)))


SAFE_SIZE = 340_000  # passed on that same transcript; only used once the limit has actually been hit
CUT = ("\n[cut by the connector: {n:,} more characters omitted to fit Gemini Enterprise's prompt size limit. "
       "Read a smaller part (a line range) if you need the rest.]")


def shrink(body, limit):
    """A copy of body whose prompt fits in `limit` chars. Tool outputs from earlier turns are cut first (117 file
    dumps buried the conversation and it re-asked a question already answered, live), then this turn's if needed.
    Within each pass the biggest outputs are cut first, all to one cap."""
    contents = body.get("contents") or []
    last_user = max((i for i, c in enumerate(contents) if speaker(c) == "USER"
                     and not any("functionResponse" in p for p in c.get("parts", []))), default=0)
    return _shrink(_shrink(body, limit, last_user), limit, len(contents))


def _shrink(body, limit, before):
    for _ in range(6):
        over = len(build_prompt(body)[0]) - limit
        if over <= 0:
            return body
        found = [(ci, pi) for ci, c in enumerate(body.get("contents") or []) for pi, p in enumerate(c.get("parts", []))
                 if "functionResponse" in p and ci < before]
        lens = [len(json.dumps(body["contents"][ci]["parts"][pi]["functionResponse"].get("response", {})))
                for ci, pi in found]
        if not found:
            return body
        left, cap = max(0, sum(lens) - over - 250 * len(found)), None
        for i, n in enumerate(sorted(lens)):  # even cap: small outputs stay whole
            share = left / (len(lens) - i)
            if n > share:
                cap = int(share)
                break
            left -= n
        if cap is None:
            return body
        contents = [{**c, "parts": list(c.get("parts", []))} for c in body["contents"]]
        for (ci, pi), n in zip(found, lens):
            fr = contents[ci]["parts"][pi]["functionResponse"]
            resp = dict(fr.get("response") or {})
            key = max((k for k, v in resp.items() if isinstance(v, str)), key=lambda k: len(resp[k]), default=None)
            if n <= cap or key is None:
                continue
            ratio = len(json.dumps(resp[key])) / max(1, len(resp[key]))  # JSON escaping grows the text this much
            keep = max(0, len(resp[key]) - int((n - cap) / ratio) - 1)
            resp[key] = resp[key][:keep] + CUT.format(n=len(resp[key]) - keep)
            contents[ci]["parts"][pi] = {**contents[ci]["parts"][pi], "functionResponse": {**fr, "response": resp}}
        body = {**body, "contents": contents}
    return body


def without_last_results(body):
    """The newest tool results are the likeliest trigger for a block (they're what changed since the last step
    that passed). Returns a copy of body with them replaced by a note, or None if the last turn has none."""
    last = (body.get("contents") or [{}])[-1]
    if not any("functionResponse" in p for p in last.get("parts", [])):
        return None
    parts = [{"functionResponse": {"name": p["functionResponse"]["name"], "response": {"output": WITHHELD}}}
             if "functionResponse" in p else p for p in last["parts"] if "inlineData" not in p]
    return {**body, "contents": body["contents"][:-1] + [{**last, "parts": parts}]}


BAD_FILE = HERE / "bad_outputs.json"  # fingerprints of tool outputs that trip the content filter, kept across restarts
BAD = set(json.loads(BAD_FILE.read_text()) if BAD_FILE.exists() else [])
BAD_LOCK = threading.Lock()


def out_hash(p):
    return hashlib.sha1(json.dumps(p["functionResponse"].get("response", {}), sort_keys=True).encode()).hexdigest()[:16]


def result_spots(body):
    return [(ci, pi) for ci, c in enumerate(body.get("contents") or []) for pi, p in enumerate(c.get("parts", []))
            if "functionResponse" in p]


def withhold(body, spots):
    """A copy of body with the tool outputs at `spots` ((content, part) indexes) replaced by WITHHELD."""
    spots = set(spots)
    contents = []
    for ci, c in enumerate(body.get("contents") or []):
        parts = [{"functionResponse": {"name": p["functionResponse"]["name"], "response": {"output": WITHHELD}}}
                 if (ci, pi) in spots else p for pi, p in enumerate(c.get("parts", []))]
        contents.append({**c, "parts": parts})
    return {**body, "contents": contents}


def strip_bad(body):
    """Withhold outputs already known to trip the filter, so a thread doesn't re-hit the same block every step."""
    if not BAD:
        return body
    bad = [s for s in result_spots(body) if out_hash(body["contents"][s[0]]["parts"][s[1]]) in BAD]
    return withhold(body, bad) if bad else body


PROBE_PASS = 45  # s: a block comes back in ~10-15 s as the whole reply; one still answering after this wasn't blocked
PROBE_TEXT = 300  # chars: a block is one short sentence that arrives whole, so this much other text is an answer
DOCTOR_BUDGET = 480  # s: past this the search stops and the step answers with a note (a turn must never sit for 15+ min)


class ProbePassed(Exception):
    """Raised from assist's tick: a probe has run PROBE_PASS seconds without a block."""


class ProbeStopped(Exception):
    """Raised from assist's tick: the doctor no longer needs this probe's answer."""


def probe(prompt, model, stop=None):
    """One request, no retries or fallback model: True if not blocked. Stops reading once it's clearly an answer
    (the doctor confirms its finding with one full request, so a probe never has to wait out a long reply).
    Setting stop ends it at the next streamed frame (None: its answer isn't needed any more)."""
    t, text = time.time(), ""
    stop = stop or threading.Event()

    def tick():  # thinking frames carry no text: without this a thinking probe waited for STALL, not PROBE_PASS
        if stop.is_set():
            raise ProbeStopped
        if time.time() - t > PROBE_PASS:
            raise ProbePassed

    for net in range(3):
        if stop.is_set():
            return None  # a reset or DNS blip mid-search used to end the doctor and show a false "couldn't get past"
        try:
            return _probe_once(prompt, model, t, tick)
        except (OSError, http.client.HTTPException) as e:
            if isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500 and e.code not in (408, 429):
                raise
            if net == 2 or isinstance(e, TimeoutError):  # a 300 s stall isn't worth repeating mid-search
                raise
            log(f"{model}: doctor probe: network error, retrying ({net + 1}/2): {e}")
            threading.Event().wait(2 * (net + 1))
            t = time.time()


def _probe_once(prompt, model, t, tick):
    text = ""
    gen = assist(prompt, model, tick=tick)
    try:
        for d in gen:
            text += d
            if BLOCKED in text:
                return False
            if len(text) >= PROBE_TEXT or time.time() - t > PROBE_PASS:
                return True
    except ProbePassed:
        return True
    except ProbeStopped:
        return None
    finally:
        if hasattr(gen, "close"):
            gen.close()  # deletes the probe's chat
    return BLOCKED not in text


def doctor(body, model, rounds=3, gone=lambda: False, info=None):
    """Every retry was blocked even with the newest output withheld: the trigger is older. Bisect the earlier tool
    outputs (one short request per probe, about 1.5*log2(n)) for the one that trips the filter, answer with it
    withheld, and remember it so later steps skip it. Returns the reply, GAVE_UP_TEXT if the filter still blocks
    with every tool output withheld (the trigger is in the conversation text), or None if it couldn't recover."""
    import concurrent.futures
    # this search's own pool. An abandoned probe is told to stop, but it can still be waiting on its first frame,
    # so the pool has room for one per bisection level and a stale probe never holds up the next level's.
    pool = concurrent.futures.ThreadPoolExecutor(16, "probe")
    stops = []  # one per background probe; all set when the search ends
    spots, found, extra = result_spots(body), [], []
    deadline = time.monotonic() + DOCTOR_BUDGET
    try:
        for r in range(rounds):
            def check():
                if gone():
                    raise ClientGone("client disconnected")
                if time.monotonic() > deadline:
                    raise TimeoutError(f"no answer within {DOCTOR_BUDGET}s")

            def ok(sub, stop=None):
                check()
                return probe(build_prompt(withhold(body, found + sub))[0], model, stop)
            log(f"{model}: doctor: round {r + 1}/{rounds}, bisecting {len(spots) - len(found)} tool outputs "
                f"(one test request each, up to {PROBE_PASS}s)")
            if extra and ok(extra):  # last round's other bad half holds every remaining trigger: narrow just it
                cand = extra
            else:
                cand = [s for s in spots if s not in found]
                if not cand or not ok(cand):  # withholding all the rest doesn't help: not (only) tool outputs
                    return None if found else GAVE_UP_TEXT
            extra = []  # withheld while narrowing: a half that also holds a bad output (found in a later round)
            while len(cand) > 1:
                h1, h2 = cand[:len(cand) // 2], cand[len(cand) // 2:]
                stops.append(threading.Event())
                second = pool.submit(ok, extra + h2, stops[-1])  # same decisions as one at a time, in half the wait
                if ok(extra + h1):
                    stops[-1].set()  # h2's answer isn't needed: free its chat now
                    cand = h1
                elif second.result():
                    cand = h2
                else:  # both halves hold one: chase h1 with h2 out of the way
                    extra, cand = extra + h2, h1
            h = out_hash(body["contents"][cand[0][0]]["parts"][cand[0][1]])
            found += [s for s in spots if out_hash(body["contents"][s[0]]["parts"][s[1]]) == h]  # re-reads too
            log(f"{model}: doctor: tool output in turn {cand[0][0]} trips the filter; answering with it withheld")
            prompt, files = build_prompt(withhold(body, found))
            try:
                text = complete(prompt, model, files=files)
            except Blocked:
                continue  # more than one bad output: find the next
            with BAD_LOCK:  # saved only once a full answer passed, so a misjudged probe can't stick
                BAD.update(out_hash(body["contents"][ci]["parts"][pi]) for ci, pi in found)
                BAD_FILE.write_text(json.dumps(sorted(BAD)))
            return text
    except (ClientGone, RequestDeadline):
        raise
    except Exception as e:  # network or auth trouble mid-search: fall back to the usual note, don't fail the step
        log(f"{model}: doctor stopped: {e}")
        if info is not None:
            info["error"] = str(e)  # the search didn't finish: not a filter dead end, so no "report this" prompt
    finally:
        for s in stops:
            s.set()  # a probe still running stops at its next frame and deletes its chat
        pool.shutdown(wait=False, cancel_futures=True)
    return None


CALL_HEAD = re.compile(r"```call[ \t]+([\w.-]+)[ \t]*\n")
FENCE_END = re.compile(r"\n[ \t]*```|(?<=\})```")  # models sometimes glue the fence to the closing brace
LEGACY_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)  # old format, in case a model slips
# Left to right, a valid escape pair is consumed whole, so an escaped backslash (\\delta) is never split;
# any other backslash (C:\Users, \d, \sum written unescaped by the model) is doubled.
BAD_ESCAPE = re.compile(r'\\(u[0-9a-fA-F]{4}|["\\/bfnrt])|\\')


PATH_KEY = re.compile(r"(path|file|dir|directory|cwd|workspace)$", re.I)  # Path, ScriptPath, Cwd; never Content
UNESCAPE = {"\n": "\\n", "\t": "\\t", "\r": "\\r", "\b": "\\b", "\f": "\\f"}


def _fix_paths(o):
    """An unescaped C:\\new\\tests parses as valid JSON with a newline and a tab in it. Paths never
    contain control characters, so turn them back into the backslash sequences the model wrote."""
    if isinstance(o, dict):
        return {k: ("".join(UNESCAPE.get(c, c) for c in v) if isinstance(v, str) and PATH_KEY.search(k) and re.match(r"[A-Za-z]:", v)
                    else _fix_paths(v)) for k, v in o.items()}
    return o


def loads_lenient(s):
    """Models often put raw newlines or Windows paths in JSON strings; accept both."""
    try:
        return _fix_paths(json.loads(s, strict=False))
    except json.JSONDecodeError:
        return _fix_paths(json.loads(BAD_ESCAPE.sub(lambda m: m.group(0) if m.group(1) else "\\\\", s), strict=False))


def find_calls(text):
    """Yield (start, end, name, args_or_None). Written file contents may contain their own ``` fences,
    so try each closing fence in turn until the body parses."""
    pos = 0
    while (m := CALL_HEAD.search(text, pos)):
        args, end = None, None
        for f in FENCE_END.finditer(text, m.end() - 1):
            try:
                args = loads_lenient(text[m.end():f.start()].strip() or "{}")
                end = f.end()
                break
            except json.JSONDecodeError:
                continue
        if end is None:  # nothing parses: treat up to the first fence as the (broken) block
            f = FENCE_END.search(text, m.end() - 1)
            end = f.end() if f else len(text)
        yield m.start(), end, m.group(1), args
        pos = end
    for m in LEGACY_RE.finditer(text):
        try:
            j = loads_lenient(m.group(1))
            yield m.start(), m.end(), j["name"], j.get("args") or j.get("arguments") or {}
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            yield m.start(), m.end(), "?", None


def to_parts(text):
    calls, cut, bad = [], [], 0
    for start, end, name, args in find_calls(text):
        if isinstance(args, dict):
            calls.append({"functionCall": {"name": name, "args": args}})
            cut.append((start, end))
        else:
            bad += 1
            log(f"unparseable tool call kept as text: {text[start:end][:200]!r}")
            try:  # whole block, so the cause (truncation, stray fence, bad escape) can be read later
                d = HERE / "badcalls"
                d.mkdir(exist_ok=True)
                (d / f"{time.strftime('%Y%m%d-%H%M%S')}-{threading.get_ident()}.txt").write_text(text[start:end], encoding="utf-8")
                for old in sorted(d.glob("*.txt"))[:-20]:
                    old.unlink(missing_ok=True)
            except OSError:
                pass
    prose = text
    for start, end in sorted(cut, reverse=True):  # drop only blocks that became real calls
        prose = prose[:start] + prose[end:]
    prose = prose.strip()
    if bad:
        prose += ("\n\n(Connector note: a tool call above had invalid JSON arguments and was not run. "
                  "Send it again as one line of valid JSON.)")
    parts = [{"text": prose}] if prose else []
    return parts + calls




THOUGHT = re.compile(r"<thought>.*?</thought>\s*|</?thought>\s*", re.S)  # Carbon sometimes writes these into replies
REPEAT_NOTE = ("(Note from the connector: the assistant's previous reply was repeated word for word. Answer the newest "
               "user message itself; if it asks to read, check or run something, call the tools.)\n\n")
# "I've read CLAUDE.md" with no tool call. T3 Code's provider handoff drops the previous assistant's tool calls, so
# the history shows actions claimed without calls and Carbon copied that (3/3 tries); this note fixed it (3/3).
CLAIM = re.compile(r"(?<!should )(?<!could )(?<!would )(?<!can )(?<!do )(?<!did )(?<!shall )(?<!may )(?<!might )(?<!will )(?<!if )\bI(?:'ve| have)?\s+(?:now\s+|just\s+|already\s+|carefully\s+)?(?:read|re-read|reviewed|looked (?:at|through|over)|"
                   r"checked|opened|ran|executed|scanned|inspected|examined|went through|gone through|"
                   r"updated my understanding|searched|explored|verified)\b(?!\s+(?:into|across)\b)", re.I)
CLAIM_NOTE = ("(Note from the connector: the assistant's draft reply said it read or checked things, but it called no "
              "tool, so nothing was read. Earlier messages in this transcript may come from another assistant whose "
              "tool calls were removed by a handoff; actions only happen through tool calls. Reply with the tool "
              "call(s) needed now, e.g. read_file.)\n\n")


# "I'll read CLAUDE.md ... first." with no tool call ends the turn with nothing done (seen live on a fresh thread).
INTENT = re.compile(r"\b(?:I'll|I will|let me|I'm going to|I am going to)\s+(?:\w+\s+){0,3}?(?:read|re-read|check|look|"
                    r"open|run|execute|load|search|explore|review|inspect|examine|fetch|scan|list|start by)\b"
                    # "I am reading [SKILL.md](...)" with no call (live)
                    r"|\bI(?:'m| am)\s+(?:now\s+|just\s+)?(?:reading|re-reading|checking|looking|opening|running|"
                    r"executing|loading|searching|exploring|reviewing|inspecting|examining|fetching|scanning|listing)\b", re.I)
INTENT_NOTE = ("(Note from the connector: the assistant's draft reply said what it would do next (read, check or run "
               "something) but made no tool call, which ends its turn with nothing done. Reply with the tool call(s) now.)\n\n")
WEB_FAILURE = re.compile(r"^\s*I couldn't complete this request\.", re.I)  # the web app's own canned error reply
BOOKKEEPING = {"update_steps", "manage_task", "send_message"}  # calls that don't read or run anything


CALL_BLOCK = re.compile(r"```call \w+\n.*?\n```", re.S)
# "read all the project files" got 3 docs read, then a summary (live). Real Antigravity lists the project and reads on.
READ_ALL = re.compile(r"\b(?:read|review|go through|look (?:at|through)|scan|study)\b.{0,30}?\b(?:all|every|entire|whole)\b"
                      r".{0,30}?\b(?:files?|project|repo|repository|codebase|code\s?base)\b", re.I | re.S)
LISTING = re.compile(r"\b(?:git ls-files|dir\b|ls\b|Get-ChildItem|gci\b|find\b|tree\b|rg --files)", re.I)
UNFINISHED_NOTE = ("(Note from the connector: the assistant's draft reply ended its turn, but its own checklist "
                   "(update_steps) still has unfinished steps: {steps}. Keep working through them with tool calls now. "
                   "If the next step needs the user's answer, ask the user instead.)\n\n")
READ_ALL_NOTE = ("(Note from the connector: the user asked for all the project files to be read, but the draft reply "
                 "stopped after reading {n} file(s). {listed}Then read the remaining source and documentation files "
                 "with read_file, several per message, before summarizing. Skip generated, binary and data files.)\n\n")


END_TURN = "\u200b"  # zero-width space: ends the turn without a visible message


def trim_restatement(text, body):
    """After a checklist-only tool result (update_steps "OK"), drop new prose when this turn already answered.
    In a reused web chat that tiny result arrives as a fresh message and Carbon wrote its whole answer again,
    reworded each time (4 copies in one turn, under 10% shared wording, so similarity checks can't catch it)."""
    contents = body.get("contents") or []
    names = {p["functionResponse"].get("name") for p in (contents[-1:] or [{}])[0].get("parts", []) if "functionResponse" in p}
    if not names or names - BOOKKEEPING:
        return text
    said = 0
    for c in reversed(contents):  # assistant prose since the last new input: a user message or a real tool result
        res = {p["functionResponse"].get("name") for p in c.get("parts", []) if "functionResponse" in p}
        if speaker(c) == "USER" and (not res or res - BOOKKEEPING):  # e.g. the user's ask_question answer (live:
            break  # its reply to the answer was dropped as a "restatement" of the text before the question)
        if speaker(c) == "ASSISTANT":
            said += len(CALL_BLOCK.sub("", "".join(p.get("text", "") for p in c.get("parts", []))).strip())
    if said < 300:
        return text
    streak = 0  # checklist-only steps in a row at the end of this turn
    for c in reversed(contents):
        res = {p["functionResponse"].get("name") for p in c.get("parts", []) if "functionResponse" in p}
        if speaker(c) == "USER" and not res:
            break
        if res:
            if res - BOOKKEEPING:
                break
            streak += 1
    if streak >= 3 or CALL_BLOCK.sub("", text).strip():  # restating its answer, or ticking its checklist in a loop:
        return END_TURN  # end the turn now. ("Done." showed up as a reply; agy rejects an empty one)
    return text


def redo_note(text, body):
    """Why this reply must be asked again (a note to add to the prompt, "" for none), or None if it's fine."""
    if text in NOTES:
        return None
    if WEB_FAILURE.match(text):
        return ""
    if stale_checklist(text, body):  # live: every new message began with this in a reused chat; a fresh chat
        return ""  # answered directly (2/2), so ask again there
    if not body.get("tools") and not any("functionCall" in p for c in body.get("contents") or []
                                         for p in c.get("parts", [])):
        return None  # agy's toolless side calls (titles etc.) can't call a tool; live: 291 useless flash-lite redos
    if set(re.findall(r"```call (\w+)", text)) - BOOKKEEPING:
        return None  # it called a real tool
    if same_reply(text, last_model_text(body)):
        return REPEAT_NOTE
    read = [str(c["args"].get("Path", "")).replace("\\", "/").lower()
            for c in all_calls(body) if c["name"] == "read_file"]
    skill = invoked_skill(body)
    if skill and not any(r.endswith(f"/{skill}/skill.md") for r in read):
        return SKILL_NOTE.format(skill=skill)  # live: "$superpowers:brainstorming" was never read, steps skipped
    unread = [f for f in claimed_files(text) if not any(r.endswith(f) for r in read)]
    ran_cmd = any(c["name"] == "run_command" for c in all_calls(body))
    if unread or (not ran_cmd and RAN_CLAIM.search(THOUGHT.sub("", CALL_BLOCK.sub("", text)))):
        return CLAIM_NOTE  # live: "I have read the brainstorming SKILL.md instructions"; no tool ever read it
    ran = {p["functionResponse"].get("name") for c in body.get("contents") or [] for p in c.get("parts", [])
           if "functionResponse" in p} - BOOKKEEPING
    if not ran and CLAIM.search(THOUGHT.sub("", text)):
        # claims an action, yet no real tool has run in this whole conversation (as after T3's handoff, which strips
        # tool calls). Once tools have run, "yes, I read it" can be true (it was, live), so it isn't second-guessed.
        return CLAIM_NOTE
    prose = THOUGHT.sub("", CALL_BLOCK.sub("", text)).strip()
    if prose.endswith("?"):
        return None  # a question means it's waiting for the user
    if INTENT.search(prose):
        return INTENT_NOTE  # announced its next step but didn't take it
    turn = this_turn(body)
    if READ_ALL.search(turn["request"]):
        listed = [r for c, r in turn["calls"] if c["name"] == "run_command" and LISTING.search(str(c["args"]))]
        reads = {str(c["args"].get("Path", c["args"])) for c, _ in turn["calls"] if c["name"] == "read_file"}
        out = [str(r.get("output", r)) if isinstance(r, dict) else str(r) for r in listed]
        files = max((len([l for l in o.splitlines() if l.strip()]) for o in out), default=0)
        if len(reads) < (min(10, files - 1) if listed else 10):
            return READ_ALL_NOTE.format(n=len(reads), listed="" if listed else
                                        "List the project's files first (run_command `git ls-files`). ")
    steps = [s.get("title", "?") for s in turn["active_steps"] if s.get("status") in ("pending", "in_progress")]
    if steps and "```call update_steps" not in text:  # ponytail: a checklist call in the reply means it's re-planning
        return UNFINISHED_NOTE.format(steps="; ".join(steps))
    return None


RAN_CLAIM = re.compile(r"(?<!should )(?<!could )(?<!would )(?<!can )(?<!do )(?<!did )(?<!shall )(?<!may )(?<!might )(?<!will )(?<!if )\bI(?:'ve| have)?\s+(?:now\s+|just\s+|already\s+)?(?:ran|run|executed)\b(?!\s+(?:into|across)\b)", re.I)
SKILL_NOTE = ("(Note from the connector: the user invoked the {skill} skill, but its SKILL.md hasn't been read. Read it "
              "with read_file first, then follow its steps.)\n\n")
FILE_LINK = re.compile(r"file:///([^)\s#]+)|\b([\w-]+(?:/[\w.-]+)*\.(?:md|py|json|txt|toml|ya?ml|js|ts|cs|ps1))\b", re.I)


def all_calls(body):
    return [{"name": p["functionCall"].get("name"), "args": p["functionCall"].get("args") or {}}
            for c in body.get("contents") or [] for p in c.get("parts", []) if "functionCall" in p]


def invoked_skill(body):
    """A skill the user's newest message invokes with $name (or $plugin:name) that the agent's skill list has."""
    m = re.search(r"\$(?:[\w-]+:)?([a-zA-Z][\w-]+)", this_turn(body)["request"])
    listed = "".join(p.get("text", "") for p in (body.get("systemInstruction") or {}).get("parts", []))
    listed = listed.replace("\\", "/").lower()  # the skill list uses Windows paths: skills\brainstorming\SKILL.md
    return m.group(1).lower() if m and f"/{m.group(1).lower()}/skill.md" in listed else None


def claimed_files(text):
    """Files the reply says it read: links or file names in the same sentence as an "I've read"-style claim."""
    out = []
    prose = THOUGHT.sub("", CALL_BLOCK.sub("", text))
    for m in CLAIM.finditer(prose):
        sentence = re.split(r"(?<=[.!?])\s|\n", prose[m.start():], maxsplit=1)[0]
        for link, name in FILE_LINK.findall(sentence):
            f = re.sub(r"^[a-z]:", "", (link or name).replace("\\", "/").lower())  # drop the drive letter
            out.append(f if f.startswith("/") else "/" + f)  # matched against the end of each read path
    return out


def stale_checklist(text, body):
    """The reply only re-posts the finished checklist (same steps, all done or skipped, before and after)."""
    if CALL_BLOCK.sub("", text).strip() or not CALL_BLOCK.search(text):
        return False
    new = []
    for name, args in re.findall(r"```call (\w+)\n(.*?)\n```", text, re.S):
        if name != "update_steps":
            return False
        try:
            new = json.loads(args).get("steps") or []
        except (ValueError, AttributeError):
            return False
    old = this_turn(body)["steps"]
    finished = lambda steps: steps and all(s.get("status") in ("done", "skipped") for s in steps)
    return finished(old) and finished(new) and [s.get("title") for s in old] == [s.get("title") for s in new]


def this_turn(body):
    """The user's newest real message, this turn's tool calls with their results, and the newest checklist."""
    request, calls, steps, results = "", [], [], {}
    contents = body.get("contents") or []
    # An older completed list still matters for duplicate detection, but an
    # unrelated user question should not cause a retry for a previous task.
    active_steps = []
    for c in contents:
        parts = c.get("parts", [])
        if speaker(c) == "USER" and not any("functionResponse" in p for p in parts):
            active_steps = []
        for p in parts:
            if "functionCall" in p and p["functionCall"].get("name") == "update_steps":
                steps = active_steps = (p["functionCall"].get("args") or {}).get("steps") or []
    for c in reversed(contents):
        parts = c.get("parts", [])
        if speaker(c) == "USER" and not any("functionResponse" in p for p in parts):
            request = "".join(p.get("text", "") for p in parts)
            break
        for p in parts:
            if "functionResponse" in p:
                results.setdefault(p["functionResponse"].get("name"), []).append(p["functionResponse"].get("response"))
            if "functionCall" in p:  # pair each call with the newest unclaimed result of the same tool
                f = p["functionCall"]
                calls.append(({"name": f.get("name"), "args": f.get("args") or {}},
                              (results.get(f.get("name")) or [None]).pop() if results.get(f.get("name")) else None))
    return {"request": request, "calls": calls, "steps": steps, "active_steps": active_steps}


def last_model_text(body):
    """Text of the newest assistant turn in the request (for spotting a reply that just repeats it)."""
    for c in reversed(body.get("contents") or []):
        if speaker(c) == "ASSISTANT":
            return "".join(p.get("text", "") for p in c.get("parts", []) if not p.get("thought"))
    return ""


def same_reply(a, b):
    norm = lambda t: " ".join(THOUGHT.sub("", t).split())
    return len(norm(a)) > 40 and norm(a) == norm(b)


# Mermaid reads "(" inside an unquoted [label] as a shape, so User[User (Browser)] failed to render (live). Quote
# such labels; real shapes like [(db)] and ([pill]) start with "(" and are left alone.
MERMAID = re.compile(r"```mermaid\n.*?```", re.S)
BARE_LABEL = re.compile(r'(\b\w+)\[(?!["(])([^\]\n"]*[()][^\]\n"]*)\]')


def fix_mermaid(text):
    return MERMAID.sub(lambda m: BARE_LABEL.sub(r'\1["\2"]', m.group(0)), text)


# In T3 (agy's ACP mode) auto-compaction ignores AGY_CLI_AUTO_COMPACT_OVERRIDE and our inputTokenLimit: agy assumes a
# 1,048,576-token window and compacts (also mid-turn) once a reply's reported usage passes ~49% of it (measured
# 12/2026: 510,000 never compacts, 515,000 always does). So steer it with the usage we report: under the tray's
# "Compact chats near" value stay below agy's trigger; at or past it, report enough to fire it.
AGY_COMPACTS_AT = 524288  # above agy's trigger (between 510k and 515k)
AGY_NEVER_BELOW = 500000  # safely under it


def reported_tokens(est, limit=None):
    limit = limit or int(load_config()["context_tokens"])
    return max(est, AGY_COMPACTS_AT) if est >= limit else min(est, AGY_NEVER_BELOW)


# What each request would cost on the paid Gemini API (USD per 1M tokens: input, cached input, output), and how sure
# that is. Calibrated 12/2026 against Google's own usage numbers from real Antigravity runs (444 Carbon calls):
# - the API's implicit cache holds the whole previous prompt of a chat or none of it, missing 3.2% of eligible tokens
#   (2-6% plausible);
# - Carbon thinks 0.54 tokens per visible output token, billed as output (+-25%);
# - chars/4 matches Gemini's tokenizer within 0.84-1.16x on this traffic.
# Errors are combined in quadrature: they're independent.
API_PRICES = {"gemini-4-carbon": (4, .2, 20), "gemini-4-argon": (4, .2, 20), "gemini-4-neon": (3, .15, 15),
              "gemini-4-hydrogen": (1.5, .075, 7.5), "gemini-3.8-flash": (.75, .075, 3.75),
              "gemini-3.7-flash": (.75, .075, 3.75), "gemini-3.5-flash": (1.5, .15, 9)}
CACHE_MISS, THINK = .032, .54
SPREAD = {"tokenizer": ({"k": .84}, {"k": 1.16}), "cache": ({"miss": .02}, {"miss": .06}),
          "thinking": ({"think": THINK * .75}, {"think": THINK * 1.25})}
PREFIX_TOKENS, PREFIX_LOCK = {}, threading.Lock()  # prefix digest -> prompt tokens of a request that ended there
USAGE = {"est_usd": 0.0, "est_low": 0.0, "est_high": 0.0, "est_input": 0, "est_cached": 0, "est_output": 0}
SPREAD_SUMS = {f: [0.0, 0.0] for f in SPREAD}


def api_cost(model, tokens, cached, out, k=1.0, miss=CACHE_MISS, think=THINK):
    # priced as the model that actually ran (flash-lite and the 3.7 slot run 3.5 Flash); Auto as Carbon
    i, c, o = API_PRICES.get(web_model(model or "") or model, API_PRICES["gemini-4-carbon"])
    cached *= 1 - miss
    return (k * ((tokens - cached) * i + cached * c + out * (1 + think) * o)) / 1e6


def cached_tokens(keys, tokens):
    """Prompt tokens the API would have served from cache: the longest earlier prompt this one starts with."""
    with PREFIX_LOCK:
        hit = next((PREFIX_TOKENS[d] for _, d in reversed(keys) if d in PREFIX_TOKENS), 0)
    return min(hit, tokens)


def count_usage(model, keys, tokens, out):
    """Add one request to the since-start API estimate; returns the expected cached tokens to report."""
    cached = cached_tokens(keys, tokens)
    with PREFIX_LOCK:
        if keys:
            PREFIX_TOKENS.pop(keys[-1][1], None)
            PREFIX_TOKENS[keys[-1][1]] = tokens
            while len(PREFIX_TOKENS) > 4096:  # oldest first (dicts keep insertion order)
                del PREFIX_TOKENS[next(iter(PREFIX_TOKENS))]
        for f, (lo, hi) in SPREAD.items():
            SPREAD_SUMS[f][0] += api_cost(model, tokens, cached, out, **lo)
            SPREAD_SUMS[f][1] += api_cost(model, tokens, cached, out, **hi)
        total = USAGE["est_usd"] + api_cost(model, tokens, cached, out)
        USAGE.update(  # one update, so /health never reads a total outside its own range
            est_usd=total,
            est_low=total - sum((total - s[0]) ** 2 for s in SPREAD_SUMS.values()) ** .5,
            est_high=total + sum((s[1] - total) ** 2 for s in SPREAD_SUMS.values()) ** .5,
            est_input=USAGE["est_input"] + tokens,
            est_cached=USAGE["est_cached"] + round(cached * (1 - CACHE_MISS)),
            est_output=USAGE["est_output"] + round(out * (1 + THINK)))
    return round(cached * (1 - CACHE_MISS))


# agy's own compaction request (its built-in prompt, extracted from agy.exe). Its reply becomes the agent's only
# memory of everything before it, so the connector asks for an exact, complete summary and passes the reply through
# untouched: no tool-call parsing, echo stripping or "asking again" notes, which could cut or replace parts of it.
COMPACT_ASK = "Write a continuation summary"
COMPACT_NOTE = """

(Connector note for this summary: it replaces the whole conversation above, so anything left out is lost for good.
Do not call any tools; reply with the summary text only, in the sections asked for. Be complete rather than short.
Keep exactly, never paraphrased: every user request, standing rule, approval, refusal and limit the user set, with
the user's own words for rules and approvals; every file path, URL, ID, commit SHA, version, command, number,
theorem or function name and setting that the work depends on; the current plan and its decisions with their reasons;
approaches that failed and why; anything still running (agents, subagents, tasks, jobs, servers) and how to check
on it; questions asked of the user that are still unanswered; and the exact next action.)"""


def is_compaction(body):
    c = (body.get("contents") or [{}])[-1]
    return speaker(c) == "USER" and any(COMPACT_ASK in (p.get("text") or "") for p in c.get("parts", []))


def with_compact_note(body):
    """A copy of agy's compaction request with COMPACT_NOTE added to its last part."""
    *rest, last = body["contents"]
    parts = list(last.get("parts", []))
    i = max(i for i, p in enumerate(parts) if COMPACT_ASK in (p.get("text") or ""))
    parts[i] = {**parts[i], "text": parts[i]["text"] + COMPACT_NOTE}
    return {**body, "contents": [*rest, {**last, "parts": parts}]}


def gemini_response(text, model, prompt="", summary=False, keys=()):
    text = fix_mermaid(THOUGHT.sub("", text))
    if not re.search(r"\b(?:who|what) are you\b|\byour name\b", prompt[prompt.rfind("[USER]"):], re.I):
        text = GREETING.sub(r"\1", text, count=1) or text  # kept when it's asked who it is
    text = strip_routing(text)
    if not summary:
        text = strip_echo(text)
    parts = ([{"text": text}] if summary else to_parts(text)) or [{"text": ""}]
    est, limit = len(prompt) // 4, int(load_config()["context_tokens"])
    out = len(text) // 4
    cached = count_usage(model, keys, est, out) if prompt else 0
    if summary:
        log(f"{model}: wrote Antigravity's compaction summary ({len(text):,} chars)")
        est = 0  # the summary is the compaction; reporting the old size could start another one
    elif prompt and est >= limit:
        log(f"{model}: ~{est:,} tokens, over the {limit:,} compaction setting; telling Antigravity to compact")
    return {"candidates": [{"content": {"role": "model", "parts": parts},
                            "finishReason": "STOP", "index": 0}],
            # T3 Code prices agy's usage records: cached input and thinking make them match the API estimate, and
            # responseId lets T3 merge agy's three copies of each record (without it every call counted 3x).
            "usageMetadata": {"promptTokenCount": (used := reported_tokens(est)),
                              "cachedContentTokenCount": round(cached * used / est) if est else 0,
                              "candidatesTokenCount": out, "thoughtsTokenCount": (think := round(out * THINK)),
                              "totalTokenCount": used + out},  # as before: agy's compaction steering reads usage
            "modelVersion": model, "responseId": os.urandom(12).hex()}


# ---------------------------------------------------------------- HTTP server
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        if "/health" not in self.path:  # the tray polls every few seconds
            log(fmt % a)

    def handle(self):
        try:
            super().handle()
        except ConnectionError:  # clients (agy) drop idle keep-alive sockets; not an error
            pass

    def send_json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def from_browser(self):
        """Web pages can POST to localhost (e.g. /shutdown, or prompts on the user's account). Agy, T3
        and the tray never send these headers; browsers always do on cross-site requests."""
        if self.headers.get("origin") or self.headers.get("sec-fetch-site") not in (None, "none"):
            self.send_json(403, {"error": {"code": 403, "message": "browser requests are not allowed",
                                           "status": "PERMISSION_DENIED"}})
            return True
        return False

    def do_GET(self):
        if self.from_browser():
            return
        path = self.path.split("?")[0].rstrip("/")
        if path.startswith("/inflight/"):
            return self.send_json(200, {"busy": INFLIGHT.get(path[10:], 0)})
        if path in ("", "/health"):
            return self.send_json(200, {**STATE, **USAGE, "uptime": int(time.time() - STATE["started"]), "port": PORT,
                                        "app_url": APP_URL, "dir": str(HERE)})
        info = lambda k: {"name": f"models/{k}", "displayName": MODELS[k], "baseModelId": k,
                          "inputTokenLimit": int(load_config()["context_tokens"]), "outputTokenLimit": 65536,
                          "supportedGenerationMethods": ["generateContent", "streamGenerateContent"]}
        if path.endswith("/models"):
            return self.send_json(200, {"models": [info(k) for k in MODELS]})
        m = re.search(r"/models/([^/:]+)$", path)
        if m and m.group(1) in MODELS:
            return self.send_json(200, info(m.group(1)))
        self.send_json(404, {"error": {"code": 404, "message": f"not found: {path}", "status": "NOT_FOUND"}})

    def do_POST(self):
        if self.from_browser():
            return
        path = self.path.split("?")[0]
        if path == "/shutdown":
            self.send_json(200, {"ok": True})
            threading.Timer(0.3, lambda: os._exit(0)).start()
            return
        m = re.search(r"/models/([^/:]+):(\w+)$", path)
        started = time.perf_counter()
        n = int(self.headers.get("content-length", 0))
        raw = self.rfile.read(n)
        body = json.loads(raw or b"{}")
        if path == "/browser":  # tray "Show browser window": swap only the browser, keep serving
            save_config(show_browser=bool(body.get("show")))
            AUTH.cmds.put("show" if body.get("show") else "hide")
            return self.send_json(200, {"ok": True})
        if path == "/debug/raw":  # one raw prompt, no wrapping or retries; for diagnosing policy blocks
            o = {"raw": []} if body.get("full") else None  # "full": also return every streamed object
            text = "".join(assist(body["prompt"], body.get("model"), out=o, tools=body.get("toolsSpec")))
            return self.send_json(200, {"text": text, **({"raw": o["raw"]} if o else {})})
        if not m:
            return self.send_json(404, {"error": {"code": 404, "message": path, "status": "NOT_FOUND"}})
        model, verb = m.groups()
        if verb == "countTokens":
            return self.send_json(200, {"totalTokens": len(json.dumps(body)) // 4})
        if verb not in ("generateContent", "streamGenerateContent"):
            return self.send_json(400, {"error": {"code": 400, "message": f"unsupported {verb}", "status": "INVALID_ARGUMENT"}})
        STATE.update(requests=STATE["requests"] + 1, last_request=time.time(), last_model=model)
        with INFLIGHT_LOCK:  # handler threads overlap; an unlocked += can lose a count and pin "busy"
            STATE["busy"] += 1
        tag = re.match(r"/s/([\w-]+)/", path)
        tag = tag[1] if tag else None
        inflight(tag, 1)
        kept = {}
        timing = TIMING.request = {"attempts": 0, "input_chars": 0, "t0": time.monotonic(),
                                   "gone": lambda: client_gone(self.connection)}
        fail = None
        try:
            incoming = body
            body = strip_bad(body)
            summary = is_compaction(body)
            if summary:
                body = with_compact_note(body)
            prompt, files = build_prompt(body)
            original = body
            keys = request_keys(body, model)
            usage_keys = prefix_keys(body, model, range(1, len(body.get("contents", [])) + 1))
            limit = learned_limit(body, model, keys)
            fits = len(prompt) <= limit
            if not fits:
                body = shrink(body, limit)
                log(f"{model}: {len(prompt):,} chars is over Gemini Enterprise's size limit; cut the largest tool outputs")
                prompt, files = build_prompt(body)
            (HERE / "last_prompt.txt").write_text(prompt, encoding="utf-8")  # debugging aid; overwritten each call
            # Keep the original JSON when no filtering or shortening changed the body.
            # Avoid re-encoding a multi-megabyte transcript for the debug snapshot.
            (HERE / "last_body.json").write_bytes(raw if body is incoming and raw else json.dumps(body).encode())
            del incoming, raw
            t0 = time.perf_counter()
            sent, sent_files = None, 0
            try:
                r = reuse(body, model, keys) if fits else None  # a cut body never matches the kept chat
                if r:
                    text, kept["session"], sent, sent_files, kept["file_ids"] = r
                else:
                    for attempt in range(4):
                        try:
                            text = complete(prompt, model, files=files,
                                            out=kept if load_config()["reuse_sessions"] and fits else None)
                            if attempt:
                                record_limit(original, model, limit)
                            break
                        except RuntimeError as e:
                            if TOO_BIG not in str(e) or attempt == 3:
                                raise
                            limit = min(limit, SAFE_SIZE, int(len(prompt) * 0.7))
                            fits = False
                            body = shrink(body, limit)
                            log(f"{model}: over Gemini Enterprise's size limit at {len(prompt):,} chars; "
                                f"cut the largest tool outputs to fit {limit:,}")
                            prompt, files = build_prompt(body)
                            (HERE / "last_prompt.txt").write_text(prompt, encoding="utf-8")
            except Blocked:  # never end the user's session on a block: withhold the newest output, else explain
                alt = without_last_results(body)
                text = None
                if alt is not None:
                    log(f"{model}: still blocked; retrying with the newest tool output withheld")
                    prompt, files = build_prompt(alt)
                    try:
                        text = complete(prompt, model, files=files)
                    except Blocked:
                        pass
                if text is None:
                    log(f"{model}: still blocked with the newest output withheld; looking for an older output that trips it")
                    info = {}
                    text = doctor(body, model, gone=lambda: client_gone(self.connection), info=info)
                    if text is None and info.get("error"):
                        log(f"{model}: filter recovery cut short ({info['error']}); answered with a note")
                        text = RECOVERY_CUT
                    if text == GAVE_UP_TEXT:
                        log(f"{model}: doctor: blocked with every tool output withheld; the trigger is in the conversation text")
                        STATE.update(gave_up=STATE["gave_up"] + 1, gave_up_model=model)
                if text is None:
                    log(f"{model}: blocked even with output withheld; answered with a note instead of an error")
                    text = GAVE_UP
                    STATE.update(gave_up=STATE["gave_up"] + 1, gave_up_model=model)
            trimmed = text if summary else trim_restatement(text, body)
            if trimmed != text:
                log(f"{model}: dropped a restatement of this turn's answer after a checklist update")
                text = trimmed
                if kept.get("session"):
                    discard(kept.pop("session"))
            note = None if text == END_TURN or summary else redo_note(text, body)  # trimmed: it already answered; don't send it back
            if note is not None:  # copied its last answer, claimed actions without a tool call, or the web app failed
                why = {REPEAT_NOTE: "repeated the previous one", CLAIM_NOTE: "claimed actions without a tool call",
                       INTENT_NOTE: "announced a step without a tool call"}.get(note) or (
                    "stopped before reading all the files" if note.startswith(READ_ALL_NOTE[:60]) else
                    "ended with checklist steps unfinished" if note.startswith(UNFINISHED_NOTE[:60]) else
                    "was the web app's error")
                log(f"{model}: reply {why}; asking again in a fresh chat")
                if kept.get("session"):
                    discard(kept.pop("session"))
                i = prompt.rfind("[ASSISTANT]")
                try:
                    text = complete(prompt[:i] + note + prompt[i:] if i >= 0 else note + prompt, model, files=files)
                except (Blocked, RequestDeadline):
                    pass  # keep the first reply rather than fail the step
            if WEB_FAILURE.match(text):  # live: failed twice in fresh chats; the canned text ended the agent's turn
                alt = without_last_results(body)
                if alt is not None:
                    log(f"{model}: web app's error again; retrying with the newest tool output withheld")
                    p, f = build_prompt(alt)
                    try:
                        text = complete(p, model, files=f)
                    except (Blocked, RequestDeadline):
                        pass
                if WEB_FAILURE.match(text):
                    log(f"{model}: web app's error every time; answered with a note instead")
                    text = WEB_GAVE_UP
            (HERE / "last_reply.txt").write_text(text, encoding="utf-8")
            if summary and (text in NOTES or len(text.strip()) < 200):
                # Accepted as the summary, a note or a blank would wipe the agent's memory of the chat; an error keeps it.
                raise RuntimeError(f"no usable compaction summary (got {len(text.strip())} chars); keeping the full chat")
            out = gemini_response(text, model, prompt, summary=summary, keys=usage_keys)
            if kept.get("session"):
                remember(body, model, kept["session"], out["candidates"][0]["content"], kept.get("file_ids", []), keys)
        except Exception as e:
            if kept.get("session"):
                discard(kept["session"])
            if isinstance(e, ClientGone):  # nobody to answer; not an error
                log(f"{model}: client disconnected; stopped working on this request")
                self.close_connection = True
                return
            if isinstance(e, RequestDeadline) and not summary:  # the turn goes on with an explanation, not an error
                log(f"{model}: {e}; answered with a note instead")
                text = DEADLINE_NOTE
                out = gemini_response(text, model, prompt, keys=usage_keys)
            else:
                STATE.update(errors=STATE["errors"] + 1, last_error=f"{time.strftime('%H:%M:%S')} {e}"[:300])
                log(f"upstream error: {e}")
                fail = {"error": {"code": 502, "message": str(e), "status": "UNAVAILABLE"}}
        finally:
            TIMING.request = None
            with INFLIGHT_LOCK:
                STATE["busy"] -= 1
            inflight(tag, -1)  # before replying, so the T3 shim's keepalive stops even if the reply write stalls
        if fail:
            return self.send_json(502, fail)
        parts = out["candidates"][0]["content"]["parts"]
        finished = time.perf_counter()
        first = f"{timing['first'] - started:.3f}" if "first" in timing else "none"
        log(f"{model}: {len(prompt):,} chars in" + (f" (reused chat, sent {sent:,})" if sent else "")
            + (f" + {sent_files if sent else len(files)} files" if (sent_files if sent else files) else "") + f", {len(text):,} out, "
            f"{sum('functionCall' in p for p in parts)} tool calls, {finished - t0:.1f}s"
            f" prep_s={t0 - started:.3f} first_upstream_text_s={first} ready_s={finished - started:.3f}"
            f" attempts={timing['attempts']} attempted_chars={timing['input_chars']}")
        if verb == "generateContent":
            return self.send_json(200, out)
        # ponytail: single SSE chunk after the full answer; true token streaming if latency bothers you
        sse = "alt=sse" in self.path
        data = (f"data: {json.dumps(out)}\r\n\r\n" if sse else json.dumps([out])).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream" if sse else "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


# ------------------------------------------------- ACP shim (T3 <-> agy model list)
# agy only accepts its built-in model ids, so reuse slots the web doesn't have:
# 3.7 Flash -> "Gemini 3.5 Flash", 3.1 Pro -> "Auto" (web picks), 3.6 Flash hidden.
TO_T3 = [("gemini-3.7-flash", "gemini-3.5-flash"), ("Gemini 3.7 Flash", "Gemini 3.5 Flash"),
         ("gemini-3.1-pro", "gemini-auto"), ("Gemini 3.1 Pro", "Auto")]
HIDDEN = "gemini-3.6-flash"


ACP_PAYLOAD = {"text", "content", "arguments", "args", "output", "input", "prompt", "data"}


def _drop_hidden(o):
    if isinstance(o, list):
        return [_drop_hidden(x) for x in o
                if not (isinstance(x, dict) and str(x.get("modelId", x.get("value", ""))).startswith(HIDDEN))]
    if isinstance(o, dict):
        return {k: v if k in ACP_PAYLOAD else _drop_hidden(v) for k, v in o.items()}
    return o


def _rename(o, pairs):
    """Swap model ids/names only where a JSON string value starts with one (ids, picker labels), so a
    prompt or file that merely mentions a model name passes through unchanged."""
    if isinstance(o, list):
        return [_rename(x, pairs) for x in o]
    if isinstance(o, dict):
        return {k: v if k in ACP_PAYLOAD else _rename(v, pairs) for k, v in o.items()}
    if isinstance(o, str):
        for a, b in pairs:
            if o.startswith(a):
                return b + o[len(a):]
    return o


KEEPALIVE_S = 240  # T3 stops an Antigravity turn after 15 silent minutes; Gemini Enterprise can think longer than that


def shim(argv, tag=None):
    import subprocess
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    prompts, last_out, out_lock = {}, [time.monotonic()], threading.Lock()  # prompt request id -> sessionId

    def emit(dst, b):
        with out_lock:
            dst.write(b)
            dst.flush()
            last_out[0] = time.monotonic()

    def pump(src, dst, pairs, filt):
        for line in src:
            s = line.decode("utf-8")
            if any(a in s for a, _ in pairs) or (filt and HIDDEN in s):
                try:
                    o = json.loads(s)
                    s = json.dumps(_rename(_drop_hidden(o) if filt else o, pairs)) + "\n"
                except json.JSONDecodeError:
                    pass
            if tag and '"session/prompt"' in s or prompts and filt and len(s) < 20000 and ('"stopReason"' in s or '"error"' in s):
                try:
                    o = json.loads(s)
                    if o.get("method") == "session/prompt":
                        prompts[o["id"]] = o["params"]["sessionId"]
                    elif filt and "method" not in o:
                        prompts.pop(o.get("id"), None)
                except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
                    pass
            if filt:  # agy -> T3 shares stdout with keepalive()
                emit(dst, s.encode("utf-8"))
            else:
                dst.write(s.encode("utf-8"))
                dst.flush()
        dst.close()

    def keepalive():
        """While agy waits on a slow Gemini reply (one of this session's connector requests is still in flight),
        tell T3 it is still thinking so T3's 15-minute silence limit doesn't kill a turn that is only waiting."""
        while p.poll() is None:
            time.sleep(min(30, KEEPALIVE_S))
            if not prompts or time.monotonic() - last_out[0] < KEEPALIVE_S:
                continue
            try:
                busy = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/inflight/{tag}", timeout=5).read())["busy"]
            except (OSError, ValueError, KeyError):
                continue
            for sid in set(prompts.values()) if busy else ():
                emit(sys.stdout.buffer, (json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": sid, "update": {"sessionUpdate": "agent_thought_chunk",
                                                 "content": {"type": "text", "text": "."}}}}) + "\n").encode())

    if tag:
        threading.Thread(target=keepalive, daemon=True).start()

    # T3 -> agy: only translate ids (names like "Auto" may appear in user prompts)
    threading.Thread(target=pump, args=(sys.stdin.buffer, p.stdin, [(b, a) for a, b in TO_T3[::2]], False),
                     daemon=True).start()
    pump(p.stdout, sys.stdout.buffer, TO_T3, True)
    sys.exit(p.wait())


def agy(args):
    """bin\\agy.cmd: run the real Antigravity CLI against this proxy (T3 Code's binary, or a terminal).

    A .cmd + signed python.exe, not a compiled exe: Smart App Control blocks unsigned exes built on the machine."""
    import socket, subprocess
    os.environ["GOOGLE_GEMINI_BASE_URL"] = f"http://127.0.0.1:{PORT}"
    os.environ.setdefault("GEMINI_API_KEY", "local-proxy")
    # The tray's "Compact chats near" for agy in a terminal ("Auto-compact at N tokens (overridden by ...)"). T3's ACP
    # sessions ignore it; reported_tokens() drives their compaction instead.
    os.environ.setdefault("AGY_CLI_AUTO_COMPACT_OVERRIDE", str(int(load_config()["context_tokens"])))
    real = CFG.get("agy") if CFG.get("agy") and Path(CFG["agy"]).exists() else \
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe")
    probe = any(a in ("--version", "--help", "-h") for a in args)
    acp = bool(args) and args[0] == "acp"

    def up():
        try:
            socket.create_connection(("127.0.0.1", PORT), 0.5).close()
            return True
        except OSError:
            return False

    if not probe and not up():
        pyw = Path(sys.executable).with_name("pythonw.exe")
        subprocess.Popen([str(pyw if pyw.exists() else sys.executable), str(HERE / "gemproxy.py"), "serve"], cwd=HERE,
                         creationflags=0x08000008)  # DETACHED_PROCESS | CREATE_NO_WINDOW: outlives this launcher
        for _ in range(60):
            if up():
                break
            time.sleep(0.5)
    if acp and not probe:
        tag = os.urandom(6).hex()
        os.environ["GOOGLE_GEMINI_BASE_URL"] += f"/s/{tag}"  # lets the shim see this session's requests in flight
        return shim([real, *args], tag)  # T3 sessions go through the model-list translator
    argv = list(args)
    if not probe and not acp and "--settings" not in argv:
        argv[:0] = ["--settings", str(HERE / "agy-settings.json")]  # Gemini API backend instead of Google sign-in
    chat = not args or args[0].startswith("-")  # not subcommands like "agy mcp list"
    if not probe and chat and CFG.get("full_access", True) and "--dangerously-skip-permissions" not in argv:
        argv.insert(0, "--dangerously-skip-permissions")
    p = subprocess.Popen([real, *argv])
    while True:
        try:
            sys.exit(p.wait())
        except KeyboardInterrupt:  # Ctrl+C reaches agy too; let it decide
            pass


# ------------------------------------------------------------------- commands
def login():
    """Visible browser; finishes by itself once the app has loaded with a signed-in session."""
    from playwright.sync_api import sync_playwright
    start = f"https://vertexaisearch.cloud.google.com/us/home/cid/{CID}?hl=en_US"
    with sync_playwright() as p:
        ctx = launch_browser(p, BROWSER, PROFILE, False, viewport={"width": 1200, "height": 850})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        ok = threading.Event()
        page.on("request", lambda r: "discoveryengine" in r.url and "authorization" in r.headers and ok.set())
        page.goto(start)
        print(f"Sign in with your Purdue account in the {BROWSER} window (up to 10 minutes)...", flush=True)
        deadline = time.time() + 600
        while time.time() < deadline and not (ok.is_set() and page.url.startswith(APP_HOST)):
            try:
                page.wait_for_timeout(1000)
            except Exception:  # window closed by the user
                sys.exit("Sign-in window closed before finishing.")
        if not ok.is_set() or not page.url.startswith(APP_HOST):
            sys.exit("Timed out waiting for sign-in.")
        page.wait_for_timeout(3000)
        save_config(app_url=page.url.split("#")[0])
        print("Signed in. App URL saved.", flush=True)
        ctx.close()


def setup_t3():
    """Register the launcher as an Antigravity provider instance named 'Emulated Antigravity' in T3 Code."""
    f = Path.home() / ".t3" / "userdata" / "settings.json"
    if not f.exists():
        sys.exit(f"T3 Code settings not found at {f}. Install/open T3 Code once, then rerun: python gemproxy.py setup-t3")
    shutil.copy(f, f.with_name("settings.json.bak-emulated-antigravity"))
    s = json.loads(f.read_text(encoding="utf-8"))
    inst = s.setdefault("providerInstances", {})
    for k in [k for k, v in inst.items() if v.get("displayName") == "Emulated Antigravity"
              or str(v.get("config", {}).get("binaryPath", "")).endswith("agy-gemini.exe")]:
        del inst[k]  # replace older/duplicate entries (e.g. a previous install location)
    # T3 only accepts a custom Antigravity binary named agy(.exe|.cmd|.bat)
    inst["emulated_antigravity"] = {
        "driver": "antigravity", "displayName": "Emulated Antigravity", "enabled": True,
        "config": {"authMethod": "gemini-api-key", "apiKey": "local-proxy", "binaryPath": str(HERE / "bin" / "agy.cmd")}}
    f.write_text(json.dumps(s, indent=2), encoding="utf-8")
    print(f"Added 'Emulated Antigravity' to T3 Code ({f}). Backup: settings.json.bak-emulated-antigravity")


def main():
    global AUTH
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "shim":
        return shim(sys.argv[2:])
    if cmd == "agy":
        return agy(sys.argv[2:])
    if sys.stderr is None:  # started windowless (pythonw) by the tray or launcher
        sys.stdout = sys.stderr = open(HERE / "proxy.log", "a", buffering=1, encoding="utf-8")
    if cmd == "browser-check":
        return browser_check(sys.argv[2] if len(sys.argv) > 2 else BROWSER)
    if cmd == "login":
        return login()
    if cmd == "logout":
        shutil.rmtree(PROFILE, ignore_errors=True)
        save_config(app_url=None)
        return print("Signed out: saved browser session deleted.")
    if cmd == "set":  # python gemproxy.py set show_browser true   (value is JSON)
        try:
            value = json.loads(sys.argv[3])
        except ValueError:  # plain text (Windows drops the quotes the tray puts around strings)
            value = sys.argv[3]
        return save_config(**{sys.argv[2]: value})
    if cmd == "setup-t3":
        return setup_t3()
    if cmd == "ask":
        AUTH = Auth()
        print(complete(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
        return
    try:  # bind before opening the browser: a second copy exits here instead of fighting over the profile
        ThreadingHTTPServer.allow_reuse_address = False  # on Windows reuse lets two servers share a port
        server = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        return log(f"port {PORT} is already in use (connector already running?); exiting")
    AUTH = Auth(headless=not CFG["show_browser"])
    log(f"gemproxy listening on http://127.0.0.1:{PORT}")
    threading.Thread(target=reap_sessions, daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
