"""Restricted governed mini-SWE broker: the path the donor does not expose for fixtures.

The donor's restricted broker is an inline closure, so there is no donor output to compare with. This test checks
its behaviour directly: it refuses a missing workspace, and a command outside the allowlist is denied without running.
The denied command would create a marker file if it ran, so the marker's absence is the evidence that nothing ran.
"""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smag_rex.mini_swe_adapter import _restricted_command_broker


def _broker(allowed=()):
    return _restricted_command_broker(
        allowed_commands=list(allowed),
        command_timeout_ms=5000,
        boundary_environment=None,
        sensitive_environment_keys=None,
    )


class RestrictedGovernedBrokerTest(unittest.TestCase):
    def test_missing_workspace_is_refused(self):
        with self.assertRaises(TypeError) as ctx:
            asyncio.run(_broker()({"command": "ls", "workspaceRoot": "  "}))
        self.assertEqual(str(ctx.exception), "restricted mini-swe broker requires active SMAG staging workspace")

    def test_command_outside_allowlist_is_denied_and_never_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "marker.txt"
            request = {"command": f"touch {marker.name}", "workspaceRoot": tmp, "cwd": ".", "policy": {}}
            result = asyncio.run(_broker(allowed=["ls"])(request))
            self.assertFalse(result.get("ok"), result)
            self.assertFalse(marker.exists(), "a denied command must not run")


if __name__ == "__main__":
    unittest.main()
