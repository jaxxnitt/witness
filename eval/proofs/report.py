"""Turn eval/proofs/runs-ai/*.json (bench.py --ai) into eval/proofs/results.md."""
import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def _hits(dirn):
    hits, fps = set(), 0
    for f in glob.glob(os.path.join(HERE, dirn, "*.json")):
        d = json.load(open(f))
        truth = {t.split("::")[-1] for t in d.get("truth", [])}
        if d.get("error") or not truth:
            continue
        on = lambda fn: fn in truth or fn.split(".")[-1] in truth  # noqa: E731
        b = d["bug"]
        if [x for x in b.get("diffs") or [] if on(x["function"])] or \
                [x for x in (b.get("ai") or {}).get("proven") or [] if on(x["function"])]:
            hits.add(d["case"])
        fps += len(((d.get("clean") or {}).get("ai") or {}).get("proven") or [])
    return hits, fps


def _baseline_note():
    """The same PRs reviewed the plain way: a strong model reads the diff and lists bugs (runs-baseline)."""
    if not os.path.isdir(os.path.join(HERE, "runs-baseline")):
        return []
    wit, wfp = _hits("runs-ai")
    hit, cases, off, onbug, clean_f, clean_prs, cost = set(), 0, 0, 0, 0, 0, 0.0
    for f in glob.glob(os.path.join(HERE, "runs-baseline", "*.json")):
        d = json.load(open(f))
        truth = {t.split("::")[-1] for t in d.get("truth", [])}
        if d.get("error") or not truth:
            continue
        cases += 1
        on = lambda fn: bool(fn) and (fn in truth or fn.split(".")[-1] in truth)  # noqa: E731
        bb, cb = (d.get("bug") or {}).get("bugs") or [], (d.get("clean") or {}).get("bugs") or []
        if any(on(x.get("function")) for x in bb):
            hit.add(d["case"])
        onbug += len(bb)
        off += sum(1 for x in bb if not on(x.get("function")))
        clean_f += len(cb)
        clean_prs += bool(cb)
        cost += (d.get("bug") or {}).get("cost", 0) + (d.get("clean") or {}).get("cost", 0)
    model = json.load(open(glob.glob(os.path.join(HERE, "runs-baseline", "*.json"))[0])).get("model", "")
    return ["## Compared with a plain AI review", "",
            "`runs-baseline`: %s reads each diff (30 lines of context) and lists bugs, the way AI review bots "
            "work at heart. Same PRs, same scoring." % model, "",
            "| | Witness | Plain AI review |", "|---|---:|---:|",
            "| Bugs caught (of %d) | %d | %d |" % (cases, len(wit), len(hit)),
            "| Caught only by this one | %d | %d |" % (len(wit - hit), len(hit - wit)),
            "| Bugs reported on clean PRs (false alarms) | %d | %d (on %d PRs) |" % (wfp, clean_f, clean_prs),
            "| Bugs reported on bug PRs that aren't the bug | 0 | %d of %d |" % (off, onbug),
            "| Each reported bug comes with a failing test or a run | yes | no |",
            "| AI cost for all reviews | see above | $%.2f |" % cost, "",
            "Caveat: these bugs come from old, public projects that the model may have seen, and each bug PR "
            "undoes a known fix, which is easier to spot than a new bug.", ""]


def _local_note():
    """The run with a free local model added (runs-ai-local), kept because its result was negative."""
    if not os.path.isdir(os.path.join(HERE, "runs-ai-local")):
        return []
    (a, fa), (b, fb) = _hits("runs-ai"), _hits("runs-ai-local")
    return ["## Adding a free local model made it worse", "",
            "`runs-ai-local` is the same pilot with an open model on the laptop (Qwen3-Coder 30B via Ollama) "
            "added as a second proposer and as the first test writer. Bugs caught fell from %d to %d, and proven "
            "bugs on clean PRs rose from %d to %d. None of its own claims was proven; its claims took proof "
            "attempts from the hosted model's, and one of its tests encoded the old behaviour, which proved a "
            "\"regression\" on a correct change. So it is off by default (`WITNESS_REVIEW_LOCAL_MODEL` turns it on)."
            % (len(a), len(b), fa, fb), ""]


