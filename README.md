<div align="center">

<img src="assets/icon.png" width="96" alt="Emulated Antigravity logo">

# Emulated Antigravity

**Use your Purdue Gemini Enterprise models inside Google Antigravity, the coding agent.**<br>
Gemini 4 Neon, Carbon, Hydrogen and Argon read your code, edit files and run commands from a terminal or T3 Code.

[![Release](https://img.shields.io/github/v/release/lflowers01/emulated-antigravity?label=release&color=CFB991)](https://github.com/lflowers01/emulated-antigravity/releases)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-black)
[![License](https://img.shields.io/badge/license-MIT-black)](LICENSE)

[Quick start](#quick-start) · [Updating](#updating) · [How it works](#how-it-works) · [Using it](#using-it) · [Troubleshooting](#troubleshooting) · [For AI agents](#for-ai-agents-installing-or-debugging-this)

<sub>Made by <img src="assets/flower.png" height="14" alt=""> <a href="https://www.lucasflowers.com">Lucas</a> · Unofficial student project. Not affiliated with, endorsed by, or supported by Purdue University or Google.</sub>

</div>

---

## Quick start

**Humans:** open **PowerShell** (Start menu → type *PowerShell* → Enter; the built-in Windows PowerShell 5.1
and PowerShell 7 both work, no admin needed) and paste:

```powershell
irm https://raw.githubusercontent.com/lflowers01/emulated-antigravity/main/install.ps1 | iex
```

A connector browser window opens. Sign in with your Purdue account, and the window closes by itself when you're done.
That's it. Now:

- **Terminal:** Start menu → **Emulated Antigravity (terminal)**, or run
  `%LOCALAPPDATA%\EmulatedAntigravity\bin\agy.cmd` inside a project folder.
- **T3 Code:** pick the **Emulated Antigravity** provider.
- **Tray:** a gold arch icon near the clock shows whether everything is healthy. Hover over it for a summary, or
  click it for details and settings.

### Updating

**Easiest:** the tray app checks GitHub every few hours. When there's a new version, a window shows what's new in one
line and offers **Update and restart connector** or **Not now**. *Not now* skips that version; the next one asks again.
You can update any time from the tray icon's right-click menu: **Check for updates...**. **Version history** (in the
same menu and the status window) lists every change. If the repo is private for you, sign in once with the
[GitHub CLI](https://cli.github.com) (`gh auth login`) so the check and the download can reach it.

Or run the **same command** in PowerShell:

```powershell
irm https://raw.githubusercontent.com/lflowers01/emulated-antigravity/main/install.ps1 | iex
```

It stops the connector, installs the newest version and starts it again. Your sign-in and settings are kept,
and you don't need to sign in again. Finish or pause any running T3 Code or terminal session first, because
the restart interrupts it. Check what changed in the [version history](https://github.com/lflowers01/emulated-antigravity/commits/main).

**AI agents** (Claude Code, Codex, Antigravity, ...) asked to set this up for a user: run the same command. The
only step that needs the human is **signing in** in the connector browser window. Never enter credentials yourself.
Details are in [For AI agents](#for-ai-agents-installing-or-debugging-this).

## How it works

1. **You sign in once.** A connector browser window is the only place you type your Purdue password. The connector then
   keeps a hidden copy of that browser open so your session stays alive, the same as leaving a tab open.
2. **Antigravity thinks it's talking to Google's Gemini API.** It's actually talking to a small program on your
   own PC (`127.0.0.1:48765`), the connector.
3. **The connector turns each request into a Gemini Enterprise chat message**, sends it through your signed-in
   session, and hands the reply back to Antigravity.
4. **Tools work through text.** The web chat can't call tools by itself. So the connector lists Antigravity's
   tools (read file, edit file, run command, ...) in the message, the model answers with small ```` ```call ````
   blocks, and the connector turns those back into real tool calls for Antigravity to run on your PC.
5. **Nothing piles up.** Each step's temporary web chat is deleted afterwards, so your Gemini Enterprise
   history stays clean.

```
 you ─▶ Antigravity (terminal or T3 Code)
           │  "Gemini API" request
           ▼
        connector on your PC ──▶ hidden browser, signed in ──▶ Purdue Gemini Enterprise
           ▲                                                          │
           └──────────── reply + tool calls ◀─────────────────────────┘
```

Everything runs on your computer. Your sign-in never leaves your PC except to talk to Google, as it would in the browser.

## What the installer does

1. Installs Python 3.12 if you don't have 3.10 or newer, using `winget` or else python.org's installer.
2. Copies this project to `%LOCALAPPDATA%\EmulatedAntigravity`.
3. Checks Playwright with a temporary browser profile before replacing connector files. Existing installs keep their configured browser; fresh installs try Google Chrome, Microsoft Edge, then Playwright Firefox.
4. Installs the Antigravity CLI with Google's official installer if `agy` is missing.
5. Writes `bin\agy.cmd` (the launcher runs Python and remains subject to local policy) and builds `EmulatedAntigravityTray.exe` with the C# compiler that comes with Windows. If Windows Application Control blocks the tray app, the connector runs without the tray icon.
6. Opens the selected browser so you can sign in.
7. Adds the **Emulated Antigravity** provider to T3 Code, if T3 Code is installed.
8. Adds Start menu shortcuts, starts the tray app, and sets it to start with Windows.

## Using it

- **Models:** Gemini 4 Neon, Carbon, Hydrogen and Argon. Flash models are disabled; **Auto** and any legacy
  Flash or title-generation requests run on Gemini 4 Carbon. In the terminal, use `/model` or `--model gemini-4-neon`.
- **Permissions:** the terminal agent has full access by default, so it edits files and runs commands without
  asking. Antigravity still blocks the commands on its own denylist. To be asked first, set
  `"full_access": false` in `config.json`. In T3 Code, choose *Full access* in a thread's mode menu.
- **Status window** (click the tray icon) groups live state into an account card (signed-in account, active browser, uptime, and **Start** / **Stop**) and 4 metric cards: **Requests** (total count, active badge, errors, and filter blocks), **Warm sessions** (kept chats and reuse rate), **Latency (p50)** (median local connector overhead in ms plus median first-token wait compared to direct Gemini API), and **API cost est.** (what the work since startup would have cost on the paid Gemini API, with a low to high range, estimated at about 4 characters per token with shared-prefix caching and thinking tokens).
  Action buttons open the terminal, sign in or switch account, open the log, open the last prompt, open Gemini Enterprise on the web, and add the provider to T3 Code.
  A **Browser** card (**Chrome**, **Edge**, or **Firefox**, also in the tray right-click menu) runs `browser-check` first, switches to that browser's separate profile when idle, and opens sign-in if needed, alongside **Sign out**.
  The settings card has *Start with Windows* (on by default), *Reuse web chats (faster)* (on by default: each
  step continues the previous step's web chat and sends only what's new; off resends the whole chat every step),
  *Compact chats near* (slider or number box, 10k to 1000k tokens, default 1000k = 1M; lower values keep long chats faster by summarizing older detail sooner, for new chats), and *Drop idle chats after* (1 to 1440 min, default 60 min: a kept chat unused that long is deleted, and the next step starts a fresh one, which is slower).
  **Debug settings** (collapsed by default):
  - *Expose browser window*: off by default. Shows the selected connector browser. Turning it on or off doesn't
    interrupt running requests.
  - *Delete connector chats from web history*: on by default. Each agent step uses a temporary web chat, and
    this setting deletes it right after the step.
  - *Offer to report blocks I can't get past*: on by default. If the content filter blocks a step even after the
    connector retries, switches to Gemini 4 Carbon and hides the newest tool output, a window offers to open a
    prefilled GitHub issue. Nothing is sent unless you submit the issue, and your prompt isn't included (its
    folder opens so you can attach it if you choose). The window also has a *Don't ask again* box.

| Tray dot | Meaning |
|---|---|
| green | ready |
| gold | working on a request |
| amber | starting |
| red | signed out or error (click to sign in again) |
| grey | stopped |

## Good to know

- **Speed:** thinking updates stream live within a few seconds, while tool-enabled steps hold the final reply
  until tool calls and checks finish (about 10-45 s on a kept chat, 2-3 minutes when writing a big file).
  With *Reuse web chats* on, each step sends only what's new (up to 512 chats kept at once and saved across restarts in `sessions_state.json`, with pooled
  keep-alive connections, gzip streaming, and an adaptive pre-warmed session pool for fresh turns).
  Several sessions can run at once without waiting on each other.
- **Context:** up to 1M tokens (see *Compact chats near*). Prompts of about 750k tokens were tested. If steps
  drag in a very long chat, lower the compaction size or start a new chat.
- **Tool calls:** Gemini Enterprise's web chat can only reply with text. When the model wants to read a file or
  run a command, it writes the request as a short code block in its reply. The connector finds these blocks and
  turns them into tool calls that the Antigravity CLI runs on your computer. It then sends the results back to
  Gemini as text. If Gemini Enterprise blocks a reply, the proxy retries it, then answers that step with
  Gemini 4 Carbon and says so in the reply.
- **`/agents` is empty in the terminal.** It lists Google's cloud agents, and those need a Google sign-in rather
  than API mode. Subagents still work.
- **Files:** images, video, audio, PDFs and other files Antigravity attaches (screenshots, `read_file` on media)
  are uploaded to the web chat the same way the web app's attach button does. Gemini Enterprise accepts png,
  jpeg, mp4, mp3, pdf, docx, xlsx, pptx, csv and text/code files; other images (gif, webp, bmp…), audio (wav, flac,
  ogg, m4a…) and video (mov, webm…) are converted to png, mp3 or mp4 first (with the bundled ffmpeg), and svg is
  sent as text. A file Gemini refuses (for example over its size limit) is skipped with a note instead of failing
  the step. Each step sends the newest 10; older ones are noted in the transcript but not re-sent. The effort setting has no effect.
- **Your account, your responsibility:** this automates your own web session. Use it the way you'd use the
  website, and follow Purdue's acceptable use policies.
- **Privacy:** everything runs on your PC. Your session is stored in the install folder under `profile`, `profile-msedge` or `profile-chrome`. Never share these folders.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Tray dot is red, "Signed out" | Tray → *Sign in / switch account* |
| T3 Code says the custom Antigravity executable is missing | Tray → *Add to T3 Code*, then refresh providers in T3 |
| T3 Code says "Connect with Gemini API key to load models" | T3 → *Open provider setup* → **Connect** (needed once) |
| A reply says a security policy blocked it | The proxy retries automatically. Each blocked prompt is saved in `blocked\` (newest 20) and named in `proxy.log`. If it keeps happening, open an issue with one of those files (remove anything private first) |
| A Google sign-in page keeps opening in your browser | A script or tool is running the original `agy`, which can't sign in with Purdue anymore. Point it at `%LOCALAPPDATA%\EmulatedAntigravity\bin\agy.cmd`, or put that `bin` folder first on your user PATH so `agy` means the connector everywhere |
| Anything else | Tray → *Open log* (`proxy.log` has one line per request, with timing and tool-call count, and rotates at 10 MB keeping 3 backups) |

### Browser fails before sign-in

If Firefox shows “Couldn’t load XPCOM”, check the Windows Code Integrity log for a
matching blocked DLL (for example `lgpllibs.dll`). An XPCOM message alone does
not establish the cause. Keep Smart App Control enabled. Use only a browser your
organization approves. Never copy DLLs or browser cookies between installations.

With the updated source, test an installed browser without logging in. Run from the
source directory with the connector's Python environment. The probe uses a new
temporary profile and a blank page. It leaves the running service alone.

```powershell
python .\gemproxy.py browser-check msedge
```

If the probe succeeds and all sessions are idle, select that browser when updating
from the same source directory. Use `chrome` for installed Google Chrome or
`firefox` for bundled Playwright Firefox. An explicit choice disables automatic
fallback. If no approved browser starts, ask your administrator for help.

```powershell
.\install.ps1 -Browser msedge
```

A browser change uses a separate connector profile and requires sign-in again.
The old profile remains on disk. Sign out applies to the current profile only.
A successful probe tests startup and rendering. Campus authentication, browser
management policies and the actual account still require a sign-in test.

**Uninstall:**
1. Tray → *Quit*.
2. Delete `%LOCALAPPDATA%\EmulatedAntigravity` and the Start menu folder *Emulated Antigravity*.
3. Delete the `EmulatedAntigravity` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`.
4. In T3 Code, remove the provider.
5. If you added the connector's `bin` folder to your PATH, remove it.

---

## For AI agents installing or debugging this

Follow these steps exactly. Never handle the user's credentials.

1. **Install:** `irm https://raw.githubusercontent.com/lflowers01/emulated-antigravity/main/install.ps1 | iex`.
   It's idempotent. From a local checkout, `.\install.ps1` accepts `-Dir <path>` (install root, default `%LOCALAPPDATA%\EmulatedAntigravity`), `-Browser <chrome|msedge|firefox>` (explicit browser choice), `-Update` (pull latest from GitHub instead of copying the local folder), and `-NonInteractive` (skip launching the interactive `login` browser window so unattended runs don't block). When piping `irm ... | iex`, the matching env vars are `EMULATED_ANTIGRAVITY_DIR`, `EMULATED_ANTIGRAVITY_BROWSER`, `EMULATED_ANTIGRAVITY_UPDATE=1`, and `EMULATED_ANTIGRAVITY_NONINTERACTIVE=1`.
2. **Sign-in needs the human.** `python gemproxy.py login` opens a visible browser, where the human signs in with
   Purdue SSO and 2FA. Never type credentials yourself. The command exits 0 once a session is captured, and saves
   `app_url` (including the `/u/N` account slot) to `config.json`. On a relay install, `login` refuses unless `--force-primary` is passed.
3. **Health and in-flight checks:** `GET http://127.0.0.1:48765/health` returns `status` (`starting`, `ready`, `signed_out` or `error`), `version`,
   `account`, `requests`, `errors`, `blocked`, `busy`, `busy_subagents`, `queued`, `max_concurrent`, `backpressure`, `warm_sessions`, `last_model`, `last_error`, `inflight_tags`, `tag_conversations`, `inflight_conversations`, `recent_conversations`, and rolling latency metrics (`prep_ms_avg`, `prep_ms_p50`, `prep_s_avg`, `prep_s_p50`, `proxy_ms_avg`, `proxy_ms_p50`, `ttft_ms_p50`, `ttft_ms_avg`, `web_extra_ms_p50`, `reuse_pct`). In relay mode `/health` adds `mode: "relay"` and `upstream`; for non-loopback or reverse-proxied callers `dir` and `app_url` are redacted. `GET /inflight/<id>` inspects a single conversation UUID or `/s/<tag>` session tag (`busy`, `tag_busy`, `subagent`, `last_stop_kind`, `tool_calls`, `last_activity_ts`, `conversations`). If `/health` fails, the proxy isn't running.
4. **Start and stop:** `pythonw gemproxy.py serve` starts it. The tray and `bin\agy.cmd` start it automatically.
   `POST /shutdown` stops it when idle and returns HTTP `409` if any request, subagent, session tag, or recent `tool_call` (within 600 s) is still active; pass `POST /shutdown?force=1` to stop immediately anyway. Only one copy can run, and a second one exits right away. Stop the proxy before `login` or `tests\test_session_cleanup.py`.
5. **T3 Code:** `python gemproxy.py setup-t3` writes `providerInstances.emulated_antigravity` to
   `~/.t3/userdata/settings.json`, with driver `antigravity`, authMethod `gemini-api-key` and binaryPath
   `<root>\bin\agy.cmd`. It replaces older entries and keeps a `.bak-emulated-antigravity` backup.
   T3 only accepts custom binaries named `agy.exe`, `agy.cmd` or `agy.bat`.
6. **Verify:**
   - `python tests\test_parser.py`: offline tool-call parsing check.
   - `python tests\test_auth_recovery.py`, `tests\test_relay_and_lease.py`, `tests\test_early_thought.py`, `tests\test_shim_thinking.py`: offline auth fail-fast/SSO recovery, relay/lease/back-pressure, pre-thinking SSE ack, and ACP thinking-level strip checks.
   - `python tests\test_proxy.py`: proxy running. Checks a plain reply, a tool call, a tool result and a 150k-character prompt.
   - `python tests\acp_probe.py --prompt`: drives `bin\agy.cmd` over ACP the way T3 does, and prints the model list.
   - `powershell -ExecutionPolicy Bypass -File tests\test_app_control.ps1`: tests the current machine and browser build in audit mode. It cannot certify another build or an enforced policy. It loads Microsoft's Smart App Control policy in audit mode (admin, one UAC prompt), checks that a new unsigned exe is flagged, runs the connector, T3's ACP path and the terminal, then removes the policy. It restarts the connector.
   - `python tests\test_session_cleanup.py`: proxy stopped. Checks that no web chats are left behind.
7. **Config** (`config.json`; edit with `python gemproxy.py set <key> <json-value>`):

   | Key | Meaning |
   |---|---|
   | `port` | default 48765 |
   | `cid` | Purdue's Gemini Enterprise config ID. Other schools: the `cid/<cid>` part of their Gemini Enterprise URL. Model IDs may differ too (see `MODELS` in `gemproxy.py`) |
   | `app_url` | set by `login` |
   | `project` | Google Cloud project number used for file uploads, default `"399990213106"` |
   | `browser` | browser engine for the connector session: `firefox` (default), `msedge`, or `chrome` |
   | `python`, `agy` | set by the installer |
   | `full_access` | auto-approve tools in the terminal, default `true` |
   | `show_browser` | default `false`. Change it live with `POST /browser {"show": true}` |
   | `delete_chats` | default `true` |
   | `context_tokens` | context limit reported to Antigravity for compaction steering, default `1000000` |
   | `reuse_sessions` | keep each step's web chat for incremental follow-up turns, default `true` |
   | `reuse_idle_minutes` | minutes before an idle kept web chat is dropped and deleted, default `60` |
   | `report_blocks` | offer a GitHub issue report in the tray on an unrecovered filter block, default `true` |
   | `hide_routing` | strip Gemini Enterprise file-and-coding handoff sentences from replies, default `true` |
   | `bind_host` | listen address on the primary machine, default `"127.0.0.1"` (non-loopback requires `relay_token` >= 24 chars and also keeps `127.0.0.1` open for local clients) |
   | `relay_token` | shared bearer token for remote primary/relay mode (`python gemproxy.py relay-init`) |
   | `upstream_url` | when set (`python gemproxy.py relay-connect <url> <token>`), run as a browserless relay forwarding to the primary machine (`relay-disconnect` clears it) |
   | `account_lease` | OS-level local lock preventing two installs from opening competing browsers on the same `cid`, default `true` |
   | `early_thought_delay_s` | seconds before slow SSE turns emit a pre-thinking status chunk (`<= 0` disables), default `0` (off) |
   | `max_concurrent_requests` | optional concurrency cap (`0` = unlimited; `> 0` queues overflow and returns HTTP `503` with `Retry-After` after `max_queue_wait_s`) |
   | `max_queue_wait_s` | seconds a queued request waits when `max_concurrent_requests > 0`, default `30.0` |

   Debugging: `last_prompt.txt` and `last_reply.txt` hold the latest exchange. `POST /debug/raw {"prompt", "model"}`
   sends one unwrapped prompt, which is useful for finding out why a reply gets blocked.

### Reading latency logs

On successful generation requests, the first duration after the tool count starts
after local preparation. The additional fields use seconds from the beginning of
the HTTP body read. `prep_s` measures request parsing and prompt preparation,
`first_upstream_text_s` marks the first visible upstream text across all attempts
(including discarded answers), and `ready_s` marks the validated response before
writing the final frame to the client (`streamGenerateContent?alt=sse` streams
thinking chunks as they arrive, and `fresh_reason` records why a step did not reuse
a kept chat). `attempts` counts upstream assistant invocations started. `attempted_chars` sums
their text lengths before attachment processing. Neither field measures billed
tokens, cache hits, or bytes delivered. Debug snapshots can contain private data.
Keep the snapshots local.

[docs/performance-audit.md](docs/performance-audit.md) breaks down where a request's time goes and
why the remaining time is almost all Gemini Enterprise's own processing.

### Files

| File | Purpose |
|---|---|
| `gemproxy.py` | proxy, login/logout, settings, T3 setup, and the ACP model-list translator (`shim`) |
| `bin\agy.cmd` → `gemproxy.py agy` | launcher (written by the installer): points the real `agy` at the proxy and starts the proxy if needed |
| `EmulatedAntigravityTray.cs` → `EmulatedAntigravityTray.exe` | tray app |
| `agy-settings.json` | `{"modelProvider": "gemini"}` for terminal use |
| `install.ps1` | one-command installer and updater |
| `tests\` | checks |

## License

MIT (see `LICENSE`). The logo adapts the Antigravity arch from the MIT-licensed
[LobeHub icon set](https://github.com/lobehub/lobe-icons). The flower in the tray's credits (`assets/flower.png`)
belongs to the author and isn't covered by the MIT license. "Purdue", "Gemini" and "Antigravity" are
trademarks of their owners and are used only to describe compatibility.

## Credits

Made by <img src="assets/flower.png" height="16" alt=""> [Lucas](https://www.lucasflowers.com).
