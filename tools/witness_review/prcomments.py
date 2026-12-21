"""Review comments on a pull request's changed lines, for the human reviewing it.

With a model available (a Claude Code login or ANTHROPIC_API_KEY), Claude Opus reviews the change and Witness checks
each finding by running the old and new code where it can: shown bugs are marked so, the rest "not proven".
Always, and with --no-ai only: the facts a reviewer can't see in the diff, read from the code: the code outside the
pull request that calls each changed function (with links to the exact lines), parameters changed under those
callers, functions removed while still called, the routes they serve, which tests reach them, and (with --run) old
tests that fail on the new code.

  witness-review pr-comments --base REF                          print the comments
  witness-review pr-comments --base REF --json                   as JSON
  witness-review pr-comments --base REF --post --pr N --slug owner/repo [--sha COMMIT]
                                                                 post them as one review (token in $GITHUB_TOKEN)
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

from . import agent as A
from . import codemap as C

MAX_COMMENTS = 20
MAX_SITES = 5
MARK = "<!-- witness:%s -->"
SEV = {"critical": "🔴", "high": "🔴", "medium": "🟠", "low": "🟡"}


def _hunk_lines(root, base, path):
    """Line numbers a review comment can sit on: {'RIGHT': {...}, 'LEFT': {...}} from the 3-line-context diff."""
    out = {"RIGHT": set(), "LEFT": set(), "addedR": set()}
    diff = C.git(root, "diff", "-U3", base, "--", path)
    old = new = 0
    for ln in diff.splitlines():
        m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", ln)
        if m:
            old, new = int(m.group(1)), int(m.group(2))
            continue
        if not old and not new or ln.startswith(("+++", "---", "\\")):
            continue
        if ln.startswith("+"):
            out["RIGHT"].add(new)
            out["addedR"].add(new)
            new += 1
        elif ln.startswith("-"):
            out["LEFT"].add(old)
            old += 1
        else:
            out["RIGHT"].add(new)
            out["LEFT"].add(old)
            old += 1
            new += 1
    return out


def _link(g, slug, sha, path, line):
    label = "%s:%d" % (os.path.basename(path), line)
    if slug and sha:
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        return "[%s](%s/%s/blob/%s/%s#L%d)" % (label, server, slug, sha, path, line)
    return "`%s:%d`" % (path, line)


def _site(g, slug, sha, caller, line):
    lines = C._lines(g.root, g.nodes[caller]["path"])
    code = lines[line - 1].strip() if 0 < line <= len(lines) else ""
    code = code if len(code) <= 100 else code[:99] + "…"
    return "- %s in `%s` · `%s`" % (_link(g, slug, sha, g.nodes[caller]["path"], line),
                                   g.nodes[caller].get("qual") or g.nodes[caller]["name"], code.replace("`", "'"))


def _sites(g, slug, sha, pairs):
    L = [_site(g, slug, sha, c, ln) for c, ln in pairs[:MAX_SITES]]
    if len(pairs) > MAX_SITES:
        L.append("- … and %d more" % (len(pairs) - MAX_SITES))
    return L


def _status_of(lines, at):
    """'404 Not Found'-style note for a thrown HTTP status near a line: 'NOT_FOUND' or ''."""
    text = " ".join(lines[max(0, at - 3):at + 2])
    m = re.search(r"HttpStatus\.(\w+)", text)
    return m.group(1) if m else ""


def _behaviour_change(g, root, base, n):
    """Lines saying how what the function throws, needs or returns differs from the base version."""
    from . import design as DZ
    before = C._show(root, "%s:%s" % (base, n["path"])) or ""
    if not before:
        return []
    info = C.scan_file(n["path"], before)
    f = next((f for f in info["funcs"] if f["qual"] == n.get("qual")), None)
    now = n.get("does") or {}
    if not f or not now:
        return []
    blines, hlines = before.splitlines(), C._lines(root, n["path"])
    try:
        was = DZ.function_facts(info["lang"], blines, f, [], [])
    except Exception:  # noqa: BLE001 - the old version's facts are optional context for one comment
        return []
    out = []
    def thrown(d, lines):
        return sorted({(t[1] + (" (%s)" % _status_of(lines, t[0]) if _status_of(lines, t[0]) else ""))
                       for t in d.get("throws") or []})
    a, b = thrown(was, blines), thrown(now, hlines)
    # an error now raised by a helper the function calls (a check extracted into it) is still raised
    span = next((x for x in C.scan_file(n["path"], "\n".join(hlines))["funcs"] if x["qual"] == n.get("qual")), None)
    if span:
        body_text = "\n".join(hlines[span["start"] - 1:span["end"]])
        called = set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", body_text)) - {n["name"]}
        defs = {x["name"]: "\n".join(hlines[x["start"] - 1:x["end"]]) for x in C.scan_file(n["path"], "\n".join(hlines))["funcs"]}
        via = lambda exc: any(re.search(r"\b(raise|throw new|throw)\s+%s\b" % re.escape(exc.split(" ")[0]), defs.get(c, ""))
                              for c in called)
        b = sorted(set(b) | {x for x in a if via(x)})
    if a != b:
        out.append("- Throws: %s → %s" % (", ".join("`%s`" % x for x in a) or "nothing",
                                          ", ".join("`%s`" % x for x in b) or "nothing"))
    pa, pb = {p[0]: p[1] for p in was.get("params") or []}, {p[0]: p[1] for p in now.get("params") or []}
    for k in pb:
        if k in pa and pa[k] != pb[k]:
            out.append("- Parameter `%s`: %s → %s" % (k, pa[k] or "no note", pb[k] or "no note"))
    for k in sorted(set(pa) - set(pb)):
        out.append("- Parameter `%s` removed" % k)
    for k in [k for k in pb if k not in pa]:
        out.append("- New parameter `%s`%s" % (k, " (%s)" % pb[k] if pb[k] else ""))
    ra = {(r[1], r[2]) for r in was.get("ret") or []}
    rb = {(r[1], r[2]) for r in now.get("ret") or []}
    if sorted(c or "" for _, c in ra) != sorted(c or "" for _, c in rb):  # when it returns changed, not the wording
        # the facts list at most a few returns per function: check each claimed path against the whole bodies, so a
        # path that only dropped off the list (or moved) is never called gone
        sq = lambda t: re.sub(r"\s+|…", "", t or "")  # noqa: E731
        bbody = sq("\n".join(blines[f["start"] - 1:f["end"]]))
        hbody = sq("\n".join(hlines[span["start"] - 1:span["end"]])) if span else ""
        there = lambda body, e, cond: sq(e)[:60] in body and (not cond or sq(cond)[:60] in body)  # noqa: E731
        gone = sorted([x for x in ra - rb if not (hbody and there(hbody, *x))], key=str)[:3]
        new = sorted([x for x in rb - ra if not there(bbody, *x)], key=str)[:3]
        for e, cond in gone:
            out.append("- The path returning `%s`%s is gone" % (e[:80], " when `%s`" % cond[:100] if cond else ""))
        for e, cond in new:
            out.append("- New path returns `%s`%s" % (e[:80], " when `%s`" % cond[:100] if cond else ""))
    return out


def _route_tests(g, i, routes, slug, sha, new_lines=None):
    """Test lines that call one of the function's URLs (MockMvc, test clients, fetch...): ['- link · code'].
    A method Spring runs before every handler of its class (@ModelAttribute, @InitBinder) is reached through
    any of the class's URLs."""
    # the function itself, and what calls it (up to 4 steps), may serve URLs
    reach, todo = {i}, [i]
    for _ in range(4):
        todo = [c for t in todo for c in g.nodes[t].get("callers") or [] if c not in reach]
        reach.update(todo)
    # Spring hooks (@ModelAttribute, @InitBinder) run before the handlers of their class
    for t in list(reach):
        role = (g.nodes[t].get("does") or {}).get("role") or ""
        if role.startswith("Spring runs this before"):
            cls = (g.nodes[t].get("qual") or "").rsplit(".", 1)[0]
            reach.update(r["fn"] for r in routes if r.get("path") == g.nodes[t]["path"] and r.get("fn") is not None
                         and (g.nodes[r["fn"]].get("qual") or "").rsplit(".", 1)[0] == cls)
    mine = [r for r in routes if r.get("fn") in reach]
    pats = []
    for r in mine:
        url = r["label"].split(" ", 1)[-1]
        if url in ("/", ""):
            continue
        rx = re.escape(url)
        rx = re.sub(r"\\\{[^}]*\\\}", r'(?:\\{[^}]*\\}|[^/"]+)', rx)
        pats.append((re.compile('"' + rx + '/?(?:\\?[^"]*)?"(?!\\s*\\+)'), r["label"]))  # not the start of "a" + b
    if not pats:
        return []
    out, seen = [], set()
    for path, info in g.files.items():
        if not info.get("test"):
            continue
        spans = [(f["start"], f["end"], f["qual"]) for f in info["funcs"]]
        for ln, text in enumerate(C._lines(g.root, path), 1):
            if '"' not in text:
                continue
            test = next((q for a, b, q in spans if a <= ln <= b), ln)
            if (path, test) in seen:  # one line per test
                continue
            for rx, label in pats:
                if rx.search(text):
                    code = text.strip()
                    code = code if len(code) <= 100 else code[:99] + "…"
                    seen.add((path, test))
                    fresh = bool(new_lines and ln in new_lines(path))
                    out.append((not fresh, "- %s · `%s`%s" % (_link(g, slug, sha, path, ln), code.replace("`", "'"),
                                                              " · **new in this pull request**" if fresh else "")))
                    break
    out = [x for _, x in sorted(out, key=lambda t: t[0])]  # stable: new ones first
    if len(out) > MAX_SITES:
        out = out[:MAX_SITES] + ["- … and %d more" % (len(out) - MAX_SITES)]
    return out


