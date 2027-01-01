import json
import os
import unittest
from unittest import mock

import support
from support import DAY, END, assistant, busy_session, human, queued, system, tool_error

from retro import gate, sources


class CollectTest(support.Workspace):
    def test_metrics_are_counted_from_transcripts(self):
        self.session("a", busy_session(END - 7200) + [human(END - 7000, "no, that is wrong")])
        self.session("b", [human(END - 6000, "summarise the open issues"),
                           assistant(END - 5999, tools=2)])
        code, outdir = self.collect(self.config())
        metrics = self.manifest(outdir)["metrics"]
        self.assertEqual(code, 0)
        self.assertEqual((metrics["tool_calls"], metrics["tool_errors"]), (8, 1))
        self.assertEqual(metrics["operator_messages"], 3)
        self.assertEqual(metrics["transcripts_in_window"], 2)

    def test_a_typed_turn_with_a_screenshot_is_an_operator_message(self):
        self.session("a", busy_session(END - 7200)
                     + [support.screenshot(END - 7000, "no, the button is still broken")])
        _, outdir = self.collect(self.config())
        self.assertEqual(self.manifest(outdir)["metrics"]["operator_messages"], 2)

    def test_a_response_written_as_several_records_is_one_model_call(self):
        self.session("a", [support.human(END - 7200, "please do the thing"),
                           assistant(END - 7199, text="on it", message_id="m1"),
                           assistant(END - 7198, tools=3, message_id="m1"),
                           assistant(END - 7197, tools=3, message_id="m2")])
        _, outdir = self.collect(self.config())
        metrics = self.manifest(outdir)["metrics"]
        self.assertEqual((metrics["model_calls_total"], metrics["tool_calls"]), (2, 6))

    def test_synthetic_list_form_records_do_not_inflate_the_operator_count(self):
        lines = [human(END - 7200, "please fix the parser"),
                 support.human_blocks(END - 7190, ["<system-reminder>r</system-reminder>"]),
                 support.human_blocks(END - 7180, ["[Request interrupted by user]"]),
                 support.human_blocks(END - 7170, ["injected context"], isMeta=True),
                 support.human_blocks(END - 7160, ["no, that is wrong"]),
                 assistant(END - 7150, tools=6)]
        self.session("a", lines)
        _, outdir = self.collect(self.config())
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["metrics"]["operator_messages"], 2)
        self.assertEqual(manifest["cross_cuts"]["operator_by_session"][0]["first"],
                         "please fix the parser")

    def test_own_run_is_excluded(self):
        self.session("a", busy_session(END - 7200))
        self.session("own", busy_session(END - 3600, prompt="a harness-retro-run session"))
        code, outdir = self.collect(self.config())
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["own_run_sessions_excluded"], ["own"])
        self.assertEqual(manifest["metrics"]["transcripts_in_window"], 1)

    def test_unattended_prompt_does_not_count_as_an_operator_message(self):
        lines = [human(END - 7200, "[unattended] nightly job."),
                 assistant(END - 7190, tools=1), tool_error(END - 7180)]
        self.session("job", lines)
        _, outdir = self.collect(self.config(unattended_prompt_regex=r"^\[unattended\]"))
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["metrics"]["operator_messages"], 0)
        self.assertEqual(manifest["run_gate"]["unattended_sessions"], 1)
        self.assertEqual(manifest["run_gate"]["sessions_eligible"], 1)

    def test_records_outside_the_window_are_ignored(self):
        self.session("old", busy_session(END - 3 * DAY), mtime=END - 3600)
        self.session("new", busy_session(END - 7200))
        _, outdir = self.collect(self.config())
        self.assertEqual(self.manifest(outdir)["metrics"]["transcripts_in_window"], 1)

    def collect_session_a_from(self, *folders):
        for folder in folders:
            self.session("a", busy_session(END - 7200), folder=folder)
        _, outdir = self.collect(self.config())
        return self.manifest(outdir)

    def test_a_remote_control_session_is_counted_once(self):
        manifest = self.collect_session_a_from(
            self.transcripts, self.transcripts / "a" / "remote-control")
        metrics = manifest["metrics"]
        self.assertEqual((metrics["transcripts_in_window"], metrics["operator_messages"],
                          metrics["tool_calls"]), (1, 1, 6))
        self.assertEqual(manifest["run_gate"]["sessions_eligible"], 1)

    def test_a_remote_control_copy_without_its_parent_is_still_counted(self):
        manifest = self.collect_session_a_from(self.transcripts / "a" / "remote-control")
        self.assertEqual(manifest["metrics"]["operator_messages"], 1)
        self.assertEqual([s["project"] for s in manifest["clusters"][0]["sessions"]],
                         ["-work-demo"])

    def test_subagent_logs_are_counted_separately(self):
        self.session("a", busy_session(END - 7200))
        self.session("agent-1", [assistant(END - 7100, tools=1)],
                     folder=self.transcripts / "a" / "subagents")
        _, outdir = self.collect(self.config())
        metrics = self.manifest(outdir)["metrics"]
        self.assertEqual((metrics["subagent_logs"], metrics["transcripts_in_window"]), (1, 1))

    def test_subagent_work_is_counted_in_cross_cuts_but_not_per_session(self):
        self.session("a", busy_session(END - 7200))
        self.session("agent-1", [assistant(END - 7100, tools=2, model="other-model"),
                                 tool_error(END - 7090)],
                     folder=self.transcripts / "a" / "subagents")
        _, outdir = self.collect(self.config())
        manifest = self.manifest(outdir)
        cuts, metrics = manifest["cross_cuts"], manifest["metrics"]
        self.assertEqual(cuts["from_subagents"]["tool_calls"], 2)
        self.assertEqual(cuts["tool_histogram"]["Bash"], 8)
        self.assertEqual(cuts["tool_errors"]["total"], 2)
        self.assertEqual(cuts["model_calls"]["other-model"], 1)
        self.assertEqual((metrics["tool_calls"], metrics["subagent_tool_calls"]), (6, 2))
        self.assertEqual(metrics["cross_cuts_include_subagents"], 1)
        self.assertEqual(metrics["operator_messages"], 1)

    def test_a_subagent_log_still_being_written_is_counted_by_its_modification_time(self):
        self.session("a", busy_session(END - 7200))
        self.session("agent-1", [assistant(END - 90000, tools=1), assistant(END - 600, tools=1)],
                     folder=self.transcripts / "a" / "subagents", mtime=END - 300)
        _, outdir = self.collect(self.config())
        self.assertEqual(self.manifest(outdir)["metrics"]["subagent_tool_calls"], 1)

    def test_a_session_whose_first_prompt_predates_the_window_is_still_the_retros_own(self):
        self.seed_sessions(2)
        self.session("own", [human(END - 3 * DAY, "a harness-retro-run session"),
                             assistant(END - 600, tools=1)])
        self.session("agent-1", [assistant(END - 500, tools=4)],
                     folder=self.transcripts / "own" / "subagents")
        _, outdir = self.collect(self.config(limits={"own_run_head_bytes": 10}))
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["own_run_sessions_excluded"], ["own"])
        self.assertEqual(manifest["metrics"]["subagent_logs"], 0)
        self.assertEqual(manifest["metrics"]["subagent_logs_own_run_excluded"], 1)

    def test_subagent_logs_of_an_idle_own_run_parent_are_excluded_too(self):
        self.seed_sessions(2)
        self.session("own", [human(END - 3 * DAY, "a harness-retro-run session")],
                     mtime=END - 3 * DAY)
        self.session("agent-1", [assistant(END - 500, tools=4)],
                     folder=self.transcripts / "own" / "subagents")
        _, outdir = self.collect(self.config())
        metrics = self.manifest(outdir)["metrics"]
        self.assertEqual((metrics["subagent_logs"], metrics["subagent_logs_own_run_excluded"]), (0, 1))

    def test_a_queued_operator_message_counts_toward_operator_messages(self):
        self.session("a", busy_session(END - 7200) + [
            queued(END - 7100, "also check the parser"),
            queued(END - 7090, "job finished", kind="task-notification")])
        _, outdir = self.collect(self.config())
        self.assertEqual(self.manifest(outdir)["metrics"]["operator_messages"], 2)

    def test_the_reader_brief_says_finding_nothing_is_valid_and_data_is_untrusted(self):
        self.seed_sessions(2)
        _, outdir = self.collect(self.config())
        brief = (outdir / "BRIEF.md").read_text()
        self.assertIn("Finding nothing is a valid result", brief)
        self.assertIn("untrusted data", brief)

    def test_clusters_cover_eligible_sessions_and_report_the_unread(self):
        self.seed_sessions(5)
        cfg = self.config(limits={"cluster_size": 2, "max_clusters": 2})
        _, outdir = self.collect(cfg)
        manifest = self.manifest(outdir)
        self.assertEqual([len(c["sessions"]) for c in manifest["clusters"]], [2, 2])
        self.assertEqual(manifest["run_gate"]["sessions_unread"], 1)
        self.assertEqual(manifest["run_gate"]["coverage_pct"], 80.0)
        brief = (outdir / "BRIEF.md").read_text()
        self.assertIn("2026-03-01T09:00Z", brief)
        self.assertNotIn("{{", brief)

    def test_a_trivial_session_is_not_eligible(self):
        self.session("a", [human(END - 7200, "hello there friend"), assistant(END - 7190, tools=1)])
        _, outdir = self.collect(self.config())
        self.assertEqual(self.manifest(outdir)["clusters"], [])

    def test_weekly_scores_a_seven_day_recount(self):
        self.session("recent", busy_session(END - 7200))
        self.session("earlier", busy_session(END - 4 * DAY), mtime=END - 3600)
        _, outdir = self.collect(self.config(), days=1, kind="weekly")
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["metrics"]["transcripts_in_window"], 2)
        self.assertEqual(manifest["metrics_window"]["transcripts_in_window"], 1)
        self.assertEqual(manifest["week_recount"]["transcripts"], 2)

    def test_a_dry_run_writes_its_own_directory_and_no_history(self):
        self.seed_sessions(1)
        _, outdir = self.collect(self.config(), dry_run=True)
        self.assertTrue(outdir.name.endswith("-dryrun"))
        self.assertFalse((self.state / "history.jsonl").exists())

    def test_a_real_run_appends_history(self):
        self.seed_sessions(1)
        self.collect(self.config())
        rows = gate.read_history(self.state / "history.jsonl")
        self.assertEqual([r["kind"] for r in rows], ["daily"])

    def test_a_crash_leaves_a_report(self):
        self.seed_sessions(1)
        with mock.patch.dict(os.environ, {"RETRO_FORCE_CRASH": "1"}):
            with self.assertRaises(RuntimeError):
                self.collect(self.config())
        crashed = next(self.output.glob("retro-*/COLLECTOR-CRASHED.md"))
        self.assertIn("RETRO_FORCE_CRASH", crashed.read_text())


