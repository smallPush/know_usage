import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from token_usage import agy_events, bar, codex_events, codex_quotas, metric_dict, parse_agy_quotas, totals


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

    def test_metric_aliases(self):
        value = metric_dict({"inputTokens": 12, "outputTokens": 3, "totalTokens": 15})
        self.assertEqual(value["total"], 15)

    def test_codex_remaining_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            path.write_text(json.dumps({"timestamp": "2026-08-11T10:00:00Z", "payload": {"type": "token_count", "rate_limits": {
                "primary": {"used_percent": 25, "window_minutes": 10080, "resets_at": 1786550400}
            }}}))
            quotas = codex_quotas(Path(tmp))
            self.assertEqual(len(quotas), 1)
            self.assertEqual(quotas[0].remaining, 0.75)
            self.assertEqual(quotas[0].name, "Semanal")

    def test_agy_remaining_quota(self):
        payload = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [{
            "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 0.84, "reset_time": "2026-08-12T22:23:59Z"
        }]}]}}}
        quotas = parse_agy_quotas(payload)
        self.assertEqual(len(quotas), 1)
        self.assertEqual(quotas[0].remaining, 0.84)
        self.assertEqual(quotas[0].source, "agy")
        self.assertEqual(quotas[0].name, "Semanal")

    def test_zero_bar_is_empty(self):
        self.assertEqual(bar(0, 100, 5), "·····")


if __name__ == "__main__":
    unittest.main()
