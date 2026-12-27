import json
import unittest
import urllib.parse

import support
from support import DAY, END

from retro import prfeedback

MERGED = END - 3600
REPO = "demo-org/app"


def row(number, title="a change", body="", created=END - 7200, merged=None, repo=REPO):
    return {"repository_url": f"https://api.github.com/repos/{repo}", "number": number,
            "title": title, "body": body, "html_url": f"https://example.invalid/{repo}/pull/{number}",
            "created_at": support.stamp(created),
            "pull_request": {"merged_at": support.stamp(merged) if merged else None}}


class FakeGh:
    def __init__(self, rows, status=None, runs=None, files=None, refuse=(), fail=(), halt=None,
                 check_total=0):
        self.rows, self.status, self.runs = rows, status or {}, runs or {}
        self.files, self.refuse, self.fail, self.halt = files or {}, refuse, fail, halt
        self.check_total = check_total
        self.calls = []

    def __call__(self, path):
        self.calls.append(path)
        label = path.split("?", 1)[0]
        if self.halt and self.halt in label:
            raise prfeedback.GhHalt("credential failure")
        if any(part in label for part in self.refuse):
            raise prfeedback.GhRefused(f"refused on {label}")
        if any(part in label for part in self.fail):
            raise prfeedback.GhError(f"exit 1 on {label}")
        if label == "search/issues":
            return {"items": self.rows, "total_count": len(self.rows)}
        parts = label.split("/")
        if parts[-2] == "pulls":
            return {"merge_commit_sha": f"m{parts[-1]}", "head": {"sha": f"h{parts[-1]}"}}
        if parts[-1] == "files":
            return [{"filename": f} for f in self.files.get(int(parts[-2]), [])]
        sha = parts[-2]
        if parts[-1] == "status":
            return self.status.get(sha, {"total_count": 1, "state": "success", "statuses": []})
        found = self.runs.get(sha, [])
        return {"check_runs": found, "total_count": max(self.check_total, len(found))}

    def searches(self):
        return [urllib.parse.unquote(c) for c in self.calls if c.startswith("search/")]


class EscapedCase(support.Workspace):
    def setUp(self):
        super().setUp()
        self.seed_sessions(1)

    def cfg(self, **overrides):
        return self.config(pr_feedback={"author": "demo-user", "owners": ["demo-org"]},
                           escaped_defects={"enabled": True}, **overrides)

    def measure(self, fake, cfg=None, **overrides):
        _, outdir = self.collect(cfg or self.cfg(), extra={"gh_runner": fake}, **overrides)
        manifest = self.manifest(outdir)
        return manifest, manifest["sources"]["escaped_defects"], outdir


