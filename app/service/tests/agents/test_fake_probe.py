"""Windows subprocess tests for the offline probe. No installed agent is used."""

import os
import socket
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

APP = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(APP / "fake"))
try:
    import probe
    from quota import spent, windows
finally:
    sys.path.pop(0)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(probe.offline())
        folder = TemporaryDirectory(prefix="NEXUS2 тест ")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_closed_proxy_reaches_child_and_rejects_connections(self):
        for agent in probe.PROGRAMS:
            with probe.launch(self.root, agent, ["proxy"]) as cli:
                cli.user("check")
                status, url = cli.finish()
                self.assertEqual(status, "completed")
                self.assertEqual(url, os.environ["HTTPS_PROXY"])
                endpoint = urlsplit(url)
                self.assertEqual(endpoint.hostname, "127.0.0.1")
                with self.assertRaises(ConnectionRefusedError):
                    socket.create_connection((endpoint.hostname, endpoint.port), timeout=4)

    def test_full_experiments(self):
        for agent, scenario, method in [
            ("claude", "native", "can_use_tool"),
            ("codex", "native", "item/commandExecution/requestApproval"),
        ]:
            with self.subTest(agent=agent):
                result = probe.experiment(agent, scenario)
                self.assertEqual(result["steer"], scenario)
                self.assertEqual(result["permission"], method)
                self.assertTrue(result["continued_after_no"])
                self.assertTrue(result["resumed"])
                self.assertEqual(result["stop"], "interrupted")
                self.assertTrue(result["cli_after_interrupt"])
                self.assertTrue(result["child_after_interrupt"])
                self.assertTrue(result["child_after_parent_exit"])
                self.assertEqual(result["remaining_after_cleanup"], 0)
                self.assertTrue(result["windows"])
                if agent == "codex":
                    values = {(w["group_id"], w["window"]): w["used"] for w in result["windows"]}
                    self.assertEqual(
                        values, {("alpha", "five_hour"): 0.24, ("alpha", "seven_day"): 0.5, ("beta", "five_hour"): 0.87}
                    )
                else:
                    self.assertEqual(result["windows"][0]["resets_at"], "2027-01-15T08:00:00Z")
                    self.assertIsNone(result["windows"][1]["used"])

    def test_steering_depends_on_turn_boundaries_not_program_name_or_replay(self):
        for agent in probe.PROGRAMS:
            for scenario in ("native", "after_turn", "none"):
                with (
                    self.subTest(agent=agent, scenario=scenario),
                    probe.launch(self.root, agent, ["permission"], steer=scenario) as cli,
                ):
                    result = probe.steering(cli)
                    self.assertEqual(result["steer"], scenario)
                    self.assertTrue(result["continued_after_no"])
                    self.assertIsNone(cli.quota())

    def test_wrong_permission_id_does_not_unlock_action(self):
        for agent in probe.PROGRAMS:
            with self.subTest(agent=agent), probe.launch(self.root, agent, ["permission"], steer="native") as cli:
                cli.user("before")
                key, _, _ = cli.permission()
                cli.deny("unrelated")
                cli.user("after", steer=True)
                cli.deny(key)
                self.assertEqual(cli.finish(), ("completed", "deny|after"))

    def test_session_memory_is_scoped_to_native_id(self):
        for agent in probe.PROGRAMS:
            saved = {}
            for _ in range(2):
                with probe.launch(self.root, agent, ["remember"]) as cli:
                    text = str(uuid4())
                    cli.user(text)
                    self.assertEqual(cli.finish(), ("completed", "saved"))
                    saved[cli.session] = text
            self.assertEqual(len(saved), 2)
            for sid, expected in saved.items():
                with probe.launch(self.root, agent, ["recall"], resume=sid) as cli:
                    cli.user("recall")
                    self.assertEqual(cli.finish(), ("completed", expected))

    def test_hang_can_be_killed_and_crash_is_observable(self):
        for agent in probe.PROGRAMS:
            with self.subTest(agent=agent), probe.launch(self.root, agent, ["hang"]) as cli:
                cli.user("hang")
                cli.until(lambda e: e.get("isReplay") or e.get("method") == "turn/started")
                self.assertIsNone(cli.process.poll())
                cli.process.kill()
                self.assertNotEqual(cli.process.wait(timeout=5), 0)
            with self.subTest(agent=agent), probe.launch(self.root, agent, ["crash"]) as cli:
                cli.user("crash")
                with self.assertRaises(EOFError):
                    cli.finish()
                self.assertEqual(cli.process.wait(timeout=5), 17)

    def test_tool_limit_and_utf8(self):
        for agent in probe.PROGRAMS:
            with self.subTest(agent=agent), probe.launch(self.root, agent, ["tool", "limit"]) as cli:
                text = 'Привет 👋\n"C:\\Мои проекты\\тест 1" & %PATH%'
                cli.user(text)
                self.assertEqual(cli.finish(), ("completed", text))
                if agent == "codex":
                    self.assertIn("turn/plan/updated", [e.get("method") for e in cli.observed])
                    exits = [
                        e["params"]["item"]["exitCode"]
                        for e in cli.observed
                        if e.get("method") == "item/completed" and e["params"]["item"]["type"] == "commandExecution"
                    ]
                    self.assertEqual(exits, [0])
                cli.user("limit")
                self.assertEqual(cli.finish()[0], "failed")
                if agent == "claude":
                    self.assertTrue(cli.observed[-1]["is_error"])
                    self.assertEqual(cli.observed[-2]["rate_limit_info"]["status"], "rejected")
                else:
                    error = cli.observed[-1]["params"]["turn"]["error"]
                    self.assertEqual(error["codexErrorInfo"], "usageLimitExceeded")

    def test_no_billing_or_user_key_environment(self):
        names = {
            "ANTHROPIC_API_KEY",
            "CODEX_API_KEY",
            "OPENAI_API_KEY",
            "NEXUS2_USER_KEY",
            "PYTHONPATH",
            "PATH",
            "GOOGLE_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
        }
        with patch.dict(os.environ, dict.fromkeys(names, "dummy")):
            self.assertFalse(names.intersection(probe.environment()))
            self.assertLessEqual(probe.environment().keys(), {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"})

    def test_unknown_is_distinct_from_zero(self):
        for bad in (None, True, "0", -1, 101, float("nan"), float("inf")):
            self.assertIsNone(spent({"usedPercent": bad}))
        self.assertEqual(spent({"remaining": 0.75}), 0.25)
        self.assertEqual(spent({"remainingPercent": 100}), 0)
        self.assertEqual(spent({"usedPercent": 100}), 1)
        single = windows("codex", {"rateLimits": {"primary": {"resetsAt": 10**32}}})
        self.assertEqual(
            single, [{"group_id": "default", "group": None, "window": "primary", "used": None, "resets_at": None}]
        )
        self.assertIsNone(windows("claude", {}))


if __name__ == "__main__":
    unittest.main()
