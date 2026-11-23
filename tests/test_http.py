import json
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from fake_api import FakeApi
from helpers import REPO, RunningServer, chat, fake_env, free_port, http, read_log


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
        self.fake = FakeApi()
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__, None, None, None)

    def server(self, **overrides):
        return RunningServer(self.tmp, api=self.fake, **overrides)

    def completion_events(self):
        return [e for e in read_log(self.tmp) if e["event"] == "completion"]

    def test_models(self):
        with self.server() as srv:
            status, body = http(srv.url + "/v1/models")
        self.assertEqual(status, 200)
        self.assertEqual(body["object"], "list")
        self.assertEqual([m["id"] for m in body["data"]], ["claude-haiku"])

    def test_completion_returns_rewritten_text(self):
        with self.server() as srv:
            status, body = completions(srv, chat("зроби рефакторинг"))
        self.assertEqual(status, 200)
        self.assertTrue(body["id"].startswith("vtc-"))
        self.assertEqual(body["object"], "chat.completion")
        choice = body["choices"][0]
        self.assertEqual(choice["message"], {"role": "assistant", "content": "EN: зроби рефакторинг"})
        self.assertEqual(choice["finish_reason"], "stop")
        self.assertEqual(self.fake.requests[-1]["body"]["messages"][-1]["content"],
                         "<transcript>\nзроби рефакторинг\n</transcript>")

    def test_uses_last_user_message_and_text_parts(self):
        body = {"model": "x", "messages": [
            {"role": "system", "content": "ignored system"},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "ignored"},
            {"role": "user", "content": [{"type": "text", "text": "друга "},
                                         {"type": "image_url", "image_url": {"url": "x"}},
                                         {"type": "text", "text": "частина"}]},
        ]}
        with self.server() as srv:
            status, reply = completions(srv, body)
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "EN: друга частина")

    def test_extra_fields_are_ignored(self):
        body = chat("тест")
        body.update(reasoning_effort="none", temperature=0.2, response_format={"type": "text"})
        with self.server() as srv:
            status, reply = completions(srv, body)
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "EN: тест")

    def test_unicode_and_long_transcript_round_trip(self):
        text = "Привіт 👋 «лапки» — " * 1500
        with self.server() as srv:
            status, reply = completions(srv, chat(text))
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "EN: " + text.strip())

    def test_empty_transcript_skips_api(self):
        with self.server() as srv:
            status, reply = completions(srv, chat("   \n"))
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "")
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.completion_events()[-1]["outcome"], "empty_input")

    def test_api_failure_pastes_raw_transcript(self):
        self.fake.mode = "auth"
        with self.server() as srv:
            status, reply = completions(srv, chat("сирий текст"))
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "сирий текст")
        event = self.completion_events()[-1]
        self.assertEqual(event["outcome"], "fallback_auth")
        self.assertEqual(event["level"], "warning")
        self.assertEqual(event["api"]["error"]["status"], 401)

    def test_timeout_pastes_raw_transcript(self):
        self.fake.mode = "hang"
        with self.server(VTC_TIMEOUT=1) as srv:
            start = time.monotonic()
            status, reply = completions(srv, chat("довго"))
            elapsed = time.monotonic() - start
        self.assertEqual(status, 200)
        self.assertEqual(reply["choices"][0]["message"]["content"], "довго")
        self.assertLess(elapsed, 8)
        self.assertEqual(self.completion_events()[-1]["outcome"], "fallback_timeout")

    def test_network_down_then_up(self):
        port = free_port()
        with RunningServer(self.tmp, VTC_API_BASE_URL=f"http://127.0.0.1:{port}") as srv:
            _, first = completions(srv, chat("раз"))
            with FakeApi(port=port):
                _, second = completions(srv, chat("два"))
        self.assertEqual(first["choices"][0]["message"]["content"], "раз")
        self.assertEqual(second["choices"][0]["message"]["content"], "EN: два")
        self.assertEqual([e["outcome"] for e in self.completion_events()], ["fallback_connection", "ok"])

    def test_two_concurrent_dictations(self):
        replies = {}

        def post(text):
            replies[text] = completions(srv, chat(text))[1]["choices"][0]["message"]["content"]

        # Both requests must be at the API at the same time, or the barrier breaks and they get a 500.
        self.fake.barrier = threading.Barrier(2)
        with self.server() as srv:
            threads = [threading.Thread(target=post, args=(text,)) for text in ("перший", "другий")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
        self.assertEqual(replies, {"перший": "EN: перший", "другий": "EN: другий"})

    def test_bad_requests_get_400(self):
        bad_bodies = [b"{not json", b"[]", b"", b'{"messages": "x"}',
                      json.dumps({"messages": [{"role": "system", "content": "x"}]}).encode()]
        with self.server() as srv:
            for raw in bad_bodies:
                with self.subTest(raw=raw):
                    status, reply = completions(srv, raw=raw)
                    self.assertEqual(status, 400)
                    self.assertTrue(reply["error"]["message"])
        self.assertTrue(all(e["outcome"] == "bad_request" for e in self.completion_events()))

    def test_unknown_paths_get_404(self):
        with self.server() as srv:
            self.assertEqual(http(srv.url + "/v1/nope")[0], 404)
            self.assertEqual(http(srv.url + "/v1/nope", raw=b"{}")[0], 404)

    def test_prompt_edits_apply_without_restart(self):
        with self.server() as srv:
            completions(srv, chat("раз"))
            (self.tmp / "prompt.md").write_text("EDITED PROMPT", encoding="utf-8")
            completions(srv, chat("два"))
        self.assertEqual(self.fake.requests[-1]["body"]["system"], "EDITED PROMPT")

    def test_debug_log_has_full_detail(self):
        with self.server() as srv:
            _, reply = completions(srv, chat("деталі"))
        log = read_log(self.tmp)
        startup = next(e for e in log if e["event"] == "startup")
        self.assertEqual(startup["anthropic_sdk_version"], "2.13.0")
        self.assertEqual(startup["config"]["host"], "127.0.0.1")
        self.assertIn("python", startup)
        event = self.completion_events()[-1]
        self.assertEqual(event["request_id"], reply["id"])
        self.assertEqual(event["transcript"], "деталі")
        self.assertEqual(event["response"], "EN: деталі")
        self.assertEqual(event["outcome"], "ok")
        self.assertEqual(json.loads(event["body"]), chat("деталі"))  # raw body, exactly as received
        self.assertEqual(event["api"]["outcome"], "ok")
        self.assertEqual(event["api"]["attempts"], 1)
        self.assertIsInstance(event["duration_ms"], int)
        self.assertTrue(any(e["event"] == "http" and e["path"] == "/v1/models" for e in log))

    def test_info_log_hides_content(self):
        with self.server(VTC_LOG_LEVEL="info") as srv:
            completions(srv, chat("таємниця"))
        self.assertEqual(self.completion_events()[-1]["transcript"], "<8 chars>")
        self.assertNotIn("таємниця", (self.tmp / "logs" / "server.log").read_text(encoding="utf-8"))

    def test_authorization_header_is_redacted(self):
        with self.server() as srv:
            completions(srv, chat("x"), headers={"Authorization": "Bearer sk-secret-123"})
        self.assertNotIn("sk-secret-123", (self.tmp / "logs" / "server.log").read_text(encoding="utf-8"))

    def test_only_listens_on_loopback(self):
        ip = non_loopback_ip()
        if ip is None:
            self.skipTest("no non-loopback IPv4 address on this machine")
        with self.server() as srv:
            with self.assertRaises(OSError):
                socket.create_connection((ip, srv.port), timeout=2).close()

    def test_port_in_use_exits_with_error(self):
        with self.server() as srv:
            proc = subprocess.run([sys.executable, str(REPO / "server.py")],
                                  env=fake_env(self.tmp, VTC_PORT=srv.port),
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("cannot listen", proc.stderr)
        self.assertTrue(any(e["event"] == "startup_failed" for e in read_log(self.tmp)))

    def test_sigterm_shuts_down_cleanly(self):
        srv = self.server().__enter__()
        srv.proc.send_signal(signal.SIGTERM)
        self.assertEqual(srv.proc.wait(timeout=10), 0)
        srv.stop()
        self.assertEqual(read_log(self.tmp)[-1]["event"], "shutdown")


if __name__ == "__main__":
    unittest.main()
