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
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from . import again as AG
from . import agent as A
from . import configs
from . import codemap as C
from . import langs as L

MAX_COMMENTS = 20
MAX_SITES = 5
MARK = "<!-- witness:%s -->"
TAIL = re.compile(r"(\s*<!-- witness(-kind|-run)?:[^\n]*? -->)+\s*\Z")


def _mark(key):
    """The hidden marker that says a finding is posted: a hash, because a key holds names the pull request chose, and
    none of them may close the marker and open another finding's."""
    return MARK % hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:32]


def _said_text(body):
    """A comment's text as it is posted: a marker quoted in it (from the pull request's code) is only text."""
    return body.replace("<!-- witness", "&lt;!-- witness")


def _keys(body):
    """The markers at the very end of a comment, where Witness puts them (one quoted in the text is not a marker)."""
    m = TAIL.search(body or "")
    return set(re.findall(r"<!-- witness:(.*?) -->", m.group(0))) if m else set()


def server():
    """(its web address, its API, its GraphQL address) of the GitHub this runs on: github.com, or a company's own server.
    The job's token goes there and nowhere else."""
    env = lambda k: os.environ.get(k, "").rstrip("/")
    web = env("GITHUB_SERVER_URL") or "https://github.com"
    api = env("GITHUB_API_URL") or ("https://api.github.com" if web == "https://github.com" else web + "/api/v3")
    return web, api, env("GITHUB_GRAPHQL_URL") or re.sub(r"/v3$", "", api) + "/graphql"


def _me(token):
    """The login this token posts as. Anyone can write a marker; only Witness's own comments count as posted."""
    try:
        r = _api("POST", server()[2], token, {"query": "{ viewer { login } }"}) or {}
        return re.sub(r"\[bot\]$", "", r["data"]["viewer"]["login"])
    except Exception as e:  # noqa: BLE001 - unknown: a finding posted twice is better than one never posted
        print("witness: could not read which account posts the review (%s)" % e, file=sys.stderr)
        return None


def _posted(url, token, me):
    """This account's own comments at url, every page. With no account: everyone's."""
    mine, page = [], 1
    while True:
        got = _api("GET", "%s?per_page=100&page=%d" % (url, page), token) or []
        for c in got:
            if me is None or re.sub(r"\[bot\]$", "", (c.get("user") or {}).get("login") or "") == me:
                mine.append(c)
        if len(got) < 100:
            break
        page += 1
    return mine
SEV = {"critical": "🔴", "high": "🔴", "medium": "🟠", "low": "🟡"}


def _hunk_lines(root, base, path):
    """Line numbers a review comment can sit on: {'RIGHT': {...}, 'LEFT': {...}} from the 3-line-context diff, and the lines the change
    touched: one it added, or the one after a removed one."""
    out = {"RIGHT": set(), "LEFT": set(), "addedR": set(), "touched": set()}
    try:
        diff = C.file_diff(root, base, path, 3)
    except C.GitError:  # a path the AI made up, outside the repository
        return out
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
            out["touched"].add(new)
            new += 1
        elif ln.startswith("-"):
            out["LEFT"].add(old)
            out["touched"].add(new)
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
        return "[%s](%s/%s/blob/%s/%s#L%d)" % (label, server()[0], slug, sha, path, line)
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
    and say why. The static check alone can't tell an intended removal from an accidental one; running the code can.
    Never for an access check: the run and the AI's reading of it both take in what the pull request wrote."""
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
        if why is None or _removed_access({"text": c["body"]}):
            continue
        lines = c["body"].split("\n")
        for i, line in enumerate(lines):
            if line.startswith(("\U0001f534", "\U0001f7e0")):
                lines[i] = "\U0001f7e1" + line[1:] + " Witness ran both versions and judged this change intended: " + why
        c["body"] = "\n".join(lines)


def cannot_run(ctx):
    """[(path, line, name)]: functions whose changed lines are in none of the functions Witness knows, so never compared."""
    import ast
    g, out = (ctx or {}).get("g"), []
    if not getattr(g, "nodes", None) or not ctx.get("root"):
        return out
    for path in sorted(ctx.get("changed_files") or ()):
        info = g.files.get(path)
        if not path.endswith(".py") or not info or info.get("test"):
            continue
        lines = {n for n in _hunk_lines(ctx["root"], ctx["base"], path)["addedR"]}
        lines -= {n for f in info["funcs"] for n in range(f["start"], f["end"] + 1)}
        try:
            defs = [d for d in ast.walk(ast.parse("\n".join(C._lines(ctx["root"], path))))
                    if isinstance(d, (ast.FunctionDef, ast.AsyncFunctionDef))] if lines else []
        except (SyntaxError, ValueError, RecursionError):
            continue
        for d in defs:
            stub = any("overload" in ast.dump(x) for x in d.decorator_list)
            at = [n for n in lines if d.body[0].lineno <= n <= (d.end_lineno or 0)]
            if at and not stub:
                out.append((path, min(at), d.name))
                lines -= set(at)
    return out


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
        _stage(ctx if ctx is not None else {}, "exact checks", lambda: C.attach_findings(g, base), 0)
    changed_files = {g.nodes[i]["path"] for i in rv["changedFns"]}
    changed_files.update(C.names(root, "diff", "--name-only", base, "--"))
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
                L.append("\n🧪 Reached through its URLs by tests:")
                L += hits
            elif tests:
                L.append("\n🧪 Reached by tests: " + ", ".join("`%s`" % os.path.basename(t) for t in tests[:4]) +
                         (" and %d more" % (len(tests) - 4) if len(tests) > 4 else ""))
            else:
                by_name = _tests_by_name(g, root, n)
                script = [] if by_name else _tests_running_script(g, root, n)
                probably = by_name or script
                if by_name:
                    L.append("\n🧪 Probably reached by tests: " + ", ".join("`%s`" % os.path.basename(t) for t in by_name[:4])
                             + " (%s)" % by_name_why(n))
                elif script:
                    L.append("\n🧪 Probably reached by tests: " + ", ".join("`%s`" % os.path.basename(t) for t in script[:4])
                             + " (they run `%s` as a script)" % os.path.basename(path))
                elif _tests_naming(g, root, n)[0]:
                    named, why = _tests_naming(g, root, n)
                    probably = named
                    L.append("\n🧪 Maybe reached by tests: " + ", ".join("`%s`" % os.path.basename(t) for t in named[:4])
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
        fs.sort(key=lambda f: not _proof(f))
        if fs:
            at = 1 if _proof(fs[0]) and st != "D" else len(L)  # before changed parameters: a removed check matters more
            L[at:at] = [""] + [say(f) for f in fs[:4]]
            risk += 100 * len(fs)
        if risk < 20:  # tested and used only inside the change: nothing a reviewer needs to be told
            continue
        body = "\n".join(L)
        # a new push changes the links and moves lines, not the comment
        same = re.sub(r"(#L|:)\d+", "", re.sub(r"/blob/[^/)]+/", "/blob/", body))
        key = "%s::%s::%s" % (path, name, hashlib.sha1(same.encode()).hexdigest()[:8])
        out.append({"path": path, "line": line, "side": side, "body": body, "key": key, "risk": risk,
                    "fn": sorted({name, n.get("qual") or name}),
                    # a claim: a finding, changed parameters with calls left behind, a removed function still called
                    "claim": any(_proof(f) for f in fs) or sig_changed or st == "D",
                    "kind": "removed-still-called" if st == "D" else "params-changed" if sig_changed else next(
                        ("detector:%s" % f.get("detector") for f in fs if _proof(f)), "facts"),
                    "blocking": any(_proof(f) for f in fs), **_worst(name, [f for f in fs if _proof(f)], sig_changed)})
        posted.add(i)
    out += _loose_findings(g, root, base, changed_files, hunks, posted)
    out.sort(key=lambda c: -c["risk"])
    return out[:MAX_COMMENTS]


def _tampering(root, base):
    """The exact checks on the pull request's test files (a test deleted, skipped, its assertion weakened, the value
    it expects changed): one card each, on the line. An agent that edits a test until it passes hides the very
    behaviour change this review exists to show."""
    from . import __main__ as M, blocks, detectors as D
    changes = [fc for fc in M.changes_from_git(root, base) if not fc.formatting_only]
    from . import langs as L
    ours = [fc for fc in changes if fc.is_test or L.TEST_CONFIG.search(fc.path) or fc.path.endswith(".gitattributes")]
    if not ours:
        return []
    for fc in changes:
        if fc.lang:
            fc.head_mod = blocks.parse(fc.path, fc.head, fc.lang) if fc.head is not None else None
            fc.base_mod = blocks.parse(fc.path, fc.base, fc.lang) if fc.base is not None else None
    found = []
    moved = frozenset(D._squash(t) for fc in changes for _, t in fc.added if t.strip())
    for fc in ours:
        D.line_detectors(fc, found, moved)
    D.syntax_detectors(changes, found, M.repo_sources(root))
    seen, cards, of = set(), [], {fc.path: fc for fc in ours}
    # the most serious of a line first: "loose assertion" must not hide "assertion weakened" on the same one
    for f in sorted(found, key=lambda f: ["critical", "high", "medium", "low"].index(f["severity"])):
        if not f["detector"].startswith("D-T") or f["severity"] == "low" or (f["file"], f["line"]) in seen:
            continue
        seen.add((f["file"], f["line"]))
        fc = of.get(f["file"])
        tests = lambda m: [t for t in (m.functions if m else []) if t.is_test]
        test = next((t.qual for t in tests(fc and fc.head_mod) if t.start <= f["line"] <= t.end), None)
        if f["detector"] == "D-T1":  # it's gone from the new file: its name is in the finding
            test = next((t.qual for t in tests(fc and fc.base_mod) if D.code(t.qual, 60) in f["text"]), None)
        new = test and test not in {t.qual for t in tests(fc.base_mod)}
        cards.append({"path": f["file"], "line": f["line"], "side": "RIGHT", "key": "tamper:%s:%s" % (f["file"], f["line"]),
                      "risk": 900 if f["severity"] == "high" else 600, "claim": True, "kind": "test-tamper",
                      "test": test, "new_test": bool(new), "check": f["detector"], "said": f["text"],
                      "expects": f["text"] if f["detector"] == "D-T4" else None,
                      # a changed expected value may be what the change is for: a question, never an alarm
                      "severity": "high" if f["severity"] == "high" and f["detector"] != "D-T4" else "medium",
                      "body": "⚠️ **%s** (read from the code, no AI): %s" % (
                          "The test setup was changed" if f["detector"] == "D-T6" else "A test was changed", f["text"])})
    return cards


def setup_comments(ctx, cards):
    """One card per set of old tests that fail with the base branch's test setup and data, and pass with this pull request's.
    It says what happened, not who is right: the setup may follow a change the author meant."""
    out = []
    from .replay import INSTRUMENT
    for h in ctx.get("setup_hides") or []:
        what = "test setup" if all(map(INSTRUMENT.search, h["files"])) else "test setup and data files" if any(
            map(INSTRUMENT.search, h["files"])) else "data files"
        names = ", ".join("`%s`" % f for f in h["files"][:4]) + (" and more" if len(h["files"]) > 4 else "")
        one = len(h["tests"]) == 1
        alarm = any(c["path"] in h["files"] and "The test setup was changed" in c["body"] for c in cards)
        path = next((f for f in h["files"] if _hunk_lines(ctx["root"], ctx["base"], f)["addedR"]), h["files"][0])
        out.append({"path": path, "line": min(_hunk_lines(ctx["root"], ctx["base"], path)["addedR"] or {1}), "side": "RIGHT",
                    "key": "setup:%s" % hashlib.sha1("".join(h["tests"]).encode()).hexdigest()[:8], "risk": 950,
                    "claim": True, "kind": "test-setup", "severity": "high" if alarm else "medium",
                    "body": "⚠️ **%s without this pull request's %s** (%s). Witness ran %s from the base branch on "
                            "this pull request's code both ways: with the base branch's %s, with this pull request's %s. "
                            "Is that change meant to do that?" % (
                                "A test fails" if one else "%d tests fail" % len(h["tests"]), what, names,
                                ", ".join("`%s`" % t for t in h["tests"][:4]) + (" and more" if len(h["tests"]) > 4 else ""),
                                "it fails" if one else "they fail", "it isn't run at all" if h.get("left_out") else
                                "it passes" if one else "they pass")})
    return out


def old_test_comments(ctx, broke):
    """One comment for each function whose old version makes failing tests pass again (see replay._blame); for the others,
    one for each changed function their failures go through, or one that says Witness couldn't tell."""
    groups = {}
    for b in broke:
        def is_in(f, path, line, fn):  # by line too: two classes can have a method of one name
            n = ctx["g"].nodes[f["id"]] if ctx.get("g") else {}
            return (path, fn) == (f["path"], f["name"].split(".")[-1]) and n.get("line", 0) <= line <= n.get("end", line)
        deepest = next((f for at in reversed(b.get("frames") or []) for f in ctx.get("facts") or []
                        if f.get("status") in ("A", "M") and is_in(f, *at)), None)
        groups.setdefault((b.get("by"), None if b.get("by") or not deepest else deepest["id"]), []).append(b)
    return [_old_test_comment(ctx, bs, *k) for k, bs in groups.items()]


def _old_test_comment(ctx, bs, by, through):
    """The comment for failing old tests with one cause, on the changed function: named only when running showed it."""
    facts = [f for f in ctx.get("facts") or [] if f.get("status") in ("A", "M")]
    one, short = len(bs) == 1, lambda x: x.split(".")[-1]
    if by:
        same = [f for f in facts if f["path"] == by[0] and short(f["name"]) == short(by[1])]
        qual = lambda f: ctx["g"].nodes[f["id"]].get("qual") if ctx.get("g") else f["name"]
        at = next((f for f in same if qual(f) == by[1]), same[0] if len(same) == 1 else None)
        why = "\n\nWith only the old `%s` put back, %s again." % (by[1], "this test passes" if one else "these tests pass")
    elif through is not None:
        at = next(f for f in facts if f["id"] == through)
        why = "\n\nThe failure goes through `%s`, changed here." % at["name"]
    else:  # a line is needed all the same: a changed function the test calls, or its file reaches
        path = bs[0]["path"]
        from .replay import test_text
        text = C._show(ctx["root"], "%s:%s" % (ctx["base"], path)) or ""
        near = next((f for src in (test_text(path, text, bs[0]["name"]), text) for f in facts
                     if re.search(r"\b%s\b" % re.escape(short(f["name"])), src)), None) or next(
            (f for f in facts if path in (f.get("tests") or [])), None)
        at = near or (facts or [None])[0]
        why = "\n\nWitness couldn't tell which of this pull request's changes breaks %s%s." % (
            "it" if one else "them", "; `%s` is one that %s names or reaches" % (near["name"], bs[0]["path"]) if near else
            "; this comment is on the first changed function" if at else "")
    said = lambda b: ": `%s`" % C.clip(b["message"], 300) if b["message"] else ""
    if one:
        body = ("🔴 **A test that passed before this change fails after it.** Witness ran `%s` from the base branch "
                "against this pull request's code (in a sandbox, twice, no AI): it passes on the base and fails on the "
                "new code%s.%s" % (bs[0]["test"], said(bs[0]), why))
    else:
        body = ("🔴 **%d tests that passed before this change fail after it.** Witness ran them from the base branch "
                "against this pull request's code (in a sandbox, twice, no AI): they pass on the base and fail on the new "
                "code.\n\n%s%s%s" % (len(bs), "\n".join("- `%s`%s" % (b["test"], said(b)) for b in bs[:5]),
                                    "\n- and %d more" % (len(bs) - 5) if len(bs) > 5 else "", why))
    path, line = (at["path"], at["line"]) if at else by and (by[0], 1) or (bs[0]["path"], 1)
    first = "`%s` passed before this change and fails now%s" % (
        bs[0]["test"][len(bs[0]["path"]):].lstrip(": >") or bs[0]["test"], ": " + bs[0]["message"] if bs[0]["message"] else "")
    return {"path": path, "line": line, "side": "RIGHT", "body": body, "kind": "old-test-fails",
            "key": "oldtest::%s" % "::".join(sorted(b["test"] for b in bs)), "broke": list(dict.fromkeys(b["test"] for b in bs)),
            "title": ("`%s`: " % by[1] if by else "") + first + ("" if one else " (and %d more)" % (len(bs) - 1)) + (
                "" if by else " (Witness couldn't tell which change breaks %s)" % ("it" if one else "them")),
            "risk": 900, "blocking": True, "fn": [b["name"] for b in bs] + ([at["name"]] if at and (by or through is not None) else [])}


def test_cards(ctx, cards, broke):
    """The cards about changed tests, held against what running the old tests showed: an edited test whose old version
    fails on the new code is what matters, so those share one card; a remark on a test whose old version still passes, or
    on a new test, is only listed in the summary. Where nothing ran, the cards stay as they are."""
    quiet, out, left = [], [], [b for b in broke if b["edited"]]
    for c in cards:
        mine = [b for b in left if (b.get("now") or b["path"], b["name"]) == (c["path"], c.get("test"))]
        if c["severity"] == "high" and mine:
            c["body"] += " Its old version fails on this pull request's code%s." % (
                ": `%s`" % C.clip(mine[0]["message"], 200) if mine[0]["message"] else "")
        elif c["severity"] != "high" and (mine or c.get("new_test") or (c["path"], c.get("test")) in ctx.get("held", ())):
            quiet += [] if mine else [c]
            continue
        left = [b for b in left if b not in mine]
        out.append(c)
    ctx["quiet_tests"] = quiet
    if left:
        b, n = left[0], len(left)
        now, how = b.get("now") or b["path"], {b["edited"] for b in left}
        verb = "edited" if how == {"edited"} else "edited or removed" if "edited" in how else "removed, renamed or turned off"
        lines = _hunk_lines(ctx["root"], ctx["base"], now)
        from .replay import _spans
        try:
            text = C.read_text(os.path.join(ctx["root"], now)) or ""
            x, y = _spans(b["path"], text).get(b["name"], [(1, 1)])[0] if b["path"].endswith(".py") else (1, text.count("\n") + 1)
        except (SyntaxError, ValueError):
            x, y = 1, 1
        near = [k for k in lines["addedR"] if x <= k <= y] or sorted(lines["addedR"]) or sorted(lines["RIGHT"])
        named = {b["by"][1] for b in left if b.get("by")}
        what = "%s%s" % (", ".join("`%s`%s" % (b["name"], " (`%s`)" % C.clip(b["message"], 160) if b["message"] else "")
                                                     for b in left[:4]), " and %d more" % (n - 4) if n > 4 else "")
        what += ". With only the old `%s` put back, %s" % (named.pop(), "it passes" if n == 1 else "they pass") if len(named) == 1 and all(
            b.get("by") for b in left) else ""
        out.append({"path": now, "line": min(near) if near else 1, "side": "RIGHT" if near else "LEFT", "risk": 600, "claim": True,
                    "key": "tamper:old:%s" % "::".join(sorted(b["test"] for b in left)), "kind": "test-tamper", "severity": "medium",
                    "tests": [(b.get("now") or b["path"], b["name"]) for b in left], "expects": "This pull request %s %s that fail%s on its code in the old version: %s" % (
                        verb, "a test" if n == 1 else "%d tests" % n, "s" if n == 1 else "", what),
                    "body": "⚠️ **%s on this pull request's code** (Witness ran %s, no AI): %s. Is the new result the one you want?" % (
                        "A test was %s, and its old version fails" % verb if n == 1 else
                        "%d tests were %s, and their old versions fail" % (n, verb), "it" if n == 1 else "them", what)})
    return out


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
        if c["body"].split(" ", 1)[-1] not in f["body"]:
            f["body"] += "\n\n" + c["body"]
        _rate(f, [c])
        f["access"] = f.get("access") or c.get("access")
        f["fn"] = sorted(set(f.get("fn") or []) | set(c.get("fn") or []))
    return out


def say(f):
    """One finding as a comment line; one the author allowed in the code shows their reason instead of an alarm."""
    if f.get("allowed"):
        return "☑️ Allowed by the author (`witness: allow %s`): %s\n   _%s_" % (f.get("detector"), f["allowed"], f["text"])
    return "%s %s" % (SEV.get(f.get("severity"), "•"), f["text"])


def _worst(name, found, sig_changed):
    """The fields a function's comment takes from its serious exact findings: the worst one is its title."""
    if not found:
        return {}
    f = min(found, key=lambda f: (not _removed_access(f), list(SEV).index(f["severity"])))
    rest = [(x["text"], False) for x in found if x is not f] + (
        [("its parameters changed, and calls elsewhere were not updated", False)] if sig_changed else [])
    return {"severity": f["severity"], "check": f.get("detector"), "said": f["text"], "access": _removed_access(f),
            "title": "`%s`: %s" % (name, f["text"]), **({"more": rest} if rest else {})}


def _loose_findings(g, root, base, changed_files, hunks, posted):
    """Serious findings the per-function comments didn't carry: in tests (a deleted or loosened test), at file level
    (a committed secret) or on a function with nothing else to say. Each goes on its own line."""
    out = []
    # what is wrong with a test's settings has a card of its own (see _tampering)
    extra = [{"id": None, "path": p, "findings": [f]} for p, f in getattr(g, "unmapped", []) if not str(f["detector"]).startswith("D-T")]
    for nd in [*g.nodes, *extra]:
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
                            "severity": f["severity"], "check": f.get("detector"), "said": f["text"], "access": _removed_access(f),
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


def _api(method, url, token, data=None, retry=True):
    """One request to GitHub, tried again when GitHub is busy. A comment whose request failed may be there all the same (GitHub
    answers 502 when it took too long, not only when it did nothing): it is looked for first, and never posted twice."""
    req = urllib.request.Request(url, method=method, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "witness-review"})
    for wait in (*(RETRY if retry else ()), None):
        wait = None if WAITED[0] >= PATIENCE else wait
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            err, said = e, e.headers or {}
            limited = e.code == 429 or e.code == 403 and (said.get("Retry-After") or said.get("X-RateLimit-Remaining") == "0")
            if not (limited or e.code >= 500):
                raise
            if limited and wait is None:
                raise
            if limited:  # without a time GitHub asks for a minute
                wait = int(said["Retry-After"]) if str(said.get("Retry-After")).isdigit() else 60 if e.code == 429 or not str(
                    said.get("X-RateLimit-Reset")).isdigit() else max(1, int(said["X-RateLimit-Reset"]) - int(time.time()))
                if wait > PATIENCE - WAITED[0]:  # it would be refused again
                    raise
            said = "GitHub answered HTTP %d" % e.code
        except (OSError, http.client.HTTPException) as e:
            if "CERTIFICATE_VERIFY_FAILED" in str(e):
                raise
            err, limited, said = e, False, "no answer from GitHub (%s)" % e
        if wait is not None:
            print("witness: %s; trying again in %d s" % (said, wait), file=sys.stderr)
            WAITED[0] += wait
            time.sleep(wait)
        if method == "POST" and data and "body" in data and not limited:
            same = lambda c: (c.get("body") or "").split() == data["body"].split() and c.get("commit_id", data.get("commit_id")) == data.get("commit_id")
            if any(map(same, _posted(url, token, None))):
                return {}
        if wait is None:
            raise err


