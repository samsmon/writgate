"""CLI handlers for audit record and append-only event trail.

Implements CLI commands:
- agentic audit show [--limit <n>] [--event <type>] [--task-id <id>] [--workflow-id <id>] [--allow-broken]

`audit show` verifies the HMAC chain and the run-summary anchors first. A broken chain
is reported with the first broken line and exit code 1; `--allow-broken` prints the
events anyway, with the failure under `data.chain`.
"""
from __future__ import annotations

import argparse
from typing import Any

from orchestrator.cli.envelope import EXIT_ERROR, EXIT_OK, emit_envelope
from orchestrator.core.coordinator import OrchestratorCoordinator


def handle_audit_show(args: argparse.Namespace, coord: OrchestratorCoordinator) -> None:
    chain = coord.audit_logger.chain_status()
    if not chain["ok"] and not getattr(args, "allow_broken", False):
        emit_envelope(
            ok=False,
            data={"chain": chain},
            error={"code": "AUDIT_CHAIN_BROKEN", "message": chain["error"], "line": chain.get("line")},
            exit_code=EXIT_ERROR,
        )
        return
    events = coord.audit_logger.get_events(
        limit=getattr(args, "limit", None),
        event_type=getattr(args, "event", None),
        task_id=getattr(args, "task_id", None),
        workflow_id=getattr(args, "workflow_id", None),
    )
    emit_envelope(
        ok=True,
        data={"count": len(events), "events": events, "chain": chain},
        exit_code=EXIT_OK,
    )


def register_audit_subparser(subparsers: argparse._SubParsersAction[Any]) -> None:
    p_aud = subparsers.add_parser("audit", help="Audit records and append-only event trail")
    aud_subs = p_aud.add_subparsers(dest="audit_action", required=True)

    p_show = aud_subs.add_parser("show", help="Show audit events")
    p_show.add_argument("--limit", type=int, default=50, help="Maximum number of events to show")
    p_show.add_argument("--event", help="Filter by event type")
    p_show.add_argument("--task-id", help="Filter by task ID")
    p_show.add_argument("--workflow-id", help="Filter by workflow ID")
    p_show.add_argument("--allow-broken", action="store_true",
                        help="Print events even when the audit chain does not verify")
