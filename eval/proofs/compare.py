"""Score model baselines (m:<dir>) and Witness runs (w:<dir>) on the same bugs: caught, correct fixes with a red or
orange alarm, cost per case. Usage: python eval/proofs/compare.py [--common] "label=m:dir" "label=w:dir" ...
--common: score only the bugs every listed run has, so all rows share one denominator."""
import json, glob, os, sys, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import northstar as N
P = os.path.dirname(os.path.abspath(__file__))
ONLY = None


def rows_of(d):
    fs = glob.glob(os.path.join(P, d, "*.json"))
    return [json.load(open(f)) for f in fs if ONLY is None or os.path.basename(f) in ONLY]


def model(d):
    rows = rows_of(d)
    cases = [r for r in rows if r.get("truth")]
    t = lambda r: {x.split("::")[-1] for x in r["truth"]}
    caught = sum(1 for r in cases if any(N.on(b.get("function") or "", t(r)) for b in (r.get("bug") or {}).get("bugs") or []))
    alarms = sum(1 for r in cases if (r.get("clean") or {}).get("bugs"))
    cost = sum(((r.get("bug") or {}).get("cost") or 0) + ((r.get("clean") or {}).get("cost") or 0) for r in cases) / max(1, len(cases))
    return caught, len(cases), alarms, cost
def witness(d):
    rows = rows_of(d)
    cases = [r for r in rows if r.get("truth") and not r.get("error")]
    t = lambda r: {x.split("::")[-1] for x in r["truth"]}
    caught = sum(1 for r in cases if any(N.on(x["function"], t(r)) for x in N.flagged(r.get("bug") or {})))
    # the same rule as a model's: a fix counts as flagged if Witness claimed any bug on it (a finding it would post as a
    # bug, or a red or orange line comment), not only line comments
    alarms = sum(1 for r in cases if N.flagged(r.get("clean") or {}) or
                 any(re.search("🔴|🟠", c.get("body", "")) for c in (r.get("clean") or {}).get("inline") or []))
    cost = sum(((r.get("bug") or {}).get("cost") or 0) + ((r.get("clean") or {}).get("cost") or 0) for r in cases) / max(1, len(cases))
    return caught, len(cases), alarms, cost
args = [a for a in sys.argv[1:] if a != "--common"]
if "--common" in sys.argv:
    sets = []
    for a in args:
        d = os.path.join(P, a.split("=")[1][2:])
        sets.append({os.path.basename(f) for f in glob.glob(os.path.join(d, "*.json"))
                     if (lambda r: r.get("truth") and not r.get("error"))(json.load(open(f)))})
    ONLY = set.intersection(*sets) if sets else set()
for label, fn, d in [(a.split("=")[0], model if a.split("=")[1].startswith("m:") else witness, a.split("=")[1][2:]) for a in args]:
    if not os.path.isdir(os.path.join(P, d)):
        print(label, "missing", d, "(download the runs: python eval/proofs/fetch.py)"); continue
    c, n, al, cost = fn(d)
    print("%-28s caught %2d/%-2d  fixes with alarms %2d/%-2d  $%.2f/case" % (label, c, n, al, n, cost))