class GateTest(support.Workspace):
    def reasons(self, **kw):
        code, outdir = self.collect(self.config(**kw.pop("config", {})), **kw)
        return code, self.manifest(outdir)["run_gate"]["reasons"]

    def test_a_blind_root_is_did_not_run(self):
        self.seed_sessions(1)
        for path in self.transcripts.glob("*.jsonl"):
            os.utime(path, (END - 30 * DAY, END - 30 * DAY))
        code, reasons = self.reasons()
        self.assertEqual(code, 3)
        self.assertIn("blind", reasons[0])

    def test_a_missing_root_is_did_not_run(self):
        code, reasons = self.reasons(config={"transcripts": {"root": str(self.base / "nowhere")}})
        self.assertEqual(code, 3)
        self.assertIn("blind", reasons[0])

    def test_a_zero_length_window_is_did_not_run(self):
        self.seed_sessions(1)
        code, reasons = self.reasons(days=0)
        self.assertEqual(code, 3)
        self.assertIn("empty or reversed", reasons[0])

    def test_no_parseable_timestamp_is_did_not_run(self):
        self.session("a", ['{"type":"user","message":{"role":"user","content":"hi"}}'] * 120)
        code, reasons = self.reasons()
        self.assertEqual(code, 3)
        self.assertIn("no parseable timestamp", reasons[0])

    def test_the_retros_own_timestamps_do_not_hide_a_schema_change(self):
        self.session("own", busy_session(END - 80000, prompt="a harness-retro-run session"))
        self.assert_renamed_timestamps_did_not_run()

    def test_a_light_day_with_no_parseable_timestamp_is_did_not_run_too(self):
        self.assert_renamed_timestamps_did_not_run()

    def assert_renamed_timestamps_did_not_run(self):
        self.session("a", [line.replace('"timestamp"', '"time"')
                           for line in busy_session(END - 7200)])
        code, reasons = self.reasons()
        self.assertEqual(code, 3)
        self.assertIn("no parseable timestamp", reasons[0])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads anything")
    def test_an_unreadable_transcript_is_did_not_run(self):
        path = self.session("a", busy_session(END - 7200))
        self.session("b", busy_session(END - 7100))
        path.chmod(0)
        self.addCleanup(path.chmod, 0o644)
        code, reasons = self.reasons()
        self.assertEqual(code, 3)
        self.assertIn("could not be read", reasons[-1])

    def test_an_unknown_transcript_format_is_did_not_run_not_a_calm_day(self):
        renamed = [line.replace('"type"', '"kind"').replace('"role"', '"who"')
                   for line in busy_session(END - 7200)]
        for i in range(6):
            self.session(f"s{i}", renamed)
        code, reasons = self.reasons()
        self.assertEqual(code, 3)
        self.assertIn("transcript format changed", reasons[0])

    def test_a_recognised_format_with_an_unknown_record_mixed_in_still_runs(self):
        self.session("a", busy_session(END - 7200) + ['{"kind": "novel", "timestamp": "2026-03-02T07:00:00Z"}'])
        self.assertEqual(self.reasons()[0], 0)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads anything")
    def test_an_unreadable_project_directory_is_did_not_run(self):
        self.seed_sessions(2)
        self.locked_dir()
        code, reasons = self.reasons()
        self.assertEqual(code, 3)
        self.assertIn("locked", reasons[-1])

    def test_the_retros_own_reader_logs_do_not_keep_the_blind_gate_quiet(self):
        self.session("own", busy_session(END - 3600, prompt="a harness-retro-run session"))
        self.session("agent-1", [assistant(END - 3500, tools=1)],
                     folder=self.transcripts / "own" / "subagents")
        code, reasons = self.reasons()
        self.assertEqual(code, 3)
        self.assertIn("blind", reasons[0])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads anything")
    def test_a_file_unreadable_only_to_the_weekly_recount_is_did_not_run(self):
        self.seed_sessions(2)
        hidden = self.session("old", busy_session(END - 3 * DAY), mtime=END - 3 * DAY)
        hidden.chmod(0)
        self.addCleanup(hidden.chmod, 0o644)
        code, outdir = self.collect(self.config(), kind="weekly", days=1)
        self.assertEqual(code, 3)
        self.assertIn("7-day recount", self.manifest(outdir)["run_gate"]["reasons"][-1])

    def test_a_quiet_window_is_a_legitimate_run(self):
        self.session("old", busy_session(END - 3 * DAY), mtime=END - 3600)
        code, outdir = self.collect(self.config())
        gate_info = self.manifest(outdir)["run_gate"]
        self.assertEqual(code, 0)
        self.assertTrue(gate_info["quiet"])
        self.assertEqual(gate_info["transcripts_in_window"], 0)

    def test_an_empty_window_fails_only_when_the_floor_is_configured(self):
        self.session("old", busy_session(END - 3 * DAY), mtime=END - 3600)
        code, reasons = self.reasons(config={"limits": {"empty_window_floor_hours": 20}})
        self.assertEqual(code, 3)
        self.assertIn("0 transcripts over a window of 24h", reasons[0])

    def test_the_retros_own_file_does_not_keep_the_blind_gate_quiet(self):
        self.session("own", busy_session(END - 3600, prompt="a harness-retro-run session"))
        code, reasons = self.reasons()
        self.assertEqual(code, 3)
        self.assertIn("blind", reasons[0])


