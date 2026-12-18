"""Score model baselines (m:<dir>) and Witness runs (w:<dir>) on the same bugs: caught, correct fixes with a red or
orange alarm, cost per case. Usage: python eval/proofs/compare.py "label=m:dir" "label=w:dir" ..."""
import json, glob, os, sys, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import northstar as N
P = os.path.dirname(os.path.abspath(__file__))
def model(d):
    rows = [json.load(open(f)) for f in glob.glob(os.path.join(P, d, "*.json"))]
    cases = [r for r in rows if r.get("truth")]
    t = lambda r: {x.split("::")[-1] for x in r["truth"]}
    caught = sum(1 for r in cases if any(N.on(b.get("function") or "", t(r)) for b in (r.get("bug") or {}).get("bugs") or []))
    alarms = sum(1 for r in cases if (r.get("clean") or {}).get("bugs"))
    cost = sum(((r.get("bug") or {}).get("cost") or 0) + ((r.get("clean") or {}).get("cost") or 0) for r in cases) / max(1, len(cases))
    return caught, len(cases), alarms, cost
def witness(d):
    rows = [json.load(open(f)) for f in glob.glob(os.path.join(P, d, "*.json"))]
    cases = [r for r in rows if r.get("truth") and not r.get("error")]
    t = lambda r: {x.split("::")[-1] for x in r["truth"]}
    caught = sum(1 for r in cases if any(N.on(x["function"], t(r)) for x in N.flagged(r.get("bug") or {})))
    alarms = sum(1 for r in cases if any(re.search("🔴|🟠", c.get("body", "")) for c in (r.get("clean") or {}).get("inline") or []))
    cost = sum(((r.get("bug") or {}).get("cost") or 0) + ((r.get("clean") or {}).get("cost") or 0) for r in cases) / max(1, len(cases))
    return caught, len(cases), alarms, cost
for label, fn, d in [(a.split("=")[0], model if a.split("=")[1].startswith("m:") else witness, a.split("=")[1][2:]) for a in sys.argv[1:]]:
    if not os.path.isdir(os.path.join(P, d)):
        print(label, "missing", d); continue
    c, n, al, cost = fn(d)
    print("%-28s caught %2d/%-2d  fixes with alarms %2d/%-2d  $%.2f/case" % (label, c, n, al, n, cost))
