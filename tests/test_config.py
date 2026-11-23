import os
import subprocess
import sys
import unittest
from pathlib import Path

import server
from helpers import REPO


class LoadConfigTest(unittest.TestCase):
    def test_linux_defaults(self):
        cfg = server.load_config({"HOME": "/home/u", "PATH": "/nonexistent"}, system="Linux")
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertEqual(cfg.port, 8787)
        self.assertEqual(cfg.model, "claude-haiku-5-5")
        self.assertEqual(cfg.timeout, 30.0)
        self.assertEqual(cfg.prompt_file, REPO / "prompt.md")
        self.assertEqual(cfg.state_dir, Path("/home/u/.local/state/voice-to-claude"))
        self.assertEqual(cfg.log_file, Path("/home/u/.local/state/voice-to-claude/server.log"))
        self.assertEqual(cfg.log_level, "debug")

    def test_xdg_state_home_is_respected(self):
        cfg = server.load_config({"HOME": "/home/u", "XDG_STATE_HOME": "/xdg"}, system="Linux")
        self.assertEqual(cfg.state_dir, Path("/xdg/voice-to-claude"))
        self.assertEqual(cfg.log_dir, Path("/xdg/voice-to-claude"))

    def test_macos_defaults(self):
        cfg = server.load_config({"HOME": "/Users/u"}, system="Darwin")
        self.assertEqual(cfg.state_dir, Path("/Users/u/Library/Application Support/voice-to-claude"))
        self.assertEqual(cfg.log_file, Path("/Users/u/Library/Logs/voice-to-claude/server.log"))

    def test_overrides(self):
        cfg = server.load_config({
            "HOME": "/home/u", "VTC_PORT": "9000", "VTC_MODEL": "claude-sonnet-5-5", "VTC_TIMEOUT": "12.5",
            "VTC_PROMPT_FILE": "/p.md",
            "VTC_LOG_DIR": "/logs", "VTC_LOG_LEVEL": "INFO",
        }, system="Linux")
        self.assertEqual((cfg.port, cfg.model, cfg.timeout), (9000, "claude-sonnet-5-5", 12.5))
        self.assertEqual((cfg.prompt_file, cfg.log_file), (Path("/p.md"), Path("/logs/server.log")))
        self.assertEqual(cfg.log_level, "info")

    def test_api_defaults_linux(self):
        cfg = server.load_config({"HOME": "/home/u"}, system="Linux")
        self.assertEqual(cfg.model, "claude-haiku-5-5")
        self.assertEqual(cfg.api_key_file, Path("/home/u/.local/state/voice-to-claude/api-key"))
        self.assertEqual(cfg.venv_dir, Path("/home/u/.local/state/voice-to-claude/venv"))
        self.assertEqual(cfg.api_base_url, "https://api.anthropic.com")

    def test_api_defaults_macos(self):
        cfg = server.load_config({"HOME": "/Users/u"}, system="Darwin")
        self.assertEqual(cfg.api_key_file, Path("/Users/u/Library/Application Support/voice-to-claude/api-key"))

    def test_api_overrides(self):
        cfg = server.load_config({"HOME": "/h", "VTC_API_KEY_FILE": "/k", "VTC_API_BASE_URL": "http://127.0.0.1:1",
                                  "VTC_VENV": "/v"}, system="Linux")
        self.assertEqual((cfg.api_key_file, cfg.api_base_url, cfg.venv_dir), (Path("/k"), "http://127.0.0.1:1", Path("/v")))

    def test_config_values_names(self):
        names = [n for n, _ in server.config_values(server.load_config({"HOME": "/h"}, system="Linux"))]
        self.assertIn("VTC_API_KEY_FILE", names); self.assertIn("VTC_VENV", names)
        self.assertNotIn("VTC_CLAUDE_BIN", names); self.assertNotIn("VTC_WORKDIR", names)

    def test_invalid_values_are_rejected(self):
        for bad in ({"VTC_PORT": "abc"}, {"VTC_PORT": "0"}, {"VTC_PORT": "70000"},
                    {"VTC_TIMEOUT": "-1"}, {"VTC_LOG_LEVEL": "verbose"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                server.load_config({"HOME": "/home/u", **bad}, system="Linux")


class ConfigCliTest(unittest.TestCase):
    def run_server(self, env, *args):
        return subprocess.run([sys.executable, str(REPO / "server.py"), *args],
                              env=env, capture_output=True, text=True, timeout=30)

    def test_print_config_is_valid_shell(self):
        env = {"HOME": "/home/with space", "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "VTC_MODEL": "it's"}
        out = self.run_server(env, "--print-config")
        self.assertEqual(out.returncode, 0, out.stderr)
        shell = subprocess.run(["bash", "-c", out.stdout + '\nprintf "%s|%s" "$VTC_LOG_FILE" "$VTC_MODEL"'],
                               capture_output=True, text=True, check=True).stdout
        self.assertEqual(shell, f"{server.load_config(env).log_file}|it's")

    def test_get_prints_one_raw_value(self):
        env = {"HOME": "/home/with space", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        out = self.run_server(env, "--get", "VTC_STATE_DIR")
        self.assertEqual(out.stdout.strip(), str(server.load_config(env).state_dir))
        unknown = self.run_server(env, "--get", "NOPE")
        self.assertEqual(unknown.returncode, 2)
        self.assertIn("unknown setting", unknown.stderr)

    def test_invalid_config_exits_2(self):
        out = self.run_server({"HOME": "/tmp", "VTC_PORT": "abc"}, "--print-config")
        self.assertEqual(out.returncode, 2)
        self.assertIn("invalid configuration", out.stderr)


if __name__ == "__main__":
    unittest.main()
