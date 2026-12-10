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
import html
import json
import os
import re
import subprocess
import sys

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
NEVER_CLAIM = re.compile(r"\b(never|cannot|can't|can not|must not|mustn't|is not allowed|are not allowed|may not)\b", re.I)
UNGROUPED = "Ungrouped"


def parse_spec(spec):
    """'Checkout > Discounts | claim' -> (['Checkout', 'Discounts'], 'claim')."""
    if "|" in spec:
        feature, claim = spec.split("|", 1)
        path = [p for p in FEATURE_SPLIT.split(feature.strip()) if p]
    else:
        path, claim = [], spec
    return (path or [UNGROUPED]), claim.strip()


def kind_of(claim, test_text):
    if RULE_TEST.search(test_text or ""):
        return "rule"
    if NEVER_CLAIM.search(claim):
        return "never"
    return "example"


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
        test = {"path": path, "line": f.start, "name": f.qual, "skipped": bool(getattr(f, "skipped", False))}
        for feature, claim in entries:
            tagged.append({"feature": feature, "claim": claim, "kind": kind_of(claim, f.text), "test": test})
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
            b = behaviours.setdefault(key, {"feature": t["feature"], "claim": t["claim"], "kind": t["kind"], "tests": []})
            if t["kind"] == "rule":
                b["kind"] = "rule"
            b["tests"].append({k: v for k, v in t["test"].items() if k != "mapped"})
            file_tests[(t["test"]["path"], t["test"]["line"], t["test"]["name"])] = t["test"]
        for f in tests:
            k = (p, f.start, f.qual)
            tests_all.append(file_tests.get(k) or {"path": p, "line": f.start, "name": f.qual,
                                                    "skipped": bool(getattr(f, "skipped", False)), "mapped": False})
    blist = sorted(behaviours.values(), key=lambda b: ([x.lower() for x in b["feature"]], b["claim"].lower()))
    for b in blist:
        b["skippedOnly"] = all(t["skipped"] for t in b["tests"])
    mapped = sum(1 for t in tests_all if t.get("mapped"))
    unmapped = [{k: v for k, v in t.items() if k != "mapped"} for t in tests_all if not t.get("mapped")]
    features = sorted({b["feature"][0] for b in blist}, key=str.lower)
    return {
        "schema": "witness-behaviours/1",
        "root": os.path.abspath(root),
        "stats": {"behaviours": len(blist), "features": len(features), "tests": len(tests_all),
                  "mappedTests": mapped, "unmappedTests": len(unmapped),
                  "rules": sum(b["kind"] == "rule" for b in blist), "nevers": sum(b["kind"] == "never" for b in blist),
                  "examples": sum(b["kind"] == "example" for b in blist)},
        "behaviours": blist,
        "unmapped": unmapped,
        "orphanTags": orphans,
        "unparsedFiles": unparsed,
    }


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


