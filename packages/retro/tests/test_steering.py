import json
import unittest

import support
from support import DAY, END, assistant, human, tool_error

from retro import cli, steering

CLASS_CASES = [
    ("no, that is not what I asked for", (), False, "steer"),
    ("Stop. Do not touch the schema", (), False, "steer"),
    ("why did you rename the module", (), False, "steer"),
    ("I already told you to use the shared helper", (), False, "steer"),
    ("you forgot the migration again", (), False, "steer"),
    ("revert that", (), False, "steer"),
    ("let's switch to the other approach", (), False, "steer"),
    ("the build seems to hang", (), False, "steer"),
    ("try again", (), False, "steer"),
    ("compare the two reports for the billing service", (
        "please compare the two reports for the billing service",), False, "steer"),
    ("yes", (), False, "ack"),
    ("approved, ship it", (), False, "ack"),
    ("looks good, thanks", (), False, "ack"),
    ("approved", (), True, "unblock"),
    ("yes do it", (), True, "unblock"),
    ("no, do not", (), True, "steer"),
    ("add a timeout to the fetch and log each attempt", (), False, "ask"),
    ("what does the scheduler do when the queue is empty?", (), False, "ask"),
    ("now open the pull request", (), False, "ask"),
    ("check the numbers again after the next run", (), False, "ask"),
    ("yes the other one, but only for the staging environment and after the migration", (), False,
     "ask"),
]


def labelled(count, text="no, that is not what I asked for", label="steer"):
    return "\n".join(json.dumps({"text": text, "label": label}) for _ in range(count))


class ClassifierTest(unittest.TestCase):
    def test_every_class_is_pinned_two_sided(self):
        for text, earlier, blocked, want in CLASS_CASES:
            self.assertEqual(steering.classify_turn(text, earlier, blocked), want, text)

    def test_a_short_approval_is_an_unblock_only_right_after_a_tool_block(self):
        self.assertEqual(steering.classify_turn("approved", (), True), "unblock")
        self.assertEqual(steering.classify_turn("approved", (), False), "ack")

    def test_blocked_results_are_recognised(self):
        self.assertTrue(steering.blocked_by("the user doesn't want to proceed with this tool use"))
        self.assertFalse(steering.blocked_by("exit status 1"))


class CountsTest(unittest.TestCase):
    def session(self, classes, origin="interactive", missing=0):
        return {"origin": origin, "turns": [{"epoch": 1.0, "class": c} for c in classes],
                "turns_without_origin": missing}

    def test_steers_per_task_counts_interactive_sessions_with_a_turn(self):
        got = steering.counts([self.session(["steer", "ask"]), self.session(["ack"]),
                               self.session([]), self.session(["steer"], origin="unattended")])
        self.assertEqual((got["tasks"], got["steer"], got["steers_per_task_pct"]), (2, 1, 50))
        self.assertEqual(got["excluded_non_interactive_sessions"], 1)

    def test_a_window_where_no_turn_carries_an_origin_is_unmeasured_not_zero(self):
        got = steering.counts([self.session(["ask", "steer"], missing=2)])
        self.assertEqual((got["status"], got["steers_per_task_pct"]), ("UNMEASURED", -1))

    def test_some_turns_without_an_origin_still_measure(self):
        self.assertEqual(steering.counts([self.session(["ask", "steer"], missing=1)])["status"],
                         "MEASURED")

    def test_no_operator_task_is_n_a_not_zero(self):
        self.assertEqual(steering.counts([self.session([])])["steers_per_task_pct"], -1)


class AccuracyTest(support.Workspace):
    def labels(self, text):
        path = self.base / "labels.jsonl"
        path.write_text(text)
        return str(path)

    def accuracy(self, text=None, **steer):
        steer = dict(steer, labels=self.labels(text)) if text is not None else steer
        return steering.accuracy(self.config(steering=steer))

    def test_without_labels_the_measure_is_indicative(self):
        got = self.accuracy()
        self.assertEqual((got["status"], got["headline"]), ("UNSCORED", False))
        self.assertIn("(indicative)", steering.short({"status": "MEASURED",
                                                      "steers_per_task_pct": 50}, got))

    def test_labels_that_clear_the_gate_make_it_a_headline(self):
        got = self.accuracy(labelled(9))
        self.assertEqual((got["precision"], got["recall"], got["headline"]), (1.0, 1.0, True))
        self.assertNotIn("indicative", steering.short({"status": "MEASURED",
                                                       "steers_per_task_pct": 50}, got))

    def test_too_few_true_steers_stays_indicative_whatever_the_ratios(self):
        self.assertFalse(self.accuracy(labelled(3))["headline"])

    def test_a_missed_steer_lowers_recall_below_the_gate(self):
        text = labelled(9) + "\n" + labelled(9, "this needs another look at the cache", "steer")
        got = self.accuracy(text)
        self.assertEqual((got["recall"], got["headline"]), (0.5, False))

    def test_a_false_steer_lowers_precision_below_the_gate(self):
        got = self.accuracy(labelled(9) + "\n" + labelled(9, "stop the clock for a moment", "ask"))
        self.assertEqual((got["precision"], got["headline"]), (0.5, False))

    def test_a_malformed_or_missing_labels_file_never_scores_a_headline(self):
        self.assertEqual(self.accuracy("not json\n")["status"], "UNSCORED")
        self.assertEqual(self.accuracy(labelled(1, "x", "other"))["status"], "UNSCORED")
        self.assertEqual(self.accuracy(labels=str(self.base / "absent"))["status"], "UNSCORED")

    def test_the_gate_is_configurable_and_read_before_the_data(self):
        got = self.accuracy(labelled(3), min_true_steers=2)
        self.assertTrue(got["headline"])
        self.assertEqual(got["gate"]["min_true_steers"], 2)

    def test_the_check_command_exits_nonzero_below_the_gate(self):
        cfg_path = self.base / "config.json"
        self.config()
        below, above = self.labels(labelled(3)), self.base / "above.jsonl"
        above.write_text(labelled(9))
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            codes = [cli.main(["--config", str(cfg_path), "steering-check", "--labels", p])
                     for p in (below, str(above))]
        self.assertEqual(codes, [1, 0])


