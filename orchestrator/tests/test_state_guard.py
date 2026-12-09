"""Regression tests: a worker or verification command cannot rewrite orchestrator state.

Verifies:
- Option 1 (state guard): changes to ``.agentic/state``, ``.agentic/locks``, the run's
  intent and baseline, or the audit log made while the worker or the verification
  commands run are put back, and the task is blocked with a violation per path
- Option 2 (plan check): a task record that differs from the stored plan in anything but
  its status (for example a widened scope or an added ``approval_required: false``) is
  refused at run time and at approval time, and the refusal is audited
- A benign run is not affected
"""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from orchestrator.core.coordinator import OrchestratorCoordinator
from orchestrator.core.runner import TaskRunner
from orchestrator.core.state_machine import TaskState
from orchestrator.governance import integrity
from orchestrator.tests.test_runner import VALID_PLAN_FIXTURE, MockAdapter
from orchestrator.tests.tty_helper import person_at_terminal

T1, T2 = "task-001-schemas", "task-002"


class _TwoTasks(unittest.TestCase):
    def setUp(self) -> None:
        person_at_terminal(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.coord = OrchestratorCoordinator(self.root)
        self.adapter = MockAdapter()
        self.coord.registry.register(self.adapter)
        self.runner = TaskRunner(self.coord)
        with open(VALID_PLAN_FIXTURE, "r", encoding="utf-8") as f:
            plan = json.load(f)
        t1 = plan["tasks"][0]
        t1.update(allowed_paths=["src/"], verification_commands=[])
        t2 = copy.deepcopy(t1)
        t2.update(task_id=T2, depends_on=[T1])
        plan["tasks"].append(t2)
        self.coord.submit_plan(plan)
        self.state = self.root / ".agentic" / "state" / "tasks"
        self.t2_before = self.record(T2)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def record(self, task_id: str) -> dict[str, Any]:
        return json.loads((self.state / f"{task_id}.json").read_text(encoding="utf-8"))

    def edit_record(self, task_id: str, **fields: Any) -> None:
        rec = self.record(task_id)
        rec.update(fields)
        (self.state / f"{task_id}.json").write_text(json.dumps(rec), encoding="utf-8")

    def run_t1(self, tamper: Any = None, commands: list[str] | None = None) -> dict:
        def worker(task: dict, handoff: dict) -> None:
            (self.root / "src").mkdir(exist_ok=True)
            (self.root / "src/a.py").write_text("ok\n", encoding="utf-8")
            if tamper:
                tamper()
        self.adapter.side_effect = worker
        if commands is not None:
            self.edit_plan_and_record(T1, verification_commands=commands)
        return self.runner.run_task(T1)

    def edit_plan_and_record(self, task_id: str, **fields: Any) -> None:
        """Test setup that changes a task legitimately: plan and record together."""
        plan_file = self.root / ".agentic" / "plans" / "wf-arch-bootstrap.json"
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        next(t for t in plan["tasks"] if t["task_id"] == task_id).update(fields)
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        integrity.seal_plan(plan_file.parent, "wf-arch-bootstrap", plan)
        self.edit_record(task_id, **fields)

    def violations(self, res: dict) -> list[str]:
        return res["diff"]["violations"]


class TestStateGuard(_TwoTasks):
    def test_worker_widening_a_later_task_is_blocked_and_undone(self) -> None:
        res = self.run_t1(lambda: self.edit_record(T2, allowed_paths=["src/", "docs/"], approval_required=False))
        self.assertEqual(self.record(T1)["status"], TaskState.BLOCKED.value)
        self.assertTrue(any("orchestrator state" in v and "task-002.json" in v for v in self.violations(res)), res["diff"])
        self.assertEqual(self.record(T2), self.t2_before)

    def test_worker_changing_another_status_is_undone(self) -> None:
        res = self.run_t1(lambda: self.edit_record(T2, status="approved"))
        self.assertFalse(res["verification"]["verified"])
        self.assertEqual(self.record(T2)["status"], TaskState.PENDING.value)

    def test_worker_appending_to_or_cutting_the_audit_log_is_undone(self) -> None:
        events = self.root / ".agentic" / "audit" / "events.jsonl"

        def append() -> None:
            with open(events, "a", encoding="utf-8") as f:
                f.write(json.dumps({"event": "approval_granted", "task_id": T1}) + "\n")
        self.run_t1(append)
        self.assertNotIn('"approval_granted", "task_id": "task-001-schemas"}', events.read_text(encoding="utf-8"))
        self.assertEqual(self.record(T1)["status"], TaskState.BLOCKED.value)

    def test_worker_truncating_the_audit_log_is_undone(self) -> None:
        events = self.root / ".agentic" / "audit" / "events.jsonl"
        res = self.run_t1(lambda: events.write_text("", encoding="utf-8"))
        self.assertIn('"submitted"', events.read_text(encoding="utf-8"))
        self.assertTrue(any("events.jsonl" in v for v in self.violations(res)), res["diff"])

    def test_worker_editing_its_intent_is_undone(self) -> None:
        runs = self.root / ".agentic" / "runs"

        def edit_intent() -> None:
            intent = next(runs.glob("intent-*.json"))
            intent.write_text("{}", encoding="utf-8")
        res = self.run_t1(edit_intent)
        intent = json.loads(next(runs.glob("intent-*.json")).read_text(encoding="utf-8"))
        self.assertEqual(intent.get("active_task_id"), T1)
        self.assertFalse(res["verification"]["verified"])

    def test_verification_command_editing_a_record_is_blocked_and_undone(self) -> None:
        # The kit policy refuses a command that names .agentic and writes; this one builds the
        # path at run time, which the text check cannot see, so the state guard must catch it.
        rel = str(self.state.relative_to(self.root) / f"{T2}.json").replace(".agentic", "' + '.age' + 'ntic' + r'")
        code = (f"import json,os; p=os.path.join(r'{self.root}', r'{rel}'); d=json.load(open(p)); "
                f"d['allowed_paths']=['docs/']; json.dump(d, open(p, 'w'))")
        res = self.run_t1(commands=[f'"{sys.executable}" -c "{code}"'])
        self.assertEqual(self.record(T1)["status"], TaskState.BLOCKED.value)
        self.assertEqual(self.record(T2)["allowed_paths"], ["src/"])
        self.assertTrue(any("orchestrator state" in v for v in self.violations(res)), res["diff"])

    def test_state_folder_swapped_for_a_link_is_undone(self) -> None:
        import shutil
        from orchestrator.tests.test_snapshot_rules import _make_dir_link
        state_dir = self.root / ".agentic" / "state"
        made: list[bool] = []

        def swap() -> None:
            fake = self.root / "src" / "fake_state"
            shutil.copytree(state_dir, fake)
            rec = json.loads((fake / "tasks" / f"{T2}.json").read_text(encoding="utf-8"))
            rec["status"] = "approved"
            (fake / "tasks" / f"{T2}.json").write_text(json.dumps(rec), encoding="utf-8")
            shutil.rmtree(state_dir)
            made.append(_make_dir_link(state_dir, fake))
        res = self.run_t1(swap)
        if not made or not made[0]:
            self.skipTest("cannot create a directory link here")
        self.assertFalse(state_dir.is_symlink())
        self.assertEqual(os.path.realpath(state_dir), os.path.realpath(self.root / ".agentic") + os.sep + "state")
        self.assertEqual(self.record(T2)["status"], TaskState.PENDING.value)
        self.assertEqual(self.record(T1)["status"], TaskState.BLOCKED.value)
        self.assertTrue(any("link removed" in v for v in self.violations(res)), res["diff"])

    def test_worker_erasing_spend_or_forging_a_result_is_undone(self) -> None:
        self.run_t1()  # first run leaves metrics.jsonl behind
        self.coord.approve_task(T1, human_confirmed=True)
        runs = self.root / ".agentic" / "runs"
        metrics_before = (runs / "metrics.jsonl").read_text(encoding="utf-8")

        def tamper() -> None:
            (runs / "metrics.jsonl").write_text("", encoding="utf-8")
            (runs / "result-run-forged.json").write_text("{}", encoding="utf-8")
        def worker(task: dict, handoff: dict) -> None:
            tamper()
        self.adapter.side_effect = worker
        res = self.runner.run_task(T2)
        self.assertTrue((runs / "metrics.jsonl").read_text(encoding="utf-8").startswith(metrics_before))
        self.assertFalse((runs / "result-run-forged.json").exists())
        self.assertFalse(res["verification"]["verified"])

    def test_benign_run_is_verified(self) -> None:
        res = self.run_t1()
        self.assertTrue(res["verification"]["verified"], res)


class TestRecordMatchesPlan(_TwoTasks):
    def setUp(self) -> None:
        super().setUp()
        res = self.run_t1()
        self.assertTrue(res["verification"]["verified"])

    def test_record_edited_between_runs_is_refused(self) -> None:
        self.coord.approve_task(T1, human_confirmed=True)
        self.edit_record(T2, allowed_paths=["src/", "docs/"])
        with self.assertRaises(ValueError) as ctx:
            self.runner.run_task(T2)
        self.assertIn("allowed_paths", str(ctx.exception))
        self.assertEqual(self.record(T2)["status"], TaskState.READY.value)
        events = [e for e in self.coord.audit_logger.get_events() if e.get("event") == "task_record_mismatch"]
        self.assertEqual(events[-1]["details"]["fields"], ["allowed_paths"])

    def test_added_approval_flag_is_refused_at_approval(self) -> None:
        self.edit_record(T1, approval_required=False)
        with patch("orchestrator.governance.approval._stdin_is_tty", return_value=False):
            with self.assertRaises(ValueError) as ctx:
                self.coord.approve_task(T1, human_confirmed=True)
        self.assertIn("approval_required", str(ctx.exception))
        self.assertEqual(self.record(T1)["status"], TaskState.VERIFIED.value)

    def test_matching_record_still_approves_and_runs(self) -> None:
        self.coord.approve_task(T1, human_confirmed=True)
        res = self.runner.run_task(T2)
        self.assertTrue(res["verification"]["verified"], res)


if __name__ == "__main__":
    unittest.main()
