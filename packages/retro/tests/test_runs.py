import datetime as dt
import json
import unittest

import support
from support import DAY, END

from retro import gate, runs


class WindowTest(support.Workspace):
    def window(self, cfg=None, end=END, days=None):
        return runs.choose_window(cfg or self.config(), end, days)

    def test_no_finished_run_defaults_to_one_day(self):
        start, why = self.window()
        self.assertEqual(start, END - DAY)
        self.assertIn("default 1d", why)

    def test_the_window_starts_where_the_last_finished_run_ended(self):
        self.finished_run("2026-03-01", END - 5 * 3600)
        self.assertEqual(self.window()[0], END - 5 * 3600)

    def test_a_long_gap_is_capped_and_says_so(self):
        self.finished_run("2026-02-10", END - 20 * DAY)
        start, why = self.window()
        self.assertEqual(start, END - 7 * DAY)
        self.assertTrue(why.startswith("capped at 7d"))

    def test_runs_that_did_not_finish_do_not_move_the_window(self):
        self.finished_run("2026-03-01", END - 3600, marker=False)
        self.finished_run("2026-03-01-r2", END - 3600, ok=False)
        self.finished_run("2026-03-01-r3", END - 3600, dry_run=True)
        self.assertEqual(self.window()[0], END - DAY)

    def test_a_run_ending_in_the_future_is_ignored(self):
        self.finished_run("2026-03-03", END + DAY)
        self.assertEqual(self.window()[0], END - DAY)

    def test_an_explicit_day_count_wins(self):
        self.finished_run("2026-03-01", END - 3600)
        self.assertEqual(self.window(days=3)[0], END - 3 * DAY)

    def test_the_last_finished_run_is_found_after_a_real_collect_and_marker(self):
        self.seed_sessions(1)
        code, outdir = self.collect(self.config())
        self.assertEqual(code, 0)
        self.assertEqual(self.window(end=END + 3600)[0], END + 3600 - DAY)
        (outdir / "SYNTHESIS.md").write_text("x")
        (outdir / "TASKS.md").write_text("x")
        self.assertEqual(self.window(end=END + 3600)[0], END + 3600 - DAY)
        (outdir / runs.OUTCOME_MARKER).write_text("DELIVERED")
        self.assertEqual(self.window(end=END + 3600)[0], END)

    def test_a_second_run_gets_a_revision_never_the_first_directory(self):
        self.finished_run("2026-03-02", END)
        cfg = self.config()
        self.assertEqual(runs.choose_outdir(cfg, "2026-03-02", False).name, "retro-2026-03-02-r2")
        self.assertEqual(runs.choose_outdir(cfg, "2026-03-02", True).name,
                         "retro-2026-03-02-dryrun")

    def test_the_weekday_decides_the_kind_in_the_configured_timezone(self):
        sunday_utc = dt.datetime(2026, 3, 1, 3, 0, tzinfo=dt.timezone.utc).timestamp()
        utc = self.config()
        central = self.config(timezone="America/Chicago")
        self.assertEqual(runs.choose_kind(utc, sunday_utc, "auto"), "weekly")
        self.assertEqual(runs.choose_kind(central, sunday_utc, "auto"), "daily")
        self.assertEqual(runs.choose_kind(central, sunday_utc, "weekly"), "weekly")
        self.assertEqual(runs.choose_kind(utc, END, "auto"), "daily")


class BoardTest(support.Workspace):
    TASKS = ("| id | task | status |\n|---|---|---|\n| T1 | first | todo |\n"
             "| T2 | second with a \\| pipe | pr(https://example.invalid/1) |\n"
             "| T3 | third | operator |\n| T9 | ninth | done |\n| T4 | blank |  |\n")

    def test_stale_rows_are_todo_operator_running_or_blank(self):
        rows = {r["id"]: r["stale"] for r in runs.parse_tasks(self.TASKS)}
        self.assertEqual(rows, {"T1": True, "T2": False, "T3": True, "T9": False, "T4": True})

    def test_an_escaped_pipe_stays_in_its_cell(self):
        row = next(r for r in runs.parse_tasks(self.TASKS) if r["id"] == "T2")
        self.assertEqual(row["task"], "second with a \\| pipe")

    def test_the_board_carries_max_id_age_and_the_summary_line(self):
        weekly = self.finished_run("2026-02-22", END - 8 * DAY, tasks=self.TASKS)
        daily = self.finished_run("2026-02-25", END - 5 * DAY, kind="daily",
                                  tasks="| T10 | new | running(agent) |\n")
        board = runs.merged_board(self.config(), weekly, [daily], "2026-03-02")
        self.assertEqual(board["max_id"], 10)
        self.assertEqual([r["id"] for r in board["stale"]], ["T1", "T3", "T4", "T10"])
        self.assertEqual(board["stale"][0]["age_days"], 8)
        self.assertTrue(board["summary_line"].startswith("4 stale rows, oldest 8 days"))


