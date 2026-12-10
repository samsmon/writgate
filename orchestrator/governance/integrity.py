"""Keyed integrity checks for files a host session could edit between runs.

The scope check and the state guard confine workers while they run. A host session (the
agent a person talks to) runs as the same user, outside those windows, and can write
`.agentic` directly. Three checks make such edits visible, keyed with a secret kept
outside the workspace:

- Plan seal: `submit_plan` stores an HMAC of the plan next to it (`<workflow>.seal`).
  A plan read for running, approving or resolving dependencies must match its seal.
- Audit chain: every audit line carries `prev` (the MAC of the line before) and `mac`
  (an HMAC over `prev` and the line). Editing, removing, reordering or forging a line
  breaks the chain. Lines written before the chain existed form an unsigned prefix that
  is ignored as evidence.
- Audit anchor: each run summary stores the number of signed audit entries and the
  last MAC, with a MAC of its own. Cutting entries off the end of the log (or deleting
  it) leaves fewer entries than an anchor records, which the chain alone cannot show.
- Attested status: a task counts as `approved` or `verified` for its dependents only
  when the signed chain holds the matching `approval_granted` or `task_verified` event.

The key file is created once in the user's configuration folder. This is not a hard
boundary: a process that can read the key can recompute every MAC. The kit's guard hook
refuses agent reads of the key file and agent writes to `.agentic`; that is the boundary
for host sessions, and it can be bypassed by indirection (see threat-model.md).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Iterable

# Tests set this to a temporary file; None means default_key_path().
KEY_FILE: Path | None = None
KEY_BYTES = 32
SEAL_SUFFIX = ".seal"

# Status -> audit event that must back it before the status unlocks dependents.
ATTESTING_EVENT = {"approved": "approval_granted", "verified": "task_verified"}


class IntegrityError(ValueError):
    """A sealed or chained file does not match its MAC, or the key is missing.

    `line` is the 1-based audit log line where the chain first breaks, when known.
    """

    def __init__(self, message: str, line: int | None = None) -> None:
        super().__init__(message)
        self.line = line


def default_key_path() -> Path:
    """`%APPDATA%\\writgate\\seal.key` on Windows, else `$XDG_CONFIG_HOME` or `~/.config`."""
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"])
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "writgate" / "seal.key"


def key_path() -> Path:
    return KEY_FILE if KEY_FILE is not None else default_key_path()


def load_key(create: bool = True) -> bytes:
    """Read the key, creating it (owner read/write only) on first use when `create`."""
    path = key_path()
    if path.is_file():
        data = path.read_bytes()
        if len(data) != KEY_BYTES:
            raise IntegrityError(f"Seal key {path} has {len(data)} bytes, expected {KEY_BYTES}")
        return data
    if not create:
        raise IntegrityError(f"Seal key {path} is missing; sealed files cannot be checked")
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(KEY_BYTES)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:  # created by a concurrent process
        return load_key(create=False)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _mac(key: bytes, label: str, payload: bytes) -> str:
    return hmac.new(key, label.encode("utf-8") + b"\x00" + payload, hashlib.sha256).hexdigest()


# ---- plan seal -------------------------------------------------------------------------

def seal_path(plans_dir: Path, workflow_id: str) -> Path:
    return Path(plans_dir) / f"{workflow_id}{SEAL_SUFFIX}"


def seal_plan(plans_dir: Path, workflow_id: str, plan: dict[str, Any]) -> None:
    mac = _mac(load_key(), f"plan:{workflow_id}", canonical(plan))
    seal_path(plans_dir, workflow_id).write_text(json.dumps({"v": 1, "mac": mac}), encoding="utf-8")


def verify_plan(plans_dir: Path, workflow_id: str, plan: dict[str, Any] | None) -> None:
    """Raise IntegrityError unless `plan` matches the stored seal for `workflow_id`."""
    if plan is None:
        raise IntegrityError(f"No stored plan for workflow '{workflow_id}'")
    sp = seal_path(plans_dir, workflow_id)
    try:
        stored = json.loads(sp.read_text(encoding="utf-8")).get("mac", "")
    except (OSError, ValueError, AttributeError):
        raise IntegrityError(
            f"Plan of workflow '{workflow_id}' has no valid seal; resubmit the plan"
        ) from None
    want = _mac(load_key(create=False), f"plan:{workflow_id}", canonical(plan))
    if not isinstance(stored, str) or not hmac.compare_digest(stored, want):
        raise IntegrityError(
            f"Plan of workflow '{workflow_id}' was changed after submission; resubmit the plan"
        )


# ---- audit chain -----------------------------------------------------------------------

def chain_entry(entry: dict[str, Any], prev: str) -> dict[str, Any]:
    """Return `entry` with `prev` and `mac` added."""
    body = {k: v for k, v in entry.items() if k not in ("prev", "mac")}
    body["prev"] = prev
    body["mac"] = _mac(load_key(), "audit", canonical(body))
    return body


def last_mac(events_file: Path) -> str:
    """MAC of the last line, or "" for an empty or unsigned log."""
    path = Path(events_file)
    if not path.is_file():
        return ""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        size = min(end, 65536)
        f.seek(end - size)
        tail = f.read().splitlines()
    for raw in reversed(tail):
        if raw.strip():
            try:
                return str(json.loads(raw).get("mac") or "")
            except ValueError:
                return ""
    return ""


def verified_events(events_file: Path, anchors: Iterable[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    """Signed audit entries in order. Raise IntegrityError if the chain is broken.

    Lines before the first signed line (written by an older orchestrator) are skipped.
    After it, every line must be signed and link to the one before. Each anchor (see
    `make_anchor`, `run_anchors`) must carry a valid MAC, and its entry must still be in
    the log with the recorded MAC.
    """
    path = Path(events_file)
    out: list[dict[str, Any]] = []
    prev: str | None = None
    key: bytes | None = None
    n = 0
    if path.is_file():
        with open(path, "r", encoding="utf-8") as f:
            for n, line in enumerate(f, start=1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    raise IntegrityError(f"Audit log line {n} is not JSON", line=n) from None
                mac = entry.get("mac") if isinstance(entry, dict) else None
                if mac is None and prev is None:
                    continue  # unsigned legacy prefix
                if key is None:
                    key = load_key(create=False)
                body = {k: v for k, v in entry.items() if k != "mac"}
                expected_prev = "" if prev is None else prev
                if body.get("prev") != expected_prev or not isinstance(mac, str) or not hmac.compare_digest(
                    mac, _mac(key, "audit", canonical(body))
                ):
                    raise IntegrityError(f"Audit log chain is broken at line {n}", line=n)
                prev = mac
                out.append(entry)
    for anchor in anchors:
        _check_anchor(anchor, out, n + 1)
    return out


def _anchor_body(run_id: str, count: int, mac: str) -> bytes:
    return canonical({"run_id": run_id, "count": count, "mac": mac})


def make_anchor(events_file: Path, run_id: str) -> dict[str, Any]:
    """Anchor for a run summary: signed entries so far, the last MAC, and a MAC over both."""
    count, mac = 0, ""
    path = Path(events_file)
    if path.is_file():
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("mac"), str):
                    count, mac = count + 1, entry["mac"]
    seal = _mac(load_key(), "anchor", _anchor_body(run_id, count, mac))
    return {"count": count, "mac": mac, "seal": seal}


def run_anchors(runs_dir: Path | None) -> list[dict[str, Any]]:
    """Anchors of the run summaries in `runs_dir` (`run-*.json`), each with its `run_id`.
    Summaries written before anchors existed have none and are skipped."""
    if runs_dir is None or not Path(runs_dir).is_dir():
        return []
    out = []
    for p in sorted(Path(runs_dir).glob("run-*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "audit_anchor" in data:
            out.append({"run_id": data.get("run_id") or p.stem, "anchor": data["audit_anchor"]})
    return out


def _check_anchor(item: dict[str, Any], signed: list[dict[str, Any]], next_line: int) -> None:
    run_id, anchor = item.get("run_id"), item.get("anchor")
    try:
        count, mac, seal = int(anchor["count"]), str(anchor["mac"]), str(anchor["seal"])
    except (KeyError, TypeError, ValueError):
        raise IntegrityError(f"Audit anchor of run '{run_id}' is malformed") from None
    want = _mac(load_key(create=False), "anchor", _anchor_body(str(run_id), count, mac))
    if not hmac.compare_digest(seal, want):
        raise IntegrityError(f"Audit anchor of run '{run_id}' does not match its MAC (edited or forged)")
    if count > len(signed):
        raise IntegrityError(
            f"Audit log was truncated: run '{run_id}' recorded {count} signed entries, "
            f"the log has {len(signed)}", line=next_line,
        )
    if count and signed[count - 1].get("mac") != mac:
        raise IntegrityError(f"Audit log entry {count} differs from the anchor of run '{run_id}'")


def chain_status(events_file: Path, runs_dir: Path | None = None) -> dict[str, Any]:
    """Verify the chain and anchors without raising: `ok`, and `error`/`line` on failure."""
    anchors = run_anchors(runs_dir)
    try:
        events = verified_events(events_file, anchors=anchors)
    except IntegrityError as exc:
        return {"ok": False, "error": str(exc), "line": exc.line, "anchors_checked": len(anchors)}
    return {"ok": True, "signed_entries": len(events), "anchors_checked": len(anchors)}


# ---- attested status -------------------------------------------------------------------

def load_trusted_plan(storage: Any, audit_logger: Any, workflow_id: str) -> dict[str, Any]:
    """Stored plan checked against its seal; a failure is audited and raised."""
    plan = storage.load_plan(workflow_id)
    try:
        verify_plan(storage.plans_dir, workflow_id, plan)
    except IntegrityError as exc:
        audit_logger.log_event("plan_seal_mismatch", workflow_id=workflow_id, details={"reason": str(exc)})
        raise
    return plan  # type: ignore[return-value]


def attested_workflow_tasks(task_manager: Any, audit_logger: Any, workflow_id: str) -> list[dict[str, Any]]:
    """Task records of a workflow with unbacked `approved`/`verified` statuses neutralised."""
    tasks = task_manager.list_tasks(workflow_id=workflow_id)
    anchors = run_anchors(getattr(audit_logger, "runs_dir", None))
    return attested_tasks(tasks, verified_events(audit_logger.events_file, anchors=anchors))


def attested_tasks(tasks: Iterable[dict[str, Any]], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copies of `tasks` where an `approved` or `verified` status without its signed audit
    event is replaced by `unattested`, so it unlocks nothing.

    Only events since the task last started count, and only since its workflow was last
    submitted: a resubmission or a new run starts the task over, so an approval given to
    an earlier run does not carry over to a status written back later.
    """
    current: dict[str, set[str]] = {}  # task_id -> attesting events since its last start
    workflow_of: dict[str, str | None] = {}
    for e in events:
        name, tid, wf = e.get("event"), e.get("task_id"), e.get("workflow_id")
        if tid is None:
            if name == "submitted":
                for t_id, t_wf in workflow_of.items():
                    if t_wf == wf:
                        current[t_id] = set()
            continue
        workflow_of[tid] = wf
        if name == "started":
            current[tid] = set()
        elif name in ATTESTING_EVENT.values():
            current.setdefault(tid, set()).add(name)
    out = []
    for t in tasks:
        need = ATTESTING_EVENT.get(t.get("status", ""))
        if need and need not in current.get(t.get("task_id"), set()):
            t = {**t, "status": "unattested"}
        out.append(t)
    return out
