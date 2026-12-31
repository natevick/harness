import json
import unittest

import support
from support import DAY, END, assistant, human

from retro import cli, steering

DONE = "The fetch retries now and the tests pass."
ASKED = "The fetch retries now. Should I deploy it to staging or wait?"
CLASS_CASES = [
    ("no, that is not what I asked for", (), DONE, "steer"),
    ("why did you rename the module", (), DONE, "steer"),
    ("I already told you to use the shared helper", (), ASKED, "steer"),
    ("let's switch to the other approach", (), DONE, "steer"),
    ("error: relation does not exist", (), DONE, "steer"),
    ("compare the two reports for the billing service", (
        "please compare the two reports for the billing service",), ASKED, "steer"),
    ("now open the pull request", (), DONE, "steer"),
    ("what does the scheduler do when the queue is empty?", (), DONE, "steer"),
    ("no", (), DONE, "steer"),
    ("no", (), ASKED, "unblock"),
    ("staging", (), ASKED, "unblock"),
    ("ship staging", (), "Say \"ship staging\" and I will start.", "unblock"),
    ("yes", (), ASKED, "ack"),
    ("approved, ship it", (), DONE, "ack"),
    ("the tests pass", (), DONE, "ack"),
    ("add a timeout to the fetch and log each attempt", (), "", "ask"),
]


def labelled(count, text="no, that is not what I asked for", label="steer"):
    return "\n".join(json.dumps({"text": text, "label": label, "preceding": DONE})
                     for _ in range(count))


class ClassifierTest(unittest.TestCase):
    def test_every_class_is_pinned_two_sided(self):
        for text, earlier, preceding, want in CLASS_CASES:
            self.assertEqual(steering.classify_turn(text, earlier, preceding), want,
                             (text, preceding))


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
        text = labelled(9) + "\n" + labelled(9, "great, thanks", "steer")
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
                                    assistant(END - 7190, tools=6, text=DONE),
                                    human(END - 7100, "no, that is not what I asked for")])
        entry = manifest["sources"]["steering"]
        self.assertEqual(entry["window"]["steer"], 1)
        self.assertIn("[indicative", entry["headline_line"])
        self.assertIn("(indicative)", entry["short"])
        self.assertIn("steers_per_task_pct", manifest["indicative_metrics"])

    def test_launcher_prompts_are_not_operator_turns_for_steering(self):
        manifest = self.run_window(
            [human(END - 7200, "LAUNCH read the brief and carry it out"),
             assistant(END - 7150, text=DONE),
             human(END - 7100, "no, that is not what I asked for")],
            launcher_prompt_regex="^LAUNCH")
        window = manifest["sources"]["steering"]["window"]
        self.assertEqual((window["turns"], window["steer"]), (1, 1))

    def test_queued_and_injected_records_are_not_steering_turns(self):
        manifest = self.run_window([
            human(END - 7200, "add a timeout to the fetch call"),
            assistant(END - 7195, text=DONE),
            support.human_blocks(END - 7190, ["<system-reminder>x</system-reminder>"]),
            human(END - 7180, "injected text", isMeta=True),
            human(END - 7170, "typed by a hook", promptSource="hook"),
            support.queued(END - 7160, "no, that is wrong"),
            support.queued(END - 7150, "no, that is wrong", kind="task-notification")])
        window = manifest["sources"]["steering"]["window"]
        self.assertEqual((window["turns"], window["steer"]), (2, 1))

    def test_a_pasted_block_is_an_operator_turn_and_the_typed_words_decide_its_class(self):
        opening = [human(END - 7200, "add a timeout to the fetch call"),
                   assistant(END - 7190, text=DONE)]
        log = support.pasted("Stop hook additional context: the tests pass")
        cases = {
            "paste, then typed": (human(END - 7180, f"{log}\nno, that is wrong"), "steer"),
            "paste, then an approval": (human(END - 7180, f"{log}\nyes"), "ack"),
            "typed, then paste": (human(END - 7180, f"no, that is wrong\n{log}"), "steer"),
            "queued": (support.queued(END - 7180, f"{log}\nno, that is wrong"), "steer"),
            "separate blocks": (support.human_blocks(
                END - 7180, [log, "<system-reminder>x</system-reminder>", "yes"]), "ack"),
            "only a paste": (human(END - 7180, support.pasted("API Error: overloaded")), "steer"),
        }
        for name, (line, expected) in cases.items():
            with self.subTest(name):
                window = self.run_window(opening + [line])["sources"]["steering"]["window"]
                self.assertEqual((window["turns"], window[expected]), (2, 1))

    def test_a_paste_does_not_make_an_injected_record_an_operator_turn(self):
        log = support.pasted("the build failed")
        for name, line in {
            "typed by a hook": human(END - 7180, log, promptSource="hook"),
            "not from a person": support.queued(END - 7180, log, kind="task-notification"),
            "tag around the paste": human(END - 7180, f"<system-reminder>{log}</system-reminder>"),
            "unclosed": human(END - 7180, "<pasted_content id=\"a1\">the build failed"),
        }.items():
            with self.subTest(name):
                window = self.run_window([human(END - 7200, "add a timeout"), line])[
                    "sources"]["steering"]["window"]
                self.assertEqual(window["turns"], 1)

    def test_a_launcher_prompt_that_was_pasted_is_still_a_launcher_prompt(self):
        brief = support.pasted("LAUNCH read the brief and carry it out")
        for text in (brief, f"{brief}\ngo"):
            with self.subTest(text):
                manifest = self.run_window([human(END - 7200, text)],
                                           launcher_prompt_regex="^LAUNCH")
                self.assertEqual(manifest["sources"]["steering"]["window"]["turns"], 0)

    def test_a_pasted_own_run_marker_still_excludes_the_session(self):
        cfg = self.config()
        for text in (f"run this\n{support.pasted(cfg.own_run_marker)}",
                     f"{support.pasted(cfg.own_run_marker)}\nrun this"):
            with self.subTest(text):
                window = self.run_window([human(END - 7200, text)])["sources"]["steering"]["window"]
                self.assertEqual(window["turns"], 0)

    def test_an_empty_paste_is_not_a_turn(self):
        window = self.run_window([human(END - 7200, "add a timeout"),
                                  human(END - 7180, support.pasted(" "))])[
            "sources"]["steering"]["window"]
        self.assertEqual(window["turns"], 1)

    def test_an_answer_to_the_agents_question_is_an_unblock(self):
        manifest = self.run_window([
            human(END - 7200, "add a timeout to the fetch call"),
            assistant(END - 7190, text=ASKED), human(END - 7170, "staging")])
        self.assertEqual(manifest["sources"]["steering"]["window"]["unblock"], 1)

    def test_a_scripted_headless_prompt_is_counted_apart_and_a_remote_operator_is_not(self):
        scripted = json.loads(human(END - 7200, "score this text", entrypoint="sdk-cli"))
        del scripted["origin"]
        manifest = self.run_window([
            json.dumps(scripted), assistant(END - 7190, text=DONE),
            human(END - 7180, "why did you rename it", entrypoint="sdk-cli")])
        window = manifest["sources"]["steering"]["window"]
        self.assertEqual((window["scripted_turns"], window["turns"], window["steer"]), (1, 1, 1))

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
