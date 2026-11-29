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


def run(raw, hook=HOOK, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    r = subprocess.run([sys.executable, "-B", "-I", hook], input=raw, capture_output=True, env=env)
    return r.returncode, r.stdout.decode("utf-8")


def context(out):
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""


def expect(name, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fail += 1


def payload(prompt, **extra):
    d = {"prompt": prompt}
    d.update(extra)
    return json.dumps(d).encode("utf-8")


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

with tempfile.TemporaryDirectory() as d:
    copied = shutil.copy(HOOK, d)
    shutil.copy(os.path.join(HOOKS, "model-routing.md"), d)
    with open(os.path.join(d, "session-naming.md"), "w", encoding="utf-8") as f:
        f.write("Naming rule: `[Dev]`, `[Harness]`.")
    cfg = os.path.join(d, "cfg")
    sdir = os.path.join(cfg, "sessions")
    os.makedirs(sdir)
    tp = os.path.join(d, "transcript.jsonl")

    # 1) Unprefixed title in sessions/*.json -> injects naming rule + runtime hints
    with open(os.path.join(sdir, "100.json"), "w", encoding="utf-8") as f:
        json.dump({
            "sessionId": "s-unprefixed",
            "entrypoint": "claude-desktop",
            "name": "Blog cleanup: flashcard",
            "nameSource": "user",
        }, f)
    rc, out = run(
        payload("lanjut cleanup", session_id="s-unprefixed", transcript_path=tp),
        copied,
        {"CLAUDE_CONFIG_DIR": cfg},
    )
    ctx = context(out)
    expect("session-naming injected when title lacks prefix", "Naming rule:" in ctx and "Opus" in ctx)
    expect("notes user-set title and claude-desktop entrypoint",
           "user-set without a [Category] prefix" in ctx and "claude-desktop" in ctx and "set_session_title" in ctx)

    # 2) Validly prefixed title in sessions/*.json -> skips naming rule, keeps routing
    with open(os.path.join(sdir, "101.json"), "w", encoding="utf-8") as f:
        json.dump({"sessionId": "s-ok", "entrypoint": "claude-desktop", "name": "[Harness] writgate: fix"}, f)
    rc, out = run(payload("lanjut", session_id="s-ok"), copied, {"CLAUDE_CONFIG_DIR": cfg})
    ctx = context(out)
    expect("session-naming skipped when already prefixed", "Naming rule:" not in ctx and "Opus" in ctx)

    # 3) Prefixed title in transcript custom-title fallback -> skips naming rule
    with open(tp, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "custom-title", "customTitle": "Old title"}) + "\n")
        f.write(json.dumps({"type": "custom-title", "customTitle": "[Dev] app: add login"}) + "\n")
    rc, out = run(payload("tes", session_id="s-missing-pid", transcript_path=tp), copied, {"CLAUDE_CONFIG_DIR": cfg})
    ctx = context(out)
    expect("transcript custom-title fallback skips naming when prefixed", "Naming rule:" not in ctx and "Opus" in ctx)

    # 4) Non-utility slash command without prefix -> injects naming only; /status stays silent
    rc, out = run(payload("/homelab cek docker", session_id="s-unprefixed"), copied, {"CLAUDE_CONFIG_DIR": cfg})
    ctx = context(out)
    expect("task slash command injects naming only when unprefixed", "Naming rule:" in ctx and "Opus" not in ctx)
    rc, out = run(payload("/status", session_id="s-unprefixed"), copied, {"CLAUDE_CONFIG_DIR": cfg})
    expect("/status stays silent even with session-naming.md", rc == 0 and out.strip() == "")

    # 5) Invalid category prefix -> still treated as unprefixed
    with open(os.path.join(sdir, "102.json"), "w", encoding="utf-8") as f:
        json.dump({"sessionId": "s-badcat", "entrypoint": "cli", "name": "[DONE] fix stuff"}, f)
    rc, out = run(payload("cek", session_id="s-badcat"), copied, {"CLAUDE_CONFIG_DIR": cfg})
    ctx = context(out)
    expect("invalid category [DONE] still triggers naming with CLI hint",
           "Naming rule:" in ctx and "Session entrypoint: cli" in ctx and "/rename" in ctx)

sys.exit(1 if fail else 0)
