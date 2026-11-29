"""Manage the current Antigravity conversation title via ConversationService.

Commands (run with python -B -I .agents/hooks/session_title.py <cmd>):
  get [--json]   Print the current title (annotations.title, or state.summary).
  set <title>    Set annotations.title on the current conversation.
  wrap           Prefix annotations.title with 'delete ready - ' if not already prefixed.
"""
import json
import os
import sys
import urllib.error
import urllib.request

PREFIX = "delete ready - "


def _cfg():
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    if not addr or not token or not cid:
        missing = [k for k, v in (
            ("ANTIGRAVITY_LS_ADDRESS", addr),
            ("ANTIGRAVITY_CSRF_TOKEN", token),
            ("ANTIGRAVITY_CONVERSATION_ID", cid),
        ) if not v]
        raise RuntimeError("missing Antigravity env vars: " + ", ".join(missing))
    base = addr if addr.startswith(("http://", "https://")) else f"http://{addr}"
    return base.rstrip("/"), token, cid


def _call(base, token, method, payload):
    url = f"{base}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": token,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} failed: HTTP {e.code} {body}".strip()) from e
    except Exception as e:
        raise RuntimeError(f"{method} failed: {e}") from e


def _title(conv):
    ann = (conv.get("annotations") or {}).get("title", "").strip()
    if ann:
        return ann
    return (conv.get("state") or {}).get("summary", "").strip()


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        sys.stderr.write("usage: session_title.py {get [--json] | set <title> | wrap}\n")
        return 2
    cmd = args[0]
    try:
        base, token, cid = _cfg()
        if cmd == "get":
            conv = _call(base, token, "GetConversation", {"conversationId": cid})
            if "--json" in args[1:]:
                print(json.dumps(conv))
            else:
                print(_title(conv))
            return 0
        if cmd == "set":
            title = " ".join(args[1:]).strip()
            if not title:
                sys.stderr.write("error: set requires a non-empty title\n")
                return 2
            conv = _call(base, token, "UpdateConversation", {
                "conversationId": cid,
                "annotations": {"title": title},
            })
            print(_title(conv) or title)
            return 0
        if cmd == "wrap":
            conv = _call(base, token, "GetConversation", {"conversationId": cid})
            cur = _title(conv)
            if not cur:
                sys.stderr.write("error: conversation has no title or summary to wrap\n")
                return 1
            if cur.startswith(PREFIX):
                print(cur)
                return 0
            new_title = PREFIX + cur
            updated = _call(base, token, "UpdateConversation", {
                "conversationId": cid,
                "annotations": {"title": new_title},
            })
            print(_title(updated) or new_title)
            return 0
        sys.stderr.write(f"error: unknown command {cmd!r}\n")
        return 2
    except RuntimeError as e:
        sys.stderr.write(f"session_title: {e}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
