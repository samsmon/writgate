"""PreInvocation hook for Antigravity: adds the model routing table (model-routing.md, next to this file).

Runs before every model call, so it only speaks on the first call of a turn (invocationNum 0). It never
changes any setting. On bad input or a missing table it answers {} so the session goes on.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(HERE, "model-routing.md")
NAMING = os.path.join(HERE, "session-naming.md")


def main():
    out = {}
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        if data.get("invocationNum") == 0:
            with open(TABLE, encoding="utf-8") as f:
                text = f.read()
            if os.path.isfile(NAMING):
                with open(NAMING, encoding="utf-8") as f:
                    extra = f.read().strip()
                if extra:
                    text = text.rstrip() + "\n\n" + extra + "\n"
            if data.get("modelName"):
                text += f"\nRunning now: {data['modelName']}\n"
            out = {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
    except Exception:  # noqa: BLE001 - a hook must never break the session
        out = {}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