def soften(allc, ctx, diffs):
    """A static question ("Check removed ...") on a function whose old and new versions Witness ran, and whose change
    the judge, after its probes and the refuting pass, called intended: keep the question, drop the alarm colour,
    and say why. The static check alone can't tell an intended removal from an accidental one; running the code can."""
    g = ctx.get("g")
    intended = {}
    for d in diffs:
        j = d.get("judge") or {}
        if j.get("verdict") == "intended" and g is not None:
            n = g.nodes[d["fn"]["id"]]
            intended["%s::%s" % (n["path"], n.get("qual") or n["name"])] = j.get("why", "")
    for c in allc:
        key = "::".join((c.get("key") or "").split("::")[:2])
        why = intended.get(key)
        if why is None:
            continue
        lines = c["body"].split("\n")
        for i, line in enumerate(lines):
            if line.startswith(("\U0001f534", "\U0001f7e0")):
                lines[i] = "\U0001f7e1" + line[1:] + " Witness ran both versions and judged this change intended: " + why
        c["body"] = "\n".join(lines)


def by_name_why(n):
    q = n.get("qual") or n["name"]
    if "." in q:
        return "they use `%s` and call `.%s(`" % (q.rsplit(".", 1)[0].split(".")[-1], n["name"])
    return "they call `%s(`" % n["name"]


def _tests_by_name(g, root, n):
    """Test files that very likely call the function even though the call graph can't show it, usually a method
    called on an attribute (`self.flo.write(...)` with `self.flo = SpooledBytesIO()` set in setUp)."""
    q = n.get("qual") or n["name"]
    name = n["name"]
    if len(name) < 3 or name.startswith("__") and name != "__init__":
        return []
    cls = q.rsplit(".", 1)[0].split(".")[-1] if "." in q else None
    stem = os.path.splitext(os.path.basename(n["path"]))[0]
    call = re.compile(r"\.%s\s*\(" % re.escape(name) if cls else r"\b%s\s*\(" % re.escape(name))
    if cls and name == "__init__":
        call = re.compile(r"\b%s\s*\(" % re.escape(cls))
    out = []
    for p, info in g.files.items():
        if not info.get("test") and not re.search(r"(^|/)(tests?|spec)/|test_[^/]*$|_test\.|\.test\.|\.spec\.", p):
            continue
        text = "\n".join(C._lines(root, p))
        # a free function's bare name (`main(`, `run(`) is common: the test must also name its module
        if call.search(text) and re.search(r"\b%s\b" % re.escape(cls or stem), text):
            out.append(p)
    return sorted(out)


_RUNS = re.compile(r"\bsubprocess\b|\brunpy\b|\bos\.system\b|\bcheck_output\b|\bPopen\b")


_call_lines = C.call_lines


def _tests_naming(g, root, n):
    """(test files, why) that import the function's module or name its class or the function itself. The call graph
    can't follow every call (a method on an object a fixture built, `default_factory=f`, a property read, a framework
    calling `env.step`), so "no test reaches this" is said only when no test even mentions it."""
    path = n["path"]
    stem = os.path.splitext(os.path.basename(path))[0]
    if stem == "__init__":
        stem = os.path.basename(os.path.dirname(path)) or stem
    q = n.get("qual") or n["name"]
    cls = q.rsplit(".", 1)[0].split(".")[-1] if "." in q else None
    words = [w for w in {stem, cls, n["name"] if len(n["name"]) >= 4 and not n["name"].startswith("__") else None} if w]
    pat = re.compile(r"\b(%s)\b" % "|".join(re.escape(w) for w in words))
    out, hit = [], set()
    for p, info in g.files.items():
        if not info.get("test") and not re.search(r"(^|/)(tests?|spec)/|test_[^/]*$|_test\.|\.test\.|\.spec\.", p):
            continue
        m = pat.findall("\n".join(C._lines(root, p)))
        if m:
            out.append(p)
            hit |= set(m)
    why = "they name `%s`" % "`, `".join(sorted(hit)[:2]) if hit else ""
    return sorted(out), why


def _tests_running_script(g, root, n):
    """Test files that run the function's file as a script (`subprocess.run([sys.executable, SCRIPTS / "x.py"])`,
    `python -m pkg.x`): the call graph can't follow a process boundary. Counted only for `main`, functions `main`
    calls in that file, or any function when the file has no `main` (its top-level code runs)."""
    path = n["path"]
    if not path.endswith(".py"):
        return []
    base = os.path.basename(path)
    mod = path[:-3].replace("/", ".")
    names = [base] + ([mod.split(".", 1)[1]] if "." in mod else []) + [mod]
    pat = re.compile(r"""["'/\\](%s)["']|-m["'],\s*["'](%s)["']""" % (
        re.escape(base), "|".join(re.escape(x) for x in names[1:] or [mod])))
    file_fns = [x for x in g.nodes if x.get("path") == path]
    mains = [x for x in file_fns if x.get("name") == "main"]
    if mains:
        seen, todo, ok = set(), [n["id"]], False
        while todo and not ok:
            j = todo.pop()
            if j in seen or len(seen) > 200:
                continue
            seen.add(j)
            if g.nodes[j].get("name") == "main" and g.nodes[j].get("path") == path:
                ok = True
            todo += [c for c in g.nodes[j].get("callers") or [] if g.nodes[c].get("path") == path]
        if not ok:
            return []
    out = []
    for p, info in g.files.items():
        if not info.get("test") and not re.search(r"(^|/)(tests?|spec)/|test_[^/]*$|_test\.|\.test\.|\.spec\.", p):
            continue
        text = "\n".join(C._lines(root, p))
        if _RUNS.search(text) and pat.search(text):
            out.append(p)
    return sorted(out)


