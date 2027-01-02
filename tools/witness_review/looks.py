"""What the reviewer may look up while it reviews. It asks in its answer and Witness reads for it: files git tracks, as they are now or as
they were on the base branch, and nothing else of the machine; and what a small test it writes does on both versions, in the sandbox. So hostile code can't talk it into opening a key, and the review works the
same over the API and with the `claude` command. Every answer goes through `explain.ask`, which hides secrets."""
import concurrent.futures
import contextlib
import itertools
import os
import posixpath
import re
import subprocess
import threading
import time

from . import codemap as C
from . import configs
from . import explain as X
from . import proofs as P
from . import runners as LR
from . import sandbox as SB
from .detectors import hide, marker

LINES, HITS, WIDE = 400, 50, 240  # lines of one read, lines of one search, characters of a line
ONE, ALL = 14000, 45000  # characters of one answer, of the answers to one question

HOW = """You can look things up in the repository as it is after the change. To do so answer with JSON only:
{"look": [{"grep": "fixed text", "in": "optional folder or file"}, {"read": "path", "from": 10, "to": 120}, {"read": "path", "from": 1, "to": 90, "old": true}]}
Ask for everything you need at once, up to 12 at a time: you get few turns. "old" reads the file as it was before the change."""

TRIES = 8  # of one review
TRY = """
You can also TRY things: {"look": [{"try": "<a whole small test file>", "of": "<path of the changed file it is about>"}]}. Witness runs it on the old and on the new code, without network, and shows you what each
said; what the code prints there is the pull request's own words. A try that shows no difference is no reason to leave a finding out. Let one failing check at its end say everything you want to see (%s): several inputs in one file, each caught on its own so that one error doesn't hide the others. Call the real code through the way its users
reach it. Try what you would otherwise assume: an input a changed rule should no longer take or should still take, a value of a changed constant, whether something new takes effect at all when it is reached from
outside. At most %d files in all, 3 at a time; not for what reading already settles. Ask for look-ups and tries together. A bug that a try shows names it: "tries": [<its number>]."""
SHOW = {".py": "`assert False, repr(results)`", ".go": "`t.Errorf(\"%#v\", results)`", ".rs": "`panic!(\"{:?}\", results)`",
        ".php": "`$this->fail(var_export($results, true))`", ".rb": "`flunk results.inspect`, in rspec `raise results.inspect`",
        ".java": "`fail(results.toString())`", ".cs": "an exception with the results in its message"}