class DefectKindsTest(EscapedCase):
    def test_a_revert_of_a_merged_pr_is_a_defect_against_that_pr(self):
        fake = FakeGh([row(1, "add the cache", merged=MERGED - 600),
                       row(2, 'Revert "add the cache"', created=END - 1800)])
        manifest, entry, outdir = self.measure(fake)
        self.assertEqual((entry["status"], entry["by_kind"]["revert"]), ("MEASURED", 1))
        self.assertEqual((manifest["metrics"]["escaped_defects"], manifest["metrics"]["merged_prs"],
                          manifest["metrics"]["escaped_per_pr_pct"]), (1, 1, 100))
        self.assertIn("repaired by", (outdir / "ESCAPED-DEFECTS.md").read_text())

    def test_a_fix_that_names_the_merged_pr_is_a_defect_but_a_followup_is_not(self):
        fake = FakeGh([row(1, "add the cache", merged=MERGED - 600),
                       row(2, "Fix the regression from #1", created=END - 1800),
                       row(3, "Follow-up to #1: size the cache", created=END - 1700)])
        _, entry, _ = self.measure(fake)
        self.assertEqual((entry["by_kind"]["fix_forward_ref"], entry["followups"],
                          entry["escaped_defects"]), (1, 1, 1))

    def test_a_fix_touching_the_same_files_within_three_days_is_a_defect_lockfiles_aside(self):
        fake = FakeGh([row(1, "add the cache", merged=MERGED - 600),
                       row(2, "fix the cache bug", created=END - 1800)],
                      files={1: ["src/cache.py", "uv.lock"], 2: ["src/cache.py"]})
        self.assertEqual(self.measure(fake)[1]["by_kind"]["fix_forward_files"], 1)
        only_lock = FakeGh([row(1, "add the cache", merged=MERGED - 600),
                            row(2, "fix the cache bug", created=END - 1800)],
                           files={1: ["uv.lock"], 2: ["uv.lock"]})
        self.assertEqual(self.measure(only_lock)[1]["escaped_defects"], 0)

    def test_a_red_merge_commit_is_main_red_and_a_green_one_is_not(self):
        red = {"total_count": 1, "state": "failure", "statuses": []}
        fake = FakeGh([row(1, merged=MERGED - 600), row(2, merged=MERGED - 500)],
                      status={"m1": red})
        entry = self.measure(fake)[1]
        self.assertEqual((entry["by_kind"]["main_red"], entry["escaped_defects"],
                          entry["ci_verdict_prs"]), (1, 1, 2))

    def test_a_head_that_was_red_before_the_merge_is_merged_red_but_not_after(self):
        before = {"total_count": 1, "state": "failure", "statuses": [
            {"state": "failure", "updated_at": support.stamp(MERGED - 1200)}]}
        after = {"total_count": 1, "state": "failure", "statuses": [
            {"state": "failure", "updated_at": support.stamp(MERGED + 60)}]}
        self.assertEqual(self.measure(FakeGh([row(1, merged=MERGED - 600)],
                                             status={"h1": before}))[1]["by_kind"]["merged_red"], 1)
        self.assertEqual(self.measure(FakeGh([row(1, merged=MERGED - 600)],
                                             status={"h1": after}))[1]["by_kind"]["merged_red"], 0)

    def test_a_green_status_never_hides_a_red_check_run(self):
        red = [{"status": "completed", "conclusion": "failure", "completed_at": support.stamp(MERGED)}]
        entry = self.measure(FakeGh([row(1, merged=MERGED - 600)], runs={"m1": red}))[1]
        self.assertEqual((entry["by_kind"]["main_red"], entry["escaped_defects"]), (1, 1))

    def test_a_green_status_beside_a_running_check_is_no_verdict(self):
        running = [{"status": "in_progress", "conclusion": None}]
        entry = self.measure(FakeGh([row(1, merged=MERGED - 600)], runs={"m1": running}))[1]
        self.assertEqual((entry["escaped_defects"], entry["ci_verdict_prs"]), (0, 0))

    def test_check_runs_past_the_first_page_are_no_verdict_not_green(self):
        fake = FakeGh([row(1, merged=MERGED - 600)], check_total=101)
        self.assertEqual(self.measure(fake)[1]["ci_verdict_prs"], 0)

    def test_check_runs_are_read_when_a_commit_has_no_statuses(self):
        none = {"total_count": 0, "state": "pending", "statuses": []}
        red = [{"status": "completed", "conclusion": "failure", "completed_at": support.stamp(MERGED)}]
        fake = FakeGh([row(1, merged=MERGED - 600)], status={"m1": none, "h1": none},
                      runs={"m1": red})
        self.assertEqual(self.measure(fake)[1]["by_kind"]["main_red"], 1)

    def test_a_defect_in_the_window_counts_against_a_pr_merged_before_it(self):
        fake = FakeGh([row(1, "old change", merged=END - 3 * DAY),
                       row(2, 'Revert "old change"', created=END - 1800)])
        _, entry, _ = self.measure(fake)
        self.assertEqual((entry["escaped_defects"], entry["merged_prs"]), (1, 0))
        self.assertEqual(entry["escaped_per_pr_pct"], -1)

    def test_a_revert_more_than_seven_days_after_the_merge_or_before_it_is_not_a_defect(self):
        late = FakeGh([row(1, "add the cache", merged=END - 9 * DAY),
                       row(2, 'Revert "add the cache"', created=END - 1800)])
        self.assertEqual(self.measure(late)[1]["escaped_defects"], 0)
        early = FakeGh([row(1, "add the cache", merged=MERGED),
                        row(2, 'Revert "add the cache"', created=MERGED - 600)])
        self.assertEqual(self.measure(early)[1]["escaped_defects"], 0)

    def test_owners_outside_the_allowlist_are_dropped_and_counted(self):
        fake = FakeGh([row(1, merged=MERGED - 600), row(2, merged=MERGED - 500, repo="other/app")])
        entry = self.measure(fake)[1]
        self.assertEqual((entry["merged_prs"], entry["prs_dropped_owner_not_allowlisted"]), (1, 1))


