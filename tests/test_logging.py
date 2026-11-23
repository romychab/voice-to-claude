import datetime
import logging
import tempfile
import unittest
from pathlib import Path

import server
from fake_api import FakeApi
from helpers import RunningServer, TEST_KEY, chat, http, make_config, read_log


class LoggingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def logger(self, **kwargs):
        logger = server.setup_logging(make_config(self.tmp), **kwargs)
        self.addCleanup(lambda: [h.close() for h in logger.handlers])
        return logger

    def test_events_are_json_lines_with_fields(self):
        logger = self.logger()
        server.log_event(logger, "completion", request_id="vtc-1", transcript="привіт")
        server.log_event(logger, "http", logging.WARNING, status=404)
        log = read_log(self.tmp)
        self.assertEqual([e["event"] for e in log], ["completion", "http"])
        self.assertEqual([e["level"] for e in log], ["info", "warning"])
        self.assertEqual(log[0]["request_id"], "vtc-1")
        self.assertEqual(log[0]["transcript"], "привіт")
        self.assertEqual(log[1]["status"], 404)
        datetime.datetime.fromisoformat(log[0]["ts"])  # must parse
        self.assertIn("привіт", (self.tmp / "logs" / "server.log").read_text(encoding="utf-8"))

    def test_exception_traceback_is_logged(self):
        logger = self.logger()
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            server.log_event(logger, "exception", logging.ERROR, exc_info=True, request_id="vtc-2")
        entry = read_log(self.tmp)[0]
        self.assertEqual(entry["level"], "error")
        self.assertIn("RuntimeError: boom", entry["traceback"])

    def test_setup_twice_does_not_duplicate_lines(self):
        self.logger()
        logger = self.logger()
        server.log_event(logger, "startup")
        self.assertEqual(len(read_log(self.tmp)), 1)

    def test_rotation_keeps_three_backups(self):
        logger = self.logger(max_bytes=300)
        for i in range(100):
            server.log_event(logger, "http", i=i, pad="x" * 50)
        names = sorted(p.name for p in (self.tmp / "logs").iterdir())
        self.assertEqual(names, ["server.log", "server.log.1", "server.log.2", "server.log.3"])

    def test_startup_event_fields(self):
        with RunningServer(self.tmp):
            pass
        startup = next(e for e in read_log(self.tmp) if e["event"] == "startup")
        self.assertEqual(startup["anthropic_sdk_version"], "2.13.0")
        self.assertEqual(startup["model"], "claude-haiku-5-5")
        self.assertEqual(startup["key_file"], {"path": str(self.tmp / "api-key"), "present": True})
        self.assertNotIn("claude_version", startup)
        self.assertNotIn("claude_flags", startup)

    def test_log_never_contains_key(self):
        with FakeApi() as fake, RunningServer(self.tmp, api=fake) as srv:
            http(srv.url + "/v1/chat/completions", chat("привіт"))
            fake.mode = "auth"
            http(srv.url + "/v1/chat/completions", chat("ще раз"))
        text = (self.tmp / "logs" / "server.log").read_text(encoding="utf-8")
        self.assertIn('"outcome": "ok"', text)
        self.assertIn("fallback_auth", text)
        self.assertNotIn(TEST_KEY, text)

    def test_redact_depends_on_log_level(self):
        debug_cfg = make_config(self.tmp)
        info_cfg = make_config(self.tmp, VTC_LOG_LEVEL="info")
        self.assertEqual(server.redact(debug_cfg, "абв"), "абв")
        self.assertEqual(server.redact(info_cfg, "абв"), "<3 chars>")
        self.assertIsNone(server.redact(info_cfg, None))


if __name__ == "__main__":
    unittest.main()