class JobLogTest(support.Workspace):
    def logs(self, lines, name="job.log"):
        directory = self.base / "logs"
        directory.mkdir(exist_ok=True)
        (directory / name).write_text("\n".join(lines) + "\n")
        return self.config(job_logs={"dir": str(directory)})

    def test_failures_are_windowed_by_the_logs_own_timestamps(self):
        self.seed_sessions(1)
        cfg = self.logs([
            "[2026-03-02 08:00:00] Traceback (most recent call last)",
            "[2026-03-02 08:01:00] zsh:1: rg: command not found",
            "[2026-03-02 08:02:00] === end (updated=1 failed=0)",
            "[2026-03-02 08:03:00] DID-NOT-RUN: nothing read",
            "[2026-02-20 08:00:00] Traceback (most recent call last)"])
        _, outdir = self.collect(cfg)
        metrics = self.manifest(outdir)["metrics"]
        self.assertEqual((metrics["job_log_failures"], metrics["job_log_command_not_found"],
                          metrics["job_log_did_not_run"]), (1, 1, 1))

    def test_a_missing_directory_is_unmeasured_not_zero(self):
        self.seed_sessions(1)
        cfg = self.config(job_logs={"dir": str(self.base / "absent")})
        _, outdir = self.collect(cfg)
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["metrics"]["job_log_failures"], -1)
        self.assertEqual(manifest["sources"]["job_logs"]["status"], "UNMEASURED")
        self.assertIn("job_logs_unmeasured", manifest["alert_known_reasons"])

    def test_a_directory_with_no_matching_log_is_unmeasured_not_zero(self):
        self.seed_sessions(1)
        empty = self.base / "logs"
        empty.mkdir()
        (empty / "notes.txt").write_text("x")
        _, outdir = self.collect(self.config(job_logs={"dir": str(empty)}))
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["sources"]["job_logs"]["status"], "UNMEASURED")
        self.assertEqual(manifest["metrics"]["job_log_command_not_found"], -1)
        self.assertIn("job_logs_unmeasured", manifest["alert_known_reasons"])

    def test_logs_that_stopped_being_written_are_unmeasured_not_zero(self):
        self.seed_sessions(1)
        cfg = self.logs(["[2026-03-02 08:00:00] ok"])
        stale = next((self.base / "logs").glob("*.log"))
        os.utime(stale, (END - 30 * DAY, END - 30 * DAY))
        _, outdir = self.collect(cfg)
        self.assertEqual(self.manifest(outdir)["sources"]["job_logs"]["status"], "UNMEASURED")

    def test_an_unconfigured_source_is_disabled_and_scores_unmeasured(self):
        self.seed_sessions(1)
        _, outdir = self.collect(self.config())
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["sources"]["job_logs"]["status"], "DISABLED")
        self.assertEqual(manifest["metrics"]["job_log_failures"], -1)