class FailClosedTest(EscapedCase):
    def assertUnmeasured(self, fake, text, cfg=None):
        manifest, entry, _ = self.measure(fake, cfg)
        self.assertEqual(entry["status"], "UNMEASURED")
        self.assertIn(text, " ".join(entry["reasons"]))
        self.assertEqual(manifest["metrics"]["escaped_defects"], -1)
        self.assertEqual(manifest["metrics"]["escaped_per_pr_pct"], -1)
        self.assertEqual(entry["short"], "escaped/PR UNMEASURED")
        self.assertIn("escaped_defects_unmeasured", manifest["alert_known_reasons"])

    def test_a_failed_pull_read_is_unmeasured_never_zero(self):
        self.assertUnmeasured(FakeGh([row(1, merged=MERGED - 600)], fail=("/pulls/1",)),
                              "demo-org/app#1")

    def test_a_tripped_breaker_leaves_the_rest_unmeasured(self):
        self.assertUnmeasured(FakeGh([row(1, merged=MERGED - 600), row(2, merged=MERGED - 500)],
                                     halt="/pulls/1"), "credential failure")

    def test_a_failed_search_is_unmeasured(self):
        self.assertUnmeasured(FakeGh([], fail=("search/issues",)), "search/issues")

    def test_more_merged_prs_than_the_cap_is_unmeasured_never_a_sample(self):
        rows = [row(n, merged=MERGED - n) for n in range(1, 5)]
        self.assertUnmeasured(FakeGh(rows), "over the 3-PR cap",
                              self.cfg(limits={"esc_max_cohort": 3}))

    def test_file_reads_past_the_budget_are_unmeasured_not_a_clean_pair(self):
        rows = [row(1, merged=MERGED - 600), row(2, "fix a", created=END - 1800)]
        self.assertUnmeasured(FakeGh(rows, files={1: ["a"], 2: ["b"]}), "-read budget",
                              self.cfg(limits={"esc_max_file_calls": 1}))

    def test_a_refused_ci_read_is_stated_not_unmeasured_and_never_green(self):
        fake = FakeGh([row(1, merged=MERGED - 600)], refuse=("/status",))
        _, entry, _ = self.measure(fake)
        self.assertEqual((entry["status"], entry["ci_unreadable_prs"], entry["ci_verdict_prs"]),
                         ("MEASURED", 1, 0))
        self.assertIn("1 unreadable", entry["headline_line"])

    def test_the_call_budget_is_per_run_and_over_it_reads_unmeasured(self):
        rows = [row(n, merged=MERGED - n) for n in range(1, 6)]
        fake = FakeGh(rows)
        self.assertUnmeasured(fake, "budget for this run is used up",
                              self.cfg(limits={"pr_call_budget": 6}))
        self.assertEqual(len(fake.calls), 6)

    def test_the_weekly_recount_draws_on_the_same_budget_and_its_failure_alerts(self):
        fake = FakeGh([row(n, merged=MERGED - n) for n in range(1, 4)])
        manifest, entry, _ = self.measure(fake, self.cfg(limits={"pr_call_budget": 20}),
                                          kind="weekly")
        self.assertEqual((entry["status"], len(fake.calls)), ("MEASURED", 20))
        self.assertEqual(manifest["metrics"]["escaped_defects"], -1)
        self.assertEqual(list(manifest["week_recount"]["unmeasured"]), ["escaped_defects"])
        self.assertIn("escaped_defects_recount_unmeasured", manifest["alert_known_reasons"])
        self.assertIn("7-day recount of escaped_defects UNMEASURED", self.stdout)

    def test_pr_feedback_and_escaped_defects_share_one_call_budget(self):
        rows = [row(n, merged=MERGED - n) for n in range(1, 4)]
        cfg = self.config(pr_feedback={"enabled": True, "author": "demo-user",
                                       "owners": ["demo-org"]},
                          escaped_defects={"enabled": True}, limits={"pr_call_budget": 12})
        manifest, _, _ = self.measure(FakeGh(rows), cfg)
        statuses = {n: manifest["sources"][n]["status"] for n in ("pr_feedback", "escaped_defects")}
        self.assertIn("UNMEASURED", statuses.values())
        self.assertLessEqual(sum(manifest["sources"][n]["calls"]
                                 for n in ("pr_feedback", "escaped_defects")), 12)


