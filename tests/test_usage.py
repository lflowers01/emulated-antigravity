"""API-cost estimate and the usage T3 Code reads: cache = longest earlier prompt, range brackets the estimate."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gemproxy as g

m = "gemini-4-carbon"
turn = lambda i: {"role": "user" if i % 2 == 0 else "model", "parts": [{"text": f"turn {i} " + "y" * 400}]}
b1 = {"contents": [turn(0)], "systemInstruction": {"parts": [{"text": "sys"}]}}
b2 = {**b1, "contents": [turn(0), turn(1), turn(2)]}
keys = lambda b: g.prefix_keys(b, m, range(1, len(b["contents"]) + 1))

# first call: nothing cached
r1 = g.gemini_response("reply one", m, "p" * 40_000, keys=keys(b1))["usageMetadata"]
assert r1["cachedContentTokenCount"] == 0 and r1["promptTokenCount"] == 10_000
# second call extends the first: its whole 10k prompt is cached (expected value after the measured miss rate)
r2 = g.gemini_response("reply two", m, "p" * 60_000, keys=keys(b2))
u = r2["usageMetadata"]
assert u["cachedContentTokenCount"] == round(10_000 * (1 - g.CACHE_MISS)), u
assert u["thoughtsTokenCount"] == round(u["candidatesTokenCount"] * g.THINK)
assert u["totalTokenCount"] == u["promptTokenCount"] + u["candidatesTokenCount"]  # unchanged: compaction steering
assert len(r2["responseId"]) == 24 and r2["responseId"] != g.gemini_response("x", m, "p")["responseId"]
# an unrelated chat with the same length gets no cache
other = {**b1, "contents": [turn(5), turn(6), turn(7)]}
assert g.gemini_response("z", m, "q" * 60_000, keys=keys(other))["usageMetadata"]["cachedContentTokenCount"] == 0

# the estimate: price check for one known call, and the range brackets the middle
exp = (15_000 - 9_680) * 4 / 1e6 + 9_680 * .2 / 1e6 + 1000 * 1.54 * 20 / 1e6
assert abs(g.api_cost(m, 15_000, 10_000, 1000) - exp) < 1e-9
assert g.USAGE["est_low"] < g.USAGE["est_usd"] < g.USAGE["est_high"]
assert g.USAGE["est_input"] == 10_000 + 15_000 + 0 + 15_000
# a compaction summary is billed but reports no prompt (so agy doesn't compact again)
before = g.USAGE["est_usd"]
s = g.gemini_response("## summary " * 50, m, "p" * 80_000, summary=True)["usageMetadata"]
assert s["promptTokenCount"] == 0 and s["cachedContentTokenCount"] == 0 and g.USAGE["est_usd"] > before
print("usage estimate ok")


# a toolless side call (agy's titles) is never redone for not calling a tool
assert g.redo_note("I'll look at the files next.", {"contents": [{"role": "user", "parts": [{"text": "title this"}]}]}) is None
assert g.redo_note("I'll look at the files next.", {"tools": [{"functionDeclarations": [{"name": "read_file"}]}],
                   "contents": [{"role": "user", "parts": [{"text": "fix the bug"}]}]}) is not None
print("redo guard ok")
