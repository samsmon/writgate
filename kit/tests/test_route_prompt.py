"""Tests for claude/hooks/route_prompt.py. Run: python -I kit/tests/test_route_prompt.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "claude", "hooks")
HOOK = os.path.join(HOOKS, "route_prompt.py")
fail = 0


def run(raw, hook=HOOK):
    r = subprocess.run([sys.executable, "-B", "-I", hook], input=raw, capture_output=True)
    return r.returncode, r.stdout.decode("utf-8")


def context(out):
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""


def expect(name, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fail += 1


def payload(prompt):
    return json.dumps({"prompt": prompt}).encode("utf-8")


rc, out = run(payload("desain ulang arsitektur auth"))
ctx = context(out)
expect("normal prompt: exit 0 with routing context", rc == 0 and "Opus" in ctx and "reasoning" in ctx.lower())
expect("context covers chief and worker", "Chief" in ctx and "Worker" in ctx and "Haiku" in ctx)
expect("output names the event", '"UserPromptSubmit"' in out)

rc, out = run(b"\xef\xbb\xbf" + payload("halo"))
expect("payload with a BOM still works", rc == 0 and "Opus" in context(out))

for name, raw in (("broken json", b"{nope"), ("empty input", b""), ("empty prompt", payload("  ")),
                  ("slash command", payload("/status")), ("not an object", b"[1]")):
    rc, out = run(raw)
    expect(f"silent on {name}", rc == 0 and out.strip() == "")

with tempfile.TemporaryDirectory() as d:
    lone = shutil.copy(HOOK, d)
    rc, out = run(payload("halo"), lone)
    expect("silent when the table file is missing", rc == 0 and out.strip() == "")

sys.exit(1 if fail else 0)
