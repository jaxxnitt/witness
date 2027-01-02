"""What a call gave, whole, as a tree that another process can compare: the old version's with the new one's.

TREE is the part that runs beside the project's code and reads the values. A tree is a list: ["v", text] a plain value, ["s", type, items],
["u", type, items] a set, ["m", type, pairs] a dict, ["o", type, fields], ["e", type, text, fields] an error, ["f", name] a
function of the project, ["?"] what differs from run to run or can't be looked into (`part` says what). compare() tells how much two results differ:

    REAL    another value, or one a caller can tell from it: a finding
    FORM    what no caller notices: the order of a dict's keys, a float's last digit, an error's words. Said in the summary, never on a line
    HIDDEN  only what a caller doesn't see: private fields, a new field
"""
import json
import math
import os
import re

SAME, HIDDEN, FORM, REAL = range(4)

TREE = r'''
import asyncio as _aio, collections as _cl, copyreg as _cr, datetime as _dt, enum as _en, functools as _ft, hashlib as _hl, inspect as _in, io as _io, itertools as _it
import os as _os, pickle as _pk, re as _re, sys as _sys, types as _ty
NODES = 20000  # values of one result that are written out: what follows is compared by its hash
_left, _open_now, part, late, peek, awaited, changed = [0], set(), set(), [False], [False], [False], set()  # changed: names of the functions this change touches
_tops = sorted({_os.getcwd(), _os.path.realpath(_os.getcwd())}, key=len, reverse=True)
_ours = _ft.lru_cache(None)(lambda f: _os.path.realpath(f or "/").startswith((_tops[-1] + _os.sep, _tops[0] + _os.sep)))
def here(s):
    """s without what differs between two runs of the same code: addresses, the folder this version was checked out to, a traceback's lines of code."""
    for r in _tops:
        s = s.replace(r, "<repo>")
    return _re.sub(r"(<[^<>\n]*) at 0x[0-9a-fA-F]+| at 0x[0-9a-fA-F]{9,}", r"\1", _re.sub(r"(Traceback \(most recent call last\):)(?:(?:\\n|\n) (?:(?!\\n).)*)+", r"\1", s))
def _sha(b):
    return _hl.sha1(b).hexdigest()[:12]
def _text(s):
    s = here(s)
    return s if len(s) <= NODES else "%s… %d characters #%s" % (s[:NODES], len(s), _sha(s.encode("utf-8", "replace")))
def _plain(x):
    return x is None or type(x) in (bool, int, float, complex, str, bytes) or type(x) in (
        list, tuple, dict, set, frozenset, _cl.deque, _cl.defaultdict, _cl.OrderedDict, _cl.Counter) and all(map(_plain, _it.chain(x, x.values()) if isinstance(x, dict) else x))
def _short(v):
    s = _re.sub(r" at 0x[0-9a-fA-F]+", "", repr(v))
    return s if len(s) <= 80 else s[:80] + "…"
def tree(x, top=False):
    """x as a tree. top: with its public properties, when its class is the project's: what a caller reads of a private field."""
    _left[0] = NODES
    _open_now.clear()
    try:
        return _node(x, top)
    except (Exception, RecursionError):
        if late[0]:
            raise
        part.add("a `%s`" % type(x).__name__)
        return ["?"]
def _many(items):
    if any(type(v) is str and v.startswith("Traceback (most recent call last)") for v in items):  # its lines, one by one: see here()
        items = [v for v in items if not (type(v) is str and v[:1] == " ")]
    out = []
    for i, v in enumerate(items):
        if _left[0] < 0:
            if _plain(items[i:]):
                out.append(["v", "… %d more #%s" % (len(items) - i, _sha(here(repr(items[i:])).encode("utf-8", "replace")))])
            else:
                part.add("what follows the first %d values" % NODES)
            break
        out.append(_node(v))
    return out
def _taken(x, most=1000):
    out = []
    try:
        for v in x:
            if len(out) == most or _left[0] < 0:
                part.add("what is yielded after the first %d" % len(out))
                break
            out.append(_node(v))  # as it is now: what makes it can change it later
    except Exception as e:
        if late[0]:
            raise
        out.append(["v", "then raises %s" % type(e).__name__])
    return out
def _fields(x, top):
    got, cls = dict(getattr(x, "__dict__", None) or {}), type(x)
    for c in cls.__mro__:
        s = vars(c).get("__slots__", ())
        got.update((k, getattr(x, k)) for k in ([s] if isinstance(s, str) else list(s)) if k not in got and not k.startswith("__") and hasattr(x, k))
    kept = lambda k, v: isinstance(k, str) and not k.startswith("__") and type(v).__module__ not in ("_thread", "threading", "logging") and \
        type(getattr(cls, k, None)).__name__ != "cached_property"
    out = [[k, _node(v)] for k, v in sorted(got.items(), key=str) if kept(k, v)]
    for c in cls.__mro__ if _ours(getattr(_sys.modules.get(cls.__module__), "__file__", None)) else ():
        for k, p in vars(c).items():
            if type(p).__name__ in ("property", "cached_property") and k[0] != "_" and k not in [f[0] for f in out]:
                try:
                    out.append([k, _node(getattr(x, k)) if top and k not in changed else ["?", "property"]])
                except Exception as e:
                    if late[0]:
                        raise
                    out.append([k, ["v", "raises %s" % type(e).__name__]])
    return out
def _node(x, top=False):
    _left[0] -= 1
    cls, t, home = type(x), type(x).__name__, type(x).__module__
    if isinstance(x, _en.Enum):
        return ["v", "%s.%s" % (t, x._name_)]
    for b in (bool, int, float, complex, str, bytes):
        if isinstance(x, b):
            text = ["v", _text(b.__repr__(x))]
            return text if cls is b or home == "numpy" else ["o", t, [["", text]]]
    if _in.iscoroutine(x):
        return ["?"] if peek[0] else x.close() or ["v", "a coroutine, not awaited"]
    if isinstance(x, _dt.datetime) and x.tzinfo:  # the same moment and offset, whoever made the zone
        return ["v", "%r, UTC offset %s" % (x.replace(tzinfo=None), x.utcoffset())]
    if isinstance(x, (type, _ty.ModuleType)) or home in ("_thread", "threading", "logging"):
        return ["v", getattr(x, "__qualname__", getattr(x, "__name__", t)) if isinstance(x, (type, _ty.ModuleType)) else here(repr(x)) if t in ("Logger", "RootLogger") else t]
    if isinstance(x, (_ty.FunctionType, _ty.MethodType, _ty.BuiltinFunctionType)):
        if not _ours(getattr(getattr(x, "__code__", None), "co_filename", None)):
            return ["v", x.__qualname__]
        part.add("what the function it gives back does")
        return ["f", x.__qualname__]
    if isinstance(x, _re.Pattern) and len(repr(x.pattern)) > 150:  # Python cuts its text short
        return ["o", t, [["pattern", _node(x.pattern)], ["flags", ["v", str(x.flags)]]]]
    if t == "partial" and home == "functools":
        return ["o", t, [["func", _node(x.func)], ["args", _node(x.args)], ["keywords", _node(x.keywords)]]]
    if id(x) in _open_now:
        return ["v", "<itself>"]
    _open_now.add(id(x))
    try:
        if hasattr(x, "dtype") and hasattr(x, "shape") and hasattr(x, "tobytes"):  # numpy
            vals = ["v", "bytes #" + _sha(x.tobytes())] if x.size > NODES and x.dtype.kind != "O" else _node(x.tolist())
            return ["o", "array", [["dtype", ["v", str(x.dtype)]], ["shape", ["v", str(x.shape)]], ["values", vals]]]
        if home.split(".")[0] == "pandas" and hasattr(x, "to_numpy"):
            cols = list(x.columns) if hasattr(x, "columns") else [getattr(x, "name", None)]
            types = [str(d) for d in x.dtypes] if hasattr(x, "columns") else [str(x.dtype)]
            return ["o", t, [["columns", _node(cols)], ["dtypes", _node(types)], ["values", _node(x.to_numpy().tolist())],
                             ["index", _node(x.index.tolist() if hasattr(x, "index") else None)]]]
        body = None
        if isinstance(x, (dict, _ty.MappingProxyType)):
            body = ["m", t, _many(list(x.items()))]
        elif isinstance(x, (list, tuple, _cl.deque, type({}.keys()), type({}.values()), type({}.items()))):
            body = ["s", t if getattr(x, "maxlen", None) is None else "%s(maxlen=%d)" % (t, x.maxlen), _many(list(x))]
        elif isinstance(x, (set, frozenset)):
            body = ["u", t, _many(sorted(x, key=lambda v: here(repr(v))))]
        elif isinstance(x, BaseException):
            return ["e", t, _text(str(x)), _fields(x, False) + ([["cause", ["v", type(x.__cause__).__name__]]] if x.__cause__ else [])]
        elif isinstance(x, (_io.StringIO, _io.BytesIO)):
            return ["o", t, [["text", _node(x.getvalue())], ["at", _node(x.tell())]]]
        elif hasattr(x, "__next__") and hasattr(x, "__iter__") and not isinstance(x, _io.IOBase):
            return ["?"] if peek[0] else ["s", "generator" if isinstance(x, _ty.GeneratorType) else "iterator", _taken(x)]
        fields = _fields(x, top)
        if body:
            return ["o", t, [["", body]] + fields] if fields else body
        if fields:
            return ["o", t, fields]
        if cls.__repr__ is not object.__repr__ and not _re.search(r" at 0x|\.\.\.|…", repr(x)):
            return ["v", _text(repr(x))]
        try:
            f, args, *more = x.__reduce_ex__(4)
            if f is _cr.__newobj__ and not any(more):
                return ["o", t, []]
            return ["o", t, [["", _node([list(args)] + [list(v) if hasattr(v, "__next__") else v for v in more])]]]
        except Exception:
            part.add("a `%s`" % t)
            return ["?"]
    finally:
        _open_now.discard(id(x))
def given(v):
    """The tree of what a caller gets: an async function's result awaited, a generator's items."""
    awaited[0] = _in.iscoroutine(v)
    if awaited[0]:
        v = _aio.run(v)
    if _in.isasyncgen(v):
        async def drain(out):
            async for x in v:
                out.append(tree(x))
                if len(out) == 1000:
                    part.add("what is yielded after the first 1000")
                    break
            return out
        return ["s", "generator", _aio.run(drain([]))]
    return tree(v, True)
def left(now, blob, change=()):
    """(what a call left changed in what it was given, how that was before): its object, rows it added to a list."""
    state, was = {}, {}
    for k, v in dict(_pk.loads(blob), **dict(change)).items():
        try:
            if k not in now or k == "cls" or _pk.dumps(v, 4) == _pk.dumps(now[k], 4):
                continue
        except Exception:
            pass
        a, b = tree(v, not peek[0]), tree(now[k], not peek[0])
        if a != b:
            state[k], was[k] = b, a
    return state, was
'''


