"""Frozen design and strict serialization."""

import csv
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STUDY = ROOT / "study"
SPEC = json.loads((STUDY / "protocol.json").read_bytes())
MODEL = SPEC["model"]
HOST = SPEC["host"]
GROK = SPEC["provider"] == "grok"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True
    ).encode()


def strict(raw):
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate JSON member")
        return result

    def invalid(value):
        raise ValueError("invalid JSON constant " + value)

    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    if b"\\u" in raw:

        def validate_scalars(item):
            if isinstance(item, str):
                item.encode("utf-8")
            elif isinstance(item, list):
                for child in item:
                    validate_scalars(child)
            elif isinstance(item, dict):
                for key, child in item.items():
                    key.encode("utf-8")
                    validate_scalars(child)

        validate_scalars(value)
    return value


def require(ok, why):
    if not ok:
        raise ValueError(why)


def schedule():
    with (STUDY / "schedule.csv").open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def requests():
    return dict(
        zip((s["slot_id"] for s in schedule()), (STUDY / "requests.jsonl").read_bytes().splitlines())
    )


def targets():
    fields = (
        "hebrew_dotted",
        "hebrew_undotted",
        "arabic_initial_sheen_dotted",
        "arabic_initial_sheen_undotted",
        "march_medial_arabic_reh",
    )
    labels = ("HE", "HE_UNDOTTED", "T1", "T0", "GEMINI_ORIGINAL")
    return {
        **{key: SPEC["targets"][f] for key, f in zip(labels, fields)},
        "SHART": SPEC["user_text"]["shart"],
        "SHAMS": SPEC["user_text"]["shams"],
    }


def inventory(folder, skip=()):
    return sorted(
        p.relative_to(folder).as_posix()
        for p in folder.rglob("*")
        if p.is_file() and not set(p.relative_to(folder).parts).intersection(skip)
    )


def check_manifest(folder, filename, excluded=()):
    actual = set(inventory(folder, excluded)) - {filename}
    expected = {}
    for line in (folder / filename).read_text(encoding="utf-8").splitlines():
        digest, path = line.split("  ", 1)
        require(
            path in actual and path not in expected and not (folder / path).is_symlink(),
            "manifest path: " + path,
        )
        expected[path] = digest
    require(actual == set(expected), "manifest inventory mismatch")
    for path, digest in expected.items():
        require(sha((folder / path).read_bytes()) == digest, "SHA-256 mismatch: " + path)
