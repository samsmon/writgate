"""Test suite for orchestrator."""
import tempfile
from pathlib import Path

from orchestrator.governance import integrity

# Keep test runs away from the user's real seal key.
integrity.KEY_FILE = Path(tempfile.mkdtemp(prefix="wg-test-key-")) / "seal.key"