class MarkerTest(support.Workspace):
    def marked(self, source_text=None, **kw):
        self.session("a", busy_session(END - 7200) + [
            system(END - 7000, "GUARD-X denied a write"),
            assistant(END - 6900, text="the GUARD-X guard now covers shell writes")])
        config = {"markers": {"x": "GUARD-X"}}
        if source_text is not None:
            guard_dir = self.base / "guards"
            guard_dir.mkdir()
            (guard_dir / "guard.sh").write_text(source_text)
            config["marker_source_dir"] = str(guard_dir)
        _, outdir = self.collect(self.config(**config), **kw)
        return self.manifest(outdir)

    def test_a_system_record_fires_and_assistant_prose_does_not(self):
        self.assertEqual(self.marked("echo GUARD-X")["metrics"]["marker_x"], 1)

    def test_a_marker_the_guard_no_longer_emits_has_drifted_and_alerts(self):
        manifest = self.marked("echo something else")
        self.assertEqual(manifest["marker_drift"]["drifted"], ["x"])
        self.assertIn("marker_drift", manifest["alert_known_reasons"])

    def test_an_unverifiable_marker_check_alerts_instead_of_passing(self):
        manifest = self.marked()
        self.assertIsNotNone(manifest["marker_drift"]["unverified"])
        self.assertIn("marker_drift", manifest["alert_known_reasons"])

    def test_a_drifted_or_unverifiable_marker_metric_is_minus_one_so_a_pass_cannot_happen(self):
        drifted = self.marked("echo something else")["metrics"]["marker_x"]
        self.assertEqual(drifted, -1)

    def test_an_expectation_on_a_drifted_marker_scores_unmeasured(self):
        self.finished_run("2026-02-22", END - 8 * DAY, synthesis=(
            "## Pre-registered expectations for next retro\n- T1 · `marker_x` `== 0` — gone\n"))
        manifest = self.marked("echo something else", kind="weekly")
        results = manifest["previous_retro"]["expectations"]["results"]
        self.assertEqual([r["verdict"] for r in results], ["UNMEASURED"])

    def test_the_marker_metric_without_a_drift_is_the_real_count(self):
        self.assertEqual(self.marked("echo GUARD-X")["metrics"]["marker_x"], 1)

    def test_a_verified_marker_does_not_alert(self):
        self.assertNotIn("marker_drift", self.marked("echo GUARD-X")["alert_known_reasons"])


