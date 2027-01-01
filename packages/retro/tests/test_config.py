import json
import os
import pathlib
import tempfile
import unittest

import support

from retro import adapters, cli
from retro import config as configmod


class ConfigTest(support.Workspace):
    def write(self, data):
        path = self.base / "raw.json"
        path.write_text(json.dumps(data))
        return path

    def test_defaults_fill_in_everything_unspecified(self):
        cfg = configmod.load(self.write({}))
        self.assertEqual((cfg.weekly_day, cfg.limits.cluster_size, cfg.pr_feedback.enabled),
                         ("sunday", 6, False))

    def test_a_typo_in_a_key_is_an_error_not_a_silent_default(self):
        with self.assertRaisesRegex(configmod.ConfigError, "unknown config keys.*limitz"):
            configmod.load(self.write({"limitz": {}}))
        with self.assertRaisesRegex(configmod.ConfigError, "unknown config keys.*cluster_sise"):
            configmod.load(self.write({"limits": {"cluster_sise": 3}}))

    def test_a_wrong_type_is_named(self):
        with self.assertRaisesRegex(configmod.ConfigError, "limits.cluster_size must be int"):
            configmod.load(self.write({"limits": {"cluster_size": "six"}}))

    def test_relative_paths_resolve_against_the_config_file(self):
        cfg = configmod.load(self.write({"output_dir": "out", "transcripts": {"root": "t"}}))
        base = self.base.resolve()
        self.assertEqual(cfg.output_dir, str(base / "out"))
        self.assertEqual(cfg.transcripts.root, str(base / "t"))

    def test_pr_feedback_needs_an_author_and_an_owner_allowlist(self):
        with self.assertRaisesRegex(configmod.ConfigError, "owners"):
            configmod.load(self.write({"pr_feedback": {"enabled": True, "author": "a"}}))

    def test_an_unknown_timezone_or_weekday_is_refused(self):
        with self.assertRaises(configmod.ConfigError):
            configmod.load(self.write({"timezone": "Mars/Olympus"}))
        with self.assertRaises(configmod.ConfigError):
            configmod.load(self.write({"weekly_day": "funday"}))

    def test_a_missing_or_malformed_file_is_a_config_error(self):
        with self.assertRaises(configmod.ConfigError):
            configmod.load(self.base / "absent.json")
        (self.base / "bad.json").write_text("{")
        with self.assertRaises(configmod.ConfigError):
            configmod.load(self.base / "bad.json")

    def test_an_unknown_adapter_names_the_shipped_ones(self):
        with self.assertRaisesRegex(adapters.UnknownAdapter, "claude-code"):
            adapters.get_adapter("codex")


class AdapterTest(support.Workspace):
    def test_files_split_sessions_from_subagent_logs(self):
        self.session("a", ["{}"])
        self.session("b", ["{}"], folder=self.transcripts / "a" / "subagents")
        main, sub, errors = adapters.ClaudeCode().files(self.base / "transcripts")
        self.assertEqual(([p.stem for p in main], [p.stem for p in sub], errors),
                         (["a"], ["b"], []))

    def test_a_remote_control_copy_is_read_only_when_its_parent_is_missing(self):
        self.session("a", ["{}"])
        self.session("a", ["{}"], folder=self.transcripts / "a" / "remote-control")
        orphan = self.session("b", ["{}"], folder=self.transcripts / "b" / "remote-control")
        other = self.session("c", ["{}"], folder=self.transcripts / "a" / "remote-control")
        elsewhere = self.session("a", ["{}"], folder=self.transcripts / "a" / "exports")
        main, _, _ = adapters.ClaudeCode().files(self.base / "transcripts")
        self.assertEqual(set(main), {self.transcripts / "a.jsonl", orphan, other, elsewhere})

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads anything")
    def test_an_unreadable_subdirectory_is_reported_not_skipped(self):
        self.locked_dir()
        self.session("a", ["{}"])
        _, _, errors = adapters.ClaudeCode().files(self.base / "transcripts")
        self.assertEqual(len(errors), 1)
        self.assertIn("locked", errors[0])

    def test_slash_commands_are_read_from_user_records(self):
        event = adapters.ClaudeCode().event(support.human(
            support.END, "<command-name>/model</command-name>"))
        self.assertEqual((event["role"], event["commands"]), ("synthetic", ["/model"]))

    def test_tool_results_carry_the_error_flag_and_text(self):
        event = adapters.ClaudeCode().event(support.tool_error(support.END, "t3", "no such file"))
        self.assertEqual(event["tool_results"], [{"id": "t3", "is_error": True,
                                                  "text": "no such file"}])


