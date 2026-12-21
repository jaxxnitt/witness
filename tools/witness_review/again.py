"""On the next push: the call an earlier comment showed, run once more on the old code and the new. The comment carries, hidden, only
a function's path, its name, the call and a hash of the old result. No code travels in it: whoever could forge one can only have a function this pull
request changes, or a caller of one, called with values written out, by the runner and in the sandbox of every other call."""
import ast
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time

from . import codemap as C, diffexec as D

MARK = "<!-- witness-run:%s -->"


def _values(call):
    """(arguments, keywords) of a call written with plain values only; anything else in it raises."""
    x = ast.parse(call, mode="eval").body
    if any(k.arg is None for k in x.keywords):
        raise ValueError("**")
    return tuple(ast.literal_eval(a) for a in x.args), {k.arg: ast.literal_eval(k.value) for k in x.keywords}


def _hash(r):
    """A result as the comment gave it: recorded calls write a list as `list[1]` where a run of this module writes `[1]`."""
    text = str(r[1]).split(":")[0] if r[0] == "raises" else " ".join(
        x for x in re.split(r"[\s\[\](){},:]+", str(r[1])) if x not in ("list", "tuple", "set", "frozenset"))
    return hashlib.sha256(("%s %s" % (r[0] == "raises", text)).encode("utf-8", "replace")).hexdigest()[:16]


def mark(ctx, d):
    """The hidden marker for a behaviour change shown by one call, or "": the call can't be written down, or looks like a secret."""
    from .detectors import hide
    try:
        _values(d["call"])
        n = ctx["g"].nodes[d["fn"]["id"]]
        # a result that isn't shown isn't hashed either: a short secret can be guessed from its hash
        if d.get("via") or d["before"][0] == "leaves" or not D._callable(ctx["root"], n) or D.HIDE_VALUES or D.redact(str(d["before"][1])) != str(d["before"][1]):
            return ""
    except (SyntaxError, ValueError, AttributeError, LookupError, TypeError):
        return ""
    text = json.dumps([n["path"], n.get("qual") or n["name"], d["call"], _hash(d["before"])])
    return MARK % base64.b64encode(text.encode()).decode() if len(text) < 2000 and D.redact(d["call"]) == hide(d["call"]) == d["call"] else ""


def run(ctx, bodies, python=None, seconds=120):
    """{comment: ("fixed" | "still", what the run showed)} for the markers at the end of Witness's own comments. One that can't be
    told isn't in it. After `seconds` no other run is started."""
    out, until, old = {}, time.time() + seconds, tempfile.mkdtemp(prefix="witness-again-")
    try:
        for body in bodies:
            try:
                shown = _one(ctx, body, python, until, old)
            except Exception as e:  # noqa: BLE001 - what an old comment holds must never cost the new review
                print("witness: could not run an earlier finding again (%s)" % C.clip(e, 200), file=sys.stderr)
                continue
            if shown:
                out[body] = shown
    finally:
        C.worktree_remove(ctx["root"], old)
        shutil.rmtree(old, ignore_errors=True)
    return out


def _is_async(text, a, b):
    return bool((re.search(r"(?m)^\s*(async\s+)?def\b", "\n".join((text or "").split("\n")[a - 1:b])) or [0, 0])[1])


def _one(ctx, body, python, until, wt):
    m = re.findall(MARK % r"([\w+/=]{1,3000})", body)
    if not m:
        return None
    path, name, call, had = json.loads(base64.b64decode(m[-1]))
    root, nodes, (args, kw) = ctx["root"], ctx["g"].nodes, _values(call)
    ids = {f["id"] for f in ctx["facts"]}
    ids |= {c for i in ids for c in nodes[i].get("callers") or []}
    n = next((nodes[i] for i in ids if (nodes[i]["path"], nodes[i].get("qual") or nodes[i]["name"]) == (path, name)), None)
    was = next((x for x in C.scan_file(path, C._show(root, "%s:%s" % (ctx["base"], path)) or "")["funcs"] if x["qual"] == name), None) if n else None
    if not was or not D._callable(root, n):
        return None
    if not os.path.exists(os.path.join(wt, ".git")):
        C.worktree_add(root, wt, ctx["base"])
    spec, got = {"module": C.module_name(root, path), "name": D._callable(root, n), "cases": [[repr(args), repr(kw)]]}, []
    if _is_async(C._show(root, "%s:%s" % (ctx["base"], path)), was["start"], was["end"]) != _is_async("\n".join(C._lines(root, path)), n["line"], n["end"]):
        return None  # a run awaits both, but a caller of one gets a coroutine
    for at, a, b in ((wt, was["start"], was["end"]), (root, n["line"], n["end"])) * 2:
        g = D._run(at, dict(spec, watch=[path, name.split(".")[-1], a, b]), python) if time.time() < until else {}
        if "results" not in g or not g["ran"][0][0] or g["ran"][0][1]:
            return None  # it doesn't load, the call doesn't reach the function, Witness blocked it, or no time is left
        got.append(g["results"][0] + ([g["ran"][0][0]] if g["results"][0][0] == "raises" else []))  # its own error, or one of what it calls
    old, new = got[:2]
    if got[2:] != [old, new] or _hash(old) != had:
        return None  # not the same twice, or the base branch, the date or the machine gives another result now than the comment says
    same = old == new
    if old[:2] == new[:2] and not same:
        return None  # the same kind of error from elsewhere: no word on whether it is the old one
    # what ran, not the text of the marker; a backtick in a value would end the code, and the rest of it be read as Markdown
    plain = lambda r: [r[0], str(r[1]).replace("`", "'")]
    call, old, new = "`%s`" % C.clip(D._show(args, kw, spec["name"]), 160).replace("`", "'"), plain(old), plain(new)
    return ("fixed", "%s %s again, as before this pull request" % (call, D._say(new, new, 160))) if same else (
        "still", "%s %s" % (call, D.say_change(old, new)))
