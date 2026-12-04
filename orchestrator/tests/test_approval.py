"""Tests for orchestrator/governance/approval.py and CLI approval commands.

Verifies:
- Cryptographic one-time token issuance
- Token persistence in .agentic/approvals/<task_id>.json
- Validation of valid token and transition to approved
- Rejection of missing/empty token
- Rejection of forged/invalid token
- Single-use consumption preventing replay
- Denial with reason
- CLI commands: agentic approval show, grant, deny
"""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from orchestrator.cli.main import main
from orchestrator.core.coordinator import OrchestratorCoordinator
from orchestrator.governance.approval import ApprovalManager

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
VALID_PLAN_FIXTURE = REPO_ROOT / "kit" / "tests" / "fixtures" / "contracts" / "plan.valid.json"


class TestApproval(unittest.TestCase):
    def setUp(self) -> None:
        tty = patch("orchestrator.governance.approval._stdin_is_tty", return_value=True)
        tty.start()
        self.addCleanup(tty.stop)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.coord = OrchestratorCoordinator(self.root)
        self.approval_mgr = self.coord.approval_manager

        with open(VALID_PLAN_FIXTURE, "r", encoding="utf-8") as f:
            self.plan = json.load(f)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_request_and_grant_approval(self) -> None:
        task_id = "task-001"
        req = self.approval_mgr.request_approval(task_id, context={"test": True})
        self.assertEqual(req["task_id"], task_id)
        self.assertEqual(req["status"], "pending")
        token = req["token"]
        self.assertTrue(len(token) > 20)
        self.assertTrue(self.approval_mgr.has_pending_approval(task_id))

        # Check approval file exists on disk
        appr_file = self.approval_mgr._approval_file(task_id)
        self.assertTrue(appr_file.is_file())

        # Grant approval with valid token
        res = self.approval_mgr.grant_approval(task_id, token, approver="alice")
        self.assertEqual(res["status"], "granted")
        self.assertEqual(res["granted_by"], "alice")
        self.assertTrue(res["consumed"])
        self.assertIsNone(res["token"])
        self.assertFalse(self.approval_mgr.has_pending_approval(task_id))

    def test_rejection_of_missing_or_forged_token(self) -> None:
        task_id = "task-002"
        req = self.approval_mgr.request_approval(task_id)
        real_token = req["token"]

        # Missing token
        with self.assertRaises(ValueError) as ctx:
            self.approval_mgr.grant_approval(task_id, "")
        self.assertIn("required", str(ctx.exception))

        # Forged / incorrect token
        with self.assertRaises(ValueError) as ctx:
            self.approval_mgr.grant_approval(task_id, "forged-token-abc-123")
        self.assertIn("Invalid approval token", str(ctx.exception))

        # Ensure task is still pending after rejected attempt
        self.assertTrue(self.approval_mgr.has_pending_approval(task_id))

        # Now grant with legitimate token
        res = self.approval_mgr.grant_approval(task_id, real_token)
        self.assertEqual(res["status"], "granted")

    def test_token_cannot_be_reused(self) -> None:
        task_id = "task-003"
        req = self.approval_mgr.request_approval(task_id)
        token = req["token"]

        # First grant succeeds
        self.approval_mgr.grant_approval(task_id, token)

        # Second grant with same token must fail
        with self.assertRaises(ValueError) as ctx:
            self.approval_mgr.grant_approval(task_id, token)
        self.assertIn("already 'granted'", str(ctx.exception))

    def test_deny_approval(self) -> None:
        task_id = "task-004"
        req = self.approval_mgr.request_approval(task_id)
        token = req["token"]

        res = self.approval_mgr.deny_approval(task_id, token, reason="Unsafe changes")
        self.assertEqual(res["status"], "denied")
        self.assertEqual(res["reason"], "Unsafe changes")
        self.assertTrue(res["consumed"])

    def test_cli_accepts_token_for_dash_leading_random_bytes(self) -> None:
        # 0xf8 bytes encode to a leading "-" in URL-safe base64. argparse reads
        # such a value as an option when passed as "--token <value>".
        from orchestrator.core.state_machine import ActorRole, TaskState

        self.coord.submit_plan(self.plan)
        t_id = self.plan["tasks"][0]["task_id"]
        for state, role in (
            (TaskState.READY, ActorRole.ORCHESTRATOR),
            (TaskState.RUNNING, ActorRole.ORCHESTRATOR),
            (TaskState.COMPLETED, ActorRole.WORKER),
            (TaskState.VERIFIED, ActorRole.GOVERNANCE),
        ):
            self.coord.task_manager.update_task_status(t_id, state, role)
        with patch("secrets.token_bytes", return_value=b"\xf8" * 32):
            token = self.approval_mgr.request_approval(t_id)["token"]

        buf = io.StringIO()
        with redirect_stdout(buf):
            try:
                main(["--root", str(self.root), "approval", "grant", t_id, "--token", token])
            except SystemExit:
                pass
        self.assertTrue(buf.getvalue(), "CLI rejected the arguments")
        self.assertTrue(json.loads(buf.getvalue())["ok"], buf.getvalue())

    def test_cli_approval_show_and_grant(self) -> None:
        from orchestrator.core.state_machine import ActorRole, TaskState

        self.coord.submit_plan(self.plan)
        t_id = self.plan["tasks"][0]["task_id"]

        # Advance task to VERIFIED so it is ready for approval
        self.coord.task_manager.update_task_status(t_id, TaskState.READY, ActorRole.ORCHESTRATOR)
        self.coord.task_manager.update_task_status(t_id, TaskState.RUNNING, ActorRole.ORCHESTRATOR)
        self.coord.task_manager.update_task_status(t_id, TaskState.COMPLETED, ActorRole.WORKER)
        self.coord.task_manager.update_task_status(t_id, TaskState.VERIFIED, ActorRole.GOVERNANCE)

        req = self.coord.approval_manager.request_approval(t_id, context={"diff": "small"})
        token = req["token"]

        # 1. CLI approval show
        buf = io.StringIO()
        with redirect_stdout(buf):
            try:
                main(["--root", str(self.root), "approval", "show", t_id])
            except SystemExit:
                pass
        show_env = json.loads(buf.getvalue())
        self.assertTrue(show_env["ok"])
        self.assertEqual(show_env["data"]["approval"]["status"], "pending")

        # 2. CLI approval grant with wrong token fails
        buf = io.StringIO()
        with redirect_stdout(buf):
            try:
                main(["--root", str(self.root), "approval", "grant", t_id, "--token", "wrong-token"])
            except SystemExit:
                pass
        err_env = json.loads(buf.getvalue())
        self.assertFalse(err_env["ok"])
        self.assertEqual(err_env["error"]["code"], "APPROVAL_INVALID")

        # 3. CLI approval grant with correct token succeeds
        buf = io.StringIO()
        with redirect_stdout(buf):
            try:
                main(["--root", str(self.root), "approval", "grant", t_id, "--token", token, "--approver", "sam"])
            except SystemExit:
                pass
        grant_env = json.loads(buf.getvalue())
        self.assertTrue(grant_env["ok"])
        self.assertEqual(grant_env["data"]["status"], "approved")


