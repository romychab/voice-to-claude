#!/usr/bin/env python3
"""A fake Claude Messages API for the tests: POST /v1/messages, answered according to a mode.

In a test:

    with FakeApi() as fake:
        fake.mode = "auth"           # every request gets a 401 ...
        fake.script = ["overloaded"]  # ... except that the next one gets a 529
        ... point VTC_API_BASE_URL at fake.url ...
        fake.requests[-1]["body"]     # what the client sent

As a script it serves in the foreground (used by the Docker test):

    python3 tests/fake_api.py --port 8790 [--reject-key K ...]

Python 3.8+ standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import signal
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TRANSCRIPT = re.compile(r"<transcript>\n(.*)\n</transcript>", re.DOTALL)

# mode -> (status, error type, message, extra error fields, extra headers)
ERRORS = {
    "auth": (401, "authentication_error", "invalid x-api-key", {}, {}),
    "not_found": (404, "not_found_error", "model: claude-nope", {}, {}),
    # No "model" in this message: it stands for a 400 the outcome mapping must not take for a bad model.
    "bad_request": (400, "invalid_request_error", "messages: text content blocks must be non-empty", {}, {}),
    "billing": (402, "billing_error", "Your credit balance is too low to access the Anthropic API.", {}, {}),
    # The SDK picks EnforcedSpendLimitReachedError from (429, details.error_code); see anthropic/_error_classes.py.
    "spend_limit": (429, "rate_limit_error", "You have reached your specified API usage limits.",
                    {"details": {"error_code": "enforced_spend_limit_reached"}}, {}),
    "rate": (429, "rate_limit_error", "Number of request tokens has exceeded your per-minute rate limit.",
             {}, {"retry-after": "60"}),
    "overloaded": (529, "overloaded_error", "Overloaded", {}, {}),
    "server_error": (500, "api_error", "Internal server error", {}, {}),
}

# mode -> (content blocks, stop_reason); "ok" echoes the transcript instead.
ANSWERS = {
    "refusal": ([], "refusal"),
    "max_tokens": ([{"type": "text", "text": "partial"}], "max_tokens"),
    "empty": ([], "end_turn"),
}


def user_text(body) -> str:
    """The text between the transcript tags of the last message, or all of it if there are no tags."""
    try:
        content = body["messages"][-1]["content"]
    except (KeyError, IndexError, TypeError):
        return ""
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not isinstance(content, str):
        return ""
    match = TRANSCRIPT.search(content)
    return match.group(1) if match else content


def bearer_key(headers: dict) -> str:
    auth = headers.get("authorization", "")
    return auth[len("Bearer "):] if auth.startswith("Bearer ") else headers.get("x-api-key", "")


class FakeApi:
    def __init__(self, port: int = 0):
        self.port = port
        self.url = ""
        self.mode = "ok"
        self.script = []  # modes for the next requests, one each, before falling back to .mode
        self.barrier = None  # a threading.Barrier: requests wait until all parties arrive (broken: 500)
        self.reject_keys = set()  # bearer keys that get the "auth" answer
        self.requests = []  # {"path", "headers" (lower-case keys), "body"}
        self._lock = threading.Lock()
        self._closed = threading.Event()  # releases "hang" handlers on exit
        self._httpd = None
        self._thread = None

    def __enter__(self) -> "FakeApi":
        self._httpd = ThreadingHTTPServer(("127.0.0.1", self.port), _make_handler(self))
        self._httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._closed.set()
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join()

    def _next_mode(self, key: str) -> str:
        with self._lock:
            mode = self.script.pop(0) if self.script else self.mode
        return "auth" if key in self.reject_keys else mode

    def _record(self, request: dict) -> None:
        with self._lock:
            self.requests.append(request)


def _make_handler(fake: FakeApi):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # keep test output quiet
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                body = None
            headers = {key.lower(): value for key, value in self.headers.items()}
            fake._record({"path": self.path, "headers": headers, "body": body})
            request_id = "req_fake" + uuid.uuid4().hex[:20]
            if self.path.rstrip("/") != "/v1/messages":
                self._error(request_id, 404, "not_found_error", "Not found", {}, {})
                return
            barrier = fake.barrier
            if barrier is not None:
                try:
                    barrier.wait(timeout=5)
                except threading.BrokenBarrierError:
                    self._error(request_id, 500, "api_error", "barrier not reached: requests did not overlap",
                                {}, {})
                    return
            mode = fake._next_mode(bearer_key(headers))
            if mode == "hang":
                fake._closed.wait()
                return
            if mode in ERRORS:
                self._error(request_id, *ERRORS[mode])
                return
            if mode == "ok":
                content, stop_reason = [{"type": "text", "text": "EN: " + user_text(body)}], "end_turn"
            else:
                content, stop_reason = ANSWERS[mode]
            self._send(200, request_id, {
                "id": "msg_fake" + uuid.uuid4().hex[:20],
                "type": "message",
                "role": "assistant",
                "model": (body or {}).get("model", "claude-fake"),
                "content": content,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": len(raw), "output_tokens": sum(len(c["text"]) for c in content)},
            }, {})

        def _error(self, request_id, status, error_type, message, extra, headers):
            error = {"type": error_type, "message": message}
            error.update(extra)
            self._send(status, request_id, {"type": "error", "error": error, "request_id": request_id}, headers)

        def _send(self, status, request_id, body, headers):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("request-id", request_id)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Serve a fake Claude Messages API in the foreground.")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--reject-key", action="append", default=[], metavar="K",
                        help="answer requests with this bearer key with a 401 (repeatable)")
    args = parser.parse_args(argv)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda signum, frame: stop.set())
    signal.signal(signal.SIGINT, lambda signum, frame: stop.set())
    with FakeApi(args.port) as fake:
        fake.reject_keys = set(args.reject_key)
        print("fake API listening on " + fake.url, flush=True)
        while not stop.wait(0.5):
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
