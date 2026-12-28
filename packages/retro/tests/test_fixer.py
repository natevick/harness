import contextlib
import io
import json
import os
import pathlib
import re
import sys
import unittest
from unittest import mock

import support
from retro import cli, command, driver, fixer, runs
from retro import config as configmod
from test_driver import DriverCase

PR = "https://github.com/demo-org/tools/pull/"
GH = """import json, os, sys
number = sys.argv[-1].rsplit("/", 1)[1]
state = json.load(open(os.environ["PULLS"])).get(number)
if state is None:
    sys.exit("HTTP 404")
print(json.dumps({"state": "closed" if state in ("closed", "merged") else "open",
                  "merged": state == "merged", "draft": state == "draft"}))
"""
OPENER = """import os, sys
if os.environ.get("SESSION_FAIL"):
    sys.exit("no server")
open(os.environ["OPENED"], "a").write("\\t".join(sys.argv[1:]) + "\\n")
"""
NOTIFY = """import os, sys
if os.environ.get("NOTIFY_FAIL"):
    sys.exit(1)
open(os.environ["SENT"], "a").write(sys.stdin.read() + "\\n--\\n")
"""


def board(*rows, section="tools"):
    lines = "\n".join(f"| {i} | {task} | {status} |" for i, task, status in rows)
    return f"## {section}\n\n| id | task | status |\n|---|---|---|\n{lines}\n"


class FixerMixin:
    def fixer_config(self, prefix="retro-", **fix):
        for name, body in (("gh", GH), ("opener", OPENER), ("notify", NOTIFY)):
            (self.base / f"{name}.py").write_text(body)
        gh = self.base / "gh-read"
        gh.write_text(f"#!/bin/sh\nexec {sys.executable} {self.base}/gh.py \"$@\"\n")
        gh.chmod(0o755)
        self.pulls = self.base / "pulls.json"
        self.pulls.write_text("{}")
        env = mock.patch.dict(os.environ, {
            "PULLS": str(self.pulls), "OPENED": str(self.base / "opened"),
            "SENT": str(self.base / "sent")})
        env.start()
        self.addCleanup(env.stop)
        return {"run_dir_prefix": prefix, "pr_feedback": {"gh_command": str(gh)},
                "notify_command": [sys.executable, str(self.base / "notify.py")],
                "fix": {"enabled": True, "repos": ["demo-org/tools"], "session_command": [
                    sys.executable, str(self.base / "opener.py"), "{name}", "{session_id}",
                    "{prompt}"], **fix}}

    def read(self, name):
        path = self.base / name
        return path.read_text() if path.exists() else ""

    def set_pulls(self, **states):
        self.pulls.write_text(json.dumps({k.lstrip("n"): v for k, v in states.items()}))


class FixerCase(FixerMixin, support.Workspace):
    def setUp(self):
        super().setUp()
        out = contextlib.redirect_stdout(io.StringIO())
        err = contextlib.redirect_stderr(io.StringIO())
        for stream in (out, err):
            stream.__enter__()
            self.addCleanup(stream.__exit__, None, None, None)
        self.cfg = self.config(**self.fixer_config())

    def weekly(self, *rows, name="2026-03-01", **kwargs):
        return self.finished_run(name, support.END, tasks=board(*rows, **kwargs))

    def daily(self, *rows, name="2026-03-02"):
        return self.finished_run(name, support.END, kind="daily", tasks=board(*rows))

    def ids(self, run_dir):
        return [row["id"] for row in fixer.queue(self.cfg, run_dir)]

    def launched(self, *rows):
        run_dir = self.weekly(*(rows or [("T1", "a", "todo")]))
        self.assertEqual(fixer.launch(self.cfg, run_dir), 0)
        return "retro-fix-2026-03-01"


