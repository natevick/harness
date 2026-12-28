import contextlib
import io
import os
import pathlib
import sys
import unittest
from unittest import mock

import support

from retro import driver, runs
from retro import config as configmod

AGENT = '''import json, os, pathlib, sys
outdir = pathlib.Path(sys.argv[1])
mode = os.environ.get("AGENT_MODE", "full")
if mode == "crash":
    sys.exit(3)
manifest = json.loads((outdir / "manifest.json").read_text())
if mode in ("full", "blank"):
    board = (manifest["previous_retro"].get("tasks") or {}).get("summary_line", "")
    daily = manifest["kind"] == "daily"
    prereg = "" if daily else "\\n## Pre-registered expectations for next retro\\n- T1 · `hand` — x\\n"
    alert = "\\nAlert: no\\n" if daily else ""
    (outdir / "SYNTHESIS.md").write_text("synthesis " * 100 + alert + prereg)
    (outdir / "TASKS.md").write_text(board + "\\n")
    for c in manifest["clusters"]:
        (outdir / c["report"]).write_text("finding " * 200)
shorts = " ".join(e["short"] for e in manifest["sources"].values() if "short" in e)
print("" if mode == "blank" else "NO_ALERT" if manifest["kind"] == "daily" else "weekly headline, see " + str(outdir)
      + " " + shorts)
'''
NOTIFY = '''import os, sys
if os.environ.get("NOTIFY_FAIL"):
    sys.exit(1)
open(os.environ["NOTIFY_OUT"], "a").write(sys.stdin.read() + "\\n---\\n")
'''


class DriverCase(support.Workspace):
    def setUp(self):
        super().setUp()
        self.agent = self.base / "agent.py"
        self.agent.write_text(AGENT)
        self.notify = self.base / "notify.py"
        self.notify.write_text(NOTIFY)
        self.sent = self.base / "sent.txt"
        env = mock.patch.dict(os.environ, {"NOTIFY_OUT": str(self.sent), "AGENT_MODE": "full"})
        env.start()
        self.addCleanup(env.stop)
        self.seed_sessions(2)

    def driven(self, kind="daily", agent_command=None, **config):
        config.setdefault("agent_command", agent_command or [sys.executable, str(self.agent),
                                                              "{outdir}"])
        config.setdefault("notify_command", [sys.executable, str(self.notify)])
        cfg = self.config(**config)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = driver.drive(cfg, support.make_args(kind=kind))
        self.log = out.getvalue()
        return cfg, code

    def sent_text(self):
        return self.sent.read_text() if self.sent.exists() else ""

    def run_dirs(self):
        return sorted(self.output.glob("retro-*"))


