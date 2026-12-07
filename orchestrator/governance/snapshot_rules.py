"""Which workspace files the scope snapshot and the rollback backup leave out.

One rule set shared by ``ScopeChecker`` and ``WorkspaceQuarantine``. Everything is
hashed and compared except:

- inside the top-level ``.git`` folder: object storage, refs, logs, the index and
  files git rewrites during ordinary commands (``COMMIT_EDITMSG``, ``ORIG_HEAD``, lock
  files, ...). Hooks, config, ``HEAD``, ``info/`` and the config and hooks of
  submodules and worktrees stay watched. A ``.git`` folder below the root is watched
  in full, so a folder merely named ``.git`` cannot hide files.
- inside the top-level ``.agentic`` folder: the orchestrator's own ``state``, ``runs``,
  ``audit`` and ``locks`` folders, which it writes while a task runs.
- the ``CURRENT_OPS`` projection the orchestrator rewrites when a task starts.

Cache files (``__pycache__/*.pyc`` and the ``.pytest_cache`` layout) are watched but
are not violations: ``cache_file`` marks them so the caller removes them instead.
"""
from __future__ import annotations

import sys

# Ignore rules fold case only where the filesystem does; elsewhere ``.agentic/State`` is
# a different folder from ``.agentic/state`` and must not be ignored with it.
CASE_INSENSITIVE = sys.platform in ("win32", "darwin")

GIT_DIR = ".git"
AGENTIC_DIR = ".agentic"
AGENTIC_STATE_DIRS: frozenset[str] = frozenset({"state", "runs", "audit", "locks"})

# Folders inside a git dir that only hold objects, refs, logs or operation scratch.
GIT_BULK_DIRS: frozenset[str] = frozenset({
    "objects", "refs", "logs", "lfs", "rr-cache", "lost-found",
    "sequencer", "rebase-merge", "rebase-apply", "fsmonitor--daemon",
})
# Files git itself rewrites during commit, merge, fetch, gc and similar commands, in the
# exact case git writes them (compared case-folded only where the filesystem folds case).
GIT_TRANSIENT_FILES: frozenset[str] = frozenset({
    "index", "COMMIT_EDITMSG", "ORIG_HEAD", "FETCH_HEAD", "MERGE_HEAD", "MERGE_MSG",
    "MERGE_MODE", "MERGE_RR", "CHERRY_PICK_HEAD", "REVERT_HEAD", "AUTO_MERGE",
    "BISECT_LOG", "packed-refs", "gc.log", "gc.pid", "fsmonitor--daemon.ipc",
})
PROJECTION_FILES: frozenset[str] = frozenset({"docs/CURRENT_OPS.md", "docs/CURRENT_OPS-archive.md"})
PYTEST_CACHE_FILES: frozenset[str] = frozenset({"README.md", ".gitignore", "CACHEDIR.TAG"})


def _names(names: frozenset[str]) -> frozenset[str]:
    """A name set in the form ``_parts`` produces: folded where the filesystem folds case."""
    return frozenset(n.lower() for n in names) if CASE_INSENSITIVE else names


def _parts(rel_path: str, fold: bool | None = None) -> list[str]:
    """Path components, lower-cased when ``fold`` (default: when the filesystem folds case)."""
    p = rel_path.replace("\\", "/")
    if CASE_INSENSITIVE if fold is None else fold:
        p = p.lower()
    return [c for c in p.split("/") if c]


def _git_internal_ignored(sub: list[str]) -> bool:
    """``sub``: components below the top-level ``.git`` folder. Empty means ``.git`` itself."""
    if not sub:
        return False
    for part in sub[:-1]:
        if part == "hooks":
            return False
        if part in GIT_BULK_DIRS:
            return True
    name = sub[-1]
    return name in _names(GIT_TRANSIENT_FILES) or name.endswith(".lock") or name.startswith("sharedindex.")


def should_ignore(rel_path: str) -> bool:
    """True when a workspace-relative path is left out of the snapshot and the backup."""
    if rel_path.replace("\\", "/") in PROJECTION_FILES:
        return True
    parts = _parts(rel_path)
    if not parts:
        return False
    if parts[0] == AGENTIC_DIR:
        return len(parts) > 1 and parts[1] in AGENTIC_STATE_DIRS
    if parts[0] == GIT_DIR:
        return _git_internal_ignored(parts[1:])
    return False


def descend_dirs(rel_dir: str, dirnames: list[str]) -> list[str]:
    """Directories a workspace walk goes into: drops only folders whose whole content is ignored."""
    keep: list[str] = []
    for d in dirnames:
        rel = f"{rel_dir}/{d}" if rel_dir else d
        parts = _parts(rel)
        if parts[0] == AGENTIC_DIR and len(parts) == 2 and parts[1] in AGENTIC_STATE_DIRS:
            continue
        if parts[0] == GIT_DIR and len(parts) >= 2:
            sub = parts[1:]
            # A bulk folder is pruned unless it sits below a hooks folder.
            if sub[-1] in GIT_BULK_DIRS and _git_internal_ignored(sub + ["x"]):
                continue
        keep.append(d)
    return keep


def is_internal_protected(rel_path: str) -> bool:
    """Paths no task may change: anything in a ``.git`` folder at any depth (or a ``.git``
    pointer file) and anything left watched in the top-level ``.agentic`` folder."""
    parts = _parts(rel_path, fold=True)  # folding here only widens what is protected
    return bool(parts) and (GIT_DIR in parts or parts[0] == AGENTIC_DIR)


def cache_file(rel_path: str) -> bool:
    """A regenerable cache file: ``<...>/__pycache__/<name>.pyc`` or a file of pytest's cache layout.

    Such files are not scope violations, but the caller removes (or restores) them when
    they fall outside the allowed paths, so planted bytecode or cache data never stays.
    """
    parts = _parts(rel_path)
    if len(parts) >= 2 and parts[-2] == "__pycache__" and parts[-1].endswith(".pyc"):
        return True
    if ".pytest_cache" in parts:
        sub = parts[parts.index(".pytest_cache") + 1:]
        return (len(sub) == 1 and sub[0] in _names(PYTEST_CACHE_FILES)) or (len(sub) >= 2 and sub[0] == "v")
    return False