def answer(ctx, q):
    """What one look-up finds, as text."""
    num = lambda v, d: P._int(v) if P._int(v) > 0 else d
    if q.get("try"):
        of = posixpath.normpath(str(q.get("of") or "").replace("\0", ""))
        try:
            return _try(ctx, str(q["try"]), of)
        except (Exception, SB.OutOfTime) as e:  # noqa: BLE001  the review goes on without it
            return "TRY of %s: not run: %s" % (of, _end(hide(str(e), mark(ctx)), 300) or type(e).__name__)
    if q.get("grep"):
        word, where = (str(q.get(k) or "").split("\n")[0].replace("\0", "")[:1000] for k in ("grep", "in"))
        cmd = ["git", "-C", ctx["root"], "--literal-pathspecs", "grep", "-nazF", "--no-recurse-submodules", "-e", word] + (["--", where] if where else [])
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=SB.left(20), env=dict(C.git_env(), **C.index(ctx["root"]))).stdout.decode(errors="replace")
        except (subprocess.TimeoutExpired, SB.OutOfTime):
            r = ""
        hits = [m.groups() for m in re.finditer(r"^([^\0\n]+)\0(\d+)[\0:]", r, re.M) if m.group(1) in _files(ctx) and not C.INSTALLED.search(m.group(1))]
        found = ("%s:%s:%s" % (p, k, src[int(k) - 1][:WIDE]) for p, k in hits for src in [lines(ctx, p)] if src and int(k) <= len(src))  # one by one: no more files read than shown
        said = list(itertools.islice(found, HITS))
        return "SEARCH %s%s: %d lines%s\n%s" % (word, " in %s" % where if where else "", len(hits), ", the first %d" % HITS if len(hits) > HITS else "", "\n".join(said))
    p, old = posixpath.normpath(str(q.get("read") or "").replace("\0", "")), bool(q.get("old"))
    if p not in _files(ctx, old):
        return "READ %s: %s" % (p, "removed by this change; ask for it with \"old\": true" if not old and p in _files(ctx, True) else "not a file you can read here")
    src = lines(ctx, p, old)
    if not src:
        return "READ %s: empty, over 1 MB or not text" % p
    a = max(1, num(q.get("from"), 1))
    b = min(len(src), num(q.get("to"), a + LINES // 2), a + LINES)
    return "%s%s, lines %d-%d of %d:\n%s" % (p, " BEFORE THE CHANGE" if old else "", a, b, len(src), "\n".join("%5d  %s" % (k, src[k - 1][:WIDE]) for k in range(a, b + 1)))


def _place(ctx, p):
    """(where a test of the code file p stands, the command that runs it), or (None, None)."""
    ext, f = os.path.splitext(p)[1], {"path": p, "tests": (), "routeTests": ()}
    example, at = P._example_test(ctx, f), os.path.dirname(p)
    if ext in LR.LANGS and LR.plan(ctx["root"], LR.test_path(p, example))[1] is not None:
        path = LR.test_path(p, example)
    elif ext == ".go":
        path = posixpath.join(at, "witness_try_test.go")
    elif ext == ".py":
        path = posixpath.join(os.path.dirname(example or ""), "test_witness_try.py")
    else:
        name = os.path.basename(example or "x.test" + ext)
        path = posixpath.join(os.path.dirname(example or p), "witness_try" + name[name.index("."):] if "." in name else "witness_try" + ext)
    return (path, P.test_command(ctx["root"], path)) if not os.path.lexists(os.path.join(ctx["root"], path)) else (None, None)


def can_try(ctx):
    """What the reviewer is told about trying things: nothing when no changed file has a test runner here."""
    changed = [p for p in C.names(ctx["root"], "diff", "--name-only", "--no-renames", "--diff-filter=d", ctx["base"]) if P.L.language_of(p) and not P.L.is_test_path(p)]
    ctx["_tries"], how, ctx["_tried"], ctx["_trying"] = 0, {}, [], threading.Lock()
    if SB.kind() == "guard":  # nothing keeps the code from this process's keys
        return ""
    for p in changed:
        ext = os.path.splitext(p)[1]
        if ext not in how and _place(ctx, p)[1]:
            if ext in LR.LANGS:
                threading.Thread(target=_compile, args=(ctx, p), daemon=True).start()
            how[ext] = SHOW.get(ext, "`throw new Error(JSON.stringify(results))`"), p, _place(ctx, p)[0]
    if not how:
        return ""
    ctx["_tries"] = TRIES
    told = {LR.LANGS[x][3] if x in LR.LANGS and LR.plan(ctx["root"], at)[1] is not None else P.OWN[x] % "of the changed file" if x == ".go" else P.OWN[x] if x == ".rb" else
            "A test of `%s` stands at `%s`: relative imports start there." % (p, at) if x in P.JS_EXTS else "" for x, (_, p, at) in how.items()}
    return TRY % (" or ".join(sorted({x[0] for x in how.values()})), TRIES) + "".join("\n" + x for x in sorted(told) if x)


def _compile(ctx, p):
    """Compiles both sides ahead, while the reviewer reads: a try waits for it, and so do the tests afterwards."""
    with ctx["_trying"], contextlib.suppress(Exception, SB.OutOfTime):
        path, cmd = _place(ctx, p)
        for top in (P.new_copy(ctx), P.old_copy(ctx)):
            top and LR._side(top, cmd.root, *LR.plan(cmd.root, path), path)


def _try(ctx, content, of):
    """What the reviewer's own small test says on both versions. It proves nothing by itself: a finding still gets a test that Witness judges."""
    if not ctx.get("_tries") or not ctx["_trying"].acquire(timeout=min(120, max(1, SB.UNTIL[0] - time.time() - 150)) if SB.UNTIL[0] else 420):  # one at a time: they share the copies of the code
        return "TRY of %s: not run: %s" % (of, "the code is still being compiled" if ctx.get("_tries") else "nothing can be tried any more")
    try:
        if ctx["_tries"] <= 0:
            return "TRY of %s: not run: nothing can be tried any more" % of
        if of not in _files(ctx):
            return "TRY of %s: not run: not a file you can read here" % of
        if SB.UNTIL[0] and SB.UNTIL[0] - time.time() < 150:
            return "TRY of %s: not run: no time is left for it" % of
        path, cmd = _place(ctx, of)
        limit = 30 if os.path.splitext(of)[1] in (".py", ".rb", ".php", *P.JS_EXTS) else 90  # with what has to be compiled
        new, old = cmd and P.new_copy(ctx), cmd and P.old_copy(ctx)
        if not new or not old or any(os.path.isfile(os.path.join(old, path[:k])) for k, x in enumerate(path) if x == "/"):  # a file of the old code where a folder is now
            return "TRY of %s: not run: no test of it can run here" % of
        ctx["_tries"] -= 1
        with concurrent.futures.ThreadPoolExecutor(2) as ex:
            ran = list(ex.map(lambda top: P._with_file(top, path, content, lambda: P._run(top, cmd, SB.left(limit))), (old, new)))
        if ran[1][0] == "error" and ctx.get("_clean") and ctx.get("_head"):  # new code may need the test setup this change brings
            ran[1] = P._with_file(ctx["_head"], path, content, lambda: P._run(ctx["_head"], cmd, SB.left(limit)))
        ends = {"pass": " it ended without a failing check", "no-runner": " no runner was found"}
        said = "TRY %d, of %s:\n%s" % (len(ctx["_tried"]) + 1, of, "\n".join(
            "ON THE %s CODE%s:\n%s" % (side, ends.get(state, ""), re.sub(r"(?m)^", "    ", _end(_hidden(ctx, out)))) for side, (state, out) in zip(("OLD", "NEW"), ran)))
        ctx["_tried"].append("%s\n\n%s" % (content, said))
        return said
    finally:
        ctx["_trying"].release()


def _hidden(ctx, out):
    """What the code printed without secrets: also those that only the line in the code shows to be one. Before it is cut: half a key isn't recognised."""
    for v in sorted((v for v in mark(ctx).seen if len(v) > 5), key=len, reverse=True):
        out = out.replace(v, mark(ctx)(v))
    return hide(out, mark(ctx))


def _end(out, most=3500):
    """What a runner says, with the middle left out."""
    return out if len(out) <= most else out[:most // 3] + "\n   ...\n" + out[-most * 2 // 3:]


def lines(ctx, p, old=False):
    """A file's lines with its secrets hidden: in the whole file, before a line is numbered or cut, since half a key isn't recognised."""
    known = ctx.setdefault("_looked", {})
    if (p, old) not in known:
        src = C.rows(C._show(ctx["root"], "%s:%s" % (ctx["base"], p))) if old else C._lines(ctx["root"], p)
        known[p, old] = hide(configs.hide(p, "\n".join(src), mark(ctx), ()), mark(ctx)).split("\n") if src else []
    return known[p, old]


def mark(ctx):
    """One numbering for all a reviewer is shown: a secret has the same number in the diff, in a file and on both sides."""
    return ctx.setdefault("_mark", marker())


def _files(ctx, old=False):
    """The files of one side that may be read: tracked, no credentials, and no link (git would give its text, the file system what it points to)."""
    if "_tracked" not in ctx:
        root = os.path.realpath(ctx["root"])
        side = lambda *cmd: {p for r in C.git(root, *cmd).split("\0") if r.startswith("100") for p in [r.split("\t", 1)[1]] if not C.CREDENTIALS.search(p)}
        ctx["_tracked"] = [{p for p in side("ls-files", "-sz") if os.path.realpath(os.path.join(root, p)) == os.path.join(root, p) and os.path.isfile(os.path.join(root, p))},
                           side("ls-tree", "-rz", ctx["base"])]
    return ctx["_tracked"][old]


def short():
    """Whether there is no time or money for another question after this one."""
    return bool(SB.UNTIL[0] and SB.UNTIL[0] - time.time() < 100 or 0 < X.cap() < 2 * X.SPENT[0])


def talk(ctx, base, task, key, rounds, ask, system, ai, news=None, **k):
    """The answer that has `key` in it, after at most `rounds` rounds of look-ups: {"text"} or {"error"}; what it costs is added to `ai` at once.
    `news` gives what became known since the last round. `base` comes first in every question about this pull request, so it is paid for once."""
    said = X.CUT + task
    for n in range(rounds + 1):
        if n and news:
            said += news()
        last = n == rounds or short()  # the answer itself still has to be paid for
        r = ask(ctx["root"], base + said + (X.CUT + "No more look-ups: answer now." if last else ""), system=system, **k)
        if "took too long" in (r.get("error") or "") and not (SB.UNTIL[0] and SB.UNTIL[0] - time.time() < 60):  # no answer would mean no review: once more, thinking less
            r, last = ask(ctx["root"], base + said + X.CUT + "No more look-ups: answer now.", system=system, **dict(k, effort="medium")), True
        ai["cost"] += r.get("cost") or 0
        want = P._json(r.get("text"), lambda v: isinstance(v, dict) and (key in v or isinstance(v.get("look"), list)))
        if r.get("error") or last or want and key in want or not want and (P._json(r.get("text"), P._is_bugs) or re.fullmatch(r"\s*(```\w*\s*)?\[\s*\]\s*(```)?\s*", r.get("text") or "")):  # (a bare list is an answer too)
            break
        if not want:  # words, or half an answer
            said += X.CUT + "Your last answer was not the JSON asked for. Answer with that JSON only."
            continue
        asked = [q for q in want["look"][:12] if isinstance(q, dict)]
        with concurrent.futures.ThreadPoolExecutor(2) as ex:
            room = min(ONE, ALL // max(1, len(asked)))
            got = [a if len(a) <= room or a.startswith("TRY ") else a[:room].rpartition("\n")[0] + "\n(cut here: ask for the rest)" for a in ex.map(lambda q: answer(ctx, q), asked)]
        said += X.CUT + "YOU ASKED FOR:\n\n" + ("\n\n".join(got) or "(nothing)").replace(X.CUT.strip(), "")
    return dict(r, talk=base + said)
