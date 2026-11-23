import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server
from fake_api import FakeApi
from helpers import PROMPT_TEXT, TEST_KEY, free_port, make_config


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


class CallApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.fake = FakeApi()
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__, None, None, None)

    def call(self, transcript="x", **overrides):
        cfg = make_config(self.tmp, api_url=self.fake.url, **overrides)
        return server.call_api(cfg, transcript)

    def write_key(self, text):
        (self.tmp / "api-key").write_text(text, encoding="utf-8")

    def last_auth(self):
        return self.fake.requests[-1]["headers"]["authorization"]

    def test_ok_sends_model_system_transcript_thinking_and_key(self):
        result = self.call("привіт, світе")
        self.assertEqual(result.outcome, "ok")
        self.assertEqual(result.text, "EN: привіт, світе")
        self.assertEqual(result.attempts, 1)
        req = self.fake.requests[-1]
        self.assertEqual(req["path"], "/v1/messages")
        self.assertEqual(req["headers"]["authorization"], "Bearer sk-test-key")
        self.assertEqual(req["body"]["model"], "claude-haiku-5-5")
        self.assertEqual(req["body"]["max_tokens"], 4096)
        self.assertEqual(req["body"]["system"], PROMPT_TEXT)
        self.assertEqual(req["body"]["thinking"], {"type": "disabled"})
        self.assertEqual(req["body"]["messages"],
                         [{"role": "user", "content": "<transcript>\nпривіт, світе\n</transcript>"}])
        self.assertTrue(result.request_id.startswith("req_fake"))
        self.assertGreaterEqual(result.usage["output_tokens"], 0)
        self.assertEqual(result.stop_reason, "end_turn")
        self.assertIsNone(result.error)

    def test_ok_text_has_spaced_em_dashes(self):
        result = self.call("old—new")
        self.assertEqual(result.text, "EN: old — new")
        self.assertEqual(result.raw_text, "EN: old—new")  # the log keeps what the model really wrote

    def test_key_file_whitespace_is_stripped(self):
        cfg = make_config(self.tmp, api_url=self.fake.url)
        self.write_key("  sk-test-key\r\n")
        result = server.call_api(cfg, "x")
        self.assertEqual(result.outcome, "ok")
        self.assertEqual(self.last_auth(), "Bearer sk-test-key")

    def test_missing_key_file(self):
        result = self.call(key=None)
        self.assertEqual(result.outcome, "no_key")
        self.assertEqual(result.text, "")
        self.assertEqual(self.fake.requests, [])

    def test_key_file_with_two_lines_is_no_key(self):
        result = self.call(key="sk-test-key\nsecond-line\n")
        self.assertEqual(result.outcome, "no_key")
        self.assertIn("one line with only the key", result.error["message"])
        self.assertEqual(self.fake.requests, [])

    def test_empty_key_file(self):
        result = self.call(key="\n")
        self.assertEqual(result.outcome, "no_key")
        self.assertEqual(self.fake.requests, [])

    def test_replaced_key_applies_without_restart(self):
        cfg = make_config(self.tmp, api_url=self.fake.url)
        self.assertEqual(server.call_api(cfg, "one").outcome, "ok")
        self.write_key("sk-new")
        self.assertEqual(server.call_api(cfg, "two").outcome, "ok")
        self.assertEqual(self.last_auth(), "Bearer sk-new")

    def test_prompt_edits_apply_live(self):
        cfg = make_config(self.tmp, api_url=self.fake.url)
        server.call_api(cfg, "one")
        (self.tmp / "prompt.md").write_text("EDITED PROMPT", encoding="utf-8")
        server.call_api(cfg, "two")
        self.assertEqual(self.fake.requests[-1]["body"]["system"], "EDITED PROMPT")

    def test_prompt_unreadable(self):
        result = self.call(VTC_PROMPT_FILE="/nonexistent")
        self.assertEqual(result.outcome, "prompt_unreadable")
        self.assertIn("/nonexistent", result.error["message"])
        self.assertEqual(self.fake.requests, [])

    def test_stray_anthropic_env_is_ignored(self):
        stray = {"ANTHROPIC_API_KEY": "sk-env", "ANTHROPIC_AUTH_TOKEN": "t",
                 "ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "ANTHROPIC_PROFILE": "nope",
                 "ANTHROPIC_CUSTOM_HEADERS": "Authorization: Bearer sk-stray"}
        with mock.patch.dict(os.environ, stray):
            result = self.call()
        self.assertEqual(result.outcome, "ok")
        self.assertEqual(self.last_auth(), "Bearer sk-test-key")

    def test_outcomes(self):
        cases = {"auth": "auth", "not_found": "bad_model", "billing": "no_credit", "spend_limit": "no_credit",
                 "refusal": "refusal", "max_tokens": "truncated", "empty": "empty_output",
                 "bad_request": "api_error"}
        for mode, expected in cases.items():
            with self.subTest(mode=mode):
                self.fake.mode = mode
                result = self.call()
                self.assertEqual(result.outcome, expected)
                self.assertEqual(result.text, "")
                self.assertEqual(result.attempts, 1)

    def test_errors_carry_class_status_and_request_id(self):
        self.fake.mode = "spend_limit"
        result = self.call()
        self.assertEqual(result.error["class"], "EnforcedSpendLimitReachedError")
        self.assertEqual(result.error["status"], 429)
        self.assertTrue(result.request_id.startswith("req_fake"))

    def test_retryable_errors_retry_once(self):
        for mode in ("rate", "overloaded", "server_error"):
            with self.subTest(mode=mode):
                self.fake.script = [mode]
                self.fake.mode = "ok"
                result = self.call()
                self.assertEqual(result.outcome, "ok")
                self.assertEqual(result.attempts, 2)

    def test_retryable_error_twice_falls_back(self):
        self.fake.mode = "overloaded"
        result = self.call()
        self.assertEqual(result.outcome, "overloaded")
        self.assertEqual(result.attempts, 2)
        self.assertEqual(len(self.fake.requests), 2)

    def test_rate_limit_retry_after_does_not_exceed_timeout(self):
        self.fake.mode = "rate"  # answers with retry-after: 60
        result = self.call(VTC_TIMEOUT=2)
        self.assertEqual(result.outcome, "rate_limited")
        self.assertLess(result.duration_ms, 3000)

    def test_timeout(self):
        self.fake.mode = "hang"
        result = self.call(VTC_TIMEOUT=1)
        self.assertEqual(result.outcome, "timeout")
        self.assertLess(result.duration_ms, 3000)

    def test_retry_uses_remaining_budget(self):
        self.fake.script = ["overloaded"]
        self.fake.mode = "hang"
        result = self.call(VTC_TIMEOUT=3)
        self.assertEqual(result.outcome, "timeout")
        self.assertEqual(result.attempts, 2)
        self.assertLess(result.duration_ms, 3500)

    def test_unusable_response_is_internal(self):
        with mock.patch.object(server, "space_em_dashes", side_effect=RuntimeError("boom")):
            result = self.call("x")
        self.assertEqual(result.outcome, "internal")
        self.assertEqual(result.text, "")
        self.assertEqual(result.error["class"], "RuntimeError")
        self.assertEqual(result.error["message"], "boom")
        self.assertNotIn(TEST_KEY, json.dumps(result.error))

    def test_connection_error(self):
        cfg = make_config(self.tmp, api_url=f"http://127.0.0.1:{free_port()}")
        result = server.call_api(cfg, "x")
        self.assertEqual(result.outcome, "connection")
        self.assertEqual(result.text, "")

    def test_log_fields_never_contain_key(self):
        for level in ("debug", "info"):
            for mode in ("ok", "auth"):
                with self.subTest(level=level, mode=mode):
                    self.fake.mode = mode
                    cfg = make_config(self.tmp, api_url=self.fake.url, VTC_LOG_LEVEL=level)
                    result = server.call_api(cfg, "секрет")
                    fields = result.log_fields(cfg)
                    self.assertNotIn(TEST_KEY, json.dumps(fields, ensure_ascii=False))
                    self.assertTrue(fields["prompt"].startswith("<prompt.md sha256="))
                    self.assertNotIn(PROMPT_TEXT, json.dumps(fields, ensure_ascii=False))
                    if level == "info":
                        self.assertEqual(fields["raw_text"], f"<{len(result.raw_text)} chars>")
                    else:
                        self.assertEqual(fields["raw_text"], result.raw_text)

    def test_sdk_version(self):
        self.assertEqual(server.sdk_version(), "2.13.0")


class ErrorOutcomeTest(unittest.TestCase):
    def test_unexpected_exception_is_internal(self):
        self.assertEqual(server.error_outcome(ValueError("boom"), "claude-haiku-5-5"), "internal")


class ReadApiKeyTest(unittest.TestCase):
    def test_missing_file_is_none(self):
        self.assertIsNone(server.read_api_key(Path("/nonexistent/api-key")))

    def test_directory_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(server.read_api_key(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