def comments(root, base, slug=None, sha=None, ctx=None):
    """[{path, line, side, body, key}] for the change from base to the working copy, most important first.
    With ctx (a dict), also fills ctx with the graph and the facts about every changed function, for proofs."""
    C.load_scan_cache(root)
    g = C.build(root)
    C.save_scan_cache(root, g)  # the next review re-reads only the files that changed
    # run by the review's behaviour check: only the run of old and new code is wanted, not routes or the static
    # findings (the review already has them), which on a large repository take most of the time
    behaviour_only = bool(os.environ.get("WITNESS_IN_BEHAVIOUR_CHECK"))
    routes = []
    if not behaviour_only:
        try:
            from . import design as DZ
            routes = DZ.analyze(g)["entries"]["routes"]  # also adds `does` (role, throws, returns) to functions
        except Exception:  # noqa: BLE001 - routes are optional context; comments are still posted without them
            pass
    rv = C.review(g, base)
    # no function changed can still mean a committed secret or a new dependency at module level: keep going if any
    # file changed, so those findings are posted
    if not rv["changedFns"] and not C.git(root, "diff", "--name-only", base, "--").strip():
        return []
    if not behaviour_only:
        C.attach_findings(g, base)
    changed_files = {g.nodes[i]["path"] for i in rv["changedFns"]}
    changed_files.update(C.git(root, "diff", "--name-only", base, "--").splitlines())
    hunks = {}
    out = []
    facts = []
    if ctx is not None:
        ctx.update(g=g, routes=routes, rv=rv, changed_files=changed_files, hunks=hunks, facts=facts, root=root,
                   base=base, slug=slug, sha=sha)
    posted = set()
    for i in rv["changedFns"]:
        n = g.nodes[i]
        if n.get("test"):
            continue
        path, st = n["path"], n.get("status")
        h = hunks.setdefault(path, _hunk_lines(root, base, path))
        name = n.get("qual") or n["name"]
        L, risk, sig_changed, probably = [], 0, False, []
        if st == "D":
            calls = A._still_called(g, n, changed_files)
            if "." in name:  # a deleted method still changes how its class behaves: worth running, not a comment
                facts.append({"id": i, "path": path, "name": name, "status": "D", "line": n["line"], "behaviour": [],
                              "outside": [], "tests": [], "routeTests": [], "sigChanged": False})
            if not calls:
                continue
            side, line = "LEFT", n["line"] if n["line"] in h["LEFT"] else min(h["LEFT"] or {0})
            L.append("⚠️ **`%s` was removed or renamed, but is still called** (these calls will fail):" % name)
            L += _sites(g, slug, sha, calls)
            risk = 1000
        else:
            side = "RIGHT"
            added = sorted(x for x in h["addedR"] if n["line"] <= x <= n["end"])
            if n["line"] in h["RIGHT"] or n.get("via"):  # via: it reads a module constant the change edits
                line = n["line"]
            elif added:
                line = added[0]
            elif any(n["line"] <= x <= n["end"] for x in h["RIGHT"]):  # only lines removed: next to the removal
                line = min(x for x in h["RIGHT"] if n["line"] <= x <= n["end"])
            else:
                continue
            role = (n.get("does") or {}).get("role")
            head = "**`%s`**" % name + (" · %s" % role if role else "")
            L.append(head)
            outside = [(c, ln) for c in n.get("callers") or [] if g.nodes[c]["path"] not in changed_files
                       for ln in C._call_sites(g, c, i)[:2]]
            # for a parameter change, a call is stale unless its own line was edited, even in a file this pull
            # request touches (judging by file hid an old-style call in an edited test)
            stale = C.stale_calls(g, root, base, i, changed_files,
                                  lambda p: hunks.setdefault(p, _hunk_lines(root, base, p))["addedR"])
            if st == "M" and stale:
                before = C._show(root, "%s:%s" % (base, path)) or ""
                old = A._params(before.splitlines(), A._base_line(before, n), n["name"]) if before else None
                new = A._params(C._lines(root, path), n["line"], n["name"])
                if old and new and old != new and not A.compatible(old, new):
                    # each call checked against both signatures: one that binds the same either way isn't broken
                    stale = A.broken_calls(g, root, stale, n["name"], old, new)
                if old and new and old != new and not A.compatible(old, new) and stale:
                    sig_changed = True
                    outside = stale
                    L.append("\n⚠️ **Parameters changed** `%s` → `%s`, but these calls were not updated:"
                             % (old[:120], new[:120]))
                    L += _sites(g, slug, sha, stale)
                    risk += 500
            outside = [(c, ln) for c, ln in outside if sig_changed or not g.nodes[c].get("test")]
            ch = []
            if st == "M":
                ch = _behaviour_change(g, root, base, n)
                if sig_changed:  # already said, with the callers
                    ch = [x for x in ch if "arameter" not in x]
                if ch:
                    L.append("\n**Return and error paths changed in the code** (read from the code, not run; a "
                             "rewrite can keep the same results):")
                    L += ch
                    risk += 30
            # callers elsewhere matter when something they rely on changed; a list of them on every edit is noise
            if outside and not sig_changed and ch:
                ncall = len({c for c, _ in outside})
                L.append("\n**Called outside this pull request** by %d function%s, which may rely on those paths:"
                         % (ncall, "" if ncall == 1 else "s"))
                L += _sites(g, slug, sha, outside)
                risk += 50 + ncall
            tests = sorted({g.nodes[t]["path"] for t in n.get("reachedBy") or []})
            hits = _route_tests(g, i, routes, slug, sha,
                                lambda p: hunks.setdefault(p, _hunk_lines(root, base, p))["addedR"]) if not tests else []
            if hits:
                L.append("\n✅ Reached through its URLs by tests:")
                L += hits
            elif tests:
                L.append("\n✅ Reached by tests: " + ", ".join("`%s`" % os.path.basename(t) for t in tests[:4]) +
                         (" and %d more" % (len(tests) - 4) if len(tests) > 4 else ""))
            else:
                by_name = _tests_by_name(g, root, n)
                script = [] if by_name else _tests_running_script(g, root, n)
                probably = by_name or script
                if by_name:
                    L.append("\n✅ Probably reached by tests: " + ", ".join("`%s`" % os.path.basename(t) for t in by_name[:4])
                             + " (%s)" % by_name_why(n))
                elif script:
                    L.append("\n✅ Probably reached by tests: " + ", ".join("`%s`" % os.path.basename(t) for t in script[:4])
                             + " (they run `%s` as a script)" % os.path.basename(path))
                elif _tests_naming(g, root, n)[0]:
                    named, why = _tests_naming(g, root, n)
                    probably = named
                    L.append("\n✅ Maybe reached by tests: " + ", ".join("`%s`" % os.path.basename(t) for t in named[:4])
                             + " (%s; Witness can't follow the calls)" % why)
                else:
                    L.append("\n⚠️ No test calls this function or even names it or its module.")
                    risk += 20
        if st != "D":
            facts.append({"id": i, "path": path, "name": name, "status": st, "line": line,
                          "behaviour": ch if st == "M" else [], "outside": outside, "tests": tests,
                          "outsideAt": ["%s:%s" % (g.nodes[c]["path"], ln) for c, ln in outside[:3]],
                          "routeTests": hits, "sigChanged": sig_changed, "probably": probably})
        fs = [f for f in n.get("findings") or [] if not (st == "M" and sig_changed and f["text"].startswith("Signature of"))]
        if fs:
            L.append("")
            L += [say(f) for f in fs[:4]]
            risk += 100 * len(fs)
        if risk < 20:  # tested and used only inside the change: nothing a reviewer needs to be told
            continue
        body = "\n".join(L)
        same = re.sub(r"/blob/[^/)]+/", "/blob/", body)  # a new push changes the links, not the comment
        key = "%s::%s::%s" % (path, name, hashlib.sha1(same.encode()).hexdigest()[:8])
        out.append({"path": path, "line": line, "side": side, "body": body, "key": key, "risk": risk,
                    "fn": sorted({name, n.get("qual") or name}),
                    # a claim: a finding, changed parameters with calls left behind, a removed function still called
                    "claim": any(_proof(f) for f in fs) or sig_changed or st == "D",
                    "kind": "removed-still-called" if st == "D" else "params-changed" if sig_changed else next(
                        ("detector:%s" % f.get("detector") for f in fs if _proof(f)), "facts"),
                    "blocking": any(_proof(f) for f in fs)})
        posted.add(i)
    out += _loose_findings(g, root, base, changed_files, hunks, posted)
    out.sort(key=lambda c: -c["risk"])
    return out[:MAX_COMMENTS]


