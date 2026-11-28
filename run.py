"""Verify locally by default. Paid submission requires explicitly supplied execution authority."""

import argparse
from contextlib import closing
import fcntl
import json
import os
import subprocess
import uuid
from pathlib import Path
from archive import Archive, now, read, save, write
from provider import KEY_ENV, TARGET, execute
from report import primary
from study import MODEL, ROOT, inventory, require, sha
from verify_protocol import verify
from verify_results import audit


def git_commit():
    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(ROOT), *args], text=True
        ).strip()

    head = git("rev-parse", "HEAD")
    require(
        head == git("rev-parse", "v1.0.0^{commit}")
        and not git("status", "--porcelain", "--untracked-files=normal"),
        "use the clean v1.0.0 checkout",
    )
    return head


def seal(folder, reason):
    save(folder / "termination.json", {"reason": reason})
    primary(folder, reason)
    certificate = audit(folder, check_files=False)
    save(folder / "verification.json", certificate)
    files = [name for name in inventory(folder, {".run.lock"}) if name != "SHA256SUMS"]
    write(
        folder / "SHA256SUMS",
        "".join(
            sha((folder / name).read_bytes()) + "  " + name + "\n" for name in files
        ).encode(),
    )
    return audit(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    slots = verify()
    if not args.execute:
        print(f"Verified {len(slots)} frozen {MODEL} requests offline.")
        return
    require(args.evidence is not None, "supply an external evidence directory")
    key = os.environ.get(KEY_ENV, "")
    require(
        key
        and key.isascii()
        and key == key.strip()
        and not any(c.isspace() for c in key),
        "configure " + KEY_ENV + " locally",
    )
    folder = args.evidence.expanduser().resolve()
    require(
        ROOT != folder and ROOT not in folder.parents and folder not in ROOT.parents,
        "choose a separate evidence directory",
    )
    pin = git_commit()
    os.umask(0o077)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".run.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = dict(
            model=MODEL,
            protocol_sha256=sha((ROOT / "SHA256SUMS").read_bytes()),
            commit=pin,
            budget_ticks=TARGET,
            prepaid_ticks=None,
            spend_policy="metered",
        )
        if (folder / "run.json").exists():
            record = read(folder / "run.json")
            require(
                all(record.get(k) == v for k, v in config.items()),
                "authority or freeze changed on resume",
            )
            if (folder / "SHA256SUMS").exists():
                audit(folder)
                print(json.dumps(read(folder / "verification.json"), indent=2))
                return
        else:
            require(
                all(f.name == ".run.lock" for f in folder.iterdir()),
                "use empty evidence directory or resume the original one",
            )
            record = dict(config, run_id=uuid.uuid4().hex, started=now())
            save(folder / "run.json", record)
        with closing(Archive(folder, key)) as archive:
            reason = execute(archive, record)
        print(json.dumps(seal(folder, reason), indent=2))


if __name__ == "__main__":
    main()
