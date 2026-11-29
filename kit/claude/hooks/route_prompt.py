"""UserPromptSubmit hook for Claude Code: adds the model routing table (model-routing.md, next to this file).

It never changes any setting and never blocks a prompt: the running model reads the table and says when another
model or reasoning level would fit better. Silent on slash commands, bad input or a missing table.
"""
import json
import os
import sys

TABLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "model-routing.md")


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        prompt = str(data.get("prompt", "")).strip()
        if not prompt or prompt.startswith("/"):
            return
        with open(TABLE, encoding="utf-8") as f:
            text = f.read()
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}))
    except Exception:  # noqa: BLE001 - a hook must never break the session
        return


if __name__ == "__main__":
    main()
