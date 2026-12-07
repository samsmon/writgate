"""Workspace quarantine and automatic rollback for out-of-scope worker modifications.

Implements Phase 2 Defense-in-Depth Quarantine:
- Captures pre-execution byte snapshots of workspace files
- Detects out-of-scope or protected-path modifications post-execution
- Archives unauthorized changes into .agentic/runs/<run_id>/quarantine/ for forensic audit
- Automatically restores the working tree to its clean pre-run baseline state
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
from pathlib import Path
from typing import Any

from orchestrator.governance.protected_paths import (
    canonicalize_path,
    is_path_matching,
    is_protected_path,
    normalize_scope_path,
)
from orchestrator.governance.snapshot_rules import cache_file, descend_dirs, should_ignore

MAX_BACKUP_FILE_BYTES = 5 * 1024 * 1024  # 5 MB per file cap for in-memory backup


def stays_inside(root_dir: Path, rel_path: str) -> bool:
    """True when writing or removing ``rel_path`` stays under ``root_dir``: no folder on the
    way is a symlink or junction that leads elsewhere (a worker can swap one in)."""
    target = root_dir / rel_path
    lexical_parent = os.path.normcase(os.path.abspath(target.parent))
    try:
        real_parent = os.path.normcase(str(target.parent.resolve()))
        return real_parent == lexical_parent and not target.is_symlink()
    except (OSError, ValueError):
        return False


class WorkspaceQuarantine:
    """Manages pre-run file backups, forensic quarantine, and automatic out-of-scope rollback."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.runs_dir = self.root_dir / ".agentic" / "runs"

    def _should_ignore(self, rel_path: str) -> bool:
        return should_ignore(rel_path)

    def _inside_workspace(self, rel_path: str) -> bool:
        return stays_inside(self.root_dir, rel_path)

    def capture_backup(self) -> dict[str, bytes]:
        """Capture in-memory byte contents of workspace files prior to worker execution."""
        backups: dict[str, bytes] = {}
        for dirpath, dirnames, filenames in os.walk(self.root_dir):
            rel_dir = os.path.relpath(dirpath, self.root_dir).replace(os.sep, "/")
            dirnames[:] = [
                d for d in descend_dirs("" if rel_dir == "." else rel_dir, dirnames)
                if d != "node_modules"
            ]
            for fname in filenames:
                full_path = Path(dirpath) / fname
                try:
                    rel_path = canonicalize_path(full_path, self.root_dir)
                except ValueError:
                    continue
                if self._should_ignore(rel_path):
                    continue
                try:
                    stat = full_path.stat()
                    if stat.st_size <= MAX_BACKUP_FILE_BYTES:
                        backups[rel_path] = full_path.read_bytes()
                except OSError:
                    continue
        return backups

    def quarantine_and_rollback(
        self,
        run_id: str,
        diff: dict[str, list[str]],
        allowed_paths: list[str],
        protected_paths: list[str] | None,
        backup: dict[str, bytes],
    ) -> list[str]:
        """Quarantine unauthorized modifications and restore the workspace baseline.

        Returns list of relative file paths that were quarantined and rolled back.
        """
        norm_allowed = [normalize_scope_path(p) for p in allowed_paths]
        all_modified = diff.get("all_modified", [])
        added_set = set(diff.get("added_files", []))
        quarantined: list[str] = []
        # Paths whose baseline could not be put back. They stay in the working
        # tree as the worker left them, so a human has to resolve them.
        not_restored: dict[str, str] = {}

        quarantine_dir = self.runs_dir / run_id / "quarantine"
        files_dir = quarantine_dir / "files"

        for mod_path in all_modified:
            is_prot, _ = is_protected_path(mod_path, protected_paths)
            matched = any(is_path_matching(mod_path, ap) for ap in norm_allowed)
            if not is_prot and (matched or cache_file(mod_path)):
                continue  # cache files outside the scope go through discard_cache_files

            full_target = self.root_dir / mod_path
            quarantined.append(mod_path)
            if not self._inside_workspace(mod_path):
                not_restored[mod_path] = "path leads outside the workspace through a link"
                continue

            # 1. Save offending file content to quarantine forensics directory if it exists
            if full_target.is_file():
                try:
                    q_dest = files_dir / mod_path
                    q_dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(full_target, q_dest)
                except OSError:
                    pass

            # 2. Restore original content or remove unauthorized added file
            if mod_path in added_set and mod_path not in backup:
                try:
                    full_target.unlink(missing_ok=True)
                    # Clean up empty parent directories created by rogue worker
                    parent = full_target.parent
                    while parent != self.root_dir and parent.is_dir():
                        if not any(parent.iterdir()):
                            parent.rmdir()
                            parent = parent.parent
                        else:
                            break
                except OSError as exc:
                    not_restored[mod_path] = f"remove failed: {exc}"
            elif mod_path in backup:
                try:
                    full_target.parent.mkdir(parents=True, exist_ok=True)
                    full_target.write_bytes(backup[mod_path])
                except OSError as exc:
                    not_restored[mod_path] = f"restore failed: {exc}"
            else:
                # Existed before the run but was never backed up (over
                # MAX_BACKUP_FILE_BYTES or unreadable at snapshot time).
                not_restored[mod_path] = "no baseline backup"

        if quarantined:
            quarantine_dir.mkdir(parents=True, exist_ok=True)
            manifest = {
                "schema_version": "1.0",
                "run_id": run_id,
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "quarantined_files": sorted(quarantined),
                "not_restored": dict(sorted(not_restored.items())),
            }
            manifest_file = quarantine_dir / "manifest.json"
            manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        return sorted(quarantined)

    def restore_files(
        self, paths: list[str], backup: dict[str, bytes], *, remove_missing: bool = True,
    ) -> tuple[list[str], dict[str, str]]:
        """Write back the backed-up bytes of each path. A path not in the backup is removed
        when ``remove_missing`` is set, else reported (it may be a file over the backup cap).

        Returns (restored paths, {path: reason} for paths that could not be put back).
        """
        restored: list[str] = []
        failed: dict[str, str] = {}
        for rel in paths:
            target = self.root_dir / rel
            if not self._inside_workspace(rel):
                failed[rel] = "path leads outside the workspace through a link"
                continue
            try:
                if rel in backup:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(backup[rel])
                elif remove_missing:
                    target.unlink(missing_ok=True)
                else:
                    failed[rel] = "no baseline backup"
                    continue
                restored.append(rel)
            except OSError as exc:
                failed[rel] = f"restore failed: {exc}"
        return sorted(restored), failed

    def discard_cache_files(
        self, paths: list[str], backup: dict[str, bytes],
    ) -> tuple[list[str], dict[str, str]]:
        """Remove new cache files and put back changed ones (``snapshot_rules.cache_file``).

        A cache is rebuilt on demand, so this only costs a recompile, and bytecode or
        cache data planted outside the allowed paths is never left behind. Returns
        (handled paths, {path: reason} for files that could not be removed or put back);
        the caller treats the second as violations.
        """
        return self.restore_files([p for p in paths if cache_file(p)], backup)