RETRY = (5, 15, 30)  # seconds
PATIENCE, WAITED = 120, [0]  # the most one review waits for GitHub, all its requests together


STATUS = re.compile(r"\A(?:✅|☑️|🔁) \*\*(?:Fixed|This example is fixed|Not found any more|Still different)\b[^\n]*\n\n")
MORE = re.compile(r"\n(?:🟠 \*\*Also noted here|Witness also showed:|Also raised by the AI reviewer:|It differs for|Also passed before|---\n)")


def _settle(lines, said, sha, pulls, token, finished, again=None, known=()):
    """Say on each earlier line comment what this push did to its finding. "Fixed" when what showed it was run again and gives the
    old result, and a finished review did not raise it again. "Still different" when the run gives another result still. With nothing
    to run, "not found any more", only where the code under it changed (GitHub then gives it no line) and the review says nothing of
    its function. `known`: the (path, name) of every function there is now."""
    lines = [c for c in lines if c.get("id") and "original_line" in c and _keys(c["body"])]
    shown = again([c["body"] for c in lines]) if again and lines else {}
    for c in lines:
        body, moved = STATUS.sub("", c["body"]), c.get("line") is None
        text, name = _headline({"body": body}, 500), re.search(r"\*\* in `(?:[^`]*\.)?(\w+)`", body.split("\n", 1)[0])
        why = re.search(r"\n\*\*Why it matters[^\n]*", body)  # a call and its results are too few words to know a bug by
        text += why.group(0) if why else ""
        raised = any(_same_bug(text, {"body": x}, 0.5) or len(_words(x)) > 4 and _same_bug(x, {"body": text}, 0.5)
                     for x in said if "`** · " not in x)  # that is a question of the exact checks, not a finding
        about = r"\b%s\b" % name.group(1) if name else re.escape(c["path"])
        if name and (c["path"], name.group(1)) not in known:  # renamed, moved or gone: any finding may be this one
            about += r"|\A\d+\. |\A- `[^`]+:\d+`|\n"
        about = raised or any(re.search(about, x) for x in said)
        shows, words = shown.get(c["body"], ("", ""))
        if shows == "still" and (moved or body != c["body"]):
            new = "🔁 **Still different in %s:** %s.\n\n%s" % (sha[:7], words, body)
        elif shows == "fixed" and c["body"].startswith("✅"):
            continue  # said on an earlier push
        elif shows == "fixed" and finished and not raised:
            more = " The other points below were not run again." if MORE.search(body) else ""
            new = "✅ **%s in %s:** %s.%s\n\n%s" % ("This example is fixed" if about else "Fixed", sha[:7], words, more, body if more or about else _folded(body))
        elif not shows and moved and finished and not about:
            new = "☑️ **Not found any more** in %s: this code changed, and the review of that push did not raise it again.\n\n%s" % (sha[:7], _folded(body))
        else:
            continue
        if new.strip() != c["body"].strip():
            try:
                _api("PATCH", "%s/comments/%s" % (pulls, c["id"]), token, {"body": new})
            except (OSError, ValueError, http.client.HTTPException) as e:
                print("witness: could not update a comment (%s)" % e, file=sys.stderr)


def _folded(body):  # unmarked: posted anew if it returns
    return "<details><summary>The comment</summary>\n\n%s\n\n</details>" % re.sub(r"<!-- witness(?!-kind)[^\n]*-->\n?", "", body).strip()


def post(cs, slug, pr, sha, token, summary=None, state=(), finished=False, again=None, known=()):
    """Post the comments not already on the pull request, as one review. Returns how many were posted. With none to
    post, the summary goes in one ordinary comment when it says something new: `state` lists what (nothing found, code
    not run, a stage that failed), since silence would read as "checked and clean"."""
    api = server()[1]
    base = "%s/repos/%s/pulls/%s" % (api, slug, pr)
    talk = "%s/repos/%s/issues/%s/comments" % (api, slug, pr)
    me = _me(token)
    lines, talks, reviews = (_posted(u, token, me) if me else [] for u in (base + "/comments", talk, base + "/reviews"))
    seen = {}  # marker: the comments that carry it
    for c in lines + talks + reviews:
        for k in _keys(c.get("body")):
            seen.setdefault(k, []).append(c["body"])
    summary = summary and _said_text(summary)

    def told_before(c):
        """The comments posted already about the same thing. A second bug in a function that hasn't changed has the same key: over
        262 pairs of reviews of one bug, at least 42% of the words of the one were in the other. An
        exception where there was another, or no crash at all, is another bug, however alike the words."""
        if any(not _keys(_mark(k)) & set(seen) for k in c.get("keys") or []):
            return []
        # shown by running it is news about a finding that was only read; the other way round it isn't
        same = [c["key"], *(c.get("near") or [])] + ([c["state"] + "::high" * (c.get("severity") in HIGH)] if c.get("state") and not c.get("ran") else [])
        was = dict.fromkeys(b for x in same for k in _keys(_mark(x)) for b in seen.get(k, ()))
        return [b for b in was if c.get("check") and not c.get("ran") or alike(c, b)]  # a check's key holds what it said

    def alike(c, was):
        errors = lambda t: set(re.findall(r"\b\w+(?:Error|Exception)\b", t))
        said = _headline(c, 500)
        # `self.qty` and `self.rate` are two names, though both hold `self`
        a, b = (set(re.findall(r"\w+", " ".join(set(re.findall(r"`([^`]+)`", x)) - {c.get("function")}))) - {"self", "this", "cls"}
                for x in (said, was))
        if a and b and not a & b and not set(_keys(_mark(c["key"]))) & set(seen):  # like words, on a line beside it, about another name
            return False
        a, b = errors(said), errors(was)
        if a and not a & b and (b or not re.search(r"(?i)crash|rais|throw|exception", was)):
            return False
        return _repeats(said, was, 0.4) or _same_bug(said, {"body": was}, 0.4) or not re.search(
            r"(?i)[a-z]{4}", said)  # in another language there are no words to compare
    new = [c for c in cs if not told_before(c)]
    told = "\n".join(_mark("state:" + x) for x in state)

    def done(n, lost=0):  # the old comments last: neither a call that hangs nor a GitHub that refuses edits keeps the new ones back
        print("witness: posted %d review comment%s (%d already there)%s" % (n, "" if n == 1 else "s", len(cs) - len(new), (
            ", and %d without a line, which GitHub couldn't show" % lost if lost else "")))
        _settle(lines, (summary or "").split("\n") + [c["path"] + "\n" + c["body"] for c in cs], sha, base.rsplit("/", 1)[0], token, finished, again, known)
        return n
    if not new:  # nothing to notify anyone of, but the summary they have should be about this push
        another = any(_keys(_mark("state:" + x)) - set(seen) for x in state if x != "none")  # one more proven bug, a part that failed: news
        if summary and (another or not _refresh(summary, talks, reviews, base, slug, token, api, told)) and _keys(told) - set(seen):
            _api("POST", talk, token, {"body": summary + "\n\n" + told})
        return done(0)
    older = lambda: summary and _refresh(LOGO + "**An earlier push.** The review below is about a newer one.", talks, reviews, base, slug, token, api)
    marks = lambda c: "\n".join(map(_mark, [c["key"], *(c.get("keys") or []), *([c["state"] + x for x, on in (
        ("", True), ("::high", c.get("ran") or c.get("severity") in HIGH)) if on] if c.get("state") else [])]))

    def one(c):
        from .learn import kind_of
        return {"path": c["path"], "line": c["line"], "side": c["side"],
                **({"start_line": c["start_line"], "start_side": c["side"]} if c.get("start_line") else {}),
                "body": _said_text(c["body"]) + "\n\n" + marks(c) + "\n<!-- witness-kind:%s -->" % kind_of(c) + (
                    "\n" + c["again"] if c.get("again") else "")}
    body = summary or "**Witness** found %d thing%s worth checking outside the diff. Read from the code, without AI." % (
        len(new), "" if len(new) == 1 else "s")
    try:
        _api("POST", base + "/reviews", token, {"commit_id": sha, "event": "COMMENT", "body": body + "\n\n" + told,
                                                "comments": [one(c) for c in new]})
        older()
        return done(len(new))
    except urllib.error.HTTPError as e:
        if e.code != 422:
            raise
    n, lost = 0, []  # a line GitHub can't place fails the whole review: post one by one
    for c in new:
        try:
            _api("POST", base + "/comments", token, dict(one(c), commit_id=sha))
            n += 1
        except urllib.error.HTTPError as e:
            print("witness: could not place a comment on %s:%d (%s)" % (c["path"], c["line"], e.code), file=sys.stderr)
            lost.append(c)
    for c in lost:  # nothing is dropped, and none of it is in the summary's comment, which a later push rewrites
        _api("POST", talk, token, {"body": "`%s:%d` (GitHub couldn't show this on the line)\n\n%s\n\n%s" % (
            c["path"], c["line"], _said_text(c["body"]), marks(c))})
    _api("POST", talk, token, {"body": body + "\n\n" + told})
    older()
    return done(n, len(lost))


def _refresh(summary, talks, reviews, base, slug, token, api, told=""):
    """Bring Witness's latest summary on the pull request up to date, in place, keeping its markers. True if there is one."""
    old = [(c.get("submitted_at") or c.get("created_at") or "", c, method, url % c["id"]) for cs, method, url in (
        (reviews, "PUT", base + "/reviews/%s"), (talks, "PATCH", "%s/repos/%s/issues/comments/%%s" % (api, slug)))
        for c in cs if c.get("id") and (c.get("body") or "").startswith(LOGO)]
    if not old:
        return False
    _, c, method, url = max(old, key=lambda x: x[0])
    marks = TAIL.search(c["body"])
    marks = marks.group(0).strip() if marks else ""
    body = summary + "\n\n" + "\n".join([marks] + [x for x in told.split("\n") if x and x not in marks]).strip()
    if body.strip() != c["body"].strip():
        try:
            _api(method, url, token, {"body": body})
        except (OSError, ValueError, http.client.HTTPException) as e:
            print("witness: could not update the summary (%s)" % e, file=sys.stderr)
            return False
    return True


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


def stated_intent(ctx):
    """("preserve", the words that said so) when the pull request states outright that behaviour doesn't change, in
    its title, description (--intent, or the GitHub event) or commit subjects; else (None, ""). Nothing is guessed
    from words like "refactor" or "tidy": what a change means to do is the AI judge's call, with the description."""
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
    m = re.search(r"no (functional |behaviou?r(al)? )?changes?|non-functional", "\n".join(texts), re.I)
    return ("preserve", m.group(0)) if m else (None, "")


