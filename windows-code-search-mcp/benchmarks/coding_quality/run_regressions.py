"""Load one pinned regression module against the candidate source tree."""
from pathlib import Path
import importlib.util
import sys
import unittest

root, test_file = (Path(arg).resolve() for arg in sys.argv[1:])
sys.path.insert(0, str(root))
spec = importlib.util.spec_from_file_location("trusted_regression", test_file)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromModule(module))
raise SystemExit(0 if result.wasSuccessful() and result.testsRun else 1)
