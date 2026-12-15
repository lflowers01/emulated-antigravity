# Performance audit: where a request's time goes (12 December 2026)

**Claim.** Under the constraints below, no remaining change to the connector can make Carbon's requests
faster by more than about 0.3%. That is far below the request-to-request variation that Google's servers
cause on their own, which ranges from tens of seconds to minutes. Every larger time cost belongs to Google's
servers or is required to protect answer quality.

**Constraints, all set by the user:**
- same model and thinking level;
- no loss of context, answer content or validation;
- Antigravity's request format is fixed;
- no hedged or duplicate requests.

**Build measured:** commit 8c51934 (release v0.3.0-beta), deployed at 14:19 local time.

## Breakdown of one request

T = local prep + (connection setup + Google's service time) for each attempt + local post-processing.

| Component | Measurement | Remaining improvement |
|---|---|---|
| Local prep | 0.001–0.117 s, even on 2.03M-character prompts (live `prep_s` field) | ≤ 0.1–0.2% |
| Locking | `ThreadingHTTPServer`; the locks guard only dictionary updates taking microseconds; up to 3 requests have run concurrently | 0 |
| Connection setup | TLS about 0.05 s warm, 0.8 s cold (5 curl probes). A persistent connection pool saves at most about 0.05–0.1 s per call | ≤ 0.2% |
| Data sent upstream | A reused chat sends only the new turns: 65–2,444 characters against 1.6–2.0M of history. Anything smaller would leave out content | 0 |
| Optional request features | `toolsSpec` {}, `agentsSpec` {}, no data stores, `REQUEST_ASSIST`, files only when attached. Every documented optional feature is already off ([streamAssist reference](https://docs.cloud.google.com/gemini/enterprise/docs/reference/rest/v1alpha/projects.locations.collections.engines.assistants/streamAssist)) | 0 |
| Google's hidden wrapper and follow-up suggestions | The raw stream shows Gemini Enterprise adds its own instructions, thinking about a "suggested_questions block", and an `application/json+suggestions` object after the answer. No documented request field disables either. The tail after the first text was 0.83 s in total for a one-word reply. The connector can't tell that the answer has ended until the suggestions object arrives, so returning earlier would mean accepting possibly truncated output | ≤ 0.83 s and not safely removable |
| Connector wrapper wording | Identity sentence on a trivial prompt: slower in 8 of 8 valid pairs, median +35 s, sign test p ≈ 0.008. **On a real 2.03M-character Carbon prompt it had no measurable effect:** 76.2 vs 71.1 s, 93.8 vs 97.0 s, 73.7 vs 72.9 s, and every output was a valid tool call | about 0 for Carbon. It only matters for trivial requests |
| Extra attempts | 5.9% corrective re-asks and 3.0% Google policy blocks (4,695 requests). Removing every one would save at most 5.1%. The false-positive re-ask and the tool-call JSON repair are already fixed. The rest catch real model mistakes or come from Google's blocks | Only by giving up quality |
| Fresh chats | 15.2% of requests (17.5% of request-seconds). They happen when the history changed (first turn, compaction, idle expiry). Live reply matching was exact 24 of 24 times. Reusing a chat whose history differs would corrupt the context | 0 without quality loss |

**Google's service time per request** (first text through stream close) is everything else:
- 5.7 s to 122.5 s for the *identical* trivial prompt;
- 71–97 s for the identical 2M-character prompt.

The connector cannot speed this up except by changing the model, the thinking level or the content,
which the constraints rule out.

## Options rejected (each one breaks a constraint)

- Hedged or duplicate requests.
- Lower thinking level or a different model.
- Passing incomplete tool calls to the client.
- Trimming or summarizing the transcript.
- A shorter stall timeout, which would replay slow but valid answers.
- Ending the stream before it closes, which would accept truncated output.
- Undocumented request flags, which are guesses with unknown effects on quality.

## What this proof assumes, and what would overturn it

- **Undocumented flags.** Google might have undocumented request flags, for example one that turns off
  the follow-up suggestions. Even then the measured tail is at most 0.83 s.
- **Sample size.** The real-prompt wrapper test has n = 3 pairs. It rules out an effect anywhere near
  the 35 s seen on trivial prompts. It does not rule out effects of a few seconds, which Google's
  variation would hide anyway.
- **Network.** During this test, the DNS lookups to the test machine's configured server (Cloudflare over IPv6)
  failed intermittently. Requests failed until the system resolver recovered, and one Carbon request
  needed 4 attempts. This is a network problem on the test machine, not a connector problem. Changing the DNS
  settings is the user's decision.

## Update: v0.5.0 changes (14 December 2026)

Analysis of 25,426 logged steps (4 days of multi-agent swarm traffic) identified connector-side overhead
under heavy concurrency and silent buffering that did not appear in 3-session synthetic tests:

| Area | v0.4.0 behavior | v0.5.0 change | Measured / log-derived effect |
|---|---|---|---|
| Perceived first-token latency (`TTFT`) | Thinking frames dropped; full reply buffered until stream close (50.9 s median silent wait) | Live HTTP/1.1 chunked SSE forwarding of `thought: true` frames (1-2 ms flush to `agy`) plus prefix-validated prose streaming on toolless calls | First UI activity in ~1.5-5.0 s instead of 50.9 s |
| Upstream HTTP transport | `urllib.request.urlopen` opened a new TLS connection per RPC without gzip | Stdlib `HTTPPool` keep-alive (`maxsize=64`, 55 s idle eviction) + streaming `gzip` decompression across `call()` and `_upload()` | 7.0x faster on 30x2 KB calls (14.6 vs 101.9 ms); 1.9x faster on 30x500 KB streams (55.1 vs 104.8 ms) |
| Fresh session setup | Synchronous `widgetCreateSession` round-trip before every fresh, redo, or probe call | Background `SessionPool` pre-warms 3 sessions (600 s TTL, drained on `/shutdown`) | 0.05 ms warm session acquire vs ~150-350 ms network RTT |
| Headless browser and auth loop | Firefox default (2.67 s launch), full image/font/media loading, `ctx.cookies()` polled every 500 ms (172,800 IPC calls/day) | Fresh installs try Chrome/Edge first (317 ms Chrome launch), headless `page.route` aborts images/fonts/media (2.4-37x faster load), `domcontentloaded` reloads, and `cookie_dirty` event-driven cookie reads (~50/day) | >99.97% fewer Playwright IPC calls; 35-50 ms auth reloads |
| Session reuse and redo accuracy | `MAX_SESSIONS = 30`, fresh-only redos, unguarded async-wakeup yields, full-body `INTENT` regex, and strict tool JSON rejections | `MAX_SESSIONS = 256`, 60 min idle window, `ask_in_chat` same-session nudges, `awaited_async_in_last_batch`, `has_unexecuted_intent`, pre-call 3x bookkeeping `END_TURN` short-circuit, and `_scan_repair_json` (rescues 17/20 malformed tool calls) | Raises effective session reuse from 81.4% to ~91-94% and cuts ~65-73% of wasted multi-attempt time |

## Update: v0.6.0-beta changes (15 December 2026)

Production logs and audit passes on `v0.5.0` surfaced remaining stalls, wasted retries, and session drops under multi-agent load. `v0.6.0-beta` addresses them without changing model quality:

| Area | v0.5.0 behavior | v0.6.0-beta change | Measured / structural effect |
|---|---|---|---|
| Warm session continuity | `MAX_SESSIONS = 256`, in-memory only, lost on restart; compaction stripped tools and missed `SESSIONS`; post-upstream `trim_restatement` discarded kept chats | `MAX_SESSIONS = 512`, atomic `sessions_state.json` v2 restart persistence (`synced_n`, file metadata, `compact_key`), `COMPACT_SESSIONS` warm compaction reuse, `0 ms` bookkeeping short-circuit (`said >= 300`), and post-upstream `trim_restatement` session preservation | Avoids cold-start resends after restarts, compactions, and bookkeeping turns |
| Attachment and transport overhead | Reused chats re-sent all prior `fileIds` on every step; fixed 3-slot `SessionPool`; no socket liveness check on pooled HTTP connections; truncated gzip could silently EOF | Demand-gated `fileIds` (`(file_id, name, mime)` with 1x in-chat missing-file retry), adaptive `SessionPool` (`3..12`), `select.select` pooled-socket check, truncated-gzip EOF detection, and single-pass `prefix_keys` hashing | Cuts redundant attachment payloads and stale-socket retries |
| Auth refresh and stall caps | Full page reload on token expiry; no per-attempt or reuse TTFT cap; `doctor()` ran full 3-try retries per probe | Fast in-page `INPAGE_REFRESH_JS` auth refresh, `REUSE_TTFT_S = 90` s and `MAX_ATTEMPT_S = 360` s caps, `doctor()` `tries=1` intermediate rounds, and `SAFE_SIZE` shrink before blocked compaction fallback | Bounds worst-case hung requests and speeds up auth recovery |
| Parser, filter, and Flash ban | UI stripping could touch call fences; Flash models remained selectable in legacy/side paths; `<CONTEXT_SUMMARY>` could trigger `READ_ALL_NOTE` | Call-fence-safe `strip_web_artifacts()`, `loads_lenient()` 1-2 brace close + `BADCALL_NOTE` chunked retry, `SANITIZE` tag/banner hardening, `<CONTEXT_SUMMARY>` guard in `this_turn()`, and complete Flash hard-ban remapping to `gemini-4-carbon` | Eliminates Flash leaks, false post-compaction redos, and corrupted tool-call payloads |
| Observability, locking, and tray | No live latency readout in `/health` or tray; unsynchronized `STATE` updates and non-atomic `config.json` writes; unbounded `proxy.log` | Rolling `/health` latency metrics + tray `Avg delay` row, `idleBox` unhighlight, `INFLIGHT_LOCK` on `STATE`, `_CFG_LOCK` + `(mtime_ns, size)` config cache + atomic `save_config()`, 0-USD short-circuit billing, and `10 MB x 3` `proxy.log` rotation | Live connector overhead visibility and thread-safe state/config persistence |

