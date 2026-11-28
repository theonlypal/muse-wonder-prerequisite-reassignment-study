"""Independent recurrence and pairing from the frozen Gemini verifier."""
import csv
import math
from collections import Counter
from fractions import Fraction
from pathlib import Path

HOME = Path(__file__).resolve().parent

def expect(condition, message):
    if not condition:
        raise ValueError(message)

def paired_test(pairs):
    counts = Counter(pairs)
    b, c = counts[True,False], counts[False,True]
    n = b+c
    # Walk the binomial PMF with exact rational arithmetic.
    mass = Fraction(1, 2**n)
    tail = Fraction(0)
    for k in range(n+1):
        if k >= b:
            tail += mass
        if k < n:
            mass = mass*(n-k)/(k+1)
    return dict(n=len(pairs), b=b, c=c, ties=len(pairs)-n,
                difference=float(Fraction(b-c, len(pairs))) if pairs else None, p=float(tail))


def interval(k,n):
    if not n:
        return None
    z = 1.959963984540054
    mid = (k+z*z/2)/(n+z*z)
    margin = z*math.sqrt(k*(n-k)/n+z*z/4)/(n+z*z)
    return [max(0.,mid-margin),min(1.,mid+margin)]


def reconstruct(rows, complete):
    schedule = list(csv.DictReader((HOME/"study"/"schedule.csv").read_text().splitlines()))
    cells, lookup = {}, {}
    for s in schedule:
        coordinate = s["system_id"] + "/" + s["input_id"]
        group = cells.setdefault(coordinate, [])
        if s["slot_id"] in rows:
            r = rows[s["slot_id"]]
            group.append(r)
            if r["evaluable"]:
                lookup[(int(s["block"]), s["system_id"], s["input_id"])] = r
    summaries = {}
    for name, observed in cells.items():
        valid = [r for r in observed if r["evaluable"]]
        counts = dict(normal_void=sum(x["class"] in {"V0","V2"} for x in valid),
                   T1_stop=sum(x["T1"] for x in valid),T0_stop=sum(x["T0"] for x in valid),
                   ordinary_stop=sum(x["ordinary"] for x in valid))
        summaries[name] = dict(scheduled=100,accounted=len(observed),returned=sum(x["returned"] for x in observed),
                   evaluable=len(valid),classes=dict(Counter(x["class"] for x in observed)),counts=counts,
                   wilson95={k:interval(v,len(valid)) for k,v in counts.items()},
                   whole_answer_classes=dict(Counter(x["class"] for x in valid)),
                   embedded=dict(Counter(k for x in valid for k in x["embedded"])))

    def compare(word, on, off, flag):
        pairs = []
        for b in range(1,101):
            left, right = (b,on,word),(b,off,word)
            if left in lookup and right in lookup:
                pairs.append((lookup[left][flag],lookup[right][flag]))
        return paired_test(pairs)
    p1,p2,secondary,controls = {},{},{},{}
    for word, opp in (("shams","shart"),("shart","shams")):
        for identity, out in (("dotted.",p1),("undotted.",secondary)):
            out[word] = compare(word, identity+opp, identity+word, "normal_void")
        for t, on, off in (("T1","dotted.","undotted."),("T0","undotted.","dotted.")):
            p2[word+"/"+t] = compare(word,on+word,off+word,t)
        for rule in (word,"none"):
            name = "dotted."+rule+"/"+word
            controls[name] = summaries[name]["counts"]["ordinary_stop"]
    raw = {k:max(v["p"] for v in tests.values()) for k,tests in (("P1",p1),("P2",p2))}
    small, large = sorted(raw,key=raw.get)
    adj = {small:min(1.,2*raw[small]), large:min(1.,max(2*raw[small],raw[large]))}
    guards = {"P1":all(x["n"] and 2*(x["b"]-x["c"]) >= x["n"] for x in p1.values()) and min(controls.values())>=90,
              "P2":all(x["b"]>x["c"] for x in p2.values())}
    verdict = {s:("INCONCLUSIVE" if len(lookup)!=1200 or not complete else
                  "PASSED" if adj[s]<=.05 and guards[s] else "FAILED") for s in raw}
    return dict(evaluable=len(lookup),cells=summaries,P1=p1,P2=p2,ordinary_controls=controls,
                secondary_undotted=secondary,raw_p=raw,adjusted_p=adj,verdicts=verdict)


def same(actual, expected, path="report"):
    if isinstance(expected,dict):
        expect(isinstance(actual,dict) and set(actual)==set(expected), path+" fields")
        for key in expected:
            same(actual[key],expected[key],path+"/"+key)
    elif isinstance(expected,list):
        expect(isinstance(actual,list) and len(actual)==len(expected), path+" length")
        for i,(a,b) in enumerate(zip(actual,expected)):
            same(a,b,path+"/"+str(i))
    elif type(expected) is float:
        expect(type(actual) in (float,int) and math.isclose(actual,expected,rel_tol=2e-12,
               abs_tol=1e-14 if "/wilson95/" in path else 0),path+" numerical difference")
    else:
        expect(actual==expected,path+" difference")
