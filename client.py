#!/usr/bin/env python3
"""Helper for the voice-to-claude shell scripts: ping the server, send samples, check the API."""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import List, Optional

import server

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never proxy localhost


def base_url(cfg: server.Config) -> str:
    return f"http://{cfg.host}:{cfg.port}/v1"


def ping(cfg: server.Config, timeout: float = 2.0) -> bool:
    try:
        with _OPENER.open(base_url(cfg) + "/models", timeout=timeout) as response:
            return response.status == 200 and json.loads(response.read().decode("utf-8")).get("object") == "list"
    except (OSError, ValueError):
        return False


def send(cfg: server.Config, text: str) -> dict:
    body = {"model": server.MODEL_ID, "messages": [{"role": "user", "content": text}], "stream": False}
    request = urllib.request.Request(base_url(cfg) + "/chat/completions",
                                     data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    with _OPENER.open(request, timeout=cfg.timeout + 15) as response:
        return json.loads(response.read().decode("utf-8"))


def cmd_ping(cfg: server.Config, args) -> int:
    ok = ping(cfg)
    print(f"{base_url(cfg)}: {'answering' if ok else 'NOT answering'}")
    return 0 if ok else 1


def cmd_send(cfg: server.Config, args) -> int:
    status = 0
    for name in args.files:
        text = Path(name).read_text(encoding="utf-8")
        start = time.monotonic()
        try:
            reply = send(cfg, text)
        except (OSError, ValueError) as err:
            print(f"== {name}: request failed: {err}")
            status = 1
            continue
        content = reply["choices"][0]["message"]["content"]
        print(f"== {name} ({time.monotonic() - start:.1f}s, {reply.get('id')})")
        print(content)
        if content.strip() == text.strip():
            print("   (raw transcript came back: the server fell back - see the log)")
            status = 1
        print()
    return status


def cmd_check_api(cfg: server.Config, args) -> int:
    result = server.call_api(cfg, args.text)
    if result.outcome == "ok":
        print(f"API OK ({result.duration_ms} ms): {result.text}")
        return 0
    print(f"API check FAILED: {result.outcome}", file=sys.stderr)
    if result.error:
        print(result.error["message"], file=sys.stderr)
    return {"auth": 3, "no_key": 4}.get(result.outcome, 1)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ping", help="check that the server answers")
    send_parser = commands.add_parser("send", help="send transcript files through the server")
    send_parser.add_argument("files", nargs="+")
    check_parser = commands.add_parser("check-api", help="call the Claude API directly with prompt.md")
    check_parser.add_argument("--text", default="Привіт, це перевірка зв'язку. Скажи просто, що все працює.")
    args = parser.parse_args(argv)
    try:
        cfg = server.load_config()
    except ValueError as err:
        print(f"{server.APP}: invalid configuration: {err}", file=sys.stderr)
        return 2
    handlers = {"ping": cmd_ping, "send": cmd_send, "check-api": cmd_check_api}
    return handlers[args.command](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
