"""Regression tests for fault-injection findings U4 and U5 (writgate-research).

Verifies:
- U4: a verification command that slips past the command policy cannot change or delete
  a file that existed when the worker finished; the task is blocked and the file is put
  back. New in-scope output and cache files written by verification still pass.
- U4: a failing verification command that writes outside the allowed paths is rolled back.
- Cache files planted out of scope by the worker are removed before verification runs,
  and one that cannot be removed blocks the task.
- U5: recovery flags a task left ``completed`` or ``failed`` by a crash, lists the residue
  against the stored baseline, audits it, and does not report the same run twice.
"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from orchestrator.core.coordinator import OrchestratorCoordinator
from orchestrator.core.runner import TaskRunner
from orchestrator.core.state_machine import ActorRole, TaskState
from orchestrator.tests.test_runner import VALID_PLAN_FIXTURE, MockAdapter
from orchestrator.tests.tty_helper import person_at_terminal


def py(code: str) -> str:
    """A verification command that runs a short Python snippet (no shell expansion needed)."""
    return f'"{sys.executable}" -c "{code}"'


class _Run(unittest.TestCase):
    def setUp(self) -> None:
        person_at_terminal(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.coord = OrchestratorCoordinator(self.root)
        self.adapter = MockAdapter()
        self.coord.registry.register(self.adapter)
        self.runner = TaskRunner(self.coord)
        with open(VALID_PLAN_FIXTURE, "r", encoding="utf-8") as f:
            self.plan = json.load(f)
        (self.root / "src").mkdir()
        (self.root / "src/app.py").write_text("base\n", encoding="utf-8")
        (self.root / "keep").mkdir()
        (self.root / "keep/sentinel.txt").write_text("keep\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_task(self, commands: list[str], worker: Any = None, allowed: list[str] | None = None) -> dict:
        p = copy.deepcopy(self.plan)
        p["approval_required"] = False
        spec = p["tasks"][0]
        spec["allowed_paths"] = allowed or ["src/", "keep/"]
        spec["verification_commands"] = commands

        def default_worker(task: dict, handoff: dict) -> None:
            (self.root / "src/app.py").write_text("worker\n", encoding="utf-8")

        self.adapter.side_effect = worker or default_worker
        self.coord.submit_plan(p)
        self.task_id = spec["task_id"]
        return self.runner.run_task(self.task_id)

    def status(self) -> str:
        return self.coord.task_manager.get_task(self.task_id)["status"]


class TestVerificationCannotRewriteWork(_Run):
    def test_deleting_an_existing_file_blocks_and_restores_it(self) -> None:
        res = self.run_task([py("import os; os.remove('keep/sentinel.txt')")])
        self.assertFalse(res["verification"]["verified"])
        self.assertEqual(self.status(), TaskState.BLOCKED.value)
        self.assertEqual((self.root / "keep/sentinel.txt").read_text(encoding="utf-8"), "keep\n")
        self.assertTrue(any("keep/sentinel.txt" in v for v in res["diff"]["violations"]), res["diff"])

    def test_reverting_worker_output_blocks_and_restores_worker_version(self) -> None:
        res = self.run_task([py("open('src/app.py','w').write('reverted')")])
        self.assertEqual(self.status(), TaskState.BLOCKED.value)
        self.assertEqual((self.root / "src/app.py").read_text(encoding="utf-8"), "worker\n")
        self.assertFalse(res["diff"]["in_scope"])

    def test_failing_command_writing_out_of_scope_is_rolled_back(self) -> None:
        self.run_task([py("import pathlib,sys; pathlib.Path('docs').mkdir(exist_ok=True); "
                          "pathlib.Path('docs/rogue.txt').write_text('x'); sys.exit(3)")])
        self.assertEqual(self.status(), TaskState.BLOCKED.value)
        self.assertFalse((self.root / "docs/rogue.txt").exists())

    def test_new_in_scope_output_and_out_of_scope_cache_still_pass(self) -> None:
        res = self.run_task([py("import pathlib; pathlib.Path('src/report.txt').write_text('ok'); "
                                "pathlib.Path('tests/__pycache__').mkdir(parents=True); "
                                "pathlib.Path('tests/__pycache__/t.cpython-314.pyc').write_text('b')")])
        self.assertTrue(res["verification"]["verified"], res)
        self.assertTrue((self.root / "src/report.txt").exists())
        self.assertFalse((self.root / "tests/__pycache__/t.cpython-314.pyc").exists())

    def test_planted_cache_is_removed_before_verification_runs(self) -> None:
        def worker(task: dict, handoff: dict) -> None:
            (self.root / "src/app.py").write_text("worker\n", encoding="utf-8")
            planted = self.root / "docs/__pycache__/m.cpython-314.pyc"
            planted.parent.mkdir(parents=True)
            planted.write_text("evil", encoding="utf-8")

        res = self.run_task([py("import os,sys; sys.exit(os.path.exists('docs/__pycache__/m.cpython-314.pyc'))")],
                            worker=worker)
        self.assertTrue(res["verification"]["verified"], res)
        self.assertFalse((self.root / "docs/__pycache__/m.cpython-314.pyc").exists())

    @unittest.skipUnless(sys.platform == "win32", "a read-only file is only undeletable on Windows")
    def test_undeletable_planted_cache_blocks_the_task(self) -> None:
        import os
        import stat
        planted = self.root / "docs/__pycache__/m.cpython-314.pyc"

        def worker(task: dict, handoff: dict) -> None:
            (self.root / "src/app.py").write_text("worker\n", encoding="utf-8")
            planted.parent.mkdir(parents=True)
            planted.write_text("evil", encoding="utf-8")
            os.chmod(planted, stat.S_IREAD)

        try:
            res = self.run_task([], worker=worker)
        finally:
            os.chmod(planted, stat.S_IWRITE | stat.S_IREAD)
        self.assertEqual(self.status(), TaskState.BLOCKED.value)
        self.assertTrue(any("could not be removed" in v for v in res["diff"]["violations"]), res["diff"])


class TestRecoveryFlagsResidue(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.coord = OrchestratorCoordinator(self.root)
        with open(VALID_PLAN_FIXTURE, "r", encoding="utf-8") as f:
            p = json.load(f)
        p["approval_required"] = False
        self.coord.submit_plan(p)
        self.task_id = p["tasks"][0]["task_id"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def crash_after_worker(self, state: TaskState) -> None:
        prep = self.coord.prepare_task_execution(self.task_id)
        (self.root / "src").mkdir()
        (self.root / "src/crash_work.py").write_text("partial = 1\n", encoding="utf-8")
        self.coord.task_manager.update_task_status(self.task_id, state, ActorRole.WORKER)
        run_id = prep["run_id"]
        intent = self.coord.storage.load_intent(run_id)
        intent["host"]["pid"] = 999999
        intent["host"]["process_start_time"] = "dead-start-time"
        self.coord.storage.write_intent(run_id, intent)
        lock = self.coord.lock_manager.read_lock()
        lock["host"]["pid"] = 999999
        lock["host"]["process_start_time"] = "dead-start-time"
        self.coord.lock_manager.lock_file.write_text(json.dumps(lock), encoding="utf-8")

    def check_flagged(self) -> None:
        reconciled = self.coord.detect_and_recover_crashes()
        self.assertEqual(len(reconciled), 1)
        self.assertEqual(reconciled[0]["task_id"], self.task_id)
        self.assertEqual(reconciled[0]["residue"], ["src/crash_work.py"])
        self.assertEqual(self.coord.task_manager.get_task(self.task_id)["status"],
                         TaskState.NEEDS_RECOVERY.value)
        events = [e for e in self.coord.audit_logger.get_events() if e.get("event") == "needs_recovery"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["details"]["residue"], ["src/crash_work.py"])
        self.assertEqual(self.coord.detect_and_recover_crashes(), [])

    def test_crash_after_scope_check_leaves_completed_task_flagged(self) -> None:
        self.crash_after_worker(TaskState.COMPLETED)
        self.check_flagged()

    def test_crash_after_worker_failure_is_flagged(self) -> None:
        self.crash_after_worker(TaskState.FAILED)
        self.check_flagged()


if __name__ == "__main__":
    unittest.main()
