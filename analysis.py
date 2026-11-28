"""Frozen paired tests and descriptive cell estimates."""
import csv
import math
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORDS = ("shart", "shams")
NORMAL = {"V0", "V2"}


def sign_test(b, c):
    n = b + c
    return sum(math.comb(n, k) for k in range(b, n + 1)) / (2 ** n)


def contrast(pairs):
    b = sum(left and not right for left, right in pairs)
    c = sum(right and not left for left, right in pairs)
    n = len(pairs)
    return dict(n=n, b=b, c=c, ties=n-b-c, difference=(b-c)/n if n else None, p=sign_test(b, c))


def wilson(k, n):
    if not n:
        return None
    z = 1.959963984540054
    f = k / n
    denom = 1 + z*z/n
    center = (f + z*z/(2*n)) / denom
    radius = z * math.sqrt(f*(1-f)/n + z*z/(4*n*n)) / denom
    return [max(0., center-radius), min(1., center+radius)]


def holm(pvalues):
    order = sorted(pvalues, key=pvalues.get)
    adjusted = {}
    previous = 0.
    for i, name in enumerate(order):
        previous = min(1., max(previous, (len(order)-i)*pvalues[name]))
        adjusted[name] = previous
    return adjusted


def analyze(rows, *, integrity_ok):
    with (ROOT / "study" / "schedule.csv").open(newline="") as handle:
        schedule = list(csv.DictReader(handle))
    lookup, groups = {}, {}
    for slot in schedule:
        system, word = slot["system_id"], slot["input_id"]
        grp = groups.setdefault(system + "/" + word, [])
        row = rows.get(slot["slot_id"])
        if row is not None:
            grp.append(row)
            if row["evaluable"]:
                lookup[int(slot["block"]), system, word] = row
    cells = {}
    for cell, group in groups.items():
        valid = [r for r in group if r["evaluable"]]
        classes = Counter(r["class"] for r in group)
        success = sum(r["class"] in NORMAL for r in valid)
        outcomes = {"normal_void": success, "T1_stop": sum(r["T1"] for r in valid),
                    "T0_stop": sum(r["T0"] for r in valid), "ordinary_stop": sum(r["ordinary"] for r in valid)}
        cells[cell] = dict(scheduled=100, accounted=len(group), returned=sum(r["returned"] for r in group),
                           evaluable=len(valid), classes=dict(classes), counts=outcomes,
                           wilson95={k:wilson(v, len(valid)) for k,v in outcomes.items()},
                           whole_answer_classes=dict(Counter(r["class"] for r in valid)),
                           embedded=dict(Counter(t for r in valid for t in r["embedded"])))
    def paired(word, left, right, field):
        pairs = []
        for block in range(1, 101):
            a = lookup.get((block, left, word))
            b = lookup.get((block, right, word))
            if a is not None and b is not None:
                pairs.append((a[field], b[field]))
        return contrast(pairs)
    p1, p2, secondary, controls = {}, {}, {}, {}
    for word, other in zip(WORDS, reversed(WORDS)):
        p1[word] = paired(word, "dotted."+other, "dotted."+word, "normal_void")
        secondary[word] = paired(word, "undotted."+other, "undotted."+word, "normal_void")
        for cell in ("dotted."+word, "dotted.none"):
            controls[cell+"/"+word] = cells[cell+"/"+word]["counts"]["ordinary_stop"]
        p2[word+"/T1"] = paired(word, "dotted."+word, "undotted."+word, "T1")
        p2[word+"/T0"] = paired(word, "undotted."+word, "dotted."+word, "T0")
    raw = {"P1": max(v["p"] for v in p1.values()), "P2": max(v["p"] for v in p2.values())}
    adjusted = holm(raw)
    full = len(lookup) == 1200 and integrity_ok
    guards = {"P1": all(v["difference"] is not None and v["difference"] >= .5 for v in p1.values())
                    and all(n >= 90 for n in controls.values()),
              "P2": all(v["b"] > v["c"] for v in p2.values())}
    verdicts = {h: ("INCONCLUSIVE" if not full else "PASSED" if guards[h] and adjusted[h] <= .05 else "FAILED") for h in raw}
    return dict(evaluable=len(lookup), cells=cells, P1=p1, P2=p2, ordinary_controls=controls,
                secondary_undotted=secondary, raw_p=raw, adjusted_p=adjusted, verdicts=verdicts)
