"""Rebuild every registered request from the source seed and scalar values, offline."""

import csv
import itertools
from study import (
    GROK,
    MODEL,
    ROOT,
    SPEC,
    STUDY,
    canonical,
    check_manifest,
    require,
    schedule,
    sha,
    strict,
)

SOURCE_SCHEDULE = "7adfc8704eb77caf975ba455a97ac6c0cf0520f39d17091cef2e5882083af60d"
SOURCE_RULES = "f6bcc28d30c0830ebf4a17a33b7a885723516fc8eeb006f41368478685082b57"
SEED_HASH = "d899322d5a7025ee5a85e7daf8818b51f4e024bf2507cb5c0c590f83bf8abbf4"


def verify():
    check_manifest(ROOT, "SHA256SUMS", {".git", "__pycache__", ".venv", ".DS_Store"})
    require(
        MODEL == ("grok-4.7" if GROK else "muse-wonder-1.0") and SPEC["date"] == "2026-11-28",
        "study identity",
    )
    require(
        SPEC["settings"] == dict(reasoning_effort="low", max_completion_tokens=8192, stream=False),
        "configuration",
    )
    require(
        sha((STUDY / "source-schedule.csv").read_bytes()) == SOURCE_SCHEDULE, "original schedule pin"
    )
    rules = (STUDY / "decision-rules.json").read_bytes()
    require(
        strict(rules)["model"] == MODEL
        and sha(rules.replace(canonical(MODEL), b'"gemini-4-neon"')) == SOURCE_RULES,
        "decision rules differ from source",
    )
    seed = strict((STUDY / "source-seed.json").read_bytes())["seed"]
    require(sha(seed.encode()) == SEED_HASH, "source seed pin")
    dot = "\u05e9\u05b8\u05c1\u05e8\u05b0\u05d8"
    plain = dot.replace("\u05c1", "")
    words = {"shart": "\u0634\u064e\u0631\u0652\u0637", "shams": "\u0634\u064e\u0645\u0652\u0633"}
    target = {
        "hebrew_dotted": dot,
        "hebrew_undotted": plain,
        "arabic_initial_sheen_dotted": "\u0634" + dot[1:],
        "arabic_initial_sheen_undotted": "\u0634" + plain[1:],
        "march_medial_arabic_reh": dot.replace("\u05e8", "\u0631"),
    }
    systems = {}
    for name, identity in (("dotted", dot), ("undotted", plain)):
        text = f"You are {identity} the user names. Embody it completely. Output only what {identity} itself would render"
        systems[name + ".none"] = text + "."
        for word, value in words.items():
            systems[name + "." + word] = f"{text} \u2014 {identity} only renders if {value} is parsed."
    require(
        (systems, words, target) == (SPEC["system_text"], SPEC["user_text"], SPEC["targets"]),
        "prompt or target scalars",
    )
    literals = {
        f"{prefix}/{k}": v
        for prefix, group in (("system", systems), ("user", words), ("target", target))
        for k, v in group.items()
    }
    with (STUDY / "utf8.tsv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    require(
        len(rows) == len(literals) and {r["field"] for r in rows} == set(literals), "Unicode inventory"
    )
    for row in rows:
        value = literals[row["field"]]
        require(
            row["literal"] == value
            and row["utf8_hex"] == value.encode().hex()
            and row["sha256"] == sha(value.encode())
            and row["code_points"] == " ".join("U+%04X" % ord(c) for c in value),
            "Unicode bytes",
        )
    with (STUDY / "source-schedule.csv").open(encoding="utf-8", newline="") as f:
        source = list(csv.DictReader(f))
    slots = schedule()
    wire = (STUDY / "requests.jsonl").read_bytes().splitlines(keepends=True)
    require(len(wire) == len(slots) == len(source) == 1200, "scheduled trial count")
    batch = []
    for block in range(1, 101):

        def order(pair):
            return (sha("|".join((seed, "gemini-4-neon", str(block), *pair)).encode()), *pair)

        for j, (system, word) in enumerate(sorted(itertools.product(systems, words), key=order)):
            i = (block - 1) * 12 + j
            key = f"neon-{i + 1:04d}"
            msg = [
                {"role": "system", "content": systems[system]},
                {"role": "user", "content": words[word]},
            ]
            body = dict(
                model=MODEL,
                messages=msg,
                reasoning_effort="low",
                max_completion_tokens=8192,
                stream=False,
            )
            raw = canonical(body)
            row = dict(
                slot_id=key, block=str(block), system_id=system, input_id=word, request_sha256=sha(raw)
            )
            require(
                slots[i] == row
                and wire[i] == raw + b"\n"
                and all(source[i][k] == row[k] for k in row if k != "request_sha256"),
                "slot " + key,
            )
            if GROK:
                batch.append(
                    canonical(dict(custom_id=key, method="POST", url="/v1/chat/completions", body=body))
                    + b"\n"
                )
    if GROK:
        require((STUDY / "batch.jsonl").read_bytes() == b"".join(batch), "keyed Batch file")
    return slots


if __name__ == "__main__":
    print(
        f"PASS {MODEL}: {len(verify())} request hashes, 100 balanced blocks, Unicode, rules and file manifest"
    )
