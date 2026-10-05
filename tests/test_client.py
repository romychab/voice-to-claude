import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO, RunningServer, fake_env, free_port


class ClientTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.sample = self.tmp / "sample.txt"
        self.sample.write_text("привіт\n", encoding="utf-8")

    def client(self, env, *args):
        return subprocess.run([sys.executable, str(REPO / "client.py"), *args],
                              env=env, capture_output=True, text=True, timeout=60)

    def test_ping(self):
        with RunningServer(self.tmp) as srv:
            up = self.client(srv.env, "ping")
        self.assertEqual(up.returncode, 0, up.stderr)
        self.assertIn(": answering", up.stdout)
        down = self.client(fake_env(self.tmp, VTC_PORT=free_port()), "ping")
        self.assertEqual(down.returncode, 1)
        self.assertIn("NOT answering", down.stdout)

    def test_send_prints_result(self):
        with RunningServer(self.tmp) as srv:
            out = self.client(srv.env, "send", str(self.sample))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(f"== {self.sample}", out.stdout)
        self.assertIn("EN: привіт", out.stdout)

    def test_send_reports_fallback(self):
        with RunningServer(self.tmp, FAKE_CLAUDE_MODE="fail") as srv:
            out = self.client(srv.env, "send", str(self.sample))
        self.assertEqual(out.returncode, 1)
        self.assertIn("fell back", out.stdout)

    def test_send_reports_unreachable_server(self):
        out = self.client(fake_env(self.tmp, VTC_PORT=free_port()), "send", str(self.sample))
        self.assertEqual(out.returncode, 1)
        self.assertIn("request failed", out.stdout)

    def test_check_claude(self):
        ok = self.client(fake_env(self.tmp), "check-claude")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("claude OK", ok.stdout)
        bad = self.client(fake_env(self.tmp, FAKE_CLAUDE_MODE="fail"), "check-claude")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("not logged in", bad.stderr)


if __name__ == "__main__":
    unittest.main()
