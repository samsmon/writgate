"""Verification step of a task run: declared commands, then checks on what they changed.

Moved out of ``runner.py``. The commands come from the plan, so they are treated as
untrusted even after the command policy accepts them:

- Files that existed when the worker finished may not be changed or deleted by a
  verification command. Such a change is put back from a backup taken after the worker
  and the task is blocked (fault-injection finding U4: a command that slipped past the
  policy reverted the worker's file or deleted a file and the task still ended verified).
- New files are checked against the allowed paths, whether the commands passed or not,
  and out-of-scope ones are rolled back. Cache files outside the scope are removed.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from orchestrator.governance.snapshot_rules import cache_file
from orchestrator.governance.state_guard import block_on_state_changes

if TYPE_CHECKING:
    from orchestrator.core.runner import TaskRunner


def run_verification_phase(
    runner: "TaskRunner",
    task: dict[str, Any],
    run_id: str,
    baseline: dict[str, Any],
    backup: dict[str, bytes],
) -> dict[str, Any]:
    """Run the task's verification commands and check their effect on the workspace.

    Call only when the worker succeeded and its diff was in scope. Returns
    ``command_results``, ``all_passed``, ``quarantined`` and, when commands were declared,
    the post-verification ``scope_res`` and ``diff`` that replace the worker's.
    """
    coord = runner.coord
    task_id, wf_id = task["task_id"], task["workflow_id"]
    ver_commands = task.get("verification_commands") or []
    out: dict[str, Any] = {"command_results": [], "all_passed": True, "quarantined": []}
    if not ver_commands:
        return out

    worker_snapshot = coord.scope_checker.capture_snapshot()
    worker_backup = coord.quarantine.capture_backup()
    state_before = runner.state_guard.capture(run_id)
    command_results, commands_passed = _run_commands(runner, task, ver_commands)
    state_changed, state_failed = runner.state_guard.restore_changes(state_before, run_id)
    if state_changed:
        coord.audit_logger.log_event(
            "orchestrator_state_restored", task_id=task_id, workflow_id=wf_id, run_id=run_id,
            details={"actor": "verification", "paths": state_changed, "not_restored": state_failed},
        )
    out["command_results"] = command_results

    # Existing files changed or deleted by the commands: put back the worker's version.
    ver_diff = coord.scope_checker.compute_diff(worker_snapshot)
    mutated = [p for p in ver_diff["changed_files"] + ver_diff["deleted_files"] if not cache_file(p)]
    mutation_violations: list[str] = []
    if mutated:
        restored, not_restored = coord.quarantine.restore_files(
            sorted(mutated), worker_backup, remove_missing=False
        )
        mutation_violations = [
            f"Verification modified existing file: '{p}' (changed or deleted after the worker finished)"
            for p in sorted(mutated)
        ]
        coord.audit_logger.log_event(
            "blocked", task_id=task_id, workflow_id=wf_id, run_id=run_id,
            details={
                "reason": "verification_mutated_existing_files",
                "violations": mutation_violations,
                "restored_files": restored,
                "not_restored": not_restored,
            },
        )

    # New files: allowed paths and protected paths, as for the worker.
    allowed_paths = task.get("allowed_paths", []) or task.get("allowed_files", [])
    protected_paths = task.get("protected_paths", [])
    diff_post = coord.scope_checker.compute_diff(baseline)
    scope_post = coord.scope_checker.verify_scope(
        diff_post, allowed_paths=allowed_paths, protected_paths=protected_paths,
    )
    _, cache_failed = coord.quarantine.discard_cache_files(scope_post.get("cache_files", []), backup)
    block_on_cache_failures(scope_post, cache_failed)
    if not scope_post.get("in_scope", False):
        quarantined = coord.quarantine.quarantine_and_rollback(
            run_id=run_id, diff=diff_post, allowed_paths=allowed_paths,
            protected_paths=protected_paths, backup=backup,
        )
        out["quarantined"] = quarantined
        coord.audit_logger.log_event(
            "blocked", task_id=task_id, workflow_id=wf_id, run_id=run_id,
            details={
                "reason": "verification_mutated_out_of_scope",
                "violations": scope_post.get("violations", []),
                "quarantined_files": quarantined,
            },
        )
        diff_post = coord.scope_checker.compute_diff(baseline)
    block_on_state_changes(scope_post, state_changed, state_failed, "Verification command")
    if mutation_violations:
        scope_post["in_scope"] = False
        scope_post["violations"] = mutation_violations + list(scope_post.get("violations", []))

    all_passed = commands_passed and scope_post.get("in_scope", False)
    if all_passed:
        coord.audit_logger.log_event(
            "verification_passed", task_id=task_id, workflow_id=wf_id, run_id=run_id,
            details={"commands": [cr["command"] for cr in command_results]},
        )
    elif not commands_passed:
        coord.audit_logger.log_event(
            "blocked", task_id=task_id, workflow_id=wf_id, run_id=run_id,
            details={"reason": "verification_failed"},
        )
    out.update(all_passed=all_passed, scope_res=scope_post, diff=diff_post)
    return out


def block_on_cache_failures(scope_res: dict[str, Any], failed: dict[str, str]) -> None:
    """A cache file outside the scope that could not be removed stays in the tree: a violation."""
    if failed:
        scope_res["in_scope"] = False
        scope_res["violations"] = list(scope_res.get("violations", [])) + [
            f"Cache file outside allowed_paths could not be removed: '{p}' ({why})"
            for p, why in sorted(failed.items())
        ]


def _run_commands(
    runner: "TaskRunner", task: dict[str, Any], ver_commands: list[Any],
) -> tuple[list[dict[str, Any]], bool]:
    """Run the commands in order through the allow-list and the policy; stop at the first failure."""
    coord = runner.coord
    allowed_ver_cmds = runner._get_security_config().get("allowed_verification_commands")
    results: list[dict[str, Any]] = []
    for cmd in ver_commands:
        cmd_repr = cmd if isinstance(cmd, str) else " ".join(cmd)

        if allowed_ver_cmds and not runner._is_verification_command_allowed(cmd_repr, allowed_ver_cmds):
            msg = (
                f"Verification command '{cmd_repr}' is not allowed by "
                f"security.allowed_verification_commands: {allowed_ver_cmds}"
            )
            results.append({"command": cmd_repr, "exit_code": 1, "passed": False, "output_snippet": msg})
            return results, False

        is_valid, policy_msg = coord.policy_bridge.validate_verification_command(cmd)
        if not is_valid:
            results.append({"command": cmd_repr, "exit_code": 1, "passed": False, "output_snippet": policy_msg})
            return results, False

        cmd_timeout = runner._verification_timeout(task)
        v_res = runner.runner.run(
            command=runner._format_command(cmd), cwd=coord.root_dir, timeout_seconds=cmd_timeout,
        )
        passed = v_res.exit_code == 0 and v_res.status != "timed_out"
        snippet = (v_res.stdout + "\n" + v_res.stderr).strip()[:500]
        if v_res.status == "timed_out":
            snippet = f"Timed out after {cmd_timeout:g} s and was stopped. {snippet}".strip()[:500]
        results.append({
            "command": cmd_repr, "exit_code": v_res.exit_code, "passed": passed,
            "output_snippet": snippet or ("Passed" if passed else "Failed"),
        })
        if not passed:
            return results, False
    return results, True
