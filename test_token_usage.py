import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from token_usage import Quota, Theme, Usage, agy_events, bar, codex_events, codex_quotas, metric_dict, parse_agy_quotas, parse_codex_live_quotas, parse_copilot_quota, render, totals, usage_payload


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
            self.assertEqual(quotas[0].observed_at, datetime(2026, 8, 11, 10, tzinfo=timezone.utc))

    def test_codex_live_quota_response(self):
        quotas = parse_codex_live_quotas({"rateLimits": {"primary": {
            "usedPercent": 8, "windowDurationMins": 10080, "resetsAt": 1787217378,
        }}})
        self.assertEqual(len(quotas), 1)
        self.assertEqual(quotas[0].remaining, 0.92)
        self.assertEqual(quotas[0].name, "Weekly")

    def test_agy_remaining_quota(self):
        payload = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [{
            "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 0.84, "reset_time": "2026-08-12T22:23:59Z"
        }]}]}}}
        quotas = parse_agy_quotas(payload)
        self.assertEqual(len(quotas), 1)
        self.assertEqual(quotas[0].remaining, 0.84)
        self.assertEqual(quotas[0].source, "agy")
        self.assertEqual(quotas[0].name, "Weekly")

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


if __name__ == "__main__":
    unittest.main()
