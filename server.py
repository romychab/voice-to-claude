#!/usr/bin/env python3
"""voice-to-claude: local OpenAI-compatible provider for Handy that rewrites dictation with the Claude API.

Handy posts each dictated transcript here; the transcript is sent to the Claude
Messages API with prompt.md as the system prompt, and the cleaned-up English
text is returned. On any failure the raw transcript is returned, so nothing the
user said is lost.

The server itself needs the anthropic package (see requirements.txt); the
bootstrap commands (--print-config, --get) run on Python 3.8+ without it.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime
import hashlib
import json
import logging
import logging.handlers
import os
import platform
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Mapping, Optional, Tuple
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
APP = "voice-to-claude"
MODEL_ID = "claude-haiku"


# --- configuration -----------------------------------------------------------

@dataclass(frozen=True)
class Config:
    host: str
    port: int
    model: str
    timeout: float
    prompt_file: Path
    state_dir: Path
    log_dir: Path
    log_level: str  # "debug" logs full content, "info" logs only lengths
    api_key_file: Path
    api_base_url: str
    venv_dir: Path

    @property
    def log_file(self) -> Path:
        return self.log_dir / "server.log"


def default_dirs(system: str, home: Path, env: Mapping[str, str]) -> Tuple[Path, Path]:
    """Return (state_dir, log_dir) for the given OS."""
    if system == "Darwin":
        return (home / "Library" / "Application Support" / APP,
                home / "Library" / "Logs" / APP)
    state = Path(env.get("XDG_STATE_HOME") or home / ".local" / "state") / APP
    return state, state


def load_config(env: Mapping[str, str] = os.environ, system: Optional[str] = None) -> Config:
    """Build the configuration from VTC_* variables; raises ValueError if invalid."""
    system = system or platform.system()
    home = Path(env.get("HOME") or str(Path.home()))
    state_dir, log_dir = default_dirs(system, home, env)
    log_level = env.get("VTC_LOG_LEVEL", "debug").strip().lower()
    if log_level not in ("debug", "info"):
        raise ValueError(f"VTC_LOG_LEVEL must be 'debug' or 'info', got {log_level!r}")
    try:
        port = int(env.get("VTC_PORT", "8787"))
        timeout = float(env.get("VTC_TIMEOUT", "30"))
    except ValueError as err:
        raise ValueError(f"VTC_PORT and VTC_TIMEOUT must be numbers ({err})") from None
    if not 1 <= port <= 65535:
        raise ValueError(f"VTC_PORT must be between 1 and 65535, got {port}")
    if timeout <= 0:
        raise ValueError(f"VTC_TIMEOUT must be positive, got {timeout}")
    return Config(
        host="127.0.0.1",
        port=port,
        model=env.get("VTC_MODEL") or "claude-haiku-5-5",
        timeout=timeout,
        prompt_file=Path(env.get("VTC_PROMPT_FILE") or HERE / "prompt.md"),
        state_dir=state_dir,
        log_dir=Path(env.get("VTC_LOG_DIR") or log_dir),
        log_level=log_level,
        api_key_file=Path(env.get("VTC_API_KEY_FILE") or state_dir / "api-key"),
        api_base_url=env.get("VTC_API_BASE_URL") or "https://api.anthropic.com",
        venv_dir=Path(env.get("VTC_VENV") or state_dir / "venv"),
    )


def config_values(cfg: Config) -> List[Tuple[str, str]]:
    """The configuration as (VARIABLE, value) pairs, shared with the shell scripts."""
    return [
        ("VTC_PORT", str(cfg.port)),
        ("VTC_MODEL", cfg.model),
        ("VTC_TIMEOUT", str(cfg.timeout)),
        ("VTC_PROMPT_FILE", str(cfg.prompt_file)),
        ("VTC_STATE_DIR", str(cfg.state_dir)),
        ("VTC_LOG_DIR", str(cfg.log_dir)),
        ("VTC_LOG_FILE", str(cfg.log_file)),
        ("VTC_LOG_LEVEL", cfg.log_level),
        ("VTC_API_KEY_FILE", str(cfg.api_key_file)),
        ("VTC_API_BASE_URL", cfg.api_base_url),
        ("VTC_VENV", str(cfg.venv_dir)),
    ]


def shell_config(cfg: Config) -> str:
    """Render the configuration as shell assignments for `eval` in the scripts."""
    return "\n".join(f"{name}={shlex.quote(value)}" for name, value in config_values(cfg))


# --- logging -------------------------------------------------------------------

LOG_MAX_BYTES = 5_000_000
LOG_BACKUPS = 3


class JsonLineFormatter(logging.Formatter):
    """One JSON object per line: ts, level, event, then the event's own fields."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "event": record.getMessage(),
        }
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["traceback"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


def setup_logging(cfg: Config, max_bytes: int = LOG_MAX_BYTES) -> logging.Logger:
    """Log to <log_dir>/server.log, rotating at max_bytes and keeping LOG_BACKUPS copies."""
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(APP)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for old in list(logger.handlers):
        logger.removeHandler(old)
        old.close()
    handler = logging.handlers.RotatingFileHandler(
        cfg.log_file, maxBytes=max_bytes, backupCount=LOG_BACKUPS, encoding="utf-8")
    handler.setFormatter(JsonLineFormatter())
    logger.addHandler(handler)
    return logger


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, exc_info=None, **fields) -> None:
    logger.log(level, event, exc_info=exc_info, extra={"fields": fields})


