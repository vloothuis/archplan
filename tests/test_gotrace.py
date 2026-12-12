import tempfile
import unittest
from pathlib import Path
from unittest import mock

from archplan.core import gotrace


class GoTraceTest(unittest.TestCase):
    def test_runs_archplan_go_trace_into_sequences_go(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / ".git").mkdir()
            (root / "go").mkdir()
            with mock.patch.object(gotrace.shutil, "which", return_value="/bin/archplan-go"), \
                    mock.patch.object(gotrace.subprocess, "run") as run:
                run.return_value.returncode = 3
                code = gotrace.main(["-C", str(root / "go"), "-tags", "x", "./a", "--", "-run", "TestA"])
            self.assertEqual(code, 3)
            self.assertEqual(run.call_args.args[0], [
                "/bin/archplan-go", "trace", "-C", str(root / "go"), "-o", str(root / ".archplan" / "sequences-go"),
                "-tags", "x", "./a", "--", "-run", "TestA"])

    def test_falls_back_to_go_run(self):
        with mock.patch.object(gotrace.shutil, "which", return_value=None):
            cmd = gotrace.command()
        self.assertEqual(cmd[:2], ["go", "run"])
        self.assertIn("exporters/archplan-go@", cmd[2])


if __name__ == "__main__":
    unittest.main()