def _gist(body):
    """A card's title and its first fact, on one line."""
    lines = [x.strip() for x in body.split("\n") if x.strip()]
    head = lines[0][:80] if lines else ""
    first = next((x for x in lines[1:] if x.startswith(("🔴", "🟠", "🟡", "⚠️"))), "") or \
        next((x for x in lines[1:] if not x.startswith(("- ", "🧪"))), "")
    first = re.sub(r"\*\*|\s*\(read from the code.*?\)", "", first).rstrip(":")
    return (head + (" · " + C.clip(first, 200) if first and head.startswith("**`") else ""))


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
    from .detectors import removed_access
    return removed_access(f.get("text"))


QUIET = 100  # below this a per-function card holds only context (reach, static return paths, callers), no claim
UNTESTED_ONLY = 20


LEAD_WHY = {"unsure": "its experiments neither showed it nor ruled it out",
            "bug": "the model judged it a bug, but Witness couldn't tie a recorded result to this exact concern",
            "no answer": "the check didn't finish",
            "not tried": "Witness tries a limited number of findings a review and didn't reach this one",
            "budget": "this review's AI budget was used up first",
            "ran": "it ran both versions of this function, but no experiment tested this concern",
            "failed": "Witness's own check of it failed (an internal error), so nothing was run",
            "no run": "running this pull request's code isn't allowed here",
            "not python": "Witness had no test runner it can use for this file (it runs pytest, and the project's "
                          "own vitest or jest)",
            "new": "it's a new function, so there's no old version to compare it with",
            "different": "its experiment tested a different concern on this function"}


def _code_keys(ctx, path, line, name="", sev=""):
    """(the key, the keys it may have had before) of a finding at this line: the line's code, never its number or the AI's
    words, which differ on every push. The next time the AI names a line or two beside it."""
    code, n = [re.sub(r"\s+", "", x) for x in C._lines(ctx.get("root") or ".", path)], int(line)
    key = lambda k: "%s::%s::lead::%s" % (path, name, hashlib.sha1((code[k - 1] if 0 < k <= len(code) else "").encode("utf-8", "replace")).hexdigest()[:8])
    near = [key(k) for k in range(max(1, n - 2), min(len(code), n + 2) + 1) if code[k - 1]]
    if sev == "high":  # a high one after a lower one is posted
        return key(n) + "::high", [k + "::high" for k in near]
    return key(n), near + [k + "::high" for k in near]


def open_leads(ctx, diffs, ai, posted=None):
    """The AI reviewer's findings (leads) that running code neither proved nor cleared, one comment per function
    with every such finding on it. On a function that already carries a proven bug, the finding that was proven is
    left out and the others still posted; a function where the evidence showed the new result is right gets none.
    `posted` maps a function to the proven-bug comment already going on it: the reviewer's finding there is added to
    that comment as a second, independent opinion, so one function gets one comment."""
    from . import explain as X, proofs as P
    proven = {}  # fn id -> the lead texts proven there ("" when the proof names none: then no lead is dropped)
    for d in diffs or []:
        if (d.get("judge") or {}).get("verdict") == "bug" and d["judge"].get("shown", True):
            proven.setdefault(d["fn"]["id"], []).append(str(d["judge"].get("prosecuted") or ""))
    claimed = {}  # fn id -> AI claims posted elsewhere (proven, or the first unproven one)
    for k, cl in enumerate((ai or {}).get("proven", []) + (ai or {}).get("unproven", [])[:1]):
        claimed.setdefault(cl["fn"].get("id"), []).append(_once(cl.get("trigger"), cl.get("consequence")))
        if k < len((ai or {}).get("proven", [])):
            proven.setdefault(cl["fn"].get("id"), [])
    tried = ctx.get("lead_verdicts") or {}
    ran = {d["fn"]["id"] for d in diffs or []} | {x["name"] for x in ctx.get("ledger") or []
                                                   if x.get("outcome") in ("same", "differs")}
    out, seen = [], set()
    for l in ctx.get("leads") or []:
        fid = l.get("id")
        if fid in seen or not l.get("path"):
            continue
        seen.add(fid)
        verdict, why, about = (tuple(tried.get(fid, ("failed" if {"prosecute", "proofs"} & set(ctx.get("stage_errors") or ()) else "not tried", ""))) + ("",))[:3]
        verdict = verdict if isinstance(verdict, str) else "no answer"
        if verdict == "not tried" and (fid in ran or l["function"] in ran):
            verdict = "ran"
        if verdict == "not tried" and not P.can_run(ctx.get("root") or ".", l["path"]):
            verdict, why = "not python", ""
        mine = sorted((x for x in ctx["leads"] if x.get("id") == fid), key=lambda x: "hml~".find(str(x.get("severity") or "~")[0]))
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
                and not any(alike(x["issue"], said) >= 0.45 for said in claimed.get(fid, []))]
        if not mine or fid in (posted or {}):  # plan() adds what the comment on that function doesn't say yet
            continue
        # a test tried on one of these findings, not on another one of the same function
        test = next((p for cl in (ai or {}).get("unproven") or [] for p in [cl.get("proof") or {}] if cl["fn"].get("id") == fid and p.get(
            "why") and any(alike(x["issue"], cl.get("consequence")) >= 0.45 for x in mine)), {}) if verdict == "not tried" else {}
        wrote = test.get("why") if test.get("test") else ""
        if settled or (fid in proven and len(mine_all) > len(mine)):
            verdict, why = "different", ""  # what's left wasn't the concern the experiment tested
        # another serious one, on another line, gets its own comment from plan()
        mine = mine[:1] + [x for x in mine[1:] if x.get("severity") not in HIGH or x["line"] == mine[0]["line"]]
        issues = [C.clip(x["issue"], 500) for x in mine]
        found = issues[0] if len(issues) == 1 else "\n" + "\n".join("- " + x for x in issues[:6])
        also = "Also raised by the AI reviewer" if fid in proven else "Bug" if len(issues) == 1 else "Bugs"
        if fid in proven:  # Witness's runs of this function were about the shown bug: this point wasn't run on its own
            note = "_Not checked on its own: Witness's runs of this function tested the bug above._"
        else:
            unsure = why and verdict == "unsure" and not wrote  # the model's own words, which may well tell of a run that showed it
            note = "_Not settled by Witness's experiments: %s._" % C.clip(why, 300).rstrip(".") if unsure else "_Not shown by running code: %s._" % (  # the judge's own words, or a fixed phrase that may say the opposite of them
                "the test Witness wrote for it didn't show it (%s)" % C.clip(wrote, 300).rstrip(".") if wrote else
                C.clip(test.get("why") or LEAD_WHY["budget" if verdict == "not tried" and 0 < X.cap() <= X.SPENT[0] else verdict]
                       if verdict in LEAD_WHY else verdict, 300).rstrip("."))  # a "bug" why reads as proof
        body = "🟠 **%s (AI review)** in `%s`: %s\n\n%s" % (also, l["function"], found, note)
        sev = min((x.get("severity") or "~" for x in mine), key="hmlo~".find).strip("~")
        key, near = _code_keys(ctx, l["path"], mine[0]["line"], l["function"], sev)
        out.append({"path": l["path"], "line": int(mine[0]["line"]), "side": "RIGHT", "body": body, "key": key, "near": near,
                    "function": l["function"],
                    **({"title": "`%s`: %s" % (l["function"], issues[0]), "more": [(x, False) for x in issues[1:6]]}
                       if len(issues) > 1 else {}),
                    "risk": P.AI_OPEN, "claim": True, "kind": "ai-unproven",
                    "severity": sev})
    for l in ctx.get("loose_leads") or []:
        why = "Witness did not run this line on its own" if any(
            f.get("path") == l["path"] and f["line"] <= l["line"] <= (ctx["g"].nodes[f["id"]].get("end") or 0)
            for f in ctx.get("facts") or [] if ctx.get("g")) \
            else "it isn't in a changed function Witness can run"
        body = "🟠 **Bug (AI review)**: %s\n\n_Not shown by running code: %s._" % (C.clip(l["issue"], 900), why)
        key, near = _code_keys(ctx, l["path"], l["line"], sev=str(l.get("severity") or "").lower())
        out.append({"path": l["path"], "line": int(l["line"]), "side": "RIGHT", "body": body, "key": key, "near": near,
                    "risk": P.AI_OPEN, "claim": True, "kind": "ai-unproven", "severity": l.get("severity", "")})
    return out


def _counts(e):
    """(severity, whether an old result differs) of a bug a test showed: what the gate reads."""
    return str(e.get("severity") or "").lower(), (e.get("proof") or {}).get("verdict") == "regression"


SHOWN = "✅ **Shown by running the code**"  # printed for a comment with "ran": decided by that field, never by its text


def _how(p):
    """What a proof's test did, in words that claim no more than that."""
    if p.get("verdict") == "regression":  # it passed on the old code and fails on the new
        return "a test Witness wrote passes on the old code and fails on the new"
    return "a test Witness wrote fails on the new code; %s, so there is no old result to compare, and what it should do is " \
           "the AI's reading" % (p.get("noBase") or "the code is new")


def _result_line(out):
    """What the failing check saw ("assert 7500 == 3500"), not the line of source that failed."""
    lines = [x.strip() for x in str(out or "").splitlines()]
    seen = [x[1:].strip() for x in lines if x.startswith("E ")]
    line = next((x for x in seen if re.search(r"assert |Error|DID NOT", x)), "") or next(
        (x for x in lines if re.match(r"\w*(Error|Exception)\b:", x)), "")
    got = [next((x for x in lines if x.startswith(w)), "") for w in ("Expected", "Received")]  # jest
    return line or (", ".join(got).lower() if all(got) else "")


def _proof_text(p):
    """What the check saw, and the test Witness ran, folded: the evidence itself, not the finding said again."""
    from .diffexec import redact
    t = p.get("test") or {}
    if not t.get("content"):
        return ""
    saw = _result_line(p.get("output"))
    return "%s\n\n<details><summary>The test: <code>%s</code></summary>\n\n```%s\n%s\n```\n\n</details>" % (
        "\n\nOn the new code: `%s`" % redact(C.clip(saw, 240)).replace("`", "'") if saw else "", t.get("path", ""),
        FENCE_LANG.get(os.path.splitext(t.get("path", ""))[1], ""), redact("\n".join(t["content"].strip().splitlines()[:60])))


FENCE_LANG = {".py": "python", ".ts": "ts", ".tsx": "tsx", ".js": "js", ".jsx": "jsx", ".mjs": "js"}


def _lead_text(body):
    """The finding itself, out of a "Bug (AI review)" comment (its bullets, if several)."""
    bullets = [x[2:] for x in body.split("\n\n", 1)[0].split("\n")[1:] if x.startswith("- ")]
    if bullets:
        return "; ".join(bullets)
    first = body.split("\n", 1)[0]
    return re.sub(r"^.*?\*\*(?:Bugs?|Possible bugs?|Also raised by the AI reviewer) \(AI review(?:, not proven)?\)\*\*(?: in `[^`]+`)?:?\s*",
                  "", first)


MAX_LINE_COMMENTS = 6  # for what isn't high: past this, a finding is listed in the review's summary
SAME_CHECK = 3  # comments one exact check may put on lines: a check that is wrong is wrong many times
HIGH = ("critical", "high")


def _group(cs):
    """One comment for the serious findings of one exact check in one file, unless a function's own comment holds them."""
    out, at = [], {}
    for c in cs:
        k = (c["path"], c.get("check"))
        if not c.get("check") or c.get("severity") not in HIGH or c.get("access") or c.get("fn") or c.get("ran"):
            out.append(c)
        elif k in at:
            at[k].setdefault("same", []).append(c)
        else:
            at[k] = c
            out.append(c)
    for c in at.values():
        for x in c.get("same") or []:
            _also(c, "line %s: %s" % (x["line"], x["said"]), False)
        if c.get("same"):
            c["body"] += "\n\nThe same in this file:\n" + "\n".join("- line %s: %s" % (x["line"], x["said"]) for x in c["same"][:20])
            c["same_said"] = [(x.get("test") or "", x["said"]) for x in c.pop("same")]
    return out


def _on_lines(cs):
    """Which findings get a comment on their line. Shown by running code, or an access check removed: always. Other high
    ones too, within limits that keep one wrong check or a talkative model from flooding the pull request. What isn't
    high shares what is left of six. The summary lists the others, a high one always in its open part."""
    taken, per, read = [], {}, 0
    for c in cs:
        if c.get("ran") or c.get("access") or any(ran for _, ran in c.get("more") or []):
            taken.append(c)
        elif c.get("severity") in HIGH and c.get("check"):
            per[c["check"]] = per.get(c["check"], 0) + 1
            taken += [c] if per[c["check"]] <= SAME_CHECK else []
        elif c.get("severity") in HIGH and c.get("kind") == "ai-unproven":
            read += 1
            taken += [c] if read <= MAX_LINE_COMMENTS else []
    left = [c for c in cs if c not in taken and not (c.get("severity") in HIGH and (c.get("check") or c.get("kind") == "ai-unproven"))]
    taken += left[:max(0, MAX_LINE_COMMENTS - len(taken))]
    return [c for c in cs if c in taken]


def _lines_of(ctx, path):
    hunks = ctx.setdefault("hunks", {})
    if "touched" not in (hunks.get(path) or {}):
        hunks[path] = _hunk_lines(ctx["root"], ctx["base"], path)
    return hunks[path]


def _said(c):
    """What a comment says its bug is: its headline, the reason, and the reading that led to it."""
    return "%s %s %s" % (_headline(c, 1500), c.get("why") or "", c.get("read") or "")


def _readings(born, said):
    """The findings that name this very bug. One answer names each bug once, so of its findings only the closest does."""
    best = {}
    for x in born:
        best[x[6]] = max(best.get(x[6], 0.45), alike(x[2], said))
    return [x for x in born if alike(x[2], said) >= best[x[6]]]


def _own_line(ctx, c, born, node):
    """The bug's own line: the one most readings of this very bug name, of equals the nearest to the change. With no reading, the
    first line of code the change touched in the function."""
    if c.get("failureLine"):
        return c["failureLine"]  # a verified traceback line is stronger than a reading or the first edited line
    if not node or not (ctx or {}).get("root") or not ctx.get("base") or node["path"] != c["path"] or "```suggestion" in c["body"]:
        return c["line"]  # a suggestion replaces the lines it is on
    inside = range(node["line"], (node.get("end") or node["line"]) + 1)
    src = C._lines(ctx["root"], c["path"])
    touched = [n for n in sorted(_lines_of(ctx, c["path"])["touched"]) if n in inside[1:] and n <= len(src) and re.search(
        r"^(?!\s*(#|//|\*|/\*)).*([=(]|\b(if|return|raise|throw|else|try)\b)", src[n - 1])]
    near = [x for x in born if x[0] == c["path"] and str(x[1]).isdigit() and int(x[1]) in inside]
    # against the closest reading: a long comment shares words with other bugs too, and the model can name the wrong reading as shown
    said = "%s %s" % (_headline(c, 1500), c.get("why") or "")
    read = max((x[2] for x in near if alike(x[2], said) >= 0.45), key=lambda t: alike(t, said), default=c.get("read"))
    named = [int(x[1]) for x in _readings(near, read)] if read else []
    return min(named, key=lambda n: (-named.count(n), min((abs(n - t) for t in touched), default=0), n)) if named else (touched or [c["line"]])[0]


def _apart(c, others, another=lambda o: False):
    """Whether this finding gets a comment of its own beside the others on its function: rated high, about another line, and
    not what one of them says, unless that is known to be `another` bug."""
    others = [o for o in others if o.get("ran") or o.get("kind") == "ai-unproven"]
    return bool(others) and c.get("severity") in HIGH and (c.get("ran") or c.get("kind") == "ai-unproven") and not any(
        o["line"] == c["line"] or alike(_said(o), _said(c)) >= 0.45 and not another(o) for o in others)


def _place(ctx, c, node):
    """Whether a comment can go on a line. One line GitHub doesn't show makes it refuse the whole review: a comment there moves
    to the nearest line of the same function that the diff shows, and says so. With none it is listed in the summary."""
    if not (ctx or {}).get("root") or not ctx.get("base") or not str(c["line"]).isdigit():
        return True
    lines = _lines_of(ctx, c["path"])
    if c["line"] in lines[c.get("side", "RIGHT")] and c.get("start_line", c["line"]) in lines[c.get("side", "RIGHT")]:
        return True
    near = [n for n in lines["RIGHT"] if node and node["path"] == c["path"] and node["line"] <= n <= (node.get("end") or node["line"])] or (
        list(lines["RIGHT"]) if c.get("ran") else [])  # the summary has no room for what a run showed
    if near and "```suggestion" not in c["body"]:
        c["body"] += "\n\n_This is about line %d, which the diff doesn't show._" % c["line"]
        c.update(line=min(near, key=lambda n: (abs(n - c["line"]), n)), side="RIGHT", about=c["line"])
        c.pop("start_line", None)
        return True
    c["no_link"] = True
    return False