PROPERTY = ["?", "property"]  # one that isn't read: of an object inside another, or changed itself
MOMENT = re.compile(r"datetime|\d{4}-\d\d-\d\d|\d\d:\d\d")  # a date or a time in a value's text


def _values(x, y, loose):
    """Two plain values, by their text."""
    whole, cut = lambda t: t.lstrip("-").isdigit(), "…" in x[-1:] + y[-1:]
    x, y = x.rstrip("…"), y.rstrip("…")
    if cut and (x.startswith(y) or y.startswith(x)):  # "…" is what differs from run to run (steady)
        return SAME, ""
    try:
        p, q = float(x), float(y)
        if not whole(x) and not whole(y) and math.isclose(p, q, rel_tol=1e-12):
            return FORM, "only a float's last digits differ"
        if loose and p > 1e8 and math.isclose(p, q, rel_tol=1e-4):  # a time, a moment later
            return SAME, ""
    except ValueError:
        pass
    if MOMENT.search(x):
        p, q = re.split(r"(\d+|…)", x), re.split(r"(\d+|…)", y)
        if len(p) == len(q) and all(a == b or "…" in (a, b) or loose and a.isdigit() and b.isdigit() for a, b in zip(p, q)):
            return SAME, ""
    return REAL, ""


def _bare(t):
    """t without private fields and properties."""
    return t if not isinstance(t, list) else [_bare(x) for x in t if not (isinstance(x, list) and len(x) == 2 and x[0] != "v" and (str(x[0])[:1] == "_" or x[1] == PROPERTY))]


