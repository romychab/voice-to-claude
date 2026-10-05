"""Shared test helpers. Tests never call the real claude: VTC_CLAUDE_BIN points at tests/fake_claude."""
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
FAKE_CLAUDE = REPO / "tests" / "fake_claude"
PROMPT_TEXT = "TEST PROMPT: rewrite the dictation in English."


def fake_env(tmp: Path, **overrides) -> dict:
    """Environment for a server/client under test, rooted in a temp dir."""
    prompt = tmp / "prompt.md"
    if not prompt.exists():
        prompt.write_text(PROMPT_TEXT, encoding="utf-8")
    env = {
        "HOME": str(tmp),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "VTC_CLAUDE_BIN": str(FAKE_CLAUDE),
        "VTC_PROMPT_FILE": str(prompt),
        "VTC_LOG_DIR": str(tmp / "logs"),
        "VTC_WORKDIR": str(tmp / "work"),
        "FAKE_CLAUDE_RECORD": str(tmp / "fake_record.json"),
    }
    env.update({key: str(value) for key, value in overrides.items()})
    return env


def make_config(tmp: Path, **overrides) -> server.Config:
    return server.load_config(fake_env(tmp, **overrides))


def read_record(tmp: Path) -> Optional[dict]:
    """What the fake claude saw on its last run, or None if it never ran."""
    path = tmp / "fake_record.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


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
    """Runs server.py in a subprocess on a free port, using the fake claude."""

    def __init__(self, tmp: Path, **overrides):
        self.port = free_port()
        self.env = fake_env(tmp, VTC_PORT=self.port, **overrides)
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
