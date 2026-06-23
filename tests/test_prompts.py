import tempfile
import unittest
from pathlib import Path

from weekly_summary.exceptions import ConfigError
from weekly_summary.prompts import PromptManager


class PromptManagerTests(unittest.TestCase):
    def test_prompt_manager_renders_jinja_template(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            prompt_dir = Path(temp_dir)
            (prompt_dir / "individual_user.j2").write_text("Hello {{ member_name }}", encoding="utf-8")
            manager = PromptManager(
                {
                    "dir": str(prompt_dir),
                    "individual_user": "individual_user.j2",
                }
            )

            rendered = manager.render("individual_user", {"member_name": "Venka"})
            self.assertEqual(rendered, "Hello Venka")

    def test_prompt_manager_raises_on_missing_variable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            prompt_dir = Path(temp_dir)
            (prompt_dir / "individual_user.j2").write_text("Hello {{ member_name }}", encoding="utf-8")
            manager = PromptManager(
                {
                    "dir": str(prompt_dir),
                    "individual_user": "individual_user.j2",
                }
            )

            with self.assertRaises(ConfigError):
                manager.render("individual_user", {})


if __name__ == "__main__":
    unittest.main()