class QueueTest(FixerCase):
    def test_new_rows_come_first_then_changed_then_oldest(self):
        self.weekly(("T1", "old", "todo · survived 2"), ("T2", "older", "todo"), name="2026-02-22")
        run_dir = self.weekly(("T1", "old", "todo · survived 3"),
                              ("T2", "older", "todo · 03-01: failed again"), ("T3", "new", "todo"))
        self.assertEqual(self.ids(run_dir), ["T3", "T2", "T1"])

    def test_only_todo_rows_outside_the_skipped_sections_are_queued(self):
        run_dir = self.weekly(("T1", "a", "todo"), ("T2", "b", "operator"), ("T3", "c", "pr(x)"),
                              ("T4", "d", "done"))
        tasks = run_dir / "TASKS.md"
        tasks.write_text(tasks.read_text() + "\n" + board(("T5", "e", "todo"), section="Memory files"))
        self.cfg.fix.skip_sections = ["^memory"]
        self.assertEqual(self.ids(run_dir), ["T1"])

    def test_a_daily_run_queues_the_weekly_board_under_its_own_rows(self):
        self.weekly(("T1", "a", "todo"), ("T2", "b", "todo"))
        self.assertEqual(self.ids(self.daily(("T2", "b", "done"), ("T3", "c", "todo"))), ["T3", "T1"])

    def test_a_row_the_new_weekly_board_dropped_is_not_queued(self):
        self.weekly(("T1", "a", "todo"), name="2026-02-22")
        self.assertEqual(self.ids(self.weekly(("T2", "b", "todo"))), ["T2"])

    def test_the_prefix_keeps_other_directories_off_the_board(self):
        self.cfg = self.config(**self.fixer_config(prefix="session-retro-"))
        for name in ("session-retro-2026-03-01", "other-work-retro-2026-02-28", "retro-2026-02-27"):
            path = self.output / name
            path.mkdir(parents=True)
            (path / "TASKS.md").write_text(board((f"T{len(name)}", "a", "todo")))
        run_dir = self.output / "session-retro-2026-03-01"
        self.assertEqual(self.ids(run_dir), ["T24"])
        self.assertEqual(runs.dirs(self.cfg), [run_dir])


class LaunchTest(FixerCase):
    def test_one_session_opens_with_a_complete_brief(self):
        name = self.launched()
        opened = self.read("opened").strip().split("\t")
        self.assertEqual(opened[0], name)
        brief = pathlib.Path(re.search(r"is (\S+BRIEF\.md)\.", opened[2]).group(1)).read_text()
        self.assertNotIn("{{", brief)
        self.assertIn("demo-org/tools", brief)
        self.assertEqual(self.read("sent"), "")

    def test_the_same_run_never_opens_a_second_session(self):
        self.launched()
        fixer.launch(self.cfg, self.output / "retro-2026-03-01")
        self.assertEqual(len(self.read("opened").splitlines()), 1)

    def test_a_session_that_did_not_open_alerts_and_can_be_retried(self):
        run_dir = self.weekly(("T1", "a", "todo"))
        with mock.patch.dict(os.environ, {"SESSION_FAIL": "1"}):
            self.assertEqual(fixer.launch(self.cfg, run_dir), command.FAILED_AND_TOLD)
            self.assertIn("did not open", self.read("sent"))
            with mock.patch.dict(os.environ, {"NOTIFY_FAIL": "1"}):
                self.assertEqual(fixer.launch(self.cfg, run_dir), 1)
        self.assertEqual(fixer.launch(self.cfg, run_dir), 0)
        self.assertTrue(self.read("opened"))

    def test_the_cap_holds_new_sessions_until_a_pr_is_settled(self):
        self.cfg.fix.max_open_prs = 2
        for number in (1, 2):
            fixer.record(self.cfg, "pr", launch="x", rows=[f"T{number}"], pr=f"{PR}{number}")
        self.set_pulls(n1="open")
        run_dir = self.weekly(("T9", "a", "todo"))
        fixer.launch(self.cfg, run_dir)
        self.assertEqual(self.read("opened"), "")
        self.assertIn(f"{PR}1\n{PR}2", self.read("sent"))
        self.set_pulls(n1="open", n2="merged")
        fixer.launch(self.cfg, run_dir)
        self.assertTrue(self.read("opened"))

    def test_a_silent_session_holds_its_slot_and_its_row_until_it_is_abandoned(self):
        self.cfg.fix.max_open_prs = 2
        rows = [("T1", "a", "todo"), ("T2", "b", "todo")]
        fixer.claim(self.cfg, self.launched(*rows), "T1")
        self.assertEqual(self.ids(self.output / "retro-2026-03-01"), ["T2"])
        fixer.launch(self.cfg, self.weekly(*rows, name="2026-03-08"))
        fixer.launch(self.cfg, self.weekly(*rows, name="2026-03-15"))
        self.assertEqual(len(self.read("opened").splitlines()), 2)
        self.assertIn("retro-fix-2026-03-01", self.read("sent"))
        self.cfg.fix.abandoned_days = 0
        self.assertEqual(self.ids(self.output / "retro-2026-03-15"), ["T1", "T2"])

    def test_an_empty_queue_opens_nothing(self):
        fixer.launch(self.cfg, self.weekly(("T1", "a", "done")))
        self.assertEqual(self.read("opened") + self.read("sent"), "")

    def test_the_opening_prompt_is_a_launcher_prompt_in_the_example_config(self):
        self.launched()
        example = json.loads((support.PACKAGE / "templates" / "config.example.json").read_text())
        prompt = self.read("opened").strip().split("\t")[2]
        self.assertRegex(prompt, example["launcher_prompt_regex"])