def old_test_comment(ctx, b, diffs=None):
    """A test that passed on the base fails when the base's version of it runs on this change's code. Placed on the
    changed function the test calls (the test's own line is usually not part of the diff)."""
    root, base = ctx["root"], ctx["base"]
    name = b["test"].split("::")[-1].split("[")[0]
    src = []
    try:
        lines = C._show(root, "%s:%s" % (base, b["path"])).splitlines()
        for k, t in enumerate(lines):
            m = re.match(r"(\s*)(async\s+)?def %s\b" % re.escape(name), t)
            if m:
                ind = len(m.group(1))
                src = [t]
                for u in lines[k + 1:]:
                    if u.strip() and len(u) - len(u.lstrip()) <= ind and not u.lstrip().startswith(("#", ")")):
                        break
                    src.append(u)
                break
    except Exception:  # noqa: BLE001
        pass
    body_text = "\n".join(src)
    facts = [f for f in ctx.get("facts", []) if f.get("status") in ("A", "M")]
    called = [f for f in facts if re.search(r"\b%s\b" % re.escape(f["name"].split(".")[-1]), body_text)]
    called += [f for f in facts if b["path"] in (f.get("tests") or []) and f not in called]  # reached, not named
    # where the failure went: its traceback first, then a reached function Witness saw return a different value
    # a frame names a function and its file: a same-named method elsewhere is not the one the failure went through
    frames = b.get("frames") or []
    at_frame = lambda f: [k for k, (p, _, fn) in enumerate(frames) if fn == f["name"].split(".")[-1] and
                          (p.endswith(f["path"]) or f["path"].endswith(p))]
    traced = sorted((f for f in called if at_frame(f)), key=lambda f: -max(at_frame(f)))
    if not traced and len(called) > 1 and diffs:
        from .diffexec import precision_only
        moved = {d["fn"].get("id") for d in diffs if not precision_only(d)}
        traced = [f for f in called if f["id"] in moved][:1]
    called = traced + [f for f in called if f not in traced]
    at = (called or facts or [None])[0]
    edited = {"edited": "\n\nThis pull request also **edited that test**. Was it changed to match new behaviour "
                        "that the old version caught as wrong?",
              "deleted": "\n\nThis pull request also **deleted that test**."}.get(b["edited"], "")
    body = ("🔴 **A test that passed before this change fails after it.** Witness ran `%s` from the base branch "
            "against this pull request's code (in a sandbox, twice, no AI): it passes on the base and fails on the "
            "new code%s.%s" % (b["test"], (": `%s`" % C.clip(b["message"], 300)) if b["message"] else "", edited))
    if traced and at_frame(at):
        body += "\n\nThe failure goes through `%s`, changed here." % at["name"]
    elif traced:
        body += "\n\nThe test reaches `%s`, changed here, which Witness saw return a different value when run." % at["name"]
    elif called:
        body += "\n\nThe test reaches `%s`, changed here." % at["name"]
    path, line = (at["path"], at["line"]) if at else (b["path"], 1)
    return {"path": path, "line": line, "side": "RIGHT", "body": body, "key": "oldtest::%s" % b["test"], "kind": "old-test-fails",
            "risk": 900, "blocking": True, "fn": [name] + ([at["name"]] if called else [])}


def merge_same_line(first, rest):
    """One comment per line: a failing old test placed on a function that already has its card absorbs the card, so
    the reader gets the failure and its likely cause (changed parameters, broken callers) together, once."""
    out, at = [], {}
    for c in list(first) + list(rest):
        f = at.get((c["path"], c["line"]))
        if f is None:
            if c in first:  # only a failing test's comment collects others; two cards never merge with each other
                at[(c["path"], c["line"])] = c
            out.append(c)
            continue
        f["body"] += "\n\n" + c["body"]
        f["fn"] = sorted(set(f.get("fn") or []) | set(c.get("fn") or []))
    return out


def say(f):
    """One finding as a comment line; one the author allowed in the code shows their reason instead of an alarm."""
    if f.get("allowed"):
        return "✅ Allowed by the author (`witness: allow %s`): %s\n   _%s_" % (f.get("detector"), f["allowed"], f["text"])
    return "%s %s" % (SEV.get(f.get("severity"), "•"), f["text"])


def _loose_findings(g, root, base, changed_files, hunks, posted):
    """Serious findings the per-function comments didn't carry: in tests (a deleted or loosened test), at file level
    (a committed secret) or on a function with nothing else to say. Each goes on its own line."""
    out = []
    for nd in g.nodes:
        if nd["id"] in posted or nd.get("path") not in changed_files:
            continue
        for f in nd.get("findings") or []:
            if f.get("severity") not in ("critical", "high") or f.get("allowed"):
                continue
            path, line = nd["path"], f.get("line") or 1
            h = hunks.setdefault(path, _hunk_lines(root, base, path))
            side = "RIGHT" if line in h["RIGHT"] else "LEFT" if line in h["LEFT"] else None
            if side is None:
                continue
            body = "%s %s" % (SEV[f["severity"]], f["text"])
            key = "%s::%d::%s" % (path, line, hashlib.sha1(f["text"].encode()).hexdigest()[:8])
            if _proof(f):
                out.append({"path": path, "line": line, "side": side, "body": body, "key": key, "blocking": True,
                            "kind": "detector:%s" % f.get("detector"), "risk": 600 if f["severity"] == "critical" else 400})
            else:  # a question: listed under "Also worth a look", not posted on the line
                out.append({"path": path, "line": line, "side": side, "body": body, "key": key, "claim": False,
                            "kind": "detector:%s" % f.get("detector"),
                            "risk": 50})
    return out


def _plain(ai):
    """The AI results without the graph objects, for --json."""
    if not ai:
        return None
    strip = lambda cl: {k: v for k, v in cl.items() if k != "fn"} | (  # noqa: E731
        {"function": cl["fn"]["name"]} if "fn" in cl else {})
    return {k: ([strip(c) for c in v] if isinstance(v, list) else v) for k, v in ai.items()}


def _api(method, url, token, data=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "witness-review"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"null")


def post(cs, slug, pr, sha, token, api="https://api.github.com", summary=None):
    """Post the comments not already on the pull request, as one review. Returns how many were posted."""
    base = "%s/repos/%s/pulls/%s" % (api, slug, pr)
    seen, page = set(), 1
    while True:
        got = _api("GET", "%s/comments?per_page=100&page=%d" % (base, page), token) or []
        for c in got:
            seen.update(re.findall(r"<!-- witness:(.*?) -->", c.get("body") or ""))
        if len(got) < 100:
            break
        page += 1
    new = [c for c in cs if c["key"] not in seen]
    if not new:
        return 0
    def one(c):
        from .learn import kind_of
        return {"path": c["path"], "line": c["line"], "side": c["side"],
                "body": c["body"] + "\n\n" + MARK % c["key"] + "\n<!-- witness-kind:%s -->" % kind_of(c)}
    body = summary or "**Witness** found %d thing%s worth checking outside the diff. Read from the code, without AI." % (
        len(new), "" if len(new) == 1 else "s")
    try:
        _api("POST", base + "/reviews", token, {"commit_id": sha, "event": "COMMENT", "body": body,
                                                "comments": [one(c) for c in new]})
        return len(new)
    except urllib.error.HTTPError as e:
        if e.code != 422:
            raise
    n = 0  # a line GitHub can't place fails the whole review: post one by one and skip those
    for c in new:
        try:
            _api("POST", base + "/comments", token, dict(one(c), commit_id=sha))
            n += 1
        except urllib.error.HTTPError as e:
            print("witness: skipped a comment on %s:%d (%s)" % (c["path"], c["line"], e.code), file=sys.stderr)
    return n


STATIC_HEAD = "\n**Return and error paths changed in the code**"


def overrule(cs, ledger):
    """A run beats a reading: where Witness ran a function's old and new versions and they behaved the same, its
    static notes about changed return and error paths are dropped from the comment (they'd contradict the run)."""
    same = {x["name"] for x in ledger if x.get("outcome") == "same"}
    same -= {x["name"] for x in ledger if x.get("outcome") == "differs"}
    for c in cs:
        if not set(c.get("fn") or ()) & same or STATIC_HEAD not in c["body"]:
            continue
        head, rest = c["body"].split(STATIC_HEAD, 1)
        tail = rest.split("\n\n", 1)[1] if "\n\n" in rest else ""
        c["body"] = (head.rstrip() + ("\n\n" + tail if tail else "")).strip()


PRESERVE = re.compile(r"\b(refactor\w*|renam\w*|clean[- ]?up|tidy|restructur\w*|reorgani[sz]\w*|extract\w*|"
                      r"simplif\w*|dedup\w*|no (functional |behaviou?r(al)? )?changes?|non-functional|chore|"
                      r"move[sd]?\b|split\w*|inline[sd]?)\b", re.I)
CHANGE = re.compile(r"\b(fix\w*|feat\w*|add\w*|support\w*|implement\w*|introduc\w*|chang\w*|new|enabl\w*|allow\w*|"
                    r"bug\w*|handl\w*|updat\w*|correct\w*|prevent\w*|now)\b", re.I)


def stated_intent(ctx):
    """("preserve" | "change" | None, the words that said so): what the pull request says about behaviour, from its
    title and description (--intent, or the GitHub event) and its commit subjects. "no behaviour change" wins."""
    texts = [(ctx or {}).get("intent") or ""]
    ev = os.environ.get("GITHUB_EVENT_PATH")
    if ev and os.path.exists(ev):
        try:
            pr = json.load(open(ev)).get("pull_request") or {}
            texts += [pr.get("title") or "", pr.get("body") or ""]
        except (OSError, ValueError):
            pass
    if ctx and ctx.get("root") and ctx.get("base"):
        texts.append(C.git(ctx["root"], "log", "--format=%s", "%s..HEAD" % ctx["base"]) or "")
    text = "\n".join(texts)
    m = re.search(r"no (functional |behaviou?r(al)? )?changes?|non-functional", text, re.I)
    if m:
        return "preserve", m.group(0)
    p, c = PRESERVE.search(text), CHANGE.search(text)
    if p and not c:
        return "preserve", p.group(0)
    return ("change", c.group(0)) if c else (None, "")


