"""Execution runner for tasks and sequential workflows.

Implements M3 execution orchestration:
- Checks task readiness and workflow dependencies
- Prepares execution: advisory lock, baseline snapshot, write-ahead intent log
- Invokes declared runtime adapter from registry
- Captures post-execution workspace diff against allowed and protected paths
- Runs deterministic verification commands
- Records result conforming to contracts/result.schema.json and releases lock
- Executes ready tasks sequentially across the shared workspace
"""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path
from typing import Any

from orchestrator.adapters.base import ExecutionResult
from orchestrator.adapters.process_runner import ProcessRunner
from orchestrator.core.coordinator import OrchestratorCoordinator
from orchestrator.core.run_summary import build_run_summary
from orchestrator.core.state_machine import ActorRole, TaskState
from orchestrator.core.verification_phase import block_on_cache_failures, run_verification_phase
from orchestrator.core.workflow_engine import WorkflowEngine
from orchestrator.governance.budget import BudgetExceededError
from orchestrator.governance.metrics import extract_provider_usage
from orchestrator.governance.state_guard import StateGuard, block_on_state_changes

VERIFICATION_TIMEOUT_CAP_SECONDS = 60.0  # per verification command, and never above the task timeout


class TaskRunner:
    """Coordinates task execution, runtime adapter invocation, and post-run verification."""

    def __init__(
        self,
        coordinator: OrchestratorCoordinator,
        process_runner: ProcessRunner | None = None,
    ) -> None:
        self.coord = coordinator
        self.runner = process_runner or ProcessRunner()
        self.state_guard = StateGuard(self.coord.root_dir)

    def run_task(
        self,
        task_id: str,
        *,
        timeout_seconds: float | None = None,
        budget_run_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Execute a ready task through its runtime adapter and verify outcomes."""
        task = self.coord.task_manager.get_task(task_id)
        if not task:
            raise ValueError(f"Task '{task_id}' not found")
        self.coord.ensure_task_matches_plan(task)

        # 1. Dependency and readiness verification. Dependencies are checked against the
        # attested statuses even when the record already says READY: a status written
        # outside the orchestrator must not let a task skip its dependencies.
        status = task.get("status")
        if status not in (TaskState.PENDING.value, TaskState.READY.value):
            raise ValueError(f"Task '{task_id}' is not in READY state (current: '{status}')")
        tasks = [
            {**t, "status": TaskState.PENDING.value} if t["task_id"] == task_id else t
            for t in self.coord.attested_tasks(task["workflow_id"])
        ]
        ready_task_ids = [
            t["task_id"]
            for t in WorkflowEngine.get_ready_tasks(
                tasks,
                approval_required=self.coord.workflow_requires_approval(task["workflow_id"]),
            )
        ]
        if task_id not in ready_task_ids:
            raise ValueError(
                f"Task '{task_id}' is not in READY state: its dependencies are not finished "
                f"(current: '{status}')"
            )
        if status != TaskState.READY.value:
            self.coord.task_manager.update_task_status(
                task_id, TaskState.READY, ActorRole.ORCHESTRATOR
            )
            task["status"] = TaskState.READY.value

        runtime = task.get("runtime", "antigravity")
        role = task.get("role", "developer")
        adapter = self.coord.registry.resolve_runtime(runtime, role=role)
        if not adapter:
            raise ValueError(f"No runtime adapter registered for runtime '{runtime}'")

        self.coord.budget.admit(task, run_ids=budget_run_ids)  # raises BudgetExceededError

        # 2. Prepare execution (advisory lock, baseline snapshot, quarantine backup, intent log)
        backup = self.coord.quarantine.capture_backup()
        prep = self.coord.prepare_task_execution(task_id)
        run_id = prep["run_id"]
        baseline = prep["baseline"]

        handoff = {
            "task_id": task_id,
            "workflow_id": task["workflow_id"],
            "title": task.get("title", ""),
            "description": task.get("description", ""),
            "role": task.get("role", "developer"),
            "prompt": task.get("description") or task.get("title", ""),
            "allowed_paths": task.get("allowed_paths", []),
            "protected_paths": task.get("protected_paths", []),
            "acceptance_criteria": task.get("acceptance_criteria", []),
            "verification_commands": task.get("verification_commands", []),
            "working_dir": str(self.coord.root_dir),
        }

        timeout = timeout_seconds or task.get("timeout_seconds") or 300

        # The orchestrator writes no state while the worker runs; changes in that window are put back.
        state_before = self.state_guard.capture(run_id)
        try:
            # 3. Invoke worker adapter
            exec_res = adapter.execute(
                task=task,
                handoff=handoff,
                run_handle=run_id,
                timeout_seconds=timeout,
            )
        except Exception as exc:
            exec_res = ExecutionResult(
                exit_code=1,
                status="failed",
                stderr=str(exc),
            )

        state_changed, state_failed = self.state_guard.restore_changes(state_before, run_id)
        if state_changed:
            self.coord.audit_logger.log_event(
                "orchestrator_state_restored", task_id=task_id, workflow_id=task["workflow_id"],
                run_id=run_id, details={"actor": "worker", "paths": state_changed, "not_restored": state_failed},
            )

        # Write stdout and stderr logs under .agentic/runs/<run_id>/
        run_log_dir = self.coord.storage.runs_dir / run_id
        run_log_dir.mkdir(parents=True, exist_ok=True)
        stdout_file = run_log_dir / "stdout.log"
        stderr_file = run_log_dir / "stderr.log"
        stdout_file.write_text(exec_res.stdout or "", encoding="utf-8")
        stderr_file.write_text(exec_res.stderr or "", encoding="utf-8")
        stdout_ref = str(stdout_file.relative_to(self.coord.root_dir)).replace("\\", "/")
        stderr_ref = str(stderr_file.relative_to(self.coord.root_dir)).replace("\\", "/")

        # Transition task out of RUNNING
        if exec_res.exit_code == 0 and exec_res.status != "blocked":
            self.coord.task_manager.update_task_status(
                task_id, TaskState.COMPLETED, ActorRole.WORKER
            )
            self.coord.audit_logger.log_event(
                "worker_completed",
                task_id=task_id,
                workflow_id=task["workflow_id"],
                run_id=run_id,
                details={"exit_code": 0, "status": exec_res.status},
            )
        else:
            self.coord.task_manager.update_task_status(
                task_id, TaskState.FAILED, ActorRole.WORKER
            )
            self.coord.audit_logger.log_event(
                "failed",
                task_id=task_id,
                workflow_id=task["workflow_id"],
                run_id=run_id,
                details={"exit_code": exec_res.exit_code, "status": exec_res.status},
            )

        # 4. Post-run diff verification (snapshot captured prior to verification commands)
        diff = self.coord.scope_checker.compute_diff(baseline)
        scope_res = self.coord.scope_checker.verify_scope(
            diff,
            allowed_paths=task.get("allowed_paths", []),
            protected_paths=task.get("protected_paths", []),
        )
        block_on_state_changes(scope_res, state_changed, state_failed, "Worker")
        # Cache files outside the scope are not violations; remove them before anything runs them.
        _, cache_failed = self.coord.quarantine.discard_cache_files(scope_res.get("cache_files", []), backup)
        block_on_cache_failures(scope_res, cache_failed)
        if scope_res.get("in_scope", False):
            quarantined_files: list[str] = []
            self.coord.audit_logger.log_event(
                "scope_verified",
                task_id=task_id,
                workflow_id=task["workflow_id"],
                run_id=run_id,
                details={"in_scope": True},
            )
        else:
            quarantined_files = self.coord.quarantine.quarantine_and_rollback(
                run_id=run_id,
                diff=diff,
                allowed_paths=task.get("allowed_paths", []),
                protected_paths=task.get("protected_paths", []),
                backup=backup,
            )
            self.coord.audit_logger.log_event(
                "blocked",
                task_id=task_id,
                workflow_id=task["workflow_id"],
                run_id=run_id,
                details={
                    "reason": "scope_or_monolith_violation",
                    "violations": scope_res.get("violations", []),
                    "quarantined_files": quarantined_files,
                },
            )

        # 5. Verification commands, then checks on what they changed (core/verification_phase.py)
        command_results: list[dict[str, Any]] = []
        all_passed = False
        if exec_res.exit_code == 0 and exec_res.status != "blocked" and scope_res.get("in_scope", False):
            phase = run_verification_phase(self, task, run_id, baseline, backup)
            command_results, all_passed = phase["command_results"], phase["all_passed"]
            quarantined_files.extend(phase["quarantined"])
            if "scope_res" in phase:
                scope_res, diff = phase["scope_res"], phase["diff"]

        # 6. Final governance transition
        if exec_res.exit_code == 0 and exec_res.status != "blocked":
            if scope_res.get("in_scope", False) and all_passed:
                self.coord.task_manager.update_task_status(
                    task_id, TaskState.VERIFIED, ActorRole.GOVERNANCE
                )
                final_status = TaskState.VERIFIED.value
                # Signed attestation of the status (governance/integrity.py)
                self.coord.audit_logger.log_event(
                    "task_verified", task_id=task_id, workflow_id=task["workflow_id"], run_id=run_id
                )
            else:
                self.coord.task_manager.update_task_status(
                    task_id, TaskState.BLOCKED, ActorRole.GOVERNANCE
                )
                final_status = TaskState.BLOCKED.value
        else:
            final_status = TaskState.BLOCKED.value if exec_res.status == "blocked" else TaskState.FAILED.value

        # 7. Release advisory lock
        self.coord.lock_manager.release(force=True)
        self.coord.audit_logger.log_event(
            "lock_released",
            task_id=task_id,
            workflow_id=task["workflow_id"],
            run_id=run_id,
        )

        # 8. Human approval handling
        needs_approval = task.get(
            "approval_required", self.coord.workflow_requires_approval(task["workflow_id"])
        )
        if final_status == TaskState.VERIFIED.value and needs_approval:
            self.coord.approval_manager.request_approval(
                task_id,
                context={
                    "workflow_id": task["workflow_id"],
                    "diff": scope_res,
                    "verification_passed": all_passed,
                },
            )
            approval_record = {"required": True, "status": "pending"}
        else:
            approval_record = {"required": False, "status": "not_required"}

        # 9. Result record conforming to contracts/result.schema.json
        resolved_rt = adapter.runtime if runtime == "auto" else task.get("runtime", runtime)
        result_record = {
            "schema_version": "1.0",
            "task_id": task_id,
            "workflow_id": task["workflow_id"],
            "runtime": resolved_rt,
            "execution": {
                "exit_code": exec_res.exit_code,
                "status": exec_res.status,
                "duration_ms": exec_res.duration_ms,
                "stdout_ref": stdout_ref,
                "stderr_ref": stderr_ref,
                "session_id": exec_res.session_id or "",
                "permission_denials": list(exec_res.permission_denials),
            },
            "diff": {
                "changed_files": diff.get("changed_files", []),
                "staged_files": diff.get("staged_files", []),
                "untracked_files": diff.get("untracked_files", []),
                "in_scope": bool(scope_res.get("in_scope", False)),
                "violations": list(scope_res.get("violations", [])),
            },
            "verification": {
                "verified": (final_status == TaskState.VERIFIED.value),
                "commands_executed": [cr["command"] for cr in command_results],
                "all_passed": all_passed if command_results else (exec_res.exit_code == 0 and scope_res.get("in_scope", False)),
                "command_results": command_results,
            },
            "approval": approval_record,
        }

        self.coord.storage.write_result(run_id, result_record)

        # 10. Run summary record conforming to contracts/run.schema.json
        run_status = (
            "completed"
            if final_status in (TaskState.VERIFIED.value, TaskState.COMPLETED.value)
            else ("blocked" if final_status == TaskState.BLOCKED.value else "failed")
        )
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        intent_info = prep.get("intent_record", {})
        run_summary = build_run_summary(
            run_id=run_id, task=task, run_status=run_status, intent_info=intent_info,
            baseline=baseline, prep=prep, now_iso=now_iso,
        )
        self.coord.audit_logger.record_run_summary(run_summary)
        self.coord.telemetry.record_run_metrics(
            run_id=run_id,
            task_id=task_id,
            workflow_id=task["workflow_id"],
            runtime=resolved_rt,
            role=role,
            duration_ms=exec_res.duration_ms,
            prompt_text=handoff.get("prompt", ""),
            stdout_text=exec_res.stdout or "",
            stderr_text=exec_res.stderr or "",
            status=run_status,
            verified=(final_status == TaskState.VERIFIED.value),
            quarantined_files_count=len(quarantined_files),
            provider_usage=extract_provider_usage(exec_res.raw_output),
        )
        if budget_run_ids is not None:
            budget_run_ids.append(run_id)
        self.coord.budget.account(task, run_id, run_ids=budget_run_ids)

        # 11. Refresh workflow status and update CURRENT_OPS.md projection
        self.coord._refresh_workflow_status(task["workflow_id"])
        self.coord.projector.project(self.coord.task_manager.list_tasks())

        return result_record

    def run_workflow(
        self,
        workflow_id: str,
        *,
        max_tasks: int = 10,
    ) -> dict[str, Any]:
        """Execute eligible ready tasks sequentially in the shared workspace."""
        wf = self.coord.storage.load_workflow(workflow_id)
        if not wf:
            raise ValueError(f"Workflow '{workflow_id}' not found")

        self.coord._advance_ready_tasks(workflow_id)

        executed: list[dict[str, Any]] = []
        run_ids: list[str] = []
        budget_blocked: dict[str, Any] | None = None
        count = 0

        while count < max_tasks:
            tasks = self.coord.task_manager.list_tasks(workflow_id=workflow_id)
            ready_tasks = [t for t in tasks if t.get("status") == TaskState.READY.value]
            if not ready_tasks:
                break

            task_to_run = ready_tasks[0]
            task_id = task_to_run["task_id"]
            try:
                res = self.run_task(task_id, budget_run_ids=run_ids)
            except BudgetExceededError as exc:
                budget_blocked = exc.decision
                break
            executed.append(res)
            count += 1

            if not res.get("verification", {}).get("verified", False):
                break

        updated_wf = self.coord.storage.load_workflow(workflow_id) or {}
        extra = {"budget_blocked": budget_blocked} if budget_blocked else {}
        return {
            **extra,
            "workflow_id": workflow_id,
            "tasks_executed": len(executed),
            "results": executed,
            "workflow_status": updated_wf.get("status", wf.get("status")),
            "success": not budget_blocked and all(
                r.get("verification", {}).get("verified", False) for r in executed
            ),
        }

    @staticmethod
    def _verification_timeout(task: dict[str, Any]) -> float:
        """Per-command limit: the task timeout, never above the fixed cap."""
        cap = VERIFICATION_TIMEOUT_CAP_SECONDS
        try:
            return min(cap, max(float(task.get("timeout_seconds") or cap), 1.0))
        except (TypeError, ValueError):
            return cap

    @staticmethod
    def _format_command(cmd: str | list[str]) -> list[str]:
        if isinstance(cmd, list):
            return cmd
        if sys.platform == "win32":
            cmd_str = cmd.strip()
            if cmd_str.startswith('"') or cmd_str.startswith("'"):
                return ["powershell", "-NoProfile", "-Command", f"& {cmd_str}"]
            return ["powershell", "-NoProfile", "-Command", cmd_str]
        return ["/bin/sh", "-c", cmd]

    def _get_security_config(self) -> dict[str, Any]:
        """Read project-level security configuration from .agentic/config.json if present."""
        cfg_path = self.coord.root_dir / ".agentic" / "config.json"
        if cfg_path.is_file():
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data.get("security", {})
            except Exception:
                return {}
        return {}

    @staticmethod
    def _is_verification_command_allowed(cmd_repr: str, allowed_commands: list[str]) -> bool:
        """Check if verification command matches configured allowed_verification_commands."""
        clean = cmd_repr.strip()
        for allowed in allowed_commands:
            al = allowed.strip()
            if clean == al or clean.startswith(al + " "):
                return True
            tokens = clean.split()
            if tokens and tokens[0].lower() == al.lower():
                return True
            if al in tokens:
                return True
        return False
