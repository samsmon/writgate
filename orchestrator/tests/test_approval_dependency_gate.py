"""Regression tests: a task waits for the approval of a dependency that needs approval.

Verifies:
- A dependency that is verified but awaits approval does not make its dependents ready,
  through `task run` and through a second `workflow run`
- Approving the dependency makes the dependent ready
- With approval turned off for the workflow, a verified dependency is enough
- `WorkflowEngine.get_ready_tasks` applies the same rule on its own
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.coordinator import OrchestratorCoordinator
from orchestrator.core.runner import TaskRunner
from orchestrator.core.state_machine import TaskState
from orchestrator.core.workflow_engine import WorkflowEngine
from orchestrator.tests.test_runner import VALID_PLAN_FIXTURE, MockAdapter
from orchestrator.tests.tty_helper import person_at_terminal

T1, T2 = "task-001-schemas", "task-002"


def _plan(approval_required: bool) -> dict:
    with open(VALID_PLAN_FIXTURE, "r", encoding="utf-8") as f:
        plan = json.load(f)
    plan["approval_required"] = approval_required
    t1 = plan["tasks"][0]
    t1.update(allowed_paths=["src/"], verification_commands=[])
    t2 = copy.deepcopy(t1)
    t2.update(task_id=T2, depends_on=[T1])
    plan["tasks"].append(t2)
    return plan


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
        self.plan = _plan(self.approval_required)
        self.coord.submit_plan(self.plan)

    def status(self, task_id: str) -> str:
        return self.coord.task_manager.get_task(task_id)["status"]


class TestDependentWaitsForApproval(_Workflow):
    def test_task_run_refuses_dependent_of_unapproved_task(self) -> None:
        self.runner.run_task(T1)
        self.assertEqual(self.status(T1), TaskState.VERIFIED.value)
        with self.assertRaises(ValueError):
            self.runner.run_task(T2)
        self.assertEqual(self.status(T2), TaskState.PENDING.value)

    def test_second_workflow_run_does_not_run_dependent(self) -> None:
        wf = self.plan["workflow_id"]
        self.runner.run_workflow(wf)
        second = self.runner.run_workflow(wf)
        self.assertEqual(second["tasks_executed"], 0)
        self.assertEqual(self.status(T2), TaskState.PENDING.value)

    def test_approval_unlocks_dependent(self) -> None:
        self.runner.run_task(T1)
        res = self.coord.approve_task(T1, approver="tester", human_confirmed=True)
        self.assertEqual(res["unlocked_tasks"], [T2])
        self.runner.run_task(T2)
        self.assertEqual(self.status(T2), TaskState.VERIFIED.value)


class TestNoApprovalWorkflow(_Workflow):
    approval_required = False

    def test_verified_dependency_is_enough(self) -> None:
        self.runner.run_task(T1)
        self.runner.run_task(T2)
        self.assertEqual(self.status(T2), TaskState.VERIFIED.value)


class TestEngineRule(unittest.TestCase):
    def tasks(self, dep_status: str) -> list[dict]:
        return [
            {"task_id": "a", "status": dep_status, "depends_on": []},
            {"task_id": "b", "status": TaskState.PENDING.value, "depends_on": ["a"]},
        ]

    def ready_ids(self, dep_status: str, **kw) -> list[str]:
        return [t["task_id"] for t in WorkflowEngine.get_ready_tasks(self.tasks(dep_status), **kw)]

    def test_verified_dependency_needing_approval_blocks(self) -> None:
        self.assertEqual(self.ready_ids(TaskState.VERIFIED.value, approval_required=True), [])

    def test_approval_required_is_the_default(self) -> None:
        self.assertEqual(self.ready_ids(TaskState.VERIFIED.value), [])

    def test_verified_dependency_without_approval_unblocks(self) -> None:
        self.assertEqual(self.ready_ids(TaskState.VERIFIED.value, approval_required=False), ["b"])

    def test_approved_dependency_unblocks(self) -> None:
        self.assertEqual(self.ready_ids(TaskState.APPROVED.value, approval_required=True), ["b"])


if __name__ == "__main__":
    unittest.main()
