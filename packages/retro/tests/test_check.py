import json
import os
import time
import unittest
from unittest import mock

import support
from support import END
from test_escaped import FakeGh, row

from retro import check, runs

PREREG = "\n## Pre-registered expectations for next retro\n- T1 · `hand` — judged\n"


class CheckCase(support.Workspace):
    def setUp(self):
        super().setUp()
        self.job_start = time.time() - 60
        self.seed_sessions(2)

    def run_collect(self, kind="daily", cfg=None, **overrides):
        _, outdir = self.collect(cfg or self.config(), kind=kind, **overrides)
        return outdir

    def finish(self, outdir, synthesis=None, tasks=None, report=True):
        board = self.manifest(outdir)["previous_retro"].get("tasks", {}).get("summary_line", "")
        kind = self.manifest(outdir)["kind"]
        body = synthesis if synthesis is not None else (
            "counts " * 80 + "\nAlert: no\n" if kind == "daily" else "week " * 200 + PREREG)
        (outdir / "SYNTHESIS.md").write_text(body)
        (outdir / "TASKS.md").write_text(tasks if tasks is not None else f"{board}\n")
        if report:
            (outdir / "A-demo.md").write_text("finding " * 200)

    def shorts(self):
        newest = max(self.output.glob("retro-*/manifest.json"), key=lambda p: p.stat().st_mtime)
        entries = json.loads(newest.read_text())["sources"].values()
        return " ".join(e["short"] for e in entries if "short" in e)

    def verdict(self, briefing="NO_ALERT", cfg=None, bare=False):
        if briefing.strip() and briefing != "NO_ALERT" and not bare:
            briefing = f"{briefing} {self.shorts()}"
        return check.check(cfg or self.config(), briefing, self.job_start)

    def assertFails(self, verdict, text):
        self.assertFalse(verdict["ok"], verdict["message"])
        self.assertIn(text, verdict["message"])


class RunShapeTest(CheckCase):
    def test_a_complete_daily_run_passes_and_names_the_run_directory(self):
        outdir = self.run_collect()
        self.finish(outdir)
        verdict = self.verdict()
        self.assertTrue(verdict["ok"], verdict["message"])
        self.assertEqual(verdict["run_dir"], str(outdir))
        self.assertIn("daily run: 2 transcripts triaged", verdict["message"])

    def test_a_complete_weekly_run_passes(self):
        outdir = self.run_collect("weekly")
        self.finish(outdir)
        self.assertTrue(self.verdict("headline and counts")["ok"])

    def test_no_manifest_means_the_collector_never_ran(self):
        self.assertFails(self.verdict(), "the collector never ran")

    def test_a_crash_before_the_manifest_is_named(self):
        self.output.joinpath("retro-2026-03-02").mkdir(parents=True)
        self.output.joinpath("retro-2026-03-02", "COLLECTOR-CRASHED.md").write_text("tb\nKeyError: x\n")
        self.assertFails(self.verdict(), "crashed before writing manifest.json: KeyError: x")

    def test_a_crash_after_the_manifest_is_named(self):
        outdir = self.run_collect()
        self.finish(outdir)
        (outdir / "COLLECTOR-CRASHED.md").write_text("tb\nOSError: disk\n")
        self.assertFails(self.verdict(), "crashed after writing manifest.json: OSError: disk")

    def test_a_gated_run_reports_the_gate_reason(self):
        for path in self.transcripts.glob("*.jsonl"):
            os.utime(path, (support.END - 30 * support.DAY,) * 2)
        outdir = self.run_collect()
        self.assertFails(self.verdict(), "the instrument is blind")
        self.assertTrue((outdir / "manifest.json").exists())

    def test_files_older_than_this_run_do_not_count(self):
        outdir = self.run_collect()
        self.finish(outdir)
        os.utime(outdir / "SYNTHESIS.md", (self.job_start - 100,) * 2)
        self.assertFails(self.verdict(), "SYNTHESIS.md missing or not written by this run")

    def test_missing_cluster_reports_fail_the_run(self):
        outdir = self.run_collect()
        self.finish(outdir, report=False)
        self.assertFails(self.verdict(), "no cluster report from cluster A")
        (outdir / "A-demo.md").write_text("too short")
        self.assertFails(self.verdict(), "no cluster report from cluster A")

    def test_two_reports_from_one_cluster_do_not_cover_another(self):
        self.seed_sessions(3)
        outdir = self.run_collect(cfg=self.config(limits={"cluster_size": 2}))
        self.finish(outdir)
        (outdir / "A-second.md").write_text("finding " * 200)
        self.assertFails(self.verdict(cfg=self.config(limits={"cluster_size": 2})),
                         "no cluster report from cluster B")


