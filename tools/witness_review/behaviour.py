"""Behaviour map: what a codebase must do, read from its tests.

Tag a test with the behaviour it pins down, in a comment directly above it (any language):

    # behaviour: Checkout > Discounts | A discount code can't push the total below zero
    // behaviour: Auth > Sessions | An expired session is rejected

or, in Python, with a pytest marker:

    @pytest.mark.behaviour("Checkout > Discounts", "A discount code can't push the total below zero")

`witness-review map` prints every behaviour grouped by feature, and the tests no behaviour describes yet.
Tags are plain comments, so tests need nothing from Witness to run.
"""
import argparse
import ast
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import textwrap
import time

from . import blocks
from . import langs as L

SKIP_DIRS = {".git", "node_modules", "build", "target", "dist", ".venv", "venv", "__pycache__", ".gradle", ".idea",
             ".next", "out", "coverage", ".tox", ".mypy_cache", ".pytest_cache", "vendor", ".witness"}
MAX_BYTES = 1_000_000

COMMENT_LINE = re.compile(r"^\s*(#|//|/\*|\*|--|;)")
TAG = re.compile(r"^\s*(?:#+|//+|/\*+|\*+|--|;+)\s*behaviou?r\s*:\s*(?P<spec>.+?)\s*(?:\*/)?\s*$", re.I)
MARKER = re.compile(r"@pytest\.mark\.behaviou?r\(\s*(['\"])(?P<feature>.+?)\1\s*,\s*(['\"])(?P<claim>.+?)\3\s*\)", re.S)
FEATURE_SPLIT = re.compile(r"\s*(?:>|›|»)\s*")
RULE_TEST = re.compile(r"@given\b|@hypothesis\.|\bfc\.(assert|property|asyncProperty)\b|\bproptest!|\bquickcheck\b|"
                       r"@Property\b|@ForAll\b|\bforAll\s*\(|\brapid\.Check\b|\bgopter\b|\bprop_\w+\s*\(")
ASSERT_START = re.compile(r"^\s*(assert\b|self\.assert\w*\(|self\.fail\(|assert\w*!\(|(await\s+)?expect\(|assert\.\w+\(|"
                          r"require\.\w+\(|Assert\.\w+\(|Assertions\.\w+\(|assert[A-Z]\w*\(|XCTAssert\w*\(|"
                          r"with\s+pytest\.raises\b|with\s+self\.assertRaises\b|pytest\.raises\()")
ASSERT_ANY = re.compile(r"\bt\.(Error|Errorf|Fatal|Fatalf|Fail|FailNow)\(")
UNGROUPED = "Ungrouped"


def parse_spec(spec):
    """'Checkout > Discounts | claim' -> (['Checkout', 'Discounts'], 'claim')."""
    if "|" in spec:
        feature, claim = spec.split("|", 1)
        path = [p for p in FEATURE_SPLIT.split(feature.strip()) if p]
    else:
        path, claim = [], spec
    return (path or [UNGROUPED]), claim.strip()


def parametrize_rows(header):
    """Rows in pytest.mark.parametrize decorators (multiplied), 1 if none or unreadable."""
    if "parametrize" not in (header or ""):
        return 1
    try:
        tree = ast.parse(textwrap.dedent(header).rstrip() + " pass\n")
    except SyntaxError:
        return 1
    rows = 1
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "parametrize" and len(node.args) >= 2:
            if isinstance(node.args[1], (ast.List, ast.Tuple)):
                rows *= max(1, len(node.args[1].elts))
    return rows


def checks_of(f):
    """(generated, cases): whether the test runs on generated inputs, and how many cases it checks."""
    text = f.text or ""
    if RULE_TEST.search(text):
        return True, 0
    body = text[len(getattr(f, "header", "") or ""):]
    asserts = sum(1 for line in body.splitlines() if ASSERT_START.match(line) or ASSERT_ANY.search(line))
    return False, max(1, asserts) * parametrize_rows(getattr(f, "header", ""))


def strength(tests):
    """How strongly a behaviour is checked, from the tests that check it (skipped tests check nothing)."""
    live = [t for t in tests if not t["skipped"]]
    if not live:
        return {"level": "none", "cases": 0, "label": "not checked"}
    if any(t["generated"] for t in live):
        return {"level": "many", "cases": None, "label": "many inputs"}
    n = sum(t["cases"] for t in live)
    return {"level": "one" if n == 1 else "few", "cases": n, "label": _n(n, "case")}


