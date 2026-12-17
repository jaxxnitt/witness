"""The quality gate. The bar is perfection: every real bug caught, with proof, and zero false alarms, on every suite.

  python eval/proofs/gate.py check [SUITE ...] [--use SUITE=dir1+dir2]   score and fail on any breach (exit 1)
  python eval/proofs/gate.py run SUITE --out DIR [--only thefuck:21-21 ...]   review a suite's cases with frozen code
  python eval/proofs/gate.py accept SUITE DIR [DIR ...]                  make DIRs the suite's result, raise the bar
  python eval/proofs/gate.py init-bar                                    write the bar from the accepted results
  python eval/proofs/gate.py selftest                                    check the gate's own rules

Suites live in suites.json, the bar in bar.json. A suite fails when:
  - a case has no result, or its review errored;
  - Witness posts a bug on a correct fix that is not audited as a real upstream bug (northstar.AUDITED). Audit it
    against upstream and add it there if it is real; otherwise it is a false alarm to fix;
  - Witness misses any bug in it. The message says when the miss is also a regression (bar.json lists the bugs
    Witness has caught before) or a bug the best model reviewing alone catches (the suite's baseline): those are the
    worst misses, but every miss fails;
  - its results come from different versions of the reviewer code.
It warns when a run costs or takes much more than the bar, and when a suite is "seen" (Witness was tuned on it, so
its score is no evidence about bugs Witness has never met: only a new suite is).
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import northstar as N  # noqa: E402

SUITES = os.path.join(HERE, "suites.json")
BAR = os.path.join(HERE, "bar.json")
SLACK = 1.25  # cost and time may grow this much over the bar before the gate warns


def load(path, default=None):
    return json.load(open(path)) if os.path.exists(path) else default


def save(path, obj):
    open(path, "w").write(json.dumps(obj, indent=1, sort_keys=False) + "\n")


def expand(specs):
    out = []
    for spec in specs:
        proj, rng = spec.split(":")
        lo, hi = map(int, rng.split("-"))
        out += ["%s-%d" % (proj, n) for n in range(lo, hi + 1)]
    return out


def records(dirs):
    """{case: record}, later folders overriding earlier ones."""
    out = {}
    for d in dirs:
        for f in sorted(glob.glob(os.path.join(HERE, d, "*.json"))):
            r = json.load(open(f))
            r["_dir"] = d
            out[r["case"]] = r
    return out


def truth(r):
    return {t.split("::")[-1] for t in r.get("truth", [])}


def evaluate(name, suite, bar, dirs=None):
    """(fails, warns, stats) for one suite."""
    dirs = dirs or suite["witness"]
    recs = records(dirs)
    base = records([suite["baseline"]]) if suite.get("baseline") else {}
    fails, warns = [], []
    caught, scored, costs, secs, codes, best = [], [], [], [], {}, []
    for case in expand(suite["cases"]):
        r = recs.get(case)
        if r is None:
            fails.append("%s: no result in %s" % (case, "+".join(dirs)))
            continue
        if r.get("error") or (r.get("bug") or {}).get("error") or (r.get("clean") or {}).get("error"):
            fails.append("%s: review errored (%s): %s" % (case, r["_dir"], str(
                r.get("error") or (r.get("bug") or {}).get("error") or (r.get("clean") or {}).get("error"))[:160]))
            continue
        t = truth(r)
        if not t:  # the fix is outside any function: nothing to score
            continue
        scored.append(case)
        codes.setdefault(r.get("code") or "unknown", []).append(case)
        bug, clean = r.get("bug") or {}, r.get("clean") or {}
        if any(N.on(x["function"], t) for x in N.flagged(bug)):
            caught.append(case)
        for x in N.flagged(clean):
            if (case, x["function"]) not in N.AUDITED:
                fails.append("%s: bug posted on the correct fix, not audited: %s: %s" % (
                    case, x["function"], (x.get("judge") or {}).get("why", "")[:200]))
        # a red or orange question on the correct fix is what a reviewer sees as an alarm, proven bug or not
        for body in (x.get("body") or "" for x in clean.get("inline") or []):
            for line in body.splitlines():
                if line.startswith(("\U0001f534", "\U0001f7e0")) and "Proven bug" not in line \
                        and (case, line[2:62].strip()) not in N.AUDITED_QUESTIONS:
                    fails.append("%s: alarm on the correct fix: %s" % (case, line[:160]))
        secs.append((bug.get("seconds") or 0) + (clean.get("seconds") or 0))
        if "cost" in bug or "cost" in clean:
            costs.append((bug.get("cost") or 0) + (clean.get("cost") or 0))
        b = base.get(case)
        if b and any(N.on(x.get("function"), t) for x in (b.get("bug") or {}).get("bugs") or []):
            best.append(case)
    before = set((bar or {}).get("must_catch", []))
    for case in scored:
        if case not in caught:
            tags = [t for t, on in (("regression: caught before", case in before),
                                    ("the best model alone catches it", case in best)) if on]
            fails.append("%s: missed%s" % (case, " (%s)" % ", ".join(tags) if tags else ""))
    known = {c: v for c, v in codes.items() if c != "unknown"}
    if len(known) > 1:
        fails.append("results come from %d code versions: %s" % (
            len(known), "; ".join("%s: %s" % (c, ",".join(v[:4]) + ("..." if len(v) > 4 else "")) for c, v in known.items())))
    if "unknown" in codes:
        warns.append("%d results predate code fingerprints, so mixed code can't be ruled out" % len(codes["unknown"]))
    med = sorted(secs)[len(secs) // 2] if secs else 0
    mean_cost = sum(costs) / len(costs) if costs else None
    if bar and bar.get("seconds_median") and med > SLACK * bar["seconds_median"]:
        warns.append("median %.0fs per case, bar %.0fs" % (med, bar["seconds_median"]))
    if bar and bar.get("cost_mean") and mean_cost is not None and mean_cost > SLACK * bar["cost_mean"]:
        warns.append("mean $%.3f per case, bar $%.3f" % (mean_cost, bar["cost_mean"]))
    if suite.get("seen"):
        warns.append("seen suite: Witness was tuned on it, so this score says little about new bugs")
    stats = {"scored": len(scored), "caught": caught, "best": len(best), "seconds_median": med,
             "cost_mean": mean_cost}
    return fails, warns, stats


def check(a):
    suites = load(SUITES)["suites"]
    bar = load(BAR, {})
    use = dict(u.split("=", 1) for u in a.use or [])
    names = a.suites or list(suites)
    bad = 0
    for name in names:
        dirs = use[name].split("+") if name in use else None
        fails, warns, s = evaluate(name, suites[name], bar.get(name), dirs)
        cost = "" if s["cost_mean"] is None else ", $%.3f a case" % s["cost_mean"]
        print("%s %s: caught %d/%d, bar %d/%d (best model alone %d), median %.0fs a case%s" % (
            "FAIL" if fails else "pass", name, len(s["caught"]), s["scored"], s["scored"], s["scored"], s["best"], s["seconds_median"], cost))
        for f in fails:
            print("  FAIL  " + f)
        for w in warns:
            print("  warn  " + w)
        bad += bool(fails)
    if all(suites[n].get("seen") for n in names):
        print("\nnote: every suite checked is seen; a claim about new bugs needs a new suite (seen: false)")
    print("\n%s: %d of %d suites below the bar" % ("GATE FAILED" if bad else "gate passed", bad, len(names)))
    return 1 if bad else 0


def run(a):
    """Review a suite's cases into eval/proofs/OUT with a frozen copy of the reviewer code."""
    suites = load(SUITES)["suites"]
    suite = suites[a.suite]
    for k in ("WITNESS_PYTHON",):
        if k not in os.environ:
            print("gate: set %s to a Python that can import the suite's projects" % k, file=sys.stderr)
            return 2
    frozen = tempfile.mkdtemp(prefix="witness-frozen-")
    shutil.copytree(os.path.join(HERE, "..", "..", "tools"), os.path.join(frozen, "tools"))
    env = dict(os.environ, WITNESS_TOOLS=os.path.join(frozen, "tools"))
    cmd = [sys.executable, os.path.join(HERE, "bench.py"), "--bugsinpy", a.bugsinpy, "--work", a.work,
           "--cases"] + (a.only or suite["cases"]) + ["--judge", "--out", a.out, "--jobs", str(a.jobs)]
    print("gate: frozen code in %s" % frozen, file=sys.stderr)
    return subprocess.call(cmd, env=env)


