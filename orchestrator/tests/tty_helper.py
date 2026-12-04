"""Test helper: make the approval gate see a person at a terminal.

Approval commands refuse to run unless stdin is a real terminal, and the test runner
has none (CI included). Tests that approve tasks call `person_at_terminal(self)` in setUp.
Tests of the refusal itself patch `_stdin_is_tty` to False on their own.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch


def person_at_terminal(case: unittest.TestCase) -> None:
    patcher = patch("orchestrator.governance.approval._stdin_is_tty", return_value=True)
    patcher.start()
    case.addCleanup(patcher.stop)
