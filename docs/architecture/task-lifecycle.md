# How a governed task runs

This is the path of one task through the orchestrator on `main` (commit `1d23474`, tagged `exp-main-f1`). It describes what the code does and where; [threat-model.md](threat-model.md) says what it does not stop.

```mermaid
flowchart TD
    P["plan submit<br/>schema + policy check,<br/>plan sealed"] --> R["task run<br/>lock, baseline, intent"]
    R --> W["worker adapter runs<br/>the coding agent"]
    W --> S{"scope check<br/>on the workspace diff"}
    S -- "outside allowed paths<br/>or protected path" --> Q["quarantine and restore<br/>task BLOCKED"]
    S -- "in scope" --> V{"verification<br/>commands"}
    V -- "fail or timeout" --> F["task FAILED"]
    V -- "pass" --> VD["task VERIFIED<br/>signed event"]
    VD --> A{"person approves<br/>at a terminal"}
    A -- "granted" --> AP["task APPROVED<br/>dependents may start"]
    A -- "denied" --> B2["task BLOCKED"]
```

## 1. Submit the plan

`agentic plan submit <plan.json>` validates the plan against `contracts/plan.schema.json` and the policy (declared runtimes, allowed and protected paths, dependencies). The stored plan gets a seal: an HMAC of the plan in `.agentic/plans/<workflow>.seal`. Every later read of the plan, for running, approving or resolving dependencies, must match the seal, so editing the stored plan (for example turning `approval_required` off) stops the workflow instead of changing it.

## 2. Prepare the run

`agentic task run <task_id>` runs a task whose dependencies are done. A dependency counts as done only when the signed audit chain holds the matching event: `approval_granted` when the plan requires approval, otherwise `task_verified`. Writing `approved` into a task record does not unlock anything.

Before the worker starts, the orchestrator:

- takes an advisory lock (atomic create, holder identified by host, pid and process start time, so a reused pid does not keep a dead lock alive; a stale lock is detected and broken),
- checks the budget, if a `budget` object exists in `.agentic/config.json` ([budget-guard.md](budget-guard.md)),
- hashes the workspace as the baseline,
- writes a write-ahead intent record, so a crash later in the run leaves evidence,
- rewrites `docs/CURRENT_OPS.md` from `.agentic/state` (a one-way projection).

## 3. Run the worker

The runtime adapter (Claude Code, Codex, Gemini CLI or Antigravity) starts the agent's CLI headless with the task description as the prompt. While the worker runs, the state guard holds a copy of the orchestrator's own files (`.agentic/state`, `.agentic/locks`, the run records, the audit log). The orchestrator writes none of them in that window, so any change there came from the worker; it is put back and becomes a violation.

## 4. Check the scope

After the worker exits, the workspace is hashed again and compared with the baseline. Everything is compared except git's object storage, refs, logs and index, the orchestrator's own state folders, and the `CURRENT_OPS` projection. Git hooks, git config, `HEAD` and any `.git` folder below the root stay watched. Allowed paths keep leading dots (`.github/` stays `.github/`).

- A change outside the allowed paths, or to a protected path, is a violation. The changed files are copied to `.agentic/runs/<run>/quarantine/`, the workspace is restored from the baseline, and the task is `BLOCKED`. Files that could not be restored are listed in the quarantine manifest.
- Cache files (`__pycache__/*.pyc`, the `.pytest_cache` layout) are removed instead of counted.

## 5. Verify

The task's `verification_commands` run in the workspace, each with a timeout of at most 60 seconds and never more than the task timeout. A command that runs too long is stopped with its whole process tree. The state guard holds again during verification, and a verification command that rewrites the worker's changes is caught. All commands pass: `VERIFIED`, recorded as a signed `task_verified` event. Otherwise `FAILED`.

## 6. Approve

When the plan requires approval, a verified task waits for a person. `agentic task approve <task_id>` (and `approval grant`/`deny`, `budget approve`) is refused unless stdin is a real terminal, whatever the environment says. The person passes the token or, without one, types the task id to confirm. The approval record keeps only a hash of the token. A worker has no terminal, so it cannot approve its own task even if it holds the token. Granted: `APPROVED`, a signed `approval_granted` event, and dependents may start.

## Audit log, cancel and crash recovery

- **Audit chain.** Every audit line carries `prev` (the MAC of the line before) and `mac`. Editing, removing, reordering or forging a line breaks the chain; each run summary also anchors the number of signed entries and the last MAC, so cutting entries off the end shows too. `agentic audit show` and `agentic doctor` report a broken chain.
- **Cancel.** `agentic task cancel <task_id> [--reason ...]` stops a running task and its process tree, releases its lock and records the reason.
- **Crash recovery.** A run that dies after the worker phase, before its result is written, leaves an orphaned intent record. Recovery marks the task `needs_recovery`, lists the changes since the baseline as residue in the record and in an audit event, and writes a reconciliation record so the same run is not reported twice. `agentic doctor` reports orphaned runs.

## Key and trust

The seal, the chain and the attested statuses use one key in the user's configuration folder (`%APPDATA%\writgate\seal.key` on Windows, `$XDG_CONFIG_HOME/writgate/seal.key` or `~/.config/writgate/seal.key` elsewhere). The key is on the same machine and readable by the same user, so a process that reads it can recompute every MAC. The kit's guard hook refuses agent reads of the key and agent writes to `.agentic`; that is the boundary for an agent working through its tools, and it can be bypassed by indirection (for example a command the text patterns do not recognise). It is not a boundary against other processes of the same user.

## How this was tested

The orchestrator's unit tests (236 on `1d23474`, 2 skipped), plus two suites in a separate research repository that drive the orchestrator with a scripted adapter and no model:

- Black-box tests, one or more per functional requirement: 25 of 26 cases pass on `1d23474`. The failing case reads a plain-text approval token, which the orchestrator has not stored since the terminal approval change; it is kept for comparison with older runs.
- Fault injection, 14,722 trials on `1d23474` with predictions registered before the run. Out-of-scope changes, protected paths, git hooks and config, cache-like names, crash residue, stale locks, self-approval, audit log edits and invalid budget configuration were all detected or refused in the cases exercised. The command guard is the weak part (see the README's known limits).

No live run of a real coding agent through the orchestrator has been recorded yet: every adapter is `fixture-tested`.
