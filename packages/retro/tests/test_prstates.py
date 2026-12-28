import contextlib
import io
import json
import unittest
from unittest import mock

import support
from retro import cli, prfeedback, prstates, runs
from retro import config as configmod

MERGED = "2026-02-28T10:00:00Z"
PULLS = {
    "repos/demo-org/a/pulls/1": {"state": "closed", "merged_at": MERGED},
    "repos/demo-org/a/pulls/2": {"state": "closed", "merged_at": None, "closed_at": MERGED},
    "repos/other-org/b/pulls/3": {"state": "open"},
    "repos/demo-org/twin/pulls/4": {"state": "open"},
    "repos/other-org/twin/pulls/4": {"state": "open"},
    "repos/stranger/x/pulls/6": {"state": "open"},
}
FEEDBACK = {"enabled": True, "author": "me", "owners": ["demo-org", "other-org"]}


def fake(path):
    if path.startswith("search/"):
        return {"total_count": 0, "items": []}
    if path == "repos/demo-org/a/pulls/9":
        raise prfeedback.GhError("exit 1")
    if path not in PULLS:
        raise prfeedback.GhMissing(path)
    return PULLS[path]


class RefsTest(unittest.TestCase):
    def test_every_way_a_row_names_a_pull_request(self):
        cases = [("see demo-org/a#1", [("demo-org", "a", 1)]),
                 ("https://github.com/Demo-Org/A/pull/2 failed", [("demo-org", "a", 2)]),
                 ("my-repo #12 is open", [(None, "my-repo", 12)]),
                 ("my-repo#5, #6 and #7", [(None, "my-repo", n) for n in (5, 6, 7)]),
                 ("a#1 is done. Later #8 came", [(None, "a", 1), (None, None, 8)]),
                 ("step #3", [(None, None, 3)]), ("no reference", [])]
        for text, want in cases:
            self.assertEqual(prstates.refs(text), want, text)


class StatesTest(support.Workspace):
    def states(self, rows, runner=fake):
        cfg = self.config(pr_feedback=FEEDBACK)
        got = prstates.fetch({"cfg": cfg, "shared": {}, "gh_runner": runner},
                             {k: prstates.refs(v) for k, v in rows.items()})
        return got, {p["pr"]: p["state"] for p in got["prs"]}

    def test_a_state_is_read_and_an_unreadable_one_is_never_open(self):
        got, states = self.states({
            "T1": "demo-org/a#1 and demo-org/a#2", "T2": "b#3", "T3": "twin#4", "T4": "gone#5",
            "T5": "stranger/x#6", "T6": "#7"})
        self.assertEqual(states, {
            "demo-org/a#1": "merged", "demo-org/a#2": "closed", "other-org/b#3": "open",
            "twin#4": "UNMEASURED", "gone#5": "UNMEASURED", "stranger/x#6": "UNMEASURED",
            "#7": "UNMEASURED"})
        self.assertEqual(got["status"], "MEASURED")

    def test_a_failed_read_makes_the_whole_lookup_unmeasured(self):
        got, states = self.states({"T1": "demo-org/a#9"})
        self.assertEqual((got["status"], states["demo-org/a#9"]), ("UNMEASURED", "UNMEASURED"))

    def test_an_unexpected_error_is_unmeasured_and_never_ends_the_run(self):
        def broken(path, owner=None):
            raise ValueError("bad shape")
        got, states = self.states({"T1": "demo-org/a#1"}, broken)
        self.assertEqual((got["status"], states), ("UNMEASURED", {"demo-org/a#1": "UNMEASURED"}))
        self.assertIn("ValueError", got["reasons"][0])

    def test_missing_pull_requests_do_not_spend_the_failure_budget(self):
        guard = prfeedback.RunGuard(fake, self.config().limits)
        for number in range(20):
            with self.assertRaises(prfeedback.GhMissing):
                guard(f"repos/demo-org/gone/pulls/{number}")
        self.assertEqual((guard.failures, guard.tripped), (0, None))

    def test_each_open_row_on_the_board_quotes_its_pull_requests(self):
        self.finished_run("2026-02-22", support.END - 7 * support.DAY, tasks=(
            "| id | task | status |\n|---|---|---|\n"
            f"| T1 | {'long ' * 60} hold demo-org/a#1 | todo |\n| T2 | x | pr(b#3) |\n"
            "| T3 | demo-org/a#2 | done |\n"))
        self.seed_sessions(2)
        _, outdir = self.collect(self.config(pr_feedback=FEEDBACK), extra={"gh_runner": fake})
        manifest = self.manifest(outdir)
        self.assertEqual(manifest["previous_retro"]["tasks"]["stale"][0]["prs"],
                         [f"demo-org/a#1: merged {MERGED}"])
        self.assertEqual([p["pr"] for p in manifest["pr_states"]["prs"]],
                         ["demo-org/a#1", "other-org/b#3"])

    def test_the_command_answers_for_one_pull_request(self):
        self.config(pr_feedback=FEEDBACK)
        out = io.StringIO()
        with mock.patch.object(prfeedback, "gh_runner", return_value=fake), \
                contextlib.redirect_stdout(out):
            cli.main(["--config", str(self.base / "config.json"), "pr-state", "demo-org/a#1", "hm"])
        self.assertEqual(out.getvalue().splitlines()[0], f"demo-org/a#1: merged {MERGED}")
        self.assertIn("hm: UNMEASURED", out.getvalue())


