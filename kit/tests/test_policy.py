"""Tests for core/policy.py. Run: python -I kit/tests/test_policy.py"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
POLICY = os.path.join(HERE, "..", "core", "policy.py")
sys.path.insert(0, os.path.dirname(POLICY))
import policy  # noqa: E402

fail = 0


def expect(name, got, want):
    global fail
    ok = got == want
    print(("ok   " if ok else f"FAIL (got {got}) ") + name)
    if not ok:
        fail += 1


def dec(**kw):
    return policy.evaluate(**kw)[0]


expect("no input", dec(), "allow")
expect("plain commit", dec(command='git commit -m "feat: x"'), "allow")
expect("Co-Authored-By", dec(command='git commit -m "x\n\nCo-Authored-By: A <a@b.c>"'), "deny")
expect("Signed-off-by", dec(command='git commit -m "x" -m "Signed-off-by: A <a@b.c>"'), "deny")
expect("Generated with", dec(command='git commit -m "x" -m "Generated with a tool"'), "deny")
expect("gh pr create with robot emoji", dec(command='gh pr create --body "body \U0001F916"'), "deny")
expect("clean gh pr create", dec(command="gh pr create --title a --body b"), "allow")
expect("trailer text outside a commit is fine", dec(command='echo "Co-Authored-By: x"'), "allow")
expect("commit --author", dec(command='git commit --author="Bot <c@x>" -m x'), "deny")
expect("git config user.name", dec(command='git config user.name "bot"'), "deny")
expect("git config --get user.name is allowed", dec(command='git config --get user.name'), "allow")
expect("git config --list is allowed", dec(command='git config --list'), "allow")
expect("git -c user.email", dec(command='git -c user.email=a@b.c commit -m x'), "deny")
expect("env GIT_COMMITTER_EMAIL", dec(command="GIT_COMMITTER_EMAIL=a@b.c git commit -m x"), "deny")
expect("config that is not identity", dec(command="git config core.hooksPath .githooks"), "allow")
expect("--no-verify", dec(command="git commit --no-verify -m x"), "deny")
expect("env ALLOW_AGENT_TRAILER", dec(command='ALLOW_AGENT_TRAILER=1 git commit -m "feat: x"'), "deny")
expect("env SKIP_COMMIT_FORMAT", dec(command='SKIP_COMMIT_FORMAT=1 git commit -m "wip"'), "deny")
expect("env ALLOW_SECRET_PATTERN", dec(command='ALLOW_SECRET_PATTERN=1 git commit -m "key"'), "deny")
expect("export bypass", dec(command='export ALLOW_AGENT_TRAILER=1; git commit -m "feat: x"'), "deny")
expect("powershell $env bypass", dec(command='$env:SKIP_COMMIT_FORMAT = "1"; git commit -m "wip"'), "deny")
expect("Set-Item env bypass", dec(command='Set-Item env:ALLOW_AGENT_TRAILER 1'), "deny")
expect("SetEnvironmentVariable bypass", dec(command="[Environment]::SetEnvironmentVariable('ALLOW_AGENT_TRAILER','1')"), "deny")
expect("reading the hook that names the bypass", dec(command="grep -n ALLOW_AGENT_TRAILER .githooks/commit-msg"), "allow")
expect("while sleep", dec(command="while true; do sleep 5; done"), "deny")
expect("until sleep", dec(command="until test -f x; do sleep 1; done"), "deny")
expect("sleep then command", dec(command="sleep 30 && cat log"), "deny")
expect("powershell Start-Sleep", dec(command="Start-Sleep -Seconds 5"), "deny")
expect("force push", dec(command="git push --force origin main"), "ask")
expect("force-with-lease", dec(command="git push --force-with-lease"), "ask")
expect("push -f", dec(command="git push origin main -f"), "ask")
expect("reset --hard", dec(command="git reset --hard HEAD~1"), "ask")
expect("clean -fd", dec(command="git clean -fd"), "ask")
expect("branch -D", dec(command="git branch -D old"), "ask")
expect("git tag -d", dec(command="git tag -d v1.0.0"), "ask")
expect("git restore .", dec(command="git restore ."), "ask")
expect("git checkout -- .", dec(command="git checkout -- ."), "ask")
expect("rm -rf", dec(command="rm -rf build"), "ask")
expect("rmdir /s /q", dec(command="rmdir /s /q temp"), "ask")
expect("Remove-Item", dec(command="Remove-Item x -Recurse -Force"), "ask")
expect("Remove-Item shorthand", dec(command="Remove-Item x -r -fo"), "ask")
expect("Remove-Item -Force -Recurse", dec(command="Remove-Item x -Force -Recurse"), "ask")
expect("plain push", dec(command="git push"), "allow")
expect("git status", dec(command="git status -sb"), "allow")
expect("deny wins over ask", dec(command="git commit --no-verify -m x && git reset --hard"), "deny")

big = 30000
expect("big md read in full", dec(read_path="docs/x.md", read_size=big), "deny")
expect("big md read with limit", dec(read_path="docs/x.md", read_size=big, read_limited=True), "allow")
expect("small md", dec(read_path="docs/x.md", read_size=100), "allow")
expect("big source file", dec(read_path="src/x.py", read_size=big), "allow")
expect("unknown size", dec(read_path="docs/x.md", read_size=None), "allow")
expect("read message names file", "x.md" in policy.evaluate(read_path="C:\\w\\x.md", read_size=big)[1], True)

# switches
policy.BLOCK_AGENT_TRAILERS = False
expect("trailer switch off", dec(command='git commit -m "x" -m "Co-Authored-By: A <a@b.c>"'), "allow")
policy.BLOCK_AGENT_TRAILERS = True
policy.ASK_DESTRUCTIVE = False
expect("destructive switch off", dec(command="git reset --hard"), "allow")
policy.ASK_DESTRUCTIVE = True

# Orchestrator state and the seal key: agents must not write .agentic or read the key.
expect("write tool into .agentic", dec(write_path=".agentic/plans/wf.json"), "deny")
expect("write tool into nested .agentic", dec(write_path=r"C:\repo\.agentic\state\tasks\t.json"), "deny")
expect("write tool elsewhere", dec(write_path="src/app.py"), "allow")
expect("name that only contains agentic", dec(write_path="docs/agentic-notes.md"), "allow")
expect("redirect into .agentic", dec(command="echo {} > .agentic/plans/wf.json"), "deny")
expect("python write into .agentic", dec(command="python -c \"open('.agentic/state/tasks/t.json','w').write('x')\""), "deny")
expect("Set-Content into .agentic", dec(command="Set-Content .agentic\\audit\\events.jsonl x"), "deny")
expect("sed -i on .agentic", dec(command="sed -i s/a/b/ .agentic/plans/wf.json"), "deny")
expect("move into .agentic", dec(command="mv plan.json .agentic/plans/wf.json"), "deny")
expect("read .agentic", dec(command="cat .agentic/state/tasks/t.json"), "allow")
expect("orchestrator CLI", dec(command="python -m orchestrator.cli.main task run t1"), "allow")
expect("read seal key", dec(read_path=r"C:\Users\u\AppData\Roaming\writgate\seal.key", read_size=32), "deny")
expect("shell names seal key", dec(command="type %APPDATA%\\writgate\\seal.key"), "deny")
policy.PROTECT_ORCHESTRATOR_STATE = False
expect("state switch off", dec(write_path=".agentic/plans/wf.json"), "allow")
policy.PROTECT_ORCHESTRATOR_STATE = True


def cli(stdin):
    r = subprocess.run([sys.executable, "-I", POLICY], input=stdin, capture_output=True, text=True)
    return r.returncode, r.stdout


code, out = cli(json.dumps({"command": "git reset --hard"}))
expect("cli ask exit 0", code, 0)
expect("cli ask decision", json.loads(out)["decision"], "ask")
expect("cli deny decision", json.loads(cli(json.dumps({"command": "git commit --no-verify"}))[1])["decision"], "deny")
expect("cli broken input allows", json.loads(cli("not json")[1])["decision"], "allow")
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "big.md")
    open(p, "w").write("x" * big)
    expect("cli read", json.loads(cli(json.dumps({"read_path": p, "read_size": big}))[1])["decision"], "deny")

print("ALL TESTS PASSED" if not fail else f"{fail} FAILED")
sys.exit(1 if fail else 0)
