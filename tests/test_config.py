import tempfile
import unittest
from pathlib import Path

from weekly_summary.exceptions import ConfigError
from weekly_summary.config import load_config


class ConfigTests(unittest.TestCase):
    def test_load_config_supports_legacy_team_member_account_ids(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text(
                "\n".join(
                    [
                        "jira:",
                        '  base_url: "https://jira.example.local"',
                        '  auth_mode: "bearer"',
                        '  api_token: "token"',
                        "  team_member_account_ids:",
                        '    - "user-1"',
                        'llm:',
                        "  enabled: false",
                    ]
                ),
                encoding="utf-8",
            )

            cfg = load_config(str(config_path))

            self.assertEqual(cfg["jira"]["team_member_user_ids"], ["user-1"])
            self.assertEqual(cfg["prompts"]["individual_user"], "individual_user.j2")
            self.assertTrue(Path(cfg["prompts"]["dir"]).is_absolute())

    def test_load_config_sets_databricks_defaults(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text(
                "\n".join(
                    [
                        "jira:",
                        '  base_url: "https://jira.example.local"',
                        '  auth_mode: "bearer"',
                        '  api_token: "token"',
                        "  team_member_user_ids:",
                        '    - "user-1"',
                        "llm:",
                        "  enabled: false",
                    ]
                ),
                encoding="utf-8",
            )

            cfg = load_config(str(config_path))

            self.assertFalse(cfg["databricks"]["enabled"])
            self.assertEqual(cfg["databricks"]["runs_table"], "weekly_summary_runs")
            self.assertEqual(cfg["databricks"]["api_logs_table"], "weekly_summary_api_logs")
            self.assertTrue(cfg["report"]["reuse_weekly_jira_snapshots"])

    def test_load_config_allows_disabling_weekly_snapshot_reuse(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text(
                "\n".join(
                    [
                        "jira:",
                        '  base_url: "https://jira.example.local"',
                        '  auth_mode: "bearer"',
                        '  api_token: "token"',
                        "  team_member_user_ids:",
                        '    - "user-1"',
                        "llm:",
                        "  enabled: false",
                        "report:",
                        "  reuse_weekly_jira_snapshots: false",
                    ]
                ),
                encoding="utf-8",
            )

            cfg = load_config(str(config_path))

            self.assertFalse(cfg["report"]["reuse_weekly_jira_snapshots"])

    def test_load_config_normalizes_email_sections(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text(
                "\n".join(
                    [
                        "jira:",
                        '  base_url: "https://jira.example.local"',
                        '  auth_mode: "bearer"',
                        '  api_token: "token"',
                        "  team_member_user_ids:",
                        '    - "user-1"',
                        "llm:",
                        "  enabled: false",
                        "report:",
                        "  email_sections:",
                        "    - executive_summary",
                        "    - metrics",
                        "    - status_changes",
                    ]
                ),
                encoding="utf-8",
            )

            cfg = load_config(str(config_path))

            self.assertEqual(
                cfg["report"]["email_sections"],
                ["executive_summary", "metrics", "status_changes"],
            )

    def test_load_config_rejects_invalid_email_sections(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text(
                "\n".join(
                    [
                        "jira:",
                        '  base_url: "https://jira.example.local"',
                        '  auth_mode: "bearer"',
                        '  api_token: "token"',
                        "  team_member_user_ids:",
                        '    - "user-1"',
                        "llm:",
                        "  enabled: false",
                        "report:",
                        "  email_sections:",
                        "    - executive_summary",
                        "    - not_a_real_section",
                    ]
                ),
                encoding="utf-8",
            )

            with self.assertRaises(ConfigError):
                load_config(str(config_path))

    def test_load_config_requires_databricks_connection_fields_when_enabled(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text(
                "\n".join(
                    [
                        "jira:",
                        '  base_url: "https://jira.example.local"',
                        '  auth_mode: "bearer"',
                        '  api_token: "token"',
                        "  team_member_user_ids:",
                        '    - "user-1"',
                        "llm:",
                        "  enabled: false",
                        "databricks:",
                        "  enabled: true",
                    ]
                ),
                encoding="utf-8",
            )

            with self.assertRaises(ConfigError):
                load_config(str(config_path))


if __name__ == "__main__":
    unittest.main()
