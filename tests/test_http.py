import json
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from helpers import REPO, RunningServer, chat, fake_env, http, read_log, read_record


def completions(srv, body=None, raw=None, headers=None):
    return http(srv.url + "/v1/chat/completions", body=body, raw=raw, headers=headers)


def non_loopback_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))  # TEST-NET address; a UDP connect sends nothing
            ip = sock.getsockname()[0]
    except OSError:
        return None
    return None if ip.startswith("127.") else ip


class HttpTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def completion_events(self):
        return [e for e in read_log(self.tmp) if e["event"] == "completion"]

    def test_models(self):
        with RunningServer(self.tmp) as srv:
            status, body = http(srv.url + "/v1/models")
        self.assertEqual(status, 200)
        self.assertEqual(body["object"], "list")
        self.assertEqual([m["id"] for m in body["data"]], ["claude-haiku"])

    def test_completion_returns_claude_output(self):
        with RunningServer(self.tmp) as srv:
            status, body = completions(srv, chat("зроби рефакторинг"))
        self.assertEqual(status, 200)
        self.assertTrue(body["id"].startswith("vtc-"))
        self.assertEqual(body["object"], "chat.completion")
        choice = body["choices"][0]
        self.assertEqual(choice["message"], {"role": "assistant", "content": "EN: зроби рефакторинг"})
        self.assertEqual(choice["finish_reason"], "stop")
        self.assertEqual(read_record(self.tmp)["stdin"], "<transcript>\nзроби рефакторинг\n</transcript>")

    def test_uses_last_user_message_and_text_parts(self):
        body = {"model": "x", "messages": [
            {"role": "system", "content": "ignored system"},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "ignored"},
            {"role": "user", "content": [{"type": "text", "text": "друга "},
                                         {"type": "image_url", "image_url": {"url": "x"}},
                                         {"type": "text", "text": "частина"}]},
        ]}
        with RunningServer(self.tmp) as srv:
            status, reply = completions(srv, body)
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "EN: друга частина")

    def test_extra_fields_are_ignored(self):
        body = chat("тест")
        body.update(reasoning_effort="none", temperature=0.2, response_format={"type": "text"})
        with RunningServer(self.tmp) as srv:
            status, reply = completions(srv, body)
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "EN: тест")

    def test_unicode_and_long_transcript_round_trip(self):
        text = "Привіт 👋 «лапки» — " * 1500
        with RunningServer(self.tmp) as srv:
            status, reply = completions(srv, chat(text))
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "EN: " + text.strip())

    def test_empty_transcript_skips_claude(self):
        with RunningServer(self.tmp) as srv:
            status, reply = completions(srv, chat("   \n"))
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "")
        self.assertIsNone(read_record(self.tmp))
        self.assertEqual(self.completion_events()[-1]["outcome"], "empty_input")

    def test_claude_failure_falls_back_to_raw_transcript(self):
        with RunningServer(self.tmp, FAKE_CLAUDE_MODE="fail") as srv:
            status, reply = completions(srv, chat("сирий текст"))
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "сирий текст")
        event = self.completion_events()[-1]
        self.assertEqual(event["outcome"], "fallback_error")
        self.assertEqual(event["level"], "warning")
        self.assertIn("not logged in", event["claude"]["stderr"])

    def test_timeout_falls_back_quickly(self):
        with RunningServer(self.tmp, FAKE_CLAUDE_MODE="hang", VTC_TIMEOUT=1) as srv:
            start = time.monotonic()
            status, reply = completions(srv, chat("довго"))
            elapsed = time.monotonic() - start
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "довго")
        self.assertLess(elapsed, 8)
        self.assertEqual(self.completion_events()[-1]["outcome"], "fallback_timeout")

    def test_bad_requests_get_400(self):
        bad_bodies = [b"{not json", b"[]", b"", b'{"messages": "x"}',
                      json.dumps({"messages": [{"role": "system", "content": "x"}]}).encode()]
        with RunningServer(self.tmp) as srv:
            for raw in bad_bodies:
                with self.subTest(raw=raw):
                    status, reply = completions(srv, raw=raw)
                    self.assertEqual(status, 400)
                    self.assertTrue(reply["error"]["message"])
        self.assertTrue(all(e["outcome"] == "bad_request" for e in self.completion_events()))

    def test_unknown_paths_get_404(self):
        with RunningServer(self.tmp) as srv:
            self.assertEqual(http(srv.url + "/v1/nope")[0], 404)
            self.assertEqual(http(srv.url + "/v1/nope", raw=b"{}")[0], 404)

    def test_prompt_edits_apply_without_restart(self):
        with RunningServer(self.tmp) as srv:
            completions(srv, chat("раз"))
            (self.tmp / "prompt.md").write_text("EDITED PROMPT", encoding="utf-8")
            completions(srv, chat("два"))
        self.assertIn("EDITED PROMPT", read_record(self.tmp)["argv"])

    def test_debug_log_has_full_detail(self):
        with RunningServer(self.tmp) as srv:
            _, reply = completions(srv, chat("деталі"))
        log = read_log(self.tmp)
        startup = next(e for e in log if e["event"] == "startup")
        self.assertEqual(startup["claude_version"], "0.0.0 (fake claude)")
        self.assertEqual(startup["config"]["host"], "127.0.0.1")
        self.assertIn("python", startup)
        event = self.completion_events()[-1]
        self.assertEqual(event["request_id"], reply["id"])
        self.assertEqual(event["transcript"], "деталі")
        self.assertEqual(event["response"], "EN: деталі")
        self.assertEqual(event["outcome"], "ok")
        self.assertEqual(json.loads(event["body"]), chat("деталі"))  # raw body, exactly as received
        self.assertEqual(event["claude"]["exit_code"], 0)
        self.assertIsInstance(event["duration_ms"], int)
        self.assertTrue(any(e["event"] == "http" and e["path"] == "/v1/models" for e in log))

    def test_info_log_hides_content(self):
        with RunningServer(self.tmp, VTC_LOG_LEVEL="info") as srv:
            completions(srv, chat("таємниця"))
        self.assertEqual(self.completion_events()[-1]["transcript"], "<8 chars>")
        self.assertNotIn("таємниця", (self.tmp / "logs" / "server.log").read_text(encoding="utf-8"))

    def test_authorization_header_is_redacted(self):
        with RunningServer(self.tmp) as srv:
            completions(srv, chat("x"), headers={"Authorization": "Bearer sk-secret-123"})
        self.assertNotIn("sk-secret-123", (self.tmp / "logs" / "server.log").read_text(encoding="utf-8"))

    def test_only_listens_on_loopback(self):
        ip = non_loopback_ip()
        if ip is None:
            self.skipTest("no non-loopback IPv4 address on this machine")
        with RunningServer(self.tmp) as srv:
            with self.assertRaises(OSError):
                socket.create_connection((ip, srv.port), timeout=2).close()

    def test_port_in_use_exits_with_error(self):
        with RunningServer(self.tmp) as srv:
            proc = subprocess.run([sys.executable, str(REPO / "server.py")],
                                  env=fake_env(self.tmp, VTC_PORT=srv.port),
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("cannot listen", proc.stderr)
        self.assertTrue(any(e["event"] == "startup_failed" for e in read_log(self.tmp)))

    def test_sigterm_shuts_down_cleanly(self):
        srv = RunningServer(self.tmp).__enter__()
        srv.proc.send_signal(signal.SIGTERM)
        self.assertEqual(srv.proc.wait(timeout=10), 0)
        srv.stop()
        self.assertEqual(read_log(self.tmp)[-1]["event"], "shutdown")


if __name__ == "__main__":
    unittest.main()
