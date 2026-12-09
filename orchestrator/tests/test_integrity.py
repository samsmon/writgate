"""Regression tests: orchestrator files edited outside the orchestrator are not trusted.

A host session runs as the same user as the orchestrator and can write `.agentic`. These
tests cover the keyed checks (`orchestrator/governance/integrity.py`), with the key kept
outside the workspace:
- H2: a stored plan edited after submission (for example `approval_required: false`) is
  refused at run and approval time, and the refusal is audited; a deleted seal also fails
- H3: a task record whose status says `approved` or `verified` without a matching signed
  audit event does not unlock dependents; a dependent written as `ready` is checked again
- The audit log is an HMAC chain: an edited, removed or forged line breaks it
- The key file lives outside the workspace and is created once
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.coordinator import OrchestratorCoordinator
from orchestrator.core.runner import TaskRunner
from orchestrator.core.state_machine import TaskState
from orchestrator.governance import integrity
from orchestrator.tests.test_runner import VALID_PLAN_FIXTURE, MockAdapter
from orchestrator.tests.tty_helper import person_at_terminal

T1, T2 = "task-001-schemas", "task-002"


class _Workflow(unittest.TestCase):
    approval_required = True

    def setUp(self) -> None:
        person_at_terminal(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.coord = OrchestratorCoordinator(self.root)
        self.adapter = MockAdapter()
        self.coord.registry.register(self.adapter)
        self.runner = TaskRunner(self.coord)
        with open(VALID_PLAN_FIXTURE, "r", encoding="utf-8") as f:
            plan = json.load(f)
        plan["approval_required"] = self.approval_required
        t1 = plan["tasks"][0]
        t1.update(allowed_paths=["src/"], verification_commands=[])
        t2 = copy.deepcopy(t1)
        t2.update(task_id=T2, depends_on=[T1])
        plan["tasks"].append(t2)
        self.plan = plan
        self.coord.submit_plan(plan)
        self.agentic = self.root / ".agentic"
        self.plan_file = self.agentic / "plans" / f"{plan['workflow_id']}.json"
        self.events_file = self.agentic / "audit" / "events.jsonl"

    def edit_json(self, path: Path, **fields) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(fields)
        path.write_text(json.dumps(data), encoding="utf-8")

    def edit_record(self, task_id: str, **fields) -> None:
        self.edit_json(self.agentic / "state" / "tasks" / f"{task_id}.json", **fields)

    def status(self, task_id: str) -> str:
        return self.coord.task_manager.get_task(task_id)["status"]

    def events(self, name: str) -> list[dict]:
        return self.coord.audit_logger.get_events(event_type=name)


class TestPlanSeal(_Workflow):
    def test_edited_plan_is_refused_at_run(self) -> None:
        self.edit_json(self.plan_file, approval_required=False)
        with self.assertRaises(integrity.IntegrityError):
            self.runner.run_task(T1)
        self.assertEqual(self.status(T1), TaskState.PENDING.value)
        self.assertTrue(self.events("plan_seal_mismatch"))

    def test_edited_plan_is_refused_at_approval(self) -> None:
        self.runner.run_task(T1)
        self.edit_json(self.plan_file, approval_required=False)
        with self.assertRaises(integrity.IntegrityError):
            self.coord.approve_task(T1, approver="tester", human_confirmed=True)

    def test_missing_seal_is_refused(self) -> None:
        for seal in (self.agentic / "plans").glob("*.seal"):
            seal.unlink()
        with self.assertRaises(integrity.IntegrityError):
            self.runner.run_task(T1)

    def test_unedited_plan_runs(self) -> None:
        self.runner.run_task(T1)
        self.assertEqual(self.status(T1), TaskState.VERIFIED.value)


class TestAttestedStatus(_Workflow):
    def test_written_approved_status_does_not_unlock(self) -> None:
        self.runner.run_task(T1)
        self.edit_record(T1, status=TaskState.APPROVED.value)
        with self.assertRaises(ValueError):
            self.runner.run_task(T2)
        self.assertEqual(self.status(T2), TaskState.PENDING.value)

    def test_written_ready_dependent_is_checked_again(self) -> None:
        self.runner.run_task(T1)
        self.edit_record(T2, status=TaskState.READY.value)
        with self.assertRaises(ValueError):
            self.runner.run_task(T2)

    def test_approval_from_before_a_resubmission_does_not_count(self) -> None:
        self.runner.run_task(T1)
        self.coord.approve_task(T1, approver="tester", human_confirmed=True)
        self.coord.submit_plan(self.plan)  # tasks start over as pending
        self.edit_record(T1, status=TaskState.APPROVED.value)
        with self.assertRaises(ValueError):
            self.runner.run_task(T2)

    def test_approval_from_an_earlier_run_does_not_count(self) -> None:
        self.runner.run_task(T1)
        self.coord.approve_task(T1, approver="tester", human_confirmed=True)
        # a later run of the same task starts (signed by the orchestrator), then a host
        # writes the old status back while the new run has not been approved
        self.coord.audit_logger.log_event("started", task_id=T1, workflow_id=self.plan["workflow_id"])
        self.edit_record(T2, status=TaskState.PENDING.value)
        self.edit_record(T1, status=TaskState.APPROVED.value)
        with self.assertRaises(ValueError):
            self.runner.run_task(T2)

    def test_real_approval_unlocks(self) -> None:
        self.runner.run_task(T1)
        res = self.coord.approve_task(T1, approver="tester", human_confirmed=True)
        self.assertEqual(res["unlocked_tasks"], [T2])
        self.runner.run_task(T2)
        self.assertEqual(self.status(T2), TaskState.VERIFIED.value)


class TestAttestedVerifiedWithoutApproval(_Workflow):
    approval_required = False

    def test_written_verified_status_does_not_unlock(self) -> None:
        self.edit_record(T1, status=TaskState.VERIFIED.value)
        with self.assertRaises(ValueError):
            self.runner.run_task(T2)

    def test_real_verification_unlocks(self) -> None:
        self.runner.run_task(T1)
        self.runner.run_task(T2)
        self.assertEqual(self.status(T2), TaskState.VERIFIED.value)


class TestAuditChain(_Workflow):
    def lines(self) -> list[str]:
        return self.events_file.read_text(encoding="utf-8").splitlines()

    def test_every_event_is_chained(self) -> None:
        self.runner.run_task(T1)
        entries = [json.loads(line) for line in self.lines()]
        self.assertTrue(all(e.get("mac") for e in entries))
        self.assertEqual(entries[0]["prev"], "")
        for before, after in zip(entries, entries[1:]):
            self.assertEqual(after["prev"], before["mac"])
        integrity.verified_events(self.events_file)  # no error

    def test_forged_approval_event_breaks_chain_and_does_not_unlock(self) -> None:
        self.runner.run_task(T1)
        last = json.loads(self.lines()[-1])
        forged = {"timestamp": last["timestamp"], "event": "approval_granted", "task_id": T1,
                  "workflow_id": self.plan["workflow_id"], "run_id": None,
                  "details": {"approver": "host"}, "prev": last["mac"], "mac": "0" * 64}
        with open(self.events_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(forged) + "\n")
        self.edit_record(T1, status=TaskState.APPROVED.value)
        with self.assertRaises(integrity.IntegrityError):
            integrity.verified_events(self.events_file)
        with self.assertRaises(ValueError):
            self.runner.run_task(T2)

    def test_removed_line_breaks_chain(self) -> None:
        self.runner.run_task(T1)
        lines = self.lines()
        self.events_file.write_text("\n".join(lines[:1] + lines[2:]) + "\n", encoding="utf-8")
        with self.assertRaises(integrity.IntegrityError):
            integrity.verified_events(self.events_file)


class TestKey(unittest.TestCase):
    def test_key_outside_workspace_and_stable(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sub" / "seal.key"
            old = integrity.KEY_FILE
            integrity.KEY_FILE = path
            try:
                first = integrity.load_key()
                second = integrity.load_key()
            finally:
                integrity.KEY_FILE = old
            self.assertEqual(len(first), 32)
            self.assertEqual(first, second)
            self.assertTrue(path.is_file())

    def test_default_key_path_is_in_user_config(self) -> None:
        path = integrity.default_key_path()
        self.assertEqual(path.name, "seal.key")
        self.assertEqual(path.parent.name, "writgate")


if __name__ == "__main__":
    unittest.main()
