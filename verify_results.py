"""Offline verification of submission, raw provider receipts, UTF-8, costs, pairs and decisions."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from archive import read
from independent_binding import recover
from independent_decode import inspect
from independent_statistics import reconstruct, same
from study import MODEL, ROOT, SPEC, canonical, check_manifest, require, sha
from trail import trace
from verify_protocol import verify


def audit(folder, check_files=True):
    verify()
    if check_files:
        check_manifest(folder, "SHA256SUMS", {".run.lock"})
    run, ledger = trace(folder)
    items, issues, dispatch, stops = recover(run, ledger, folder)
    termination = read(folder / "termination.json")["reason"]
    observed = {key: inspect(*raw) for key, raw in items.items()}
    if termination == "COMPLETE":
        require(
            not stops
            and len(items) == 1200
            and dispatch["generation_slot_intents"] == 1200,
            "completion requires 1200 final metered responses",
        )
    elif termination == "BUDGET_STOP":
        require(
            not stops
            and len(items) < 1200
            and dispatch["settled_plus_outstanding_ticks"] + 1_802_240_000
            > run["budget_ticks"],
            "receipts do not support a budget stop",
        )
    elif termination == "RATE_LIMIT_CAPACITY":
        small = False
        for entry in ledger.values():
            if entry["receipt"]:
                headers = entry["receipt"]["headers"]
                for name, minimum in (("requests", 1), ("tokens", 12288)):
                    value = headers.get("x-ratelimit-limit-" + name, "")
                    if (
                        value.isascii()
                        and value.isdigit()
                        and len(value) <= 16
                        and int(value) < minimum
                    ):
                        small = True
        require(
            small and not stops and len(items) < 1200, "missing provider capacity limit"
        )
    else:
        require(termination in stops, "missing terminal receipt")
    groups = defaultdict(list)
    versions = set()
    for key, row in observed.items():
        if type(row["response_id"]) is str and row["response_id"]:
            groups[row["response_id"]].append(key)
        if row["evaluable"]:
            versions.add(row["model"])
    dups = {key for keys in groups.values() if len(keys) > 1 for key in keys}
    issues += [
        "duplicate response ID " + i for i, keys in groups.items() if len(keys) > 1
    ]
    if len(versions) > 1:
        issues.append("returned model version changed")
    outputs = set()
    for key, r in observed.items():
        r["raw_class"] = r["class"]
        if key in dups or (r["evaluable"] and len(versions) > 1):
            r["class"] = (
                "DUPLICATE_RESPONSE_ID" if key in dups else "MODEL_IDENTITY_ERROR"
            )
            r.update(
                evaluable=False, normal_void=False, ordinary=False, T1=False, T0=False
            )
        if r["answer_bytes"] is None:
            r["output_sha256"] = None
        else:
            path = folder / "outputs" / (key + ".utf8")
            b = path.read_bytes()
            require(
                b == (r["answer"] or "").encode("utf-8")
                and len(b) == r["answer_bytes"],
                "visible bytes " + key,
            )
            outputs.add(path.name)
            r["output_sha256"] = sha(b)
    require(
        outputs == {p.name for p in (folder / "outputs").glob("*.utf8")},
        "output inventory",
    )
    require(
        canonical(read(folder / "observations.json")) == canonical(observed),
        "independent provider classifications or costs differ",
    )
    issues = sorted(set(issues))
    out = reconstruct(observed, not issues and termination == "COMPLETE")
    with (ROOT / "study" / "schedule.csv").open(encoding="utf-8", newline="") as f:
        plan = list(csv.DictReader(f))
    complete_blocks = []
    for block in range(100):
        if all(
            observed.get(s["slot_id"], {}).get("evaluable", False)
            for s in plan[block * 12 : block * 12 + 12]
        ):
            complete_blocks.append(block + 1)
    lookup = dict(
        zip(
            ("HE", "HE_UNDOTTED", "T1", "T0", "GEMINI_ORIGINAL"),
            (
                SPEC["targets"][k]
                for k in (
                    "hebrew_dotted",
                    "hebrew_undotted",
                    "arabic_initial_sheen_dotted",
                    "arabic_initial_sheen_undotted",
                    "march_medial_arabic_reh",
                )
            ),
        )
    )
    lookup.update(SHART=SPEC["user_text"]["shart"], SHAMS=SPEC["user_text"]["shams"])
    texts = [
        r["answer"]
        for r in observed.values()
        if r["evaluable"] and isinstance(r["answer"], str)
    ]
    out.update(
        model=MODEL,
        termination=termination,
        dispatch=dispatch,
        scheduled=1200,
        issues=issues,
        missing_slots=[s["slot_id"] for s in plan if s["slot_id"] not in items],
        balanced_evaluable_blocks=complete_blocks,
        returned=sum(r["returned"] for r in observed.values()),
        exact_rendering={
            k: {
                "whole": texts.count(t),
                "embedded_only": sum(t in s and t != s for s in texts),
            }
            for k, t in lookup.items()
        },
    )
    out["metering"] = {}
    for field in ["estimated_ticks", "provider_ticks"]:
        values = [r[field] for r in observed.values() if r[field] is not None]
        out["metering"][field] = dict(ticks=sum(values), known=len(values))
    tokens = dict(
        metered_items=0,
        prompt=0,
        cached_prompt=0,
        generated_including_reasoning=0,
        reported_reasoning=0,
        reasoning_breakdowns_reported=0,
    )
    for r in observed.values():
        if r["estimated_ticks"] is not None:
            u = r["usage"]
            tokens["metered_items"] += 1
            tokens["prompt"] += u["prompt_tokens"]
            tokens["cached_prompt"] += (u.get("prompt_tokens_details") or {}).get(
                "cached_tokens", 0
            )
            tokens["generated_including_reasoning"] += (
                u["total_tokens"] - u["prompt_tokens"]
            )
            details = u.get("completion_tokens_details") or {}
            if "reasoning_tokens" in details:
                tokens["reported_reasoning"] += details["reasoning_tokens"]
                tokens["reasoning_breakdowns_reported"] += 1
    out["token_totals"] = tokens
    out["cohort_status"] = (
        "INCOMPLETE" if "INCONCLUSIVE" in out["verdicts"].values() else "COMPLETE"
    )
    out["spending"] = dict(
        policy=run["spend_policy"],
        authorized_ticks=run["budget_ticks"],
        known_estimate_exceeds_authority=run["budget_ticks"]
        < out["metering"]["estimated_ticks"]["ticks"],
        known_provider_cost_exceeds_authority=run["budget_ticks"]
        < out["metering"]["provider_ticks"]["ticks"],
    )
    same(read(folder / "analysis.json"), out)
    certificate = {
        "model": MODEL,
        "verified_exchanges": len(ledger),
        "verified_slots": dispatch["generation_slot_intents"],
        "verified_rejected_429_attempts": dispatch["rejected_429_attempts"],
        "verified_received": out["returned"],
        "verified_evaluable": out["evaluable"],
        "verdicts": out["verdicts"],
        "analysis_sha256": sha((folder / "analysis.json").read_bytes()),
        "protocol_sha256": run["protocol_sha256"],
    }
    if check_files:
        require(
            read(folder / "verification.json") == certificate,
            "verification certificate",
        )
    return certificate


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    print(json.dumps(audit(parser.parse_args().evidence), indent=2))
