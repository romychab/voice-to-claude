"""Shared test helpers. Tests never call the real API: VTC_API_BASE_URL points at tests/fake_api.py."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional, Tuple

import server

REPO = Path(server.__file__).resolve().parent
PROMPT_TEXT = "TEST PROMPT: rewrite the dictation in English."
TEST_KEY = "sk-test-key"
NO_API = "http://127.0.0.1:9"  # nothing listens there


def fake_env(tmp: Path, api_url: str = NO_API, key: Optional[str] = TEST_KEY, **overrides) -> dict:
    """Environment for a server/client under test, rooted in a temp dir; key=None leaves no key file."""
    prompt = tmp / "prompt.md"
    if not prompt.exists():
        prompt.write_text(PROMPT_TEXT, encoding="utf-8")
    key_file = tmp / "api-key"
    if key is not None:
        key_file.write_text(key, encoding="utf-8")
    env = {
        "HOME": str(tmp),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "VTC_PROMPT_FILE": str(prompt),
        "VTC_LOG_DIR": str(tmp / "logs"),
        "VTC_API_KEY_FILE": str(key_file),
        "VTC_API_BASE_URL": api_url,
    }
    env.update({name: str(value) for name, value in overrides.items()})
    return env


def make_config(tmp: Path, api_url: str = NO_API, **overrides) -> server.Config:
    return server.load_config(fake_env(tmp, api_url=api_url, **overrides))


def read_log(tmp: Path) -> list:
    path = tmp / "logs" / "server.log"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never proxy localhost


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http(url: str, body=None, raw: Optional[bytes] = None, method: Optional[str] = None,
         headers: Optional[dict] = None, timeout: float = 20) -> Tuple[int, dict]:
    """Return (status, parsed JSON body)."""
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    request = urllib.request.Request(url, data=data, method=method or ("POST" if data is not None else "GET"),
                                     headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def chat(text) -> dict:
    return {"model": "claude-haiku", "messages": [{"role": "user", "content": text}], "stream": False}


class RunningServer:
    """Runs server.py in a subprocess on a free port; api is the FakeApi it talks to (default: nothing listens)."""

    def __init__(self, tmp: Path, api=None, **overrides):
        self.port = free_port()
        self.env = fake_env(tmp, api_url=api.url if api else NO_API, VTC_PORT=self.port, **overrides)
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc = None

    def __enter__(self):
        self.proc = subprocess.Popen([sys.executable, str(REPO / "server.py")], env=self.env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("server exited early: " + self.proc.stderr.read().decode())
            try:
                http(self.url + "/v1/models", timeout=1)
                return self
            except OSError:
                time.sleep(0.05)
        self.stop()
        raise RuntimeError("server did not start within 15s")

    def stop(self) -> int:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc.stderr.close()
        return self.proc.returncode

    def __exit__(self, *exc):
        self.stop()
