"""Durable request intent, exact HTTP payloads, and safe response metadata."""

import http.client
import os
import re
import select
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, LifoQueue

from study import HOST, canonical, require, sha, strict


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_contents(file, raw):
    file.write(raw)
    file.flush()
    os.fsync(file.fileno())


def write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".writing-", delete=False
    ) as file:
        name = file.name
        try:
            write_contents(file, raw)
        except BaseException:
            os.unlink(name)
            raise
    os.replace(name, path)
    sync_directory(path.parent)


def save(path, obj):
    write(path, canonical(obj) + b"\n")


def read(path):
    return strict(path.read_bytes())


class ConnectionPool:
    """An idle HTTPS connection can serve one more independent request to the same host."""

    def __init__(self):
        self.idle = LifoQueue()

    def take(self):
        while True:
            try:
                conn = self.idle.get_nowait()
            except Empty:
                return http.client.HTTPSConnection(HOST, timeout=300)
            try:
                if (
                    conn.sock is not None
                    and not select.select([conn.sock], [], [], 0)[0]
                ):
                    return conn
            except (OSError, ValueError):
                pass
            # The peer may have closed the idle socket. No bytes of the next POST have been sent.
            conn.close()

    def close(self):
        while True:
            try:
                self.idle.get_nowait().close()
            except Empty:
                return


def request_network(method, path, body, mime, key, *, pool=None, posted=None):
    conn = (
        pool.take()
        if pool is not None
        else http.client.HTTPSConnection(HOST, timeout=300)
    )
    headers = {
        "Authorization": "Bearer " + key,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    if body is not None:
        headers["Content-Type"] = mime
    status, raw, received, problem = None, b"", {}, None
    reusable = False
    try:
        conn.request(method, path, body=body, headers=headers)
        if posted is not None:
            posted()
        response = conn.getresponse()
        status = response.status
        allow = {
            "date",
            "content-type",
            "content-length",
            "x-request-id",
            "request-id",
            "x-fb-request-id",
            "retry-after",
            "x-ratelimit-limit-requests",
            "x-ratelimit-limit-tokens",
            "x-ratelimit-reset-requests",
            "x-ratelimit-reset-tokens",
            "x-ratelimit-remaining-requests",
            "x-ratelimit-remaining-tokens",
        }
        received = {
            k.lower(): v for k, v in response.getheaders() if k.lower() in allow
        }
        raw = response.read()
        reusable = not response.will_close
    except http.client.IncompleteRead as exc:
        raw, problem = exc.partial, "IncompleteRead"
    except (OSError, http.client.HTTPException) as exc:
        problem = type(exc).__name__
    finally:
        if pool is not None and reusable:
            pool.idle.put_nowait(conn)
        else:
            conn.close()
    return status, raw, received, problem


class Archive:
    def __init__(self, folder, key, network=None):
        self.folder = Path(folder)
        self.key = key
        self.connections = ConnectionPool()
        self.network = network
        self.exchanges = self.folder / "exchanges"
        self.exchanges.mkdir(exist_ok=True)

    def close(self):
        self.connections.close()

    def begin(self, label, method, path, body=None, mime="application/json"):
        require(
            re.fullmatch(r"[a-zA-Z0-9_-]+", label) and path.startswith("/v1/"),
            "invalid exchange",
        )
        directory = self.exchanges / label
        require(not directory.exists(), "exchange intent already exists")
        staging = Path(tempfile.mkdtemp(prefix=".prepare-", dir=self.exchanges))
        if body is not None:
            with (staging / "request.bin").open("xb") as file:
                write_contents(file, body)
        intent = dict(
            method=method,
            host=HOST,
            path=path,
            mime=mime if body is not None else None,
            request_sha256=sha(body) if body is not None else None,
            started=now(),
        )
        with (staging / "intent.json").open("xb") as file:
            write_contents(file, canonical(intent) + b"\n")
        sync_directory(staging)
        os.rename(staging, directory)
        sync_directory(self.exchanges)
        return directory

    def send(self, directory, acknowledge=None):
        intent = read(directory / "intent.json")
        require(not (directory / "receipt.json").exists(), "exchange already recorded")
        body = (
            (directory / "request.bin").read_bytes()
            if intent["request_sha256"] is not None
            else None
        )

        def posted():
            marker = directory / "posted.json"
            if not marker.exists():
                save(marker, {"utc": now()})
            if acknowledge is not None:
                acknowledge()

        args = intent["method"], intent["path"], body, intent["mime"], self.key
        if self.network is None:
            status, raw, headers, problem = request_network(
                *args, pool=self.connections, posted=posted
            )
        else:
            posted()
            status, raw, headers, problem = self.network(*args)
        receipt = dict(
            status=status,
            headers=headers,
            transport_error=problem,
            ended=now(),
            size=len(raw),
            sha256=sha(raw),
        )
        write(directory / "response.bin", raw)
        save(directory / "receipt.json", receipt)
        return receipt, raw


def success(receipt):
    return bool(
        receipt
        and not receipt["transport_error"]
        and 200 <= (receipt["status"] or 0) < 300
    )


def as_object(raw):
    try:
        obj = strict(raw)
        return obj if isinstance(obj, dict) else {}
    except (UnicodeError, ValueError):
        return {}
