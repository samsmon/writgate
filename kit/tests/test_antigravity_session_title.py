"""Tests for adapters/antigravity/session_title.py. Run: python -B -I kit/tests/test_antigravity_session_title.py"""
import http.server
import json
import os
import subprocess
import sys
import threading

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "adapters", "antigravity", "session_title.py")
fail = 0
STATE = {"title": "Untagged Auto Title", "summary": "fallback summary", "calls": []}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        STATE["calls"].append((self.path, self.headers.get("x-antigravity-csrf-token"), body))
        if self.headers.get("x-antigravity-csrf-token") != "tok-123":
            self.send_response(403)
            self.end_headers()
            return
        if self.path.endswith("/GetConversation"):
            resp = {"id": body["conversationId"], "annotations": {"title": STATE["title"]}, "state": {"summary": STATE["summary"]}}
        elif self.path.endswith("/UpdateConversation"):
            STATE["title"] = body["annotations"]["title"]
            resp = {"id": body["conversationId"], "annotations": {"title": STATE["title"]}, "state": {"summary": STATE["summary"]}}
        else:
            self.send_response(404)
            self.end_headers()
            return
        raw = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def expect(name, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fail += 1


def run_cli(args, env_override=None):
    env = os.environ.copy()
    if env_override is not None:
        env.update(env_override)
    return subprocess.run([sys.executable, "-B", "-I", SCRIPT, *args], env=env, capture_output=True, text=True, encoding="utf-8")


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()
try:
    base_env = {
        "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{srv.server_address[1]}",
        "ANTIGRAVITY_CSRF_TOKEN": "tok-123",
        "ANTIGRAVITY_CONVERSATION_ID": "conv-abc",
    }

    r = run_cli(["get"], base_env)
    expect("get returns current title", r.returncode == 0 and r.stdout.strip() == "Untagged Auto Title")

    r = run_cli(["set", "[Harness] writgate: update hooks"], base_env)
    expect("set updates title", r.returncode == 0 and STATE["title"] == "[Harness] writgate: update hooks")

    r = run_cli(["wrap"], base_env)
    expect("wrap prefixes delete ready - ", r.returncode == 0 and STATE["title"] == "delete ready - [Harness] writgate: update hooks")

    r = run_cli(["wrap"], base_env)
    expect("wrap is idempotent", r.returncode == 0 and STATE["title"] == "delete ready - [Harness] writgate: update hooks")

    bad_env = {k: "" for k in base_env}
    r = run_cli(["get"], bad_env)
    expect("missing env fails cleanly", r.returncode == 1 and "missing Antigravity env vars" in r.stderr)
finally:
    srv.shutdown()
    srv.server_close()

sys.exit(1 if fail else 0)