class DriveTest(DriverCase):
    def test_a_weekly_run_is_delivered_and_only_then_marked(self):
        _, code = self.driven("weekly")
        outdir = self.run_dirs()[0]
        self.assertEqual(code, 0)
        self.assertIn("weekly headline", self.sent_text())
        self.assertTrue((outdir / runs.OUTCOME_MARKER).read_text().startswith("DELIVERED"))

    def test_a_quiet_daily_run_sends_nothing_and_is_marked(self):
        _, code = self.driven()
        self.assertEqual(code, 0)
        self.assertEqual(self.sent_text(), "")
        self.assertTrue((self.run_dirs()[0] / runs.OUTCOME_MARKER).read_text().startswith("NO_ALERT"))

    def test_a_quiet_daily_run_may_end_without_a_message(self):
        with mock.patch.dict(os.environ, {"AGENT_MODE": "blank"}):
            _, code = self.driven()
        self.assertEqual((code, self.sent_text()), (0, ""))
        self.assertTrue((self.run_dirs()[0] / runs.OUTCOME_MARKER).read_text().startswith("NO_ALERT"))

    def test_a_fix_session_that_did_not_open_is_the_exit_code(self):
        for kind in ("daily", "weekly"):
            for launched in (1, 3):
                with mock.patch.object(driver.fixer, "launch", return_value=launched):
                    self.assertEqual(self.driven(kind)[1], launched, kind)

    def test_the_reason_for_a_failure_is_logged_once_as_well_as_sent(self):
        with mock.patch.dict(os.environ, {"AGENT_MODE": "crash"}):
            self.driven()
        self.assertEqual(self.log.count("DID-NOT-RUN: the agent exited 3"), 1)

    def test_an_agent_that_wrote_nothing_is_did_not_run_and_is_not_marked(self):
        with mock.patch.dict(os.environ, {"AGENT_MODE": "nothing"}):
            _, code = self.driven("weekly")
        self.assertEqual(code, 3)
        self.assertIn("DID-NOT-RUN: SYNTHESIS.md missing", self.sent_text())
        self.assertFalse((self.run_dirs()[0] / runs.OUTCOME_MARKER).exists())

    def test_a_failed_delivery_is_not_marked_so_the_window_is_read_again(self):
        with mock.patch.dict(os.environ, {"NOTIFY_FAIL": "1"}):
            _, code = self.driven("weekly")
        self.assertEqual(code, 1)
        self.assertFalse((self.run_dirs()[0] / runs.OUTCOME_MARKER).exists())

    def test_a_gated_run_never_starts_the_agent(self):
        for path in self.transcripts.glob("*.jsonl"):
            os.utime(path, (support.END - 30 * support.DAY,) * 2)
        _, code = self.driven()
        self.assertEqual(code, 3)
        self.assertIn("DID-NOT-RUN: no transcript file", self.sent_text())
        self.assertEqual(self.log.count("DID-NOT-RUN"), 1)
        self.assertFalse((self.run_dirs()[0] / "RUN-PROMPT.md").exists())

    def test_an_agent_that_exits_nonzero_is_did_not_run(self):
        with mock.patch.dict(os.environ, {"AGENT_MODE": "crash"}):
            _, code = self.driven()
        self.assertEqual(code, 3)
        self.assertIn("DID-NOT-RUN: the agent exited 3", self.sent_text())

    def test_an_empty_agent_command_says_what_to_configure(self):
        cfg = self.config(agent_command=[], notify_command=[sys.executable, str(self.notify)])
        with contextlib.redirect_stdout(io.StringIO()):
            code = driver.drive(cfg, support.make_args())
        self.assertEqual(code, 3)
        self.assertIn("agent_command is empty", self.sent_text())

    def test_a_failure_nobody_was_told_about_has_its_own_exit_code(self):
        with mock.patch.dict(os.environ, {"AGENT_MODE": "crash", "NOTIFY_FAIL": "1"}):
            _, code = self.driven()
        self.assertEqual(code, 1)

    def test_a_collector_crash_is_delivered(self):
        with mock.patch.dict(os.environ, {"RETRO_FORCE_CRASH": "1"}):
            _, code = self.driven()
        self.assertEqual(code, 3)
        self.assertIn("DID-NOT-RUN: the collector crashed", self.sent_text())

    def test_without_a_notify_command_the_alert_goes_to_stdout(self):
        cfg = self.config(agent_command=[sys.executable, str(self.agent), "{outdir}"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = driver.drive(cfg, support.make_args(kind="weekly"))
        self.assertEqual(code, 0)
        self.assertIn("weekly headline", out.getvalue())


class WindowLoopTest(DriverCase):
    def test_the_next_window_starts_where_a_delivered_run_ended(self):
        self.driven()
        cfg = self.config()
        self.assertEqual(runs.choose_window(cfg, support.END + 7200, None)[0], support.END)

    def test_an_unmarked_run_leaves_its_window_to_be_read_again(self):
        with mock.patch.dict(os.environ, {"AGENT_MODE": "nothing"}):
            self.driven()
        cfg = self.config()
        self.assertEqual(runs.choose_window(cfg, support.END + 7200, None)[0],
                         support.END + 7200 - support.DAY)


class PromptTest(unittest.TestCase):
    def test_the_shipped_prompt_carries_the_sentinel_that_excludes_the_run_from_itself(self):
        for marker in (configmod.DEFAULTS["own_run_marker"], "my own marker"):
            cfg = mock.Mock(site_notes=None, own_run_marker=marker)
            self.assertIn(marker, driver.render_prompt(cfg, pathlib.Path("/x")))

    def test_placeholders_are_substituted_in_the_agent_command(self):
        cfg = mock.Mock(agent_command=["a", "{prompt}", "{prompt_file}", "Edit(/{output_dir}/**)"],
                        output_dir="/runs")
        self.assertEqual(driver.agent_argv(cfg, "P", pathlib.Path("/f"), pathlib.Path("/o")),
                         ["a", "P", "/f", "Edit(//runs/**)"])

    def test_the_prompt_names_the_run_directory_and_the_runbook(self):
        text = driver.render_prompt(mock.Mock(site_notes="/etc/notes.md", own_run_marker="m"),
                                    pathlib.Path("/runs/retro-1"))
        self.assertIn("/etc/notes.md", text)
        self.assertIn("/runs/retro-1", text)
        self.assertIn(str(driver.RUNBOOK), text)
        self.assertNotIn("{{", text)


if __name__ == "__main__":
    unittest.main()