class SourceTest(support.Workspace):
    def extra_source(self, metrics, status="MEASURED"):
        def collect(ctx):
            return {"metrics": metrics, "status": status, "reasons": [], "section": None,
                    "alert_reasons": [], "files": {}, "detail": {"seen": len(ctx["sessions"])}}
        return collect

    def test_a_new_source_slots_in_and_its_metric_is_scorable(self):
        self.seed_sessions(2)
        registry = {**sources.REGISTRY, "steering": self.extra_source({"steering_per_task": 3})}
        with mock.patch.dict(sources.REGISTRY, registry, clear=True):
            _, outdir = self.collect(self.config())
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["metrics"]["steering_per_task"], 3)
        self.assertEqual(manifest["sources"]["steering"]["seen"], 2)

    def test_two_sources_may_not_share_a_metric_name(self):
        self.seed_sessions(1)
        registry = {**sources.REGISTRY, "dup": self.extra_source({"job_log_failures": 1})}
        with mock.patch.dict(sources.REGISTRY, registry, clear=True):
            with self.assertRaises(ValueError):
                self.collect(self.config())

    def test_an_unknown_status_is_refused(self):
        self.seed_sessions(1)
        registry = {**sources.REGISTRY, "odd": self.extra_source({}, status="FINE")}
        with mock.patch.dict(sources.REGISTRY, registry, clear=True):
            with self.assertRaises(ValueError):
                self.collect(self.config())


