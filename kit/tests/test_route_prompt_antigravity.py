"""Tests for adapters/antigravity/route_prompt.py. Run: python -I kit/tests/test_route_prompt_antigravity.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "adapters", "antigravity", "route_prompt.py")
fail = 0


def run(payload, hook=HOOK):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    r = subprocess.run([sys.executable, "-B", "-I", hook], input=raw, capture_output=True)
    return r.returncode, json.loads(r.stdout.decode("utf-8") or "null")


def message(out):
    return out["injectSteps"][0]["systemMessage"]["systemMessage"] if out and out.get("injectSteps") else ""


def expect(name, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fail += 1


rc, out = run({"invocationNum": 0, "modelName": "gemini-4-hydrogen-low"})
text = message(out)
expect("first call of a turn: table injected", rc == 0 and "hydrogen-xhigh" in text)
expect("message names the running model", "Running now: gemini-4-hydrogen-low" in text)

rc, out = run({"invocationNum": 1, "modelName": "x"})
expect("later calls of the same turn: nothing", rc == 0 and out == {})
for name, raw in (("broken json", b"{nope"), ("empty input", b""), ("not an object", b"[1]")):
    rc, out = run(raw)
    expect(f"empty object on {name}", rc == 0 and out == {})

with tempfile.TemporaryDirectory() as d:
    rc, out = run({"invocationNum": 0}, shutil.copy(HOOK, d))
    expect("empty object when the table file is missing", rc == 0 and out == {})

sys.exit(1 if fail else 0)