def _note(ctx, path, line, text, severity):
    """A finding with no comment of its own, for the summary's list. Its key holds the line's code, not the AI's words."""
    n = int(line) if str(line).isdigit() else 0
    src = C._lines((ctx or {}).get("root") or ".", path) if n else []
    return {"path": path, "line": line or 1, "body": str(text), "title": str(text), "severity": severity, "kind": "ai-unproven",
            "no_link": True,  # its line may be outside the diff
            "key": "%s::note::%s" % (path, hashlib.sha1((src[n - 1].strip() if 0 < n <= len(src) else "").encode()).hexdigest()[:8])}


def _lead_comment(ctx, path, line, text, node, first):
    """The comment on another serious bug the AI read in a function that has a comment already."""
    if not node or not str(line).isdigit():
        return None
    key, near = _code_keys(ctx or {}, path, line, node["name"], "high")
    return {"path": path, "line": int(line), "side": "RIGHT", "function": node.get("qual") or node["name"], "key": key, "near": near, "kind": "ai-unproven",
            "claim": True, "severity": "high", "body": "🔴 **Bug (AI review)** in `%s`: %s\n\n**Severity:** high\n\n_Not shown by running code%s._" % (
                node["name"].split(".")[-1], C.clip(text, 900), ": Witness's runs of this function showed another bug" if first.get("ran") else "")}


def _pr_words(ctx):
    """The pull request's title and description (in GitHub Actions), else the commit messages since the base: the
    author's own statement of what the change is for, which the judge weighs. Empty if there is none."""
    ev = os.environ.get("GITHUB_EVENT_PATH")
    if ev and os.path.exists(ev):
        try:
            pr = (json.load(open(ev)) or {}).get("pull_request") or {}
            words = "\n\n".join(x for x in (pr.get("title"), pr.get("body")) if x)
            if words:
                return words[:4000]
        except (OSError, ValueError):
            pass
    if ctx.get("root") and ctx.get("base"):
        return C.git(ctx["root"], "log", "--format=%B", "%s..HEAD" % ctx["base"])[:4000].strip()
    return ""


def _fn_nodes(ctx):
    """{id: function} from the code map, whose nodes are a list (id = index)."""
    ns = getattr((ctx or {}).get("g"), "nodes", None) or []
    return dict(ns) if isinstance(ns, dict) else dict(enumerate(ns))


def _where_fn(ctx):
    """c -> the id of the innermost function its line is in, or (path, line) when it's in none."""
    nodes, by = _fn_nodes(ctx), {}
    for i, f in nodes.items():
        by.setdefault(f.get("path"), {})[i] = f

    def where(c):
        name = str(c.get("function") or "").split(".")[-1]
        here = by.get(c["path"], {}).items()
        named = [i for i, f in here if name and str(f.get("name", "")).split(".")[-1] == name]
        at = c.get("about", c["line"])  # the bug's line: the comment may sit on another, that the diff shows
        ln = int(at) if str(at).isdigit() else -1
        if named:  # the function the finding names: a model's line number can point at the wrong one. Of two methods with
            return min(named, key=lambda i: (nodes[i].get("qual") != c.get("function"), not (  # that name, the one it's in
                nodes[i].get("line", 0) <= ln <= nodes[i].get("end", -1))))
        fns = [i for i, f in here if f.get("line", 0) <= ln <= f.get("end", -1)]
        return min(fns, key=lambda i: nodes[i]["end"] - nodes[i]["line"]) if fns else (c["path"], at)
    return where


def _once(a, b):
    """Two texts a model often gives with the same words (a trigger and its consequence), said once."""
    a, b = str(a or "").strip().rstrip("."), str(b or "").strip().rstrip(".")
    return b if not a or a.lower() in b.lower() else a if b.lower() in a.lower() else "%s: %s" % (a, b)


def _repeats(text, body, share=0.6):
    """An AI note that says what a comment already says: mostly the same words, or callers the comment lists."""
    words = lambda t: set(re.findall(r"[a-z]{4,}", str(t).lower()))
    w = words(text)
    if not w:  # no English in it ("x > y", another language)
        return str(text).strip() in str(body)
    return len(w & words(body)) >= share * len(w) or (
        "were not updated" in body and bool(re.search(r"caller|positional|call site", str(text), re.I)))


COMMON = set("this that with when from have been than then they them their there which would could should still also only into even now instead "
             "returns return returned value values code function because where whereas while without before after existing test tests result "
             "results input inputs version caller callers makes given gives give longer does used uses using every same other".split())


def alike(a, b):
    """The share of common words, their endings aside, in the shorter of two findings."""
    if str(a).strip() == str(b).strip():
        return 1.0
    a, b = _words(a), _words(b)
    return len(a & b) / max(5, min(len(a), len(b)))  # one or two words in common say nothing


def _words(t):
    return {re.sub(r"(ing|ed|es|s|ly|ion|e)$", "", w) for w in re.findall(r"[a-z]{4,}", str(t).lower()) if w not in COMMON}


def _open_text(body):
    return re.sub(r"(?s)<details>.*?</details>|```.*?```|<!--.*?-->", "", body)


def _same_bug(text, c, share=0.45):
    """Whether a note likely says what a comment already does: a good share of its own words, endings aside, in what the
    comment claims (not in its tests or output). Two bugs in one function share words too ("negative quantity", "negative
    price"), so this decides where a note goes, on the comment or in the folded list, never whether it is shown."""
    said = "\n".join(x for x in _open_text(c["body"]).split("\n") if not re.match(r"The input is|This pull request|\*\*Fix|✅|Witness ran|_Not", x))
    w = _words(text)
    return bool(w) and len(w & _words(said)) >= share * len(w)


def _add_note(c, text, sev="", line=None):
    """Another bug the AI review read in this comment's function, which nobody ran: on the comment, in the list and in the
    block for a coding agent, with its severity."""
    how = "%s%sfrom reading the code, not run" % (sev + ", " if sev else "", "line %s, " % line if line and line != c["line"] else "")
    c["body"] += "\n\n🟠 **Also noted here** (%s): %s" % (how, C.clip(text, 500))
    _also(c, "(%s) %s" % (how, text), False)


def _also(c, text, ran):
    """Another finding on this comment. The list of comments and the block for a coding agent name each one: a second
    proven bug that only the line comment held was never fixed."""
    c.setdefault("more", []).append((C.clip(re.sub(r"\s+", " ", str(text)).strip(), 500), bool(ran)))


def _join(first, c):
    """c's finding, added to the comment already on its function. An AI note that repeats what the comment already
    says (the same words, or callers the comment already lists) adds nothing and is left out."""
    from .learn import kind_of
    first["blocking"] = first.get("blocking") or c.get("blocking")
    first["access"] = first.get("access") or c.get("access")
    if c.get("gate"):
        first["gate"] = (first.get("gate") or []) + c["gate"]
    # beside a bug shown by running, a note the AI only read is listed with its own rating (below)
    if kind_of(c) != "ai-unproven" or not (first.get("ran") or first.get("kind") == "old-test-fails"):
        _rate(first, [c], label=not first.get("ran") or bool(c.get("ran")))
    if kind_of(c) != "ai-unproven":
        proven = first.get("ran") or "A test that passed before this change" in first["body"]
        if proven and "🔴" not in c["body"] and "⚠️" not in c["body"] and c.get("kind") != "old-test-fails":
            return  # a read-from-the-code card ("check changed", "paths changed") on a bug already shown by running
        body = c["body"]
        if c.get("kind") == "old-test-fails" and proven:  # more failing tests are a line of evidence, not a comment
            tests = c.get("broke") or re.findall(r"Witness ran `([^`]+)` from the base branch", body) or [c["key"].split("::", 1)[-1]]
            first["body"] += "\n\nAlso passed before this change and fails after it: %s%s." % (", ".join("`%s`" % t for t in tests[:5]), (
                " and %d more" % (len(tests) - 5) if len(tests) > 5 else ""))
            return
        if "```suggestion" in body and str(c.get("line")) != str(first.get("line")):
            # a one-click suggestion replaces the lines its comment sits on: moved to another line's comment it would
            # replace the wrong code, so it becomes a plain block that says where it goes
            where = "lines %s-%s" % (c["start_line"], c.get("line")) if c.get("start_line") else "line %s" % c.get("line")
            body = body.replace("```suggestion", "_(replaces %s)_\n```python" % where)
        said = {x.strip() for x in re.split(r"(?<=[.!?])\s+|\n", first["body"]) if len(x.strip()) > 40}
        body = re.sub(r"[^\n.!?]{40,}[.!?]", lambda m: "" if m.group(0).strip() in said else m.group(0), body)
        first["body"] += "\n\n---\n\n" + re.sub(r"\n{3,}", "\n\n", body).strip()  # nothing said twice
        if c.get("fix") and not first.get("fix") and c["path"] == first["path"]:
            first["fix"] = c["fix"]
        if not c.get("expects") and (c.get("ran") or c.get("blocking") or c["body"].startswith(FINDING_MARKS)):
            _also(first, _headline(c, 500), c.get("ran"))
            first["more"] += c.get("more") or []
        return
    text = _lead_text(c["body"])
    if first.get("kind") == "old-test-fails" and not first.get("severity"):  # the AI rated what it says caused this
        first["severity"] = c.get("severity") or (re.search(r"\*\*Severity:\*\* (\w+)", c["body"]) or [None, ""])[1]
    if first.get("ran") or "A test that passed before this change" in first["body"]:
        first.setdefault("side_notes", []).append((text, c.get("severity") or ""))  # placed at the end of plan()
        return
    code = lambda t: {x.lower() for x in re.findall(r"`[^`]+`|\b[a-z]+[A-Z]\w*\(|\b\w+\(\d*\)", str(t))}
    head = first["body"].split("\n\n")[0]
    if _repeats(text, first["body"]) or (kind_of(first) == "ai-unproven" and code(text) & code(head)):
        return  # in one function, a second AI note naming the same code (`toFixed(2)`) is the same point
    first["body"] += "\n\nAlso raised by the AI reviewer: %s" % C.clip(text, 400)
    _also(first, text, False)  # the list may be all that shows it


_BOLD = re.compile(r"(?<![\w)\]*])\*\*(?=[^\s*])([^\n]+?)(?<=[^\s*])\*\*(?![\w*])")  # not a power: 10**24 stays