class HandoverTest(FixerCase):
    def test_a_ready_pr_is_sent_link_first_and_closes_the_row(self):
        name = self.launched()
        self.set_pulls(n7="open")
        fixer.done(self.cfg, name, ["T1"], f"{PR}7", "It was wrong; now it is right.")
        self.assertEqual(self.read("sent").splitlines()[0], f"{PR}7")
        self.assertEqual(fixer.outcomes(self.cfg), {"T1": f"pr({PR}7)"})
        self.assertEqual(self.ids(self.output / "retro-2026-03-01"), [])

    def test_handing_over_the_same_pr_twice_alerts_and_counts_once(self):
        name = self.launched()
        self.set_pulls(n7="open")
        for _ in range(2):
            fixer.done(self.cfg, name, ["T1"], f"{PR}7", "s")
        self.assertEqual(self.read("sent").count(f"{PR}7"), 1)
        self.assertEqual(fixer.waiting_prs(self.cfg), [f"{PR}7"])

    def test_a_pr_that_is_not_ready_is_refused(self):
        name = self.launched()
        self.set_pulls(n1="draft", n2="closed", n3="merged", n9="open")
        other = "https://github.com/someone/else/pull/9"
        for url in (f"{PR}1", f"{PR}2", f"{PR}3", f"{PR}404", other, "not a url"):
            with self.assertRaises(fixer.FixError, msg=url):
                fixer.done(self.cfg, name, ["T1"], url, "s")
        self.assertEqual(self.read("sent"), "")
        self.assertEqual(fixer.outcomes(self.cfg), {})

    def test_a_row_outside_the_queue_is_refused(self):
        name = self.launched()
        self.set_pulls(n1="open")
        with self.assertRaises(fixer.FixError):
            fixer.done(self.cfg, name, ["T99"], f"{PR}1", "s")
        with self.assertRaises(fixer.FixError):
            fixer.skip(self.cfg, "retro-fix-none", "T1", "r")

    def test_a_failed_alert_is_not_recorded_as_handed_over(self):
        name = self.launched()
        self.set_pulls(n1="open")
        with mock.patch.dict(os.environ, {"NOTIFY_FAIL": "1"}):
            with self.assertRaises(fixer.FixError):
                fixer.done(self.cfg, name, ["T1"], f"{PR}1", "s")
        self.assertEqual(fixer.outcomes(self.cfg), {})

    def test_outcomes_follow_the_pr_and_a_rejected_fix_is_not_retried(self):
        name = self.launched(("T1", "a", "todo"), ("T2", "b", "todo"), ("T3", "c", "todo"))
        self.set_pulls(n1="open", n2="open")
        fixer.done(self.cfg, name, ["T1"], f"{PR}1", "s")
        fixer.done(self.cfg, name, ["T2"], f"{PR}2", "s")
        fixer.skip(self.cfg, name, "T3", "ran it, works")
        self.set_pulls(n1="merged", n2="closed")
        self.assertEqual(fixer.waiting_prs(self.cfg), [])
        found = fixer.outcomes(self.cfg)
        self.assertTrue(found["T1"].startswith("done"))
        self.assertTrue(found["T2"].startswith("operator"))
        self.assertIn("ran it, works", found["T3"])
        self.assertEqual(self.ids(self.output / "retro-2026-03-01"), [])


