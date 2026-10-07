import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import server
from helpers import PROMPT_TEXT, make_config, read_record


class SpaceEmDashesTest(unittest.TestCase):
    def test_tight_em_dash_gets_spaces(self):
        self.assertEqual(server.space_em_dashes("Check if the gradle version is normal—it seems old."),
                         "Check if the gradle version is normal — it seems old.")
        self.assertEqual(server.space_em_dashes("access it—ideally through links—so that"),
                         "access it — ideally through links — so that")

    def test_half_spaced_em_dash_is_evened_out(self):
        self.assertEqual(server.space_em_dashes("old —it"), "old — it")

    def test_leaves_hyphens_en_dashes_and_line_starts_alone(self):
        text = "Use a well-known 2–3 s timeout:\n— first item\n- second item"
        self.assertEqual(server.space_em_dashes(text), text)

    def test_leaves_code_spans_alone(self):
        text = "Run `echo a—b` and then\n```\nx—y\n```\nnow—later"
        self.assertEqual(server.space_em_dashes(text),
                         "Run `echo a—b` and then\n```\nx—y\n```\nnow — later")


class RunClaudeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def run_fake(self, transcript, mode="ok", **overrides):
        cfg = make_config(self.tmp, **overrides)
        env = {"FAKE_CLAUDE_MODE": mode, "FAKE_CLAUDE_RECORD": str(self.tmp / "fake_record.json")}
        with mock.patch.dict(os.environ, env):
            return cfg, server.run_claude(cfg, transcript)

    def test_ok_sends_transcript_on_stdin_and_prompt_as_system_prompt(self):
        cfg, result = self.run_fake("привіт, світе")
        self.assertEqual(result.outcome, "ok")
        self.assertEqual(result.text, "EN: привіт, світе")
        self.assertEqual(result.exit_code, 0)
        record = read_record(self.tmp)
        self.assertEqual(record["stdin"], "<transcript>\nпривіт, світе\n</transcript>")
        self.assertEqual(record["argv"],
                         ["-p", "--model", "haiku", "--system-prompt", PROMPT_TEXT] + server.CLAUDE_FLAGS)
        self.assertNotIn("--bare", record["argv"])
        self.assertEqual(Path(record["cwd"]).resolve(), cfg.work_dir.resolve())

    def test_ok_text_has_spaced_em_dashes(self):
        _, result = self.run_fake("old—new")
        self.assertEqual(result.text, "EN: old — new")
        self.assertEqual(result.stdout, "EN: old—new\n")  # the log keeps what claude really wrote

    def test_extended_thinking_is_disabled(self):
        # Thinking made Haiku spend 500-1100 hidden tokens (6-30 s) on a 40-token rewrite.
        self.run_fake("x")
        argv = read_record(self.tmp)["argv"]
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertIs(settings["alwaysThinkingEnabled"], False)

    def test_api_key_variables_never_reach_claude(self):
        cfg = make_config(self.tmp)
        env = {"FAKE_CLAUDE_RECORD": str(self.tmp / "fake_record.json"), "ANTHROPIC_API_KEY": "sk-x",
               "ANTHROPIC_AUTH_TOKEN": "t", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_USE_VERTEX": "1",
               "CLAUDE_CODE_USE_FOUNDRY": "1"}
        with mock.patch.dict(os.environ, env):
            result = server.run_claude(cfg, "x")
        self.assertEqual(result.outcome, "ok")
        leaked = set(read_record(self.tmp)["provider_env"]) & (set(env) - {"FAKE_CLAUDE_RECORD"})
        self.assertEqual(leaked, set())

    def test_prompt_file_is_read_on_every_call(self):
        self.run_fake("one")
        (self.tmp / "prompt.md").write_text("EDITED PROMPT", encoding="utf-8")
        self.run_fake("two")
        self.assertIn("EDITED PROMPT", read_record(self.tmp)["argv"])

    def test_nonzero_exit_is_an_error_with_stderr(self):
        _, result = self.run_fake("x", mode="fail")
        self.assertEqual(result.outcome, "error")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("not logged in", result.stderr)
        self.assertEqual(result.text, "")

    def test_empty_output(self):
        _, result = self.run_fake("x", mode="empty")
        self.assertEqual(result.outcome, "empty_output")
        self.assertEqual(result.text, "")

    def test_timeout_kills_claude_and_its_children(self):
        start = time.monotonic()
        _, result = self.run_fake("x", mode="hang", VTC_TIMEOUT=1)
        self.assertEqual(result.outcome, "timeout")
        self.assertLess(time.monotonic() - start, 6)
        child_pid = read_record(self.tmp)["child_pid"]
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail(f"claude's child process {child_pid} survived the timeout")

    def test_missing_binary(self):
        _, result = self.run_fake("x", VTC_CLAUDE_BIN=str(self.tmp / "no-such-claude"))
        self.assertEqual(result.outcome, "spawn_failed")
        self.assertTrue(result.stderr)

    def test_unreadable_prompt_skips_claude(self):
        _, result = self.run_fake("x", VTC_PROMPT_FILE=str(self.tmp / "missing.md"))
        self.assertEqual(result.outcome, "prompt_unreadable")
        self.assertIn("missing.md", result.stderr)
        self.assertIsNone(read_record(self.tmp))

    def test_log_fields_hide_prompt_and_respect_log_level(self):
        cfg, result = self.run_fake("секрет", VTC_LOG_LEVEL="info")
        fields = result.log_fields(cfg)
        self.assertEqual(fields["outcome"], "ok")
        self.assertEqual(fields["exit_code"], 0)
        self.assertNotIn(PROMPT_TEXT, fields["argv"])
        self.assertTrue(any(a.startswith("<prompt.md sha256=") for a in fields["argv"]))
        self.assertEqual(fields["stdout"], f"<{len(result.stdout)} chars>")
        self.assertEqual(fields["cwd"], str(cfg.work_dir))


if __name__ == "__main__":
    unittest.main()