def _gist(body):
    """A card's title and its first fact, on one line."""
    lines = [x.strip() for x in body.split("\n") if x.strip()]
    head = lines[0][:80] if lines else ""
    first = next((x for x in lines[1:] if x.startswith(("🔴", "🟠", "🟡", "⚠️"))), "") or \
        next((x for x in lines[1:] if not x.startswith(("- ", "✅"))), "")
    first = re.sub(r"\*\*|\s*\(read from the code.*?\)", "", first).rstrip(":")
    return (head + (" · " + first[:110] if first and head.startswith("**`") else ""))[:200]


# Static checks whose finding is a fact anyone can verify in the diff or a registry, with a concrete harm: a committed
# secret, a weakened security setting, a dependency that doesn't exist, a removed function still called, a destructive
# schema change, a test deleted, skipped or loosened. Only these go on a line without a run behind them. The rest are
# questions (error handlers, a removed check, special-casing, injection-prone calls): labelled mostly noise when posted
# inline (moved checks, deliberate fallbacks), so they go to "Also worth a look" unless running the code shows harm.
PROOF_DETECTORS = {"D-S2", "D-S3", "D-H1", "D-R3", "D-O3", "D-T1", "D-T2", "D-T3", "D-T6"}


FINDING_MARKS = ("🔴", "🟠")  # high and medium: low ones stay out of the summary


def _proof(f):
    if f.get("allowed"):
        return False
    if f.get("detector") == "D-R4" and f.get("severity") in ("critical", "high") and _removed_access(f):
        return True  # a removed access check lets the wrong person in: missing it costs far more than one comment
    return f.get("detector") in PROOF_DETECTORS and f.get("severity") in ("critical", "high")


def _removed_access(f):
    from .detectors import guards_access
    m = re.search(r"Check removed from .*?`if (.+?) → ", f.get("text") or "")
    return bool(m) and guards_access(m.group(1))


QUIET = 100  # below this a per-function card holds only context (reach, static return paths, callers), no claim
UNTESTED_ONLY = 20


LEAD_WHY = {"unsure": "its experiments neither showed it nor ruled it out",
            "bug": "the model judged it a bug, but no experiment showed the two versions differ",
            "no answer": "the check didn't finish",
            "not tried": "it checks the riskiest functions first and didn't reach this one",
            "no run": "running this pull request's code isn't allowed here",
            "not python": "Witness runs only Python code, so it couldn't check this",
            "new": "it's a new function, so there's no old version to compare it with",
            "different": "its experiment tested a different concern on this function"}


def open_leads(ctx, diffs, ai):
    """The AI reviewer's findings (leads) that running code neither proved nor cleared, one comment per function
    with every such finding on it. On a function that already carries a proven bug, the finding that was proven is
    left out and the others still posted; a function where the evidence showed the new result is right gets none."""
    from . import proofs as P
    import hashlib
    proven = {}  # fn id -> the lead texts proven there ("" when the proof names none: then no lead is dropped)
    for d in diffs or []:
        if (d.get("judge") or {}).get("verdict") == "bug":
            proven.setdefault(d["fn"]["id"], []).append(str(d["judge"].get("prosecuted") or ""))
    claimed = {}  # fn id -> lines of AI claims posted elsewhere (proven, or the first unproven one)
    for k, cl in enumerate((ai or {}).get("proven", []) + (ai or {}).get("unproven", [])[:1]):
        claimed.setdefault(cl["fn"].get("id"), []).append(int(P._int(cl.get("line")) or 0))
        if k < len((ai or {}).get("proven", [])):
            proven.setdefault(cl["fn"].get("id"), [])
    tried = ctx.get("lead_verdicts") or {}
    out, seen = [], set()
    for l in ctx.get("leads") or []:
        fid = l.get("id")
        if fid in seen or not l.get("path"):
            continue
        seen.add(fid)
        verdict, why, about = (tuple(tried.get(fid, ("not tried", ""))) + ("",))[:3]
        if not l["path"].endswith(".py") and verdict == "not tried":
            verdict, why = "not python", ""
        mine = [x for x in ctx["leads"] if x.get("id") == fid]
        # the verdict settles only the lead it names: "intended" clears that one, a proven bug is posted on its own
        if not about and len(mine) == 1:
            about = mine[0]["issue"]  # one concern: the verdict is about it (as prosecute() records it)
        # only evidence settles a lead: "intended" (the new result shown right) clears it, a conviction posts it as a
        # proven bug. A "bug" verdict Witness couldn't show settles nothing: that lead is posted, saying so
        convicted = any(p and about and about[:80] == p[:80] for p in proven.get(fid, []))
        settled = about[:80] if about and (verdict == "intended" or (verdict == "bug" and convicted)) else ""
        mine_all = list(mine)
        mine = [x for x in mine if not (settled and x["issue"][:80] == settled)
                and not any(p and x["issue"][:80] == p[:80] for p in proven.get(fid, []))
                and not any(ln and abs(int(x["line"]) - ln) <= 2 for ln in claimed.get(fid, []))]
        if not mine:
            continue
        if settled or (fid in proven and len(mine_all) > len(mine)):
            verdict, why = "different", ""  # what's left wasn't the concern the experiment tested
        issues = [C.clip(x["issue"], 500) for x in mine]
        found = issues[0] if len(issues) == 1 else "\n" + "\n".join("- " + x for x in issues[:6])
        also = ("Also raised by the AI reviewer" if fid in proven else "Possible bug") if len(issues) == 1 else \
            ("Also raised by the AI reviewer" if fid in proven else "Possible bugs")
        body = ("🟠 **%s (AI review, not proven)** in `%s`: %s\n\nWitness tried to show %s by running the old and new "
                "code and couldn't: %s%s. Check %s yourself.") % (
                    also, l["function"], found,
                    "it" if len(issues) == 1 else "them", LEAD_WHY.get(verdict, verdict),
                    " (%s)" % C.clip(why, 300) if why and verdict in ("unsure", "bug") else "",
                    "it" if len(issues) == 1 else "them")
        # keyed on the function and where, not the AI's wording, which changes each push: posted once, not per push
        key = "%s::%s::lead" % (l["path"], l["function"])  # one per function: a push that moves lines reposts nothing
        out.append({"path": l["path"], "line": int(mine[0]["line"]), "side": "RIGHT", "body": body, "key": key,
                    "risk": P.AI_OPEN, "claim": True, "kind": "ai-unproven"})
    for l in ctx.get("loose_leads") or []:
        body = ("🟠 **Possible bug (AI review, not proven)**: %s\n\nThis isn't in a function Witness can run, so it "
                "couldn't check it. Check it yourself.") % C.clip(l["issue"], 900)
        key = "%s::%d::lead::%s" % (l["path"], l["line"], hashlib.sha1(l["issue"].encode()).hexdigest()[:8])
        out.append({"path": l["path"], "line": int(l["line"]), "side": "RIGHT", "body": body, "key": key,
                    "risk": P.AI_OPEN, "claim": True, "kind": "ai-unproven"})
    return out


def _lead_text(body):
    """The finding itself, out of a "Possible bug (AI review, not proven)" comment (its bullets, if several)."""
    bullets = [x[2:] for x in body.split("\n\n", 1)[0].split("\n")[1:] if x.startswith("- ")]
    if bullets:
        return "; ".join(bullets)
    first = body.split("\n", 1)[0]
    return re.sub(r"^.*?\*\*(?:Possible bugs?|Also raised by the AI reviewer) \(AI review, not proven\)\*\*(?: in `[^`]+`)?:?\s*",
                  "", first)


