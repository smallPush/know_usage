#!/usr/bin/env python3
"""Serve the Token Pulse web dashboard using only the standard library."""

from __future__ import annotations

import argparse
import json
import os
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from token_usage import agy_events, agy_quotas, codex_events, codex_live_quotas, codex_quotas, usage_payload


ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"
DEFAULT_AGY_PATHS = [
    Path("~/.agy").expanduser(),
    Path("~/.antigravity").expanduser(),
    Path("~/.config/agy").expanduser(),
    Path("~/.gemini/antigravity-cli").expanduser(),
    Path("~/.local/share/agy").expanduser(),
    Path("~/.config/Antigravity/logs").expanduser(),
]


def collect_usage(days: int, live_quota: bool = True) -> dict:
    codex_path = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser() / "sessions"
    codex, codex_files, codex_errors = codex_events(codex_path)
    agy, agy_files, agy_errors = agy_events(DEFAULT_AGY_PATHS)
    quotas = codex_quotas(codex_path)
    quota_warnings = []
    if live_quota:
        live_codex, codex_quota_warning = codex_live_quotas()
        if live_codex:
            quotas = live_codex
        if codex_quota_warning:
            quota_warnings.append(codex_quota_warning)
        live_agy, agy_quota_warning = agy_quotas()
        quotas.extend(live_agy)
        if agy_quota_warning:
            quota_warnings.append(agy_quota_warning)
    warnings = [*codex_errors, *agy_errors, *quota_warnings]
    events = sorted([*codex, *agy], key=lambda event: event.timestamp)
    payload = usage_payload(events, quotas, days, {"codex": codex_files, "agy": agy_files}, warnings)
    payload.pop("events")
    return payload


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_ROOT), **kwargs)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/usage":
            return super().do_GET()
        query = parse_qs(parsed.query)
        try:
            days = max(1, min(365, int(query.get("days", ["30"])[0])))
        except ValueError:
            return self.send_json({"error": "days must be an integer"}, 400)
        try:
            self.send_json(collect_usage(days, query.get("live", ["1"])[0] != "0"))
        except Exception as exc:
            self.send_json({"error": str(exc)}, 500)

    def send_json(self, value: dict, status: int = 200) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        print(f"[web] {format % args}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Serve the Token Pulse web dashboard")
    parser.add_argument("--host", default="127.0.0.1", help="listen address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="listen port (default: 8765)")
    parser.add_argument("--no-open", action="store_true", help="do not open a browser")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    url = f"http://{args.host}:{args.port}"
    print(f"Token Pulse is running at {url}")
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Token Pulse.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