def _keyed(t):
    return {json.dumps(_bare(p[2][0])) if p[0] == "s" and len(p[2]) == 2 else "": p[2][1] if p[0] == "s" and len(p[2]) == 2 else p for p in t[2]}


def _same_fields(a, b, loose):
    a, b, got = dict(a), dict(b), []
    for k in {**a, **b}:
        if k[:1] == "_":
            got.append((HIDDEN, "the private field `%s`" % k) if a.get(k) != b.get(k) else (SAME, ""))
        elif k in a and k in b:
            got.append((HIDDEN, "the property `%s`" % k) if a[k] != b[k] and PROPERTY in (a[k], b[k]) else differ(a[k], b[k], loose))
        else:
            got.append((HIDDEN, "the new field `%s`" % k) if k in b else (REAL, "without `%s`" % k))
    return got


def differ(a, b, loose=False):
    """(how much two trees differ, in what way: for REAL, words that say what the new value's text doesn't). loose: a time or a date may be a moment later."""
    ka, kb, got = a[0], b[0], []
    if a == b or "?" in (ka, kb) or {ka, kb} == {"f"} or {ka, kb} == {"f", "o"} and "partial" in (a[1], b[1]):
        return SAME, ""
    if ka != kb:
        return REAL, ""
    if ka == "v":
        return _values(a[1], b[1], loose)
    if ka == "e":
        code = lambda e: "0" if e[2] in ("", "None", "False") else e[2] if re.fullmatch(r"-?\d+", e[2]) else "1"  # what the program ends with
        got = [(REAL, "")] * (a[1] != b[1] or a[1] == "SystemExit" and code(a) != code(b)) + [(FORM, "only the error's words differ")] * (a[2] != b[2])
        return max(got + _same_fields(a[3], b[3], loose), default=(SAME, ""), key=lambda x: x[0])
    if a[1] != b[1] and {a[1], b[1]} != {"generator", "iterator"}:
        got.append((REAL, "as %s, no longer as %s" % (b[1], a[1])))
    if ka == "o":
        got += _same_fields(a[2], b[2], loose)
    elif ka == "u":
        got.append((REAL, "") if sorted(map(str, map(_bare, a[2]))) != sorted(map(str, map(_bare, b[2]))) else (SAME, ""))
    elif ka == "m":
        p, q = _keyed(a), _keyed(b)
        if set(p) != set(q):
            return REAL, ""
        got += [differ(p[k], q[k], loose) for k in p] + ([(FORM, "only the order of its keys differs")] if list(p) != list(q) else [])
    elif len(a[2]) != len(b[2]):
        return REAL, ""
    else:
        got += [differ(x, y, loose) for x, y in zip(a[2], b[2])]
    return max(got, default=(SAME, ""), key=lambda x: x[0])