def plan(cs, ctx=None, ai=None, max_inline=3, diffs=None):
    """(inline comments, review summary). Proven bugs first, then the strongest facts, then at most one unproven
    question; past the budget, one line each in the summary, with the risky changed code no test reaches."""
    from . import proofs as P
    ordered = []
    if ai:
        ordered += [P.comment_for(ctx, cl) for cl in ai["proven"]]
    # broken callers first: the strongest fact, and the one a reviewer can act on at once
    ordered += [c for c in cs if c.get("risk", 0) >= 500]
    seen_change = []
    if diffs:
        from . import diffexec as D
        sig = {f["name"] for f in (ctx or {}).get("facts", []) if f.get("sigChanged")}
        shown = [d for d in diffs if (d.get("judge") or {}).get("verdict") != "intended"
                 and not (d["fn"].get("name") in sig and re.search(r"TypeError.*(positional argument|keyword "
                                                                   r"argument|takes \d+)", str(d.get("after"))))]
        # a behaviour change is a finding when the change says it keeps behaviour (a refactor), or an AI judge with
        # the author's intent called it a bug; in a change meant to change behaviour it is context for the summary
        intent, said = stated_intent(ctx)
        for d in shown:
            if D.precision_only(d):  # same value, more or fewer decimal places: worth knowing, not a wrong result
                seen_change.append(d)
            elif intent == "preserve" or (d.get("judge") or {}).get("verdict") in ("bug", "unsure"):
                c = D.comment_for(ctx, d)
                if intent == "preserve":
                    c["body"] += "\n\nThis pull request says it keeps behaviour (\"%s\")." % said
                ordered.append(c)
            else:
                seen_change.append(d)
    # the AI's findings that running code didn't confirm still go on the line, marked "not proven": a filter that
    # posts only proven bugs threw away correct findings a model alone would have posted. Only a finding the
    # evidence cleared (the new result shown to be right) is dropped.
    if ai and ai["unproven"]:
        ordered.append(P.question_for(ctx, ai["unproven"][0]))
    leads = open_leads(ctx or {}, diffs, ai)
    ordered += leads
    ordered += [c for c in cs if c.get("risk", 0) < 500]
    # past the budget, serious static findings (a secret, a removed check, a deleted test) still go inline:
    # in a summary line they are easy to miss, and they are what blocks the merge
    # a comment on a line must say something specific: a finding, a broken caller, a behaviour seen by running code.
    # A card that only says "no test reaches this" or "these return paths changed" (read, not run) goes in the
    # summary: on a clean pull request such cards were most of what was posted, and readers learn to skip them
    # what this repository's developers rarely act on goes in the summary, not on the line (see learn.py)
    from .learn import NEVER_QUIET, kind_of
    hush = set((ctx or {}).get("learned_quiet") or ()) - NEVER_QUIET
    if hush:
        ordered = [dict(c, claim=False, blocking=False, risk=min(c.get("risk", 0), QUIET - 1), hushed=True)
                   if kind_of(c) in hush else c for c in ordered]
    loud = [c for c in ordered if c.get("claim", c.get("risk", QUIET) >= QUIET) or c.get("blocking")]
    quiet = [c for c in ordered if c not in loud and (c.get("risk", 0) > UNTESTED_ONLY or c.get("hushed"))]  # untested-only: guidance says it
    # a bug shown by running code always gets its own line: a cap that pushed two proven bugs (an authorisation
    # bypass, a cross-tenant delete) into a summary line hid the review's most important findings
    must = lambda c: c.get("blocking") or kind_of(c) in NEVER_QUIET
    inline = loud[:max_inline] + [c for c in loud[max_inline:] if must(c)]
    rest = [c for c in loud[max_inline:] if not must(c)] + quiet
    S = []
    if ai or (ctx or {}).get("leads") is not None:
        ai = ai or {"proven": [], "unproven": [], "edges": [], "loose": []}
        shown_n = len(ai["proven"]) + sum(1 for d in diffs or [] if (d.get("judge") or {}).get("verdict") == "bug")
        open_n = (1 if ai["unproven"] else 0) + len(leads)
        cost = ai.get("total_cost", ai.get("cost"))
        S.append("**Witness** reviewed this pull request with AI and checked what it found against the code: %d "
                 "bug%s shown by running the old and new code, %d possible bug%s it couldn't confirm (marked \"not "
                 "proven\": check those yourself). Callers and tests are read from the code%s." % (
                     shown_n, "" if shown_n == 1 else "s", open_n, "" if open_n == 1 else "s",
                     " (AI cost $%.2f)" % cost if cost else ""))
    elif diffs is not None:
        led = (ctx or {}).get("ledger") or []
        ran = sorted({x["name"] for x in led if x.get("outcome") in ("same", "differs")})
        if ran:
            S.append("**Witness** read these from the code, without AI, and ran the old and new versions of %d changed "
                     "function%s (%s) on real inputs." % (len(ran), "" if len(ran) == 1 else "s",
                                                          ", ".join("`%s`" % x for x in ran[:5])))
        elif not led:
            S.append("**Witness** read these from the code, without AI. No changed Python function to run.")
        else:
            why = sorted({x.get("reason", "")[:80] for x in led if x.get("reason")})[:2]
            S.append("**Witness** read these from the code, without AI. It tried to run the changed functions but "
                     "ran none%s." % (" (%s)" % "; ".join(why) if why else ""))
    else:
        S.append("**Witness** read these from the code, without AI.")
    if ai and ai.get("edges"):
        S.append("\n**Behaviour changed for inputs nothing is known to pass** (proven with a test, but no caller or "
                 "test passes these, so they're not posted as bugs):")
        S += ["- `%s` · %s: %s" % (e["fn"]["name"], e["trigger"], C.clip(e["consequence"], 200)) for e in ai["edges"]]
    extra = [c for c in rest if kind_of(c) == "ai-unproven"]
    rest = [c for c in rest if kind_of(c) != "ai-unproven"]
    if ai and (ai["unproven"][1:] or ai.get("loose") or extra):
        S.append("\n**Possible bugs the AI reviewer raised, not proven** (Witness couldn't confirm these by running "
                 "code; check them yourself):")
        S += ["- `%s:%s` · %s" % (u["fn"]["path"], u.get("line"), C.clip(u.get("consequence"), 240))
              for u in ai["unproven"][1:]]
        S += ["- `%s:%s` · %s" % (u.get("file"), u.get("line"), C.clip(u.get("consequence") or u.get("issue"), 240))
              for u in ai.get("loose") or []]
        listed = {tuple(x.split("`")[1].rsplit(":", 1)) for x in S if x.startswith("- `")}
        S += ["- `%s:%s` · %s" % (c["path"], c["line"], C.clip(_lead_text(c["body"]), 240)) for c in extra
              if (c["path"], str(c["line"])) not in listed]
    if seen_change:
        from .diffexec import say_pair
        S.append("\n**Behaviour changes Witness saw by running the old and new code** (no AI; check each is what this "
                 "pull request means to do):")
        from .diffexec import precision_only
        S += ["- `%s`: the old code %s, the new code %s%s" % ((d["call"][:120],) + say_pair(d["before"], d["after"]) + (
            " (same value, different number of decimal places: what gets serialised or shown changes)"
            if precision_only(d) else "",)) for d in seen_change[:6]]
    meant = [d for d in diffs or [] if (d.get("judge") or {}).get("verdict") == "intended"]
    if meant:
        S.append("\n**Behaviour changes that look intended** (Witness ran both versions; an AI judged these as the "
                 "point of the change):")
        S += ["- `%s`: %s" % (d["call"][:120], C.clip(d["judge"]["why"], 240)) for d in meant]
    said = {x for c in inline for x in c.get("fn") or []}
    rest = [c for c in rest if c.get("hushed") or not (set(c.get("fn") or []) & said and c.get("risk", 0) < QUIET)]
    # every finding gets its own line: one line per function, picked by position, once hid a removed admin check
    # behind another finding of the same function
    lines = []
    for c in rest:
        found = [x.strip() for x in c["body"].split("\n") if x.strip().startswith(FINDING_MARKS)]
        head = c["body"].split("\n", 1)[0].strip()[:80] if found and c["body"].startswith("**`") else ""
        if found:
            lines += ["- `%s:%d` %s%s" % (c["path"], c["line"], head + " · " if head else "", C.clip(x, 260)) for x in found]
        else:
            g = _gist(c["body"])
            if " · " in g or c.get("hushed"):  # a bare function name tells the reader nothing
                lines.append("- `%s:%d` %s" % (c["path"], c["line"], g))
    if lines:
        S.append("\n**Also worth a look:**")
        S += lines
    if (ctx or {}).get("learned_line"):
        S.append("\n_%s_" % ctx["learned_line"])
    G = guidance(ctx, diffs)
    if G:
        S.append("\n**To make this pull request easier to trust:**")
        S += ["- " + g for g in G]
    return inline, "\n".join(S)


