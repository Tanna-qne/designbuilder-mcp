"""Run static regression checks in isolated interpreters, without annual examples."""
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
CHECKS="""
import unittest, sys
skip={"test_synthetic_year","test_all_and_interop","test_no_partial_output"}
def cases(suite):
    for test in suite:
        if isinstance(test,unittest.TestSuite):
            yield from cases(test)
        elif test.id().split(".")[-1] not in skip:
            yield test
tests=unittest.TestSuite(cases(unittest.defaultTestLoader.discover(".")))
sys.exit(not unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful())
"""


if __name__=="__main__":
    failed=[]
    for folder in ("pipeline","dxf_import","lighting_oa","model_prep","offline_review"):
        print(folder,flush=True)
        if subprocess.run([sys.executable,"-c",CHECKS],cwd=ROOT/folder).returncode:
            failed.append(folder)
    if failed:
        sys.exit("Failed: "+", ".join(failed))