class CredentialsTest(support.Workspace):
    def test_each_owner_uses_its_own_command_and_search_asks_every_credential_once(self):
        cfg = self.config(pr_feedback=dict(
            FEEDBACK, owners=["demo-org", "other-org", "third-org"], gh_command="plain-gh",
            owner_commands={"other-org": ["env", "X=1", "gh"]}))
        self.assertEqual(prfeedback.gh_argv(cfg, "repos/Other-Org/b/pulls/3")[:3],
                         ["env", "X=1", "gh"])
        self.assertEqual(prfeedback.gh_argv(cfg, "repos/demo-org/a/pulls/1")[0], "plain-gh")
        asked = []

        def run(path, owner=None):
            asked.append(prfeedback.gh_argv(cfg, path, owner)[0])
            row = {"repository_url": "https://api/repos/demo-org/a", "number": 1}
            return {"total_count": 1, "items": [row]}

        self.assertEqual(len(prfeedback.search(run, cfg, 0)), 1)
        self.assertEqual(sorted(asked), ["env", "plain-gh"])

    def test_a_404_on_a_pull_request_is_missing_and_elsewhere_it_is_an_error(self):
        gh = self.base / "gh"
        gh.write_text("#!/bin/sh\necho 'gh: Not Found (HTTP 404)' >&2\nexit 1\n")
        gh.chmod(0o755)
        run = prfeedback.gh_runner(self.config(pr_feedback=dict(FEEDBACK, gh_command=str(gh))))
        with self.assertRaises(prfeedback.GhMissing):
            run("repos/demo-org/a/pulls/1")
        with self.assertRaises(prfeedback.GhError) as caught:
            run("repos/demo-org/a/pulls/1/files")
        self.assertNotIsInstance(caught.exception, prfeedback.GhMissing)

    def test_our_own_review_bot_is_self_on_its_repo_only_and_its_text_is_withheld(self):
        cfg = self.config(pr_feedback=dict(
            FEEDBACK, self_bots=[{"repo": "demo-org/a", "login_regex": r"demo-\d+\[bot\]"}]))
        row = {"user": {"login": "demo-7[bot]", "type": "Bot"}, "body": "x"}
        ours, theirs = (prfeedback.make_item("review", row, repo, 1, "at", cfg)
                        for repo in ("demo-org/a", "demo-org/z"))
        self.assertEqual((ours["tag"], theirs["tag"]), ("self", "bot"))
        self.assertFalse(prfeedback.body_trusted(ours, []))

    def test_malformed_credentials_or_bots_are_refused(self):
        for bad in ({"owner_commands": {"a": "gh"}}, {"self_bots": ["x"]}):
            with self.assertRaises(configmod.ConfigError):
                self.config(pr_feedback=dict(FEEDBACK, **bad))


class SiteTest(support.Workspace):
    def test_an_expectation_under_an_old_metric_name_is_still_scored(self):
        previous = self.finished_run("2026-02-22", 0, synthesis=(
            "## Pre-registered expectations for next retro\n- T1 · `old_name` `== 0` — x\n"))
        got = runs.scored(previous, "weekly", {"new_name": 0}, (), {"old_name": "new_name"})
        self.assertEqual(got["results"][0]["verdict"], "PASS")

    def test_the_sites_own_word_for_the_operator_keeps_a_row_stale(self):
        text = "| T1 | a | sam: decide |\n| T2 | b | done |\n"
        self.assertEqual([r["stale"] for r in runs.parse_tasks(text, "sam")], [True, False])
        self.assertEqual([r["stale"] for r in runs.parse_tasks(text)], [False, False])

    def test_site_notes_reach_the_reader_brief_and_must_exist(self):
        notes = self.base / "notes.md"
        notes.write_text("rules")
        self.seed_sessions(2)
        _, outdir = self.collect(self.config(site_notes=str(notes)))
        brief = (outdir / "BRIEF.md").read_text()
        self.assertIn(str(notes), brief)
        self.assertNotIn("{{", brief)
        with self.assertRaises(configmod.ConfigError):
            self.config(site_notes=str(self.base / "absent.md"))


if __name__ == "__main__":
    unittest.main()