BRANCH = re.compile(r"^\s*(if|elif|else\b|for|while|try|except|catch|case|switch|match)\b|\?.*:|&&|\|\||\band\b|\bor\b")
COMMENT_START = ("#", "//", "*", '"' * 3, "'" * 3)


def _has_logic(ctx, f):
    """A function worth a test: some branching or a body of some length. A getter or a one-line wrapper with no test
    is not news to a reviewer."""
    g, root = ctx.get("g"), ctx.get("root")
    if g is None or root is None or f.get("id") is None:
        return True
    n = g.nodes[f["id"]]
    body = [x for x in C._lines(root, n["path"])[n["line"]:n.get("end") or n["line"]]
            if x.strip() and not x.strip().startswith(COMMENT_START)]
    return len(body) >= 8 or sum(1 for x in body if BRANCH.search(x)) >= 2


def guidance(ctx, diffs=None):
    """Concrete steps for the author, each from a fact Witness has (never a style opinion): callers to update,
    behaviour changes to state or pin with a test, changed code no test reaches."""
    if not ctx:
        return []
    facts = ctx.get("facts", [])
    out = []
    for f in facts:
        if f.get("sigChanged") and f.get("outside"):
            out.append("Update the %d call%s to `%s` outside this pull request, or keep the old parameters working "
                       "(first: `%s`)." % (len(f["outside"]), "" if len(f["outside"]) == 1 else "s", f["name"],
                                          (f.get("outsideAt") or ["?"])[0]))
    changed = []
    for d in diffs or []:
        name = (d.get("fn") or {}).get("name")
        if (d.get("judge") or {}).get("verdict") == "intended" or name in changed:
            continue
        changed.append(name)
    if changed:  # one line for all of them: the summary already shows each old and new result
        out.append("%s now behave%s differently when run. If that's intended, say so in the description and add a test "
                   "that pins the new result; if not, it's a bug." % (
                       ", ".join("`%s`" % x for x in changed[:4]) + (" and %d more" % (len(changed) - 4)
                                                                    if len(changed) > 4 else ""),
                       "s" if len(changed) == 1 else ""))
    # what the tests did when Witness ran them beats what the code seems to say
    ran = {(e["path"], e["name"].split(".")[-1]): e["outcome"] for e in ctx.get("ledger") or []}
    seen_run = {k for k, o in ran.items() if o in ("same", "differs", "regressed")}
    # the run records the tests from before this change: a function this change's own tests reach isn't "not called"
    not_called = [f for f in facts if f.get("status") == "M" and ran.get((f["path"], f["name"].split(".")[-1])) ==
                  "not reached" and f.get("name") not in changed and not f["tests"] and not f["routeTests"]
                  and not f.get("probably")]
    if not_called:
        names = ", ".join("`%s` (`%s:%s`)" % (f["name"], f["path"], f["line"]) for f in not_called[:4])
        out.append("Witness ran the tests from before this change and none of them called %s%s. A test that does "
                   "would let reviewers and Witness's behaviour diff check %s." % (
                       names, " and %d more" % (len(not_called) - 4) if len(not_called) > 4 else "",
                       "it" if len(not_called) == 1 else "them"))
    for b in ctx.get("rewritten") or []:
        out.append("The base branch's version of `%s` fails on this pull request's code, and this pull request %s "
                   "that test. If the old behaviour was wrong, say why in the description." % (b["test"], b["edited"]))
    untested = [f for f in facts if f.get("status") in ("A", "M") and not f["tests"] and not f["routeTests"]
                and not f.get("probably") and f.get("name") not in changed and f not in not_called
                and (f["path"], f["name"].split(".")[-1]) not in seen_run and _has_logic(ctx, f)]
    if untested:  # one line: the same advice repeated per function was most of the guidance, and read as noise
        names = ", ".join("`%s` (`%s:%s`)" % (f["name"], f["path"], f["line"]) for f in untested[:4])
        more = " and %d more" % (len(untested) - 4) if len(untested) > 4 else ""
        py = any(f["path"].endswith(".py") for f in untested)
        out.append("No test calls or even names %s%s. A test for %s would let reviewers%s trust %s." % (
            names, more, "it" if len(untested) == 1 else "the riskiest of these",
            " and Witness's behaviour diff" if py else "", "it" if len(untested) == 1 else "them"))
    return out[:10]


def learned(ctx, slug, token, api="https://api.github.com", pr=None):
    """Read how often this repository's developers acted on each kind of Witness comment (learn.py) into ctx.
    Best effort: a history that can't be read changes nothing."""
    from . import learn as L
    try:
        r = L.rates(L.history(lambda p: _api("GET", api + p, token), slug))
    except Exception as e:  # noqa: BLE001 - learning must never stop the review being posted
        print("witness: could not read past review comments to learn from (%s)" % e, file=sys.stderr)
        return
    ctx["learned"] = r
    ctx["learned_quiet"] = L.quiet_kinds(r, pr)
    ctx["learned_line"] = L.summary_line(r, ctx["learned_quiet"])


def ai_mode(a, ctx, backend):
    """Turn the AI review on by default when a model is reachable (a sets run, judge and ai), or note why not."""
    if os.environ.get("WITNESS_IN_BEHAVIOUR_CHECK"):  # started by another Witness command: never a model call
        a.ai = a.judge = False
        return
    if a.no_ai or os.environ.get("WITNESS_AI", "").lower() in ("off", "0", "false", "no"):
        return
    # a split run (WITNESS_EXPLAIN=queue) has no model here but queues its questions for another machine
    has_ai = backend or os.environ.get("WITNESS_EXPLAIN", "").lower() == "queue"
    if has_ai and os.environ.get("WITNESS_NO_RUN"):  # e.g. a fork's pull request: review, run nothing
        ctx["leads_only"] = True
    elif has_ai:  # AI first: the review is the model's, and Witness checks it against the code
        a.run = a.judge = a.ai = True
    elif not (a.ai or a.judge):  # asked for by name: keep it, each question reports why it got no answer
        ctx["no_ai"] = ("No AI model was available (no Claude login or ANTHROPIC_API_KEY), so this review has "
                        "only Witness's exact checks, which miss most bugs.")


def _stage(ctx, name, fn, default):
    """Runs one AI stage. A bug in it costs that stage, never the whole review: what the other stages found is still
    posted, and the review says a part is missing."""
    try:
        return fn()
    except Exception:  # noqa: BLE001
        import traceback
        print("witness: the %s stage failed; the review continues without it\n%s" % (name, traceback.format_exc()),
              file=sys.stderr)
        ctx.setdefault("stage_errors", []).append(name)
        return default