def compare(x, z, loose=False):
    """(how much, in what way, where) two results {"r": [what happened, tree], "state", "was", "said"} differ; where: "" for what the call gave."""
    if x["r"][0] != z["r"][0]:
        return REAL, "", ""
    got = [differ(x["r"][1], z["r"][1], loose) + ("",)]
    for k in {**x["state"], **z["state"]}:
        level, how = differ(x["state"].get(k) or z["was"][k], z["state"].get(k) or x["was"][k], loose)
        got.append((HIDDEN, "the private variable `%s`" % k, k) if level and k.split(".")[-1][:1] == "_" else (level, how, k))
    if not loose and x.get("said") != z.get("said") and None not in (x.get("said"), z.get("said")):
        got.append((REAL, "", "said"))
    if not loose and x["r"][0] != "raises" and x.get("awaited") != z.get("awaited"):
        got.append((REAL, "to be awaited" if z["awaited"] else "no longer to be awaited", ""))
    if not loose and x["r"][0] == "returns" and z.get("alias") and not x.get("alias"):
        got.append((REAL, "now `%s` itself, not a copy" % z["alias"], ""))
    return max(got, key=lambda g: g[0])


def steady(ts):
    """What is the same in every one of these trees of the same call; ["?"] for what isn't."""
    a = ts[0]
    if all(t == a for t in ts):
        return a
    if a[0] in "smo" and all(t[:2] == a[:2] and len(t[2]) == len(a[2]) for t in ts):
        rows = list(zip(*(t[2] for t in ts)))
        vary = [{str(x) for x in r} for r in rows if any(x != r[0] for x in r)]
        if a[0] == "s" and a[1] != "tuple" and sum(map(len, vary)) > len(set().union(*vary)):  # items change places: one that didn't is luck
            return a[:2] + [[["?"]] * len(rows)]
        if a[0] != "o":
            return a[:2] + [[steady(r) for r in rows]]
        if all(len({f[0] for f in r}) == 1 for r in rows):
            return a[:2] + [[[r[0][0], steady([f[1] for f in r])] for r in rows]]
    if a[0] == "v" and all(t[0] == "v" and _values(a[1], t[1], False)[1].startswith("only a float") or t == a for t in ts):
        return ["v", os.path.commonprefix([t[1] for t in ts]) + "…"]  # the time, a millionth of a second later
    if a[0] == "v" and all(t[0] == "v" and MOMENT.search(t[1]) for t in ts):  # the date can be the same while the second isn't
        parts = [re.split(r"(\d+)", t[1]) for t in ts]
        if len({len(p) for p in parts}) == 1:
            return ["v", "".join(p[0] if len(set(p)) == 1 else "…" for p in zip(*parts))]
    return ["?"]


