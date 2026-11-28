"""Ordered Meta Chat Completions, durable attempts, fixed pacing and metered spending."""

import math
from concurrent.futures import ThreadPoolExecutor
from queue import Empty, SimpleQueue
from threading import Event

import archive as journal
from classify import error_kind, meter
from pacing import Admission, MAX_IN_FLIGHT, SystemClock
from study import requests, require
from trail import attempt_name, seconds, split_attempt, timeline, trace

KEY_ENV = "MODEL_API_KEY"
PATH = "/v1/chat/completions"
TARGET = 400_000_000_000
RESERVE = 4096 * 40000 + 8192 * 200000


def rejected(receipt, body):
    if not receipt or receipt["status"] != 429 or receipt["transport_error"]:
        return False
    if not isinstance(body, dict) or set(body) - {"error", "request_id"}:
        return False
    error = body.get("error")
    if not isinstance(error, dict) or error_kind(429, error) != "RATE_LIMIT":
        return False
    if any(
        name in error
        for name in ("choices", "usage", "completion", "finish_reason", "output")
    ):
        return False
    code = error.get("code")
    if code in (
        "rate_limit_exceeded",
        "rate_limited",
        "rate_limit",
        "too_many_requests",
    ):
        return True
    message = str(error.get("message", "")).lower()
    return error.get("type") == "rate_limit_error" or any(
        phrase in message
        for phrase in ("too many requests", "rate limit", "rate-limit")
    )


def settlement(receipt, body):
    if not receipt or receipt["transport_error"]:
        return RESERVE, "AMBIGUOUS_DISPATCH", None
    if rejected(receipt, body):
        return 0, "REJECTED_429", None
    if not journal.success(receipt) or isinstance(body, dict) and "error" in body:
        return RESERVE, error_kind(receipt["status"], body), None
    usage = body.get("usage") if isinstance(body, dict) else None
    charge = meter(usage)
    if charge is None:
        return RESERVE, "UNKNOWN_USAGE", None
    reason = None
    if usage["prompt_tokens"] > 4096:
        reason = "INPUT_ALLOWANCE_EXCEEDED"
    elif charge > RESERVE:
        reason = "METER_OUTSIDE_REGISTERED_BOUND"
    return charge, reason, usage["total_tokens"]


class TransportPool(ThreadPoolExecutor):
    """Wait for the socket write, while other workers continue reading responses."""

    def submit_request(self, send, directory):
        posted = Event()

        def work():
            try:
                return send(directory, acknowledge=posted.set)
            finally:
                posted.set()  # Also release the scheduler on a pre-write failure.

        future = self.submit(work)
        posted.wait()
        return future


class Dispatch:
    def __init__(self, ordered):
        self.bodies = ordered
        self.slots = list(ordered)
        self.counts = {}
        self.pending = set()
        self.retry = set()
        self.pace = Admission()
        self.spent = 0
        self.stop = None

    def next_slot(self):
        if self.retry:
            return min(self.retry) if not self.pending else None
        if len(self.counts) == 1 and self.pending:
            return None  # First slot establishes one complete exchange.
        if len(self.counts) < len(self.slots):
            return self.slots[len(self.counts)]
        return None

    def funded(self):
        return self.spent + (len(self.pending) + 1) * RESERVE <= TARGET

    def start(self, label, when):
        key, n = split_attempt(label)
        require(
            key == self.next_slot() and n == self.counts.get(key, 0) + 1,
            "unexpected slot or attempt " + label,
        )
        require(
            not self.stop and self.funded(),
            "admission after operational or spending stop",
        )
        self.counts[key] = n
        self.pending.add(label)
        self.pace.admitted(when)

    def receive(self, label, receipt, body, when):
        self.pending.remove(label)
        charge, reason, tokens = settlement(receipt, body)
        self.spent += charge
        key, _ = split_attempt(label)
        if reason == "REJECTED_429":
            self.retry.add(key)
        else:
            self.retry.discard(key)
            self.stop = self.stop or reason
        if receipt:
            self.pace.received(
                when,
                seconds(receipt["ended"]),
                receipt["headers"],
                tokens,
                len(self.pending),
                label if reason == "REJECTED_429" else None,
            )


def record_receipt(archive, state, label, receipt, body, when):
    journal.save(archive.exchanges / label / "processed.json", {"utc": journal.now()})
    state.receive(label, receipt, body, when())


def execute(archive, run, *, clock=None):
    clock = SystemClock() if clock is None else clock
    epoch = clock.wall_time()
    origin = clock.monotonic()

    def now():
        return epoch + (clock.monotonic() - origin)

    disk_run, ledger = trace(archive.folder)
    require(run == disk_run, "run identity changed")
    state = Dispatch(requests())
    for when, phase, label in timeline(ledger):
        entry = ledger[label]
        if phase == 1:
            key, _ = split_attempt(label)
            intent = entry["intent"]
            require(
                entry["body"] == state.bodies.get(key)
                and (intent["method"], intent["path"], intent["mime"])
                == ("POST", PATH, "application/json"),
                "archived request changed",
            )
            state.start(label, when)
        else:
            state.receive(label, entry["receipt"], entry["obj"], when)

    # A worker can finish just before the process exits. Apply its durable receipt
    # before considering new work. An intent without a receipt is never sent again.
    for label in sorted(state.pending):
        entry = ledger[label]
        if entry["receipt"] is None:
            state.stop = "AMBIGUOUS_DISPATCH"
        else:
            record_receipt(archive, state, label, entry["receipt"], entry["obj"], now)
    if state.stop:
        return state.stop
    if ledger:
        posted = [
            seconds(entry["posted"]) for entry in ledger.values() if entry["posted"]
        ]
        if posted:
            state.pace.last_start = max(state.pace.last_start, max(posted))

    finished = SimpleQueue()
    active = {}
    ready = None
    with TransportPool(max_workers=MAX_IN_FLIGHT) as pool:
        while True:
            if ready is None:
                try:
                    ready = finished.get_nowait()
                except Empty:
                    pass
            if ready is not None:
                label = active.pop(ready)
                receipt, raw = ready.result()
                record_receipt(
                    archive, state, label, receipt, journal.as_object(raw), now
                )
                ready = None
                continue

            slot = state.next_slot()
            if not active:
                if state.stop:
                    return state.stop
                if slot is None:
                    return "COMPLETE"
                if not state.pace.can_fit_one_request():
                    return "RATE_LIMIT_CAPACITY"
                if not state.funded():
                    return "BUDGET_STOP"

            delay = math.inf
            if (
                slot is not None
                and not state.stop
                and state.funded()
                and state.pace.can_fit_one_request()
            ):
                delay = state.pace.delay(now(), len(active))
            if delay > 0:
                ready = clock.wait(finished, delay)
                continue

            label = attempt_name(slot, state.counts.get(slot, 0) + 1)
            directory = archive.begin(label, "POST", PATH, state.bodies[slot])
            state.start(label, now())
            future = pool.submit_request(archive.send, directory)
            state.pace.last_start = now()
            active[future] = label
            future.add_done_callback(finished.put)