def render_text(m, show_unmapped=False, width=None):
    s = m["stats"]
    out = []
    pct = (100 * s["mappedTests"] // s["tests"]) if s["tests"] else 0
    out.append("Behaviour map: %s in %s · %d of %s mapped (%d%%)" % (
        _n(s["behaviours"], "behaviour"), _n(s["features"], "feature"), s["mappedTests"], _n(s["tests"], "test"), pct))
    if not m["behaviours"]:
        out.append("")
        out.append("No behaviours tagged yet. Add a comment directly above a test, e.g.")
        out.append("    # behaviour: Checkout > Discounts | A discount code can't push the total below zero")
    rows = []

    def walk(node, depth):
        for key in sorted((k for k in node if k != "_"), key=str.lower):
            if depth == 0:
                rows.append(("", None))
            rows.append(("%s%s" % ("  " * depth, key), None))
            child = node[key]
            for b in child.get("_", []):
                t = b["tests"][0]
                where = "%s:%d" % (t["path"], t["line"]) + (" +%d" % (len(b["tests"]) - 1) if len(b["tests"]) > 1 else "")
                flag = "  (skipped)" if b["skippedOnly"] else ""
                rows.append(("%s%-8s %s%s" % ("  " * (depth + 1), b["kind"], b["claim"], flag), where))
            walk({k: v for k, v in child.items() if k != "_"}, depth + 1)

    walk(_tree(m["behaviours"]), 0)
    col = min(max([len(l) for l, w in rows if w] or [0]) + 3, width or 90)
    for lead, where in rows:
        out.append(lead if where is None else (lead.ljust(col) if len(lead) < col else lead + "  ") + where)
    skipped = [b for b in m["behaviours"] if b["skippedOnly"]]
    if skipped or m["orphanTags"] or s["unmappedTests"] or m["unparsedFiles"]:
        out.append("")
    if skipped:
        out.append("! %s only by skipped tests, so nothing checks %s." % (
            _n(len(skipped), "behaviour is described", "behaviours are described"), "it" if len(skipped) == 1 else "them"))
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
    return "\n".join(out) + "\n"


HTML_STYLE = """
:root{--bg:#fff;--fg:#1d1d1f;--mute:#6e6e73;--line:#e5e5ea;--card:#f7f7f9;--ex:#2f6fde;--ru:#8a4fd8;--nv:#c2410c;--warn:#b45309}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--fg:#f2f2f4;--mute:#a1a1a8;--line:#2c2c30;--card:#1f1f23;--ex:#7aa7ff;--ru:#c4a1ff;--nv:#ff9b6b;--warn:#fbbf24}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main{max-width:980px;margin:0 auto;padding:32px 24px 64px}h1{font-size:22px;margin:0 0 4px}.sub{color:var(--mute);margin:0 0 20px}
.stats{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px}.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;flex:1;min-width:96px}
.stat b{display:block;font-size:20px}.stat span{color:var(--mute);font-size:13px}
input{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);font-size:15px;margin-bottom:16px}
details{border-left:2px solid var(--line);margin:6px 0 6px 0;padding-left:14px}summary{cursor:pointer;font-weight:600;padding:4px 0}
.b{display:flex;gap:10px;align-items:baseline;padding:5px 0;border-bottom:1px solid var(--line)}.b:last-child{border-bottom:0}
.k{font-size:12px;font-weight:600;border-radius:999px;padding:1px 8px;border:1px solid currentColor;flex:none;width:68px;text-align:center}
.example{color:var(--ex)}.rule{color:var(--ru)}.never{color:var(--nv)}.claim{flex:1}.where{color:var(--mute);font:12px ui-monospace,SFMono-Regular,Menlo,monospace;flex:none}
.warn{color:var(--warn)}h2{font-size:16px;margin:28px 0 8px}.um{font:13px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--mute)}
"""


def render_html(m):
    s = m["stats"]
    e = html.escape

    def walk(node):
        parts = []
        for key in sorted((k for k in node if k != "_"), key=str.lower):
            child = node[key]
            parts.append("<details open><summary>%s</summary>" % e(key))
            for b in child.get("_", []):
                t = b["tests"][0]
                where = "%s:%d" % (t["path"], t["line"]) + (" +%d" % (len(b["tests"]) - 1) if len(b["tests"]) > 1 else "")
                tip = "\n".join("%s  (%s:%d)" % (x["name"], x["path"], x["line"]) for x in b["tests"])
                parts.append('<div class="b"><span class="k %s">%s</span><span class="claim">%s%s</span>'
                             '<span class="where" title="%s">%s</span></div>' % (
                                 b["kind"], b["kind"], e(b["claim"]),
                                 ' <span class="warn">(skipped)</span>' if b["skippedOnly"] else "", e(tip), e(where)))
            parts.append(walk({k: v for k, v in child.items() if k != "_"}))
            parts.append("</details>")
        return "".join(parts)

    pct = (100 * s["mappedTests"] // s["tests"]) if s["tests"] else 0
    stats = [(s["behaviours"], "behaviours"), (s["features"], "features"), ("%d%%" % pct, "of tests mapped"),
             (s["examples"], "examples"), (s["rules"], "rules"), (s["nevers"], "nevers")]
    files = {}
    for t in m["unmapped"]:
        files.setdefault(t["path"], []).append(t)
    unmapped = "".join('<div class="um">%s · %s</div>' % (e(p), e(", ".join(t["name"] for t in ts)))
                       for p, ts in files.items())
    warns = "".join('<div class="warn">%s:%d — a behaviour tag that isn\'t directly above a test</div>' % (e(o["path"]), o["line"])
                    for o in m["orphanTags"])
    name = os.path.basename(m["root"].rstrip("/")) or m["root"]
    return """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Behaviour map · %s</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>%s</style></head><body><main>
<h1>Behaviour map</h1><p class="sub">%s — what this codebase must do, read from its tests.</p>
<div class="stats">%s</div>
<input id="q" placeholder="Filter behaviours…" oninput="f(this.value)">
<div id="map">%s</div>%s
<h2>Tests no behaviour describes yet (%d)</h2>%s
</main><script>
function f(q){q=q.toLowerCase();document.querySelectorAll('.b').forEach(function(b){b.style.display=b.textContent.toLowerCase().indexOf(q)<0?'none':''});
document.querySelectorAll('#map details').forEach(function(d){d.style.display=(!q||Array.prototype.some.call(d.querySelectorAll('.b'),function(b){return b.style.display!=='none'}))?'':'none'})}
</script></body></html>
""" % (e(name), HTML_STYLE, e(name),
       "".join('<div class="stat"><b>%s</b><span>%s</span></div>' % (v, l) for v, l in stats),
       walk(_tree(m["behaviours"])) or '<p class="sub">No behaviours tagged yet.</p>', warns,
       s["unmappedTests"], unmapped or '<p class="sub">None.</p>')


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
    a = ap.parse_args(argv)
    root = a.repo or repo_root(os.getcwd())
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
