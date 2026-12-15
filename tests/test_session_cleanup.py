"""Check: one prompt leaves no new chat in the user's Gemini Enterprise history.
Stop the connector first (it holds the browser profile): tray -> Stop connector (or pass --force)."""
import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import json, os, pathlib, sys, threading, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gemproxy as g


def _running_proxy_status():
    ports = [48765] + ([g.PORT] if getattr(g, "PORT", 48765) != 48765 else [])
    for port in ports:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            status = str(data.get("status") or "running")
            if status.lower() != "offline":
                return port, status
        except (OSError, ValueError):
            continue
    return None


def _profile_dir():
    cfg = g.load_config()
    here = pathlib.Path(g.HERE)
    default_here = pathlib.Path(g.__file__).resolve().parent
    if here != default_here:
        return here / g.PROFILE_DIRS.get(cfg.get("browser", g.BROWSER), "profile")
    return pathlib.Path(g.PROFILE)


def _has_signed_in_profile():
    profile = _profile_dir()
    if not profile.is_dir():
        return False
    cookie_files = [
        profile / "cookies.sqlite",
        profile / "Default" / "Network" / "Cookies",
        profile / "Default" / "Cookies",
    ]
    existing = [p for p in cookie_files if p.is_file() and p.stat().st_size > 0]
    if not existing:
        return False
    if g.load_config().get("app_url"):
        return True
    for p in existing:
        try:
            raw = p.read_bytes()
            if b"SAPISID" in raw or b"__Secure-1PAPISID" in raw or b"__Secure-1PSID" in raw:
                return True
        except OSError:
            continue
    return False


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    force = "--force" in argv
    if not force:
        live = _running_proxy_status()
        if live is not None:
            port, status = live
            print(f"[SKIP] Connector is currently running at 127.0.0.1:{port}/health (status={status!r}); "
                  "stop the connector first or pass --force.")
            return 0
        if not _has_signed_in_profile():
            print(f"[SKIP] {g.HERE} lacks a signed-in browser profile ({_profile_dir()}); "
                  "run 'python gemproxy.py login' or pass --force.")
            return 0

    cleanup_threads = []
    threads_lock = threading.Lock()

    def tracked_discard(name):
        if g.load_config()["delete_chats"]:
            t = threading.Thread(target=g.delete_session, args=(name,), daemon=True)
            with threads_lock:
                cleanup_threads.append(t)
            t.start()
            return t
        return None

    orig_discard = g.discard
    g.discard = tracked_discard
    try:
        g.AUTH = g.Auth()
        before = len(g.list_sessions())
        ans = "".join(g.assist("Reply with exactly: PONG", "gemini-3.5-flash"))
        print("answer:", ans)
        assert "PONG" in ans
        with threads_lock:
            pending = list(cleanup_threads)
        for t in pending:
            t.join(timeout=30)
            assert not t.is_alive(), "discard() cleanup thread timed out before list_sessions()"
        after = len(g.list_sessions())
        print("sessions before/after:", before, after)
        assert after <= before, f"assist() leaked a web session ({before} -> {after})"
        print("CLEANUP OK")
        return 0
    finally:
        g.discard = orig_discard


if __name__ == "__main__":
    sys.exit(main())
