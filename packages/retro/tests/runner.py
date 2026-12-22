import pathlib
import sys
import unittest

here = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(here))

result = unittest.TextTestRunner(verbosity=1).run(
    unittest.defaultTestLoader.discover(str(here), pattern="test_*.py"))
bad = len(result.failures) + len(result.errors)
if result.testsRun == 0:
    bad += 1
print(f"{result.testsRun - bad} passed, {bad} failed")
sys.exit(1 if bad else 0)