class SourceTest(support.Workspace):
    def run_window(self, lines, **cfg):
        self.session("a", lines)
        _, outdir = self.collect(self.config(**cfg))
        return self.manifest(outdir)

    def test_the_run_reports_steering_marked_indicative_with_no_labels(self):
        manifest = self.run_window([human(END - 7200, "add a timeout to the fetch call"),
                                    assistant(END - 7190, tools=6),
                                    human(END - 7100, "no, that is not what I asked for")])
        entry = manifest["sources"]["steering"]
        self.assertEqual(entry["window"]["steer"], 1)
        self.assertIn("[indicative", entry["headline_line"])
        self.assertIn("(indicative)", entry["short"])
        self.assertIn("steers_per_task_pct", manifest["indicative_metrics"])

    def test_launcher_prompts_are_not_operator_turns_for_steering(self):
        manifest = self.run_window(
            [human(END - 7200, "LAUNCH read the brief and carry it out"),
             human(END - 7100, "no, that is not what I asked for")],
            launcher_prompt_regex="^LAUNCH")
        window = manifest["sources"]["steering"]["window"]
        self.assertEqual((window["turns"], window["steer"]), (1, 1))

    def test_queued_and_injected_records_are_not_steering_turns(self):
        manifest = self.run_window([
            human(END - 7200, "add a timeout to the fetch call"),
            support.human_blocks(END - 7190, ["<system-reminder>x</system-reminder>"]),
            human(END - 7180, "injected text", isMeta=True),
            human(END - 7170, "typed by a hook", promptSource="hook"),
            support.queued(END - 7160, "no, that is wrong"),
            support.queued(END - 7150, "no, that is wrong", kind="task-notification")])
        window = manifest["sources"]["steering"]["window"]
        self.assertEqual((window["turns"], window["steer"]), (2, 1))

    def test_a_blocked_tool_makes_the_next_approval_an_unblock(self):
        manifest = self.run_window([
            human(END - 7200, "add a timeout to the fetch call"),
            assistant(END - 7190, tools=1),
            tool_error(END - 7180, text="blocked by policy"),
            human(END - 7170, "approved")])
        self.assertEqual(manifest["sources"]["steering"]["window"]["unblock"], 1)

    def test_an_expectation_on_an_indicative_metric_scores_unmeasured_not_pass(self):
        previous = self.output / "retro-2026-02-22"
        previous.mkdir(parents=True)
        (previous / "SYNTHESIS.md").write_text(
            "week " * 200 + "\n## Pre-registered expectations for next retro\n"
            "- T1 · `steers_per_task_pct` `<= 100` — any\n")
        (previous / "TASKS.md").write_text("board\n")
        (previous / "OUTCOME-OK").write_text("x")
        self.session("a", [human(END - 7200, "add a timeout"), assistant(END - 7190, tools=6)])
        self.seed_sessions(1)
        _, outdir = self.collect(self.config(), kind="weekly")
        results = self.manifest(outdir)["previous_retro"]["expectations"]["results"]
        self.assertEqual([r["verdict"] for r in results], ["UNMEASURED"])
        self.assertIn("indicative", results[0]["why"])

    def test_turn_text_never_reaches_the_manifest(self):
        manifest = self.run_window([human(END - 7200, "no, ZZ-PLANTED-TEXT is wrong")])
        self.assertNotIn("ZZ-PLANTED-TEXT", json.dumps(manifest["sources"]["steering"]))

    def test_a_disabled_source_scores_every_metric_unmeasured(self):
        manifest = self.run_window([human(END - 7200, "add a timeout")], steering={"enabled": False})
        self.assertEqual(manifest["sources"]["steering"]["status"], "DISABLED")
        self.assertEqual(manifest["metrics"]["steers_per_task_pct"], -1)

    def test_old_transcripts_without_an_origin_field_read_unmeasured_and_alert(self):
        bare = [json.dumps({"type": "user", "timestamp": support.stamp(END - 7200),
                            "message": {"role": "user", "content": "add a timeout"}})]
        manifest = self.run_window(bare)
        self.assertEqual(manifest["sources"]["steering"]["status"], "UNMEASURED")
        self.assertIn("steering_unmeasured", manifest["alert_known_reasons"])
        self.assertEqual(manifest["metrics"]["steers_per_task_pct"], -1)


if __name__ == "__main__":
    unittest.main()
