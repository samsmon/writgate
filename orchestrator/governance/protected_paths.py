"""Built-in non-overridable protected paths and path canonicalization.

Implements Threat Model Section 2.2 and 2.5:
- Unalterable list of built-in protected paths
- Windows path canonicalization and case-insensitivity
- Directory traversal rejection
- Overlap detection between allowed_paths and protected_paths
"""
from __future__ import annotations

import fnmatch
import os
import platform
from pathlib import Path

from orchestrator.governance.snapshot_rules import is_internal_protected

IS_WINDOWS = platform.system() == "Windows"

# Built-in non-overridable protected paths from Threat Model 2.2
BUILTIN_PROTECTED_PATHS: tuple[str, ...] = (
    ".git",
    ".agentic/config",
    ".agentic/approvals",
    ".agentic",
    ".claude",
    ".githooks",
    "RULES.md",
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    "kit",
)


def canonicalize_path(path: str | Path, root_dir: str | Path) -> str:
    """Canonicalize a path relative to root_dir.

    Uses forward slashes, strips redundant separators, rejects traversal outside root,
    and normalizes case on Windows.
    """
    root = Path(root_dir).resolve()
    target = Path(path)

    if target.is_absolute():
        resolved = target.resolve()
    else:
        resolved = (root / target).resolve()

    # Verify no traversal outside root_dir
    try:
        rel = resolved.relative_to(root)
    except ValueError as e:
        raise ValueError(
            f"Path traversal detected: '{path}' resolves outside root '{root_dir}'"
        ) from e

    rel_str = rel.as_posix()
    if rel_str == ".":
        rel_str = ""

    return rel_str


def is_path_matching(path_rel: str, pattern: str) -> bool:
    """Check if normalized relative path matches a pattern, glob, or directory prefix."""
    p = path_rel.replace("\\", "/").strip("/")
    pat = pattern.replace("\\", "/").strip("/")

    if IS_WINDOWS:
        p = p.lower()
        pat = pat.lower()

    if not pat or not p:
        return False

    if p == pat:
        return True
    if p.startswith(pat + "/"):
        return True

    # Standard fnmatch pattern matching (e.g. *.pem, *.key, *.env*, src/*.py)
    if fnmatch.fnmatchcase(p, pat):
        return True

    # If pattern has no slash (file-only pattern), match against the basename
    if "/" not in pat and fnmatch.fnmatchcase(p.split("/")[-1], pat):
        return True

    # Handle directory wildcards like docs/** or docs/*
    if pat.endswith("/**"):
        prefix = pat[:-3].rstrip("/")
        if p == prefix or p.startswith(prefix + "/"):
            return True
    elif pat.endswith("/*"):
        prefix = pat[:-2].rstrip("/")
        if p == prefix or p.startswith(prefix + "/"):
            return True

    return False


def normalize_scope_path(path: str) -> str:
    """Normalise a declared path: forward slashes, no leading './', no surrounding '/'.

    Unlike ``str.strip("./")`` this keeps a leading dot that belongs to a name, so
    ``.github/`` stays ``.github`` and ``.`` still means the root (empty string).
    """
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    while p.endswith("/."):
        p = p[:-2]
    p = p.strip("/")
    return "" if p == "." else p


def is_protected_path(
    path_rel: str,
    extra_protected: list[str] | None = None,
) -> tuple[bool, str]:
    """Check if a relative path matches any built-in or custom protected path.

    Returns (is_protected, matched_protected_path). A ``.git`` folder or pointer file at
    any depth, and anything the snapshot watches in ``.agentic``, is always protected.
    """
    all_protected = list(BUILTIN_PROTECTED_PATHS)
    if extra_protected:
        all_protected.extend(extra_protected)

    for protected in all_protected:
        if is_path_matching(path_rel, protected):
            return True, protected
    if is_internal_protected(path_rel):
        parts = path_rel.replace("\\", "/").lower().split("/")
        return True, (".git" if ".git" in parts else ".agentic")
    return False, ""


def check_path_overlap_with_protected(
    allowed_paths: list[str],
    extra_protected: list[str] | None = None,
) -> list[str]:
    """Return any allowed_path that conflicts with or covers a protected path."""
    conflicts: list[str] = []
    all_protected = list(BUILTIN_PROTECTED_PATHS)
    if extra_protected:
        all_protected.extend(extra_protected)

    for allowed in allowed_paths:
        norm_allowed = normalize_scope_path(allowed)
        if not norm_allowed or norm_allowed == "/":
            conflicts.append(f"Root path '/' is forbidden in allowed_paths")
            continue

        for protected in all_protected:
            # Overlap in either direction: allowed is within protected, or allowed encloses protected
            if is_path_matching(norm_allowed, protected) or is_path_matching(
                protected, norm_allowed
            ):
                conflicts.append(
                    f"allowed_path '{allowed}' overlaps protected path '{protected}'"
                )
    return conflicts


def are_paths_disjoint(paths_a: list[str], paths_b: list[str]) -> bool:
    """Return True if two allowed_paths lists have no overlapping files or directories."""
    if not paths_a or not paths_b:
        return False
    for a in paths_a:
        norm_a = normalize_scope_path(a)
        for b in paths_b:
            norm_b = normalize_scope_path(b)
            if is_path_matching(norm_a, norm_b) or is_path_matching(norm_b, norm_a):
                return False
    return True

