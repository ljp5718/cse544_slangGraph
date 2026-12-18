"""The three slangGraph examples (`examples/graph_0*.py`) run as written, from start to end.

Each one is run as its own program, as a reader would run it, with every answer yes (`--yes`) where it asks. The
checks are on what it prints: what the model sees for each call, and how many questions were asked.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import unittest

if shutil.which("cedar") is None and os.path.exists(os.path.expanduser("~/.cargo/bin/cedar")):
    os.environ["PATH"] = os.path.expanduser("~/.cargo/bin") + os.pathsep + os.environ.get("PATH", "")

UNFURL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE = os.path.dirname(UNFURL)


def setUpModule() -> None:
    if shutil.which("cedar") is None:
        raise unittest.SkipTest("the cedar program is not installed")


class GraphExamples(unittest.TestCase):
    def run_example(self, name: str, *args: str) -> str:
        done = subprocess.run(
            [sys.executable, os.path.join(UNFURL, "examples", name), *args],
            capture_output=True,
            text=True,
            env=dict(os.environ, PYTHONPATH=WORKSPACE),
            timeout=300,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_the_quickstart_asks_once_and_the_second_call_asks_nothing(self) -> None:
        out = self.run_example("graph_01_quickstart.py", "--yes")
        self.assertIn("call 1: the model sees 'Water the plants.' (success); questions asked: 1", out)
        self.assertIn("call 2: the model sees 'Water the plants.' (success); questions asked: 0", out)
        self.assertIn("file read @{unfurl_1} need", out)
        self.assertIn('"by": "engine"', out)

    def test_the_two_kinds_of_no(self) -> None:
        out = self.run_example("graph_02_refusals.py")
        self.assertIn("call-1: success: deleted old.log", out)
        self.assertIn("call-2: error: Access denied by security: unfurl:refused:no: file::delete", out)
        self.assertIn("old.log is deleted; important.txt is still there", out)
        self.assertIn("the graph raised HostExecutionError: unfurl:refused_at_stop:no: file::delete", out)
        self.assertIn("the call ended 'refused at a stop' after 3 questions", out)
        self.assertIn("a.tmp is still there; b.tmp is still there", out)

    def test_a_policy_decides_first_and_a_forbid_is_never_asked(self) -> None:
        out = self.run_example("graph_03_policy.py", "--yes")
        self.assertIn("docs/guide.txt: questions asked: 0; the model sees (success) 'Read me first.'", out)
        self.assertIn("notes/todo.txt: questions asked: 1; the model sees (success) 'Buy milk.'", out)
        self.assertIn("secrets/key.txt: questions asked: 0; the model sees (error)", out)
        self.assertIn("mac:forbid", out)
        self.assertIn('resource.selector == "<world>/notes/todo.txt"', out)


if __name__ == "__main__":
    unittest.main()