class ManifestTrustTest(CheckCase):
    def edit_manifest(self, outdir, **changes):
        data = runs.read_manifest(outdir)
        data.update(changes)
        (outdir / "manifest.json").write_text(json.dumps(data))

    def test_a_manifest_the_agent_session_edited_is_refused(self):
        outdir = self.run_collect()
        self.finish(outdir)
        self.assertTrue(self.verdict()["ok"])
        self.edit_manifest(outdir, alert_known_reasons=[])
        self.assertFails(self.verdict(), "differs from what the collector wrote")

    def test_an_edit_that_hides_a_finding_cannot_flip_alert_no_to_a_pass(self):
        outdir = self.run_collect(cfg=self.config(job_logs={"dir": str(self.base / "absent")}))
        self.finish(outdir)
        self.edit_manifest(outdir, alert_known_reasons=[])
        cfg = self.config(job_logs={"dir": str(self.base / "absent")})
        self.assertFails(self.verdict(cfg=cfg), "differs from what the collector wrote")

    def test_the_driver_style_in_memory_digest_wins_over_the_state_file(self):
        outdir = self.run_collect()
        self.finish(outdir)
        good = runs.manifest_digest(outdir)
        self.edit_manifest(outdir, kind="daily")
        runs.record_digest(self.config(), outdir)
        self.assertFails(check.check(self.config(), "NO_ALERT", self.job_start, None, good),
                         "differs from what the collector wrote")

    def test_a_missing_recorded_digest_fails_closed(self):
        outdir = self.run_collect()
        self.finish(outdir)
        runs.digest_file(self.config(), outdir).unlink()
        self.assertFails(self.verdict(), "no digest was recorded")


class SynthesisTest(CheckCase):
    def test_a_tiny_synthesis_is_not_a_synthesis(self):
        outdir = self.run_collect()
        self.finish(outdir, synthesis="Alert: no\n")
        self.assertFails(self.verdict(), "SYNTHESIS.md is 10 bytes (floor 400 for a daily run)")

    def test_a_weekly_run_without_pre_registration_ends_the_recursion(self):
        outdir = self.run_collect("weekly")
        self.finish(outdir, synthesis="week " * 200)
        self.assertFails(self.verdict("headline"), "has no 'Pre-registered expectations")

    def test_the_pre_registration_heading_with_no_rows_is_not_a_pre_registration(self):
        outdir = self.run_collect("weekly")
        self.finish(outdir, synthesis="week " * 200 + "\n## Pre-registered expectations for next retro\n")
        self.assertFails(self.verdict("headline"), "at least one expectation row")

    def test_a_daily_run_must_carry_the_board_summary_line(self):
        self.finished_run("2026-02-22", support.END - 8 * support.DAY,
                          tasks="| T1 | old | todo |\n")
        outdir = self.run_collect()
        self.finish(outdir, tasks="| T1 | old | todo |\n")
        self.assertFails(self.verdict(), "does not carry the board summary line")

    def test_a_missing_task_board_file_fails(self):
        outdir = self.run_collect()
        self.finish(outdir)
        (outdir / "TASKS.md").unlink()
        self.assertFails(self.verdict(), "TASKS.md missing")


