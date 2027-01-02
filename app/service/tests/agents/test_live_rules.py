"""Offline checks of the manual script. No subprocess, login, network or CLI discovery."""

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "fake"))
try:
    import live_probe as live
    from probe import offline
finally:
    del sys.path[:2]


class Rules(unittest.TestCase):
    def setUp(self):
        self.enterContext(offline())
        self.enterContext(patch.object(live.subprocess, "Popen", side_effect=AssertionError("no CLI")))
        self.enterContext(patch.object(live.shutil, "which", side_effect=AssertionError("no discovery")))

    def test_fail_closed(self):
        account = dict(loggedIn=True, authMethod="claude.ai", subscriptionType="pro")
        self.assertTrue(live.paid_claude(account))
        for bad in [
            dict(subscriptionType=None),
            dict(authMethod="oauth_token"),
            dict(apiKeySource="env"),
            dict(authMethod="api_key"),
            dict(loggedIn=False),
        ]:
            self.assertFalse(live.paid_claude(account | bad))
        self.assertTrue(live.paid_codex(dict(type="chatgpt", planType="plus")))
        for bad in [{}, dict(type="apiKey", planType="plus"), dict(type="chatgpt", planType="free")]:
            self.assertFalse(live.paid_codex(bad))

    def test_explicit_approval_only(self):
        with patch.object(sys, "argv", ["live_probe.py"]), patch("builtins.print"):
            self.assertEqual(live.main(), 2)
        with (
            patch.object(sys, "argv", ["live_probe.py", live.APPROVAL]),
            patch("builtins.print"),
            patch.dict(os.environ, CI="1"),
        ):
            self.assertEqual(live.main(), 2)

    def test_model_and_spend(self):
        model = dict(model="gpt-test", isDefault=True, supportedReasoningEfforts=[{"reasoningEffort": "low"}])
        self.assertEqual(live.chosen([model]), "gpt-test")
        with self.assertRaises(live.Halt):
            live.chosen([model | {"supportedReasoningEfforts": []}])
        self.assertEqual(live.tokens({"totalTokens": 43, "private": "no", "cost": 57}), {"totalTokens": 43})
        with self.assertRaises(live.Halt):
            live.Run("claude").rate({"isUsingOverage": True})

    def test_classify_ack_and_turn_boundaries(self):
        self.assertEqual(live.timing(1, 3, None, 5), "unobserved")
        self.assertEqual(live.timing(1, 3, 2, 5), "during_command")
        self.assertEqual(live.timing(1, 3, 4, 5), "after_command_same_turn")
        self.assertEqual(live.timing(1, 3, 6, 5), "after_turn")
        trial = live.Run("claude")
        trial.phase_start("first")
        trial.event(1.2, {"type": "user", "isReplay": True, "message": {"content": trial.marker}})
        self.assertEqual(trial.stats["accepted"], 1.2)
        self.assertIsNone(trial.stats["used"])
        trial.event(
            2,
            {
                "type": "assistant",
                "message": {"model": "claude-sonnet-test", "content": [{"type": "text", "text": trial.marker}]},
            },
        )
        self.assertEqual(trial.stats["used"], 2)

    def test_public_windows_preserve_groups_without_ids(self):
        trial = live.Run("codex")
        trial.rate(
            {
                "rateLimitsByLimitId": {
                    "private-A": {"primary": {"windowDurationMins": 300, "usedPercent": 35}},
                    "private-B": {"primary": {"windowDurationMins": 300, "usedPercent": None}},
                }
            }
        )
        self.assertEqual(trial.stats["limits"], {"group1/five_hour": 0.35, "group2/five_hour": None})

    def test_approval_is_exact_and_denial_is_checked(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for agent in ("claude", "codex"):
            trial = live.Run(agent)
            trial.target = root / agent
            trial.write = Mock()
            trial.publish = Mock()
            trial.phase_start("first")
            with self.assertRaises(live.Halt):
                trial.permission("id", live.wait_command("first") + " extra", None, "test")
            trial.write.assert_not_called()
            trial.permission("id", live.wait_command("first"), None, "test")
            with self.assertRaises(live.Halt):
                trial.permission("id", live.wait_command("first"), None, "test")
            trial.phase_start("deny")
            trial.permission("id", None, str(trial.target), "test")
            call = trial.write.call_args.kwargs
            if trial.claude:
                self.assertEqual(call["response"]["response"]["behavior"], "deny")
            else:
                self.assertEqual(call["result"]["decision"], "decline")
            trial.target.touch()
            with self.assertRaisesRegex(live.Halt, "file_created"):
                trial.step()

    def test_cap_across_restart_including_steering(self):
        for agent in ("claude", "codex"):
            trial = live.Run(agent)
            trial.write = Mock()
            trial.rpc = Mock(return_value={"turn": {"id": "t"}})
            trial.publish = Mock()
            for phase in ("first", "deny", "stop"):
                trial.phase_start(phase)
                trial.message("one")
                if phase == "first":
                    trial.message("two", steer=True)
            with self.assertRaisesRegex(live.Halt, "message_cap"):
                trial.message("fifth")
            self.assertEqual(trial.write.call_count + trial.rpc.call_count, 4)