def init_bar(a):
    suites = load(SUITES)["suites"]
    bar = load(BAR, {})
    for name, suite in suites.items():
        _, _, s = evaluate(name, suite, None)
        old = bar.get(name, {})
        bar[name] = {"must_catch": sorted(set(old.get("must_catch", [])) | set(s["caught"])),
                     "seconds_median": s["seconds_median"] or old.get("seconds_median"),
                     "cost_mean": s["cost_mean"] if s["cost_mean"] is not None else old.get("cost_mean")}
    save(BAR, bar)
    print("gate: bar written for %s" % ", ".join(suites))
    return 0


def accept(a):
    """Make DIRs the suite's result and raise its bar, only if the suite passes with them (or --force)."""
    data = load(SUITES)
    bar = load(BAR, {})
    suite = data["suites"][a.suite]
    fails, _, s = evaluate(a.suite, suite, bar.get(a.suite), a.dirs)
    if fails and not a.force:
        print("gate: %s does not pass with %s, not accepted:" % (a.suite, "+".join(a.dirs)))
        for f in fails:
            print("  FAIL  " + f)
        return 1
    suite["witness"] = a.dirs
    save(SUITES, data)
    old = bar.get(a.suite, {})
    bar[a.suite] = {"must_catch": sorted(set(old.get("must_catch", [])) | set(s["caught"])),
                    "seconds_median": s["seconds_median"],
                    "cost_mean": s["cost_mean"] if s["cost_mean"] is not None else old.get("cost_mean")}
    save(BAR, bar)
    print("gate: %s now uses %s; bar: catches %d" % (a.suite, "+".join(a.dirs), len(bar[a.suite]["must_catch"])))
    return 0