def main(argv):
    ap = argparse.ArgumentParser(prog="witness-review pr-comments", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", required=True)
    ap.add_argument("--slug", help="owner/repo, for links and posting")
    ap.add_argument("--sha", help="the pull request's head commit (default: HEAD)")
    ap.add_argument("--pr", help="pull request number, with --post")
    ap.add_argument("--post", action="store_true", help="post as a review; the token is read from $GITHUB_TOKEN")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-ai", action="store_true", help="exact checks only, no AI (also WITNESS_AI=off). By "
                    "default Witness reviews with AI when it finds your Claude login or ANTHROPIC_API_KEY")
    ap.add_argument("--ai", action="store_true", help=argparse.SUPPRESS)  # on by default now; kept for old workflows
    ap.add_argument("--judge", action="store_true", help="with --run: have an AI judge each behaviour change "
                    "found by running code, a bug or intended; only bugs are posted on the line")
    ap.add_argument("--intent", help="with --judge: a file holding what the change is meant to do, in the author's "
                    "own words (the task given to the coding agent, or the PR description)")
    ap.add_argument("--max-inline", type=int, default=3, help="comments on lines; the rest go in the summary")
    ap.add_argument("--run", action="store_true", help="run changed functions' old and new versions on inputs "
                                                       "taken from the code (no AI; Python; I/O-free code only)")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.repo)
    if not C.git(root, "rev-parse", "--verify", "-q", a.base + "^{commit}").strip():
        # a typo (master for main) must not read as "nothing worth a comment"
        print("witness: --base %s is not a commit in %s" % (a.base, root), file=sys.stderr)
        return 1
    sha = a.sha or C.git(root, "rev-parse", "HEAD").strip()
    ctx = {}
    from . import explain as X
    ai_mode(a, ctx, X.backend())
    # said on every run, so a model call is never a surprise
    if a.ai or ctx.get("leads_only"):
        print("witness: AI review on (%s, via %s): the diff and the changed code are sent to Anthropic%s" % (
            os.environ.get("WITNESS_LEAD_MODEL", "claude-opus-5-5"), X.backend() or "the split-run queue",
            "; nothing from the pull request is run" if ctx.get("leads_only") else ""), file=sys.stderr)
    else:
        print("witness: AI off: exact checks only, nothing is sent to a model", file=sys.stderr)
    allc = comments(root, a.base, a.slug, sha, ctx)
    ai, diffs, spent, costs = None, None, 0.0, {}
    if (a.run or a.ai) and not os.environ.get("WITNESS_ALLOW_UNSANDBOXED"):
        from . import sandbox as SB
        if SB.kind() == "guard":  # don't run the pull request's code with only the in-process guard unless asked
            print("witness: behaviour check skipped: no OS sandbox here (bubblewrap missing or not allowed)",
                  file=sys.stderr)
            a.run = False
            if a.ai:  # the AI still reviews, but its experiments run code too: review only, as on a fork
                a.ai = a.judge = False
                ctx["leads_only"] = True
            ctx["skipped_run"] = ("No code was run: no OS sandbox here (bubblewrap missing or not allowed). Inside a "
                                  "container that is already isolated, set WITNESS_ALLOW_UNSANDBOXED=1.")
    if a.post and (a.run or a.ai):
        from . import sandbox as SB, diffexec as D
        if SB.kind() == "guard":  # only the in-process guard: run values could hold any file the job can read
            D.HIDE_VALUES = True
    if (a.run or a.ai) and ctx.get("facts") is not None and not os.environ.get("WITNESS_PYTHON"):
        from . import runenv as RE  # the project's own environment if there is one, else a new enough Python
        py, src = RE.resolve(root)
        os.environ["WITNESS_PYTHON"] = py
        print("witness: running the project's code with %s (%s)" % (py, src), file=sys.stderr)
    if (a.run or a.ai) and ctx.get("facts") is not None:
        from . import diffexec as D
        diffs, notes = D.check(ctx)
        from . import replay as R
        more, rnotes = R.check(ctx)
        diffs += [d for d in more if d["fn"]["id"] not in {x["fn"]["id"] for x in diffs}]
        notes += rnotes
        # skipped inside `review`'s behaviour check, which reads only the diffs and has its own run budget
        broke, onotes = ([], []) if os.environ.get("WITNESS_IN_BEHAVIOUR_CHECK") else R.old_tests(ctx)
        notes += onotes
        # a test this pull request rewrote is expected to fail in its old form: say so in the guidance, not on a line
        ctx["rewritten"] = [b for b in broke if b["edited"]]
        allc[:] = merge_same_line([old_test_comment(ctx, b, diffs) for b in broke if not b["edited"]], allc)
        for m in notes:
            print("witness: %s" % m, file=sys.stderr)
        overrule(allc, ctx.get("ledger") or [])
    if a.judge and ctx.get("facts") is not None and diffs is not None:
        from . import explore as E
        more, enotes, ecost = _stage(ctx, "explore", lambda: E.check(
            ctx, skip={d["fn"]["id"] for d in diffs if not d.get("variant")}), ([], [], 0))
        spent += ecost or 0
        costs["explore"] = ecost or 0
        diffs += more
        for m in enotes:
            print("witness: %s" % m, file=sys.stderr)
    if ctx.get("leads_only") and ctx.get("facts") is not None:
        from . import judge as J
        ls, costs["review"] = J.leads(ctx)
        J.record_leads(ctx, ls)
        ctx["lead_verdicts"] = {l["fn"]["id"]: ("no run", "") for l in ls}
        spent += costs["review"]
    if a.intent and os.path.exists(a.intent):
        ctx["intent"] = open(a.intent, errors="replace").read()
    if a.judge and diffs is not None and ctx.get("facts") is not None:
        from . import judge as J
        costs["judge"] = _stage(ctx, "judge", lambda: J.judge_all(ctx, diffs), 0) or 0
        for d in diffs:  # a change the judge never reached is still posted, as unsure
            d.setdefault("judge", {"verdict": "unsure", "why": ""})
        # leads from a model reviewing the diff alone, proven by running code or posted as not proven
        costs["prosecute"] = _stage(ctx, "prosecute", lambda: J.prosecute(ctx, diffs), 0) or 0
        spent += costs["judge"] + costs["prosecute"]
        for l in ctx.get("leads") or []:
            print("witness: lead on %s: %s" % (l["function"], l["issue"][:200]), file=sys.stderr)
        # a finding is posted as a bug only if experiments fail to disprove it
        costs["refute"] = _stage(ctx, "refute", lambda: J.refute(ctx, diffs), 0) or 0
        spent += costs["refute"]
        print("witness: AI cost by stage: %s" % ", ".join("%s $%.3f" % kv for kv in costs.items()), file=sys.stderr)
        for d in diffs:
            print("witness: judged %s: %s (%s)" % (d["fn"]["name"], d["judge"]["verdict"], d["judge"]["why"]),
                  file=sys.stderr)
    if diffs:
        soften(allc, ctx, diffs)
    if a.ai and ctx.get("facts") is not None:
        from . import proofs as P
        ai = _stage(ctx, "proofs", lambda: P.run_all(
            ctx, log=lambda m: print(m, file=sys.stderr), skip={d["fn"]["id"] for d in diffs or []}, diffs=diffs), None)
    if ai:  # the summary's cost covers every AI stage (explore, judge, prosecute, refute), not only the proofs
        ai["total_cost"] = round(spent + (ai.get("cost") or 0), 4)
    learn = os.environ.get("WITNESS_LEARN", "").lower()
    if a.post and a.slug and os.environ.get("GITHUB_TOKEN") and learn in ("on", "report"):
        learned(ctx, a.slug, os.environ["GITHUB_TOKEN"], pr=a.pr)
        if learn == "report" and "learned" in ctx:
            from . import learn as L
            ctx.pop("learned_quiet", None)
            ctx["learned_line"] = L.summary_line(ctx["learned"], set())
    cs, summary = plan(allc, ctx, ai, a.max_inline, diffs)
    if ctx.get("stage_errors"):  # never silent: the developer should know this review is missing a part
        summary += ("\n\nWitness hit an internal error in %s (%s), so that part of the review is missing; everything "
                    "else is above. Please report it: the error is in this run's log." % (
                        "one stage" if len(ctx["stage_errors"]) == 1 else "%d stages" % len(ctx["stage_errors"]),
                        ", ".join(ctx["stage_errors"])))
    if ctx.get("skipped_run"):  # said in the review itself, not only on stderr, so a silent review isn't misread
        summary += "\n\n" + ctx["skipped_run"]
    if ctx.get("no_ai"):
        summary += "\n\n" + ctx["no_ai"]
    if a.post:
        token = os.environ.get("GITHUB_TOKEN")
        if not (token and a.slug and a.pr):
            print("witness: --post needs --slug, --pr and $GITHUB_TOKEN", file=sys.stderr)
            return 1
        try:
            n = post(cs, a.slug, a.pr, sha, token, summary=summary)
        except urllib.error.HTTPError as e:
            hint = " (the workflow needs `permissions: pull-requests: write`; pull requests from forks get a " \
                   "read-only token)" if e.code in (401, 403, 404) else ""
            print("witness: could not post review comments: HTTP %d%s" % (e.code, hint), file=sys.stderr)
            return 0
        print("witness: posted %d review comment%s (%d already there)" % (n, "" if n == 1 else "s", len(cs) - n))
        return 0
    if a.json:
        print(json.dumps({"inline": cs, "summary": summary, "ai": _plain(ai),
                          "cost": round(spent + ((ai or {}).get("cost") or 0), 4),
                          "costs": {k: round(v, 4) for k, v in costs.items()},
                          "agreed": ctx.get("agreed", []),
                          "ledger": ctx.get("ledger", []),
                          "diffs": [{k: v for k, v in d.items() if k != "fn"} | {"function": d["fn"]["name"],
                                     "path": d["fn"].get("path"), "line": d["fn"].get("line")}
                                    for d in diffs or []]}, indent=2))
    else:
        for c in cs:
            print("── %s:%d (%s)\n%s\n" % (c["path"], c["line"], c["side"], c["body"]))
        if not cs:
            print("Nothing outside the diff worth a comment.")
        print("── summary\n" + summary)
    return 0
