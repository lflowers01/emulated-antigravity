<p align="center"><img src="assets/flower.png" width="56" alt="flower"></p>

<h1 align="center">Emulated Antigravity</h1>

<p align="center">Use the Gemini models in your Purdue <b>Gemini Enterprise</b> account inside <b>Google Antigravity</b>,<br>
from a terminal or from <a href="https://github.com/pingdotgg/t3code">T3 Code</a>. A small tray app runs it and shows its health.</p>

<p align="center"><b>Beta</b> · Windows 10/11 · <sub>Unofficial student project. Not affiliated with, endorsed by, or supported by Purdue University or Google.</sub></p>

---

## Quick start

Open **PowerShell** and run:

```powershell
irm https://raw.githubusercontent.com/lflowers01/emulated-antigravity/main/install.ps1 | iex
```

A Firefox window opens. Sign in with your Purdue account, and the window closes by itself. Then:

- **Terminal:** Start menu → **Emulated Antigravity (terminal)**, or run `%LOCALAPPDATA%\EmulatedAntigravity\bin\agy.exe` in a project folder.
- **T3 Code:** pick the **Emulated Antigravity** provider.
- **Tray:** the flower icon shows whether the connector is healthy. Hover over it for a summary, or click it for details.

Run the same command again to update. Your sign-in is kept.

## What it does

Purdue's Gemini Enterprise (`vertexaisearch.cloud.google.com`) has **Gemini 4 Neon, Carbon, Hydrogen, Argon,
3.8 Flash and 3.5 Flash**, but only in a web chat. This project lets **Antigravity**, Google's coding agent,
use those models with all of its tools: reading and editing files, running commands, searching, and subagents.

```
T3 Code / terminal ──> bin\agy.exe (launcher) ──> agy (real Antigravity CLI)
                                                    │ Gemini API requests
                                                    ▼
                         gemproxy.py on 127.0.0.1:48765 ──> headless Firefox, signed in to Gemini Enterprise
```

- **`gemproxy.py`** is a local server that looks like the Gemini API to Antigravity. It sends each request through
  your signed-in web session. A headless Firefox keeps that session alive.
- **The launcher** starts the real `agy` in its official Gemini-API mode, pointed at the local server.
- **Tool calls:** the web app has no tool calling. The proxy lists the tools in the prompt, then turns the
  model's ```` ```call ```` code-block replies into real tool calls.
- **The tray app** keeps the connector running and restarts it if it crashes. It also handles sign-in and shows
  the connector's health.

## What the installer does

1. Installs Python 3.12 if you don't have 3.10 or newer, using `winget` or else python.org's installer.
2. Copies this project to `%LOCALAPPDATA%\EmulatedAntigravity`.
3. Installs Playwright and its Firefox build.
4. Installs the Antigravity CLI with Google's official installer if `agy` is missing.
5. Builds `bin\agy.exe` (the launcher) and `EmulatedAntigravityTray.exe` with the C# compiler that comes with Windows.
6. Opens Firefox so you can sign in.
7. Adds the **Emulated Antigravity** provider to T3 Code, if T3 Code is installed.
8. Adds Start menu shortcuts, starts the tray app, and sets it to start with Windows.

## Using it

- **Models:** Gemini 4 Neon, Carbon, Hydrogen, Argon, 3.8 Flash, 3.5 Flash and **Auto** (Gemini Enterprise
  picks one). In the terminal, use `/model` or `--model gemini-4-neon`.
- **Permissions:** the terminal agent has full access by default, so it edits files and runs commands without
  asking. Antigravity still blocks the commands on its own denylist. To be asked first, set
  `"full_access": false` in `config.json`. In T3 Code, choose *Full access* in a thread's mode menu.
- **Status window** (click the tray icon) shows the account, uptime, requests, errors and the last model.
  Its buttons can: start or stop the connector, open the terminal, sign in or switch account, sign out, open the
  log, open the last prompt, open Gemini Enterprise on the web, and add the provider to T3 Code.
  Below the buttons: *Start with Windows* (on by default). **Debug settings** (collapsed by default):
  - *Expose browser window*: off by default. Shows the connector's Firefox window. Turning it on or off doesn't
    interrupt running requests.
  - *Delete connector chats from web history*: on by default. Each agent step uses a temporary web chat, and
    this setting deletes it right after the step.

| Tray dot | Meaning |
|---|---|
| green | ready |
| gold | working on a request |
| amber | starting |
| red | signed out or error (click to sign in again) |
| grey | stopped |

## Good to know

- **Speed:** each agent step takes about 10–40 s, and writing a big file can take 2–3 minutes. Replies arrive
  whole, not streamed. The web backend has no prompt caching, so every step resends the conversation.
  Several sessions can run at once without waiting on each other.
- **Context:** the full context window is available. Prompts of about 750k tokens were tested.
- **Security filter:** Gemini Enterprise blocks replies that look like raw function-call JSON. That's why tool
  calls are written as ordinary code blocks, and in testing this stopped the blocks. If a reply is still
  blocked, the proxy retries it, then answers that step with Gemini 4 Carbon and says so in the reply.