def selftest(a=None):
    """Each rule of the gate fires on a made-up suite built to break it, and a clean suite passes."""
    tmp = tempfile.mkdtemp(prefix="witness-gate-test-")

    def rec(d, case, caught=True, clean_bug=None, code="c1", error=None):
        os.makedirs(os.path.join(tmp, d), exist_ok=True)
        fn = "f_" + case.replace("-", "_")
        r = {"case": case, "truth": ["m.py::" + fn], "code": code,
             "bug": {"diffs": [{"function": fn, "judge": {"verdict": "bug" if caught else "intended"}}], "seconds": 10},
             "clean": {"diffs": [{"function": clean_bug, "judge": {"verdict": "bug", "why": "x"}}] if clean_bug else [],
                       "seconds": 10}}
        if error:
            r = {"case": case, "error": error}
        save(os.path.join(tmp, d, case + ".json"), r)

    def base(d, case, caught):
        os.makedirs(os.path.join(tmp, d), exist_ok=True)
        fn = "f_" + case.replace("-", "_")
        save(os.path.join(tmp, d, case + ".json"), {"case": case, "bug": {"bugs": [{"function": fn}] if caught else []}})

    for n in (1, 2, 3):
        base("B", "p-%d" % n, n != 3)
    suite = {"cases": ["p:1-3"], "baseline": os.path.join(tmp, "B")}
    for n in (1, 2, 3):
        rec("ok", "p-%d" % n)
    rec("miss", "p-1"), rec("miss", "p-2", caught=False), rec("miss", "p-3")
    rec("fa", "p-1"), rec("fa", "p-2"), rec("fa", "p-3", clean_bug="other")
    rec("mixed", "p-1"), rec("mixed", "p-2", code="c2"), rec("mixed", "p-3")
    rec("err", "p-1"), rec("err", "p-2"), rec("err", "p-3", error="boom")
    rec("gap", "p-1"), rec("gap", "p-2")
    rec("reg", "p-1"), rec("reg", "p-2"), rec("reg", "p-3", caught=False)
    rec("plain", "p-1"), rec("plain", "p-2"), rec("plain", "p-3", caught=False)  # nobody caught p-3 before
    want = {"ok": None, "miss": "p-2: missed (the best model alone", "fa": "not audited", "mixed": "code versions",
            "err": "errored", "gap": "no result", "reg": "regression", "plain": "p-3: missed"}
    ok = True
    for d, needle in want.items():
        fails, _, _ = evaluate("t", suite, {} if d == "plain" else {"must_catch": ["p-3"]}, [os.path.join(tmp, d)])
        good = (not fails) if needle is None else any(needle in f for f in fails)
        ok &= good
        print("%s %-6s %s" % ("ok  " if good else "BAD ", d, fails or "passes"))
    shutil.rmtree(tmp, ignore_errors=True)
    print("selftest %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("suites", nargs="*")
    c.add_argument("--use", action="append", help="SUITE=dir1+dir2: score these results instead of the accepted ones")
    r = sub.add_parser("run")
    r.add_argument("suite")
    r.add_argument("--out", required=True)
    r.add_argument("--only", nargs="+", help="project:first-last, a subset of the suite's cases")
    r.add_argument("--jobs", type=int, default=4, help="cases reviewed at once (each in its own clone)")
    r.add_argument("--bugsinpy", default=os.environ.get("BUGSINPY", ""))
    r.add_argument("--work", default=os.environ.get("WITNESS_WORK", ""))
    x = sub.add_parser("accept")
    x.add_argument("suite")
    x.add_argument("dirs", nargs="+")
    x.add_argument("--force", action="store_true")
    sub.add_parser("init-bar")
    sub.add_parser("selftest")
    a = ap.parse_args()
    return {"check": check, "run": run, "accept": accept, "init-bar": init_bar, "selftest": selftest}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
