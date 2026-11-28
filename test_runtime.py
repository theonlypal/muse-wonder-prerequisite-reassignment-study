"""Offline accounting, recovery boundaries and transport tests."""

import http.client
import threading
import time
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from archive import ConnectionPool, read, request_network, save
from offline_fixtures import RecordedFixture, VirtualTransportClock, chat
from provider import PATH, RESERVE, TARGET, execute, rejected
from run import seal
from study import canonical, requests, sha
from verify_results import audit


class ConnectionCases(unittest.TestCase):
    @staticmethod
    def response(data=b"result", close=False):
        response = Mock(status=200, will_close=close)
        response.getheaders.return_value = [("X-Request-ID", "receipt-id")]
        response.read.return_value = data
        return response

    def test_1200_scheduled_posts_reuse_one_healthy_connection(self):
        with (
            patch("archive.http.client.HTTPSConnection") as factory,
            patch("archive.select.select", return_value=([], [], [])),
            closing(ConnectionPool()) as pool,
        ):
            conn = factory.return_value
            conn.getresponse.return_value = self.response(b"\x00\xff")
            for body in requests().values():
                result = request_network(
                    "POST", PATH, body, "application/json", "fixture", pool=pool
                )
                self.assertEqual(
                    result, (200, b"\x00\xff", {"x-request-id": "receipt-id"}, None)
                )
            bodies = [call.kwargs["body"] for call in conn.request.call_args_list]
            self.assertEqual(bodies, list(requests().values()))
        factory.assert_called_once()
        conn.close.assert_called_once()

    def test_provider_limits_are_recorded_with_only_allowlisted_headers(self):
        headers = {
            "retry-after": "60",
            "x-ratelimit-limit-requests": "3000",
            "x-ratelimit-remaining-requests": "0",
            "x-ratelimit-reset-requests": "60s",
            "x-ratelimit-limit-tokens": "4000000",
            "x-ratelimit-remaining-tokens": "4000000",
            "x-ratelimit-reset-tokens": "60s",
        }
        response = self.response(b'{"error":"rate_limit"}', close=True)
        response.status = 429
        response.getheaders.return_value = [
            (k.upper(), v) for k, v in headers.items()
        ] + [("Set-Cookie", "fixture"), ("Authorization", "fixture")]
        with patch("archive.http.client.HTTPSConnection") as factory:
            factory.return_value.getresponse.return_value = response
            status, body, captured, error = request_network(
                "POST", PATH, b"{}", "application/json", "fixture"
            )
        self.assertEqual(
            (status, body, captured, error),
            (429, b'{"error":"rate_limit"}', headers, None),
        )

    def test_truncated_response_on_reused_connection_is_archived_without_replay(self):
        first, second = Mock(), Mock()
        truncated = self.response()
        truncated.read.side_effect = http.client.IncompleteRead(b"partial")
        first.getresponse.side_effect = [self.response(), truncated]
        second.getresponse.return_value = self.response(close=True)
        with (
            patch("archive.http.client.HTTPSConnection", side_effect=[first, second]),
            patch("archive.select.select", return_value=([], [], [])),
            closing(ConnectionPool()) as pool,
        ):
            for body, expected in (
                (b"1", b"result"),
                (b"2", b"partial"),
                (b"3", b"result"),
            ):
                _, raw, _, problem = request_network(
                    "POST", PATH, body, "application/json", "fixture", pool=pool
                )
                self.assertEqual(raw, expected)
                self.assertEqual(problem, "IncompleteRead" if body == b"2" else None)
        self.assertEqual(
            [c.kwargs["body"] for c in first.request.call_args_list], [b"1", b"2"]
        )
        self.assertEqual(
            [c.kwargs["body"] for c in second.request.call_args_list], [b"3"]
        )
        first.close.assert_called_once()
        second.close.assert_called_once()

    def test_peer_closed_idle_connection_is_replaced_before_the_next_post(self):
        first, second = Mock(), Mock()
        first.getresponse.return_value = self.response()
        second.getresponse.return_value = self.response(close=True)
        with (
            patch("archive.http.client.HTTPSConnection", side_effect=[first, second]),
            patch("archive.select.select", return_value=([first.sock], [], [])),
            closing(ConnectionPool()) as pool,
        ):
            for body in (b"first", b"second"):
                request_network(
                    "POST", PATH, body, "application/json", "fixture", pool=pool
                )
        self.assertEqual(first.request.call_count, 1)
        self.assertEqual(second.request.call_count, 1)
        first.close.assert_called_once()
        second.close.assert_called_once()


