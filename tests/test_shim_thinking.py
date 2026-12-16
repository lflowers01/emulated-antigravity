"""Verify ACP shim strips no-op thought_level configOption and -low/-medium/-high/-xhigh model suffixes."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gemproxy as g


def test_strip_thought_levels_unit():
    sample = {
        "result": {
            "configOptions": [
                {"id": "model", "currentValue": "gemini-4-neon-low", "options": [
                    {"value": "gemini-4-neon-low", "name": "Gemini 4 Neon (Low)"},
                    {"value": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
                ]},
                {"id": "thought_level", "category": "thought_level", "currentValue": "low", "options": [{"value": "low", "name": "Low"}]},
                {"id": "mode", "currentValue": "flash-audit", "options": [{"value": "flash-audit", "name": "Flash Audit"}, {"value": "plan-high", "name": "Plan (High)"}]},
            ],
            "models": {
                "currentModelId": "gemini-4-neon-low",
                "availableModels": [
                    {"modelId": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
                    {"modelId": "gemini-4-neon-xhigh", "name": "Gemini 4 Neon (XHigh)"},
                    {"modelId": "gemini-4-neon-low", "name": "Gemini 4 Neon (Low)"},
                    {"modelId": "gemini-auto-low", "name": "Auto (Low)"},
                    {"modelId": "gemini-auto-high", "name": "Auto (High)"},
                ],
            },
            "text": "keep gemini-4-neon-low in ACP payload untouched",
        }
    }
    cleaned = g._strip_thought_levels(sample)
    res = cleaned["result"]
    assert [o["id"] for o in res["configOptions"]] == ["model", "mode"], res["configOptions"]
    assert res["configOptions"][0]["currentValue"] == "gemini-4-neon", res["configOptions"][0]
    assert res["configOptions"][0]["options"] == [{"value": "gemini-4-neon", "name": "Gemini 4 Neon"}], res["configOptions"][0]
    assert res["configOptions"][1]["currentValue"] == "flash-audit", res["configOptions"][1]
    assert res["configOptions"][1]["options"][0] == {"value": "flash-audit", "name": "Flash Audit"}, res["configOptions"][1]
    assert res["configOptions"][1]["options"][1] == {"value": "plan-high", "name": "Plan (High)"}, res["configOptions"][1]
    assert g._rename({"modelId": "gemini-auto-low"}, g.FROM_T3)["modelId"] == "gemini-3.1-pro"
    grouped = g._strip_thought_levels({
        "configOptions": [{
            "id": "m_pick", "category": "model", "currentValue": "gemini-3.5-flash",
            "options": [
                {"group": "flash", "name": "Flash", "options": [{"value": "gemini-3.5-flash", "name": "Flash"}]},
                {"group": "pro", "name": "Pro", "options": [{"value": "gemini-4-neon-low", "name": "Gemini 4 Neon (Low)"}]},
            ],
        }]
    })
    g_opt = grouped["configOptions"][0]
    assert g_opt["currentValue"] == g.FALLBACK, g_opt
    assert g_opt["options"] == [{"group": "pro", "name": "Pro", "options": [{"value": "gemini-4-neon", "name": "Gemini 4 Neon"}]}], g_opt
    assert res["models"]["currentModelId"] == "gemini-4-neon", res["models"]
    assert res["models"]["availableModels"] == [
        {"modelId": "gemini-4-neon", "name": "Gemini 4 Neon"},
        {"modelId": "gemini-auto", "name": "Auto"},
    ], res["models"]["availableModels"]
    assert res["text"] == "keep gemini-4-neon-low in ACP payload untouched"
    print("strip_thought_levels unit OK")


def test_shim_subprocess_strips_thought_level():
    fake = (
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if m.get('method') == 'session/new':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{"
        "'sessionId':'s1','configOptions':[{'id':'model','currentValue':'gemini-4-neon','options':[{'value':'gemini-4-neon','name':'Gemini 4 Neon'}]},"
        "{'id':'thought_level','category':'thought_level','currentValue':'low','options':[{'value':'low','name':'Low'},{'value':'high','name':'High'}]}],"
        "'models':{'currentModelId':'gemini-4-neon-low','availableModels':[{'modelId':'gemini-4-neon-low','name':'Gemini 4 Neon (Low)'},{'modelId':'gemini-4-neon-xhigh','name':'Gemini 4 Neon (XHigh)'}]}}}), flush=True)\n"
        "        break\n"
    )
    p = subprocess.Popen(
        [sys.executable, "-I", "-B", str(ROOT / "gemproxy.py"), "shim", sys.executable, "-I", "-B", "-c", fake],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(ROOT),
    )
    try:
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {}}) + "\n")
        p.stdin.flush()
        out = json.loads(p.stdout.readline())["result"]
        assert [o["id"] for o in out["configOptions"]] == ["model"], out["configOptions"]
        assert out["models"]["currentModelId"] == "gemini-4-neon", out["models"]
        assert out["models"]["availableModels"] == [{"modelId": "gemini-4-neon", "name": "Gemini 4 Neon"}], out["models"]
        p.stdin.close()
        rc = p.wait(timeout=5)
        assert rc == 0, f"expected clean shim exit 0, got {rc}"
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    print("shim subprocess thought_level strip OK")


if __name__ == "__main__":
    test_strip_thought_levels_unit()
    test_shim_subprocess_strips_thought_level()
    print("all shim thinking checks passed")
