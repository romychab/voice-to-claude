#!/usr/bin/env python3
"""voice-to-claude: local OpenAI-compatible provider for Handy.

Handy posts each dictated transcript here; the transcript is run through
`claude -p` (the user's Claude subscription) with prompt.md as the system
prompt, and the cleaned-up English text is returned. On any failure the raw
transcript is returned, so nothing the user said is lost.

Python 3.8+ standard library only.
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
import shutil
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
    claude_bin: str
    prompt_file: Path
    state_dir: Path
    work_dir: Path
    log_dir: Path
    log_level: str  # "debug" logs full content, "info" logs only lengths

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
        model=env.get("VTC_MODEL") or "haiku",
        timeout=timeout,
        # shutil.which keeps symlinks: Claude Code auto-updates by re-pointing them.
        claude_bin=env.get("VTC_CLAUDE_BIN") or shutil.which("claude", path=env.get("PATH")) or "claude",
        prompt_file=Path(env.get("VTC_PROMPT_FILE") or HERE / "prompt.md"),
        state_dir=state_dir,
        work_dir=Path(env.get("VTC_WORKDIR") or state_dir / "work"),
        log_dir=Path(env.get("VTC_LOG_DIR") or log_dir),
        log_level=log_level,
    )


def config_values(cfg: Config) -> List[Tuple[str, str]]:
    """The configuration as (VARIABLE, value) pairs, shared with the shell scripts."""
    return [
        ("VTC_PORT", str(cfg.port)),
        ("VTC_MODEL", cfg.model),
        ("VTC_TIMEOUT", str(cfg.timeout)),
        ("VTC_CLAUDE_BIN", cfg.claude_bin),
        ("VTC_PROMPT_FILE", str(cfg.prompt_file)),
        ("VTC_STATE_DIR", str(cfg.state_dir)),
        ("VTC_WORKDIR", str(cfg.work_dir)),
        ("VTC_LOG_DIR", str(cfg.log_dir)),
        ("VTC_LOG_FILE", str(cfg.log_file)),
        ("VTC_LOG_LEVEL", cfg.log_level),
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


# --- claude --------------------------------------------------------------------

# Never add --bare: it ignores OAuth/keychain credentials, so the subscription would not be used.
# Extended thinking is off: on Haiku it generated 500-1100 hidden tokens (6-30 s) before a
# ~40-token rewrite; without it a dictation takes ~2.5 s with the same output.
CLAUDE_FLAGS = ["--tools", "", "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands",
                "--settings", '{"alwaysThinkingEnabled": false}']
STDERR_LIMIT = 4000
# Any of these would make claude bill an API key or a cloud provider instead of the subscription.
SUBSCRIPTION_OVERRIDES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
                          "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")


def claude_env() -> dict:
    return {key: value for key, value in os.environ.items() if key not in SUBSCRIPTION_OVERRIDES}


@dataclass
class ClaudeResult:
    outcome: str  # ok | error | timeout | empty_output | spawn_failed | prompt_unreadable
    text: str  # cleaned text; "" unless outcome == "ok"
    argv: List[str]
    exit_code: Optional[int]
    stdout: str
    stderr: str
    duration_ms: int
    prompt_sha256: str = ""
    prompt_chars: int = 0

    def log_fields(self, cfg: Config) -> dict:
        argv = list(self.argv)
        if "--system-prompt" in argv:
            index = argv.index("--system-prompt") + 1
            argv[index] = f"<prompt.md sha256={self.prompt_sha256[:16]} chars={self.prompt_chars}>"
        return {
            "outcome": self.outcome,
            "argv": argv,
            "cwd": str(cfg.work_dir),
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "stdout": redact(cfg, self.stdout),
            "stderr": self.stderr,
        }


def build_argv(cfg: Config, system_prompt: str) -> List[str]:
    return [cfg.claude_bin, "-p", "--model", cfg.model, "--system-prompt", system_prompt, *CLAUDE_FLAGS]


def _decode(data: Optional[bytes]) -> str:
    return (data or b"").decode("utf-8", errors="replace")


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


# Code spans (```fenced``` or `inline`) are kept as they are.
CODE_SPAN = re.compile(r"(```.*?```|`[^`\n]*`)", re.DOTALL)
TIGHT_EM_DASH = re.compile(r"(?<=\S)[ \t]*—[ \t]*(?=\S)")


def space_em_dashes(text: str) -> str:
    """Haiku writes "old—it"; in a terminal that reads as one hyphenated word, so make it "old — it"."""
    parts = CODE_SPAN.split(text)
    parts[::2] = [TIGHT_EM_DASH.sub(" — ", part) for part in parts[::2]]
    return "".join(parts)


def run_claude(cfg: Config, transcript: str) -> ClaudeResult:
    """Run `claude -p` with prompt.md as system prompt and the transcript on stdin."""
    start = time.monotonic()
    prompt = ""

    def finish(outcome: str, argv: List[str], text: str = "", exit_code: Optional[int] = None,
               stdout: str = "", stderr: str = "") -> ClaudeResult:
        return ClaudeResult(
            outcome=outcome, text=text, argv=argv, exit_code=exit_code, stdout=stdout,
            stderr=stderr[:STDERR_LIMIT], duration_ms=int((time.monotonic() - start) * 1000),
            prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(), prompt_chars=len(prompt))

    try:
        prompt = cfg.prompt_file.read_text(encoding="utf-8")  # re-read every time: edits apply live
    except (OSError, UnicodeDecodeError) as err:
        return finish("prompt_unreadable", [], stderr=f"cannot read {cfg.prompt_file}: {err}")
    argv = build_argv(cfg, prompt)
    try:
        cfg.work_dir.mkdir(parents=True, exist_ok=True)
        # Own process group, so a timeout can kill claude together with anything it started.
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=str(cfg.work_dir), env=claude_env(), start_new_session=True)
    except OSError as err:
        return finish("spawn_failed", argv, stderr=str(err))
    try:
        # Tags keep the model rewriting the dictation instead of replying to it (prompt.md refers to them).
        stdin = f"<transcript>\n{transcript}\n</transcript>"
        out, err = proc.communicate(stdin.encode("utf-8"), timeout=cfg.timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
        return finish("timeout", argv, exit_code=proc.returncode, stdout=_decode(out), stderr=_decode(err))
    stdout, stderr = _decode(out), _decode(err)
    if proc.returncode != 0:
        return finish("error", argv, exit_code=proc.returncode, stdout=stdout, stderr=stderr)
    text = space_em_dashes(stdout.strip())
    if not text:
        return finish("empty_output", argv, exit_code=0, stdout=stdout, stderr=stderr)
    return finish("ok", argv, text=text, exit_code=0, stdout=stdout, stderr=stderr)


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
                    result = run_claude(cfg, transcript)
                    fields["claude"] = result.log_fields(cfg)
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


def claude_version(cfg: Config) -> str:
    try:
        out = subprocess.run([cfg.claude_bin, "--version"], capture_output=True, text=True, timeout=15)
        return (out.stdout or out.stderr).strip() or f"exit code {out.returncode}"
    except (OSError, subprocess.SubprocessError) as err:
        return f"unavailable: {err}"


def startup_fields(cfg: Config) -> dict:
    config = {key: str(value) for key, value in dataclasses.asdict(cfg).items()}
    config["log_file"] = str(cfg.log_file)
    return {
        "server_version": git_version(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "pid": os.getpid(),
        "claude_version": claude_version(cfg),
        "claude_flags": CLAUDE_FLAGS,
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
        description="Local OpenAI-compatible provider for Handy that runs dictation through `claude -p`.")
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