def redact(cfg: Config, text: Optional[str]) -> Optional[str]:
    """Full text at debug level; only its length at info level."""
    if text is None or cfg.log_level == "debug":
        return text
    return f"<{len(text)} chars>"


# --- claude api --------------------------------------------------------------

# Rewrites are tens to a few hundred tokens; this leaves room for long dictations.
MAX_TOKENS = 4096
# Extended thinking is off: it made a ~40-token rewrite 3-10x slower (hundreds of hidden
# tokens generated first) with the same output.
THINKING = {"type": "disabled"}
# One retry for errors that are usually gone a moment later, if the time budget allows it.
RETRYABLE = ("rate_limited", "overloaded", "connection")
RETRY_DELAY = 0.5
MIN_RETRY_BUDGET = 2.0
SPEND_LIMIT_CODES = ("enforced_spend_limit_reached", "contract_spend_limit_reached")


def read_api_key(path: Path) -> Optional[str]:
    """The key file's contents without surrounding whitespace, or None if missing, unreadable or empty."""
    try:
        key = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return key or None


def sdk_version() -> str:
    try:
        import anthropic
        return anthropic.__version__
    except Exception as err:  # a broken environment should be reported, not crash the caller
        return f"unavailable: {err}"


def error_outcome(err: BaseException, model: str) -> str:
    """The fallback reason for an exception raised by the API call, most specific first."""
    import anthropic
    if isinstance(err, anthropic.PaymentRequiredError) or (
            isinstance(err, anthropic.RateLimitError) and err.error_code in SPEND_LIMIT_CODES):
        return "no_credit"
    if isinstance(err, anthropic.RateLimitError):
        return "rate_limited"
    if isinstance(err, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return "auth"
    if isinstance(err, anthropic.NotFoundError):
        return "bad_model"
    if isinstance(err, anthropic.BadRequestError):
        message = err.api_message if isinstance(err.api_message, str) else err.message
        if "model" in message.lower() or model in message:
            return "bad_model"
    if isinstance(err, anthropic.InternalServerError):  # 529 overloaded and every other 5xx
        return "overloaded"
    if isinstance(err, anthropic.APITimeoutError):  # before its parent, APIConnectionError
        return "timeout"
    if isinstance(err, anthropic.APIConnectionError):
        return "connection"
    if isinstance(err, anthropic.APIStatusError):
        return "api_error"
    return "internal"


def error_info(err: BaseException, key: str = "") -> dict:
    """What the log says about an error; the key is masked in case an error quotes a header."""
    message = getattr(err, "api_message", None)
    if not isinstance(message, str):
        message = str(err)
    if key:
        message = message.replace(key, "<api-key>")
    return {"class": type(err).__name__, "status": getattr(err, "status_code", None), "message": message}


@dataclass
class ApiResult:
    outcome: str  # ok, or one of the fallback reasons
    text: str  # cleaned text; "" unless outcome == "ok"
    model: str
    request_id: Optional[str]
    stop_reason: Optional[str]
    usage: Optional[dict]
    error: Optional[dict]  # class, status, message
    raw_text: str  # the model's text as it came back
    attempts: int
    duration_ms: int
    prompt_sha256: str = ""
    prompt_chars: int = 0

    def log_fields(self, cfg: Config) -> dict:
        return {
            "outcome": self.outcome,
            "model": self.model,
            "request_id": self.request_id,
            "stop_reason": self.stop_reason,
            "usage": self.usage,
            "error": self.error,
            "attempts": self.attempts,
            "duration_ms": self.duration_ms,
            "prompt": f"<prompt.md sha256={self.prompt_sha256[:16]} chars={self.prompt_chars}>",
            "raw_text": redact(cfg, self.raw_text),
        }


# One client per (key, base_url): it keeps connections open between dictations.
# A replaced key file gets a new client on the next request.
_client_lock = threading.Lock()
_client_cache: dict = {}


def _client(anthropic, key: str, base_url: str):
    # SDK 2.13.0 merges ANTHROPIC_CUSTOM_HEADERS over the auth header even with an explicit api_key.
    # No other ANTHROPIC_* variable is read once api_key and base_url are passed.
    os.environ.pop("ANTHROPIC_CUSTOM_HEADERS", None)
    with _client_lock:
        client = _client_cache.get((key, base_url))
        if client is None:
            # Only the current key is needed. The old client is not closed: another thread may be using it.
            _client_cache.clear()
            # Explicit api_key and base_url: stray ANTHROPIC_* variables or profiles must not change
            # which key or endpoint is used. Retries are ours, so they fit in the time budget.
            client = anthropic.Anthropic(api_key=key, base_url=base_url, max_retries=0)
            _client_cache[(key, base_url)] = client
        return client


# Code spans (```fenced``` or `inline`) are kept as they are.
CODE_SPAN = re.compile(r"(```.*?```|`[^`\n]*`)", re.DOTALL)
TIGHT_EM_DASH = re.compile(r"(?<=\S)[ \t]*—[ \t]*(?=\S)")


def space_em_dashes(text: str) -> str:
    """Haiku writes "old—it"; in a terminal that reads as one hyphenated word, so make it "old — it"."""
    parts = CODE_SPAN.split(text)
    parts[::2] = [TIGHT_EM_DASH.sub(" — ", part) for part in parts[::2]]
    return "".join(parts)


def call_api(cfg: Config, transcript: str) -> ApiResult:
    """One Messages API call with prompt.md as system prompt; API errors become fallback outcomes."""
    start = time.monotonic()
    prompt = ""
    attempts = 0

    def finish(outcome: str, text: str = "", response=None, error: Optional[dict] = None,
               request_id: Optional[str] = None, raw_text: str = "") -> ApiResult:
        usage = None
        if response is not None:
            request_id = response._request_id
            usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
        return ApiResult(
            outcome=outcome, text=text, model=cfg.model, request_id=request_id,
            stop_reason=response.stop_reason if response is not None else None, usage=usage, error=error,
            raw_text=raw_text, attempts=attempts, duration_ms=_ms(start),
            prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(), prompt_chars=len(prompt))

    try:
        prompt = cfg.prompt_file.read_text(encoding="utf-8")  # re-read every time: edits apply live
    except (OSError, UnicodeDecodeError) as err:
        return finish("prompt_unreadable", error={"class": type(err).__name__, "status": None,
                                                  "message": f"cannot read {cfg.prompt_file}: {err}"})
    key = read_api_key(cfg.api_key_file)  # re-read every time: a replaced key applies live
    if key is None:
        return finish("no_key", error={"class": None, "status": None,
                                       "message": f"no API key in {cfg.api_key_file}"})
    if re.search(r"\s", key):
        return finish("no_key", error={"class": None, "status": None,
                                       "message": f"the key file {cfg.api_key_file} must hold one line with only the key"})
    try:
        import anthropic
        client = _client(anthropic, key, cfg.api_base_url)
    except Exception as err:
        return finish("internal", error=error_info(err, key))
    # Tags keep the model rewriting the dictation instead of replying to it (prompt.md refers to them).
    messages = [{"role": "user", "content": f"<transcript>\n{transcript}\n</transcript>"}]
    timeout = cfg.timeout
    while True:
        attempts += 1
        try:
            response = client.messages.create(model=cfg.model, max_tokens=MAX_TOKENS, thinking=THINKING,
                                              system=prompt, messages=messages, timeout=timeout)
            break
        except Exception as err:
            outcome = error_outcome(err, cfg.model)
            # retry-after is ignored on purpose: waiting 60 s would only delay the raw-text fallback.
            remaining = cfg.timeout - (time.monotonic() - start)
            if attempts == 1 and outcome in RETRYABLE and remaining >= MIN_RETRY_BUDGET:
                time.sleep(RETRY_DELAY)
                timeout = remaining - RETRY_DELAY
                continue
            return finish(outcome, error=error_info(err, key), request_id=getattr(err, "request_id", None))
    try:
        raw_text = "".join(block.text for block in response.content if block.type == "text")
        if response.stop_reason == "refusal":
            return finish("refusal", response=response, raw_text=raw_text)
        if response.stop_reason == "max_tokens":  # paste the raw transcript, not half a rewrite
            return finish("truncated", response=response, raw_text=raw_text)
        text = space_em_dashes(raw_text.strip())
        if not text:
            return finish("empty_output", response=response, raw_text=raw_text)
        return finish("ok", text=text, response=response, raw_text=raw_text)
    except Exception as err:  # an unusable response must still fall back to the raw transcript
        return finish("internal", error=error_info(err, key))


# --- http ----------------------------------------------------------------------

class BadRequest(Exception):
    pass


def content_text(content) -> str:
    """Message content is a string, or a list of parts of which only text parts count."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part["text"] for part in content
                       if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str))
    raise BadRequest("user message content must be a string or a list of text parts")


def extract_transcript(payload) -> str:
    """The transcript is the content of the last user message."""
    if not isinstance(payload, dict):
        raise BadRequest("request body must be a JSON object")
    messages = payload.get("messages")
    if not isinstance(messages, list):
        raise BadRequest("'messages' must be a list")
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            return content_text(message.get("content"))
    raise BadRequest("no user message in 'messages'")


def models_body() -> dict:
    return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "created": 0, "owned_by": APP}]}


def completion_body(request_id: str, model: str, content: str) -> dict:
    return {
        "id": request_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def error_body(message: str) -> dict:
    return {"error": {"message": message, "type": "invalid_request_error"}}


def safe_headers(headers) -> dict:
    secret = ("authorization", "x-api-key")
    return {key: ("<redacted>" if key.lower() in secret else value) for key, value in headers.items()}


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


def make_handler(cfg: Config, logger: logging.Logger):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"{APP}/1"

        def log_message(self, format, *args):  # replaced by our JSON log
            pass

        def do_GET(self):
            start = time.monotonic()
            if urlparse(self.path).path.rstrip("/") == "/v1/models":
                status = self._send_json(200, models_body())
            else:
                status = self._send_json(404, error_body(f"unknown path {self.path}"))
            log_event(logger, "http", method="GET", path=self.path, status=status, duration_ms=_ms(start))

        def do_POST(self):
            start = time.monotonic()
            if urlparse(self.path).path.rstrip("/") == "/v1/chat/completions":
                self._completion(start)
                return
            try:
                self._read_body()  # drain it: closing with unread data can reset the connection
            except ValueError:
                pass
            status = self._send_json(404, error_body(f"unknown path {self.path}"))
            log_event(logger, "http", method="POST", path=self.path, status=status, duration_ms=_ms(start))

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length > 0 else b""

        def _send_json(self, status: int, body: dict) -> int:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return status

        def _completion(self, start: float) -> None:
            request_id = "vtc-" + uuid.uuid4().hex[:16]
            fields = {"request_id": request_id, "client": self.client_address[0],
                      "headers": safe_headers(self.headers)}
            transcript = None
            try:
                try:
                    raw = self._read_body()
                    fields["body"] = redact(cfg, raw.decode("utf-8", errors="replace"))
                    payload = json.loads(raw.decode("utf-8"))
                    transcript = extract_transcript(payload)
                except (ValueError, BadRequest) as err:
                    fields.update(outcome="bad_request", error=str(err), duration_ms=_ms(start))
                    log_event(logger, "completion", logging.WARNING, **fields)
                    self._send_json(400, error_body(str(err)))
                    return
                model = payload.get("model") if isinstance(payload.get("model"), str) else MODEL_ID
                fields.update(requested_model=payload.get("model"), transcript=redact(cfg, transcript))
                if not transcript.strip():
                    outcome, content = "empty_input", ""
                else:
                    result = call_api(cfg, transcript)
                    fields["api"] = result.log_fields(cfg)
                    if result.outcome == "ok":
                        outcome, content = "ok", result.text
                    else:  # never lose what the user said
                        outcome, content = "fallback_" + result.outcome, transcript
                fields.update(outcome=outcome, response=redact(cfg, content), duration_ms=_ms(start))
                level = logging.INFO if outcome in ("ok", "empty_input") else logging.WARNING
                log_event(logger, "completion", level, **fields)
                self._send_json(200, completion_body(request_id, model, content))
            except Exception:
                fields["duration_ms"] = _ms(start)
                log_event(logger, "exception", logging.ERROR, exc_info=True, **fields)
                try:
                    if transcript:
                        self._send_json(200, completion_body(request_id, MODEL_ID, transcript))
                    else:
                        self._send_json(500, error_body("internal error; see server.log"))
                except OSError:
                    pass  # client already gone

    return Handler


def git_version() -> str:
    try:
        out = subprocess.run(["git", "-C", str(HERE), "describe", "--always", "--dirty"],
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def startup_fields(cfg: Config) -> dict:
    config = {key: str(value) for key, value in dataclasses.asdict(cfg).items()}
    config["log_file"] = str(cfg.log_file)
    return {
        "server_version": git_version(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "pid": os.getpid(),
        "anthropic_sdk_version": sdk_version(),
        "model": cfg.model,
        "key_file": {"path": str(cfg.api_key_file), "present": read_api_key(cfg.api_key_file) is not None},
        "config": config,
    }


def serve(cfg: Config) -> int:
    logger = setup_logging(cfg)
    try:
        httpd = ThreadingHTTPServer((cfg.host, cfg.port), make_handler(cfg, logger))
    except OSError as err:
        log_event(logger, "startup_failed", logging.ERROR, error=str(err), host=cfg.host, port=cfg.port)
        print(f"{APP}: cannot listen on {cfg.host}:{cfg.port}: {err}", file=sys.stderr)
        return 1
    httpd.daemon_threads = True

    def stop(signum, frame):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log_event(logger, "startup", **startup_fields(cfg))
    print(f"{APP} listening on http://{cfg.host}:{cfg.port}/v1 (log: {cfg.log_file})", flush=True)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        log_event(logger, "shutdown")
    return 0


# --- command line --------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Local OpenAI-compatible provider for Handy that rewrites dictation with the Claude API.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--print-config", action="store_true",
                       help="print the effective configuration as shell assignments and exit")
    group.add_argument("--get", metavar="NAME",
                       help="print one configuration value (for example VTC_STATE_DIR) and exit")
    args = parser.parse_args(argv)
    try:
        cfg = load_config()
    except ValueError as err:
        print(f"{APP}: invalid configuration: {err}", file=sys.stderr)
        return 2
    if args.print_config:
        print(shell_config(cfg))
        return 0
    if args.get:
        values = dict(config_values(cfg))
        if args.get not in values:
            print(f"{APP}: unknown setting {args.get!r}; known: {', '.join(values)}", file=sys.stderr)
            return 2
        print(values[args.get])
        return 0
    return serve(cfg)


if __name__ == "__main__":
    sys.exit(main())
