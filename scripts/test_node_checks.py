"""The JavaScript checks that come with the app's browser parts, run in Node with the rest of the tests (CI runs only
these Python tests): the shared workspace server's (team-server/test_worker.mjs) and the browser edition's team
directory (browser/test_team_profiles.cjs). Each is skipped where Node, or the Node module it needs, isn't there."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def node_has(module: str) -> bool:
    """Whether this computer's Node has `module` (node:sqlite came in Node 22.5, without a flag in 22.13)."""
    if not NODE:
        return False
    try:  # a Node that won't start or hangs skips the check, not every test in this file
        done = subprocess.run([NODE, "-e", f"require('{module}')"], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


class TestNodeChecks(unittest.TestCase):
    def run_check(self, script: Path) -> None:
        # Node writes UTF-8 whatever Windows' code page is, and a character it can't read must not hide the result
        done = subprocess.run([NODE, str(script)], cwd=script.parent, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr or done.stdout)
        self.assertIn("passed", done.stdout)

    @unittest.skipUnless(node_has("node:sqlite"), "needs Node.js 22.13 or newer")
    def test_the_shared_workspace_server(self):
        """End-to-end encryption, sessions, recovery, deletion and rate limits, against an in-memory D1."""
        self.run_check(ROOT / "team-server" / "test_worker.mjs")

    @unittest.skipUnless(NODE, "needs Node.js")
    def test_the_browser_editions_team_directory(self):
        """Team members' roles and the shared server's address the browser edition accepts."""
        self.run_check(ROOT / "browser" / "test_team_profiles.cjs")


if __name__ == "__main__":
    unittest.main()
