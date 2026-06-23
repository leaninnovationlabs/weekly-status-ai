import tempfile
import unittest
from pathlib import Path

from weekly_summary.output import create_run_output_dir


class OutputTests(unittest.TestCase):
    def test_create_run_output_dir(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir) / "output"
            run_dir = create_run_output_dir(base, "run_20260410_abcdef")
            self.assertTrue(run_dir.exists())
            self.assertEqual(run_dir.name, "run_20260410_abcdef")


if __name__ == "__main__":
    unittest.main()