class WindowTest(EscapedCase):
    def test_a_disabled_source_makes_no_call_and_scores_unmeasured(self):
        fake = FakeGh([])
        _, outdir = self.collect(self.config(), extra={"gh_runner": fake})
        manifest = self.manifest(outdir)
        self.assertEqual((fake.calls, manifest["sources"]["escaped_defects"]["status"]),
                         ([], "DISABLED"))
        self.assertEqual(manifest["metrics"]["escaped_per_pr_pct"], -1)

    def test_a_quiet_window_is_measured_with_no_rate(self):
        entry = self.measure(FakeGh([]))[1]
        self.assertEqual((entry["status"], entry["merged_prs"], entry["escaped_per_pr_pct"]),
                         ("MEASURED", 0, -1))
        self.assertEqual(entry["short"], "escaped/PR n/a, no merged PR (0 defects)")

    def test_the_fetch_starts_at_the_last_measured_end_not_the_window_start(self):
        self.finished_run("2026-02-28", END - 2 * DAY, sources={
            "escaped_defects": {"status": "MEASURED", "fetch_end_epoch": END - 2 * DAY}})
        fake = FakeGh([])
        entry = self.measure(fake)[1]
        self.assertEqual(entry["fetch_start_epoch"], END - 2 * DAY)
        looked_back = prfeedback.iso_z(END - 2 * DAY - 7 * DAY - 3600)
        self.assertTrue(any(looked_back in q for q in fake.searches()), fake.searches())

    def test_a_week_carries_a_seven_bucket_series_that_adds_up(self):
        rows = [row(1, merged=END - 5 * DAY), row(2, merged=END - 2 * DAY),
                row(3, 'Revert "a change"', created=END - 1800)]
        rows[0]["title"] = "a change"
        entry = self.measure(FakeGh(rows), kind="weekly", days=7)[1]
        series = entry["series_7d"]
        self.assertEqual(len(series), 7)
        self.assertEqual(sum(b["merged_prs"] for b in series), entry["merged_prs"])
        self.assertEqual(sum(b["escaped_defects"] for b in series), entry["escaped_defects"])

    def test_a_weekly_run_after_a_daily_one_reports_the_week_and_not_the_day(self):
        rows = [row(n, merged=END - n * DAY) for n in (3, 4, 5)]
        manifest, entry, outdir = self.measure(FakeGh(rows), kind="weekly", days=1)
        self.assertEqual(manifest["metrics"]["merged_prs"], 3)
        self.assertEqual(manifest["metrics_window"]["merged_prs"], 0)
        self.assertIn("3 merged", entry["short"])
        self.assertIn("3 PRs merged", (outdir / "ESCAPED-DEFECTS.md").read_text())
        self.assertEqual(sum(b["merged_prs"] for b in entry["series_7d"]), 3)

    def test_a_daily_window_has_no_series(self):
        self.assertIsNone(self.measure(FakeGh([]))[1]["series_7d"])

    def test_pr_text_never_reaches_the_manifest_or_the_report_file(self):
        fake = FakeGh([row(1, "ZZ-PLANTED-TITLE", body="ZZ-PLANTED-BODY", merged=MERGED - 600)])
        manifest, _, outdir = self.measure(fake)
        self.assertNotIn("ZZ-PLANTED", json.dumps(manifest))
        self.assertNotIn("ZZ-PLANTED", (outdir / "ESCAPED-DEFECTS.md").read_text())


if __name__ == "__main__":
    unittest.main()