class AlertTest(CheckCase):
    def test_the_weekly_run_may_never_end_silent(self):
        outdir = self.run_collect("weekly")
        self.finish(outdir)
        for silent in ("NO_ALERT", "", "  "):
            self.assertFails(self.verdict(silent), "always alerts")

    def test_a_weekly_alert_must_carry_a_failed_recount(self):
        cfg = self.config(pr_feedback={"author": "demo-user", "owners": ["demo-org"]},
                          escaped_defects={"enabled": True}, limits={"pr_call_budget": 20})
        merged = [row(n, merged=END - 3600 - n) for n in range(1, 4)]
        outdir = self.run_collect("weekly", cfg, extra={"gh_runner": FakeGh(merged)})
        self.finish(outdir)
        self.assertFails(self.verdict("weekly headline", cfg), "7-day recount of escaped_defects")
        said = "weekly headline. 7-day recount of escaped_defects UNMEASURED."
        verdict = self.verdict(said, cfg)
        self.assertTrue(verdict["ok"], verdict["message"])

    def test_an_alert_must_carry_each_sources_short_form_verbatim(self):
        outdir = self.run_collect("weekly")
        self.finish(outdir)
        short = self.shorts()
        self.assertTrue(short)
        self.assertFails(self.verdict("headline and counts", bare=True), "short form verbatim")
        self.assertTrue(self.verdict(f"headline {short}", bare=True)["ok"])

    def test_a_streak_of_unmeasured_runs_must_be_said_in_the_alert(self):
        self.state.mkdir(exist_ok=True)
        rows = [{"date": f"2026-02-2{i}", "kind": "daily", "sources_unmeasured": ["job_logs"]}
                for i in range(2)]
        (self.state / "history.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        cfg = self.config(job_logs={"dir": str(self.base / "absent")})
        outdir = self.run_collect("weekly", cfg=cfg)
        self.finish(outdir)
        self.assertFails(self.verdict("headline", cfg=cfg), "job_logs UNMEASURED 3 runs in a row")
        said = self.verdict("headline job_logs UNMEASURED 3 runs in a row", cfg=cfg)
        self.assertTrue(said["ok"], said["message"])

    def test_a_quiet_daily_run_needs_no_short_form(self):
        outdir = self.run_collect()
        self.finish(outdir)
        self.assertTrue(self.verdict()["ok"])

    def test_a_daily_run_needs_an_alert_line(self):
        outdir = self.run_collect()
        self.finish(outdir, synthesis="counts " * 80)
        self.assertFails(self.verdict(), "no 'Alert: yes|no' line")

    def test_alert_no_beside_an_alert_message_fails(self):
        outdir = self.run_collect()
        self.finish(outdir)
        self.assertFails(self.verdict("something happened"), "final message is an alert")

    def test_alert_yes_beside_silence_fails(self):
        outdir = self.run_collect()
        self.finish(outdir, synthesis="counts " * 80 + "\nAlert: yes — a regression\n")
        self.assertFails(self.verdict("NO_ALERT"), "so nobody would hear it")
        self.assertTrue(self.verdict("a regression, see run")["ok"])

    def test_alert_no_beside_a_new_task_row_fails(self):
        outdir = self.run_collect()
        self.finish(outdir)
        board = self.manifest(outdir)["previous_retro"].get("tasks", {}).get("summary_line", "")
        (outdir / "TASKS.md").write_text(f"| T1 | new | todo |\n{board}\n")
        self.assertFails(self.verdict(), "new_task_rows")

    def test_alert_no_beside_a_broken_source_fails(self):
        outdir = self.run_collect(cfg=self.config(job_logs={"dir": str(self.base / "absent")}))
        self.finish(outdir)
        self.assertFails(self.verdict(cfg=self.config(job_logs={"dir": str(self.base / "absent")})),
                         "job_logs_unmeasured")

    def test_alert_no_beside_a_capped_window_fails(self):
        self.finished_run("2026-02-01", support.END - 30 * support.DAY)
        outdir = self.run_collect(days=None)
        self.finish(outdir)
        self.assertFails(self.verdict(), "window_capped")


class SourceSectionTest(CheckCase):
    def pr_config(self):
        return self.config(pr_feedback={
            "enabled": True, "author": "demo-user", "owners": ["demo-org"],
            "gh_command": str(support.FAKE_GH)})

    def collected(self, mode):
        with mock.patch.dict(os.environ, {"FAKE_GH_MODE": mode}):
            return self.run_collect(cfg=self.pr_config())

    def synthesis(self, section):
        return "counts " * 80 + section + "\nAlert: yes — see run\n"

    def test_the_pr_section_is_required_when_the_source_is_enabled(self):
        outdir = self.collected("empty")
        self.finish(outdir, synthesis=self.synthesis(""))
        self.assertFails(self.verdict("alert", self.pr_config()), "no 'PR feedback' section")

    def test_a_measured_source_with_a_section_passes(self):
        outdir = self.collected("empty")
        self.finish(outdir, synthesis=self.synthesis("\n## PR feedback\nNo items: 0 human.\n"))
        self.assertTrue(self.verdict("alert", self.pr_config())["ok"])

    def test_an_unmeasured_source_must_say_so(self):
        outdir = self.collected("fail")
        self.finish(outdir, synthesis=self.synthesis("\n## PR feedback\nNothing from reviewers.\n"))
        self.assertFails(self.verdict("alert", self.pr_config()), "does not say UNMEASURED")
        self.finish(outdir, synthesis=self.synthesis("\n## PR feedback\nUNMEASURED: fetch failed.\n"))
        self.assertTrue(self.verdict("alert", self.pr_config())["ok"])

    def test_the_source_file_must_be_fresh(self):
        outdir = self.collected("empty")
        self.finish(outdir, synthesis=self.synthesis("\n## PR feedback\nnone\n"))
        os.utime(outdir / "PR-FEEDBACK.md", (self.job_start - 100,) * 2)
        self.assertFails(self.verdict("alert", self.pr_config()), "PR-FEEDBACK.md missing")

    def test_a_manifest_missing_a_registered_source_fails(self):
        outdir = self.run_collect()
        self.finish(outdir)
        data = runs.read_manifest(outdir)
        del data["sources"]["pr_feedback"]
        (outdir / "manifest.json").write_text(json.dumps(data))
        runs.record_digest(self.config(), outdir)
        self.assertFails(self.verdict(), "no sources.pr_feedback entry")

    def test_the_section_body_stops_at_the_next_heading(self):
        text = "## PR feedback\nUNMEASURED\n## Other\nbody\n"
        self.assertEqual(check.section_body(text, "PR feedback").strip(), "UNMEASURED")
        self.assertEqual(check.section_body("## Other\nx\n", "PR feedback"), "")


if __name__ == "__main__":
    unittest.main()