class TurnSplitTest(unittest.TestCase):
    def classify(self, line):
        event = adapters.ClaudeCode().event(line)
        return event["role"], event["text"]

    def test_list_form_synthetic_blocks_are_not_operator_messages(self):
        for text in ("[Request interrupted by user]", "Caveat: The messages below were x",
                     "This session is being continued from a previous one",
                     "<system-reminder>reminder</system-reminder>"):
            line = support.human_blocks(support.END, [text])
            self.assertEqual(self.classify(line)[0], "synthetic", text)

    def test_a_typed_block_beside_a_reminder_is_a_human_turn_without_the_reminder(self):
        line = support.human_blocks(support.END, ["<system-reminder>r</system-reminder>",
                                                  "please check the parser"])
        self.assertEqual(self.classify(line), ("human", "please check the parser"))

    def test_the_block_type_key_never_leaks_into_the_text(self):
        line = support.human_blocks(support.END, ["a typed question about the build"])
        self.assertEqual(self.classify(line), ("human", "a typed question about the build"))

    def test_meta_and_summary_records_are_synthetic_even_when_the_text_looks_typed(self):
        for extra in ({"isMeta": True}, {"isCompactSummary": True}):
            line = support.human_blocks(support.END, ["please check the parser"], **extra)
            self.assertEqual(self.classify(line)[0], "synthetic", extra)

    def test_origin_decides_when_the_transcript_records_it(self):
        typed = {"origin": {"kind": "human"}, "promptSource": "typed"}
        hook = {"origin": {"kind": "human"}, "promptSource": "hook"}
        other = {"origin": {"kind": "task-notification"}}
        roles = [self.classify(support.human_blocks(support.END, ["please check it"], **e))[0]
                 for e in (typed, hook, other)]
        self.assertEqual(roles, ["human", "synthetic", "synthetic"])

    def test_a_queued_mid_turn_message_from_the_operator_is_a_human_turn(self):
        line = support.queued(support.END, "please also check the parser")
        self.assertEqual(self.classify(line), ("human", "please also check the parser"))

    def test_queued_notifications_peers_and_non_prompts_are_not_operator_turns(self):
        for line in (support.queued(support.END, "job finished", kind="task-notification"),
                     support.queued(support.END, "a message from a peer", kind="peer"),
                     support.queued(support.END, "/compact", mode="slash-command")):
            self.assertEqual(self.classify(line)[0], "other", line)

    def test_a_queued_reminder_is_synthetic(self):
        line = support.queued(support.END, "<system-reminder>x</system-reminder>")
        self.assertEqual(self.classify(line)[0], "synthetic")

    def test_a_queued_message_already_delivered_as_a_user_record_counts_once(self):
        delivered = json.loads(support.human(support.END, "please check the parser"))
        delivered["uuid"] = "src-1"
        lines = [json.dumps(delivered), support.queued(support.END + 1, "please check the parser")]
        path = pathlib.Path(tempfile.mkdtemp()) / "s.jsonl"
        path.write_text("\n".join(lines) + "\n")
        roles = [e["role"] for e in adapters.ClaudeCode().events(path)]
        self.assertEqual(roles.count("human"), 1)

    def test_tool_results_and_images_are_not_turns_at_all(self):
        self.assertEqual(self.classify(support.tool_error(support.END))[0], "other")

    def test_a_session_of_mostly_synthetic_records_counts_only_the_typed_turns(self):
        records = [support.human_blocks(support.END + i, ["<system-reminder>x</system-reminder>"])
                   for i in range(5)]
        records += [support.human_blocks(support.END + 9, ["please check the parser"], isMeta=True),
                    support.human_blocks(support.END + 10, ["a real question here"])]
        humans = [adapters.ClaudeCode().event(r)["role"] for r in records].count("human")
        self.assertEqual(humans, 1)


class CliTest(support.Workspace):
    def test_a_bad_config_exits_two_with_a_message(self):
        self.assertEqual(cli.main(["--config", str(self.base / "absent.json"), "collect"]), 2)

    def test_an_unshipped_adapter_exits_two(self):
        path = self.base / "c.json"
        path.write_text(json.dumps({"transcripts": {"adapter": "codex"}}))
        self.assertEqual(cli.main(["--config", str(path), "collect"]), 2)

    def test_adjudicate_and_renew_append_history_rows(self):
        self.config()
        path = str(self.base / "config.json")
        self.assertEqual(cli.main(["--config", path, "adjudicate", "--date", "2026-03-01",
                                   "--empty-weeks", "2"]), 0)
        self.assertEqual(cli.main(["--config", path, "renew", "--date", "2026-03-08"]), 0)
        rows = [json.loads(line) for line in
                (self.state / "history.jsonl").read_text().splitlines()]
        self.assertEqual([r.get("event") or r["empty_adopt_weeks_since_renewal"] for r in rows],
                         [2, "operator_renewed"])


if __name__ == "__main__":
    unittest.main()
