"""Independent replay of HTTP admission, rejected attempts, observations and spending."""

import hashlib
import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from independent_decode import cost, failure
from study import STUDY, require


def decision(status, problem, obj):
    reservation = 1_802_240_000
    if problem:
        return "AMBIGUOUS_DISPATCH", reservation
    if (
        status == 429
        and isinstance(obj, dict)
        and set(obj) in ({"error"}, {"error", "request_id"})
    ):
        err = obj["error"]
        if isinstance(err, dict) and failure(status, err) == "RATE_LIMIT":
            evidence = {"usage", "choices", "finish_reason", "output", "completion"}
            explicit = (
                err.get("type") == "rate_limit_error"
                or err.get("code")
                in (
                    "too_many_requests",
                    "rate_limit",
                    "rate_limited",
                    "rate_limit_exceeded",
                )
                or re.search(
                    r"too many requests|rate[ -]limit",
                    str(err.get("message", "")),
                    re.I,
                )
            )
            if explicit and evidence.isdisjoint(err):
                return "REJECTED_429", 0
    if (
        not status
        or not 200 <= status < 300
        or isinstance(obj, dict)
        and "error" in obj
    ):
        return failure(status, obj), reservation
    usage = obj.get("usage") if isinstance(obj, dict) else None
    value = cost(usage)[0]
    if value is None:
        return "UNKNOWN_USAGE", reservation
    if usage["prompt_tokens"] > 4096:
        return "INPUT_ALLOWANCE_EXCEEDED", value
    if value > reservation:
        return "METER_OUTSIDE_REGISTERED_BOUND", value
    return None, value


def timestamp(value):
    t = datetime.fromisoformat(value)
    require(t.utcoffset() is not None, "naive journal timestamp")
    return t.timestamp()


def retry_after(headers, ended):
    value = headers.get("retry-after", "").strip()
    if re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]+)?", value):
        return float(value)
    try:
        target = parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError, OSError, OverflowError):
        return 0
    try:
        reference = parsedate_to_datetime(headers.get("date", "")).timestamp()
    except (TypeError, ValueError, OSError, OverflowError):
        reference = ended
    return max(0, target - reference)


def recover(run, ledger, folder):
    planned = (STUDY / "requests.jsonl").read_bytes().splitlines()
    require(
        run["spend_policy"] == "metered" and run["budget_ticks"] == 400_000_000_000,
        "registered spending target",
    )
    events = []
    for label, e in ledger.items():
        match = re.fullmatch(r"neon-(\d{4})-a(\d{4,})", label, re.ASCII)
        require(match is not None, "attempt ID")
        slot, attempt = map(int, match.groups())
        require(
            1 <= slot <= 1200
            and attempt >= 1
            and label == f"neon-{slot:04d}-a{attempt:04d}"
            and e["body"] == planned[slot - 1],
            "frozen request/attempt binding",
        )
        req = e["intent"]
        require(
            (req["method"], req["path"], req["mime"])
            == ("POST", "/v1/chat/completions", "application/json"),
            "generation route",
        )
        start = timestamp(req["started"])
        events.append((start, 1, slot, attempt, label))
        if e["receipt"]:
            end = timestamp(e["receipt"]["ended"])
            require(e["processed"] is not None, "raw receipt has not been applied")
            processed = timestamp(e["processed"])
            require(start <= end <= processed, "exchange timestamp order")
            events.append(
                (processed, 2 if processed == start else 0, slot, attempt, label)
            )

    counts, items = {}, {}
    pending, retry, stops = set(), set(), set()
    issues = []
    last = None
    hold = spent = peak = peak_active = responses = rejects = 0
    reservation = 1_802_240_000
    for t, phase, slot, attempt, label in sorted(events):
        e = ledger[label]
        if phase == 1:
            reductions = min(3, max(0, rejects - 1))
            require(
                not stops and t + 0.000002 >= hold, "admission during stop or cooldown"
            )
            require(
                last is None or t + 0.000002 >= last + 3 * 2**reductions,
                "start spacing",
            )
            require(len(pending) < 8 // 2**reductions, "concurrency limit")
            require(
                spent + (len(pending) + 1) * reservation <= run["budget_ticks"],
                "unfunded admission",
            )
            if retry:
                require(
                    not pending and slot == min(retry),
                    "retry must drain and precede new slots",
                )
            else:
                require(slot == len(counts) + 1, "new slot out of order or repeated")
                require(len(counts) != 1 or not pending, "first slot must run alone")
            require(
                attempt == counts.get(slot, 0) + 1 and slot not in pending,
                "attempt sequence",
            )
            counts[slot] = attempt
            pending.add(slot)
            last = timestamp(e["posted"]) if e["posted"] is not None else t
            peak_active = max(peak_active, len(pending))
        else:
            require(slot in pending, "unmatched receipt")
            pending.remove(slot)
            rec = e["receipt"]
            status, problem, obj = rec["status"], rec["transport_error"], e["obj"]
            responses += int(status is not None)
            reason, charge = decision(status, problem, obj)
            spent += charge
            if charge > reservation:
                issues.append("provider meter exceeds the registered reservation")
            wait = retry_after(rec["headers"], timestamp(rec["ended"]))
            if reason == "REJECTED_429":
                retry.add(slot)
                rejects += 1
                wait = max(wait, (60, 120, 240, 480, 900)[min(rejects - 1, 4)])
                wait += (
                    int(hashlib.sha256(label.encode("ascii")).hexdigest()[:2], 16) + 1
                ) / 1000
            else:
                retry.discard(slot)
                if reason:
                    stops.add(reason)
                items[f"neon-{slot:04d}"] = (
                    status,
                    obj,
                    "TRANSPORT_ERROR" if problem else None,
                    None,
                )
            hold = max(hold, t + wait)
        peak = max(peak, spent + len(pending) * reservation)
    for slot in pending:
        stops.add("AMBIGUOUS_DISPATCH")
        items[f"neon-{slot:04d}"] = (None, None, "NO_RECEIPT", None)
    if peak > run["budget_ticks"]:
        issues.append("budget exceeded")
    dispatch = dict(
        generation_slot_intents=len(counts),
        http_attempts=len(ledger),
        rejected_429_attempts=rejects,
        recorded_http_responses=responses,
        peak_in_flight=peak_active,
        peak_reserved_or_spent_ticks=peak,
        settled_plus_outstanding_ticks=spent + len(pending) * reservation,
    )
    return items, issues, dispatch, stops
