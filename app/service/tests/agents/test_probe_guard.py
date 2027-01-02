"""Exercise the kill switch with inert Python processes. Never import a live entry point."""

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "fake"))
try:
    import probe_guard as guard
    from probe import offline
finally:
    del sys.path[:2]


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(offline())

    def test_message_and_time_limits(self):
        budget = guard.Budget()
        for _ in range(4):
            budget.charge()
        with self.assertRaisesRegex(guard.Halt, "message_cap"):
            budget.charge()
        with patch.object(guard, "monotonic", return_value=0):
            budget = guard.Budget()
        with patch.object(guard, "monotonic", return_value=300), self.assertRaisesRegex(guard.Halt, "timeout"):
            budget.charge()

    def test_billing_excluded(self):
        self.assertFalse(guard.BILLING_ENV & guard.ALLOWED)
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", guard.clean())

    def test_watchdog_kills_worker_and_descendant(self):
        with TemporaryDirectory(prefix="проба 1 ") as folder:
            path = Path(folder) / "dummy.py"
            path.write_text(
                """
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from probe_guard import gated
gated()
assert os.environ["HTTPS_PROXY"].startswith("http://127.0.0.1:")
child = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), "-I", "-S", "-c", "import time; time.sleep(10)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=subprocess.DETACHED_PROCESS)
print('{"status":"running","ready":true}', flush=True)
time.sleep(10)
""",
                encoding="utf-8",
            )
            command = guard.isolated(path, str(Path(guard.__file__).parent))
            result = guard.supervise(command, folder, seconds=2, offline=True)
            self.assertEqual(result["status"], "timeout")
            self.assertTrue(result["ready"])
            self.assertEqual(result["processes"]["at_stop"], 1)
            self.assertEqual(result["processes"]["still_alive"], 0)
            self.assertLess(result["processes"]["observed_seconds"], 5)
            self.assertNotIn(folder, json.dumps(result))
