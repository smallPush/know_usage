#!/usr/bin/env python3
"""Local usage dashboard for Codex, Agy/Antigravity, Claude, OpenCode, and GitHub Copilot.

Uses only the standard library and never sends usage data off the machine.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
from time import monotonic
from typing import Any, Iterable


METRICS = ("input", "output", "cached", "reasoning", "total")
SOURCES = ("codex", "agy", "claude", "opencode")
ANSI = re.compile(r"\x1b\[[0-9;]*m")

DEFAULT_AGY_PATHS: tuple[Path, ...] = (
    Path(os.environ.get("GEMINI_HOME", "~/.gemini")).expanduser(),
    Path(os.environ.get("AGY_HOME", "~/.agy")).expanduser(),
    Path(os.environ.get("ANTIGRAVITY_HOME", "~/.antigravity")).expanduser(),
    Path("~/.antigravity-ide").expanduser(),
    Path("~/.config/agy").expanduser(),
    Path("~/.config/Antigravity").expanduser(),
    Path("~/.local/share/agy").expanduser(),
    Path("~/.local/share/antigravity").expanduser(),
    Path("~/.local/state/agy").expanduser(),
    Path("~/.local/state/antigravity").expanduser(),
)

DEFAULT_CLAUDE_PATHS: tuple[Path, ...] = (
    Path(os.environ.get("CLAUDE_CONFIG_DIR", "~/.claude")).expanduser(),
    Path("~/.config/claude").expanduser(),
)

DEFAULT_OPENCODE_PATHS: tuple[Path, ...] = (
    Path(os.environ.get("OPENCODE_DATA_DIR", "~/.local/share/opencode")).expanduser(),
    Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser() / "opencode",
    Path("~/.opencode").expanduser(),
    Path("~/.config/opencode").expanduser(),
)


@dataclass
class Usage:
    source: str
    timestamp: datetime
    session: str
    model: str = "unknown"
    input: int = 0
    output: int = 0
    cached: int = 0
    reasoning: int = 0
    total: int = 0


@dataclass
class Quota:
    source: str
    group: str
    name: str
    remaining: float
    reset_time: datetime | None = None
    observed_at: datetime | None = None
    available_units: float | None = None
    total_units: float | None = None


def number(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def parse_time(value: Any, fallback: datetime | None = None) -> datetime:
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 10_000_000_000 else value
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (ValueError, OSError):
            pass
    if isinstance(value, str) and value:
        raw = value.strip().replace("Z", "+00:00")
        try:
            result = datetime.fromisoformat(raw)
            return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result
        except ValueError:
            pass
    return fallback or datetime.now().astimezone()


def metric_dict(raw: dict[str, Any]) -> dict[str, int]:
    """Normalize token usage formats observed in Codex, Gemini, Claude, OpenCode, and Antigravity."""
    cache = raw.get("cache") if isinstance(raw.get("cache"), dict) else {}
    raw_input = number(
        raw.get("input_tokens",
        raw.get("inputTokens",
        raw.get("promptTokenCount",
        raw.get("prompt_tokens",
        raw.get("prompt_token_count",
        raw.get("input"))))))
    )
    output = number(
        raw.get("output_tokens",
        raw.get("outputTokens",
        raw.get("candidatesTokenCount",
        raw.get("completion_tokens",
        raw.get("candidates_token_count",
        raw.get("output"))))))
    )
    cached = number(
        raw.get("cached_input_tokens",
        raw.get("cachedTokens",
        raw.get("cachedContentTokenCount",
        raw.get("cache_read_input_tokens",
        raw.get("cache_read_tokens",
        raw.get("cached_tokens",
        raw.get("cached_content_token_count",
        raw.get("cached",
        cache.get("read")))))))))
    )
    cache_write = number(
        raw.get("cache_creation_input_tokens",
        raw.get("cache_write_input_tokens",
        raw.get("cache_creation_tokens",
        raw.get("cache_write_tokens",
        cache.get("write")))))
    )
    reasoning = number(
        raw.get("reasoning_output_tokens",
        raw.get("reasoningTokens",
        raw.get("thoughtsTokenCount",
        raw.get("thinking_tokens",
        raw.get("thoughts_token_count",
        raw.get("thoughts",
        raw.get("reasoning")))))))
    )
    total = number(
        raw.get("total_tokens",
        raw.get("totalTokens",
        raw.get("totalTokenCount",
        raw.get("total_token_count",
        raw.get("total")))))
    )
    separate_cache = (
        isinstance(raw.get("cache"), dict)
        or any(key in raw for key in (
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_write_input_tokens",
            "cache_creation_tokens",
            "cache_write_tokens",
        ))
    )
    if separate_cache and (cached or cache_write):
        if not (total and total == raw_input + output + reasoning and raw_input >= cached + cache_write):
            raw_input += cached + cache_write
    return {
        "input": raw_input,
        "output": output,
        "cached": cached,
        "reasoning": reasoning,
        "total": total,
    }


def has_usage(raw: dict[str, Any]) -> bool:
    if not isinstance(raw, dict):
        return False
    keys = {str(key).lower() for key in raw}
    token_keys = {
        "input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
        "inputtokens", "outputtokens", "totaltokens", "prompttokencount",
        "candidatestokencount", "totaltokencount", "cachedcontenttokencount",
        "thoughtstokencount", "reasoning_output_tokens", "thinking_tokens",
        "cache_read_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
        "cache_write_input_tokens", "cache_creation_tokens", "cache_write_tokens",
        "prompt_tokens", "completion_tokens", "cached_tokens",
        "prompt_token_count", "candidates_token_count", "total_token_count",
    }
    if keys & token_keys:
        return bool(sum(metric_dict(raw).values()))
    short_keys = {"input", "output", "total", "cached", "cache", "thoughts", "reasoning"}
    matching = keys & short_keys
    if len(matching) >= 2 and any(k in keys for k in ("input", "total", "output")):
        scalar_keys = [k for k in matching if k != "cache"]
        cache_ok = "cache" not in matching or isinstance(raw.get("cache"), dict)
        if cache_ok and scalar_keys and all(isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool) for k in scalar_keys):
            return bool(sum(metric_dict(raw).values()))
    return False


def codex_events(root: Path) -> tuple[list[Usage], int, list[str]]:
    events: list[Usage] = []
    files = sorted(root.glob("**/*.jsonl")) if root.exists() else []
    errors: list[str] = []
    for path in files:
        session = path.stem
        model = "unknown"
        previous = {key: 0 for key in METRICS}
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    payload = item.get("payload") or {}
                    if item.get("type") == "session_meta":
                        session = str(payload.get("id") or session)
                    elif item.get("type") == "turn_context":
                        model = str(payload.get("model") or model)
                    if item.get("type") != "event_msg" or payload.get("type") != "token_count":
                        continue
                    current = metric_dict(((payload.get("info") or {}).get("total_token_usage") or {}))
                    if not current["total"]:
                        continue
                    delta: dict[str, int] = {}
                    for key in METRICS:
                        # Cumulative counts may reset after compaction or session resumption.
                        delta[key] = current[key] - previous[key] if current[key] >= previous[key] else current[key]
                    previous = current
                    if delta["total"]:
                        events.append(Usage("codex", parse_time(item.get("timestamp")), session, model, **delta))
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return events, len(files), errors


def codex_quotas(root: Path) -> list[Quota]:
    """Return the latest rate-limit state stored by Codex."""
    latest: tuple[datetime, dict[str, Any]] | None = None
    files = sorted(root.glob("**/*.jsonl"), key=lambda path: path.stat().st_mtime, reverse=True) if root.exists() else []
    for path in files:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    payload = item.get("payload") or {}
                    limits = payload.get("rate_limits") if payload.get("type") == "token_count" else None
                    stamp = parse_time(item.get("timestamp"), datetime.min.replace(tzinfo=timezone.utc))
                    if limits and (latest is None or stamp > latest[0]):
                        latest = stamp, limits
        except OSError:
            continue
    if not latest:
        return []
    quotas: list[Quota] = []
    for key, fallback in (("primary", "Primary limit"), ("secondary", "Secondary limit")):
        bucket = latest[1].get(key)
        if not isinstance(bucket, dict) or bucket.get("used_percent") is None:
            continue
        minutes = number(bucket.get("window_minutes"))
        name = "Weekly" if minutes == 10080 else ("5 hours" if minutes == 300 else fallback)
        reset = parse_time(bucket.get("resets_at")) if bucket.get("resets_at") else None
        remaining = max(0.0, min(1.0, 1 - float(bucket["used_percent"]) / 100))
        quotas.append(Quota("codex", "Codex", name, remaining, reset, latest[0]))
    return quotas


def parse_codex_live_quotas(value: dict[str, Any]) -> list[Quota]:
    """Normalize the live account/rateLimits/read app-server response."""
    limits = value.get("rateLimits") or {}
    observed = datetime.now(timezone.utc)
    quotas: list[Quota] = []
    for key, fallback in (("primary", "Primary limit"), ("secondary", "Secondary limit")):
        bucket = limits.get(key)
        if not isinstance(bucket, dict) or bucket.get("usedPercent") is None:
            continue
        minutes = number(bucket.get("windowDurationMins"))
        name = "Weekly" if minutes == 10080 else ("5 hours" if minutes == 300 else fallback)
        reset = parse_time(bucket.get("resetsAt")) if bucket.get("resetsAt") else None
        used = max(0.0, min(1.0, float(bucket["usedPercent"]) / 100))
        quotas.append(Quota("codex", "Codex", name, 1 - used, reset, observed))
    return quotas


def codex_live_quotas(timeout: float = 8) -> tuple[list[Quota], str | None]:
    """Retrieve the current Codex quota through its local app-server protocol."""
    executable = shutil.which("codex")
    if not executable:
        return [], "The codex command was not found; using its last local quota snapshot."
    process: subprocess.Popen[str] | None = None
    selector = DefaultSelector()
    try:
        process = subprocess.Popen(
            [executable, "app-server", "--stdio"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1,
        )
        if process.stdin is None or process.stdout is None:
            raise OSError("app-server pipes are unavailable")
        selector.register(process.stdout, EVENT_READ)
        process.stdin.write(json.dumps({
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "know_usage", "version": "1"}},
        }) + "\n")
        process.stdin.flush()
        deadline = monotonic() + timeout
        initialized = False
        while monotonic() < deadline:
            if not selector.select(max(0, deadline - monotonic())):
                break
            line = process.stdout.readline()
            if not line:
                break
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") == 1 and not initialized:
                initialized = True
                process.stdin.write(json.dumps({"method": "initialized"}) + "\n")
                process.stdin.write(json.dumps({"id": 2, "method": "account/rateLimits/read"}) + "\n")
                process.stdin.flush()
            elif message.get("id") == 2:
                if message.get("error"):
                    return [], f"Codex could not retrieve its live quota: {message['error']}"
                quotas = parse_codex_live_quotas(message.get("result") or {})
                return (quotas, None) if quotas else ([], "Codex returned no live quota; using its last local snapshot.")
        return [], "The Codex live quota request timed out; using its last local snapshot."
    except (OSError, BrokenPipeError) as exc:
        return [], f"Could not retrieve the Codex live quota ({exc}); using its last local snapshot."
    finally:
        selector.close()
        if process is not None:
            process.kill()
            process.wait()


def nested_usage(value: Any, context: dict[str, Any] | None = None) -> Iterable[tuple[dict[str, Any], dict[str, Any]]]:
    """Find UsageMetadata without double-counting nested objects."""
    if isinstance(value, dict):
        merged = dict(context or {})
        for key in (
            "id", "uuid", "requestId", "request_id", "messageId", "message_id",
            "timestamp", "created_at", "createdAt", "time", "startTime",
            "model", "modelId", "modelID", "model_id", "model_name", "modelName",
            "session_id", "sessionId", "sessionID", "conversation_id", "conversationId",
        ):
            if key in value and not isinstance(value[key], (dict, list)):
                merged[key] = value[key]
        if isinstance(value.get("time"), dict):
            time_obj = value["time"]
            stamp_val = time_obj.get("created") or time_obj.get("completed") or time_obj.get("updated")
            if stamp_val is not None:
                merged["time"] = stamp_val
        if isinstance(value.get("model"), dict):
            model_obj = value["model"]
            model_val = model_obj.get("modelID") or model_obj.get("modelId") or model_obj.get("id") or model_obj.get("name")
            if model_val:
                merged["model"] = model_val
        if has_usage(value):
            yield value, merged
            return
        for child in value.values():
            yield from nested_usage(child, merged)
    elif isinstance(value, list):
        for child in value:
            yield from nested_usage(child, context)


def json_values(line: str) -> Iterable[Any]:
    try:
        yield json.loads(line)
        return
    except json.JSONDecodeError:
        pass
    # Some logs prefix JSON with a timestamp and log level.
    starts = [pos for pos in (line.find("{"), line.find("[")) if pos >= 0]
    if starts:
        try:
            yield json.loads(line[min(starts):])
        except json.JSONDecodeError:
            return


def candidate_agy_files(
    roots: Iterable[Path],
    allowed: set[str] | None = None,
    extra_ignore_dirs: set[str] | None = None,
) -> list[Path]:
    allowed_ext = allowed or {".json", ".jsonl", ".log", ".ndjson"}
    ignore_dirs = {
        "Cache", "Code Cache", "GPUCache", "Crashpad", "node_modules",
        ".git", "browser_recordings", "crashes", "Dictionaries",
        "DawnGraphiteCache", "DawnWebGPUCache", "blob_storage",
        "Session Storage", "Local Storage", "WebStorage", "Service Worker",
        "statsig", "ide", "todos", "shell-snapshots",
        *(extra_ignore_dirs or set()),
    }
    result: set[Path] = set()
    expanded_roots: list[Path] = []
    for root in roots:
        path = root.expanduser().resolve() if isinstance(root, Path) else Path(root).expanduser().resolve()
        if path.exists() and path not in expanded_roots:
            expanded_roots.append(path)

    filtered_roots: list[Path] = []
    for r in sorted(expanded_roots, key=lambda p: len(p.parts)):
        if not any(r.is_relative_to(parent) for parent in filtered_roots):
            filtered_roots.append(r)

    for root in filtered_roots:
        if root.is_file():
            if root.suffix.lower() in allowed_ext:
                result.add(root)
            continue
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in ignore_dirs and not d.startswith(".git")]
            for filename in files:
                path = Path(base) / filename
                if path.suffix.lower() in allowed_ext:
                    try:
                        if path.stat().st_size <= 25 * 1024 * 1024:
                            result.add(path)
                    except OSError:
                        pass
    return sorted(result)


def agy_events(roots: Iterable[Path]) -> tuple[list[Usage], int, list[str]]:
    events: list[Usage] = []
    files = candidate_agy_files(roots)
    errors: list[str] = []
    seen: set[tuple[str, str, str, int, int]] = set()
    for path in files:
        fallback = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        try:
            try:
                with path.open("rb") as handle:
                    raw_bytes = handle.read()
                raw_lower = raw_bytes.lower()
                if b"token" not in raw_lower and b"prompt" not in raw_lower and b"input" not in raw_lower:
                    continue
                content = raw_bytes.decode("utf-8", errors="replace")
            except OSError as exc:
                errors.append(f"{path}: {exc}")
                continue

            if path.suffix.lower() == ".json":
                try:
                    data = json.loads(content)
                    for raw, context in nested_usage(data):
                        metrics = metric_dict(raw)
                        if not metrics["total"]:
                            metrics["total"] = metrics["input"] + metrics["output"] + metrics["reasoning"]
                        stamp = parse_time(
                            next((context.get(k) for k in ("timestamp", "created_at", "createdAt", "time", "startTime") if context.get(k) is not None), None),
                            fallback,
                        )
                        session = str(next((context.get(k) for k in ("session_id", "sessionId", "conversation_id", "conversationId") if context.get(k)), path.stem))
                        model = str(context.get("model") or context.get("modelId") or context.get("model_name") or context.get("modelName") or "unknown")
                        msg_id = str(context.get("id") or stamp.isoformat())
                        signature = (str(path), session, msg_id, metrics["input"], metrics["total"])
                        if signature not in seen and metrics["total"]:
                            seen.add(signature)
                            events.append(Usage("agy", stamp, session, model, **metrics))
                    continue
                except json.JSONDecodeError:
                    pass

            file_session = path.stem
            for line_no, line in enumerate(content.splitlines(), 1):
                lower = line.lower()
                for value in json_values(line):
                    if isinstance(value, dict):
                        found_session = value.get("sessionId") or value.get("session_id") or value.get("conversationId") or value.get("conversation_id")
                        if found_session and isinstance(found_session, str):
                            file_session = found_session
                    if "token" not in lower and "input" not in lower and "prompt" not in lower:
                        continue
                    for raw, context in nested_usage(value):
                        metrics = metric_dict(raw)
                        if not metrics["total"]:
                            metrics["total"] = metrics["input"] + metrics["output"] + metrics["reasoning"]
                        stamp = parse_time(
                            next((context.get(k) for k in ("timestamp", "created_at", "createdAt", "time", "startTime") if context.get(k) is not None), None),
                            fallback,
                        )
                        session = str(next((context.get(k) for k in ("session_id", "sessionId", "conversation_id", "conversationId") if context.get(k)), file_session))
                        model = str(context.get("model") or context.get("modelId") or context.get("model_name") or context.get("modelName") or "unknown")
                        msg_id = str(context.get("id") or f"L{line_no}")
                        signature = (str(path), session, msg_id, metrics["input"], metrics["total"])
                        if signature not in seen and metrics["total"]:
                            seen.add(signature)
                            events.append(Usage("agy", stamp, session, model, **metrics))
        except Exception as exc:
            errors.append(f"{path}: {exc}")
    return events, len(files), errors


def _context_usage(source: str, raw: dict[str, Any], context: dict[str, Any], fallback_stamp: datetime, fallback_session: str, fallback_id: str) -> tuple[str, Usage] | None:
    metrics = metric_dict(raw)
    if not metrics["total"]:
        metrics["total"] = metrics["input"] + metrics["output"] + metrics["reasoning"]
    if not metrics["total"]:
        return None
    stamp = parse_time(
        next((context.get(k) for k in ("timestamp", "created_at", "createdAt", "time", "startTime") if context.get(k) is not None), None),
        fallback_stamp,
    )
    session = str(next((context.get(k) for k in ("session_id", "sessionId", "sessionID", "conversation_id", "conversationId") if context.get(k)), fallback_session))
    model = str(next((context.get(k) for k in ("model", "modelID", "modelId", "model_id", "model_name", "modelName") if context.get(k)), "unknown"))
    msg_id = str(next((context.get(k) for k in ("message_id", "messageId", "id", "requestId", "request_id", "uuid") if context.get(k)), fallback_id))
    return msg_id, Usage(source, stamp, session, model, **metrics)


def _merge_usage(existing: Usage, incoming: Usage) -> Usage:
    return Usage(
        source=incoming.source,
        timestamp=max(existing.timestamp, incoming.timestamp),
        session=incoming.session,
        model=incoming.model if incoming.model != "unknown" else existing.model,
        input=max(existing.input, incoming.input),
        output=max(existing.output, incoming.output),
        cached=max(existing.cached, incoming.cached),
        reasoning=max(existing.reasoning, incoming.reasoning),
        total=max(existing.total, incoming.total),
    )


def claude_events(roots: Iterable[Path]) -> tuple[list[Usage], int, list[str]]:
    """Read Claude Code session usage from JSONL and JSON transcripts."""
    files = [
        path for path in candidate_agy_files(roots, allowed={".jsonl", ".json", ".ndjson"})
        if path.name not in {".credentials.json", "settings.json", "settings.local.json", "config.json"}
    ]
    errors: list[str] = []
    by_message: dict[tuple[str, str, str], Usage] = {}
    for path in files:
        fallback = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        try:
            try:
                with path.open("rb") as handle:
                    raw_bytes = handle.read()
                raw_lower = raw_bytes.lower()
                if b"token" not in raw_lower and b"usage" not in raw_lower and b"input" not in raw_lower:
                    continue
                content = raw_bytes.decode("utf-8", errors="replace")
            except OSError as exc:
                errors.append(f"{path}: {exc}")
                continue

            if path.suffix.lower() == ".json":
                try:
                    data = json.loads(content)
                    for idx, (raw, context) in enumerate(nested_usage(data), 1):
                        parsed = _context_usage("claude", raw, context, fallback, path.stem, f"J{idx}")
                        if parsed:
                            msg_id, usage = parsed
                            key = (str(path), usage.session, msg_id)
                            by_message[key] = _merge_usage(by_message[key], usage) if key in by_message else usage
                    continue
                except json.JSONDecodeError:
                    pass

            file_session = path.stem
            for line_no, line in enumerate(content.splitlines(), 1):
                lower = line.lower()
                for value in json_values(line):
                    if isinstance(value, dict):
                        found_session = value.get("sessionId") or value.get("session_id") or value.get("sessionID") or value.get("conversationId") or value.get("conversation_id")
                        if found_session and isinstance(found_session, str):
                            file_session = found_session
                    if "token" not in lower and "usage" not in lower and "input" not in lower:
                        continue
                    for raw, context in nested_usage(value):
                        parsed = _context_usage("claude", raw, context, fallback, file_session, f"L{line_no}")
                        if parsed:
                            msg_id, usage = parsed
                            key = (str(path), usage.session, msg_id)
                            by_message[key] = _merge_usage(by_message[key], usage) if key in by_message else usage
        except Exception as exc:
            errors.append(f"{path}: {exc}")
    return list(by_message.values()), len(files), errors


def _read_opencode_db(path: Path, by_message: dict[tuple[str, str], Usage], errors: list[str]) -> None:
    fallback = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error:
            conn = sqlite3.connect(str(path))
        cursor = conn.cursor()
        tables = {
            row[0]
            for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if isinstance(row[0], str)
        }
        for table in ("message", "session_message"):
            if table not in tables:
                continue
            columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            if "data" not in columns:
                continue
            id_col = "id" if "id" in columns else "rowid"
            session_col = "session_id" if "session_id" in columns else ("sessionId" if "sessionId" in columns else "''")
            time_col = "time_created" if "time_created" in columns else ("created_at" if "created_at" in columns else "NULL")
            for row_id, row_session, row_time, raw_data in cursor.execute(
                f"SELECT {id_col}, {session_col}, {time_col}, data FROM {table}"
            ):
                if not isinstance(raw_data, str) or not raw_data:
                    continue
                try:
                    data = json.loads(raw_data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict):
                    continue
                base_context: dict[str, Any] = {}
                if row_id is not None:
                    base_context["id"] = str(row_id)
                if row_session:
                    base_context["session_id"] = str(row_session)
                if row_time is not None:
                    base_context["time"] = row_time
                for idx, (raw, context) in enumerate(nested_usage(data, base_context), 1):
                    fallback_session = str(row_session or path.stem)
                    fallback_id = str(row_id or f"{table}-{idx}")
                    parsed = _context_usage("opencode", raw, context, fallback, fallback_session, fallback_id)
                    if parsed:
                        msg_id, usage = parsed
                        key = (usage.session, msg_id)
                        by_message[key] = _merge_usage(by_message[key], usage) if key in by_message else usage
    except (sqlite3.Error, OSError) as exc:
        errors.append(f"{path}: {exc}")
    finally:
        if conn is not None:
            conn.close()


def opencode_events(roots: Iterable[Path]) -> tuple[list[Usage], int, list[str]]:
    """Read OpenCode usage from SQLite (opencode.db) and message JSON storage."""
    ignore_dirs = {"part", "parts", "project", "session", "session_diff", "todo", "snapshot", "commands", "skills", "plugins"}
    skip_names = {"opencode.json", "opencode.jsonc", "auth.json", "package.json", "package-lock.json", "bun.lockb", "config.json"}
    db_exts = {".db", ".sqlite", ".sqlite3"}
    json_exts = {".json", ".jsonl", ".ndjson"}
    candidates = [
        path for path in candidate_agy_files(roots, allowed=db_exts | json_exts, extra_ignore_dirs=ignore_dirs)
        if path.name not in skip_names
    ]
    errors: list[str] = []
    by_message: dict[tuple[str, str], Usage] = {}
    for path in candidates:
        if path.suffix.lower() in db_exts:
            _read_opencode_db(path, by_message, errors)
            continue
        fallback = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        default_session = path.parent.name if path.parent.name.startswith("ses") else path.stem
        try:
            try:
                with path.open("rb") as handle:
                    raw_bytes = handle.read()
                raw_lower = raw_bytes.lower()
                if b"token" not in raw_lower and b"usage" not in raw_lower and b"input" not in raw_lower:
                    continue
                content = raw_bytes.decode("utf-8", errors="replace")
            except OSError as exc:
                errors.append(f"{path}: {exc}")
                continue

            if path.suffix.lower() == ".json":
                try:
                    data = json.loads(content)
                    for idx, (raw, context) in enumerate(nested_usage(data), 1):
                        parsed = _context_usage("opencode", raw, context, fallback, default_session, f"{path.stem}-{idx}")
                        if parsed:
                            msg_id, usage = parsed
                            key = (usage.session, msg_id)
                            by_message[key] = _merge_usage(by_message[key], usage) if key in by_message else usage
                    continue
                except json.JSONDecodeError:
                    pass

            file_session = default_session
            for line_no, line in enumerate(content.splitlines(), 1):
                lower = line.lower()
                for value in json_values(line):
                    if isinstance(value, dict):
                        found_session = value.get("sessionID") or value.get("sessionId") or value.get("session_id") or value.get("conversationId") or value.get("conversation_id")
                        if found_session and isinstance(found_session, str):
                            file_session = found_session
                    if "token" not in lower and "usage" not in lower and "input" not in lower:
                        continue
                    for raw, context in nested_usage(value):
                        parsed = _context_usage("opencode", raw, context, fallback, file_session, f"{path.stem}-L{line_no}")
                        if parsed:
                            msg_id, usage = parsed
                            key = (usage.session, msg_id)
                            by_message[key] = _merge_usage(by_message[key], usage) if key in by_message else usage
        except Exception as exc:
            errors.append(f"{path}: {exc}")
    return list(by_message.values()), len(candidates), errors


def parse_agy_quotas(payload: dict[str, Any]) -> list[Quota]:
    quotas: list[Quota] = []
    command = payload.get("command") or {}
    for group in (command.get("data") or {}).get("groups") or []:
        for bucket in group.get("buckets") or []:
            if bucket.get("remaining_fraction") is None:
                continue
            reset = parse_time(bucket.get("reset_time")) if bucket.get("reset_time") else None
            window = bucket.get("window")
            name = "Weekly" if window == "weekly" else ("5 hours" if window == "5h" else str(bucket.get("name") or window or "Limit"))
            quotas.append(Quota("agy", str(group.get("name") or "Agy"), name,
                                max(0.0, min(1.0, float(bucket["remaining_fraction"]))), reset))
    return quotas


def agy_quotas() -> tuple[list[Quota], str | None]:
    executable = shutil.which("agy")
    if not executable:
        return [], "The agy command was not found; the current quota could not be retrieved."
    try:
        result = subprocess.run(
            [executable, "-p", "/usage", "--output-format", "json"],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"Could not retrieve the Agy quota: {exc}"
    if result.returncode:
        return [], f"Agy did not return its quota (exit code {result.returncode})."
    try:
        return parse_agy_quotas(json.loads(result.stdout)), None
    except (json.JSONDecodeError, TypeError, ValueError):
        return [], "Agy returned an unrecognized quota response."


def parse_copilot_quota(payload: dict[str, Any]) -> Quota | None:
    snapshots = payload.get("quotaSnapshots")
    if not isinstance(snapshots, dict):
        return None
    observed = datetime.now(timezone.utc)
    for key, label in (("premium_interactions", "Premium requests"), ("chat", "Chat messages")):
        bucket = snapshots.get(key)
        if not isinstance(bucket, dict) or bucket.get("isUnlimitedEntitlement"):
            continue
        total = bucket.get("entitlementRequests")
        percent = bucket.get("remainingPercentage")
        if type(total) not in (int, float) or not 0 < total < float("inf"):
            continue
        if type(percent) not in (int, float) or not 0 <= percent <= 100:
            continue
        used = bucket.get("usedRequests")
        available = max(0, total - used) if type(used) in (int, float) and 0 <= used < float("inf") else None
        if bucket.get("tokenBasedBilling") is True:
            label = "AI credits"
        reset_date = bucket.get("resetDate")
        reset = parse_time(reset_date, observed) if isinstance(reset_date, str) else observed
        # Some Copilot CLI versions put the fetch time in resetDate.
        return Quota("copilot", "GitHub Copilot", label, percent / 100,
                     reset if reset > observed + timedelta(minutes=5) else None, observed,
                     available_units=available, total_units=total)
    return None


def _copilot_executable() -> str | None:
    found = shutil.which("copilot")
    if found and "copilot-shim" not in found:
        return found
    local_bin = Path("~/.local/bin/copilot").expanduser()
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    return found


def _extract_jsonrpc_message(buffer: bytes, request_id: int = 1) -> tuple[dict[str, Any] | None, bytes]:
    while True:
        header_end = buffer.find(b"\r\n\r\n")
        if header_end < 0:
            return None, buffer
        header_block = buffer[:header_end].decode("ascii", errors="replace")
        content_length: int | None = None
        for line in header_block.splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip().lower() == "content-length":
                try:
                    content_length = int(value.strip())
                except ValueError:
                    content_length = None
                break
        if content_length is None or content_length < 0:
            buffer = buffer[header_end + 4:]
            continue
        frame_end = header_end + 4 + content_length
        if len(buffer) < frame_end:
            return None, buffer
        body = buffer[header_end + 4:frame_end]
        buffer = buffer[frame_end:]
        try:
            message = json.loads(body)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == request_id:
            return message, buffer


def copilot_quota(timeout: float = 15) -> tuple[Quota | None, str | None]:
    executable = _copilot_executable()
    if not executable:
        return None, None
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "account.getQuota", "params": {}}).encode()
    frame = f"Content-Length: {len(request)}\r\n\r\n".encode() + request
    process: subprocess.Popen[bytes] | None = None
    selector = DefaultSelector()
    response: dict[str, Any] | None = None
    try:
        process = subprocess.Popen(
            [executable, "--headless", "--no-auto-update", "--stdio"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        if process.stdin is None or process.stdout is None:
            raise OSError("copilot stdio pipes are unavailable")
        selector.register(process.stdout, EVENT_READ)
        # Keep stdin open until the response frame arrives; closing stdin immediately
        # causes Copilot CLI's Rust JSON-RPC server to begin teardown and drop slow responses.
        process.stdin.write(frame)
        process.stdin.flush()
        deadline = monotonic() + timeout
        buffer = b""
        while monotonic() < deadline:
            if not selector.select(max(0, deadline - monotonic())):
                break
            chunk = os.read(process.stdout.fileno(), 4096)
            if not chunk:
                break
            buffer += chunk
            response, buffer = _extract_jsonrpc_message(buffer, request_id=1)
            if response is not None:
                break
        if response is None:
            if process.poll() not in (None, 0):
                return None, "GitHub Copilot CLI could not retrieve the quota."
            return None, "GitHub Copilot returned an unrecognized quota response."
    except OSError:
        return None, "Could not retrieve the GitHub Copilot quota."
    finally:
        selector.close()
        if process is not None:
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            process.kill()
            process.wait()
    if response.get("error"):
        return None, "GitHub Copilot could not retrieve the quota. Check that Copilot CLI is signed in."
    payload = response.get("result")
    quota = parse_copilot_quota(payload) if isinstance(payload, dict) else None
    return (quota, None) if quota else (None, "GitHub Copilot did not report a personal quota.")


def collect_quotas(codex_path: Path, live: bool) -> tuple[list[Quota], list[str]]:
    quotas = codex_quotas(codex_path)
    if not live:
        return quotas, []
    live_codex, codex_warning = codex_live_quotas()
    live_agy, agy_warning = agy_quotas()
    copilot, copilot_warning = copilot_quota()
    quotas = [*(live_codex or quotas), *live_agy]
    if copilot:
        quotas.append(copilot)
    return quotas, [warning for warning in (codex_warning, agy_warning, copilot_warning) if warning]


def totals(events: Iterable[Usage]) -> dict[str, int]:
    result = {key: 0 for key in METRICS}
    for event in events:
        for key in METRICS:
            result[key] += getattr(event, key)
    return result


def local_day(stamp: datetime) -> date:
    return stamp.astimezone().date()


def compact(value: float) -> str:
    for divisor, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if abs(value) >= divisor:
            digits = 0 if abs(value) >= divisor * 100 else 1
            return f"{value / divisor:.{digits}f}{suffix}"
    return f"{value:,.0f}"


class Theme:
    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.reset = "\033[0m" if enabled else ""
        self.bold = "\033[1m" if enabled else ""
        self.dim = "\033[2m" if enabled else ""
        self.codex = "\033[38;5;81m" if enabled else ""
        self.agy = "\033[38;5;213m" if enabled else ""
        self.claude = "\033[38;5;209m" if enabled else ""
        self.opencode = "\033[38;5;141m" if enabled else ""
        self.green = "\033[38;5;121m" if enabled else ""
        self.amber = "\033[38;5;221m" if enabled else ""
        self.muted = "\033[38;5;245m" if enabled else ""

    def paint(self, text: str, color: str) -> str:
        return f"{color}{text}{self.reset}" if self.enabled else text

    def source_color(self, source: str) -> str:
        return {
            "codex": self.codex,
            "agy": self.agy,
            "claude": self.claude,
            "opencode": self.opencode,
        }.get(source, self.agy)


def visible_len(value: str) -> int:
    return len(ANSI.sub("", value))


def pad(value: str, width: int) -> str:
    return value + " " * max(0, width - visible_len(value))


def bar(value: int, maximum: int, width: int = 20, char: str = "━") -> str:
    size = 0 if maximum <= 0 or value <= 0 else max(1, round(width * value / maximum))
    return char * min(width, size) + "·" * max(0, width - size)


def spark(values: list[int]) -> str:
    chars = "▁▂▃▄▅▆▇█"
    maximum = max(values, default=0)
    return "".join(chars[0 if maximum == 0 else round((len(chars) - 1) * value / maximum)] for value in values)


def usage_payload(events: list[Usage], quotas: list[Quota], days: int, scanned: dict[str, int], warnings: list[str]) -> dict[str, Any]:
    today = datetime.now().astimezone().date()
    start = today - timedelta(days=days - 1)
    previous_start = start - timedelta(days=days)
    selected = [event for event in events if start <= local_day(event.timestamp) <= today]
    previous = [event for event in events if previous_start <= local_day(event.timestamp) < start]
    selected_totals = totals(selected)
    previous_total = totals(previous)["total"]
    daily: dict[date, int] = defaultdict(int)
    sources: Counter[str] = Counter()
    models: Counter[tuple[str, str]] = Counter()
    for event in selected:
        daily[local_day(event.timestamp)] += event.total
        sources[event.source] += event.total
        models[(event.source, event.model)] += event.total
    return {
        "generated_at": datetime.now().astimezone().isoformat(),
        "period": {"start": start.isoformat(), "end": today.isoformat(), "days": days},
        "sources": {
            "codex_files": scanned.get("codex", 0),
            "agy_files": scanned.get("agy", 0),
            "claude_files": scanned.get("claude", 0),
            "opencode_files": scanned.get("opencode", 0),
        },
        "totals": selected_totals,
        "change_percent": None if not previous_total else (selected_totals["total"] - previous_total) * 100 / previous_total,
        "sessions": len({(event.source, event.session) for event in selected}),
        "active_days": len({local_day(event.timestamp) for event in selected}),
        "daily": [{"date": (start + timedelta(days=index)).isoformat(), "total": daily[start + timedelta(days=index)]} for index in range(days)],
        "by_source": dict(sources),
        "models": [{"source": source, "model": model, "total": value} for (source, model), value in models.most_common(6)],
        "quotas": [
            {
                **asdict(quota),
                "reset_time": quota.reset_time.isoformat() if quota.reset_time else None,
                "observed_at": quota.observed_at.isoformat() if quota.observed_at else None,
            }
            for quota in quotas
        ],
        "events": [{**asdict(event), "timestamp": event.timestamp.isoformat()} for event in selected],
        "warnings": warnings,
    }


def render(events: list[Usage], all_events: list[Usage], quotas: list[Quota], days: int, scanned: dict[str, int], theme: Theme) -> str:
    today = datetime.now().astimezone().date()
    start = today - timedelta(days=days - 1)
    previous_start = start - timedelta(days=days)
    current = [e for e in events if start <= local_day(e.timestamp) <= today]
    previous = [e for e in all_events if previous_start <= local_day(e.timestamp) < start]
    current_total = totals(current)
    previous_total = totals(previous)["total"]
    change = None if not previous_total else (current_total["total"] - previous_total) * 100 / previous_total
    sessions = len({(e.source, e.session) for e in current})
    active_days = len({local_day(e.timestamp) for e in current})
    daily: dict[date, int] = defaultdict(int)
    by_source: Counter[str] = Counter()
    by_model: Counter[tuple[str, str]] = Counter()
    for event in current:
        daily[local_day(event.timestamp)] += event.total
        by_source[event.source] += event.total
        by_model[(event.source, event.model)] += event.total
    dates = [start + timedelta(days=i) for i in range(days)]
    series = [daily[d] for d in dates]
    peak = max(daily, key=daily.get) if any(daily.values()) else None
    width = max(72, min(108, shutil.get_terminal_size((96, 24)).columns))
    line = "─" * width
    title = theme.paint("TOKEN PULSE", theme.bold + theme.codex)
    period = f"{start.strftime('%b %d')} — {today.strftime('%b %d, %Y')}  ·  last {days} {'day' if days == 1 else 'days'}"
    out = ["", f"  {title}  {theme.paint('local AI usage', theme.muted)}", f"  {theme.paint(period, theme.dim)}", line]
    delta = "no previous period" if change is None else f"{change:+.1f}% vs. previous period"
    out += [
        f"  {theme.paint(compact(current_total['total']), theme.bold)} total tokens    {theme.paint(delta, theme.green if (change or 0) <= 0 else theme.amber)}",
        f"  {compact(current_total['input'])} input  ·  {compact(current_total['output'])} output  ·  {compact(current_total['cached'])} cached  ·  {compact(current_total['reasoning'])} reasoning",
        f"  {sessions} sessions  ·  {active_days} active days  ·  {compact(current_total['total'] / max(1, active_days))} tokens/active day",
        "",
        f"  {theme.paint('DAILY TREND', theme.bold)}",
        f"  {theme.paint(spark(series), theme.codex)}",
    ]
    if peak:
        out.append(f"  Peak: {peak.strftime('%m/%d')} with {compact(daily[peak])} tokens")
    out += ["", f"  {theme.paint('BY TOOL', theme.bold)}"]
    max_source = max(by_source.values(), default=0)
    for source in SOURCES:
        color = theme.source_color(source)
        value = by_source[source]
        percentage = 0 if not current_total["total"] else value * 100 / current_total["total"]
        out.append(f"  {theme.paint(source.upper().ljust(8), color)} {theme.paint(bar(value, max_source), color)}  {compact(value):>7}  {percentage:5.1f}%")
    out += ["", f"  {theme.paint('QUOTA USAGE', theme.bold)}"]
    if quotas:
        quota_colors = {"codex": theme.codex, "agy": theme.agy, "claude": theme.claude, "opencode": theme.opencode, "copilot": theme.green}
        for quota in quotas:
            color = quota_colors.get(quota.source, theme.agy)
            reset = ""
            if quota.reset_time:
                reset = f"  resets {quota.reset_time.astimezone().strftime('%m/%d %H:%M')}"
            label = f"{quota.group} · {quota.name}"[:43]
            observed = ""
            if quota.observed_at:
                observed = f"  updated {quota.observed_at.astimezone().strftime('%m/%d %H:%M')}"
            used = 1 - quota.remaining
            balance = f"{quota.remaining:.1%} available"
            if quota.available_units is not None and quota.total_units is not None:
                available = f"{quota.available_units:,.2f}".rstrip("0").rstrip(".")
                total = f"{quota.total_units:,.2f}".rstrip("0").rstrip(".")
                balance += f" ({available} / {total})"
            out.append(f"  {pad(theme.paint(label, color), 45)} {bar(round(used * 100), 100, 14, '█')}  {used:5.1%} used · {balance}{reset}{observed}")
    else:
        out.append(f"  {theme.paint('No quota information available.', theme.muted)}")
    out += ["", f"  {theme.paint('MODELS', theme.bold)}"]
    top_models = by_model.most_common(6)
    if top_models:
        max_model = top_models[0][1]
        for (source, model), value in top_models:
            color = theme.source_color(source)
            label = f"{source} · {model}"[:34]
            out.append(f"  {pad(theme.paint(label, color), 36)} {bar(value, max_model, 14)}  {compact(value):>7}")
    else:
        out.append(f"  {theme.paint('No usage in this period.', theme.muted)}")
    cache_rate = current_total["cached"] * 100 / current_total["input"] if current_total["input"] else 0
    out += ["", f"  {theme.paint('EFFICIENCY', theme.bold)}", f"  Cache-to-input ratio  {bar(round(cache_rate), 100, 24, '█')}  {cache_rate:.1f}%"]
    if not by_source["agy"]:
        out += ["", f"  {theme.paint('AGY', theme.agy)}  {theme.paint('No readable historical counters are exposed by this installation.', theme.muted)}",
                f"       {theme.paint(str(scanned.get('agy', 0)) + ' JSON/log files scanned; use --agy-path to add an export.', theme.muted)}"]
    sources_line = (
        f"Sources: {scanned.get('codex', 0)} Codex sessions · "
        f"{scanned.get('agy', 0)} Agy files · "
        f"{scanned.get('claude', 0)} Claude files · "
        f"{scanned.get('opencode', 0)} OpenCode files · local history"
    )
    out += [line, f"  {theme.paint(sources_line, theme.dim)}", ""]
    return "\n".join(out)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local Codex, Agy, Claude, and OpenCode token dashboard")
    parser.add_argument("--days", type=int, default=30, help="visible period (default: 30)")
    parser.add_argument("--all", action="store_true", help="show all available history")
    parser.add_argument("--json", action="store_true", help="output normalized events as JSON")
    parser.add_argument("--no-color", action="store_true", help="disable ANSI colors")
    parser.add_argument("--codex-path", type=Path, default=Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser() / "sessions", help="alternative Codex sessions directory")
    parser.add_argument("--agy-path", type=Path, action="append", default=[], help="additional Agy JSON/JSONL/log path")
    parser.add_argument("--claude-path", type=Path, action="append", default=[], help="additional Claude JSON/JSONL path")
    parser.add_argument("--opencode-path", type=Path, action="append", default=[], help="additional OpenCode database or JSON path")
    parser.add_argument("--no-live-quota", action="store_true", help="use stored quota snapshots instead of retrieving current quotas")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.days < 1:
        print("--days must be greater than zero", file=sys.stderr)
        return 2
    codex, codex_files, codex_errors = codex_events(args.codex_path)
    agy, agy_files, agy_errors = agy_events([*DEFAULT_AGY_PATHS, *args.agy_path])
    claude, claude_files, claude_errors = claude_events([*DEFAULT_CLAUDE_PATHS, *args.claude_path])
    opencode, opencode_files, opencode_errors = opencode_events([*DEFAULT_OPENCODE_PATHS, *args.opencode_path])
    quotas, quota_warnings = collect_quotas(args.codex_path, not args.no_live_quota)
    events = sorted([*codex, *agy, *claude, *opencode], key=lambda event: event.timestamp)
    scanned = {"codex": codex_files, "agy": agy_files, "claude": claude_files, "opencode": opencode_files}
    file_errors = [*codex_errors, *agy_errors, *claude_errors, *opencode_errors]
    if args.all and events:
        first = min(local_day(e.timestamp) for e in events)
        args.days = max(1, (datetime.now().astimezone().date() - first).days + 1)
    if args.json:
        payload = usage_payload(events, quotas, args.days, scanned, [*file_errors, *quota_warnings])
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    color = not args.no_color and (sys.stdout.isatty() or os.environ.get("FORCE_COLOR") == "1") and os.environ.get("NO_COLOR") is None
    print(render(events, events, quotas, args.days, scanned, Theme(color)))
    if file_errors:
        print(f"Warning: could not read {len(file_errors)} files.", file=sys.stderr)
    for warning in quota_warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