def settled(runs):
    """One result out of several runs of the same call by one version, or None when it isn't the same thing every time."""
    if len({r["r"][0] for r in runs}) > 1 or any(r["state"].keys() != runs[0]["state"].keys() for r in runs):
        return None
    out = dict(runs[0], r=[runs[0]["r"][0], steady([r["r"][1] for r in runs])], state={k: steady([r["state"][k] for r in runs]) for k in runs[0]["state"]},
               said=runs[0].get("said") if len({str(r.get("said")) for r in runs}) == 1 else None)
    return out if out["r"][1] != ["?"] or runs[0]["r"][1] == ["?"] else None


def unsteady(*both):
    text = lambda res: re.sub(r"… \d+ (more|characters) #\w+", "", "".join(map(show, [res["r"][1], *res["state"].values()])))  # (cut, not unsteady)
    return ["what differs from run to run"] if any(res.get("said", "") is None or "…" in text(res) for res in both) else []


def is_tree(t):
    """Whether t has the shape _node gives (not by recursion: a value can be nested deeper than Python goes)."""
    todo = [t]
    while todo:
        t = todo.pop()
        if not isinstance(t, list) or not t or t != ["?"] and (len(t) < 2 or not isinstance(t[1], str)):
            return False
        if t[0] in ("s", "m", "u") and len(t) == 3 and isinstance(t[2], list):
            todo += t[2]
        elif (t[0] == "o" and len(t) == 3 or t[0] == "e" and len(t) == 4 and isinstance(t[2], str)) and isinstance(t[-1], list) and all(
                isinstance(f, list) and len(f) == 2 and isinstance(f[0], str) for f in t[-1]):
            todo += [f[1] for f in t[-1]]
        elif t[0] not in ("?", "v", "f") or len(t) > 2:
            return False
    return True


def show(t):
    """A tree as Python writes the value; private fields are left out."""
    k = t[0]
    if k in "vf":
        return t[1]
    if k == "?":
        return "…"
    if k == "e":
        more = ", ".join("%s=%s" % (n, show(v)) for n, v in t[3] if n[:1] != "_" and v != PROPERTY)
        return t[1] + (": " + t[2] if t[2] else "") + (" (%s)" % more if more else "")
    if k == "m":
        text = "{%s}" % ", ".join("%s: %s" % tuple(map(show, p[2])) if p[0] == "s" and len(p[2]) == 2 else show(p) for p in t[2])
        return text if t[1] == "dict" else "%s(%s)" % (t[1], text)
    if k == "o":
        return "%s(%s)" % (t[1], ", ".join((n and n + "=") + show(v) for n, v in t[2] if n[:1] != "_" and v != PROPERTY))
    items = ", ".join(map(show, t[2]))
    form = {"list": "[%s]", "tuple": "(%s,)" if len(t[2]) == 1 else "(%s)", "set": "{%s}" if t[2] else "set(%s)", "iterator": "iter[%s]",
            "generator": "['yields', %s]" if t[2] else "['yields'%s]"}
    return form.get(t[1], t[1].replace("%", "%%") + "([%s])") % items


def text(r):
    """[what happened, its text] of a result's [what happened, tree]."""
    return [r[0], show(r[1])]


def window(a, b, n=400):
    """Two texts cut to n characters around the first place they differ."""
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    lo = i - n // 3 if i > n // 2 and max(len(a), len(b)) > n else 0
    return tuple(("…" if lo else "") + t[lo:lo + n] + ("…" if len(t) > lo + n else "") for t in (a, b))