def list_files(root):
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard"],
                             capture_output=True, text=True, check=True).stdout
        return [p for p in out.splitlines() if p and not (set(p.split("/")[:-1]) & SKIP_DIRS)]
    except (subprocess.CalledProcessError, FileNotFoundError):
        files = []
        for d, ds, fs in os.walk(root):
            ds[:] = [x for x in ds if x not in SKIP_DIRS]
            files += [os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/") for f in fs]
        return files


def read(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return None


def tags_above(lines, start):
    """Tags in the run of comment lines directly above a 1-based line (no blank line in between)."""
    found, i = [], start - 2
    while i >= 0 and (COMMENT_LINE.match(lines[i]) or RUST_ATTR.match(lines[i])):
        m = TAG.match(lines[i])
        if m:
            found.append((i + 1, m.group("spec")))
        i -= 1
    return list(reversed(found))


GO_TEST = re.compile(r"(Test|Fuzz)([A-Z0-9_]|$)")
RUST_TEST_ATTR = re.compile(r"^\s*#\[\s*(\w+::)*(test|rstest|test_case|quickcheck|proptest)\b")
RUST_ATTR = re.compile(r"^\s*#\[")


def is_test(f, lines, lang):
    """The block parser's test flag, tightened for Go (only TestXxx/FuzzXxx run) and widened for Rust
    (#[tokio::test], #[rstest] ... sit above the function, outside its node)."""
    name = f.qual.split(".")[-1]
    if lang == "go":
        return bool(GO_TEST.match(name)) and not getattr(f, "in_class", False)
    if lang == "rust":
        i = f.start - 2
        while i >= 0 and (RUST_ATTR.match(lines[i]) or COMMENT_LINE.match(lines[i])):
            if RUST_TEST_ATTR.match(lines[i]):
                return True
            i -= 1
    return bool(getattr(f, "is_test", False))


def scan_file(path, source):
    """(tests, tagged, orphan_tags) for one test file."""
    mod = blocks.parse(path, source)
    lines = source.splitlines()
    tests = [f for f in mod.functions if is_test(f, lines, mod.lang)]
    tagged, used = [], set()
    for f in tests:
        specs = tags_above(lines, f.start)
        # tags inside the test's own header (decorators, annotations) or a JS test's leading comments
        for n in range(f.start, min(f.start + 3, len(lines) + 1)):
            m = TAG.match(lines[n - 1])
            if m and (n, m.group("spec")) not in specs:
                specs.append((n, m.group("spec")))
        used.update(n for n, _ in specs)
        entries = [parse_spec(s) for _, s in specs]
        for m in MARKER.finditer(getattr(f, "header", "") or ""):
            entries.append(([p for p in FEATURE_SPLIT.split(m.group("feature").strip()) if p] or [UNGROUPED],
                            m.group("claim").strip()))
        generated, cases = checks_of(f)
        test = {"path": path, "line": f.start, "name": f.qual, "skipped": bool(getattr(f, "skipped", False)),
                "generated": generated, "cases": cases}
        for feature, claim in entries:
            tagged.append({"feature": feature, "claim": claim, "test": test})
        test["mapped"] = bool(entries)
    orphans = [{"path": path, "line": i + 1, "spec": TAG.match(l).group("spec")}
               for i, l in enumerate(lines) if TAG.match(l) and (i + 1) not in used]
    return tests, tagged, orphans


def build_map(root):
    behaviours, tests_all, orphans, unparsed = {}, [], [], []
    for p in sorted(list_files(root)):
        if not (L.is_test_path(p) and L.language_of(p)):
            continue
        src = read(os.path.join(root, p))
        if src is None:
            continue
        if L.parser_for(L.language_of(p)) is None:
            unparsed.append(p)
            continue
        tests, tagged, orph = scan_file(p, src)
        orphans += orph
        file_tests = {}
        for t in tagged:
            key = (tuple(t["feature"]), t["claim"].lower())
            b = behaviours.setdefault(key, {"feature": t["feature"], "claim": t["claim"], "tests": []})
            b["tests"].append({k: v for k, v in t["test"].items() if k != "mapped"})
            file_tests[(t["test"]["path"], t["test"]["line"], t["test"]["name"])] = t["test"]
        for f in tests:
            k = (p, f.start, f.qual)
            tests_all.append(file_tests.get(k) or {"path": p, "line": f.start, "name": f.qual,
                                                    "skipped": bool(getattr(f, "skipped", False)), "mapped": False})
    lockinfo = attach_lock(behaviours, root)
    blist = sorted(behaviours.values(), key=lambda b: ([x.lower() for x in b["feature"]], b["claim"].lower()))
    for b in blist:
        b["skippedOnly"] = all(t["skipped"] for t in b["tests"])
        b["strength"] = strength(b["tests"])
    mapped = sum(1 for t in tests_all if t.get("mapped"))
    unmapped = [{k: v for k, v in t.items() if k != "mapped"} for t in tests_all if not t.get("mapped")]
    features = sorted({b["feature"][0] for b in blist}, key=str.lower)
    m = {
        "schema": "witness-behaviours/1",
        "root": os.path.abspath(root),
        "stats": {"behaviours": len(blist), "features": len(features), "tests": len(tests_all),
                  "mappedTests": mapped, "unmappedTests": len(unmapped),
                  "manyInputs": sum(b["strength"]["level"] == "many" for b in blist),
                  "oneCase": sum(b["strength"]["level"] == "one" for b in blist),
                  "notChecked": sum(b["strength"]["level"] == "none" for b in blist)},
        "behaviours": blist,
        "unmapped": unmapped,
        "orphanTags": orphans,
        "unparsedFiles": unparsed,
    }
    if lockinfo:
        m["lock"] = lockinfo
        s = m["stats"]
        lv = [b.get("lock") for b in blist]
        s.update(approved=lv.count("approved"), proposed=lv.count("proposed"), changed=lv.count("changed"),
                 sealedTests=sum(1 for b in blist for t in b["tests"] if t.get("sealed")))
    attach_measured(m, root)
    return m


def attach_lock(behaviours, root):
    """Mark each behaviour approved, proposed (not approved yet) or changed (since approval), and add the sealed
    tests: they aren't in the repository any more, but they still check their behaviour."""
    from . import lock as K
    if not os.path.exists(K.lock_path(root)):
        return None
    st = K.status(root)
    if st["lock"] is None:
        return None
    bad = {(tuple(p["feature"]), p["claim"]) for p in st["problems"] if p.get("claim")}
    locked = {(tuple(b["feature"]), b["claim"]) for b in st["lock"]["behaviours"]}
    for sl in st["sealed"]:
        key = (tuple(sl["feature"]), sl["claim"].lower())
        b = behaviours.setdefault(key, {"feature": list(sl["feature"]), "claim": sl["claim"], "tests": []})
        b["tests"].append({"path": os.path.join(os.path.dirname(sl.get("path", "")), K.SEALED_PREFIX + sl["id"] + ".py"),
                           "line": 0, "name": sl.get("name", "sealed"), "skipped": False, "sealed": True,
                           "generated": sl.get("generated", False), "cases": sl.get("cases", 1),
                           "unavailable": bool(sl.get("missing"))})
    lower = {(f, c.lower()): (f, c) for f, c in locked | bad}
    for key, b in behaviours.items():
        k = lower.get((tuple(b["feature"]), b["claim"].lower()))
        b["lock"] = "changed" if k in bad else "approved" if k in locked else "proposed"
    return {"signature": st["signature"], "problems": st["problems"],
            "storeMissing": bool(st["store"] and st["store"].get("missing"))}


def _nodeid(t):
    return t["path"] + "::" + t["name"].replace(".", "::")


def attach_measured(m, root):
    """If `witness-review verify` has run, replace each behaviour's estimated strength with the measured one:
    how many fake bugs its tests caught, and how many gaps (fake bugs every test missed) sit in the code they run.
    A behaviour isn't blamed for bugs another test catches: the question is whether wrong code gets through."""
    from . import verify as V
    r = V.load(root)
    if not r:
        return
    muts = r["mutants"]
    base = lambda n: n.split("[", 1)[0]
    gaps = sorted((x for x in muts if x["status"] == "missed"), key=lambda x: (x["path"], x["line"]))
    for i, g in enumerate(gaps):
        g["gap"] = i + 1
        g["near"] = []
    for b in m["behaviours"]:
        ids = {_nodeid(t) for t in b["tests"] if not t["skipped"]}
        if not ids:
            continue
        reached = [x for x in muts if any(base(n) in ids for n in x["ran"])]
        caught = sum(1 for x in reached if any(base(n) in ids for n in x["caughtBy"]))
        mine = [x for x in reached if x["status"] == "missed"]
        for g in mine:
            g["near"].append(b["claim"])
        b["measured"] = {"reached": len(reached), "caught": caught, "gaps": [g["gap"] for g in mine]}
        level = "one" if not caught else "few" if mine else "many"
        label = _n(caught, "bug caught", "bugs caught") + (" · %s" % _n(len(mine), "gap") if mine else "")
        b["strength"] = {"level": level, "cases": b["strength"]["cases"], "label": label,
                         "estimate": b["strength"]["label"]}
    caught = sum(x["status"] == "caught" for x in muts)
    unreached = [x for x in muts if x["status"] == "unreached"]
    m["measured"] = {"created": r["created"], "seconds": r["seconds"], "planted": len(muts), "caught": caught,
                     "missed": gaps, "unreached": unreached, "failingBefore": r.get("failingBefore", []),
                     "stale": r["fingerprint"] != V.fingerprint(root, V.tracked_inputs(root))}
    s = m["stats"]
    lv = [b["strength"]["level"] for b in m["behaviours"]]
    s.update(solid=lv.count("many"), nearHoles=lv.count("few"), catchNothing=lv.count("one"))


def _n(n, word, plural=None):
    return "%d %s" % (n, word if n == 1 else (plural or word + "s"))


def _tree(blist):
    """Nested dict: feature part -> {"_": [behaviours], child: {...}}."""
    root = {}
    for b in blist:
        node = root
        for part in b["feature"]:
            node = node.setdefault(part, {})
        node.setdefault("_", []).append(b)
    return root


MARK = {"many": "●", "few": "◐", "one": "○", "none": "✕"}


def render_text(m, show_unmapped=False, width=None):
    s = m["stats"]
    out = []
    pct = (100 * s["mappedTests"] // s["tests"]) if s["tests"] else 0
    out.append("Behaviour map: %s in %s · %d of %s mapped (%d%%)" % (
        _n(s["behaviours"], "behaviour"), _n(s["features"], "feature"), s["mappedTests"], _n(s["tests"], "test"), pct))
    if m.get("lock"):
        out.append("Lock: %d approved (%s sealed away from the agent) · %d proposed%s" % (
            s["approved"], _n(s["sealedTests"], "test"), s["proposed"],
            " · %d CHANGED since approval" % s["changed"] if s["changed"] else ""))
    if not m["behaviours"]:
        out.append("")
        out.append("No behaviours tagged yet. Add a comment directly above a test, e.g.")
        out.append("    # behaviour: Checkout > Discounts | A discount code can't push the total below zero")
    rows = []
    lw = max([12] + [len(b["strength"]["label"]) for b in m["behaviours"]])

    def walk(node, depth):
        for key in sorted((k for k in node if k != "_"), key=str.lower):
            if depth == 0:
                rows.append(("", None))
            rows.append(("%s%s" % ("  " * depth, key), None))
            child = node[key]
            for b in child.get("_", []):
                where = _where_tests(b)
                rows.append(("%s%s %-*s %s" % ("  " * (depth + 1), MARK[b["strength"]["level"]], lw,
                                                  b["strength"]["label"], b["claim"] + _lock_note(b)), where))
            walk({k: v for k, v in child.items() if k != "_"}, depth + 1)

    walk(_tree(m["behaviours"]), 0)
    col = min(max([len(l) for l, w in rows if w] or [0]) + 3, width or 90)
    for lead, where in rows:
        out.append(lead if where is None else (lead.ljust(col) if len(lead) < col else lead + "  ") + where)
    skipped = [b for b in m["behaviours"] if b["skippedOnly"]]
    ones = [] if m.get("measured") else [b for b in m["behaviours"] if b["strength"]["level"] == "one"]
    if skipped or ones or m["orphanTags"] or s["unmappedTests"] or m["unparsedFiles"]:
        out.append("")
    if skipped:
        out.append("! %s only by skipped tests, so nothing checks %s." % (
            _n(len(skipped), "behaviour is described", "behaviours are described"), "it" if len(skipped) == 1 else "them"))
    if ones:
        out.append("! %s checked with a single case. Another case, or a test over many inputs, makes %s harder to "
                   "break unnoticed." % (_n(len(ones), "behaviour is", "behaviours are"), "it" if len(ones) == 1 else "them"))
    for p in (m.get("lock") or {}).get("problems", []):
        out.append("✗ " + p["text"])
    for o in m["orphanTags"]:
        out.append("! %s:%d: a behaviour tag that isn't directly above a test: %s" % (o["path"], o["line"], o["spec"]))
    if m["unparsedFiles"]:
        out.append("! %s couldn't be parsed (no grammar installed)." % _n(len(m["unparsedFiles"]), "test file"))
    if s["unmappedTests"]:
        files = {}
        for t in m["unmapped"]:
            files.setdefault(t["path"], []).append(t)
        if show_unmapped:
            out.append("Tests no behaviour describes yet (%d):" % s["unmappedTests"])
            for p, ts in files.items():
                out.append("  %s" % p)
                for t in ts:
                    out.append("    %-60s line %d%s" % (t["name"], t["line"], "  (skipped)" if t["skipped"] else ""))
        else:
            out.append("%s in %s no behaviour describes yet (--unmapped lists them)." % (
                _n(s["unmappedTests"], "test"), _n(len(files), "file")))
    mz = m.get("measured")
    if mz:
        out.append("")
        out += measured_text(mz)
    if m["behaviours"]:
        out.append("")
        if mz:
            out.append("n bugs caught: fake bugs this behaviour's tests caught · gap: a fake bug in code they run that "
                       "every test missed · ● no gaps  ◐ gaps  ○ caught nothing  ✕ not checked")
        else:
            out.append("How strongly each behaviour is checked (an estimate from the test text; `witness-review verify` "
                       "measures it): ● many inputs (generated)  ◐ several cases  ○ one case  ✕ not checked · "
                       "mapped = tests that carry a behaviour tag")
    return "\n".join(out) + "\n"


def _where_tests(b):
    vis = [t for t in b["tests"] if not t.get("sealed")]
    nsealed = len(b["tests"]) - len(vis)
    if not vis:
        return "sealed" + (" ×%d" % nsealed if nsealed > 1 else "")
    t = vis[0]
    return "%s:%d" % (t["path"], t["line"]) + (" +%d" % (len(vis) - 1) if len(vis) > 1 else "") + \
        (" +%d sealed" % nsealed if nsealed else "")


def _lock_note(b):
    return {"proposed": "  (proposed)", "changed": "  (CHANGED since approval)"}.get(b.get("lock"), "")


def _md(text):
    """Escape, and show `code` as code."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(text))


def _where(x):
    return "%s:%d%s" % (x["path"], x["line"], " in %s()" % x["function"] if x.get("function") else "")


def intro(mz):
    return ("Are these tests strong enough? Witness made %s (small mistakes, like `>` instead of `>=`) one at a "
            "time, in a copy of the code, and ran the tests against each. %d %s caught: a test failed, as it should. "
            "%s" % (_n(mz["planted"], "fake bug"), mz["caught"], "was" if mz["caught"] == 1 else "were",
                    "%d got past every test. These are the gaps: mistakes that would ship without anyone noticing."
                    % len(mz["missed"]) if mz["missed"] else "None got through."))


def measured_text(mz):
    out = [textwrap.fill(intro(mz), 110)]
    out.append("(measured %s%s)" % (mz["created"].replace("T", " ")[:16],
                                     "; the code or tests changed since, run `witness-review verify` again"
                                     if mz["stale"] else ""))
    if mz["failingBefore"]:
        out.append("! %s failed before any fake bug was made, so %s left out." % (
            _n(len(mz["failingBefore"]), "test"), "it was" if len(mz["failingBefore"]) == 1 else "they were"))
    for g in mz["missed"]:
        out.append("")
        out.append("Gap %d · %s" % (g["gap"], _where(g)))
        out.append("  " + (g.get("says") or g["desc"]))
        if g.get("after"):
            out.append("    - " + g["before"].strip())
            out.append("    + " + g["after"].strip())
            out.append("    With this change every test still passes.")
        if g.get("fix"):
            out.append("  Fix: " + g["fix"])
        if g.get("near"):
            out.append("  Behaviours whose tests run this code: " + "; ".join(g["near"]))
    if mz["unreached"]:
        fns = sorted({(x["path"] + " " + x["function"] + "()") if x.get("function") else x["path"]
                      for x in mz["unreached"]})
        out.append("")
        out.append("Code no test runs at all: " + ", ".join(fns))
    return out


HTML_STYLE = """
:root{--bg:#fff;--fg:#1d1d1f;--mute:#6e6e73;--line:#e5e5ea;--card:#f7f7f9;--ex:#2f6fde;--ok:#15803d;--bad:#c2410c;--warn:#b45309}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--fg:#f2f2f4;--mute:#a1a1a8;--line:#2c2c30;--card:#1f1f23;--ex:#7aa7ff;--ok:#4ade80;--bad:#ff9b6b;--warn:#fbbf24}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main{max-width:980px;margin:0 auto;padding:32px 24px 64px}h1{font-size:22px;margin:0 0 4px}.sub{color:var(--mute);margin:0 0 20px}
.stats{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px}.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;flex:1;min-width:84px}
.stat b{display:block;font-size:20px}.stat span{color:var(--mute);font-size:13px}
input{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);font-size:15px;margin-bottom:16px}
details{border-left:2px solid var(--line);margin:6px 0 6px 0;padding-left:14px}summary{cursor:pointer;font-weight:600;padding:4px 0}
.b{display:flex;gap:10px;align-items:baseline;padding:5px 0;border-bottom:1px solid var(--line)}.b:last-child{border-bottom:0}
.s{font-size:12px;font-weight:600;flex:none;width:96px;white-space:nowrap}.measured .s{width:172px}.s::before{display:inline-block;width:14px}
.many{color:var(--ok)}.many::before{content:"●"}.few{color:var(--ex)}.few::before{content:"◐"}
.one{color:var(--warn)}.one::before{content:"○"}.none{color:var(--bad)}.none::before{content:"✕"}.claim{flex:1}.where{color:var(--mute);font:12px ui-monospace,SFMono-Regular,Menlo,monospace;flex:none}
.warn{color:var(--warn)}h2{font-size:16px;margin:28px 0 8px;display:flex;align-items:center;gap:6px}
.i{position:relative;display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;padding:0;margin-left:2px;
border-radius:50%;border:1px solid var(--mute);background:transparent;color:var(--mute);font:italic 600 11px Georgia,serif;cursor:help;vertical-align:1px}
.i:hover,.i:focus{color:var(--fg);border-color:var(--fg);outline:none}
.i:hover::after,.i:focus::after{content:attr(data-tip);position:absolute;top:22px;left:-10px;z-index:9;width:280px;padding:10px 12px;border-radius:8px;
background:var(--fg);color:var(--bg);font:400 13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;text-align:left;white-space:normal;box-shadow:0 6px 24px rgba(0,0,0,.18)}
.stat:nth-last-child(-n+3) .i:hover::after,.stat:nth-last-child(-n+3) .i:focus::after{left:auto;right:-10px}
.legend{color:var(--mute);font-size:13px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:-6px 0 16px}.legend .s{width:auto;margin-left:10px}.legend .s:first-child{margin-left:0}
.miss{font-size:12px;color:var(--bad);margin-top:2px}.miss code,.um code{font-size:12px;color:var(--mute)}.miss span{color:var(--mute)}
.lk{font-size:11px;font-weight:600;border-radius:4px;padding:0 5px;margin-left:4px;white-space:nowrap}.lk.ok{padding:0}
.lk.pr{color:var(--ex);border:1px solid var(--ex)}.lk.ch{color:#fff;background:var(--bad)}.lockbar{margin:-8px 0 16px;color:var(--mute);font-size:14px}
.intro{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--ex);border-radius:8px;padding:12px 14px;margin:0 0 16px;font-size:14px}
.gl{font-size:12px;margin-left:6px}.gl a,.intro a{color:var(--ex)}
.gap{border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0;scroll-margin-top:16px}.gap:target{border-color:var(--ex)}
.gh{font-size:13px;margin-bottom:4px}.says{font-weight:600}.diff{font:12.5px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--card);border-radius:6px;padding:8px 10px;margin:8px 0 2px;overflow-x:auto}
.del{color:var(--bad)}.add{color:var(--ok)}.still,.near{color:var(--mute);font-size:13px}.fix{margin-top:6px;font-size:14px}
code{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--card);border-radius:4px;padding:0 3px}
.live{color:#16a34a;font-weight:600}.um{font:13px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--mute)}
"""


TIPS = {
    "behaviours": "A behaviour is one thing the code must do, written in plain words in a tag above a test. "
                  "Several tests can check the same behaviour; it is counted once.",
    "features": "The top-level areas behaviours are grouped under: the first part of a tag, before the first '>'.",
    "mapped": "The share of this codebase's tests that carry a behaviour tag. {m} of {t} tests say in plain words "
              "what they check. The other {u} still run, but nobody has written down what they protect, so you "
              "would have to read their code to know.",
    "strength": "How strongly the tests check each behaviour. ● many inputs: the test generates hundreds of "
                "inputs (property-based testing), so it covers cases nobody thought of. ◐ several cases: a few "
                "specific inputs with exact expected results. ○ one case: a single input; easy to pass by accident. "
                "✕ not checked: its only test is skipped. These marks are an estimate read from the test text "
                "(assertions counted, nothing run); run `witness-review verify` to measure strength for real by "
                "planting bugs and seeing which ones the tests catch.",
    "many": "{n} checked with many generated inputs: the test tries hundreds of inputs, not just the ones "
            "someone wrote down. An estimate: it says the inputs are generated, not that the property checked is "
            "a strong one.",
    "one": "{n} checked with only one case: a single input and its expected result. Code can pass it by accident. "
           "Add another case, or a test over many inputs. An estimate from counting assertions in the test text.",
    "none": "{n} that nothing checks right now: the only test is skipped.",
    "caught": "Witness made {p} fake bugs: small mistakes like `>` instead of `>=`, `max` instead of `min`, or a "
              "deleted `raise`. One at a time, in a copy of the project, it ran the tests that reach each one. {c} "
              "made a test fail, which is what you want. The rest are gaps: mistakes that would ship unnoticed.",
    "all": "{n} tests run code where every fake bug was caught. If someone (or an AI) gets that code wrong, a "
           "test will fail.",
    "weak": "{n} whose tests run code with a gap in it: a fake bug that every test missed. Each gap is explained "
            "below, with the exact change and the test that would close it.",
    "measured": "Measured by `witness-review verify`. n bugs caught: how many fake bugs made this behaviour's tests "
                "fail. gap: a fake bug in code these tests run that every test in the project missed. Run it again "
                "after changing code or tests.",
    "missedall": "Each gap is a small change to the code that every test still passes with: a mistake that would "
                 "ship unnoticed. Close it with a test (tagged with its behaviour) that fails on that change. If a "
                 "change truly can't matter, end that line with `# pragma: no mutate`.",
    "unreached": "Functions no test runs at all, so any mistake in them goes unnoticed. If an agent wrote them and "
                 "no behaviour asks for them, ask why they exist.",
    "unmapped": "Tests without a behaviour tag. They still run and still catch bugs, but the map can't tell you "
                "what they protect. Tag them to make the map complete.",
    "orphan": "A behaviour tag that isn't directly above a test, so no test checks it. Move it onto the test it "
              "describes.",
}


def _i(key, **fmt):
    return '<button class="i" type="button" aria-label="What does this mean?" data-tip="%s">i</button>' % (
        html.escape(TIPS[key].format(**fmt), quote=True))


def render_html(m, live=False):
    s = m["stats"]
    e = html.escape

    def walk(node):
        parts = []
        for key in sorted((k for k in node if k != "_"), key=str.lower):
            child = node[key]
            parts.append("<details open><summary>%s</summary>" % e(key))
            for b in child.get("_", []):
                where = _where_tests(b)
                tip = "\n".join("%s  (%s)" % (x["name"], "sealed" if x.get("sealed") else "%s:%d" % (x["path"], x["line"]))
                                for x in b["tests"])
                badge = {"approved": '<span class="lk ok" title="Approved: its tests are locked">🔒</span>',
                         "proposed": '<span class="lk pr">proposed</span>',
                         "changed": '<span class="lk ch">changed since approval</span>'}.get(b.get("lock"), "")
                st = b["strength"]
                gl = (b.get("measured") or {}).get("gaps", [])
                missed = ('<span class="gl">see %s</span>' % ", ".join('<a href="#gap-%d">gap %d</a>' % (n, n) for n in gl)
                          if gl else "")
                parts.append('<div class="b"><span class="s %s">%s</span><span class="claim">%s %s%s</span>'
                             '<span class="where" title="%s">%s</span></div>' % (
                                 st["level"], e(st["label"]), e(b["claim"]), badge, missed, e(tip), e(where)))
            parts.append(walk({k: v for k, v in child.items() if k != "_"}))
            parts.append("</details>")
        return "".join(parts)

    pct = (100 * s["mappedTests"] // s["tests"]) if s["tests"] else 0
    stats = [(s["behaviours"], "behaviours", _i("behaviours")),
             (s["features"], "features", _i("features")),
             ("%d%%" % pct, "of tests mapped", _i("mapped", m=s["mappedTests"], t=s["tests"], u=s["unmappedTests"])),
             (s["manyInputs"], "checked with many inputs", _i("many", n=_n(s["manyInputs"], "behaviour is", "behaviours are"))),
             (s["oneCase"], "checked with one case", _i("one", n=_n(s["oneCase"], "behaviour is", "behaviours are"))),
             (s["notChecked"], "not checked", _i("none", n=_n(s["notChecked"], "behaviour", "behaviours")))]
    mz = m.get("measured")
    measured_html, legend = "", ('<span class="s many">many inputs</span><span class="s few">several cases</span>'
                                 '<span class="s one">one case</span><span class="s none">not checked</span> %s'
                                 % _i("strength"))
    if mz:
        pct = 100 * mz["caught"] // mz["planted"] if mz["planted"] else 0
        stats[3:] = [("%d%%" % pct, "of fake bugs caught", _i("caught", c=mz["caught"], p=mz["planted"])),
                     (s["solid"], "with no gaps", _i("all", n=_n(s["solid"], "behaviour's", "behaviours'"))),
                     (s["nearHoles"] + s["catchNothing"], "with gaps",
                      _i("weak", n=_n(s["nearHoles"] + s["catchNothing"], "behaviour", "behaviours"))),
                     (s["notChecked"], "not checked", _i("none", n=_n(s["notChecked"], "behaviour", "behaviours")))]
        legend = ('<span class="s many">no gaps</span><span class="s few">gaps</span>'
                  '<span class="s one">caught nothing</span><span class="s none">not checked</span> %s'
                  ' · measured %s%s' % (_i("measured"), e(mz["created"].replace("T", " ")[:16]),
                                        ' · <span class="warn">code changed since, run verify again</span>'
                                        if mz["stale"] else ""))
        cards = []
        for g in mz["missed"]:
            diff = ('<pre class="diff"><span class="del">- %s</span>\n<span class="add">+ %s</span></pre>'
                    '<div class="still">With this change, every test still passes.</div>' % (
                        e(g["before"].strip()), e(g["after"].strip())) if g.get("after") else "")
            cards.append('<div class="gap" id="gap-%d"><div class="gh"><b>Gap %d</b> · <span class="um">%s</span></div>'
                         '<div class="says">%s</div>%s%s%s</div>' % (
                             g["gap"], g["gap"], e(_where(g)), _md(g.get("says") or g["desc"]), diff,
                             '<div class="fix"><b>Fix:</b> %s</div>' % _md(g["fix"]) if g.get("fix") else "",
                             '<div class="near">Behaviours whose tests run this code: %s</div>' % e("; ".join(g["near"]))
                             if g.get("near") else ""))
        unreached = sorted({x["path"] + (" " + x["function"] + "()" if x.get("function") else "")
                            for x in mz["unreached"]})
        measured_html = '<h2 id="gaps">Gaps (%d) %s</h2>%s' % (
            len(mz["missed"]), _i("missedall"), "".join(cards) or
            '<p class="sub">None: every fake bug made a test fail.</p>')
        if unreached:
            measured_html += '<h2>Code no test runs (%d) %s</h2><div class="um">%s</div>' % (
                len(unreached), _i("unreached"), e(", ".join(unreached)))
        lead = '<div class="intro">%s <a href="#gaps">See the gaps ↓</a></div>' % _md(intro(mz))
    else:
        lead = ""
    lockbar = ""
    if m.get("lock"):
        lockbar = ('<p class="lockbar">🔒 <b>%d approved</b> · %s sealed away from the agent %s · %d proposed %s%s</p>'
                   % (s["approved"], _n(s["sealedTests"], "test"), _i("sealed"), s["proposed"], _i("proposed"),
                      "".join(' · <span class="lk ch">%s</span>' % e(p["text"]) for p in m["lock"]["problems"])))
    files = {}
    for t in m["unmapped"]:
        files.setdefault(t["path"], []).append(t)
    unmapped = "".join('<div class="um">%s · %s</div>' % (e(p), e(", ".join(t["name"] for t in ts)))
                       for p, ts in files.items())
    warns = "".join('<div class="warn">%s:%d — a behaviour tag that isn\'t directly above a test %s</div>' % (
        e(o["path"]), o["line"], _i("orphan")) for o in m["orphanTags"])
    name = os.path.basename(m["root"].rstrip("/")) or m["root"]
    when = time.strftime("%H:%M:%S")
    live_js = """
var stamp=%s;setInterval(function(){fetch('/stamp',{cache:'no-store'}).then(function(r){return r.text()}).then(function(t){
if(t&&t!==stamp){sessionStorage.setItem('wq',document.getElementById('q').value);sessionStorage.setItem('wy',scrollY);location.reload()}}).catch(function(){})},1000);
var q0=sessionStorage.getItem('wq');if(q0){document.getElementById('q').value=q0;f(q0)}
var y0=sessionStorage.getItem('wy');if(y0)scrollTo(0,+y0);""" % json.dumps(m.get("stamp", "")) if live else ""
    return """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Behaviour map · %s</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>%s</style></head><body><main>
<h1>Behaviour map</h1><p class="sub">%s — what this codebase must do, read from its tests. %s</p>
%s<div class="stats">%s</div>%s
<p class="legend">%s</p>
<input id="q" placeholder="Filter behaviours…" oninput="f(this.value)">
<div id="map"%s>%s</div>%s%s
<h2>Tests no behaviour describes yet (%d) %s</h2>%s
</main><script>
function f(q){q=q.toLowerCase();document.querySelectorAll('.b').forEach(function(b){b.style.display=b.textContent.toLowerCase().indexOf(q)<0?'none':''});
document.querySelectorAll('#map details').forEach(function(d){d.style.display=(!q||Array.prototype.some.call(d.querySelectorAll('.b'),function(b){return b.style.display!=='none'}))?'':'none'})}
%s
</script></body></html>
""" % (e(name), HTML_STYLE, e(name),
       ('<span class="live">● Live, updated %s</span>' % when) if live else ('Generated %s.' % when),
       lead, "".join('<div class="stat"><b>%s</b><span>%s %s</span></div>' % (v, l, i) for v, l, i in stats),
       lockbar,
       legend,
       ' class="measured"' if mz else "", walk(_tree(m["behaviours"])) or '<p class="sub">No behaviours tagged yet.</p>', warns, measured_html,
       s["unmappedTests"], _i("unmapped"), unmapped or '<p class="sub">None.</p>', live_js)


def stamp(root):
    """Cheap fingerprint of the test files and the last verify result, so the live page reloads only when they change."""
    h = hashlib.sha1()
    for p in sorted(list_files(root)):
        if L.is_test_path(p) and L.language_of(p):
            try:
                st = os.stat(os.path.join(root, p))
            except OSError:
                continue
            h.update(("%s:%d:%d;" % (p, st.st_mtime_ns, st.st_size)).encode())
    for extra in (os.path.join(".witness", "strength.json"), "behaviours.lock"):
        try:
            h.update(str(os.stat(os.path.join(root, extra)).st_mtime_ns).encode())
        except OSError:
            pass
    return h.hexdigest()


def serve(root, port):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/stamp"):
                body, ctype = stamp(root).encode(), "text/plain"
            elif self.path in ("/", "/index.html") or self.path.startswith("/?"):
                m = build_map(root)
                m["stamp"] = stamp(root)
                body, ctype = render_html(m, live=True).encode(), "text/html; charset=utf-8"
            elif self.path.startswith("/map.json"):
                body, ctype = json.dumps(build_map(root), indent=2).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
    print("Behaviour map for %s\nOpen http://localhost:%d — it updates by itself whenever a test file changes. "
          "Ctrl-C to stop." % (root, httpd.server_address[1]), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def repo_root(start):
    try:
        return subprocess.run(["git", "-C", start, "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return start


def main(argv=None):
    ap = argparse.ArgumentParser(prog="witness-review map",
                                 description="Print the behaviour map: what the codebase must do, read from its tests.")
    ap.add_argument("--repo", help="default: the git repository containing the current directory")
    ap.add_argument("--unmapped", action="store_true", help="list every test no behaviour describes yet")
    ap.add_argument("--json", nargs="?", const="-", metavar="FILE", help="write the map as JSON (default: stdout)")
    ap.add_argument("--html", nargs="?", const="", metavar="FILE",
                    help="write a browsable page (default: <repo>/.witness/behaviours.html)")
    ap.add_argument("--serve", nargs="?", const=8770, type=int, metavar="PORT",
                    help="serve a live page that updates whenever a test changes (default port 8770)")
    a = ap.parse_args(argv)
    root = a.repo or repo_root(os.getcwd())
    if a.serve is not None:
        serve(os.path.abspath(root), a.serve)
        return None
    m = build_map(root)
    if a.json:
        data = json.dumps(m, indent=2)
        if a.json == "-":
            print(data)
        else:
            with open(a.json, "w") as fh:
                fh.write(data + "\n")
    if a.html is not None:
        path = a.html or os.path.join(root, ".witness", "behaviours.html")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(render_html(m))
        print("Wrote %s" % path, file=sys.stderr)
    if a.json != "-":
        sys.stdout.write(render_text(m, a.unmapped))
    return m
