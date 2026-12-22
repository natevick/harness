import json
import unittest

import support

from retro import config as configmod
from retro import driver


class ShippedTemplatesTest(support.Workspace):
    def example(self):
        return json.loads((support.PACKAGE / "templates" / "config.example.json").read_text())

    def test_the_example_config_loads_without_edits(self):
        path = self.base / "example.json"
        path.write_text(json.dumps(self.example()))
        self.assertEqual(configmod.load(path).transcripts.adapter, "claude-code")

    def test_the_shipped_allowlist_has_no_write_rule(self):
        command = self.example()["agent_command"]
        self.assertFalse([part for part in command if part.startswith("Write(") or part == "Write"])
        self.assertIn("Edit(/{output_dir}/**)", command)

    def test_the_write_rule_renders_as_an_absolute_path(self):
        path = self.base / "example.json"
        path.write_text(json.dumps(dict(self.example(), output_dir="/work/runs")))
        argv = driver.agent_argv(configmod.load(path), "P", self.base / "f", self.base / "o")
        self.assertIn("Edit(//work/runs/**)", argv)

    def test_the_shipped_allowlist_grants_no_interpreter_or_shell(self):
        allowed = {"jq", "date", "wc", "ls", "stat", "grep", "head", "tail"}
        granted = {part[len("Bash("):].split(":")[0] for part in self.example()["agent_command"]
                   if part.startswith("Bash")}
        self.assertEqual(granted - allowed, set())

    def test_the_shipped_allowlist_grants_no_network_or_gh(self):
        command = " ".join(self.example()["agent_command"])
        for word in ("gh", "curl", "WebFetch", "git"):
            self.assertNotRegex(command, rf"Bash\({word}\b")
            self.assertNotIn(f"{word}:", command.replace("Bash(", ""))

    def test_the_example_config_has_every_documented_default_key(self):
        shipped = self.example()
        self.assertFalse(set(shipped) - set(configmod.DEFAULTS))
        self.assertFalse(shipped["pr_feedback"]["enabled"])


if __name__ == "__main__":
    unittest.main()
