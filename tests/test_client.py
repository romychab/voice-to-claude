import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fake_api import FakeApi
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
        with FakeApi() as fake, RunningServer(self.tmp, api=fake) as srv:
            up = self.client(srv.env, "ping")
        self.assertEqual(up.returncode, 0, up.stderr)
        self.assertIn(": answering", up.stdout)
        down = self.client(fake_env(self.tmp, VTC_PORT=free_port()), "ping")
        self.assertEqual(down.returncode, 1)
        self.assertIn("NOT answering", down.stdout)

    def test_send_prints_result(self):
        with FakeApi() as fake, RunningServer(self.tmp, api=fake) as srv:
            out = self.client(srv.env, "send", str(self.sample))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(f"== {self.sample}", out.stdout)
        self.assertIn("EN: привіт", out.stdout)

    def test_send_reports_fallback(self):
        with FakeApi() as fake, RunningServer(self.tmp, api=fake) as srv:
            fake.mode = "auth"
            out = self.client(srv.env, "send", str(self.sample))
        self.assertEqual(out.returncode, 1)
        self.assertIn("fell back", out.stdout)

    def test_send_reports_unreachable_server(self):
        out = self.client(fake_env(self.tmp, VTC_PORT=free_port()), "send", str(self.sample))
        self.assertEqual(out.returncode, 1)
        self.assertIn("request failed", out.stdout)

    def test_check_api(self):
        with FakeApi() as fake:
            ok = self.client(fake_env(self.tmp, api_url=fake.url), "check-api")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("API OK", ok.stdout)
            fake.mode = "auth"
            auth = self.client(fake_env(self.tmp, api_url=fake.url), "check-api")
            self.assertEqual(auth.returncode, 3)
            fake.mode = "overloaded"
            busy = self.client(fake_env(self.tmp, api_url=fake.url), "check-api")
            self.assertEqual(busy.returncode, 1)
            self.assertIn("API check FAILED: overloaded", busy.stderr)
        no_key_dir = self.tmp / "nokey"
        no_key_dir.mkdir()
        no_key = self.client(fake_env(no_key_dir, key=None), "check-api")
        self.assertEqual(no_key.returncode, 4)
        self.assertIn("API check FAILED: no_key", no_key.stderr)


if __name__ == "__main__":
    unittest.main()
