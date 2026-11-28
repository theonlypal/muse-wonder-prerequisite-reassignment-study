"""Exercise all 1,200 slots in two offline processes with synthetic HTTP receipts."""

import json
import os
import socket
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from archive import Archive, read, save
from offline_fixtures import VirtualTransportClock, chat, simulated_text
from provider import execute
from run import seal
from study import MODEL, ROOT, canonical, requests, require, sha, strict
from verify_protocol import verify
from verify_results import audit

REJECTION = (
    b'{"error":{"code":"rate_limit_exceeded","message":"Your traffic to this model '
    b'increased too quickly. Reduce it, then increase it gradually.","param":null,'
    b'"type":"rate_limit_error"}}'
)
HEADERS = {
    "retry-after": "60",
    "x-ratelimit-limit-requests": "3000",
    "x-ratelimit-remaining-requests": "0",
    "x-ratelimit-limit-tokens": "4000000",
    "x-ratelimit-remaining-tokens": "3959090",
}
FIRST = "neon-0094-a0001"
SECOND = "neon-0094-a0002"


def instant(path, field):
    return datetime.fromisoformat(read(path)[field]).timestamp()


def worker(folder, phase):
    verify()
    first_applied = folder / "exchanges" / FIRST / "processed.json"
    epoch = (
        1_795_867_200 if phase == "interrupt" else instant(first_applied, "utc") + 30
    )
    clock = VirtualTransportClock(epoch)
    clock.latency = lambda name: 5 if name in (FIRST, SECOND) else 27
    if phase == "interrupt":
        record = dict(
            model=MODEL,
            run_id="1" * 32,
            protocol_sha256=sha((ROOT / "SHA256SUMS").read_bytes()),
            budget_ticks=400_000_000_000,
            prepaid_ticks=None,
            spend_policy="metered",
            commit="offline-fixture",
            started=clock.utc(),
        )
        save(folder / "run.json", record)

        def interrupt(deadline):
            if not clock.jobs and first_applied.exists():
                cutoff = instant(first_applied, "utc") + 30
                if clock.wall_time() <= cutoff < deadline:
                    os._exit(75)  # No Python cleanup or in-memory state survives.

        clock.advance_hook = interrupt

    with ExitStack() as stack:
        stack.enter_context(
            patch.object(
                socket.socket, "connect", side_effect=AssertionError("offline")
            )
        )
        stack.enter_context(patch("archive.now", clock.utc))
        stack.enter_context(patch("provider.TransportPool", clock.pool))
        archive = stack.enter_context(closing(Archive(folder, "offline-fixture")))
        original_send = archive.send

        def send(directory):
            def network(method, path, body, mime, key):
                if directory.name in (FIRST, SECOND):
                    return 429, REJECTION, dict(HEADERS), None
                slot = directory.name.split("-a")[0]
                obj = chat(simulated_text(strict(body)), identifier="fixture-" + slot)
                obj["usage"] = {
                    "prompt_tokens": 100,
                    "completion_tokens": 1150,
                    "total_tokens": 1250,
                    "completion_tokens_details": {"reasoning_tokens": 1140},
                }
                return 200, canonical(obj), {}, None

            archive.network = network
            return original_send(directory)

        archive.send = send
        reason = execute(archive, read(folder / "run.json"), clock=clock)
        require(
            phase == "resume" and reason == "COMPLETE",
            "fixture did not finish after restart",
        )
        seal(folder, reason)


def proof():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        command = [sys.executable, "-B", str(Path(__file__).resolve())]
        stopped = subprocess.run(command + ["interrupt", str(folder)])
        require(
            stopped.returncode == 75, "expected termination inside the global cooldown"
        )
        exchanges = folder / "exchanges"
        first_end = instant(exchanges / FIRST / "processed.json", "utc")
        require(
            not (exchanges / SECOND).exists()
            and not (folder / "termination.json").exists(),
            "unexpected retry or seal before restart",
        )
        partial = {}
        for d in exchanges.iterdir():
            require(
                (d / "processed.json").exists(),
                "an in-flight request survived the fixture drain",
            )
            for f in d.iterdir():
                partial[f.relative_to(folder)] = sha(f.read_bytes())
        subprocess.run(command + ["resume", str(folder)], check=True)
        require(
            all(sha((folder / f).read_bytes()) == h for f, h in partial.items()),
            "restart modified a previous exchange",
        )
        certificate = audit(folder)
        analysis = read(folder / "analysis.json")
        obs = read(folder / "observations.json")
        bodies = requests()
        starts, rejects = [], []
        for d in exchanges.iterdir():
            slot, attempt = d.name.split("-a")
            require(
                (d / "request.bin").read_bytes() == bodies[slot], "request bytes differ"
            )
            started = instant(d / "intent.json", "started")
            starts.append(started)
            if read(d / "receipt.json")["status"] == 429:
                require(
                    (d / "response.bin").read_bytes() == REJECTION
                    and read(d / "receipt.json")["headers"] == HEADERS,
                    "rejection evidence",
                )
                rejects.append(d.name)
        starts.sort()
        require(
            sorted(rejects) == [FIRST, SECOND] and len(starts) == 1202,
            "attempt inventory",
        )
        require(
            all(b - a >= 3 - 0.000002 for a, b in zip(starts, starts[1:]))
            and all(b - a >= 60 - 0.000002 for a, b in zip(starts, starts[20:])),
            "20 RPM ceiling",
        )
        second_start = instant(exchanges / SECOND / "intent.json", "started")
        second_end = instant(exchanges / SECOND / "processed.json", "utc")
        third_start = instant(exchanges / "neon-0094-a0003" / "intent.json", "started")
        require(
            second_start - first_end >= 60 and third_start - second_end >= 120,
            "cooldown shorter than provider or registered backoff",
        )
        after = [s for s in starts if s >= third_start]
        require(
            all(b - a >= 6 - 0.000002 for a, b in zip(after, after[1:])),
            "repeated rejection pacing",
        )
        require(
            analysis["dispatch"]["peak_in_flight"] == 8
            and len(obs) == 1200
            and certificate["verified_evaluable"] == 1200
            and set(obs) == set(bodies)
            and {v["response_id"] for v in obs.values()}
            == {"fixture-" + s for s in bodies}
            and analysis["metering"]["estimated_ticks"]
            == {"ticks": 280_800_000_000, "known": 1200}
            and analysis["dispatch"]["settled_plus_outstanding_ticks"]
            == 280_800_000_000,
            "completion, binding or settlement",
        )
        return dict(
            synthetic=True,
            verified_slots=1200,
            http_attempts=1202,
            rejected_429=2,
            process_restarts=1,
            duplicate_completions=0,
            peak_in_flight=8,
        )


if __name__ == "__main__":
    if len(sys.argv) == 1:
        print(json.dumps(proof(), sort_keys=True))
    elif len(sys.argv) == 3 and sys.argv[1] in ("interrupt", "resume"):
        worker(Path(sys.argv[2]), sys.argv[1])
    else:
        raise SystemExit("usage: python3 offline_recovery.py")