class MetaCases(RecordedFixture):
    def setUp(self):
        super().setUp()
        self.clock = VirtualTransportClock()
        self.enter(patch("provider.TransportPool", self.clock.pool))
        self.enter(patch("archive.now", self.clock.utc))

    def simulate(self, net, limit=None):
        self.arc = self.archive(net)
        bodies = requests()
        if limit:
            bodies = dict(list(bodies.items())[:limit])
        with patch("provider.requests", return_value=bodies):
            return execute(self.arc, self.run, clock=self.clock)

    def test_explicit_rejection_is_recoverable_only_before_execution(self):
        base = {"error": {"code": "rate_limit_exceeded", "type": "rate_limit_error"}}
        rec = {"status": 429, "transport_error": None}
        from independent_binding import decision

        for body in (
            base,
            {"error": {"message": "Too many requests"}},
            {"error": {"type": "rate_limit_error"}},
        ):
            self.assertTrue(rejected(rec, body))
            self.assertEqual(decision(429, None, body), ("REJECTED_429", 0))
        for body in [
            dict(base, choices=[]),
            dict(base, usage={}),
            dict(base, id="completion"),
            {"error": {"code": "rate_limit_exceeded", "usage": {}}},
            {"error": {"type": "rate_limit_error", "choices": []}},
            {"error": {"code": "insufficient_quota"}},
            {"error": {"code": "rate_limit_exceeded", "message": "payment required"}},
            {},
            None,
            {"error": {"code": "other"}},
        ]:
            self.assertFalse(rejected(rec, body))
            self.assertNotEqual(decision(429, None, body)[0], "REJECTED_429")
        self.assertFalse(rejected(dict(rec, transport_error="IncompleteRead"), base))
        for status in (200, 400, 401, 403, 503):
            self.assertFalse(rejected(dict(rec, status=status), base))

    def test_terminal_errors_are_never_replayed(self):
        calls = []

        def network(*args):
            calls.append(1)
            return 429, b'{"error":{"code":"insufficient_quota"}}', {}, None

        reason = self.simulate(network)
        self.assertEqual(reason, "BILLING")
        self.assertEqual(execute(self.arc, self.run, clock=self.clock), reason)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            set(seal(self.folder, reason)["verdicts"].values()), {"INCONCLUSIVE"}
        )
        self.assertEqual(
            read(self.folder / "analysis.json")["dispatch"][
                "settled_plus_outstanding_ticks"
            ],
            RESERVE,
        )

    def test_success_with_unknown_usage_has_one_retained_observation(self):
        obj = chat("")
        del obj["usage"]
        reason = self.simulate(lambda *args: (200, canonical(obj), {}, None))
        self.assertEqual(reason, "UNKNOWN_USAGE")
        self.assertEqual(seal(self.folder, reason)["verified_evaluable"], 1)
        self.assertEqual(len(self.clock.starts), 1)
        self.assertEqual(
            read(self.folder / "observations.json")["neon-0001"]["class"], "V0"
        )

    def test_incomplete_response_and_malformed_429_are_not_replayed(self):
        reason = self.simulate(
            lambda *args: (429, b'{"err', {"retry-after": "1"}, "IncompleteRead")
        )
        self.assertEqual(reason, "AMBIGUOUS_DISPATCH")
        self.assertEqual(execute(self.arc, self.run, clock=self.clock), reason)
        self.assertEqual(seal(self.folder, reason)["verified_rejected_429_attempts"], 0)
        self.assertEqual(len(self.clock.starts), 1)

    def test_registered_budget_cannot_change_on_resume(self):
        arc = self.archive(lambda *args: self.fail("dispatched after a budget change"))
        self.run["budget_ticks"] += 1
        save(self.folder / "run.json", self.run)
        with self.assertRaisesRegex(ValueError, "spending target"):
            execute(arc, self.run, clock=self.clock)

    def test_interrupted_intent_is_not_replayed(self):
        arc = self.archive(lambda *args: self.fail("replayed ambiguous call"))
        key, body = next(iter(requests().items()))
        arc.begin(key + "-a0001", "POST", PATH, body)
        self.assertEqual(execute(arc, self.run, clock=self.clock), "AMBIGUOUS_DISPATCH")
        self.assertEqual(
            seal(self.folder, "AMBIGUOUS_DISPATCH")["verified_received"], 0
        )

    def test_receipt_survives_exit_before_applied_marker(self):
        arc = self.archive(lambda *args: (402, b'{"error":"billing"}', {}, None))
        key, body = next(iter(requests().items()))
        d = arc.begin(key + "-a0001", "POST", PATH, body)
        arc.send(d)
        self.assertFalse((d / "processed.json").exists())
        self.assertEqual(execute(arc, self.run, clock=self.clock), "BILLING")
        self.assertTrue((d / "processed.json").exists())
        self.assertEqual(seal(self.folder, "BILLING")["verified_exchanges"], 1)

    def test_zero_capacity_and_corrupt_request(self):
        reason = self.simulate(
            lambda *args: (
                200,
                canonical(chat()),
                {"x-ratelimit-limit-tokens": "8192"},
                None,
            )
        )
        self.assertEqual(reason, "RATE_LIMIT_CAPACITY")
        self.assertEqual(seal(self.folder, reason)["verified_exchanges"], 1)
        d = self.arc.exchanges / "neon-0001-a0001"
        data = requests()["neon-0002"]
        (d / "request.bin").write_bytes(data)
        intent = read(d / "intent.json")
        save(d / "intent.json", dict(intent, request_sha256=sha(data)))
        with self.assertRaisesRegex(ValueError, "request/attempt binding"):
            audit(self.folder, False)

    def test_budget_stops_before_an_unfunded_attempt(self):
        expensive = chat()
        expensive["usage"] = {
            "prompt_tokens": 4096,
            "completion_tokens": 8192,
            "total_tokens": 12288,
        }
        n = 0

        def network(*args):
            nonlocal n
            n += 1
            expensive["id"] = str(n)
            return 200, canonical(expensive), {}, None

        self.clock.latency = lambda name: 31
        reason = self.simulate(network)
        self.assertEqual(reason, "BUDGET_STOP")
        self.assertEqual(n, TARGET // RESERVE)
        self.assertEqual(
            set(seal(self.folder, reason)["verdicts"].values()), {"INCONCLUSIVE"}
        )
        self.assertEqual(
            read(self.folder / "analysis.json")["dispatch"][
                "settled_plus_outstanding_ticks"
            ],
            n * RESERVE,
        )

    def test_retries_honor_long_server_delay_and_cannot_be_forged(self):
        from datetime import datetime, timedelta

        replies = iter(
            [
                (429, b'{"error":{"code":"rate_limit"}}', {"retry-after": "210"}, None),
                (402, b'{"error":"billing"}', {}, None),
            ]
        )
        reason = self.simulate(lambda *args: next(replies))
        self.assertEqual(reason, "BILLING")
        self.assertEqual(seal(self.folder, reason)["verified_exchanges"], 2)
        x = self.arc.exchanges
        first = x / "neon-0001-a0001" / "processed.json"
        second = x / "neon-0001-a0002" / "intent.json"
        start = datetime.fromisoformat(read(first)["utc"])
        self.assertGreaterEqual(
            datetime.fromisoformat(read(second)["started"]) - start,
            timedelta(seconds=210),
        )
        save(
            second,
            dict(read(second), started=(start + timedelta(seconds=120)).isoformat()),
        )
        with self.assertRaisesRegex(ValueError, "cooldown"):
            audit(self.folder, False)

    def test_new_slots_wait_for_all_outstanding_rejections(self):
        rejected_names = {"neon-0002-a0001", "neon-0003-a0001"}
        self.clock.latency = lambda name: 10 if name in rejected_names else 8
        arc = self.archive(lambda *args: self.fail("unexpected call"))
        wire = arc.send

        def send(d):
            if d.name in rejected_names:
                arc.network = lambda *args: (
                    429,
                    b'{"error":{"code":"rate_limit_exceeded"}}',
                    {},
                    None,
                )
            else:
                arc.network = lambda *args: (
                    200,
                    canonical(chat(identifier=d.name)),
                    {},
                    None,
                )
            return wire(d)

        arc.send = send
        planned = dict(list(requests().items())[:12])
        with patch("provider.requests", return_value=planned):
            self.assertEqual(execute(arc, self.run, clock=self.clock), "COMPLETE")
        starts = list(self.clock.starts)
        self.assertLess(
            starts.index("neon-0002-a0002"), starts.index("neon-0003-a0002")
        )
        first_retry = starts.index("neon-0002-a0002")
        self.assertEqual(
            starts[first_retry : first_retry + 2],
            ["neon-0002-a0002", "neon-0003-a0002"],
        )
        self.assertEqual(len(starts), 14)

    def test_duplicate_completions_invalidate_both_slots(self):
        replies = iter(
            [(200, canonical(chat(None)), {}, None)] * 2 + [(402, b"{}", {}, None)]
        )
        reason = self.simulate(lambda *args: next(replies))
        self.assertEqual(reason, "BILLING")
        self.assertEqual(seal(self.folder, reason)["verified_evaluable"], 0)
        obs = read(self.folder / "observations.json")
        self.assertEqual(
            [obs[k]["class"] for k in ("neon-0001", "neon-0002")],
            ["DUPLICATE_RESPONSE_ID"] * 2,
        )

    def test_recovery_completes_all_slots_across_a_process_exit(self):
        from offline_recovery import proof

        result = proof()
        self.assertEqual(
            (
                result["verified_slots"],
                result["http_attempts"],
                result["rejected_429"],
                result["process_restarts"],
            ),
            (1200, 1202, 2, 1),
        )


class ThreadedAdmission(RecordedFixture):
    def test_real_workers_overlap_at_spaced_starts(self):
        slots = dict(list(requests().items())[:3])
        names = {raw: slot for slot, raw in slots.items()}
        starts = {}
        third = threading.Event()

        def network(method, path, body, mime, key):
            slot = names[body]
            starts[slot] = time.monotonic()
            if slot == "neon-0002":
                self.assertTrue(third.wait(10))
            elif slot == "neon-0003":
                third.set()
            return 200, canonical(chat(identifier=slot)), {}, None

        with patch("provider.requests", return_value=slots):
            self.assertEqual(execute(self.archive(network), self.run), "COMPLETE")
        self.assertEqual(list(starts), list(slots))
        self.assertGreaterEqual(starts["neon-0003"] - starts["neon-0002"], 2.98)
