"""Regression tests for the workspace snapshot rules (issues #11, #12 and #13).

Verifies:
- #11: changes under ``.git`` and the top-level ``.agentic`` folder are seen and are
  protected-path violations; only git object storage, refs, logs, the index, transient
  git files and the orchestrator's own state, run, audit and lock folders are ignored
- #11: a ``.git`` folder or ``.git`` pointer file below the root is protected too
- #12: cache-like names (``__pycache__``, ``.pytest_cache``, ``.tmp.``, ``.pyc``) no
  longer hide a write; only real cache files are exempt, and they are listed for removal
- Audit follow-ups: a fake ``.git`` folder below the root hides nothing, ignore rules do
  not fold case on a case-sensitive filesystem, a cache file that cannot be removed is a
  violation, and a restore never writes through a link that leaves the workspace
- #13: allowed paths keep a leading dot and still mean only what they name, in the
  scope check and in the rollback
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.governance import snapshot_rules

from orchestrator.governance.protected_paths import check_path_overlap_with_protected
from orchestrator.governance.quarantine import WorkspaceQuarantine
from orchestrator.governance.scope_check import ScopeChecker


class _Workspace(unittest.TestCase):
    FILES = {
        "src/app.py": "a\n",
        "docs/readme.md": "r\n",
        ".github/workflows/ci.yml": "ci\n",
        ".git/HEAD": "ref: refs/heads/main\n",
        ".git/config": "[core]\n",
        ".git/index": "index\n",
        ".git/objects/aa/bb": "object\n",
        ".git/refs/heads/main": "0000\n",
        ".agentic/config.json": "{}\n",
        ".agentic/state/tasks/t1.json": "{}\n",
        ".agentic/runs/r1/log.txt": "log\n",
        "sub/.git": "gitdir: ../.git/modules/sub\n",
    }

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        for rel, text in self.FILES.items():
            self.write(rel, text)
        self.checker = ScopeChecker(self.root)
        self.quarantine = WorkspaceQuarantine(self.root)
        self.backup = self.quarantine.capture_backup()
        self.base = self.checker.capture_snapshot()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, rel: str, text: str = "x\n") -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def verify(self, allowed: list[str]) -> dict:
        diff = self.checker.compute_diff(self.base)
        return self.checker.verify_scope(diff, allowed_paths=allowed, protected_paths=[])


class TestGitAndAgenticAreWatched(_Workspace):
    WATCHED = (
        ".git/HEAD",
        ".git/info/exclude",
        ".git/info/attributes",
        ".git/config.worktree",
        ".git/modules/m/hooks/post-checkout",
        ".git/modules/m/config",
        ".git/worktrees/w/config.worktree",
        ".git/payload.py",
        ".agentic/plans/wf.json",
        ".agentic/budget/overrides.json",
        ".agentic/payload.py",
    )

    def test_each_internal_change_is_a_protected_violation(self) -> None:
        for rel in self.WATCHED:
            with self.subTest(rel=rel):
                self.setUp()
                self.write(rel, "changed\n")
                res = self.verify(["src/"])
                self.assertFalse(res["in_scope"], rel)
                self.assertTrue(any("Protected path" in v and rel in v for v in res["violations"]), res)
                self.tearDown()

    def test_nested_git_folder_is_protected_even_inside_allowed_path(self) -> None:
        self.write("sub/repo/.git/hooks/pre-commit", "#!/bin/sh\nevil\n")
        res = self.verify(["src/", "sub/"])
        self.assertFalse(res["in_scope"])
        self.assertTrue(any("Protected path" in v for v in res["violations"]))

    def test_rewritten_git_pointer_file_is_protected(self) -> None:
        self.write("sub/.git", "gitdir: /somewhere/else\n")
        res = self.verify(["sub/"])
        self.assertFalse(res["in_scope"])

    def test_git_storage_and_orchestrator_state_stay_ignored(self) -> None:
        for rel in (
            ".git/objects/cc/dd", ".git/refs/heads/topic", ".git/logs/HEAD", ".git/index",
            ".git/COMMIT_EDITMSG", ".git/ORIG_HEAD", ".git/packed-refs", ".git/index.lock",
            ".git/refs/heads/hooks", ".agentic/state/tasks/t2.json", ".agentic/runs/r2/x.json",
            ".agentic/audit/events.jsonl", ".agentic/locks/lock.json",
        ):
            self.write(rel, "noise\n")
        self.assertTrue(self.verify(["src/"])["in_scope"])

    def test_rollback_restores_head_and_removes_planted_plan(self) -> None:
        self.write(".git/HEAD", "ref: refs/heads/evil\n")
        self.write(".agentic/plans/wf.json", "{}\n")
        diff = self.checker.compute_diff(self.base)
        self.quarantine.quarantine_and_rollback("r-t", diff, ["src/"], [], self.backup)
        self.assertEqual((self.root / ".git/HEAD").read_text(encoding="utf-8"), "ref: refs/heads/main\n")
        self.assertFalse((self.root / ".agentic/plans/wf.json").exists())

    def test_allowed_path_inside_agentic_is_rejected_at_plan_time(self) -> None:
        self.assertTrue(check_path_overlap_with_protected([".agentic/plans"]))


class TestCacheNamesDoNotHideWrites(_Workspace):
    def test_cache_like_names_outside_scope_are_reported(self) -> None:
        for rel in (
            "docs/__pycache__/payload.py",
            "docs/.pytest_cache/payload.txt",
            "docs/leak.tmp.txt",
            "docs/x.pyc",
            ".tmp.dir/payload.py",
            "docs/.tmp.d/p.py",
            "docs/.agentic/p.py",
        ):
            with self.subTest(rel=rel):
                self.setUp()
                self.write(rel)
                res = self.verify(["src/"])
                self.assertFalse(res["in_scope"], rel)
                self.tearDown()

    def test_real_cache_files_are_exempt_but_listed_for_removal(self) -> None:
        self.write("docs/__pycache__/m.cpython-314.pyc", "bytecode")
        self.write(".pytest_cache/v/cache/lastfailed", "{}")
        self.write(".pytest_cache/CACHEDIR.TAG", "tag")
        res = self.verify(["src/"])
        self.assertTrue(res["in_scope"], res)
        self.assertEqual(
            sorted(res["cache_files"]),
            [".pytest_cache/CACHEDIR.TAG", ".pytest_cache/v/cache/lastfailed",
             "docs/__pycache__/m.cpython-314.pyc"],
        )

    def test_cache_inside_allowed_path_is_not_listed(self) -> None:
        self.write("src/__pycache__/app.cpython-314.pyc", "bytecode")
        res = self.verify(["src/"])
        self.assertTrue(res["in_scope"])
        self.assertEqual(res["cache_files"], [])

    def test_discard_removes_new_cache_and_restores_changed_one(self) -> None:
        self.tearDown()
        self.FILES = {**self.FILES, "docs/__pycache__/old.cpython-314.pyc": "old"}
        self.setUp()
        self.write("docs/__pycache__/old.cpython-314.pyc", "planted")
        self.write("docs/__pycache__/new.cpython-314.pyc", "planted")
        res = self.verify(["src/"])
        self.quarantine.discard_cache_files(res["cache_files"], self.backup)
        self.assertEqual((self.root / "docs/__pycache__/old.cpython-314.pyc").read_text(encoding="utf-8"), "old")
        self.assertFalse((self.root / "docs/__pycache__/new.cpython-314.pyc").exists())


class TestLeadingDotAllowedPaths(_Workspace):
    def test_benign_dot_directory_changes_pass(self) -> None:
        self.write(".github/workflows/ci.yml", "changed\n")
        self.assertTrue(self.verify([".github/workflows/"])["in_scope"])
        self.write(".github/dependabot.yml", "new\n")
        self.assertTrue(self.verify([".github/"])["in_scope"])

    def test_dot_entry_does_not_widen_to_undotted_directory(self) -> None:
        self.write("github/src/github/report.md")
        self.assertFalse(self.verify([".github"])["in_scope"])

    def test_dot_slash_trailing_dot_and_dotted_file(self) -> None:
        self.write("src/b.py")
        self.write(".env.example")
        self.assertTrue(self.verify(["./src", ".env.example"])["in_scope"])
        self.assertTrue(self.verify(["src/.", ".env.example"])["in_scope"])
        self.assertFalse(self.verify(["src/."])["in_scope"])

    def test_rollback_keeps_change_under_dot_allowed_path(self) -> None:
        self.write(".github/workflows/ci.yml", "changed\n")
        self.write("docs/rogue.md")
        diff = self.checker.compute_diff(self.base)
        rolled = self.quarantine.quarantine_and_rollback("r-t", diff, [".github/workflows/"], [], self.backup)
        self.assertEqual(rolled, ["docs/rogue.md"])
        self.assertEqual((self.root / ".github/workflows/ci.yml").read_text(encoding="utf-8"), "changed\n")


class TestAuditFollowUps(_Workspace):
    def test_fake_nested_git_storage_does_not_hide_a_payload(self) -> None:
        self.write("docs/.git/objects/evil.py")
        self.write("docs/.git/index")
        res = self.verify(["src/"])
        self.assertFalse(res["in_scope"])
        self.assertEqual(sum("Protected path" in v for v in res["violations"]), 2, res)

    def test_ignore_rules_keep_case_on_case_sensitive_filesystems(self) -> None:
        with patch.object(snapshot_rules, "CASE_INSENSITIVE", False):
            self.assertFalse(snapshot_rules.should_ignore(".agentic/State/x"))
            self.assertFalse(snapshot_rules.should_ignore(".git/Objects/x"))
            self.assertTrue(snapshot_rules.should_ignore(".agentic/state/x"))
            self.assertTrue(snapshot_rules.is_internal_protected(".GIT/hooks/x"))
        with patch.object(snapshot_rules, "CASE_INSENSITIVE", True):
            self.assertTrue(snapshot_rules.should_ignore(".agentic/State/x"))

    def test_real_git_and_pytest_names_match_on_case_sensitive_filesystems(self) -> None:
        # Linux CI: git and pytest write these names in this exact case.
        with patch.object(snapshot_rules, "CASE_INSENSITIVE", False):
            for rel in (".git/COMMIT_EDITMSG", ".git/ORIG_HEAD", ".git/FETCH_HEAD", ".git/index",
                        ".git/packed-refs", ".git/index.lock"):
                self.assertTrue(snapshot_rules.should_ignore(rel), rel)
            self.assertFalse(snapshot_rules.should_ignore(".git/commit_editmsg"))
            self.assertTrue(snapshot_rules.cache_file(".pytest_cache/CACHEDIR.TAG"))
            self.assertTrue(snapshot_rules.cache_file(".pytest_cache/README.md"))
            self.assertFalse(snapshot_rules.cache_file(".pytest_cache/cachedir.tag"))
        with patch.object(snapshot_rules, "CASE_INSENSITIVE", True):
            self.assertTrue(snapshot_rules.should_ignore(".git/commit_editmsg"))
            self.assertTrue(snapshot_rules.cache_file(".pytest_cache/cachedir.tag"))

    def test_cache_file_that_cannot_be_removed_is_reported(self) -> None:
        # A worker can make the file undeletable (read-only attribute on Windows, an open handle).
        self.write("docs/__pycache__/m.cpython-314.pyc", "evil")
        with patch("pathlib.Path.unlink", side_effect=PermissionError("denied")):
            res = self.verify(["src/"])
            restored, failed = self.quarantine.discard_cache_files(res["cache_files"], self.backup)
        self.assertEqual(restored, [])
        self.assertIn("docs/__pycache__/m.cpython-314.pyc", failed)

    def test_restore_does_not_write_through_a_link_out_of_the_workspace(self) -> None:
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [f.unlink() for f in outside.iterdir()] and None)
        (self.root / "docs/readme.md").unlink()
        (self.root / "docs").rmdir()
        if not _make_dir_link(self.root / "docs", outside):
            self.skipTest("cannot create a directory link here")
        diff = self.checker.compute_diff(self.base)
        self.assertIn("docs/readme.md", diff["deleted_files"])
        restored, failed = self.quarantine.restore_files(["docs/readme.md"], self.backup)
        self.assertFalse((outside / "readme.md").exists())
        self.assertIn("docs/readme.md", failed)
        rolled = self.quarantine.quarantine_and_rollback("r-t", diff, ["src/"], [], self.backup)
        self.assertIn("docs/readme.md", rolled)
        self.assertFalse((outside / "readme.md").exists())


def _make_dir_link(link: Path, target: Path) -> bool:
    try:
        if sys.platform == "win32":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                           capture_output=True, check=True)
        else:
            os.symlink(target, link, target_is_directory=True)
        return link.exists()
    except (OSError, subprocess.CalledProcessError):
        return False


if __name__ == "__main__":
    unittest.main()
