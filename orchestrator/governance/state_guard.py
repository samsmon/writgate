"""Guard for the orchestrator's own state while untrusted code runs.

The scope snapshot leaves ``.agentic/state``, ``locks``, ``runs`` and ``audit`` out,
because the orchestrator writes them during a run. It writes none of them while the
worker adapter runs or while verification commands run, so any change in that window
came from untrusted code: a widened scope or a dropped approval flag in another task's
record, a status set to ``approved``, an edited intent or baseline, a forged or cut
audit log. ``capture`` takes the bytes before the window; ``restore_changes`` compares
after it, puts every changed file back and returns the paths, which become violations.

Guarded: every file under ``.agentic/state`` and ``.agentic/locks``, the files directly
in ``.agentic/runs`` (intents, results, run summaries, ``metrics.jsonl`` which the budget
reads, and the current run's baseline; earlier baselines are skipped for size), and the
audit log. Per-run folders under ``runs/`` (logs, quarantine copies) are not guarded.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from orchestrator.governance.quarantine import stays_inside

GUARDED_DIRS: tuple[str, ...] = (".agentic/state", ".agentic/locks")
# Folders a worker could swap for a symlink or junction to redirect orchestrator state;
# checked top-down, so ``.agentic`` comes first.
LINK_CHECKED_DIRS: tuple[str, ...] = (
    ".agentic", ".agentic/state", ".agentic/locks", ".agentic/runs", ".agentic/audit",
)


def _is_redirected(path: Path) -> bool:
    """A symlink or junction (or any folder that resolves somewhere else)."""
    try:
        return path.is_symlink() or os.path.normcase(str(path.resolve())) != os.path.normcase(os.path.abspath(path))
    except OSError:
        return True


class StateGuard:
    """Captures and restores orchestrator state files around an untrusted window."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = Path(root_dir).resolve()

    def _single_files(self, run_id: str) -> list[str]:
        rels = [f".agentic/runs/intent-{run_id}.json", f".agentic/runs/baseline-{run_id}.json",
                ".agentic/audit/events.jsonl"]
        runs = self.root_dir / ".agentic" / "runs"
        try:
            entries = [e for e in os.scandir(runs) if e.is_file(follow_symlinks=False)]
        except OSError:
            entries = []
        for e in entries:
            if e.name.startswith("baseline-") and e.name != f"baseline-{run_id}.json":
                continue
            rels.append(f".agentic/runs/{e.name}")
        return sorted(set(rels))

    def capture(self, run_id: str) -> dict[str, bytes | None]:
        """Bytes of every guarded file (``None`` for a single file that does not exist).
        A file that appears or disappears between captures shows up as changed."""
        files: dict[str, bytes | None] = {}
        for rel_dir in GUARDED_DIRS:
            base = self.root_dir / rel_dir
            for dirpath, _dirnames, filenames in os.walk(base):
                for name in filenames:
                    full = Path(dirpath) / name
                    rel = full.relative_to(self.root_dir).as_posix()
                    try:
                        files[rel] = full.read_bytes()
                    except OSError:
                        files[rel] = None
        for rel in self._single_files(run_id):
            full = self.root_dir / rel
            try:
                files[rel] = full.read_bytes() if full.is_file() else None
            except OSError:
                files[rel] = None
        return files

    def restore_changes(
        self, before: dict[str, bytes | None], run_id: str,
    ) -> tuple[list[str], dict[str, str]]:
        """Put back every guarded file that changed since ``before``.

        Returns (changed paths, {path: reason} for those that could not be put back).
        """
        failed: dict[str, str] = {}
        redirected = self._remove_redirects(failed)
        after = self.capture(run_id)
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        for rel in changed:
            if not stays_inside(self.root_dir, rel):
                failed[rel] = "path leads outside the workspace through a link"
                continue
            target = self.root_dir / rel
            try:
                content = before.get(rel)
                if content is None:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
            except OSError as exc:
                failed[rel] = f"restore failed: {exc}"
        return sorted(set(redirected) | set(changed)), failed

    def _remove_redirects(self, failed: dict[str, str]) -> list[str]:
        """Remove a link swapped in for an orchestrator folder (the link only, never its
        target) and put an empty real folder back; the files are restored afterwards."""
        removed: list[str] = []
        for rel in LINK_CHECKED_DIRS:
            path = self.root_dir / rel
            if not (path.exists() or path.is_symlink()) or not _is_redirected(path):
                continue
            try:
                if path.is_symlink() and (os.name != "nt" or not path.is_dir()):
                    path.unlink()  # POSIX symlink, or a file or dangling symlink on Windows
                else:
                    # Junction or Windows directory symlink: rmdir removes the link only.
                    # A real non-empty folder (should one be misjudged) makes rmdir fail.
                    os.rmdir(path)
                path.mkdir(parents=True, exist_ok=True)
                failed_note = None
            except OSError as exc:
                failed_note = f"link could not be removed: {exc}"
            removed.append(rel)
            if failed_note:
                failed[rel] = failed_note
        return removed


def block_on_state_changes(
    scope_res: dict[str, Any], changed: list[str], failed: dict[str, str], actor: str,
) -> None:
    """Turn changes to orchestrator state into scope violations (the task is then blocked)."""
    if not changed:
        return
    scope_res["in_scope"] = False
    scope_res["violations"] = list(scope_res.get("violations", [])) + [
        f"{actor} modified orchestrator state: '{p}' "
        + (f"(could not be put back: {failed[p]})" if p in failed
           else "(link removed)" if p in LINK_CHECKED_DIRS else "(put back)")
        for p in changed
    ]