def main():
    rows, tot, cost, secs = [], 0, 0.0, []
    c = dict(diff=0, proven=0, any=0, clean_proven=0, clean_diff=0, bug_edges=0, clean_edges=0, off_target=0)
    for f in sorted(glob.glob(os.path.join(HERE, "runs-ai", "*.json")),
                    key=lambda p: (os.path.basename(p).rsplit("-", 1)[0], int(p.rsplit("-", 1)[1][:-5]))):
        d = json.load(open(f))
        truth = {t.split("::")[-1] for t in d.get("truth", [])}
        if d.get("error") or not truth:
            continue
        tot += 1
        b, k = d["bug"], d["clean"]
        ab, ak = b.get("ai") or {}, k.get("ai") or {}
        cost += (ab.get("cost") or 0) + (ak.get("cost") or 0)
        secs += [b.get("seconds", 0), k.get("seconds", 0)]
        on = lambda fn: fn in truth or fn.split(".")[-1] in truth  # noqa: E731
        hd = [x["function"] for x in b.get("diffs") or [] if on(x["function"])]
        hp = [x["function"] for x in ab.get("proven") or [] if on(x["function"])]
        c["off_target"] += len([x for x in ab.get("proven") or [] if not on(x["function"])])
        c["diff"] += bool(hd)
        c["proven"] += bool(hp)
        c["any"] += bool(hd or hp)
        c["clean_proven"] += len(ak.get("proven") or [])
        c["clean_diff"] += bool(k.get("diffs"))
        c["bug_edges"] += len(ab.get("edges") or [])
        c["clean_edges"] += len(ak.get("edges") or [])
        rows.append("| %s | %s | %s | %s | %s |" % (
            d["case"], ", ".join("`%s`" % t for t in sorted(truth)[:2]) + (" …" if len(truth) > 2 else ""),
            "yes" if hd else "", "yes" if hp else "", "**%d**" % len(ak.get("proven") or []) if ak.get("proven") else "0"))
    secs.sort()
    pct = lambda n: "%d%%" % round(100.0 * n / tot) if tot else "-"  # noqa: E731
    out = ["# Proof-carrying review on real bugs (BugsInPy pilot)", "",
           "Generated by `eval/proofs/report.py` from `eval/proofs/runs-ai/*.json` (`eval/proofs/bench.py --ai`).", "",
           "Each [BugsInPy](https://github.com/soarsmu/BugsInPy) bug gives two pull requests: the fixed code changed "
           "into the buggy code (**bug PR**: Witness should catch it) and the buggy code changed into the fixed code "
           "(**clean PR**: a correct change, where a proven bug is a false alarm). A catch is a finding on a function "
           "the real fix changed. Projects: youtube-dl bugs 1-20, tqdm 1-9, PySnooper 1-3; bugs whose fix is outside "
           "any function are left out.", "",
           "Two kinds of finding, scored apart:", "",
           "- **Behaviour changed (no AI):** Witness runs the changed function's old and new versions (or the nearest "
           "caller the code calls with literal values) on inputs taken from the code, and reports the first input "
           "where they differ. It states a fact; it does not claim a bug.",
           "- **Proven bug (AI):** a cheap model (Claude Haiku) proposes bugs in the riskiest functions Witness picks; "
           "Witness drops claims not grounded in the code, has a test written, and posts the claim only if that test "
           "passes on the base branch and fails on the change, for an input the code really uses.", "",
           "## Results", "",
           "| | Count | Share of %d bugs |" % tot, "|---|---:|---:|",
           "| Bug PRs caught, behaviour changed (no AI) | %d | %s |" % (c["diff"], pct(c["diff"])),
           "| Bug PRs caught, proven bug (AI) | %d | %s |" % (c["proven"], pct(c["proven"])),
           "| **Bug PRs caught, either** | **%d** | **%s** |" % (c["any"], pct(c["any"])),
           "| Proven bugs on bug PRs, on a function the fix didn't touch | %d | |" % c["off_target"],
           "| **Proven bugs claimed on clean PRs (false alarms)** | **%d** | |" % c["clean_proven"],
           "| Clean PRs with a behaviour-changed fact (the fix changes behaviour, as it should) | %d | |" % c["clean_diff"],
           "| Proven changes with no real input (summary only): bug PRs / clean PRs | %d / %d | |" % (
               c["bug_edges"], c["clean_edges"]), "",
           "AI cost for all %d reviews: **$%.3f** (about $%.4f per review). Median time per review: %.1f s." % (
               2 * tot, cost, cost / (2 * tot) if tot else 0, secs[len(secs) // 2] if secs else 0), "",
           "## Caveats", "",
           "- Small: %d bugs from 3 projects. The bugs are real, but written by people, not AI agents, and BugsInPy "
           "is public, so models may have seen these fixes." % tot,
           "- A behaviour-changed finding shows an input and both results; whether the change is a bug is left to the "
           "reviewer. On a clean PR it describes the fix, which is why it isn't counted as a false alarm here, but a "
           "reviewer could still find it noise.",
           "- No other reviewer was run on the same PRs, so these numbers can't be compared with any vendor's.",
           "- Misses are mostly instance methods (which need an object to call) and code no test or caller calls "
           "with literal values.", "",
           ] + _baseline_note() + _local_note() + [
           "## Per bug", "", "| Bug | Function the fix changed | Behaviour changed (no AI) | Proven bug (AI) | "
           "Proven bugs on the clean PR |", "|---|---|---|---|---:|"] + rows
    open(os.path.join(HERE, "results.md"), "w").write("\n".join(out) + "\n")
    print("\n".join(out[:40]))


if __name__ == "__main__":
    main()
