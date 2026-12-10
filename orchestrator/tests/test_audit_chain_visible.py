"""Regression tests: tampering with the audit log is visible to the operator.

The HMAC chain (`orchestrator/governance/integrity.py`) was checked only when a
dependent task's readiness was computed, so `audit show` printed an edited, corrupted
or truncated log without an error and `doctor` had no audit check. Deleting the newest
entries left no trace because the chain had no anchor. These tests cover:
- `audit show` verifies the chain and fails with the first broken line;
  `--allow-broken` still prints the events
- `doctor` reports an `audit_chain` check
- run summaries carry a keyed anchor (signed entry count and last MAC), so cutting
  entries off the end of the log, or deleting it, is detected
- an unsigned legacy prefix keeps working
"""
import io
import json
from contextlib import redirect_stdout
from types import SimpleNamespace

from orchestrator.cli import audit_cmd, main as cli_main
from orchestrator.governance import integrity
from orchestrator.tests.test_integrity import T1, _Workflow


def _envelope(fn, *args) -> tuple[int, dict]:
    buf, code = io.StringIO(), None
    with redirect_stdout(buf):
        try:
            fn(*args)
        except SystemExit as exc:
            code = exc.code
    return code, json.loads(buf.getvalue())


class _Audit(_Workflow):
    def lines(self) -> list[str]:
        return self.events_file.read_text(encoding="utf-8").splitlines()

    def write_lines(self, lines: list[str]) -> None:
        self.events_file.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    def show(self, **kw) -> tuple[int, dict]:
        args = SimpleNamespace(limit=None, event=None, task_id=None, workflow_id=None, **kw)
        return _envelope(audit_cmd.handle_audit_show, args, self.coord)

    def doctor_check(self) -> tuple[bool, dict]:
        _, env = _envelope(cli_main.handle_doctor, SimpleNamespace(), self.coord)
        checks = {c["name"]: c for c in env["data"]["checks"]}
        self.assertIn("audit_chain", checks)
        return env["ok"], checks["audit_chain"]

    def summary(self) -> dict:
        (path,) = (self.agentic / "runs").glob("run-*.json")
        return json.loads(path.read_text(encoding="utf-8"))


class TestAuditShowVerifies(_Audit):
    def test_intact_log_is_shown(self) -> None:
        self.runner.run_task(T1)
        code, env = self.show()
        self.assertEqual(code, 0)
        self.assertTrue(env["ok"])
        self.assertTrue(env["data"]["chain"]["ok"])
        self.assertGreater(env["data"]["count"], 0)

    def test_edited_entry_fails_with_line(self) -> None:
        self.runner.run_task(T1)
        lines = self.lines()
        obj = json.loads(lines[2])
        obj["details"] = {"note": "edited"}
        lines[2] = json.dumps(obj)
        self.write_lines(lines)
        code, env = self.show()
        self.assertNotEqual(code, 0)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "AUDIT_CHAIN_BROKEN")
        self.assertEqual(env["error"]["line"], 3)

    def test_deleted_entry_fails(self) -> None:
        self.runner.run_task(T1)
        lines = self.lines()
        del lines[3]
        self.write_lines(lines)
        code, env = self.show()
        self.assertNotEqual(code, 0)
        self.assertEqual(env["error"]["line"], 4)

    def test_corrupt_line_fails(self) -> None:
        self.runner.run_task(T1)
        lines = self.lines()
        lines[0] = '{"event": "truncated'
        self.write_lines(lines)
        code, env = self.show()
        self.assertNotEqual(code, 0)
        self.assertEqual(env["error"]["line"], 1)

    def test_allow_broken_prints_events(self) -> None:
        self.runner.run_task(T1)
        lines = self.lines()
        del lines[3]
        self.write_lines(lines)
        code, env = self.show(allow_broken=True)
        self.assertEqual(code, 0)
        self.assertFalse(env["data"]["chain"]["ok"])
        self.assertEqual(env["data"]["chain"]["line"], 4)
        self.assertEqual(env["data"]["count"], len(lines))

    def test_unsigned_legacy_prefix_still_shown(self) -> None:
        self.runner.run_task(T1)
        legacy = json.dumps({"timestamp": "2026-01-01T00:00:00+00:00", "event": "submitted",
                             "task_id": None, "workflow_id": "wf-old", "run_id": None, "details": {}})
        self.write_lines([legacy, legacy] + self.lines())
        code, env = self.show()
        self.assertEqual(code, 0, env)
        self.assertTrue(env["data"]["chain"]["ok"])


class TestDoctorAuditCheck(_Audit):
    def test_intact_log_passes(self) -> None:
        self.runner.run_task(T1)
        ok, check = self.doctor_check()
        self.assertTrue(check["ok"], check)

    def test_broken_log_fails_doctor(self) -> None:
        self.runner.run_task(T1)
        lines = self.lines()
        del lines[3]
        self.write_lines(lines)
        ok, check = self.doctor_check()
        self.assertFalse(check["ok"])
        self.assertFalse(ok)
        self.assertIn("line 4", check["details"])


class TestTruncationAnchor(_Audit):
    def test_run_summary_carries_anchor(self) -> None:
        self.runner.run_task(T1)
        anchor = self.summary()["audit_anchor"]
        signed = [json.loads(line) for line in self.lines()]
        self.assertLessEqual(anchor["count"], len(signed))
        self.assertEqual(signed[anchor["count"] - 1]["mac"], anchor["mac"])

    def test_cut_tail_is_detected(self) -> None:
        self.runner.run_task(T1)
        count = self.summary()["audit_anchor"]["count"]
        self.write_lines(self.lines()[: count - 1])
        code, env = self.show()
        self.assertNotEqual(code, 0)
        self.assertIn("truncated", env["error"]["message"])
        ok, check = self.doctor_check()
        self.assertFalse(check["ok"])

    def test_deleted_log_is_detected(self) -> None:
        self.runner.run_task(T1)
        self.events_file.unlink()
        code, env = self.show()
        self.assertNotEqual(code, 0)
        self.assertIn("truncated", env["error"]["message"])

    def test_forged_anchor_is_detected(self) -> None:
        self.runner.run_task(T1)
        path = next(p for p in (self.agentic / "runs").glob("run-*.json"))
        data = json.loads(path.read_text(encoding="utf-8"))
        data["audit_anchor"]["count"] = 1
        path.write_text(json.dumps(data), encoding="utf-8")
        code, env = self.show()
        self.assertNotEqual(code, 0)
        self.assertIn("anchor", env["error"]["message"])

    def test_cut_tail_blocks_dependents(self) -> None:
        self.runner.run_task(T1)
        count = self.summary()["audit_anchor"]["count"]
        self.write_lines(self.lines()[: count - 1])
        with self.assertRaises(integrity.IntegrityError):
            integrity.attested_workflow_tasks(self.coord.task_manager, self.coord.audit_logger,
                                              self.plan["workflow_id"])

    def test_summary_without_anchor_still_accepted(self) -> None:
        self.runner.run_task(T1)
        path = next(p for p in (self.agentic / "runs").glob("run-*.json"))
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["audit_anchor"]
        path.write_text(json.dumps(data), encoding="utf-8")
        code, env = self.show()
        self.assertEqual(code, 0, env)
