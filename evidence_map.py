"""Bind each observation to its last exchange and account for every HTTP attempt."""

from provider import Dispatch, PATH, RESERVE, rejected, settlement
from study import requests, require
from trail import direct, split_attempt, timeline


def collect(run, ledger, folder=None):
    state = Dispatch(requests())
    items = {}
    issues = []
    peak = in_flight = 0
    for when, phase, label in timeline(ledger):
        entry = ledger[label]
        key, _ = split_attempt(label)
        if phase == 1:
            intent = entry["intent"]
            require(
                entry["body"] == state.bodies.get(key)
                and (intent["method"], intent["path"], intent["mime"])
                == ("POST", PATH, "application/json"),
                "wrong request for " + label,
            )
            state.start(label, when)
            in_flight = max(in_flight, len(state.pending))
        else:
            rec, obj = entry["receipt"], entry["obj"]
            state.receive(label, rec, obj, when)
            if not rejected(rec, obj):
                items[key] = direct(entry)
                if settlement(rec, obj)[0] > RESERVE:
                    issues.append("provider meter exceeds the registered reservation")
        exposure = state.spent + len(state.pending) * RESERVE
        peak = max(peak, exposure)
    for label in state.pending:
        require(ledger[label]["receipt"] is None, "unprocessed receipt")
        items[split_attempt(label)[0]] = direct(ledger[label])
    if peak > run["budget_ticks"]:
        issues.append("budget exceeded")
    return (
        items,
        issues,
        dict(
            generation_slot_intents=len(state.counts),
            http_attempts=len(ledger),
            rejected_429_attempts=state.pace.rejections,
            recorded_http_responses=sum(
                bool(e["receipt"] and e["receipt"]["status"]) for e in ledger.values()
            ),
            peak_in_flight=in_flight,
            peak_reserved_or_spent_ticks=peak,
            settled_plus_outstanding_ticks=state.spent + len(state.pending) * RESERVE,
        ),
    )
