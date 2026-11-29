"""Tests for adapters/codex/route_prompt.py. Run: python -I kit/tests/test_route_prompt_codex.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "adapters", "codex", "route_prompt.py")
fail = 0


def run(payload, hook=HOOK):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    r = subprocess.run([sys.executable, "-B", "-I", hook], input=raw, capture_output=True)
    return r.returncode, r.stdout.decode("utf-8").strip()


def context(out):
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def expect(name, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fail += 1


rc, out = run({"prompt": "design the auth system", "model": "some-model"})
text = context(out)
expect("normal prompt: table injected", rc == 0 and "reasoning effort" in text and '"UserPromptSubmit"' in out)
expect("message names the running model", "Running now: some-model" in text)
for name, raw in (("broken json", b"{nope"), ("empty input", b""), ("not an object", b"[1]"),
                  ("empty prompt", {"prompt": " "}), ("slash command", {"prompt": "/model"})):
    rc, out = run(raw)
    expect(f"silent on {name}", rc == 0 and out == "")

with tempfile.TemporaryDirectory() as d:
    rc, out = run({"prompt": "hi"}, shutil.copy(HOOK, d))
    expect("silent when the table file is missing", rc == 0 and out == "")

sys.exit(1 if fail else 0)