def _headline(c, n=260):
    """A comment's first line as plain text: what the developer sees in the list before opening it."""
    if c.get("title"):
        return C.clip(c["title"], n)
    if c.get("fact"):  # what the run showed, then the AI's first sentence on what it means
        why = re.split(r"(?<=[.!?;])(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bvs\.)(?<!\betc\.)\s", re.sub(r"\s+", " ", c["why"]))[0]
        cause = re.search(r"\bbecause\b.*", why)
        why = cause.group(0) if cause and _repeats(c["fact"], why, 0.5) else why  # the call and its results again: only the cause is new
        return c["fact"] + (". AI: " + C.clip(why, max(120, n // 2)) if why else "")
    t = _BOLD.sub(r"\1", c["body"].split("\n\n")[0].replace("\\*\\*", "**"))
    if not re.search(r"\w", re.sub(r"`[^`]*`|\([^)]*\)", "", t.split("\n")[0])):  # only a function's name: say what about it
        name, _, fact = re.sub(r"\*\*|[🔴🟠🟡⚠️]\s*|\s*\(read from the code[^)]*\)", "", _gist(c["body"])).partition(" · ")
        return C.clip("%s: %s" % (name.strip(), fact) if fact else name.strip(), n)
    t = re.sub(r"[🔴🟠🟡⚠️✅🧪☑️]", "", t).strip()
    t = re.sub(r"^[A-Z][\w ]*?(\([^)]*\))? in (`[^`]+`):\s*", r"\2: ", t)  # "Bug (AI review) in `f`:" -> "`f`:"
    t = re.sub(r"^(Bugs? \(AI review\)|(A test|The test setup) was changed \(read from the code, no AI\)):\s*", "", t)
    t = re.sub(r"\s+", " ", t)
    said = re.findall(r".{20,}?(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\betc)[.!?](?=\s|$)", t) or [t]  # whole sentences
    bad = re.compile(r"\b(old|new|now|instead|no longer|crash|rais|wrong|skip|lose|lost|break|fail)", re.I)
    head = said[0] if bad.search(said[0]) or len(said) == 1 else said[0] + said[1]  # the first one that says what breaks
    return C.clip(head.strip(), n)


LOGO = ('<img src="https://raw.githubusercontent.com/jaxxnitt/witness/main/assets/witness.png" width="20" '
        'height="20" align="top" alt="Witness"> ')


def layout(cs, summary, slug=None, pr=None, notes=()):
    """The review comment, laid out like the reviewers developers know: the line comments by severity, each linking
    to its line; the rest of the review folded away; one prompt that fixes everything, for a coding agent."""
    steps = ["- In %s line %s (from reading the code, not run: check it first%s): %s" % (
        path, line, "; " + sev if sev else "", C.clip(re.sub(r"\s+", " ", text), 1500).replace("\\*\\*", "**").replace("```", "'''")) for path, line, sev, text in notes]
    if not cs:
        return "\n\n".join([LOGO + summary.replace(FOLD + "\n", ""), *_for_agent(steps)])
    head, _, rest = summary.partition(FOLD if FOLD in summary else "\n")
    head = LOGO + head.rstrip()
    link = lambda c: ("%s/%s/pull/%s/files#diff-%s%s%s" % (server()[0],
        slug, pr, hashlib.sha256(c["path"].encode()).hexdigest(), "R" if c.get("side", "RIGHT") == "RIGHT" else "L",
        c["line"])) if slug and pr else None
    mark = lambda c: "" if not c.get("ran") else " ✅ (new code)" if c.get("new_code") else " ✅"
    solid = lambda c: c.get("ran") or "A test that passed before" in c["body"]
    def sev(c):  # the finding's own severity; one nobody rated is "other", never given a severity Witness made up
        v = str(c.get("severity") or (re.search(r"\*\*Severity:\*\* (\w+)", c["body"]) or [None, ""])[1]).lower()
        v = {"critical": "high", "blocker": "high", "major": "high", "minor": "low", "nit": "low"}.get(v, v)
        return v if v in ("high", "medium", "low") else "other"
    unrated = any(sev(c) == "other" and solid(c) for c in cs)  # shown by running code: read first, whatever its rating
    order = ("high", "other", "medium", "low") if unrated else ("high", "medium", "low", "other")
    cs = sorted(cs, key=lambda c: order.index(sev(c)) if sev(c) in order else len(order))  # the prompt too
    out = [head, "", "## Review comments", ""]
    for name in order:
        mine = [c for c in cs if sev(c) == name]
        if not mine:
            continue
        out.append("<details%s><summary><b>%s</b> · %d</summary>\n" % (
            " open" if name == "high" or name == "other" and unrated else "",
            name.capitalize() if name != "other" else "Not rated", len(mine)))
        for k, c in enumerate(mine, 1):
            where = "`%s`" % (c["path"] + (":%s" % c["line"] if c["line"] else ""))
            text = "[%s](%s)" % (_headline(c, 160), link(c)) if link(c) and not c.get("no_link") else _headline(c, 500 if c.get("no_link") or c.get("listed") else 160)
            out.append("%d. %s%s · %s" % (k, text, mark(c), where))
            out += ["   - Also: %s%s" % (C.clip(t, 160), mark(dict(c, new_code=c.get("also_new"))) if ran else "") for t, ran in c.get("more") or []]
            if c.get("readings"):  # like words can be another bug: enough of each to tell; the whole of it is in the block for an agent
                out.append("   - Rated high by another reading too, in other words: %s" % "; ".join("“%s%s” (line %s)" % ("…" if k else "", C.clip(t[k:], 110), n) for n, t, k in c["readings"]))
        out.append("\n</details>\n")
    if rest.strip():
        out += ["<details><summary>Everything else Witness checked</summary>\n", rest.strip(), "\n</details>\n"]
    last, steps = steps, []
    for c in cs:
        fix = c.get("fix")
        if c.get("expects"):  # a question for the author, not a problem to fix
            continue
        plain = lambda t: t.replace("\\*\\*", "**")  # this block is shown as it is, not as Markdown
        steps.append("- In %s line %s%s: %s%s%s" % (c["path"], c["line"], " (from reading the code, not run: check it first)" if c.get(
                         "kind") == "ai-unproven" and not c.get("ran") else "", plain(_headline(c, 1500)),
                     " Likely cause: %s" % plain(C.clip(c["cause"], 900)) if c.get("cause") else "",
                     "\n  Fix Witness checked, for line%s of %s:\n%s" % (
                         "s %d-%d" % (fix["start"], fix["end"]) if fix["end"] > fix["start"] else " %d" % fix["start"], c["path"],
                         "\n".join("    " + x for x in fix["lines"])) if fix else ""))
        for t, _ in c.get("more") or []:
            m = re.match(r"line (\d+): ", t)  # the same check, on another line of the file
            steps.append("- Also in %s line %s: %s" % (c["path"], m.group(1) if m else c["line"], plain(t[m.end():] if m else t)))
        for n, t, _ in c.get("readings") or []:
            steps.append("- In %s line %s (probably the one above in other words; if it is another problem, fix it too): %s" % (c["path"], n, plain(t)))
    return "\n".join(out + _for_agent(steps + last))


def _for_agent(steps):
    size = 0
    for k, x in enumerate(steps):  # GitHub refuses a comment over 65,536 characters, and the whole review with it
        size += len(x)
        if size > 30000:
            steps = steps[:k] + ["- And %d more, in the review above." % (len(steps) - k)]
            break
    return [] if not steps else ["\n".join([
        "<details><summary>🛠️ Hand this to your coding agent</summary>\n", "```text",
        "Witness reviewed this pull request and found the problems below. For each one, read the code, make the "
        "smallest change that fixes it, and keep what the pull request meant to do:", *steps,
        "Then run the project's tests.", "```", "\n</details>"])]


def _rate(c, edges, label=True):
    """The rating of what joins a comment goes with it: the comment is as bad as the worst finding on it."""
    from .judge import worst
    had = c.get("severity") or (re.search(r"\*\*Severity:\*\* (\w+)", c["body"]) or [None, ""])[1]
    rated = worst(had, *(e.get("severity") for e in edges))
    if not rated or rated == had:
        return
    c["severity"] = rated
    if not label:
        return
    if "**Severity:**" in c["body"]:
        c["body"] = re.sub(r"(\*\*Severity:\*\*) \w+", r"\1 " + rated, c["body"], count=1)
    else:
        c["body"] = c["body"].replace(SHOWN, "%s · **Severity:** %s" % (SHOWN, rated), 1)


def one_per_function(cs, ctx):
    """However many findings land in one function, it gets one comment: the first (most important) takes the rest, but for
    another serious bug, which gets its own."""
    where = _where_fn(ctx)
    out, at = [], {}
    # the strongest finding leads its function's comment: shown by running, then a failing old test, then the rest
    rank = lambda c: 0 if c.get("ran") else 1 if c.get("kind") == "old-test-fails" else 2
    # an AI note about a line another comment already lists ("`app/api.py:7` in `list_invoices`") says it twice
    named = " ".join(c["body"] for c in cs if c.get("kind") != "ai-unproven")
    cs = [c for c in cs if c.get("kind") != "ai-unproven" or "`%s:%s`" % (c["path"], c["line"]) not in named]
    bad = lambda c: ["critical", "high", "medium", "", "low"].index(c.get("severity") or "")
    cs = sorted(cs, key=lambda c: (rank(c), not c.get("access"), bad(c)))  # stable: equal findings keep their order
    for c in cs:
        k = where(c)
        if k in at and not _apart(c, [o for o in out if where(o) == k]):
            _join(at[k], c)
        else:
            at.setdefault(k, c)
            out.append(c)
    return out


def _calls_in(ctx, card, names):
    """Which of these functions the tests on a card about edited tests call."""
    from .replay import test_text
    m, src = re.search(r"in test `([^`]+?)…?`", card["expects"]), []
    for path, name in card.get("tests") or [(card["path"], m.group(1) if m else "")]:
        text = C.read_text(os.path.join((ctx or {}).get("root") or ".", path)) or ""
        src.append(test_text(path, text, name))
    return {n for n in names if re.search(r"\b%s\s*\(" % re.escape(n), "\n".join(src))}


def _follows(ctx, card, meant, diffs):
    """Whether a changed expected value only follows a change judged intended: the test calls that function, and none
    whose change is anything else. Only for expected values: a deleted, skipped or loosened test stays on its line."""
    names = lambda ds: {d["fn"]["name"].split(".")[-1] for d in ds}
    return bool(_calls_in(ctx, card, names(meant))) and not _calls_in(ctx, card, names(
        [d for d in diffs or [] if d not in meant]))


def raised(ctx, ai):
    """Everything the AI review raised, as it was born: [(path, line, text, why it may be missing from the review, severity, its
    function's id, the answer it came from)]. One answer lists each bug once: two of its findings are two bugs."""
    from .proofs import NOT_ALONE
    out, tried = [], (ctx or {}).get("lead_verdicts") or {}
    for x in (ctx or {}).get("leads") or []:
        v = tuple(tried.get(x.get("id")) or ()) + ("", "", "")
        # a verdict that names no finding clears one only where there is no other
        cleared = v[0] == "intended" and (v[2] == x["issue"] or not v[2] and sum(y.get("id") == x.get("id") for y in ctx["leads"]) == 1)
        out.append((x.get("path"), x.get("line"), x["issue"], "Witness ran it: " + (v[1] or "the new result is meant") if cleared else "",
                    "" if cleared else x.get("severity"), x.get("id"), "lead%s" % x.get("pass")))
    out += [(x["path"], x["line"], x["issue"], "", x.get("severity"), None, "lead%s" % x.get("pass")) for x in (ctx or {}).get("loose_leads") or []]
    settled = [x for x in out if x[3]]

    def beside(path, text):  # like words are no clearance: it keeps its rating, and says what a run showed about the other
        ran = next((o for o in settled if o[0] == path and alike(o[2], text) >= 0.45), None)
        return ran and "a run cleared a finding in like words: " + ran[3].split(": ", 1)[1]
    out += [(x["path"], y["line"], y["issue"], beside(x["path"], y["issue"]) or "", y.get("severity"), x.get("id"), "lead%s" % y.get("pass"))
            for k in ("leads", "loose_leads") for x in (ctx or {}).get(k) or [] for y in x.get("again") or []]
    for k in ("proven", "edges", "unproven", "loose", "dropped"):
        for x in [x for x in (ai or {}).get(k) or [] if not x.get("lead")]:  # a lead tried with a test is told above
            path, text = (x.get("fn") or {}).get("path") or x.get("file"), x.get("consequence") or x.get("issue")
            why = "" if k != "dropped" or x["why"] == NOT_ALONE else x["why"] if x["why"].startswith("not ") else "not checked: " + x["why"]
            out.append((path, x.get("line"), text, k == "dropped" and beside(path, text) or why, x.get("severity"), (x.get("fn") or {}).get("id"), x.get("pass")))
    return [x for x in out if x[0] and x[2]]


def rate_shown(ctx, ai, diffs, born):
    """A bug shown by running code is as bad as the worst any review of the change called it, in whatever words: the step that
    runs it sees one input, and on 14 saved reviews it lowered 5 of 22 bugs, 3 without a reason. So is one that was only read."""
    from .judge import worst
    nodes = _fn_nodes(ctx)
    for x, f, said in [(d["judge"], d["fn"], "%s %s" % (d["judge"].get("why"), d["judge"].get("prosecuted") or "")) for d in diffs or []
                       if (d.get("judge") or {}).get("verdict") == "bug" and d["judge"].get("shown", True)] + [
                           (e, e["fn"], _once(e.get("trigger"), e.get("consequence"))) for k in ("proven", "edges", "unproven") for e in (ai or {}).get(k) or []]:
        n = nodes.get(f.get("id")) or {}
        x["severity"] = worst(x.get("severity"), *(y[4] for y in _readings([y for y in born if y[0] == f.get("path") and str(
            y[1]).isdigit() and n.get("line", 0) <= int(y[1]) <= n.get("end", -1)], said)))


def not_compared(ctx, ai, diffs):
    """[(function, why)] for the changed Python functions no stage ran in both versions."""
    from .runenv import merge
    led = {(e["path"], e["name"].split(".")[-1]): e for e in merge(ctx.get("ledger") or [])}
    ran = {d["fn"].get("id") for d in diffs or []} | {x["fn"].get("id") for k in ("proven", "edges") for x in (ai or {}).get(k) or []}
    ran |= {i for i, v in (ctx.get("lead_verdicts") or {}).items() if v and v[0] in ("bug", "intended")}
    out = []
    for f in ctx.get("facts") or []:
        e = led.get((f.get("path"), f["name"].split(".")[-1])) or {}
        if f.get("status") == "M" and f["path"].endswith(".py") and not L.is_test_path(f["path"]) and f["id"] not in ran \
                and e.get("outcome") not in ("same", "differs"):
            out.append((f["name"], C.clip(e.get("reason") or e.get("outcome") or "", 90)))
    return out


def plan(cs, ctx=None, ai=None, diffs=None):
    """(inline comments, review summary). Proven bugs first, then the strongest facts, then at most one unproven
    question; past the budget, one line each in the summary, with the risky changed code no test reaches."""
    from . import proofs as P
    from .runenv import missing_module
    ordered, born = [], raised(ctx, ai)
    rate_shown(ctx, ai, diffs, born)
    meant = [d for d in diffs or [] if (d.get("judge") or {}).get("verdict") == "intended"]
    followed = [c for c in cs if c.get("expects") and _follows(ctx, c, meant, diffs)]
    cs = [c for c in cs if c not in followed]
    # both versions refuse the input with a TypeError: only the wording differs
    refuses = lambda r: str(r[0]) == "raises" and str(r[1]).startswith("TypeError")
    diffs = [d for d in diffs if not (refuses(d["before"]) and refuses(d["after"]))] if diffs else diffs
    if ai:
        ordered += [P.comment_for(ctx, cl) for cl in ai["proven"]]
    # broken callers first: the strongest fact, and the one a reviewer can act on at once
    ordered += [c for c in cs if c.get("risk", 0) >= 500]
    seen_change, posted = [], {}
    # a behaviour change is a finding when the change says it keeps behaviour (a refactor), or an AI judge with
    # the author's intent called it a bug; in a change meant to change behaviour it is context for the summary
    intent, keeps = stated_intent(ctx)
    if diffs:
        from . import diffexec as D
        sig = {f["name"] for f in (ctx or {}).get("facts", []) if f.get("sigChanged")}
        shown = [dict(d, call=D.short_call(ctx, d)) for d in diffs if (d.get("judge") or {}).get("verdict") != "intended"
                 and not (d["fn"].get("name") in sig and re.search(r"TypeError.*(positional argument|keyword "
                                                                   r"argument|takes \d+)", str(d.get("after"))))]
        for d in shown:
            if d["fn"]["id"] in posted and not D.precision_only(d):  # one comment per function: a second input
                if not D.is_script(d["call"]):
                    posted[d["fn"]["id"]]["body"] += "\n\nIt differs for `%s` too." % C.clip(d["call"], 160)  # adds a line
                continue
            if D.precision_only(d):  # same value, more or fewer decimal places: worth knowing, not a wrong result
                seen_change.append(d)
            elif (d.get("judge") or {}).get("verdict") == "bug" and not d["judge"].get("shown", True):
                # no input Witness ran shows this bug: its comment carries no run, and what did differ is in the summary
                c = {"path": d["fn"]["path"], "line": d["fn"]["line"], "side": "RIGHT", "kind": "ai-unproven", "claim": True,
                     "risk": P.AI_OPEN, "severity": d["judge"].get("severity", ""), "fn": [d["fn"]["name"]],
                     "key": "%s::%s::unshown" % (d["fn"]["path"], d["fn"]["name"]),
                     "body": "🟠 **Bug (AI review)** in `%s`: %s\n\n_Not shown by running code: Witness ran the old and the "
                             "new version, and no input it ran shows this._" % (
                                 d["fn"]["name"], C.clip(D.plain(d["judge"].get("why")), 700))}
                ordered.append(c)
                posted[d["fn"]["id"]] = c
                seen_change.append(d)
            elif intent == "preserve" or (d.get("judge") or {}).get("verdict") in ("bug", "unsure"):
                c = D.comment_for(ctx, d)
                c["read"] = (d.get("judge") or {}).get("prosecuted") or ""  # this bug, as the review of the diff put it
                c["unsure"] = (d.get("judge") or {}).get("verdict") == "unsure"
                if intent == "preserve":
                    c["body"] += "\n\nThis pull request says it keeps behaviour (\"%s\")." % keeps
                c["severity"], c["run_said"] = [(d.get("judge") or {}).get(k, "") for k in ("severity", "run_said")]
                c["again"] = AG.mark(ctx, d)
                fx, hl = d.get("fix"), ((ctx or {}).get("hunks") or {}).get(c["path"], {}).get("RIGHT", ())
                if fx:  # one click in GitHub when the lines are in the diff; otherwise shown as code to copy
                    # with no intended result to hold it to, a fix can quietly undo what the change is for
                    from .fix import sure as held, whole
                    sure = held(fx) or intent == "preserve" and whole(fx)
                    click = sure and all(n in hl for n in range(fx["start"], fx["end"] + 1))
                    if click:
                        c.update(line=fx["end"], **({"start_line": fx["start"]} if fx["start"] < fx["end"] else {}))
                    also = ["%d other input%s behave%s as before" % (fx["kept"], *(("", "s") if fx["kept"] == 1 else ("s", "")))
                            ] if fx["kept"] else []
                    also += ["what this pull request means to change stays changed"] if fx["meant"] else []
                    also += ["%d test%s in the test files this pull request changes still pass%s" % (fx["tests"], *(
                        ("", "es") if fx["tests"] == 1 else ("s", "")))] if fx["tests"] else []
                    head = "**%s:** with this edit %s gives the old result again%s. %s" % (
                        "Fix, checked by running it" if sure else "A possible fix", "the script" if D.is_script(d["call"]) else "`%s`" % C.clip(d["call"], 120),
                        "".join(", and " + x if x is also[-1] else ", " + x for x in also),
                        "It puts this function back as it was before the pull request." if fx.get("reverts") else
                        "" if not fx.get("undone") else "It also puts back %d other result%s this pull request changed%s." % (
                            fx["undone"], "" if fx["undone"] == 1 else "s", "" if sure else ": check that none was meant"),
                        )
                    head = head.rstrip() + " " + (
                        "Read it before committing." if sure else "" if fx["meant"] else
                        "Witness ran nothing that this pull request means to change, so the edit may undo part of it.")
                    if not fx["tests"] and (fx.get("changed_tests") or not sure):
                        head = head.rstrip() + " **No test of this pull request was run on it.**"
                    if fx.get("differ"):
                        head = head.rstrip() + " **Not all of it:**"
                    for call, was, now, shown in (fx.get("differ") or [])[:2]:
                        if isinstance(was[0], (list, tuple)):  # a replayed call: its result, and the state it leaves
                            was, now = (was[0], now[0]) if was[0] != now[0] else (["leaves", "`self` as %s" % x[1]] for x in (was, now))
                        head += " " + ("%s still differs from the old code%s." % (
                            "The script's own result" if D.is_script(call) else "Another input" if call == "another input" else "`%s` (%s)" % (
                                C.clip(call, 120), D.say_change(was, now, now="with this edit")),
                            "" if shown else ", and Witness can't tell whether this pull request means that"))
                    n = len(fx.get("differ") or []) - 2
                    head = head.rstrip() + (" So do%s %d more." % ("es" if n == 1 else "", n) if n > 0 else "") + (
                        " %d input%s the old code took couldn't be compared." % (fx["lost"], "" if fx["lost"] == 1 else "s")
                        if fx.get("lost") else "")
                    c["body"] += "\n\n%s%s\n```%s\n%s\n```" % (
                        head, "" if click else " Replace lines %d-%d with:" % (fx["start"], fx["end"]),
                        "suggestion" if click else "python", "\n".join(fx["lines"]))
                    if sure:
                        c["fix"] = {k: fx[k] for k in ("start", "end", "lines")}
                elif d.get("fix_broke"):
                    c["body"] += "\n\n**No fix is offered:** with the one Witness tried, `%s` fails, in a test file this pull request changes. Check " \
                                 "whether that test expects the new result on purpose." % C.clip(d["fix_broke"], 200)
                ordered.append(c)
                posted[d["fn"]["id"]] = c
            else:
                seen_change.append(d)
    # the AI's findings that running code didn't confirm still go on the line, marked "not proven": a filter that
    # posts only proven bugs threw away correct findings a model alone would have posted. Only a finding the
    # evidence cleared (the new result shown to be right) is dropped.
    if ai:  # a function with a bug shown by running code is settled: the same finding is never also "not proven"
        ai["unproven"] = [u for u in ai["unproven"] if u["fn"].get("id") not in posted]
    if ai and ai["unproven"]:
        ordered.append(P.question_for(ctx, ai["unproven"][0]))
    leads = open_leads(ctx or {}, diffs, ai, posted)
    ordered += leads
    def badge(c):  # a bug shown by running code says so; every AI finding gives the model's severity
        ran = c.get("kind") in ("behaviour-bug", "ai-proven")
        c["ran"] = ran and not c.get("unsure")
        if c["ran"]:  # what `--fail-on` counts: the severity, and whether there was an old result that differs
            c["gate"] = [(c.get("severity") or "", c.get("old", True))]
        sure = ("**Ran the old and new code:** they behave differently here; the AI couldn't tell whether that's "
                "intended" if c.get("unsure") else SHOWN) if ran else ""
        sev = "**Severity:** %s" % c["severity"] if c.get("severity") else ""
        if c.get("run_said") and c["run_said"] != c["severity"]:
            sev += " (%s by the AI's reading of the run)" % c["run_said"]
        label = " · ".join(x for x in (sure, sev) if x)
        if label:
            head, _, rest = c["body"].partition("\n\n")
            c["body"] = head + "\n\n" + label + ("\n\n" + rest if rest else "")
        return c
    ordered = [badge(c) for c in ordered]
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
    where = _where_fn(ctx)
    edges = list((ai or {}).get("edges") or [])
    worst = lambda e: "chml~".find((str(e.get("severity") or "").lower() or "~")[0])
    edges.sort(key=worst)  # the worst one leads its function's comment
    nodes = _fn_nodes(ctx)

    def own_lines(cs):
        for c in cs:
            if c.get("ran") or c.get("unsure") or c["key"].endswith("::unshown"):
                n = nodes.get(where(c))
                c["line"] = _own_line(ctx, c, born, n)
                if n:  # that line can be in a function inside this one: the comment is still about this one
                    c.setdefault("function", n.get("qual") or n["name"])
        return cs
    own_lines(loud)
    for e in list(edges):  # a high one, or one the pull request says can't be, gets a comment of its own: it was shown by running
        broken = intent == "preserve" and _counts(e)[1]
        if (worst(e) <= 1 or broken) and (e.get("proof") or {}).get("test"):
            c, = own_lines([badge(P.comment_for(ctx, dict(e, line=e.get("line") or e["fn"].get("line") or 1)))])
            on = [x for x in loud if where(x) == e["fn"].get("id")]
            if on and not _apart(c, on):
                continue
            c["body"] += "\n\nWitness found no caller or test that passes this input." + (
                "\n\nThis pull request says it keeps behaviour (\"%s\")." % keeps if broken else "")
            loud.append(c)
            edges.remove(e)
    loud = _group(one_per_function(loud, ctx))
    for c in loud:  # an AI finding a test showed on the new code is proven, not "not proven" (and not listed again)
        mine = [e for e in edges if e["fn"].get("id") == where(c)]
        e = mine[0] if mine else None
        if mine:
            c["gate"] = (c.get("gate") or []) + [_counts(x) for x in (mine if kind_of(c) != "ai-unproven" else mine[:1])]
        if e and kind_of(c) != "ai-unproven":  # the function's comment is another finding (a failing old test):
            # the proof leads, and the comment's own finding stays as further evidence; nothing Witness showed is lost
            leads = c.get("severity") in HIGH and worst(mine[0]) > 1 and not c.get("ran")  # its own finding is the worse one
            for k, e in enumerate(mine):
                p = e.get("proof") or {}
                how = _how(p)
                said = C.clip(_once(e.get("trigger"), e.get("consequence")), 500)
                if k == 0 and not c.get("ran") and not leads:
                    if c.get("check") or c.get("title"):
                        _also(c, _headline(c, 500), False)
                    c["body"] = "🔴 **Bug (AI review)** in `%s`: %s\n\n%s (%s)%s\n\n%s" % (
                        e["fn"]["name"].split(".")[-1], said, SHOWN, how, _proof_text(p), c["body"])
                    c["again"] = ""  # the call it showed is no longer what the comment is about
                elif not _repeats(said, c["body"]):
                    c["body"] += "\n\nWitness also showed: %s (%s)%s" % (said, how, _proof_text(p))
                    _also(c, said, True)
                edges.remove(e)
            if leads:
                continue
            c["kind"], c["ran"] = "ai-proven", True
            c.pop("title", None)
            _rate(c, mine)
            continue
        if e and kind_of(c) == "ai-unproven":
            c["body"] = re.sub(r"\n\n_Not (?:shown by running code|settled by Witness's experiments):.*?\._(?=\s*(?:\n\n|\Z))", "", c["body"], flags=re.S)
            c["body"] = re.sub(r"🟠 \*\*Bug(s?) \(AI review\)\*\*", r"🔴 **Bug\1 (AI review)**", c["body"])
            head, _, rest = c["body"].partition("\n\n")
            rest = rest.replace("**Severity:**", "· **Severity:**", 1) if rest.startswith("**Severity:**") else "\n\n" + rest
            proven, also = _once(e.get("trigger"), e.get("consequence")), ""
            if proven and not _repeats(proven, head):  # the badge belongs to what the test proved: that is the headline
                note = _headline(c, 500)
                c.pop("title", None)
                if c.get("severity") in HIGH and worst(e) > 1:  # the note is the worse one: listed with its own rating
                    c.setdefault("side_notes", []).append((note, "high"))
                    c["severity"] = ""
                    rest = re.sub(r"· \*\*Severity:\*\* \w+", "", rest, count=1)
                else:
                    c["more"] = [(note, False), *(c.get("more") or [])]
                head = "🔴 **Bug (AI review)** in `%s`: %s" % (e["fn"]["name"].split(".")[-1], C.clip(proven, 500))
            p = e.get("proof") or {}
            how = _how(p)
            c["body"] = (head + "\n\n%s (%s) " % (SHOWN, how) + rest).replace(" \n\n\n\n", "").rstrip()
            c["body"] += _proof_text(p) + also
            c["kind"], c["ran"] = "ai-proven", True
            _rate(c, mine)
            edges.remove(e)
    own_lines(loud)  # another finding may lead a comment now
    # the line slots go by importance: bugs shown by running code and callers left broken, then what the AI rated
    # high, then failing old tests (CI shows those too), then the rest
    rank = lambda c: (0 if c.get("ran") or kind_of(c) in ("ai-proven", "behaviour-bug",
                                                                                 "removed-still-called")
                      else 1 if c.get("severity") == "high" or "🔴" in c["body"][:3]
                      else 2 if c.get("blocking") else 3 if kind_of(c) == "ai-unproven" else 4)
    how_bad = {"critical": 0, "high": 1, "medium": 2, "low": 4}
    loud.sort(key=lambda c: (rank(c), how_bad.get(c.get("severity") or "", 3)))  # stable: equal ones keep their order
    inline = [c for c in _on_lines(loud) if _place(ctx, c, _fn_nodes(ctx).get(where(c)))]
    at = {}
    for c in inline:
        at.setdefault(where(c), c)
    rest, off = [], []  # off: findings without a comment on their line, listed with the others
    for c in [c for c in loud if c not in inline] + quiet:  # the summary never repeats a function already on a line
        if where(c) in at:
            _join(at[where(c)], c)
        else:
            (off if c in loud else rest).append(c)
    S, top = [], []  # top: what the review shows unfolded, under its first line
    if ai or (ctx or {}).get("leads") is not None:
        ai = ai or {"proven": [], "unproven": [], "edges": [], "loose": []}
        from .explain import paid
        cost = paid(ai.get("total_cost", ai.get("cost")))
        lost = unanswered(ctx)
        S.append(("**The main AI review of this change did not run:** %s. Smaller AI checks and the exact ones did" % lost[1]
                  if lost and lost[0] == "main" else
                  "**Witness** reviewed this pull request with AI and checked what it found against the code") + ": {found}. "
                 "Callers and tests are read from the code%s." % (" (AI cost $%.2f)" % cost if cost else ""))
    elif diffs is not None:
        led = (ctx or {}).get("ledger") or []
        ran = sorted({x["name"] for x in led if x.get("outcome") in ("same", "differs")})
        if ran:
            S.append("**Witness** read these from the code, without AI, and ran the old and new versions of %d changed "
                     "function%s (%s) on real inputs." % (len(ran), "" if len(ran) == 1 else "s",
                                                          ", ".join("`%s`" % x for x in ran[:5])))
        elif not led:
            S.append("**Witness** read these from the code, without AI. It found no changed Python function it can run.")
        else:
            why = sorted({C.clip(x.get("reason", ""), 110) for x in led if x.get("reason")})[:2]
            S.append("**Witness** read these from the code, without AI. It tried to run the changed functions but "
                     "ran none%s." % (" (%s)" % "; ".join(why) if why else ""))
    else:
        S.append("**Witness** read these from the code, without AI.")
    for e in [e for e in edges if e["fn"].get("id") in at]:  # a second proof for a function already commented on
        c, said = at[e["fn"]["id"]], C.clip(_once(e.get("trigger"), e.get("consequence")), 500)
        c["gate"] = (c.get("gate") or []) + [_counts(e)]
        _rate(c, [e])
        if not _repeats(said, c["body"]):
            c["body"] += "\n\nWitness also showed: %s%s" % (said, _proof_text(e.get("proof") or {}))
            _also(c, said, True)
        edges.remove(e)
    for part, was, how in ((top, True, "a test Witness wrote passes on the old code and fails on the new"),
                           (S, False, "shown with a test on the new code; the old code has nothing to compare")):
        mine = [e for e in edges if ((e.get("proof") or {}).get("verdict") == "regression") == was]
        if mine:
            part.append("\n**%s for inputs nothing is known to pass** (%s; no caller or test passes these, so they're not "
                        "posted as bugs):" % ("Behaviour changed" if was else "Possible problems", how))
            part += ["- `%s` · %s" % (e["fn"]["name"], C.clip(_once(e["trigger"], e["consequence"]), 400)) for e in mine]
    unread = {p: C.why_unread(ctx["root"], p) or "not text Witness can read" for p in getattr((ctx or {}).get("g"), "unread", None) or []}
    if ctx and ctx.get("base") and (ctx.get("leads") is not None or ai):
        unread.update({p: "a credentials file, so it isn't sent to the AI" for p in C.names(ctx["root"], "diff", "--name-only", ctx["base"])
                       if C.CREDENTIALS.search(p)})
    unread.update({p: "too large to send to the AI whole" for p in (ctx or {}).get("left_out", []) if p not in unread})
    if unread:
        S.append("\n**Not reviewed:** %s%s." % (", ".join("`%s` (%s)" % x for x in list(unread.items())[:8]),
                                               " and %d more" % (len(unread) - 8) if len(unread) > 8 else ""))
    quiet = (ctx or {}).get("quiet_tests")
    if quiet:
        S.append("\n**Read in the changed tests:** %s%s." % ("; ".join("`%s:%s` %s" % (
            c["path"], c["line"], C.clip(c["body"].split("no AI): ", 1)[-1], 120)) for c in quiet[:3]),
            "; and %d more" % (len(quiet) - 3) if len(quiet) > 3 else ""))
    if (ctx or {}).get("no_test") and (diffs is not None or ai):
        top.append("\n**No existing test was run:** Witness found none that imports %s, directly or through another module." % (
            ", ".join("`%s`" % m for m in ctx["no_test"][:4]) + (" or %d more" % (len(ctx["no_test"]) - 4) if len(ctx["no_test"]) > 4 else "")))
    if (ctx or {}).get("unloaded"):
        why = {}
        for f, w in ctx["unloaded"].items():
            why.setdefault(C.clip(w, 160).replace("`", "'"), []).append("`%s`" % f)
        top.append("\n**Test files that could not run** on the base branch, so they say nothing about this change: %s." % "; ".join(
            "%s%s%s" % (", ".join(v[:8]), " and %d more" % (len(v) - 8) if len(v) > 8 else "", " (%s)" % w if w else "") for w, v in why.items()))
    if (ctx or {}).get("hangs"):
        top.append("\n**Tests that finish on the base branch and didn't finish in time on the new code:** %s%s. Does the change loop, or wait for something?" % (
            ", ".join("`%s`" % t for t in ctx["hangs"][:5]), " and %d more" % (len(ctx["hangs"]) - 5) if len(ctx["hangs"]) > 5 else ""))
    if (ctx or {}).get("unrun"):
        S.append("\n**Not run:** %s from the base branch could not run%s, so %s nothing about this change." % (
            ", ".join("`%s`" % t for t in ctx["unrun"][:5]) + (" and more" if len(ctx["unrun"]) > 5 else ""),
            " (%s)" % C.clip(ctx["unrun_why"], 300) if ctx.get("unrun_why") else "",
            "it says" if len(ctx["unrun"]) == 1 else "they say"))
    cant = cannot_run(ctx) if diffs is not None or ai else []
    if cant:
        S.append("\n**Not run:** %s%s: changed code in a function Witness can't call on its own (defined under an `if` or `try`, or a "
                 "property's setter)." % (", ".join("`%s:%d` (`%s`)" % x for x in cant[:5]),
                                                                    " and %d more" % (len(cant) - 5) if len(cant) > 5 else ""))
    if (ctx or {}).get("tests_left"):
        n, names = len(ctx["tests_left"]), ctx["tests_left"][:5]
        S.append("\n**Tests left out:** Witness runs the test files closest to the change; %d more that reach%s it %s not run on "
                 "the old and new code (%s%s)." % (n, "es" if n == 1 else "", "was" if n == 1 else "were", ", ".join("`%s`" % t for t in names),
                                                   " and %d more" % (n - 5) if n > 5 else ""))
    left = not_compared(ctx, ai, diffs) if ctx and diffs is not None else []
    ran_any = any(c.get("ran") for c in inline) or diffs or any(
        x.get("outcome") in ("same", "differs") for x in (ctx or {}).get("ledger") or [])
    module = next((m for m in (missing_module(w) for _, w in left) if m and not any(  # its own: a file its build makes
        re.search(r"(^|/)%s(/|\.py$)" % re.escape(m.split(".")[0]), p) for p in C.names(ctx.get("root") or ".", "ls-files", "*.py", may_fail=True))), None)
    if not ran_any and module:  # the one thing that would make this review better, first and not among the notes
        top.insert(0, "\n**None of the changed code could run here:** `%s` isn't installed. Install the project's dependencies "
                 "before the Witness step (or set `WITNESS_PYTHON` to its environment), and Witness shows bugs by running "
                 "them." % module)
    if left and "ran none" not in S[0]:
        why = {}
        for name, w in left:
            why.setdefault(w, []).append("`%s`" % name)
        S.append("\n**Not compared in both versions:** %s." % "; ".join("%s%s%s" % (
            ", ".join(v[:6]), " and %d more" % (len(v) - 6) if len(v) > 6 else "", " (%s)" % w if w else "") for w, v in why.items()))
    if (ctx or {}).get("js_not_run"):
        code, why = ctx["js_not_run"]
        S.append("\n**Tests not run** for %s%s: %s." % (", ".join("`%s`" % p for p in code[:4]),
                                                        " and %d more" % (len(code) - 4) if len(code) > 4 else "", why))
    if (ctx or {}).get("unexplored"):
        n = len(ctx["unexplored"])
        from .explore import BUDGET, MAX_FUNCS
        S.append("\n**Not fully checked:** Witness tries new inputs on up to %d changed functions a review, for up to $%.2f, so %d "
                 "%s not run on new inputs." % (MAX_FUNCS, BUDGET, n, "was" if n == 1 else "were"))
    nodes = _fn_nodes(ctx)
    named = {(nodes[k]["path"], nodes[k]["name"].split(".")[-1]): k for k in at if k in nodes}
    items, again, notes = [], [], []

    def say(path, line, text, sev="", why="", to=items, most=400):  # one with a `why` was run, or could not be checked: not a job for an agent
        to.append("- `%s:%s` · %s%s%s" % (path, line, "" if why and not sev else "**%s** · " % (sev.capitalize() or "Not rated"), C.clip(text, most),
                                          " _(%s)_" % C.clip(why, 200) if why else ""))
    for c in [c for c in inline if c.get("expects")]:  # said once: in the comment on the bug it would have shown
        on = [x for x in inline if x is not c and x.get("fn") and _calls_in(ctx, c, {n.split(".")[-1] for n in x["fn"]})] or [
            x for x in inline if x is not c and where(x) in nodes and _calls_in(ctx, c, {nodes[where(x)]["name"].split(".")[-1]})]
        if on:
            on[0]["body"] += "\n\n%s (`%s:%s`)." % (c["expects"], c["path"], c["line"]) if c.get("tests") else (
                "\n\nThis pull request also changed what a test expects, `%s:%s`: %s." % (
                    c["path"], c["line"], c["expects"].split(". Did the")[0].replace("Expected value changed in test ", "", 1)))
            inline.remove(c)
    for c in inline:
        if c.get("kind") == "old-test-fails" and c.get("side_notes"):
            c["cause"] = c.pop("side_notes")[0][0]
            c["body"] += "\n\n**Likely cause, from the AI review:** %s" % C.clip(c["cause"], 500)
    # Whatever the AI review raised is placed here, once, whichever step left it: it is in a comment already, it says the same
    # bug in other words (never dropped, as two bugs can share their words: a high one is under that bug, in the open, the others
    # are in the last list), or it is one more bug.
    plain = lambda *t: " ".join(" ".join(map(str, t)).split())
    bugs = [{"c": c, "k": where(c), "said": [x for x in (_headline(c, 1500), c.get("why"), c.get("read")) if x],
             "all": plain(_open_text(c["body"])), "by": set()} for c in inline + off]
    bugs += [{"c": c, "k": where(c), "said": [t], "all": plain(t), "by": set()} for c in inline + off for t, _ in c.get("more") or []]
    for e in edges:
        t = _once(e.get("trigger"), e.get("consequence"))
        bugs.append({"c": dict(e, path=e["fn"].get("path")), "k": e["fn"].get("id"), "said": [t], "all": plain(t), "by": set()})
    born += [(c["path"], c["line"], t, "", sev, where(c), None) for c in inline for t, sev in c.get("side_notes") or []]
    twins = [(x[0], x[6], plain(x[2])) for x in born]
    for how in ("this line", "word for word", "words"):  # the surest first
        left = []
        for x in sorted(born, key=lambda x: str(x[4] or "").lower() not in HIGH):
            path, line, text, why, sev, k, by = x
            sev = str(sev or "").lower()
            k = at_line = where({"path": path, "line": line}) if k is None else k
            # a finding that starts with a function's name is about that function, whatever line it gives
            k = next((v for (p, n), v in named.items() if p == path and re.match(r"`?%s\b" % re.escape(n), str(text).strip())), k)
            here = [g for g in bugs if g["c"]["path"] == path and (g["k"] in (k, at_line) or not {g["k"], k} <= set(nodes))]
            # the same words twice in one answer are the same mistake in two places: each is told on its own line
            text_all = plain(text).rstrip(".")
            g = next((g for g in here if re.search(r"(?<!\w)%s%s" % (re.escape(text_all[:400]), "" if text_all[400:] else r"(?!\w)"), g["all"]) and (
                line in (g["c"].get("line"), g["c"].get("about")) if how == "this line" else twins.count((path, by, plain(text))) == 1)), None)
            if not g and how != "words":
                left.append(x)
                continue
            if not g:  # one answer names each bug once
                g = next((g for g in here if by not in g["by"] and (text == g["c"].get("read") or any(alike(text, t) >= 0.45 for t in g["said"]) and (
                    sev not in HIGH or g["c"].get("severity") in HIGH and g["c"].get("body")))), None)
                if g and sev in HIGH and text != g["c"].get("read"):  # the reading that was shown to be right is no other bug
                    same = max(len(os.path.commonprefix([text, t])) for t in g["said"])  # quoted from where it says something else
                    g["c"].setdefault("readings", []).append((line, text + (" _(%s)_" % C.clip(why, 200) if why else ""), same - 20 if same > 60 else 0))
                elif g:
                    say(path, line, text, sev, why, again)
            if g:
                g["said"].append(text)
                g["by"].add(by)
                continue
            # words can't always tell that the comment on this function says it already: the second reviewer's join only when high
            home = None if why or isinstance(by, int) and sev not in HIGH else at.get(k)
            own = home and sev in HIGH and _lead_comment(ctx, path, line, text, nodes.get(k), home)
            if own and _apart(own, [c for c in inline if where(c) == k], lambda o: by is not None and any(g["c"] is o and by in g["by"] for g in bugs)) and sum(
                    c.get("kind") == "ai-unproven" and c.get("severity") in HIGH for c in inline) < MAX_LINE_COMMENTS and _place(ctx, own, nodes.get(k)):
                home = own
                inline.append(own)
            elif home and (sev not in HIGH or home.get("severity") in HIGH):
                _add_note(home, text, sev, line)
            elif sev in HIGH and not why.startswith("Witness ran it"):
                home = _note(ctx, path, line, text + (" _(%s)_" % C.clip(why, 200) if why else ""), "high")
                off.append(home)
            else:
                say(path, line, text, sev, why)
                if not why:
                    notes.append((path, line, sev, postable(text)))
            bugs.append({"c": home or {"path": path}, "k": k, "said": [text], "all": plain(text), "by": {by}})
        born = left
    if items:
        S.append("\n**The AI review also said:**")
        S += items
    if again:
        S.append("\n**Said again by another reading of the AI, in other words** (probably each a comment above):")
        S += again
    partial = _partial(ctx, ai, diffs)
    if S and "{found}" in S[0]:  # counted from what this review really shows, after merging
        n_shown = sum(bool(c.get("ran")) + sum(r for _, r in c.get("more") or []) for c in inline)  # the ✅ marks the reader sees
        plural = lambda n, w: "%d %s%s" % (n, w, "" if n == 1 else "s")
        more = [plural(n, w) for n, w in ((sum(1 for c in inline if not c.get("ran")), "other comment"),
                                              (len(off), "other finding"), (len(items), "note")) if n]
        if inline or items or off or unread or (ctx or {}).get("hangs") or (ctx or {}).get("unrun") is not None:  # empty: no test ran, each file is named above
            S[0] = S[0].replace("{found}", "%s shown by running the code (marked ✅)%s" % (
                plural(n_shown, "bug"), ", " + " and ".join(filter(None, [", ".join(more[:-1]), more[-1]])) if more else ""))
        elif (ctx or {}).get("unanswered") or (ctx or {}).get("stage_errors"):
            lost = unanswered(ctx)
            S[0] = "**The review did not finish, so this is not a clean result.** " + (
                "The main AI review of this change did not run: %s. " % lost[1] if lost and lost[0] == "main" else "") + S[0].split("{found}. ")[1]
        elif partial:
            S[0] = "Witness found no problems in what it checked. " + S[0].split("{found}. ")[1]
        else:  # say the result first, in plain words
            S[0] = "**Witness found no problems in this pull request.** The AI review found nothing. " + S[0].split("{found}. ")[1]
    from .diffexec import callers_outside, is_script, say_change, say_pair
    if seen_change:
        S.append("\n**Behaviour changes Witness saw by running the old and new code** (no AI; check each is what this "
                 "pull request means to do):")
        from .diffexec import precision_only
        S += ["- `%s`: the old code %s, the new code %s%s" % ((d["call"][:120],) + say_pair(d["before"], d["after"]) + (
            (" (same value, different number of decimal places: what gets serialised or shown changes)"
             if precision_only(d) else "") + ("." + who if who else ""),)) for d in seen_change[:6]
              for who in [callers_outside(ctx, d["fn"])]]
    if meant:
        S.append("\n**Behaviour changes that look intended** (Witness ran both versions; an AI judged these as the "
                 "point of the change):")
        S += ["- %s%s AI: %s" % ("A script gave another result." if is_script(d["call"]) else "`%s` %s." % (C.clip(d["call"], 120), say_change(
            d["before"], d["after"])), callers_outside(ctx, d["fn"]), C.clip(d["judge"]["why"], 240)) for d in meant]
        S += ["- `%s:%s` %s" % (c["path"], c["line"], c["expects"].split(". Did the")[0] + ".") for c in followed]
    said = {x for c in inline for x in c.get("fn") or []}
    rest = [c for c in rest if c.get("hushed") or not (set(c.get("fn") or []) & said and c.get("risk", 0) < QUIET)]
    # every finding gets its own line: one line per function, picked by position, once hid a removed admin check
    # behind another finding of the same function
    lines, urgent = [], []
    for c in rest:
        found = [x.strip() for x in c["body"].split("\n") if x.strip().startswith(FINDING_MARKS)]
        head = c["body"].split("\n", 1)[0].strip()[:80] if found and c["body"].startswith("**`") else ""
        if found:
            for x in found:  # a high one is never folded away
                (urgent if x.startswith("🔴") else lines).append("- `%s:%d` %s%s" % (c["path"], c["line"], head + " · " if head else "", C.clip(x, 260)))
        else:
            g = _gist(c["body"])
            if " · " in g or c.get("hushed"):  # a bare function name tells the reader nothing
                lines.append("- `%s:%d` %s" % (c["path"], c["line"], g))
    if urgent:
        top += ["\n**Worth a look before merging:**"] + urgent
    if lines:
        S.append("\n**Also worth a look:**")
        S += lines
    if (ctx or {}).get("learned_line"):
        S.append("\n_%s_" % ctx["learned_line"])
    nodes = _fn_nodes(ctx)
    on_lines = {nodes[k]["name"].split(".")[-1] for k in at if k in nodes}
    idents = lambda g: re.findall(r"`([A-Za-z_][\w.]*)`", g)
    G = [g for g in guidance(ctx, diffs) if not (idents(g) and all(i.split(".")[-1] in on_lines for i in idents(g)))]
    if G:
        S.append("\n**To make this pull request easier to trust:**")
        S += ["- " + g for g in G]
    if partial:
        S[0] = "**Partial review:** %s. %s" % (partial, S[0])
    if top:
        S[1:1] = top + [FOLD]
    # everything posted goes through the same redaction as values: the AI's own words can quote a secret from the diff
    for c in inline:
        _identify(ctx, c, nodes.get(where(c)))
        if c.get("gate"):  # nothing to compare the first bug with, or any of them: the list says so
            c["new_code"] = not c["gate"][0][1]
            c["also_new"] = not any(old for _, old in c["gate"])
    if ctx is not None:
        ctx["off_line"], ctx["notes"] = off, notes
    for c in off:
        c["listed"] = True  # its only text is the one in the list
    for c in inline + off:
        c["body"] = postable(c["body"])
        c["more"] = [(postable(t), ran) for t, ran in c.get("more") or []]
        c["readings"] = [(n, postable(t), k) for n, t, k in c.get("readings") or []]
        c.update({k: postable(c[k]) for k in ("title", "cause", "expects", "fact", "why") if isinstance(c.get(k), str)})
        if SEV.get(c.get("severity")):  # the colour is the severity, whatever was merged into this comment on the way
            c["body"] = re.sub(r"\A[🔴🟠🟡]", SEV[c["severity"]], c["body"])
    return inline, postable("\n".join(S))


FOLD = "<!-- the rest is folded -->"


def _identify(ctx, c, node):
    """The key that says this finding was posted: its function, whether running showed it, and the function's new text.
    Never the evidence or the AI's words, which differ on every push of the same bug. An edit to the function makes a
    finding on it news again: the old bug may be fixed and this one new."""
    if c.get("check") and not c.get("ran"):  # not the line's number: a line added above it is no news
        keys = []
        for test, said in [(c.get("test") or "", c["said"]), *(c.get("same_said") or [])]:  # one fixed is no news of the others
            k = "::".join([c["path"], c["check"], (node or {}).get("qual") or test, hashlib.sha1(said.encode("utf-8", "replace")).hexdigest()[:8]])
            keys.append("%s::%d" % (k, sum(x.startswith(k) for x in keys)))  # and a second one of the same words is
        c["key"], c["keys"] = keys[0], keys[1:]
        return
    if not node:
        return
    text = "\n".join(C._lines((ctx or {}).get("root") or ".", node["path"])[node["line"] - 1:node.get("end") or node["line"]])
    key = lambda kind, more="": "::".join([node["path"], node.get("qual") or node["name"], kind, hashlib.sha1(
        (text + more).encode("utf-8", "replace")).hexdigest()[:8]])
    c["state"] = key("code")  # the same for every finding on this function as it is now, however it was found or worded
    kind = {"behaviour-bug": "shown", "ai-proven": "shown", "behaviour-change": "changed", "old-test-fails": "oldtest"}.get(
        c.get("kind"), "unshown" if c["key"].endswith("::unshown") else None)
    if kind:
        c["key"] = key(kind, c["key"] if kind == "oldtest" else "")


def unanswered(ctx):
    """("main", why) when every pass of the strong model over the diff failed, ("part", what to say) when something else
    did, or None. A question left for another machine to ask, or stopped by the budget, is no failure."""
    from .diffexec import redact
    from .judge import LEAD_PASSES
    asked, whys = (ctx or {}).get("unanswered") or [], (ctx or {}).get("why_unanswered") or {}
    asked = [x for x in asked if not re.search(r"question queued|AI budget", whys.get(x, ""))]
    if not asked:
        return None
    why = whys.get("review of the diff" if "review of the diff" in asked else asked[0], "")
    known = ((r"\b401\b|authentication_error|invalid x-api-key|[Ii]nvalid API key|/login", "the AI service refused the key or login"),
             (r"credit balance|billing", "the AI account has no credit left"),
             (r"\b404\b|not_found_error", "the model isn't available to this account"),
             (r"(?:[Ee]rror(?: code)?:? |HTTP |^)(429|5\d\d)\b|overloaded|rate.?limit|[Tt]imed? ?out|took too long|[Cc]onnection", "the AI service was busy or out of reach; running it again usually helps"))
    why = next((t for rx, t in known if re.search(rx, why)), "") or C.clip(redact(why.split("explanation: ")[-1]).replace("`", "'"), 160).rstrip(".") \
        or "the reason is in this run's log"
    n = asked.count("review of the diff")
    if n >= max(1, LEAD_PASSES):
        return "main", why
    names = list(dict.fromkeys(asked))
    return "part", "%s, so bugs may be missing: %s." % (
        "One of the AI's %d readings of the diff failed" % LEAD_PASSES if n else "The AI model gave no usable answer for part of this review (%s%s)" % (
            ", ".join(names[:4]), " and %d more" % (len(names) - 4) if len(names) > 4 else ""), why)


def _partial(ctx, ai, diffs):
    """What a review that hit a limit did cover, for its first line, or "". Counted here from what was sent and run."""
    from .explain import cap, SPENT
    ctx = ctx or {}
    late = {p for p in ctx.get("left_out") or [] if L.language_of(p)}
    missed = not_compared(ctx, ai, diffs) if diffs is not None else []
    broke = 0 < cap() <= SPENT[0]
    if not (late or broke):
        return ""
    said = []
    if ctx.get("base"):
        files = C.names(ctx["root"], "diff", "--name-only", ctx["base"])
        unread = late | {p for p in files if C.CREDENTIALS.search(p)} | set(ctx.get("left_out") or ()) | set(
            getattr(ctx.get("g"), "unread", None) or ())
        missing = set(files) & unread
        said.append("the AI read %d of %d changed files%s" % (
            len(files) - len(missing), len(files), " (the others are tests)" if missing and all(map(L.is_test_path, missing)) else ""))
    total = [f for f in ctx.get("facts") or [] if f.get("status") == "M" and f["path"].endswith(".py") and not L.is_test_path(f["path"])]
    if total and diffs is not None:
        said.append("%d of %d changed Python functions were run in both versions" % (len(total) - len(missed), len(total)))
    if broke:
        said.append("the $%.2f budget was reached (raise it with `WITNESS_MAX_COST`)" % cap())
    return "; ".join(said)


def also_say(summary, text):
    """Something the reader must know about this review, above what is folded away."""
    head, _, rest = summary.partition(FOLD if FOLD in summary else "\n")
    return head.rstrip() + "\n\n" + text + "\n" + FOLD + "\n" + rest


def held_back(cs):
    """What to say once in the summary though its line comment is already posted: more bugs shown in one function."""
    shown = [(c["key"], sum(ran for _, ran in c.get("more") or [])) for c in cs]
    return ["also:%s:%d" % x for x in shown if x[1]]


def postable(text):
    """Text for a pull request: no secrets, and a power (10**24) stays one instead of starting bold text. In a block of
    code only a written-out secret is replaced: one commit button away from the branch, the code must be the real code."""
    from .detectors import hide
    from .diffexec import redact
    power = lambda t: re.sub(r"(?<=[\w)\]])\*\*(?=[\w(])", r"\\*\\*", t)
    prose = lambda t: "".join("**%s**" % power(x) if k % 2 else power(x) for k, x in enumerate(_BOLD.split(t)))
    out = []
    for k, part in enumerate(re.split(r"(```(?:suggestion|python|java|kotlin|go|ts|js)\n.*?\n```)", str(text), flags=re.S)):
        if k % 2:
            out.append(hide(part))
        else:
            out += [x if x.startswith("`") else prose(x)
                    for x in re.split(r"(```.*?```|`[^`\n]*`)", redact(part), flags=re.S)]
    return "".join(out)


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
        if (d.get("judge") or {}).get("verdict") in ("intended", "bug") or name in changed:
            continue  # "if that's intended, say so" is for what Witness couldn't judge, not what it called a bug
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


def learned(ctx, slug, token, pr=None):
    """Read how often this repository's developers acted on each kind of Witness comment (learn.py) into ctx.
    Best effort: a history that can't be read changes nothing."""
    from . import learn as L
    try:
        r = L.rates(L.history(lambda p: _api("GET", server()[1] + p, token, retry=False), slug, me=_me(token) or ""))
    except Exception as e:  # noqa: BLE001 - learning must never stop the review being posted
        print("witness: could not read past review comments to learn from (%s)" % e, file=sys.stderr)
        return
    ctx["learned"] = r
    ctx["learned_quiet"] = L.quiet_kinds(r, pr)
    ctx["learned_line"] = L.summary_line(r, ctx["learned_quiet"])


def _others_code(ctx):
    """On a Mac outside CI with no container: the authors of this change's commits other than you, or "" if all are
    yours. Your own (or your agent's) code is run like its tests would be; someone else's is not."""
    from . import sandbox as SB
    if sys.platform != "darwin" or os.environ.get("GITHUB_ACTIONS") or os.environ.get("WITNESS_ALLOW_MACOS_RUN") \
            or SB.kind() != "sandbox-exec" or not ctx.get("base"):
        return ""
    root = ctx.get("root") or "."
    me = C.git(root, "config", "user.email", may_fail=True).strip().lower()
    # one line per commit: an author with no email is someone else too
    them = sorted({e.strip() or "someone with no email" for e in C.git(
        root, "log", "--format=%ae", "%s..HEAD" % ctx["base"]).splitlines() if not me or e.strip().lower() != me})
    return ", ".join(them[:3]) + (" and others" if len(them) > 3 else "")


def ai_mode(a, ctx, backend):
    """Turn the AI review on by default when a model is reachable (a sets run, judge and ai), or note why not."""
    if os.environ.get("WITNESS_IN_BEHAVIOUR_CHECK"):  # started by another Witness command: never a model call
        a.ai = a.judge = False
        return
    others = _others_code(ctx)
    if others:  # on a Mac, someone else's code isn't run: macOS can't hide other programs' environments from it
        os.environ["WITNESS_NO_RUN"] = "1"
        a.run = False
        ctx["skipped_run"] = ("**No code was run:** this change has commits by someone else, and on a Mac code can see other "
                              "programs' environments. Set `WITNESS_CONTAINER_IMAGE` to run it in a container, or "
                              "`WITNESS_ALLOW_MACOS_RUN=1` if you trust it.")
        print("witness: not running this change's code: it has commits by %s, and on macOS code can see other "
              "programs' environments. Set WITNESS_CONTAINER_IMAGE to run it in a container, or "
              "WITNESS_ALLOW_MACOS_RUN=1 if you trust it." % others, file=sys.stderr)
    if os.environ.get("WITNESS_NO_RUN"):
        a.run = False  # with or without AI
    if a.no_ai or os.environ.get("WITNESS_AI", "").lower() in ("off", "0", "false", "no"):
        return
    # a split run (WITNESS_EXPLAIN=queue) has no model here but queues its questions for another machine
    has_ai = backend or os.environ.get("WITNESS_EXPLAIN", "").lower() == "queue"
    if os.environ.get("WITNESS_NO_RUN"):  # e.g. a fork's pull request: review, run nothing, whatever else was asked
        a.run = a.judge = a.ai = False
        ctx["leads_only"] = bool(has_ai)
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
    except (Exception, SystemExit):  # noqa: BLE001
        import traceback
        print("witness: the %s stage failed; the review continues without it\n%s" % (name, traceback.format_exc()),
              file=sys.stderr)
        ctx.setdefault("stage_errors", []).append(name)
        return default


def _main(argv):
    from .judge import together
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
    ap.add_argument("--run", action="store_true", help="run changed functions' old and new versions on inputs "
                                                       "taken from the code (no AI; Python; I/O-free code only)")
    ap.add_argument("--fail-on", choices=["critical", "high", "medium", "low", "none"], default="none",
                    help="exit with status 3 when a bug shown by running the old and new code is that severe or worse")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.repo)
    if not C.git(root, "rev-parse", "--verify", "-q", a.base + "^{commit}", may_fail=True).strip():
        # a typo (master for main) must not read as "nothing worth a comment"
        print("witness: --base %s is not a commit in %s" % (a.base, root), file=sys.stderr)
        return 1
    configs.learn(root, a.base, fresh=True)  # before anything of the change is printed or sent
    sha = a.sha or C.git(root, "rev-parse", "HEAD").strip()
    ctx = {"root": root, "base": a.base}
    from . import explain as X
    ai_mode(a, ctx, X.backend())
    # said on every run, so a model call is never a surprise
    if a.ai or ctx.get("leads_only"):
        print("witness: AI review on (%s, via %s): the diff and the changed code are sent to Anthropic%s" % (
            os.environ.get("WITNESS_LEAD_MODEL", "claude-opus-5-6"), X.backend() or "the split-run queue",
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
            ctx["skipped_run"] = ("No code was run: no OS sandbox here. Install bubblewrap and allow unprivileged user "
                                  "namespaces, or set WITNESS_CONTAINER_IMAGE to an image with the project's dependencies.")
    if a.post and (a.run or a.ai):
        from . import sandbox as SB, diffexec as D
        if SB.kind() == "guard":  # only the in-process guard: run values could hold any file the job can read
            D.HIDE_VALUES = True
    if (a.run or a.ai) and ctx.get("facts") is not None:
        from . import runenv as RE  # the project's own environment if there is one, else a new enough Python
        py, src = RE.resolve(root)
        os.environ["WITNESS_PYTHON"] = py
        if any(str(f.get("path", "")).endswith(".py") for f in ctx.get("facts") or []):  # said only when it's used
            print("witness: running the project's code with %s (%s)" % (py, src), file=sys.stderr)
    broke = []
    if (a.run or a.ai) and ctx.get("facts") is not None:
        from . import diffexec as D
        diffs, notes = _stage(ctx, "old and new results", lambda: D.check(ctx), ([], []))
        from . import replay as R
        more, rnotes = _stage(ctx, "recorded inputs", lambda: R.check(ctx), ([], []))
        diffs = together(more, diffs)  # replayed first: what the project's own tests do, and a fix can run them again
        notes += rnotes
        # skipped inside `review`'s behaviour check, which reads only the diffs and has its own run budget
        broke, onotes = ([], []) if os.environ.get("WITNESS_IN_BEHAVIOUR_CHECK") else _stage(
            ctx, "old tests", lambda: R.old_tests(ctx), ([], []))
        notes += onotes
        allc[:] = merge_same_line(old_test_comments(ctx, [b for b in broke if not b["edited"]]), allc)
        for m in notes:
            print("witness: %s" % m, file=sys.stderr)
        overrule(allc, ctx.get("ledger") or [])
    if ctx.get("facts") is not None and not os.environ.get("WITNESS_IN_BEHAVIOUR_CHECK"):  # read, not run: always
        cards = _stage(ctx, "test changes", lambda: test_cards(ctx, _tampering(root, a.base), broke), [])
        allc[:] = merge_same_line(setup_comments(ctx, cards) + cards, allc)
    if a.judge and ctx.get("facts") is not None and diffs is not None:
        from . import explore as E
        more, enotes, ecost = _stage(ctx, "explore", lambda: E.check(
            ctx, skip={d["fn"]["id"] for d in diffs if not d.get("variant")}), ([], [], 0))
        spent += ecost or 0
        costs["explore"] = ecost or 0
        diffs = together(diffs, more)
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
    ctx["intent"] = ctx.get("intent") or _pr_words(ctx)  # what the author said the change is for
    if a.judge and diffs is not None and ctx.get("facts") is not None:
        from . import judge as J
        costs["judge"] = _stage(ctx, "judge", lambda: J.judge_all(ctx, diffs), 0) or 0
        for d in diffs:  # a change the judge never reached is still posted, as unsure
            d.setdefault("judge", {"verdict": "unjudged", "why": ""})  # listed as seen by running code, no AI opinion
        # leads from a model reviewing the diff alone, proven by running code or posted as not proven
        costs["prosecute"] = _stage(ctx, "prosecute", lambda: J.prosecute(ctx, diffs), 0) or 0
        spent += costs["judge"] + costs["prosecute"]
        for l in ctx.get("leads") or []:
            print("witness: lead on %s: %s" % (l["function"], l["issue"][:200]), file=sys.stderr)
        # a finding is posted as a bug only if experiments fail to disprove it
        costs["refute"] = _stage(ctx, "refute", lambda: J.refute(ctx, diffs), 0) or 0
        from . import fix as F  # a fix for each bug that survived, shown only if re-running the inputs confirms it
        costs["fix"] = _stage(ctx, "fix", lambda: F.suggest(ctx, diffs), 0) or 0
        spent += costs["refute"] + costs["fix"]
        print("witness: AI cost by stage: %s" % ", ".join("%s $%.3f" % kv for kv in costs.items()), file=sys.stderr)
        for d in diffs:
            print("witness: judged %s: %s (%s)" % (d["fn"]["name"], d["judge"]["verdict"], d["judge"]["why"]),
                  file=sys.stderr)
    if diffs:
        soften(allc, ctx, diffs)
    if a.ai and ctx.get("facts") is not None and os.environ.get("WITNESS_SECOND_REVIEW") != "off":  # measurement switch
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
    cs, summary = plan(allc, ctx, ai, diffs)
    # what this review has to say beyond its line comments: a second push that says the same posts nothing again
    state = ([] if cs else ["none"]) + ["failed:" + x for x in ctx.get("stage_errors") or []] + \
        [x for x in ("skipped_run", "no_ai", "unrun", "unloaded", "hangs", "left_out", "unanswered") if ctx.get(x)] + \
        (["unread"] if getattr(ctx.get("g"), "unread", None) else [])
    state += held_back(cs)
    if ctx.get("stage_errors"):  # never silent: the developer should know this review is missing a part
        summary = also_say(summary, "Witness hit an internal error in %s (%s), so that part of the review is missing; everything "
                    "else is here. Please report it: the error is in this run's log." % (
                        "one stage" if len(ctx["stage_errors"]) == 1 else "%d stages" % len(ctx["stage_errors"]),
                        ", ".join(ctx["stage_errors"])))
    from . import explain as X
    if 0 < X.cap() <= X.SPENT[0]:  # said once, here, never in a comment
        state.append("budget")
    if ctx.get("unanswered") and "budget" not in state:  # a question the budget stopped: the first line says so
        part = unanswered(ctx)
        summary = also_say(summary, part[1]) if part and part[0] == "part" else summary
    if ctx.get("skipped_run"):  # said in the review itself, not only on stderr, so a silent review isn't misread
        summary = also_say(summary, ctx["skipped_run"])
    if ctx.get("no_ai"):
        summary = also_say(summary, ctx["no_ai"])
    from .detectors import hide, hide_all
    failing, uncounted = gate(cs + ctx.get("off_line", []), a.fail_on)
    if uncounted:
        summary = also_say(summary, "Not counted by `fail-on: %s`: %s." % (a.fail_on, uncounted))
    summary = hide(layout(cs + ctx.get("off_line", []), summary, a.slug, a.pr, ctx.get("notes", ())))
    code = GATE_FAILED if failing else 0  # decided before posting: a review that can't be posted still blocks
    for c in failing:
        said = hide(_headline(c, 300))
        if os.environ.get("GITHUB_ACTIONS"):
            esc = lambda t, more="": re.sub(r"[%%\r\n%s]" % more, lambda m: "%%%02X" % ord(m.group(0)), str(t))
            print("::error file=%s,line=%s::Witness: %s" % (esc(c["path"], ":,"), c["line"], esc(said)))
        else:
            print("witness: blocks at --fail-on %s: %s:%s %s" % (a.fail_on, c["path"], c["line"], said), file=sys.stderr)
    if a.post:
        token = (os.environ.get("GITHUB_TOKEN") or "").strip()  # a line break in it would end up in an error message
        if not (token and a.slug and a.pr):
            print("witness: --post needs --slug, --pr and $GITHUB_TOKEN", file=sys.stderr)
            return 1
        try:
            post(cs, a.slug, a.pr, sha, token, summary=summary, state=state, finished=a.ai and
                 set(state) - set(held_back(cs)) <= {"none"}, again=(lambda bodies: AG.run(ctx, bodies)) if a.run else None,
                 known={(n.get("path"), str(n.get("name")).split(".")[-1]) for n in _fn_nodes(ctx).values()})
        except urllib.error.HTTPError as e:
            hint = " (the workflow needs `permissions: pull-requests: write`; pull requests from forks get a " \
                   "read-only token)" if e.code in (401, 403, 404) else ""
            _not_posted("HTTP %d%s" % (e.code, hint), summary, a.fail_on, code)
        except (OSError, ValueError, http.client.HTTPException) as e:  # no network, or an answer that isn't GitHub's
            _not_posted(e, summary, a.fail_on, code)
        return code
    if a.json:
        # hidden before it becomes JSON: afterwards every quote is \\" and password = "…" isn't recognised
        print(json.dumps(hide_all({"inline": cs, "listed": ctx.get("off_line", []), "summary": summary, "ai": _plain(ai),
                          "cost": X.paid(round(spent + ((ai or {}).get("cost") or 0), 4)),
                          "costs": {k: round(v, 4) for k, v in costs.items()},
                          "agreed": ctx.get("agreed", []),
                          "ledger": ctx.get("ledger", []),
                          "diffs": [{k: v for k, v in d.items() if k not in ("fn", "recheck", "runs", "of")} | {"function": d["fn"]["name"],
                                     "path": d["fn"].get("path"), "line": d["fn"].get("line")}
                                    for d in diffs or []]}), indent=2))
    else:
        for c in cs:
            print("── %s:%d (%s)\n%s\n" % (c["path"], c["line"], c["side"], c["body"]))
        if not cs:
            print("No line comments.")
        print("── summary\n" + summary)
    return code


def _not_posted(why, summary, level, code):
    """The review didn't reach the pull request: a warning on the job, and the review in the job's own summary. Never a failed
    job for that alone; `--fail-on` was decided before."""
    said = "could not post review comments: %s" % re.sub(r"\s+", " ", re.sub(r"Bearer [^\s'\"]+", "Bearer …", str(why)))
    if level != "none":
        said += ". --fail-on %s still counts: %s" % (level, "it blocks" if code else "nothing blocks")
    print("witness: " + said, file=sys.stderr)
    page = os.environ.get("GITHUB_STEP_SUMMARY")
    if os.environ.get("GITHUB_ACTIONS"):
        print("::warning::Witness %s.%s" % (said.replace("%", "%25"), " The review is in this job's summary." if page else ""))
    if page:
        with open(page, "a", encoding="utf-8") as fh:
            fh.write("\n**Witness could not post this review on the pull request** (%s).\n\n%s\n" % (said, summary))


GATE_FAILED = 3  # not 1 (an error) or 2 (a wrong option): the Action fails the job for this one only


def gate(cs, level):
    """(the comments that fail `--fail-on level`, what is that severe but doesn't count, in words). Only a bug Witness showed
    by running code counts, where the old code gives another result: on new code the model wrote both the test and the
    result it expects, and a finding nobody rated has no level to compare."""
    order = ["critical", "high", "medium", "low"]
    if level not in order:
        return [], ""
    bad = lambda sev: sev in order and order.index(sev) <= order.index(level)
    failing = [c for c in cs if any(old and bad(sev) for sev, old in c.get("gate") or [])]
    rest = [c for c in cs if c not in failing]
    new = sum(any(bad(sev) for sev, _ in c.get("gate") or []) for c in rest)
    unrated = sum(any(old and not sev for sev, old in c.get("gate") or []) for c in rest)
    read = sum(c.get("kind") == "ai-unproven" and not c.get("ran") and bad(c.get("severity")) for c in rest)
    said = [(new, "on new code, with no old result to compare"), (read, "from reading the code, not shown by running it"),
            (unrated, "without a severity"),
            (sum(c.get("kind") == "old-test-fails" and bad(c.get("severity")) for c in rest), "that is an old test failing, which your own test run reports")]
    return failing, "; ".join("%d finding%s %s" % (n, "" if n == 1 else "s", w) for n, w in said if n)


FAILED_KEY = "failed"


def _opt(argv, name):
    for k, x in enumerate(argv):
        if x == name and k + 1 < len(argv):
            return argv[k + 1]
        if x.startswith(name + "="):
            return x.split("=", 1)[1]
    return None


def main(argv):
    """pr-comments. If Witness itself fails while posting to a pull request, the pull request is told so (a
    reviewer that silently posts nothing reads as "nothing found"), and the job is not failed for Witness's own bug."""
    from . import diffexec as D
    env, hidden = dict(os.environ), D.HIDE_VALUES
    try:
        return _main(argv)
    except Exception:  # noqa: BLE001
        import traceback
        print("witness: internal error; no review was produced\n%s" % traceback.format_exc(), file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS"):
            print("::warning::Witness hit an internal error and did not review this push.")
        slug, pr, token = _opt(argv, "--slug"), _opt(argv, "--pr"), os.environ.get("GITHUB_TOKEN")
        mark = _mark("%s::%s" % (FAILED_KEY, _opt(argv, "--sha") or ""))  # each push that got no review says so
        if "--post" not in argv or not (slug and pr and token):
            return 1
        try:
            url = "%s/repos/%s/issues/%s/comments" % (server()[1], slug, pr)
            if not _keys(mark) & set().union(*(_keys(c.get("body")) for c in _posted(url, token, _me(token) or "?"))):
                _api("POST", url, token, {"body": (
                    "**Witness** hit an internal error and did not review this push. This is a problem in Witness, "
                    "not in the pull request; the error is in the workflow run's log.\n\n" + mark)})
        except Exception as e:  # noqa: BLE001
            print("witness: could not report the failure on the pull request: %s" % e, file=sys.stderr)
        return 0
    finally:  # what this review set for its own runs is not left behind for whatever the process does next
        os.environ.clear()
        os.environ.update(env)
        D.HIDE_VALUES = hidden

