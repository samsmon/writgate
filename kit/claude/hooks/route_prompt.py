"""UserPromptSubmit hook for Claude Code: adds model-routing.md and optional session-naming.md.

It never changes any setting and never blocks a prompt. Silent on bad input or when no context applies.
When session-naming.md sits next to this file, it reads the active session title from CLAUDE_CONFIG_DIR/sessions
and transcript_path, and injects the naming rule only when the current title lacks a valid [Category] prefix.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(HERE, "model-routing.md")
NAMING = os.path.join(HERE, "session-naming.md")
_SKIP_NAMING_SLASH = frozenset((
    "/start", "/wrap", "/rename", "/status", "/compact",
    "/clear", "/help", "/model", "/resume", "/exit", "/doctor", "/review",
))
_IGNORE_TOKENS = frozenset(("[Category]", "[DONE]", "[WIP]"))
_TOKEN_RE = re.compile(r"`(\[[A-Za-z][A-Za-z0-9_-]*\])`")
_FALLBACK_PREFIX_RE = re.compile(r"^\[([A-Za-z][A-Za-z0-9_-]*)\]\s+\S")


def _allowed_categories(naming_text):
    cats = []
    for tok in _TOKEN_RE.findall(naming_text):
        if tok not in _IGNORE_TOKENS and tok not in cats:
            cats.append(tok)
    return cats


def _has_valid_prefix(title, naming_text):
    if not title:
        return False
    cats = _allowed_categories(naming_text)
    if cats:
        return any(title.startswith(c + " ") and len(title) > len(c) + 1 for c in cats)
    m = _FALLBACK_PREFIX_RE.match(title)
    return bool(m and f"[{m.group(1)}]" not in _IGNORE_TOKENS)


def _title_from_transcript(transcript_path):
    if not transcript_path or not os.path.isfile(transcript_path):
        return ""
    custom, agent = "", ""
    try:
        with open(transcript_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"custom-title"' not in line and '"agent-name"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("type") == "custom-title" and obj.get("customTitle"):
                    custom = str(obj["customTitle"]).strip()
                elif obj.get("type") == "agent-name" and obj.get("agentName"):
                    agent = str(obj["agentName"]).strip()
    except OSError:
        return ""
    return custom or agent


def _read_session_state(session_id, transcript_path, naming_text):
    title, name_source = "", ""
    entrypoint = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").strip()
    if session_id:
        cfg_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
        sessions_dir = os.path.join(cfg_dir, "sessions")
        if os.path.isdir(sessions_dir):
            try:
                for entry in os.scandir(sessions_dir):
                    if not entry.is_file() or not entry.name.endswith(".json"):
                        continue
                    try:
                        with open(entry.path, encoding="utf-8", errors="replace") as f:
                            item = json.load(f)
                    except (OSError, ValueError):
                        continue
                    if isinstance(item, dict) and item.get("sessionId") == session_id:
                        title = str(item.get("name") or "").strip()
                        name_source = str(item.get("nameSource") or "").strip()
                        if item.get("entrypoint"):
                            entrypoint = str(item["entrypoint"]).strip()
                        break
            except OSError:
                pass
    if not _has_valid_prefix(title, naming_text):
        t_title = _title_from_transcript(transcript_path)
        if t_title and (_has_valid_prefix(t_title, naming_text) or not title):
            title = t_title
    return title, name_source, entrypoint


def _naming_context(naming_text, session_id, transcript_path):
    title, name_source, entrypoint = _read_session_state(session_id, transcript_path, naming_text)
    if _has_valid_prefix(title, naming_text):
        return ""
    lines = [naming_text.strip()]
    if title:
        if name_source == "user":
            note = " (user-set without a [Category] prefix; calling set_session_title will ask the user to approve — if declined, do not retry)"
        else:
            note = " (missing [Category] prefix)"
        lines.append(f'Current session title: "{title}"{note}.')
    else:
        lines.append("Current session title: (none yet; missing [Category] prefix).")
    if entrypoint == "claude-desktop":
        lines.append('Session entrypoint: claude-desktop (load mcp__ccd_session_mgmt__set_session_title via ToolSearch and call it with session_id="self").')
    elif entrypoint:
        lines.append(f"Session entrypoint: {entrypoint} (if ccd_session_mgmt is unavailable, suggest `/rename [Category] object: action` in one line).")
    return "\n".join(lines)


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        if not isinstance(data, dict):
            return
        prompt = str(data.get("prompt", "")).strip()
        if not prompt:
            return
        slash_cmd = prompt.split()[0].lower() if prompt.startswith("/") else ""
        parts = []
        if not slash_cmd and os.path.isfile(TABLE):
            with open(TABLE, encoding="utf-8") as f:
                table = f.read().strip()
            if table:
                parts.append(table)
        if os.path.isfile(NAMING) and slash_cmd not in _SKIP_NAMING_SLASH:
            with open(NAMING, encoding="utf-8") as f:
                naming_text = f.read().strip()
            if naming_text:
                ctx = _naming_context(
                    naming_text,
                    str(data.get("session_id") or "").strip(),
                    str(data.get("transcript_path") or "").strip(),
                )
                if ctx:
                    parts.append(ctx)
        if not parts:
            return
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "\n\n".join(parts) + "\n"}}))
    except Exception:  # noqa: BLE001 - a hook must never break the session
        return


if __name__ == "__main__":
    main()
