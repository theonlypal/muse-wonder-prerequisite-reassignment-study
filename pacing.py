"""Admission timing for one Meta Standard team and model."""

import hashlib
import math
import re
import time
from collections import deque
from email.utils import parsedate_to_datetime
from queue import Empty

MINUTE = 60.0
START_INTERVAL = 3.0
MAX_IN_FLIGHT = 8
PUBLISHED_RPM = 3000
PUBLISHED_TPM = 4_000_000
TOKEN_RESERVATION = 8192 + 4096


def header_count(headers, name):
    value = headers.get(name, "")
    return int(value) if re.fullmatch(r"[0-9]{1,16}", value) else None


def http_timestamp(value):
    try:
        return parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def wait_seconds(headers, name, wall_time):
    """Read Retry-After or a reset duration/date. Resolve dates against the server clock."""
    value = headers.get(name, "").strip()
    if not value:
        return None
    reference = http_timestamp(headers.get("date", "")) or wall_time
    if re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]+)?", value):
        number = float(value)
        if name != "retry-after" and number >= 1_000_000_000:
            return max(0.0, number - reference)
        return number
    if name != "retry-after" and re.fullmatch(r"(?:\d+(?:\.\d+)?(?:ms|s|m|h))+", value):
        scales = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}
        return sum(
            float(n) * scales[u]
            for n, u in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", value)
        )
    stamp = http_timestamp(value)
    return None if stamp is None else max(0.0, stamp - reference)


class MinuteQuota:
    def __init__(self, name, limit, reservation):
        self.name = name
        self.limit = limit
        self.reservation = reservation
        self.events = deque()
        self.used = 0
        self.remaining = None
        self.reset_at = 0.0

    def expire(self, now):
        while self.events and self.events[0][0] <= now:
            self.used -= self.events.popleft()[1]
        if now >= self.reset_at:
            self.remaining = None

    def record(self, now, units):
        self.events.append((now + MINUTE, units))
        self.used += units

    def debit(self):
        if self.remaining is not None:
            self.remaining -= self.reservation

    def read_limit(self, headers):
        advertised = header_count(headers, "x-ratelimit-limit-" + self.name)
        if advertised is not None:
            self.limit = min(self.limit, advertised)

    def observe(self, headers, now, wall_time, pending):
        self.expire(now)
        self.read_limit(headers)
        remaining = header_count(headers, "x-ratelimit-remaining-" + self.name)
        if remaining is None:
            return
        # Overlapping responses can arrive out of order. Count outstanding admissions
        # against a new reading and keep the tightest live bound.
        credit = max(0, remaining - pending * self.reservation)
        if self.remaining is None or credit <= self.remaining:
            reset = wait_seconds(headers, "x-ratelimit-reset-" + self.name, wall_time)
            expiry = now + (reset if reset and reset > 0 else MINUTE)
            if self.remaining is not None and self.remaining < self.reservation:
                expiry = max(expiry, self.reset_at)
            self.reset_at = expiry
            self.remaining = credit

    def delay(self, now, pending_units):
        self.expire(now)
        delay = 0.0
        if self.used + pending_units + self.reservation > self.limit:
            # A completion may settle fewer tokens before this first debit expires.
            delay = self.events[0][0] - now if self.events else math.inf
        if self.remaining is not None and self.remaining < self.reservation:
            delay = max(delay, self.reset_at - now)
        return delay

    def interval(self, now, expected_units):
        spacing = MINUTE * expected_units / self.limit
        if self.remaining is not None and self.remaining >= self.reservation:
            spacing = max(
                spacing, (self.reset_at - now) * expected_units / self.remaining
            )
        return spacing


class Admission:
    def __init__(self):
        self.requests = MinuteQuota("requests", PUBLISHED_RPM, 1)
        self.tokens = MinuteQuota("tokens", PUBLISHED_TPM, TOKEN_RESERVATION)
        self.window = MAX_IN_FLIGHT
        self.spacing = START_INTERVAL
        self.last_start = None
        self.hold_until = 0.0
        self.rejections = 0

    def can_fit_one_request(self):
        return self.requests.limit >= 1 and self.tokens.limit >= TOKEN_RESERVATION

    def delay(self, now, pending):
        if pending >= self.window:
            return math.inf
        delay = max(
            0.0,
            self.hold_until - now,
            self.requests.delay(now, 0),
            self.tokens.delay(now, pending * TOKEN_RESERVATION),
        )
        if self.last_start is not None:
            spacing = max(
                self.spacing,
                self.requests.interval(now, 1),
                self.tokens.interval(now, TOKEN_RESERVATION),
            )
            delay = max(delay, self.last_start + spacing - now)
        return delay

    def admitted(self, now):
        self.last_start = now
        self.requests.record(now, 1)
        self.requests.debit()
        self.tokens.debit()

    def received(self, now, ended, headers, tokens, pending, rejected_label=None):
        self.requests.observe(headers, now, ended, pending)
        self.tokens.observe(headers, now, ended, pending)
        if tokens is not None:
            self.tokens.record(now, tokens)
        wait = wait_seconds(headers, "retry-after", ended) or 0.0
        if rejected_label:
            self.rejections += 1
            backoff = min(900, 60 * 2 ** min(4, self.rejections - 1))
            jitter = (
                1 + hashlib.sha256(rejected_label.encode("ascii")).digest()[0]
            ) / 1000
            wait = max(wait, backoff) + jitter
            reductions = min(3, self.rejections - 1)
            self.spacing = START_INTERVAL * 2**reductions
            self.window = MAX_IN_FLIGHT // 2**reductions
        self.hold_until = max(self.hold_until, now + wait)


class SystemClock:
    monotonic = staticmethod(time.monotonic)
    wall_time = staticmethod(time.time)

    @staticmethod
    def wait(finished, delay):
        try:
            return finished.get(
                timeout=None if math.isinf(delay) else min(delay, MINUTE)
            )
        except Empty:
            return None
