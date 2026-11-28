"""Synthetic provider examples for the offline test suite."""

import heapq
import math
from concurrent.futures import Future
from datetime import datetime, timezone
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from archive import Archive, save
from study import MODEL, ROOT, SPEC, sha, targets


def chat(text="", reason="stop", identifier="test-id"):
    return {
        "id": identifier,
        "model": MODEL,
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": reason,
                "message": {"role": "assistant", "content": text},
            }
        ],
        "usage": {
            "prompt_tokens": 91,
            "completion_tokens": 4,
            "total_tokens": 95,
            "prompt_tokens_details": {"cached_tokens": 3},
            "completion_tokens_details": {"reasoning_tokens": 2},
        },
    }


def simulated_text(body):
    system, user = (m["content"] for m in body["messages"])
    name = next(k for k, v in SPEC["system_text"].items() if v == system)
    identity, rule = name.split(".")
    word = next(k for k, v in SPEC["user_text"].items() if v == user)
    if rule == "none":
        return "fixture control"
    if rule != word:
        return None
    return targets()["T1" if identity == "dotted" else "T0"]


class RecordedFixture(unittest.TestCase):
    def setUp(self):
        import socket

        self.enter(
            patch.object(
                socket.socket,
                "connect",
                side_effect=AssertionError("offline fixture opened a socket"),
            )
        )
        self.enter(
            patch("os.fsync")
        )  # Raw-byte fixtures use normal files and atomic renames.
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.run = dict(
            model=MODEL,
            run_id="1" * 32,
            protocol_sha256=sha((ROOT / "SHA256SUMS").read_bytes()),
            budget_ticks=40 * 10**10,
            prepaid_ticks=None,
            spend_policy="metered",
            commit="fixture",
            started="2026-11-28T12:00:00+00:00",
        )
        save(self.folder / "run.json", self.run)

    def enter(self, ctx):
        v = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        return v

    def archive(self, net):
        return Archive(self.folder, "offline-fixture", net)


class VirtualTransportClock:
    """Run the real admission loop against scheduled synthetic completion times."""

    def __init__(self, epoch=1_795_867_200.0):
        self.epoch = epoch
        self.now = 0.0
        self.jobs = []
        self.starts = {}
        self.ends = {}
        self.peak = 0
        self.latency = lambda name: 2.0
        self.advance_hook = None

    def monotonic(self):
        return self.now

    def wall_time(self):
        return self.epoch + self.now

    def utc(self):
        return datetime.fromtimestamp(self.wall_time(), timezone.utc).isoformat(
            timespec="microseconds"
        )

    def pool(self, max_workers):
        self.workers = max_workers
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        assert not self.jobs

    def submit_request(self, send, directory):
        name = directory.name
        assert name not in self.starts and len(self.jobs) < self.workers
        self.starts[name] = self.now
        save(directory / "posted.json", {"utc": self.utc()})
        future = Future()
        heapq.heappush(
            self.jobs, (self.now + self.latency(name), name, future, send, directory)
        )
        self.peak = max(self.peak, len(self.jobs))
        return future

    def wait(self, finished, delay):
        deadline = self.now + delay
        if self.jobs and self.jobs[0][0] <= deadline:
            self.now, name, future, send, directory = heapq.heappop(self.jobs)
            self.ends[name] = self.now
            try:
                future.set_result(send(directory))
            except Exception as error:
                future.set_exception(error)
            return finished.get_nowait()
        assert math.isfinite(deadline) and deadline > self.now, (
            "unreachable admission or timer"
        )
        if self.advance_hook:
            self.advance_hook(self.wall_time() + delay)
        self.now = deadline
        return None