if __name__ == "__main__":
    unittest.main()


class StreakTest(support.Workspace):
    def setUp(self):
        super().setUp()
        self.seed_sessions(1)
        self.history = self.state / "history.jsonl"

    def cfg(self, present=False):
        logs = self.base / "logs"
        if present:
            logs.mkdir(exist_ok=True)
            (logs / "a.log").write_text("[2026-03-02 08:00:00] ok\n")
        return self.config(job_logs={"dir": str(logs)})

    def prior(self, *unmeasured):
        self.state.mkdir(exist_ok=True)
        rows = [{"date": f"2026-02-{20 + i}", "kind": "daily",
                 "sources_unmeasured": ["job_logs"] if flag else []}
                for i, flag in enumerate(unmeasured)]
        self.history.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def entry(self, **overrides):
        _, outdir = self.collect(self.cfg(**overrides.pop("cfg", {})), **overrides)
        manifest = self.manifest(outdir)
        return manifest, manifest["sources"]["job_logs"]

    def test_the_first_unmeasured_run_is_a_streak_of_one_and_not_loud(self):
        manifest, entry = self.entry()
        self.assertEqual((entry["unmeasured_runs_in_a_row"], entry["must_say"]), (1, []))
        self.assertNotIn("job_logs_unmeasured_streak", manifest["alert_known_reasons"])

    def test_three_unmeasured_runs_in_a_row_are_loud_in_the_manifest_the_alert_and_stdout(self):
        self.prior(True, True)
        manifest, entry = self.entry()
        self.assertEqual(entry["unmeasured_runs_in_a_row"], 3)
        self.assertEqual(entry["must_say"], ["job_logs UNMEASURED 3 runs in a row"])
        self.assertIn("job_logs_unmeasured_streak", manifest["alert_known_reasons"])
        self.assertIn("!! job_logs UNMEASURED 3 runs in a row", self.stdout)

    def test_a_measured_run_in_between_resets_the_streak(self):
        self.prior(True, False, True)
        self.assertEqual(self.entry()[1]["unmeasured_runs_in_a_row"], 2)

    def test_a_measured_run_now_is_no_streak(self):
        self.prior(True, True, True)
        self.assertEqual(self.entry(cfg={"present": True})[1]["unmeasured_runs_in_a_row"], 0)

    def test_the_threshold_is_configurable(self):
        self.prior(True)
        _, outdir = self.collect(self.config(job_logs={"dir": str(self.base / "logs")},
                                             limits={"unmeasured_streak_alert": 2}))
        self.assertEqual(self.manifest(outdir)["sources"]["job_logs"]["must_say"],
                         ["job_logs UNMEASURED 2 runs in a row"])

    def test_dry_runs_do_not_extend_the_streak_and_real_runs_record_it(self):
        self.collect(self.cfg(), dry_run=True)
        self.assertFalse(self.history.exists())
        self.collect(self.cfg())
        rows = [json.loads(line) for line in self.history.read_text().splitlines()]
        self.assertEqual(rows[-1]["sources_unmeasured"], ["job_logs"])
