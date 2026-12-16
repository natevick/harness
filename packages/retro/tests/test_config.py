import json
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
        main, sub = adapters.ClaudeCode().files(self.base / "transcripts")
        self.assertEqual(([p.stem for p in main], [p.stem for p in sub]), (["a"], ["b"]))

    def test_slash_commands_are_read_from_user_records(self):
        event = adapters.ClaudeCode().event(support.human(
            support.END, "<command-name>/model</command-name>"))
        self.assertEqual((event["role"], event["commands"]), ("synthetic", ["/model"]))

    def test_tool_results_carry_the_error_flag_and_text(self):
        event = adapters.ClaudeCode().event(support.tool_error(support.END, "t3", "no such file"))
        self.assertEqual(event["tool_results"], [{"id": "t3", "is_error": True,
                                                  "text": "no such file"}])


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