- **`/agents` is empty in the terminal.** It lists Google's cloud agents, and those need a Google sign-in rather
  than API mode. Subagents still work.
- **Text only:** images and attachments aren't sent, and the effort setting has no effect.
- **Your account, your responsibility:** this automates your own web session. Use it the way you'd use the
  website, and follow Purdue's acceptable use policies.
- **Privacy:** everything runs on your PC. Your session is stored in the install folder's `profile\`. Never share that folder.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Tray dot is red, "Signed out" | Tray → *Sign in / switch account* |
| T3 Code says the custom Antigravity executable is missing | Tray → *Add to T3 Code*, then refresh providers in T3 |
| T3 Code says "Connect with Gemini API key to load models" | T3 → *Open provider setup* → **Connect** (needed once) |
| A reply says a security policy blocked it | The proxy retries automatically. If it keeps happening, open an issue with `last_prompt.txt` (remove anything private first) |
| Anything else | Tray → *Open log* (`proxy.log` has one line per request, with timing and tool-call count) |

**Uninstall:**
1. Tray → *Quit*.
2. Delete `%LOCALAPPDATA%\EmulatedAntigravity` and the Start menu folder *Emulated Antigravity*.
3. Delete the `EmulatedAntigravity` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`.
4. In T3 Code, remove the provider.

---

## For AI agents installing or debugging this

Follow these steps exactly. Never handle the user's credentials.

1. **Install:** `irm https://raw.githubusercontent.com/lflowers01/emulated-antigravity/main/install.ps1 | iex`.
   It's idempotent. The install root is `%LOCALAPPDATA%\EmulatedAntigravity`, or `$env:EMULATED_ANTIGRAVITY_DIR` if set.
2. **Sign-in needs the human.** `python gemproxy.py login` opens a visible Firefox, where the human signs in with
   Purdue SSO and 2FA. Never type credentials yourself. The command exits 0 once a session is captured, and saves
   `app_url` (including the `/u/N` account slot) to `config.json`.
3. **Health:** `GET http://127.0.0.1:48765/health` returns `status` (`starting`, `ready`, `signed_out` or `error`)
   plus `account`, `requests`, `errors`, `blocked`, `last_model` and `last_error`. If the request fails, the proxy isn't running.
4. **Start and stop:** `pythonw gemproxy.py serve` starts it. The tray and `bin\agy.exe` start it automatically.
   `POST /shutdown` stops it. Only one copy can run, and a second one exits right away. Stop the proxy before
   `login` or `tests\test_session_cleanup.py`.
5. **T3 Code:** `python gemproxy.py setup-t3` writes `providerInstances.emulated_antigravity` to
   `~/.t3/userdata/settings.json`, with driver `antigravity`, authMethod `gemini-api-key` and binaryPath
   `<root>\bin\agy.exe`. It replaces older entries and keeps a `.bak-emulated-antigravity` backup.
   T3 only accepts custom binaries named `agy.exe`.
6. **Verify:**
   - `python tests\test_parser.py`: offline tool-call parsing check.
   - `python tests\test_proxy.py`: proxy running. Checks a plain reply, a tool call, a tool result and a 150k-character prompt.
   - `python tests\acp_probe.py --prompt`: drives `bin\agy.exe` over ACP the way T3 does, and prints the model list.
   - `python tests\test_session_cleanup.py`: proxy stopped. Checks that no web chats are left behind.
7. **Config** (`config.json`; edit with `python gemproxy.py set <key> <json-value>`):

   | Key | Meaning |
   |---|---|
   | `port` | default 48765 |
   | `cid` | Purdue's Gemini Enterprise config ID. Other schools: the `.../home/cid/<cid>` part of their URL. Model IDs may differ too (see `MODELS` in `gemproxy.py`) |
   | `app_url` | set by `login` |
   | `python`, `agy` | set by the installer |
   | `full_access` | auto-approve tools in the terminal, default `true` |
   | `show_browser` | default `false`. Change it live with `POST /browser {"show": true}` |
   | `delete_chats` | default `true` |

   Debugging: `last_prompt.txt` and `last_reply.txt` hold the latest exchange. `POST /debug/raw {"prompt", "model"}`
   sends one unwrapped prompt, which is useful for finding what trips the security filter.

### Files

| File | Purpose |
|---|---|
| `gemproxy.py` | proxy, login/logout, settings, T3 setup, and the ACP model-list translator (`shim`) |
| `agy-gemini.cs` → `bin\agy.exe` | launcher: points the real `agy` at the proxy and starts the proxy if needed |
| `EmulatedAntigravityTray.cs` → `EmulatedAntigravityTray.exe` | tray app |
| `agy-settings.json` | `{"modelProvider": "gemini"}` for terminal use |
| `install.ps1` | one-command installer and updater |
| `tests\` | checks |

## License

MIT for the code (see `LICENSE`). The flower icon (`assets/flower.png`) belongs to the author and isn't covered
by the MIT license. "Purdue", "Gemini" and "Antigravity" are trademarks of their owners and are used only to
describe compatibility.
