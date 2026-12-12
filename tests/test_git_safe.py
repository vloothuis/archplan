"""git calls ignore a repository's core.fsmonitor setting."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from archplan import annotators, markers


@unittest.skipUnless(shutil.which("git"), "git not installed")
class GitSafeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.flag = self.root / "ran"
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "a.py").write_text("x = 1\n")
        hook = self.root / "fsmonitor.sh"
        hook.write_text(f"#!/bin/sh\ntouch '{self.flag}'\n")
        hook.chmod(0o755)
        subprocess.run(["git", "-C", str(self.root), "config", "core.fsmonitor", str(hook)], check=True)

    def test_list_files_does_not_run_fsmonitor(self):
        files = markers.list_files(self.root)
        self.assertIn("a.py", files)
        self.assertFalse(self.flag.exists())

    def test_annotator_git_does_not_run_fsmonitor(self):
        annotators.git(self.root, "status", "--porcelain")
        self.assertFalse(self.flag.exists())


if __name__ == "__main__":
    unittest.main()
