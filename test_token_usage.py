import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from token_usage import (
    Quota,
    Theme,
    Usage,
    _extract_jsonrpc_message,
    agy_events,
    bar,
    claude_events,
    codex_events,
    codex_quotas,
    format_countdown,
    format_cycle,
    format_reset_when,
    metric_dict,
    opencode_events,
    parse_agy_quotas,
    parse_codex_live_quotas,
    parse_copilot_quota,
    render,
    totals,
    usage_payload,
)


class UsageTest(unittest.TestCase):
    def test_codex_uses_cumulative_deltas(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            rows = [
                {"type": "session_meta", "payload": {"id": "s1"}},
                {"type": "turn_context", "payload": {"model": "gpt-test"}},
                {"timestamp": "2026-08-01T10:00:00Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}}}},
                {"timestamp": "2026-08-01T10:01:00Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 250, "output_tokens": 30, "total_tokens": 280}}}},
            ]
            path.write_text("\n".join(json.dumps(row) for row in rows))
            events, count, errors = codex_events(Path(tmp))
            self.assertEqual(count, 1)
            self.assertFalse(errors)
            self.assertEqual(totals(events)["total"], 280)
            self.assertEqual(events[-1].model, "gpt-test")

    def test_agy_camel_case_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agy.jsonl"
            path.write_text(json.dumps({"timestamp": "2026-08-01T10:00:00Z", "model": "gemini-test", "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 5, "totalTokenCount": 45}}))
            events, count, errors = agy_events([Path(tmp)])
            self.assertEqual((count, errors), (1, []))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].total, 45)
            self.assertEqual(events[0].model, "gemini-test")

    def test_agy_multiline_json_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session-1.json"
            data = {
                "sessionId": "ses-agy-1",
                "startTime": "2026-08-01T12:00:00Z",
                "messages": [
                    {
                        "id": "msg-1",
                        "timestamp": "2026-08-01T12:01:00Z",
                        "model": "gemini-3-flash-preview",
                        "tokens": {
                            "input": 500,
                            "output": 100,
                            "cached": 200,
                            "thoughts": 50,
                            "total": 650
                        }
                    }
                ]
            }
            path.write_text(json.dumps(data, indent=2))
            events, count, errors = agy_events([Path(tmp)])
            self.assertEqual((count, errors), (1, []))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].session, "ses-agy-1")
            self.assertEqual(events[0].model, "gemini-3-flash-preview")
            self.assertEqual(events[0].input, 500)
            self.assertEqual(events[0].output, 100)
            self.assertEqual(events[0].cached, 200)
            self.assertEqual(events[0].reasoning, 50)
            self.assertEqual(events[0].total, 650)

    def test_agy_jsonl_streaming_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session-stream.jsonl"
            lines = [
                {"sessionId": "stream-ses-1"},
                {"id": "msg-stream-1", "timestamp": "2026-08-01T13:00:00Z", "model": "gemini-3-pro-preview", "tokens": {"input": 1000, "output": 50, "cached": 400, "thoughts": 10, "total": 1060}},
                {"id": "msg-stream-1", "timestamp": "2026-08-01T13:00:00Z", "model": "gemini-3-pro-preview", "tokens": {"input": 1000, "output": 50, "cached": 400, "thoughts": 10, "total": 1060}, "toolCalls": [{"name": "read"}]},
            ]
            path.write_text("\n".join(json.dumps(line) for line in lines))
            events, count, errors = agy_events([Path(tmp)])
            self.assertEqual((count, errors), (1, []))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].session, "stream-ses-1")
            self.assertEqual(events[0].total, 1060)

    def test_metric_aliases(self):
        value = metric_dict({"inputTokens": 12, "outputTokens": 3, "totalTokens": 15})
        self.assertEqual(value["total"], 15)
        value2 = metric_dict({"input": 10, "output": 5, "cached": 2, "thoughts": 3, "total": 18})
        self.assertEqual(value2["input"], 10)
        self.assertEqual(value2["output"], 5)
        self.assertEqual(value2["cached"], 2)
        self.assertEqual(value2["reasoning"], 3)
        self.assertEqual(value2["total"], 18)

    def test_codex_remaining_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            path.write_text(json.dumps({"timestamp": "2026-08-11T10:00:00Z", "payload": {"type": "token_count", "rate_limits": {
                "primary": {"used_percent": 25, "window_minutes": 10080, "resets_at": 1786550400}
            }}}))
            quotas = codex_quotas(Path(tmp))
            self.assertEqual(len(quotas), 1)
            self.assertEqual(quotas[0].remaining, 0.75)
            self.assertEqual(quotas[0].name, "Weekly")
            self.assertEqual(quotas[0].window_minutes, 10080)
            self.assertEqual(quotas[0].observed_at, datetime(2026, 8, 11, 10, tzinfo=timezone.utc))

    def test_codex_live_quota_response(self):
        quotas = parse_codex_live_quotas({"rateLimits": {"primary": {
            "usedPercent": 8, "windowDurationMins": 10080, "resetsAt": 1787217378,
        }}})
        self.assertEqual(len(quotas), 1)
        self.assertEqual(quotas[0].remaining, 0.92)
        self.assertEqual(quotas[0].name, "Weekly")
        self.assertEqual(quotas[0].window_minutes, 10080)

    def test_agy_remaining_quota(self):
        payload = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [{
            "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 0.84, "reset_time": "2026-08-12T22:23:59Z"
        }]}]}}}
        quotas = parse_agy_quotas(payload)
        self.assertEqual(len(quotas), 1)
        self.assertEqual(quotas[0].remaining, 0.84)
        self.assertEqual(quotas[0].source, "agy")
        self.assertEqual(quotas[0].name, "Weekly")
        self.assertEqual(quotas[0].window_minutes, 10080)

    def test_zero_bar_is_empty(self):
        self.assertEqual(bar(0, 100, 5), "·····")

    def test_copilot_credit_balance_ignores_fetch_timestamp(self):
        quota = parse_copilot_quota({"quotaSnapshots": {"premium_interactions": {
            "tokenBasedBilling": True, "entitlementRequests": 1000, "usedRequests": 175.25,
            "remainingPercentage": 82.475, "resetDate": datetime.now(timezone.utc).isoformat(),
        }}})
        self.assertIsNotNone(quota)
        self.assertEqual(quota.name, "AI credits")
        self.assertEqual(quota.available_units, 824.75)
        self.assertIsNone(quota.reset_time)
        scanned = {"codex": 0, "agy": 0}
        self.assertIn("82.5% available (824.75 / 1,000)",
                      render([], [], [quota], 1, scanned, Theme(False)))
        self.assertEqual(usage_payload([], [quota], 1, scanned, [])["quotas"][0]["available_units"], 824.75)

    def test_copilot_legacy_chat_quota_falls_back_from_unlimited_premium(self):
        reset = datetime.now(timezone.utc) + timedelta(days=3)
        quota = parse_copilot_quota({"quotaSnapshots": {
            "premium_interactions": {"isUnlimitedEntitlement": True, "entitlementRequests": -1},
            "chat": {"entitlementRequests": 50, "usedRequests": 50,
                     "remainingPercentage": 0, "resetDate": reset.isoformat()},
        }})
        self.assertIsNotNone(quota)
        self.assertEqual(quota.name, "Chat messages")
        self.assertEqual(quota.available_units, 0)
        self.assertEqual(quota.reset_time, reset)

    def test_extract_jsonrpc_message_skips_notifications_and_waits_for_full_frame(self):
        notif = json.dumps({"jsonrpc": "2.0", "method": "window/logMessage", "params": {"message": "ready"}}).encode()
        reply = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"quotaSnapshots": {}}}).encode()
        stream = (
            f"Content-Length: {len(notif)}\r\n\r\n".encode() + notif
            + f"Content-Length: {len(reply)}\r\nContent-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n".encode()
            + reply
        )
        partial_msg, remaining = _extract_jsonrpc_message(stream[:-10], request_id=1)
        self.assertIsNone(partial_msg)
        self.assertTrue(remaining.startswith(b"Content-Length:"))
        full_msg, rest = _extract_jsonrpc_message(stream, request_id=1)
        self.assertEqual(rest, b"")
        self.assertEqual(full_msg, {"jsonrpc": "2.0", "id": 1, "result": {"quotaSnapshots": {}}})

    def test_usage_payload_builds_dashboard_aggregates(self):
        now = datetime.now().astimezone()
        events = [
            Usage("codex", now, "s1", "gpt-test", input=80, output=20, cached=40, total=100),
            Usage("agy", now - timedelta(days=1), "s2", "gemini-test", input=40, output=10, total=50),
        ]
        payload = usage_payload(events, [], 7, {"codex": 1, "agy": 1}, [])
        self.assertEqual(payload["totals"]["total"], 150)
        self.assertEqual(payload["sessions"], 2)
        self.assertEqual(payload["by_source"], {"codex": 100, "agy": 50})
        self.assertEqual(len(payload["daily"]), 7)
        self.assertEqual(payload["models"][0]["model"], "gpt-test")

    def test_usage_payload_serializes_quota_observation(self):
        observed = datetime(2026, 8, 11, 10, tzinfo=timezone.utc)
        payload = usage_payload([], [Quota("codex", "Codex", "Weekly", 0.94, observed_at=observed)], 1,
                                {"codex": 1, "agy": 0}, [])
        self.assertEqual(payload["quotas"][0]["observed_at"], "2026-08-11T10:00:00+00:00")

    def test_render_uses_consumed_quota_as_primary_percentage(self):
        output = render([], [], [Quota("codex", "Codex", "Weekly", 0.90)], 1,
                        {"codex": 0, "agy": 0}, Theme(False))
        self.assertIn("10.0% used · 90.0% available", output)

    def test_cycle_countdown_and_reset_when_formatting(self):
        self.assertIsNone(format_cycle(None))
        self.assertIsNone(format_cycle(0))
        self.assertEqual(format_cycle(45), "45m")
        self.assertEqual(format_cycle(300), "5h")
        self.assertEqual(format_cycle(10080), "7d")
        self.assertEqual(format_countdown(timedelta(days=5, hours=20, minutes=10)), "in 5d 20h")
        self.assertEqual(format_countdown(timedelta(hours=3, minutes=25)), "in 3h 25m")
        self.assertEqual(format_countdown(timedelta(seconds=0)), "expired")
        self.assertEqual(format_countdown(timedelta(minutes=-5)), "expired")

        now = datetime(2026, 12, 4, 13, 0).astimezone()
        self.assertEqual(format_reset_when(now + timedelta(hours=3), now), f"Today {(now + timedelta(hours=3)).strftime('%H:%M')}")
        tomorrow = now + timedelta(days=1)
        self.assertEqual(format_reset_when(tomorrow, now), f"Tomorrow {tomorrow.strftime('%H:%M')}")
        future = now + timedelta(days=6)
        self.assertEqual(format_reset_when(future, now), future.strftime("%a %b %d %H:%M"))

    def test_render_renewal_calendar_with_and_without_color(self):
        now = datetime(2026, 12, 4, 13, 0).astimezone()
        quotas = [
            Quota("codex", "Codex", "5 hours", 0.74, reset_time=now + timedelta(hours=3, minutes=25),
                  observed_at=now - timedelta(minutes=30), window_minutes=300),
            Quota("codex", "Codex", "Weekly", 0.78, reset_time=now + timedelta(days=5, hours=20),
                  observed_at=now - timedelta(minutes=30), window_minutes=10080),
            Quota("copilot", "GitHub Copilot", "AI credits", 0.50, reset_time=now + timedelta(days=25),
                  available_units=150, total_units=300),
            Quota("agy", "Agy", "Weekly", 0.10, reset_time=now - timedelta(hours=2), window_minutes=10080),
        ]
        scanned = {"codex": 1, "agy": 1, "claude": 0, "opencode": 0}
        plain = render([], [], quotas, 7, scanned, Theme(False), now=now)
        self.assertNotIn("\033[", plain)
        self.assertIn("RENEWAL CALENDAR", plain)
        self.assertIn("[04]", plain)
        self.assertIn("10*", plain)
        self.assertIn("●", plain)
        self.assertIn("◈", plain)
        self.assertIn("╰", plain)
        self.assertIn("→", plain)
        self.assertIn("in 3h 25m", plain)
        self.assertIn("in 5d 20h", plain)
        self.assertIn("expired", plain)
        self.assertIn("Updated 30m ago", plain)

        colored = render([], [], quotas, 7, scanned, Theme(True), now=now)
        self.assertIn("\033[", colored)
        cal_part = colored.split("RENEWAL CALENDAR", 1)[1]
        self.assertIn("\033[", cal_part)

    def test_claude_jsonl_usage_and_streaming_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "projects" / "my-repo"
            project_dir.mkdir(parents=True)
            path = project_dir / "session-claude.jsonl"
            lines = [
                {
                    "uuid": "u1",
                    "sessionId": "claude-ses-1",
                    "timestamp": "2026-08-01T14:00:00Z",
                    "type": "assistant",
                    "message": {
                        "id": "msg_01",
                        "model": "claude-sonnet-4-6",
                        "role": "assistant",
                        "usage": {
                            "input_tokens": 100,
                            "cache_creation_input_tokens": 200,
                            "cache_read_input_tokens": 700,
                            "output_tokens": 1,
                        },
                    },
                },
                {
                    "uuid": "u2",
                    "sessionId": "claude-ses-1",
                    "timestamp": "2026-08-01T14:00:02Z",
                    "type": "assistant",
                    "message": {
                        "id": "msg_01",
                        "model": "claude-sonnet-4-6",
                        "role": "assistant",
                        "usage": {
                            "input_tokens": 100,
                            "cache_creation_input_tokens": 200,
                            "cache_read_input_tokens": 700,
                            "output_tokens": 150,
                        },
                    },
                },
            ]
            path.write_text("\n".join(json.dumps(line) for line in lines))
            events, count, errors = claude_events([Path(tmp)])
            self.assertEqual((count, errors), (1, []))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].source, "claude")
            self.assertEqual(events[0].session, "claude-ses-1")
            self.assertEqual(events[0].model, "claude-sonnet-4-6")
            self.assertEqual(events[0].input, 1000)
            self.assertEqual(events[0].cached, 700)
            self.assertEqual(events[0].output, 150)
            self.assertEqual(events[0].total, 1150)

    def test_opencode_sqlite_and_json_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "opencode.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, time_created INTEGER NOT NULL, data TEXT NOT NULL)"
            )
            msg_1 = {
                "role": "assistant",
                "providerID": "anthropic",
                "modelID": "claude-sonnet-4-20250514",
                "tokens": {
                    "input": 600,
                    "output": 100,
                    "reasoning": 50,
                    "cache": {"read": 1400, "write": 0},
                    "total": 2150,
                },
                "time": {"created": 1754056800000, "completed": 1754056803000},
            }
            conn.execute(
                "INSERT INTO message (id, session_id, time_created, data) VALUES (?, ?, ?, ?)",
                ("msg_oc_1", "ses_oc_1", 1754056800000, json.dumps(msg_1)),
            )
            conn.commit()
            conn.close()

            msg_dir = root / "storage" / "message" / "ses_oc_2"
            msg_dir.mkdir(parents=True)
            msg_2 = {
                "id": "msg_oc_2",
                "sessionID": "ses_oc_2",
                "role": "assistant",
                "model": {"providerID": "openai", "modelID": "gpt-5"},
                "tokens": {
                    "input": 300,
                    "output": 80,
                    "reasoning": 20,
                    "cache": {"read": 500, "write": 100},
                },
                "time": {"created": 1754060400000},
            }
            (msg_dir / "msg_oc_2.json").write_text(json.dumps(msg_2))
            # Duplicate of msg_oc_1 in flat storage should be deduplicated
            (msg_dir / "msg_oc_1.json").write_text(json.dumps({"id": "msg_oc_1", "sessionID": "ses_oc_1", **msg_1}))

            events, count, errors = opencode_events([root])
            self.assertEqual((count, errors), (3, []))
            self.assertEqual(len(events), 2)
            by_session = {event.session: event for event in events}
            self.assertEqual(by_session["ses_oc_1"].model, "claude-sonnet-4-20250514")
            self.assertEqual(by_session["ses_oc_1"].input, 2000)
            self.assertEqual(by_session["ses_oc_1"].cached, 1400)
            self.assertEqual(by_session["ses_oc_1"].output, 100)
            self.assertEqual(by_session["ses_oc_1"].reasoning, 50)
            self.assertEqual(by_session["ses_oc_1"].total, 2150)
            self.assertEqual(by_session["ses_oc_2"].model, "gpt-5")
            self.assertEqual(by_session["ses_oc_2"].input, 900)
            self.assertEqual(by_session["ses_oc_2"].cached, 500)
            self.assertEqual(by_session["ses_oc_2"].output, 80)
            self.assertEqual(by_session["ses_oc_2"].reasoning, 20)
            self.assertEqual(by_session["ses_oc_2"].total, 1000)


if __name__ == "__main__":
    unittest.main()
