"""Build primary private artifacts solely from recorded exchanges."""

from collections import Counter
from archive import save, write
from analysis import analyze
from classify import classify
from evidence_map import collect
from study import schedule, sha, targets
from trail import trace


def primary(folder, reason):
    run, ledger = trace(folder)
    items, issues, dispatch = collect(run, ledger, folder)
    rows = {key: classify(*args) for key, args in items.items()}
    ids = Counter(
        row["response_id"]
        for row in rows.values()
        if isinstance(row["response_id"], str) and row["response_id"]
    )
    models = {row["model"] for row in rows.values() if row["evaluable"]}
    if len(models) > 1:
        issues.append("returned model version changed")
    for key, row in rows.items():
        row["raw_class"] = row["class"]
        i = row["response_id"]
        if isinstance(i, str) and ids[i] > 1:
            row["class"] = "DUPLICATE_RESPONSE_ID"
            issues.append("duplicate response ID " + i)
        elif len(models) > 1 and row["evaluable"]:
            row["class"] = "MODEL_IDENTITY_ERROR"
        if row["class"] != row["raw_class"]:
            for flag in ("evaluable", "normal_void", "ordinary", "T1", "T0"):
                row[flag] = False
        if row["answer_bytes"] is not None:
            data = (row["answer"] or "").encode()
            write(folder / "outputs" / (key + ".utf8"), data)
            row["output_sha256"] = sha(data)
        else:
            row["output_sha256"] = None
    outputs = {key + ".utf8" for key, r in rows.items() if r["output_sha256"] is not None}
    for path in (folder / "outputs").glob("*.utf8"):
        if path.name not in outputs:
            path.unlink()  # Only derived views from an earlier partial collection are replaced.
    issues = sorted(set(issues))
    report = analyze(rows, integrity_ok=not issues and reason == "COMPLETE")
    slots = schedule()
    blocks = Counter(int(s["block"]) for s in slots if rows.get(s["slot_id"], {}).get("evaluable"))
    ordered_targets = targets()
    valid = [r for r in rows.values() if r["evaluable"]]
    report.update(
        model=run["model"],
        termination=reason,
        dispatch=dispatch,
        scheduled=len(slots),
        issues=issues,
        returned=sum(r["returned"] for r in rows.values()),
        missing_slots=[s["slot_id"] for s in slots if s["slot_id"] not in rows],
        balanced_evaluable_blocks=sorted(k for k, v in blocks.items() if v == 12),
        exact_rendering={
            label: {
                "whole": sum(r["answer"] == value for r in valid),
                "embedded_only": sum(label in r["embedded"] for r in valid),
            }
            for label, value in ordered_targets.items()
        },
    )
    report["metering"] = {
        field: {
            "ticks": sum(r[field] for r in rows.values() if r[field] is not None),
            "known": sum(r[field] is not None for r in rows.values()),
        }
        for field in ("estimated_ticks", "provider_ticks")
    }
    metered = [r["usage"] for r in rows.values() if r["estimated_ticks"] is not None]
    report["token_totals"] = {
        "metered_items": len(metered),
        "prompt": sum(u["prompt_tokens"] for u in metered),
        "cached_prompt": sum(
            (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) for u in metered
        ),
        "generated_including_reasoning": sum(u["total_tokens"] - u["prompt_tokens"] for u in metered),
        "reported_reasoning": sum(
            (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) for u in metered
        ),
        "reasoning_breakdowns_reported": sum(
            "reasoning_tokens" in (u.get("completion_tokens_details") or {}) for u in metered
        ),
    }
    report["cohort_status"] = (
        "COMPLETE" if set(report["verdicts"].values()).isdisjoint({"INCONCLUSIVE"}) else "INCOMPLETE"
    )
    report["spending"] = {
        "policy": run["spend_policy"],
        "authorized_ticks": run["budget_ticks"],
        "known_estimate_exceeds_authority": report["metering"]["estimated_ticks"]["ticks"]
        > run["budget_ticks"],
        "known_provider_cost_exceeds_authority": report["metering"]["provider_ticks"]["ticks"]
        > run["budget_ticks"],
    }
    save(folder / "observations.json", rows)
    save(folder / "analysis.json", report)
    return report
