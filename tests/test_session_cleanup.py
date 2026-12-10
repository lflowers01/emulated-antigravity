"""Check: one prompt leaves no new chat in the user's Gemini Enterprise history.
Stop the connector first (it holds the browser profile): tray -> Stop connector."""
import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gemproxy as g

g.AUTH = g.Auth()
before = len(g.list_sessions())
ans = "".join(g.assist("Reply with exactly: PONG", "gemini-3.5-flash"))
print("answer:", ans)
assert "PONG" in ans
after = len(g.list_sessions())
print("sessions before/after:", before, after)
assert after <= before, "assist() leaked a web session"
print("CLEANUP OK")
