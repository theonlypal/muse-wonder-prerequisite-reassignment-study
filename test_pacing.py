"""Deterministic tests for model traffic admission; no provider calls."""

import math
import unittest
from pacing import Admission, MinuteQuota, TOKEN_RESERVATION, wait_seconds


class AdmissionTests(unittest.TestCase):
    def test_twenty_per_minute_eight_in_flight_and_no_acceleration(self):
        pace = Admission()
        pace.admitted(10)
        self.assertEqual(pace.delay(10, 1), 3)
        for t in range(10, 110):
            pace.received(t, t, {}, 80, 0)
        self.assertEqual((pace.window, pace.spacing), (8, 3))
        self.assertTrue(math.isinf(pace.delay(110, 8)))
        self.assertEqual(pace.delay(110, 0), 0)
        pace.admitted(110)
        self.assertEqual(pace.delay(111, 1), 2)

    def test_minute_request_limit_and_token_liability(self):
        pace = Admission()
        pace.received(
            0,
            0,
            {"x-ratelimit-limit-requests": "3", "x-ratelimit-limit-tokens": "20000"},
            100,
            0,
        )
        self.assertTrue(pace.can_fit_one_request())
        pace.admitted(0)
        self.assertAlmostEqual(pace.delay(0, 0), 36.864)
        self.assertEqual(pace.delay(20, 1), 40)
        self.assertEqual(pace.delay(36.864, 0), 0)
        # Requests can independently be the tighter constraint.
        second = Admission()
        second.received(0, 0, {"x-ratelimit-limit-requests": "3"}, 100, 0)
        for t in (0, 20, 40):
            self.assertEqual(second.delay(t, 0), 0)
            second.admitted(t)
        self.assertEqual(second.delay(59, 0), 1)
        self.assertEqual(second.delay(60, 0), 0)

    def test_token_window_after_settlement_and_expiry(self):
        quota = MinuteQuota("tokens", 2 * TOKEN_RESERVATION, TOKEN_RESERVATION)
        quota.record(2, 100)
        self.assertEqual(quota.delay(2, TOKEN_RESERVATION), 60)
        self.assertEqual(quota.delay(2, 0), 0)
        self.assertEqual(quota.delay(62, TOKEN_RESERVATION), 0)

    def test_token_and_request_counters_pace_independently(self):
        for name, low in (("requests", "0"), ("tokens", str(TOKEN_RESERVATION - 1))):
            with self.subTest(name=name):
                pace = Admission()
                pace.admitted(0)
                pace.received(
                    1,
                    1,
                    {
                        "x-ratelimit-remaining-" + name: low,
                        "x-ratelimit-reset-" + name: "9s",
                    },
                    100,
                    0,
                )
                pace.received(
                    2, 2, {"x-ratelimit-remaining-" + name: "3000000"}, 100, 0
                )
                self.assertEqual(pace.delay(2, 0), 8)
                self.assertEqual(pace.delay(10, 0), 0)

    def test_a_token_reset_wakes_the_scheduler_immediately(self):
        pace = Admission()
        pace.admitted(0)
        pace.received(
            1,
            1,
            {"x-ratelimit-remaining-tokens": "1", "x-ratelimit-reset-tokens": "2s"},
            2000,
            0,
        )
        self.assertEqual(pace.delay(1, 0), 2)
        self.assertEqual(pace.delay(3, 0), 0)

    def test_header_credit_holds_back_outstanding_calls(self):
        pace = Admission()
        pace.admitted(0)
        pace.received(
            5,
            5,
            {"x-ratelimit-remaining-tokens": str(2 * TOKEN_RESERVATION - 1)},
            70,
            1,
        )
        self.assertGreaterEqual(pace.delay(5, 1), 60)
        self.assertEqual(pace.tokens.remaining, TOKEN_RESERVATION - 1)

    def test_overlapping_receipts_cannot_shorten_an_exhausted_window(self):
        q = MinuteQuota("requests", 100, 1)
        q.observe(
            {
                "x-ratelimit-remaining-requests": "0",
                "x-ratelimit-reset-requests": "30s",
            },
            5,
            5,
            0,
        )
        q.observe(
            {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "1s"},
            6,
            6,
            0,
        )
        self.assertEqual(q.delay(7, 0), 28)
        self.assertEqual(q.delay(35, 0), 0)

    def test_repeated_rejections_only_reduce_rate_and_concurrency(self):
        p = Admission()
        for n, (window, spacing, backoff) in enumerate(
            [
                (8, 3, 60),
                (4, 6, 120),
                (2, 12, 240),
                (1, 24, 480),
                (1, 24, 900),
                (1, 24, 900),
            ],
            1,
        ):
            p.received(2000 * n, 2000 * n, {}, None, 0, f"neon-0001-a{n:04d}")
            self.assertEqual((p.window, p.spacing), (window, spacing))
            self.assertGreater(p.delay(2000 * n, 0), backoff)
            self.assertLess(p.delay(2000 * n, 0), backoff + 1)
            p.received(2000 * n + 1000, 2000 * n + 1000, {}, 123, 0)
            self.assertEqual((p.window, p.spacing), (window, spacing))

    def test_retry_after_dates_reset_formats_and_default_window(self):
        date = "Sat, 28 Nov 2026 21:00:00 GMT"
        later = "Sat, 28 Nov 2026 21:01:15 GMT"
        self.assertEqual(
            wait_seconds({"date": date, "retry-after": later}, "retry-after", 0), 75
        )
        self.assertEqual(wait_seconds({"retry-after": "125"}, "retry-after", 0), 125)
        self.assertEqual(
            wait_seconds(
                {"x-ratelimit-reset-tokens": "1m2.5s"}, "x-ratelimit-reset-tokens", 0
            ),
            62.5,
        )
        self.assertEqual(
            wait_seconds(
                {"x-ratelimit-reset-requests": "2000000000"},
                "x-ratelimit-reset-requests",
                1999999900,
            ),
            100,
        )
        self.assertIsNone(wait_seconds({"retry-after": "unknown"}, "retry-after", 0))
        pace = Admission()
        pace.received(0, 0, {"x-ratelimit-remaining-requests": "0"}, 40, 0)
        self.assertEqual(pace.delay(1, 0), 59)
        pace.received(2, 2, {"date": date, "retry-after": later}, 40, 0)
        self.assertEqual(pace.delay(2, 0), 75)
        self.assertEqual(pace.delay(77, 0), 0)
