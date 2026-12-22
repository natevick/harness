import unittest
from unittest import mock

import support

from retro import adapters, collect, joblogs, prfeedback, selftest


class SelfTestTest(support.Workspace):
    def test_the_shipped_detectors_pass_their_own_fixtures(self):
        self.assertEqual(selftest.run(), [])

    def test_a_broken_human_turn_detector_is_caught(self):
        with mock.patch.object(adapters, "NOT_HUMAN", adapters.re.compile(r"^never-matches$")):
            self.assertTrue(any("hook" in f for f in selftest.run()))

    def test_a_benign_success_line_counted_as_failure_is_caught(self):
        with mock.patch.object(joblogs, "BENIGN", joblogs.re.compile(r"^never-matches$")):
            self.assertTrue(any("is_failure_line" in f for f in selftest.run()))

    def test_a_trust_boundary_that_trusts_strangers_is_caught(self):
        with mock.patch.object(prfeedback, "TRUSTED_ASSOCIATIONS", ("OWNER", "MEMBER", "NONE")):
            self.assertTrue(any("body_trusted" in f for f in selftest.run()))

    def test_a_marker_detector_that_counts_assistant_prose_is_caught(self):
        original = adapters.ClaudeCode.event

        def as_system(self, line):
            event = original(self, line)
            return dict(event, role="system" if event["role"] == "assistant" else event["role"])

        with mock.patch.object(adapters.ClaudeCode, "event", as_system):
            self.assertTrue(any("marker fires" in f for f in selftest.run()))

    def test_the_collector_refuses_to_run_when_the_self_test_fails(self):
        self.seed_sessions(1)
        with mock.patch.object(collect.selftest, "run", return_value=["detector x is broken"]):
            with self.assertRaises(RuntimeError) as raised:
                self.collect(self.config())
        self.assertIn("detector x is broken", str(raised.exception))
        self.assertFalse(list(self.output.glob("retro-*/manifest.json")))
        self.assertTrue(list(self.output.glob("retro-*/COLLECTOR-CRASHED.md")))


if __name__ == "__main__":
    unittest.main()