class ExpectationTest(unittest.TestCase):
    SYNTHESIS = """## Findings
## Pre-registered expectations for next retro
- T8 · `tool_errors` `== 0` — none
- T7 · `hand` — judged
- T6 · `tool_errors` `<= 9`
- T5 · `missing_metric` `>= 1` — typo
- T4 · `source_down` `== 0` — source gone
- T3 · `tool_errors` — no comparator
- a malformed line
## Later
- T1 · `tool_errors` `== 99` — not part of the section
"""

    def results(self):
        parsed = runs.parse_expectations(self.SYNTHESIS)
        metrics = {"tool_errors": 4, "source_down": -1}
        return {r["id"]: r for r in runs.evaluate(parsed["expectations"], metrics)}

    def test_pass_and_fail_come_from_the_comparator_alone(self):
        results = self.results()
        self.assertEqual((results["T8"]["verdict"], results["T6"]["verdict"]), ("FAIL", "PASS"))

    def test_hand_unknown_unavailable_and_comparatorless_rows_are_unmeasured(self):
        results = self.results()
        for row in ("T7", "T5", "T4", "T3"):
            self.assertEqual(results[row]["verdict"], "UNMEASURED", row)
        self.assertIn("not in the collector's registry", results["T5"]["why"])
        self.assertIn("unavailable", results["T4"]["why"])

    def test_malformed_rows_are_named_and_rows_after_the_section_are_ignored(self):
        parsed = runs.parse_expectations(self.SYNTHESIS)
        self.assertEqual(parsed["malformed"], ["- a malformed line"])
        self.assertNotIn("T1", [r["id"] for r in parsed["expectations"]])

    def test_a_synthesis_without_the_section_pre_registered_nothing(self):
        self.assertIsNone(runs.parse_expectations("## Findings\nnothing\n"))


class PreviousTest(support.Workspace):
    def test_a_weekly_run_scores_the_previous_weeklys_expectations(self):
        self.seed_sessions(2)
        self.finished_run("2026-02-22", END - 8 * DAY, synthesis=(
            "## Pre-registered expectations for next retro\n- T1 · `tool_errors` `== 0` — none\n"))
        _, outdir = self.collect(self.config(), kind="weekly", days=1)
        results = self.manifest(outdir)["previous_retro"]["expectations"]["results"]
        self.assertEqual([(r["id"], r["verdict"]) for r in results], [("T1", "FAIL")])

    def test_a_daily_run_scores_nothing(self):
        self.seed_sessions(2)
        self.finished_run("2026-02-22", END - 8 * DAY, synthesis=(
            "## Pre-registered expectations for next retro\n- T1 · `tool_errors` `== 0`\n"))
        _, outdir = self.collect(self.config())
        previous = self.manifest(outdir)["previous_retro"]
        self.assertEqual(previous["expectations"]["results"], [])
        self.assertEqual(previous["date"], "2026-02-22")


class CursorTest(support.Workspace):
    def source(self, status, fetched_to):
        return {"pr_feedback": {"status": status, "fetch_end_epoch": fetched_to}}

    def cursor(self):
        return runs.measured_cursor(self.config(), "pr_feedback", END)

    def test_there_is_no_cursor_before_a_measured_finished_run(self):
        self.finished_run("2026-03-01", END - 3600, sources=self.source("UNMEASURED", END - 3600))
        self.assertIsNone(self.cursor())

    def test_the_cursor_is_the_end_of_the_last_measured_fetch(self):
        self.finished_run("2026-02-28", END - 2 * DAY, sources=self.source("MEASURED", END - 2 * DAY))
        self.finished_run("2026-03-01", END - DAY, sources=self.source("UNMEASURED", END - DAY))
        self.assertEqual(self.cursor(), END - 2 * DAY)

    def test_an_unfinished_run_does_not_advance_the_cursor(self):
        self.finished_run("2026-03-01", END - 3600, marker=False,
                          sources=self.source("MEASURED", END - 3600))
        self.assertIsNone(self.cursor())

    def test_the_cursor_is_capped_at_seven_days(self):
        self.finished_run("2026-02-01", END - 30 * DAY, sources=self.source("MEASURED", END - 30 * DAY))
        self.assertEqual(self.cursor(), END - 7 * DAY)


class KillRuleTest(unittest.TestCase):
    def weekly(self, date, empty=None):
        row = {"date": date, "kind": "weekly"}
        if empty is not None:
            row.update(adjudicated=True, empty_adopt_weeks_since_renewal=empty)
        return row

    def test_three_adjudicated_empty_weeks_trip_it(self):
        rule = gate.kill_rule([self.weekly("2026-01-04", 1), self.weekly("2026-01-11", 2),
                               self.weekly("2026-01-18", 3)], 3)
        self.assertTrue(rule["tripped"])

    def test_unadjudicated_weeks_count_as_the_worst_case(self):
        rule = gate.kill_rule([self.weekly("2026-01-04", 1), self.weekly("2026-01-11")], 3,
                              pending=self.weekly("2026-01-18"))
        self.assertEqual((rule["consecutive_empty_weeks"], rule["worst_case_empty_weeks"]), (1, 3))
        self.assertTrue(rule["possibly_tripped"])
        self.assertFalse(rule["tripped"])

    def test_a_renewal_resets_the_streak_even_on_the_same_date(self):
        history = [self.weekly("2026-01-04", 2), self.weekly("2026-01-11", 3),
                   {"date": "2026-01-11", "event": "operator_renewed"}]
        rule = gate.kill_rule(history, 3)
        self.assertEqual((rule["tripped"], rule["last_renewal"]), (False, "2026-01-11"))

    def test_daily_rows_are_ignored_and_the_adjudicated_row_wins_a_date(self):
        history = [{"date": "2026-01-04", "kind": "daily"}, self.weekly("2026-01-04"),
                   self.weekly("2026-01-04", 2), self.weekly("2026-01-04")]
        rule = gate.kill_rule(history, 3)
        self.assertEqual((rule["weekly_runs_counted"], rule["consecutive_empty_weeks"]), (1, 2))

    def test_history_survives_a_corrupt_line(self):
        import tempfile
        import pathlib
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "history.jsonl"
            path.write_text(json.dumps(self.weekly("2026-01-04", 1)) + "\nnot json\n")
            self.assertEqual(len(gate.read_history(path)), 1)


if __name__ == "__main__":
    unittest.main()