class WatchTest(FixerCase):
    def at(self, minutes):
        launch = fixer.of(fixer.ledger(self.cfg), "launch")[0]
        return fixer.watch(self.cfg, launch["at"] + minutes * 60)

    def test_a_silent_session_alerts_once(self):
        self.launched()
        self.at(179)
        self.assertEqual(self.read("sent"), "")
        self.at(181)
        self.at(300)
        self.assertEqual(self.read("sent").count("has reported no PR"), 1)

    def test_a_session_that_reported_is_never_overdue(self):
        name = self.launched()
        fixer.none(self.cfg, name, "every row was already fixed")
        self.at(500)
        self.assertNotIn("has reported no PR", self.read("sent"))


class DriverLaunchTest(FixerMixin, DriverCase):
    def drive(self, mode=None, **args):
        overrides = self.fixer_config()
        overrides["agent_command"] = [sys.executable, str(self.agent), "{outdir}"]
        cfg = self.config(**overrides)
        env = {"AGENT_MODE": mode} if mode else {}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(fixer, "launch") as launch:
            driver.drive(cfg, support.make_args(**args))
        return launch

    def test_a_session_opens_after_a_delivered_and_after_a_quiet_run(self):
        for kind in ("weekly", "daily"):
            launch = self.drive(kind=kind)
            self.assertEqual(launch.call_count, 1, kind)
            self.assertTrue(pathlib.Path(launch.call_args.args[1], runs.OUTCOME_MARKER).exists())

    def test_no_session_opens_after_a_run_that_failed_or_a_dry_run(self):
        self.assertEqual(self.drive(mode="nothing", kind="weekly").call_count, 0)
        self.assertEqual(self.drive(kind="weekly", dry_run=True).call_count, 0)


class ConfigTest(support.Workspace):
    def test_enabling_needs_a_session_command_and_a_repo_allowlist(self):
        for fix in ({"enabled": True}, {"enabled": True, "session_command": ["x"]},
                    {"enabled": True, "repos": ["a/b"]}):
            with self.assertRaises(configmod.ConfigError):
                self.config(fix=fix)

    def test_off_by_default(self):
        run_dir = self.finished_run("2026-03-01", support.END, tasks=board(("T1", "a", "todo")))
        self.assertEqual(fixer.launch(self.config(), run_dir), 0)
        self.assertFalse((self.state / fixer.LEDGER).exists())


class CliTest(FixerCase):
    def test_a_refusal_exits_nonzero_with_the_reason(self):
        self.launched()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["--config", self.cfg.path, "fix", "done", "--launch",
                             "retro-fix-2026-03-01", "--rows", "T1", "--pr", f"{PR}5",
                             "--summary", "s"])
        self.assertEqual(code, 1)
        self.assertIn("could not read", err.getvalue())


if __name__ == "__main__":
    unittest.main()
