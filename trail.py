"""Read the raw exchange journal and verify body, call and protocol provenance."""

import re
from datetime import datetime
from archive import read
from study import HOST, ROOT, MODEL, require, sha, strict


def exchange(directory):
    require(
        (directory / "intent.json").is_file(), "incomplete intent: " + directory.name
    )
    intent = read(directory / "intent.json")
    require(
        intent["host"] == HOST
        and intent["method"] in ("GET", "POST")
        and intent["path"].startswith("/v1/"),
        "request origin",
    )
    datetime.fromisoformat(intent["started"])
    has_body = (directory / "request.bin").is_file()
    body = (directory / "request.bin").read_bytes() if has_body else None
    require(
        has_body == (intent["method"] == "POST")
        and intent["request_sha256"] == (sha(body) if has_body else None),
        "request digest",
    )
    receipt = None
    raw = b""
    if (directory / "receipt.json").exists():
        receipt = read(directory / "receipt.json")
        raw = (directory / "response.bin").read_bytes()
        require(
            len(raw) == receipt["size"] and sha(raw) == receipt["sha256"],
            "response digest",
        )
        require(
            receipt["status"] is None
            or (type(receipt["status"]) is int and 100 <= receipt["status"] <= 599),
            "HTTP status",
        )
        datetime.fromisoformat(receipt["ended"])
    try:
        obj = strict(raw)
    except (UnicodeError, ValueError):
        obj = None
    marker = directory / "posted.json"
    posted = read(marker)["utc"] if marker.exists() else None
    if posted is not None:
        require(
            seconds(posted) >= seconds(intent["started"]),
            "socket write predates intent",
        )
    if receipt and receipt["status"] is not None:
        require(
            posted is not None and seconds(posted) <= seconds(receipt["ended"]),
            "transport timestamp missing or inconsistent",
        )
    applied = directory / "processed.json"
    processed = read(applied)["utc"] if applied.exists() else None
    require(processed is None or receipt is not None, "processed without a raw receipt")
    return dict(
        intent=intent,
        body=body,
        receipt=receipt,
        obj=obj,
        processed=processed,
        posted=posted,
    )


def trace(folder):
    run = read(folder / "run.json")
    require(
        run["model"] == MODEL
        and run["protocol_sha256"] == sha((ROOT / "SHA256SUMS").read_bytes()),
        "run belongs to a different freeze",
    )
    require(
        type(run["budget_ticks"]) is int
        and run["budget_ticks"] == 400_000_000_000
        and run["spend_policy"] == "metered",
        "registered spending target",
    )
    require(re.fullmatch("[a-f0-9]{32}", run["run_id"]), "run ID")
    ledger = {
        p.name: exchange(p)
        for p in sorted((folder / "exchanges").iterdir())
        if p.is_dir() and not p.name.startswith(".prepare-")
    }
    return run, ledger


def direct(entry):
    if not entry or not entry["receipt"]:
        return None, None, "NO_RECEIPT", None
    receipt = entry["receipt"]
    return (
        receipt["status"],
        entry["obj"],
        "TRANSPORT_ERROR" if receipt["transport_error"] else None,
        None,
    )


def attempt_name(slot, number):
    return f"{slot}-a{number:04d}"


def split_attempt(label):
    match = re.fullmatch(r"(neon-[0-9]{4})-a([0-9]{4,})", label)
    require(match is not None, "unknown attempt " + label)
    slot, number = match[1], int(match[2])
    require(number > 0 and label == attempt_name(slot, number), "attempt number")
    return slot, number


def seconds(stamp):
    value = datetime.fromisoformat(stamp)
    require(value.utcoffset() is not None, "missing UTC offset")
    return value.timestamp()


def timeline(ledger):
    events = []
    for label, entry in ledger.items():
        start = seconds(entry["intent"]["started"])
        events.append((start, 1, label))
        if entry["receipt"]:
            ended = seconds(entry["receipt"]["ended"])
            require(ended >= start, "receipt predates intent")
        if entry["processed"] is not None:
            applied = seconds(entry["processed"])
            require(applied >= ended, "receipt processed before arrival")
            events.append((applied, 2 if applied == start else 0, label))
    return sorted(events)
