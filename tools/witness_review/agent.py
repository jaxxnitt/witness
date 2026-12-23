"""Witness inside the agent's loop: before an AI agent finishes a turn, tell it what its edits touch outside the files
it edited. All facts come from the call graph, with the exact lines, so the agent can check them.

  witness-review agent-check            print the brief for the uncommitted change (nothing to say: says so)
  witness-review agent-check --hook     Claude Code Stop hook: reads the hook's JSON on stdin; asks the agent to
                                        look at the brief once, then lets it finish (each brief is given once)
  witness-review agent-check --install  add the Stop hook to .claude/settings.local.json in this repository

What the brief holds, most likely to break first:
  - a function or class the change deleted or renamed that is still called
  - a function whose parameters changed, with its callers in files the change did not touch
  - a function whose body changed, with its callers in files the change did not touch
  - the tests that reach the change, and changed functions no test reaches
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import sys

from . import codemap as C, command, configs
from . import contracts as K

MAX_CHARS = 6000          # about 1,500 tokens: the brief is read on every turn that changes code
MAX_PER_FN = 6            # call sites shown for one function
STATE = "agent-state.json"


def _root(cwd):
    return C.git(cwd, "rev-parse", "--show-toplevel", may_fail=True).strip() or None


def _params(lines, start, name=None):
    """The parameter list as written, from the line a definition starts on: '(a, b=2)'. None if not found.
    Decorators above the definition are skipped: `@app.route("/x")` is not the signature."""
    text = "\n".join(lines[start - 1:start + 29])
    m = re.search(r"\b%s\s*(<[^>()]*>)?\s*\(" % re.escape(name), text) if name else None
    i = m.end() - 1 if m else text.find("(")
    if i < 0:
        return None
    depth = 0
    for j in range(i, len(text)):
        depth += text[j] == "("
        depth -= text[j] == ")"
        if depth == 0:
            return re.sub(r"\s+", " ", text[i:j + 1]).replace("( ", "(").replace(" )", ")").replace(",)", ")")
    return None


def _split_params(sig):
    """'(a, b=f(1, 2), *c)' -> ['a', 'b=f(1, 2)', '*c']: split on top-level commas."""
    body, out, depth, cur, quote = sig[1:-1], [], 0, "", None
    for ch in body:
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'`":
            quote = ch
        elif ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
            continue
        cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _name(param):
    return re.split(r"[=:?\s]", param.lstrip("*&."), 1)[0]


def compatible(old, new):
    """True when every existing call still fits: the old parameters are kept, in order and with the same names,
    and every added one is optional (has a default, '?', or collects extra arguments). Types are not compared."""
    a, b = _split_params(old), _split_params(new)
    if len(b) < len(a) or [_name(x) for x in a] != [_name(x) for x in b[:len(a)]]:
        return False
    if any(("=" in x) and "=" not in y for x, y in zip(a, b)):  # a default was taken away
        return False
    return all("=" in x or "?" in _name(x) + x.split(":")[0] or x.startswith("*") or x.startswith("...")
               for x in b[len(a):])


def _call_args(call, name):
    """[(positional count, keyword names)] for every call to `name` in this source text, or None when any can't be
    read for sure (*args, **kwargs, an unclosed call, text that doesn't parse)."""
    import ast
    out = []
    for m in re.finditer(r"\b%s\s*\(" % re.escape(name), call):
        depth, k, quote = 1, m.end(), None
        while k < len(call) and depth:
            ch = call[k]
            if quote:
                quote = None if ch == quote and call[k - 1] != "\\" else quote
            elif ch in "\"'":
                quote = ch
            else:
                depth += {"(": 1, ")": -1}.get(ch, 0)
            k += 1
        if depth:
            return None  # unclosed: can't tell
        try:
            node = ast.parse("_f" + call[m.end() - 1:k], mode="eval").body
        except SyntaxError:
            return None
        if not isinstance(node, ast.Call) or any(isinstance(a, ast.Starred) for a in node.args) or \
                any(kw.arg is None for kw in node.keywords):
            return None
        out.append((len(node.args), {kw.arg for kw in node.keywords}))
    return out or None


def broken_calls(g, root, stale, name, old, new):
    """The stale calls the signature change really breaks: each checked against both signatures (call_fits)."""
    def text(c, ln):
        lines = C._lines(root, g.nodes[c]["path"])
        return "\n".join(lines[x - 1] for x in sorted(C.call_lines(root, g.nodes[c]["path"], ln)) if 0 < x <= len(lines))
    return [(c, ln) for c, ln in stale if not call_fits(text(c, ln), name, old, new)]


def call_fits(call, name, old, new):
    """True when every call to `name` in this text binds the same arguments to the same parameters under both
    signatures and leaves no required new parameter unfilled, so the signature change doesn't touch it (a
    two-argument call is unaffected by a parameter inserted third). False when it can't tell for sure."""
    calls = _call_args(call, name)
    if not calls:
        return False

    def binding(sig, npos, kw):
        ps = [p for p in _split_params(sig) if p and _name(p) not in ("self", "cls")]
        star = next((n for n, p in enumerate(ps) if p.startswith("*")), len(ps))
        positional = [_name(p) for p in ps[:star] if p != "/"]
        if npos > len(positional) and not any(p.startswith("*") and not p.startswith("**") for p in ps):
            return None
        names = {_name(p) for p in ps}
        if not kw <= names and not any(p.startswith("**") for p in ps):
            return None
        required = {_name(p) for p in ps if "=" not in p and not p.startswith("*") and p != "/"}
        return positional[:npos] if required <= set(positional[:npos]) | kw else None
    return all(binding(old, n, kw) is not None and binding(old, n, kw) == binding(new, n, kw) for n, kw in calls)


def _site(g, caller, line):
    lines = C._lines(g.root, g.nodes[caller]["path"])
    code = lines[line - 1].strip()[:140] if 0 < line <= len(lines) else ""
    return "%s:%d  `%s`" % (g.nodes[caller]["path"], line, code)


def _may_inherit(g, path, cls, name, seen=()):
    """Whether a class may get this method from a parent: one that has it, or one whose code isn't in the repository."""
    import builtins
    info = g.files.get(path) or {}
    c = next((c for c in info.get("classes") or [] if c["name"] == cls), None)
    if not c:
        return False
    head = " ".join(C._lines(g.root, path)[c["start"] - 1:c["start"] + 11])
    if info["lang"] == "python":  # a keyword (metaclass=…) is not a parent
        head = re.sub(r"\b\w+\s*=\s*[\w.]+(\([^()]*\))?", "", head.split(":", 1)[0]) + ":"
    elif info["lang"] != "ruby":  # a type parameter (class W<T>) isn't either
        for _ in range(4):
            head = re.sub(r"<[^<>{}]*>", "", head)
    parents = r"(\((?:[^()]|\([^()]*\))*\))" if info["lang"] == "python" else r"[^{]*?((?:extends|implements|:|<)[^{]*)"
    m = re.search(r"\b%s\b\s*%s" % (re.escape(cls), parents), head)
    for base in re.findall(r"(?<![\w.])[A-Za-z_][\w.]*", re.sub(r"\[[^\]]*\]", "", m.group(1)) if m else ""):
        short = base.split(".")[-1]
        if short in ("extends", "implements", "public", "private", "protected", "object", "ABC", "ABCMeta", "Protocol", "Generic"):
            continue
        if info["lang"] == "python" and isinstance(getattr(builtins, base, None), type):
            if hasattr(getattr(builtins, base), name):
                return True
            continue
        homes = [p for p, i in g.files.items() if any(x["name"] == short for x in i.get("classes") or [])]
        if not homes or short in seen or any((p, "%s.%s" % (short, name)) in g.fn_ids or _may_inherit(
                g, p, short, name, tuple(seen) + (cls,)) for p in homes):
            return True
    return False


def _still_called(g, n, changed_files):
    """Calls left in the code to a function or class the change removed: [(caller id, line)].
    Counted only where the name cannot mean anything else: nothing else of that name is defined in the caller's
    file or in what it imports, and the call is in the same file or in a file that imports the removed one."""
    path, qual, name = n["path"], n.get("qual") or n["name"], n["name"]
    is_method = "." in qual
    cls = qual.rsplit(".", 1)[0].split(".")[-1] if is_method else None
    stem = os.path.splitext(os.path.basename(path))[0]
    fam = C.family(C.L.language_of(path) or "")
    defs = g.defs.get(fam, name) if getattr(g, "defs", None) else None
    out, home = [], g.files.get(path)
    if home and not is_method and (C.rebinds(C._lines(g.root, path), name, moved=True) or any(  # moved, and still importable from here
            re.search(r"\b%s\b" % re.escape(name), re.sub(r"\bfrom\s+\S+", "", t)) for t in home.get("all_imports", ()))):
        return []
    for f, info in g.files.items():
        if C.family(info["lang"]) != fam:
            continue
        sees = f == path or path in g.imported.get(f, ()) or \
            (path not in g.files and any(re.search(r"\b%s\b" % re.escape(stem), t) for t in info.get("all_imports", ())))
        if not sees or f != path and not is_method and C.rebinds(C._lines(g.root, f), name):
            continue
        if defs and any(p == f or p in g.imported.get(f, ()) for p in defs["file"]):
            continue  # another definition of this name is in reach: the call may be to that one
        if any(re.search(r"\bimport\b[^#]*\b%s\b" % re.escape(name), t) and
                             not re.search(r"\b%s\b" % re.escape(stem), t) for t in info.get("all_imports", ())):
            continue  # the file imports this name from another module, which still defines it
        for fn in info["funcs"] + [{"qual": "", "calls": info.get("outside", ())}]:
            for callee, line in fn["calls"]:
                nm, recv, _new = C._callee_name(callee)
                if nm != name:
                    continue
                if is_method and _may_inherit(g, path, cls, name):
                    return []  # only an override is gone, or Witness can't see the parent: the calls may well work
                if is_method:
                    if not ((recv in ("self", "this") and f == path and fn["qual"].startswith(cls + ".")) or recv == cls):
                        continue
                elif recv is not None and recv != stem:
                    continue
                cid = g.fn_ids.get((f, fn["qual"])) if fn["qual"] else g.by_key.get(("file", f, ""))
                if cid is not None:
                    out.append((cid, line))
    return out


def _applied_decorators(root, g):
    out = set()
    for f in g.files:
        for ln in C._lines(root, f):
            m = re.match(r"\s*@([A-Za-z_]\w*)", ln)
            if m:
                out.add(m.group(1))
    return out


def _unfollowed(root, g, i, changed_files, sites):
    """Uses of the function's name the call graph did not turn into a call: alias imports (`import f as g`), the
    function stored or passed as a value, getattr by name. [(path, line, text)]."""
    n = g.nodes[i]
    name, path = n["name"], n["path"]
    stem = os.path.splitext(os.path.basename(path))[0]
    known = {(g.nodes[c]["path"], ln) for c, ln in sites}
    fam = C.family(C.L.language_of(path) or "")
    rx = re.compile(r"\b%s\b" % re.escape(name))
    call = re.compile(r"(?<![\w.])(?:\w+\.)?%s\s*\(" % re.escape(name))
    out = []
    for f, info in g.files.items():
        if f in changed_files or C.family(info["lang"]) != fam or C.L.is_test_path(f):
            continue
        if not (path in g.imported.get(f, ()) or any(stem in t for t in info.get("all_imports", ()))):
            continue
        for k, ln in enumerate(C._lines(root, f), 1):
            if (f, k) in known or not rx.search(ln) or call.search(ln) or ln.strip().startswith(("#", "//")):
                continue
            t = ln.strip()
            plain_import = re.match(r"(from\s+\S+\s+)?import\b", t) and not re.search(r"\b%s\s+as\b" % re.escape(name), t)
            if plain_import or re.match(r"(async\s+)?(def|class|function|fn|func)\b", t):
                continue
            out.append((f, k, t[:100]))
    return out


def _unfollowed_lines(items):
    if not items:
        return []
    out = ["    and %d use%s Witness cannot follow (another name or a stored reference; check by hand):" % (
        len(items), "" if len(items) == 1 else "s")]
    out += ["      %s:%d  %s" % x for x in items[:3]]
    return out


def brief(root, base="HEAD"):
    """(text, facts). text is None when there is nothing outside the edited files worth saying."""
    configs.learn(root, base)
    C.load_scan_cache(root)
    g = C.build(root)
    C.save_scan_cache(root, g)
    rv = C.review(g, base)
    if not rv["changedFns"]:
        return None, {"changed": 0}
    changed = [i for i in rv["changedFns"] if not g.nodes[i].get("test")]
    changed_files = {g.nodes[i]["path"] for i in rv["changedFns"]}
    changed_files.update(p for _, _, p in C.changed(root, base))
    removed, sig, body = [], [], []
    for i in changed:
        n = g.nodes[i]
        if n["status"] == "D":
            calls = _still_called(g, n, changed_files)
            if calls:
                removed.append((i, calls))
            continue
        if n["status"] != "M":
            continue
        outside = [(c, ln) for c in n.get("callers") or [] if g.nodes[c]["path"] not in changed_files
                   for ln in C._call_sites(g, c, i)[:2]] + [x for x in g.outside.get(i, []) if g.nodes[x[0]]["path"] not in changed_files]
        before = C._show(root, "%s:%s" % (base, n["path"])) or ""
        old = _params(before.splitlines(), _base_line(before, n), n["name"]) if before else None
        new = _params(C._lines(root, n["path"]), n["line"], n["name"])
        if old and new and old != new and not compatible(old, new):
            stale = C.stale_calls(g, root, base, i, changed_files)  # edited files too: the call's own lines decide
            stale = broken_calls(g, root, stale, g.nodes[i]["name"], old, new)
            if stale:
                sig.append((i, old, new, stale))
            continue
        if not outside:
            continue
        else:
            body.append((i, outside, "parameters %s -> %s; existing calls still fit" % (old, new)
                         if old and new and old != new else None))
    xs = _cross(root, g, base, changed, changed_files)
    tests = sorted({g.nodes[t]["path"] for i in changed for t in g.nodes[i].get("reachedBy") or []})
    # a decorator runs wherever it is applied, which the call graph doesn't see as a call: never "untested" on that basis
    applied = _applied_decorators(root, g) if any(g.nodes[i]["status"] in ("A", "M") and not g.nodes[i].get("reachedBy")
                                                  for i in changed) else set()
    untested = [i for i in changed if g.nodes[i]["status"] in ("A", "M") and not g.nodes[i].get("reachedBy")
                and g.nodes[i]["name"] not in applied]
    unfollowed = {i: _unfollowed(root, g, i, changed_files, outside_sites)
                  for i, outside_sites in [(x[0], x[3]) for x in sig] + [(x[0], x[1]) for x in body]}
    facts = {"changed": len(changed), "removedStillCalled": len(removed), "signatureChanged": len(sig),
             "bodyChangedCalledElsewhere": len(body), "tests": len(tests), "untested": len(untested),
             "otherServicesCalling": len(xs["callers"]), "routesGoneButCalled": len(xs["gone"]),
             "callsReachingNoRoute": len(xs["broken"])}
    if not (removed or sig or body or xs["callers"] or xs["gone"] or xs["broken"]):
        return None, facts

    L = ["Witness read your uncommitted change against the call graph of the whole repository (static: nothing was "
         "run). The call graph can miss calls made through other names; where it saw such uses, they are listed. "
         "Please check these before you finish."]
    if removed:
        L.append("\nREMOVED BUT STILL CALLED (these calls will fail):")
        for i, calls in removed:
            L.append("- %s was deleted or renamed, but is still called from:" % C._where(g, i))
            L += ["    " + _site(g, c, ln) for c, ln in calls[:MAX_PER_FN]]
            if len(calls) > MAX_PER_FN:
                L.append("    … and %d more" % (len(calls) - MAX_PER_FN))
    if sig:
        L.append("\nPARAMETERS CHANGED, CALLS NOT UPDATED (calls whose lines you did not edit, in any file):")
        for i, old, new, outside in sig:
            L.append("- %s: %s -> %s" % (C._where(g, i), old[:120], new[:120]))
            L += ["    " + _site(g, c, ln) for c, ln in outside[:MAX_PER_FN]]
            if len(outside) > MAX_PER_FN:
                L.append("    … and %d more" % (len(outside) - MAX_PER_FN))
            L += _unfollowed_lines(unfollowed.get(i))
    if body:
        L.append("\nBODY CHANGED, ALSO CALLED HERE (files you did not edit; not run, so check they still get what they "
                 "expect):")
        for i, outside, note in body:
            L.append("- %s%s, called from:" % (C._where(g, i), " (%s)" % note[:200] if note else ""))
            L += ["    " + _site(g, c, ln) for c, ln in outside[:MAX_PER_FN]]
            if len(outside) > MAX_PER_FN:
                L.append("    … and %d more" % (len(outside) - MAX_PER_FN))
            L += _unfollowed_lines(unfollowed.get(i))
    if xs["gone"]:
        L.append("\nROUTE REMOVED OR CHANGED, OTHER SERVICES STILL CALL THE OLD ONE (Witness found no route here that serves it now):")
        for what, sites in xs["gone"]:
            L.append("- " + what)
            L += ["    " + x for x in sites[:MAX_PER_FN]]
            if len(sites) > MAX_PER_FN:
                L.append("    … and %d more" % (len(sites) - MAX_PER_FN))
    if xs["broken"]:
        L.append("\nYOUR CALLS TO OTHER SERVICES THAT REACH NO ROUTE:")
        L += ["- " + x for x in xs["broken"][:MAX_PER_FN * 2]]
    if xs["callers"]:
        L.append("\nOTHER SERVICES CALL WHAT YOU CHANGED (code outside this repository or service; does it still get "
                 "what it expects?):")
        for what, sites in xs["callers"]:
            L.append("- " + what)
            L += ["    " + x for x in sites[:MAX_PER_FN]]
            if len(sites) > MAX_PER_FN:
                L.append("    … and %d more" % (len(sites) - MAX_PER_FN))
    if tests:
        L.append("\nTESTS THAT REACH YOUR CHANGE (run them): " + ", ".join(tests[:15]) +
                 (" and %d more" % (len(tests) - 15) if len(tests) > 15 else ""))
    if untested:
        L.append("NO TEST REACHES (by the call graph): " + ", ".join(C._where(g, i) for i in untested[:10]) +
                 (" and %d more" % (len(untested) - 10) if len(untested) > 10 else ""))
    L.append("\nIf you have checked these and all is well, say so briefly and finish. Witness will not repeat this.")
    text = "\n".join(L)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit("\n", 1)[0] + "\n… (cut to stay short; run `witness-review agent-check` for all of it)"
    return text, facts


def _contract_key(r):
    if r["kind"] == "http":
        return ("http", r.get("method"), r.get("path"))
    return (r["kind"], r.get("key"), r.get("rpc"))


def _label(r):
    if r["kind"] == "http":
        return "%s %s" % (r.get("method") or "ANY", (r.get("path") or "").replace("{**}", "…"))
    if r["kind"] == "grpc":
        return "gRPC %s/%s" % (r["key"].split(".")[-1], r.get("rpc") or "*")
    return "%s %s" % (r["kind"], r["key"])


def _peer_line(roots, mf_repo, c):
    root = roots.get(mf_repo)
    code = ""
    if root:
        lines = C._lines(root, c["file"])
        code = lines[c["line"] - 1].strip()[:120] if 0 < c["line"] <= len(lines) else ""
    where = "%s/%s:%d" % (mf_repo, c["file"], c["line"]) if mf_repo != roots.get("__self__") else "%s:%d" % (c["file"], c["line"])
    return where + ("  `%s`" % code if code else "")


def _cross(root, g, base, changed, changed_files):
    """Contracts the change touches: routes / rpcs / messages it serves that other services call, routes it removed
    that are still called, and calls it makes that reach no route. Other services are the other services in this
    repository and the repositories listed in .witness/workspace.json."""
    out = {"callers": [], "gone": [], "broken": []}
    files = [p for p in changed_files if p in g.files]
    if not files:
        return out
    try:
        sub_now = C.build(root, sources={p: C.read_text(os.path.join(root, p)) or "" for p in files})
        now = K.extract(root, sub_now, all_files=list(g.files))
        base_src = {p: t for p, t in ((p, C._show(root, "%s:%s" % (base, p))) for p in files) if t}
        sub_base = C.build(root, sources=base_src)
        before = K.extract(root, sub_base, all_files=list(g.files), sources=base_src)
    except Exception:  # noqa: BLE001 - the base map is optional: without it the brief just has fewer facts
        return out
    if not (now["provides"] or now["consumes"] or before["provides"]):
        return out  # the change touches no contract: skip the whole-repository scan
    peers = K.peers(root, base)
    full = K.extract(root, g)
    me = full["repo"]
    roots = {me: root, "__self__": me}
    for pm in peers:
        roots.setdefault(pm["repo"], pm.get("root"))
    consumers = [dict(full, provides=[])] + [dict(pm, provides=[]) for pm in peers]

    def callers_of(provs, svc_manifest):
        probe = dict(svc_manifest, consumes=[], provides=provs)
        j = K.join([probe] + consumers)
        return [l for l in j["links"] if l["dst"][0] == me and l["to"]]

    changed_qual = {(g.nodes[i]["path"], g.nodes[i].get("qual")) for i in changed}
    now_keys = {(_contract_key(r), r["service"]) for r in now["provides"]}
    gone = [r for r in before["provides"] if (_contract_key(r), r["service"]) not in now_keys and r.get("kind") != "event"]
    if gone:
        per = {}
        stale = callers_of(gone, full)
        # a call that still reaches a route as the code is now (its method unknown, say) is not broken
        j = K.join([dict(full, consumes=[])] + [dict(m, provides=[], consumes=[l["from"] for l in stale
                                                                              if l["from"]["repo"] == m["repo"]])
                                                 for m in consumers])
        still = {(l["from"]["repo"], l["from"]["file"], l["from"]["line"]) for l in j["links"] if l["dst"][0] == me}
        for l in stale:
            if (l["from"]["repo"], l["from"]["file"], l["from"]["line"]) in still:
                continue
            r = l["to"][0]
            per.setdefault((_label(r), r.get("fn"), r["file"], r["service"]), []).append(
                _peer_line(roots, l["from"]["repo"], l["from"]))
        for (lab, fn, f, svc), sites in per.items():
            new = [r for r in now["provides"] if r.get("fn") == fn and r["file"] == f]
            now_txt = (" (it now serves %s)" % ", ".join(sorted({_label(r) for r in new}))) if new else ""
            out["gone"].append(("%s, served by %s in %s, is gone%s. Still called from:" % (lab, fn or "?", f, now_txt), sites))
    touched = [r for r in now["provides"] if (r["file"], r.get("fn")) in changed_qual]
    if touched:
        per = {}
        for l in callers_of(touched, full):
            r = l["to"][0]
            k = (_label(r), r.get("fn"))
            per.setdefault(k, []).append(_peer_line(roots, l["from"]["repo"], l["from"]))
        out["callers"] = [("%s, served by %s which you changed, is called from:" % (lab, fn or "?"), sites)
                          for (lab, fn), sites in per.items()]
    mine = [c for c in now["consumes"] if (c["file"], c.get("fn")) in changed_qual]
    if mine:
        everyone = [dict(full, consumes=[])] + [dict(pm, consumes=[]) for pm in peers]
        j = K.join([dict(now, provides=[], consumes=mine)] + everyone)
        for u in j["unlinked"]:
            if u.get("mismatch") or u["reason"].startswith("no matching route"):
                c = u["consumer"]
                out["broken"].append("%s:%d calls %s %s, but %s" % (c["file"], c["line"], c.get("method") or "",
                                                                    c.get("raw"), u["reason"]))
    return out


def _base_line(before, n):
    """Where the function started in the base version: found again by scanning it."""
    info = C.scan_file(n["path"], before)
    for f in info["funcs"]:
        if f["qual"] == n.get("qual"):
            return f["start"]
    return 1


def _state_path(root):
    return os.path.join(root, ".witness", "cache", STATE)


CLAIM_SECTIONS = ("REMOVED BUT STILL CALLED", "PARAMETERS CHANGED", "ROUTE REMOVED OR CHANGED",
                  "YOUR CALLS TO OTHER SERVICES THAT REACH NO ROUTE")


def claim_lines(text):
    """The brief's lines that state something will fail (a removed function still called, calls not updated, a route
    gone), each without its line number. Only these stop the agent."""
    out, on = [], False
    for ln in text.splitlines():
        if ln and not ln.startswith((" ", "-")):
            on = ln.startswith(CLAIM_SECTIONS)
            continue
        if on and ln.strip():
            out.append(re.sub(r":\d+\b", ":", ln.strip()))
    return out


def hook(stdin):
    """Claude Code Stop hook. Asks the agent to look once per distinct brief, so it can never loop."""
    try:
        data = json.loads(stdin or "{}")
    except ValueError:
        data = {}
    root = _root(data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    if not root:
        return None
    try:
        text, _facts = brief(root)
    except Exception as e:  # noqa: BLE001 - never stop the agent because Witness failed; the error is printed
        print("witness agent-check: %s" % e, file=sys.stderr)
        return None
    if not text:
        return None
    claims = claim_lines(text)
    if not claims:  # context only (body changed, also called here; other services call it): printed, never blocks
        return None
    # remember the claims, not the text: a line shift or a re-worded note must not stop the agent again
    key = hashlib.sha256("\n".join(sorted(claims)).encode()).hexdigest()
    path = _state_path(root)
    try:
        with open(path) as fh:
            seen = json.load(fh).get("given", [])
    except (OSError, ValueError):
        seen = []
    if key in seen:
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump({"given": (seen + [key])[-50:]}, fh)
    return {"decision": "block", "reason": text}


def hook_command():
    return " ".join(map(shlex.quote, command("agent-check", "--hook")))


def install(repo):
    """Add the Stop hook to .claude/settings.local.json (personal settings, kept out of git by Claude Code)."""
    root = _root(repo) or os.path.abspath(repo)
    path = os.path.join(root, ".claude", "settings.local.json")
    try:
        with open(path) as fh:
            settings = json.load(fh)
    except FileNotFoundError:
        settings = {}
    except ValueError:
        raise SystemExit("%s is not valid JSON; fix it first, then run this again." % path)
    stop = settings.setdefault("hooks", {}).setdefault("Stop", [])
    cmd = hook_command()
    for group in stop:  # replace an older Witness entry instead of adding a second
        group["hooks"] = [h for h in group.get("hooks", []) if not (
            "witness_review" in h.get("command", "") and "agent-check" in h.get("command", ""))]
    stop[:] = [grp for grp in stop if grp.get("hooks")]
    stop.append({"hooks": [{"type": "command", "command": cmd, "timeout": 180}]})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(settings, fh, indent=2)
        fh.write("\n")
    return path


def main(argv):
    ap = argparse.ArgumentParser(prog="witness-review agent-check", description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", default="HEAD")
    ap.add_argument("--hook", action="store_true", help="run as a Claude Code Stop hook (JSON on stdin and stdout)")
    ap.add_argument("--install", action="store_true", help="add the Stop hook to .claude/settings.local.json")
    a = ap.parse_args(argv)
    if a.install:
        path = install(a.repo)
        print("Witness agent check installed in %s.\nBefore Claude Code finishes a turn that changed code, it will "
              "be shown what the change touches outside the files it edited." % path, file=sys.stderr)
        return
    if a.hook:
        out = hook(sys.stdin.read())
        if out:
            print(json.dumps(out))
        return
    root = _root(a.repo)
    if not root:
        raise SystemExit("Not a git repository: %s" % a.repo)
    text, facts = brief(root, a.base)
    print(text or "Witness found nothing outside your edits to check (%d functions changed)." % facts.get("changed", 0))