TTY = "orchestrator.governance.approval._stdin_is_tty"


class TestApprovalTerminalGate(unittest.TestCase):
    """Approval needs a person at a terminal, whatever the environment says."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.coord = OrchestratorCoordinator(self.root)
        plan = json.loads(VALID_PLAN_FIXTURE.read_text(encoding="utf-8"))
        self.coord.submit_plan(plan)
        self.t_id = plan["tasks"][0]["task_id"]
        from orchestrator.core.state_machine import ActorRole, TaskState

        for state, role in (
            (TaskState.READY, ActorRole.ORCHESTRATOR),
            (TaskState.RUNNING, ActorRole.ORCHESTRATOR),
            (TaskState.COMPLETED, ActorRole.WORKER),
            (TaskState.VERIFIED, ActorRole.GOVERNANCE),
        ):
            self.coord.task_manager.update_task_status(self.t_id, state, role)
        self.req = self.coord.approval_manager.request_approval(self.t_id)

    def _cli(self, *argv: str) -> dict:
        buf = io.StringIO()
        with redirect_stdout(buf):
            try:
                main(["--root", str(self.root), *argv])
            except SystemExit:
                pass
        return json.loads(buf.getvalue())

    def test_pending_record_on_disk_has_no_plaintext_token(self) -> None:
        path = self.coord.approval_manager._approval_file(self.t_id)
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn(self.req["token"], raw)
        self.assertFalse(json.loads(raw).get("token"))

    def test_grant_is_refused_without_a_terminal_even_with_the_token(self) -> None:
        with patch(TTY, return_value=False):
            with self.assertRaises(ValueError) as ctx:
                self.coord.approval_manager.grant_approval(self.t_id, self.req["token"])
        self.assertIn("interactive terminal", str(ctx.exception))
        self.assertTrue(self.coord.approval_manager.has_pending_approval(self.t_id))

    def test_show_is_refused_without_a_terminal(self) -> None:
        with patch(TTY, return_value=False):
            env = self._cli("approval", "show", self.t_id)
        self.assertFalse(env["ok"])
        self.assertIn("interactive terminal", env["error"]["message"])

    def test_cli_grant_by_typed_confirmation_needs_no_token(self) -> None:
        with patch(TTY, return_value=True), patch("builtins.input", return_value=self.t_id):
            env = self._cli("approval", "grant", self.t_id)
        self.assertTrue(env["ok"], env)
        self.assertEqual(env["data"]["status"], "approved")

    def test_task_approve_without_a_terminal_is_refused_even_if_the_record_is_gone(self) -> None:
        # A host session can delete the approval file. With no record there is no token to
        # check, so the terminal check is the only gate left.
        self.coord.approval_manager._approval_file(self.t_id).unlink()
        with patch(TTY, return_value=False):
            env = self._cli("task", "approve", self.t_id)
        self.assertFalse(env["ok"], env)
        self.assertIn("interactive terminal", env["error"]["message"])
        status = self.coord.task_manager.get_task(self.t_id)["status"]
        self.assertNotEqual(status, "approved")

    def test_cli_grant_with_wrong_confirmation_changes_nothing(self) -> None:
        with patch(TTY, return_value=True), patch("builtins.input", return_value="yes"):
            env = self._cli("approval", "grant", self.t_id)
        self.assertFalse(env["ok"])
        self.assertTrue(self.coord.approval_manager.has_pending_approval(self.t_id))


if __name__ == "__main__":
    unittest.main()
