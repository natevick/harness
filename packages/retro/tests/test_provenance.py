import importlib
import pathlib
import re
import unittest

DOC = pathlib.Path(__file__).resolve().parent.parent / "docs" / "provenance.md"
REF = re.compile(r"`(test_\w+)\.(\w+)(?:\.(\w+))?`")
SHELL = re.compile(r"`tests/(\w+\.sh)`")


def rows():
    return [line for line in DOC.read_text().splitlines()
            if line.startswith("| ") and not line.startswith(("| Rule", "| ---"))]


class ProvenanceTest(unittest.TestCase):
    def test_every_rule_names_a_test_that_exists(self):
        self.assertGreater(len(rows()), 20)
        for row in rows():
            cell = row.split(" | ")[-1]
            refs, scripts = REF.findall(cell), SHELL.findall(cell)
            self.assertTrue(refs or scripts, f"no test named for: {row[:80]}")
            for script in scripts:
                self.assertTrue((DOC.parent.parent / "tests" / script).exists(), script)
            for module, cls, method in refs:
                target = getattr(importlib.import_module(module), cls, None)
                self.assertIsNotNone(target, f"{module}.{cls} does not exist")
                if method:
                    self.assertTrue(hasattr(target, method), f"{module}.{cls}.{method} missing")


if __name__ == "__main__":
    unittest.main()
