#!/usr/bin/env python3
"""Block view (prototype): a changed Java file shown as labelled code blocks with Witness evidence.

    blockview.py --base BASE_DIR --head HEAD_DIR --vbe vbe.json --out page.html [--title T]

Every label is derived deterministically from the code's structure (members, top-level statements,
guards, loops, try/catch) and from Witness's own claims, tests and line slices. No language model.
"""
import argparse
import bisect
import difflib
import html
import json
import os
import re

# ---------------------------------------------------------------- lexing helpers

def mask(src, strings=True):
    """Same-length copy of src with comments (and optionally string contents) blanked out."""
    out = list(src)
    i, n = 0, len(src)
    while i < n:
        if src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if src[k] != "\n":
                    out[k] = " "
            i = j
        elif src[i] in "\"'":
            q = src[i]
            j = i + 1
            while j < n and src[j] != q and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            if strings:
                for k in range(i + 1, min(j, n)):
                    out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


def match(m, i):
    o = m[i]
    c = {"{": "}", "(": ")", "[": "]"}[o]
    d = 0
    for j in range(i, len(m)):
        if m[j] == o:
            d += 1
        elif m[j] == c:
            d -= 1
            if d == 0:
                return j
    return len(m) - 1


def first_word(s):
    w = re.match(r"\s*([A-Za-z_]\w*)", s)
    return w.group(1) if w else ""


KEYWORDS = set("""abstract assert boolean break byte case catch char class const continue default do double else enum
extends final finally float for goto if implements import instanceof int interface long native new package private
protected public return short static strictfp super switch synchronized this throw throws transient try void volatile
while var record yield true false null""".split())
NOT_CALLS = {"if", "for", "while", "switch", "catch", "synchronized", "return", "new", "throw", "super", "this"}
BLOCK_WORDS = {"if", "for", "while", "try", "do", "switch", "synchronized", "else"}


def calls(masked_text):
    names = []
    for mm in re.finditer(r"(new\s+)?([A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*)\s*\(", masked_text):
        if mm.group(1):
            continue
        name = re.sub(r"\s+", "", mm.group(2))
        if name.split(".")[-1] in NOT_CALLS or name in KEYWORDS:
            continue
        if name not in names:
            names.append(name)
    return names


def short(s, n=70):
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"

# ---------------------------------------------------------------- Java structure


def compact(expr, n=26):
    """Shortens long argument lists: foo(a, very long thing) -> foo(…)."""
    out, i = "", 0
    while i < len(expr):
        ch = expr[i]
        if ch == "(":
            j = match(expr, i)
            inner = expr[i + 1 : j]
            out += "(" + (compact(inner, n) if len(inner) <= n else "…") + ")"
            i = j + 1
        else:
            out += ch
            i += 1
    return re.sub(r"\s+", " ", out).strip()


def outer_calls(src, m, a, b):
    """Top-level calls in src[a:b] (not those nested in another call's arguments), as readable text."""
    out, i = [], a
    pat = re.compile(r"(new\s+)?([A-Za-z_][\w]*(?:\s*\.\s*[A-Za-z_]\w*)*)\s*\(")
    while i < b:
        mm = pat.search(m, i, b)
        if not mm:
            break
        name = re.sub(r"\s+", "", mm.group(2))
        p = mm.end() - 1
        q = match(m, p)
        last = name.split(".")[-1]
        if last in NOT_CALLS or name in KEYWORDS:
            i = mm.end()
            continue
        text = ("new " if mm.group(1) else "") + name + "(" + src[p + 1 : q] + ")"
        # follow a chain: foo().bar()
        k = q + 1
        while True:
            ch = re.match(r"\s*\.\s*([A-Za-z_]\w*)\s*\(", m[k:b])
            if not ch:
                break
            p2 = k + ch.end() - 1
            q2 = match(m, p2)
            text += "." + ch.group(1) + "(" + src[p2 + 1 : q2] + ")"
            k = q2 + 1
        if mm.start() > 0 and m[mm.start() - 1] == "." and out:
            out[-1] += "." + text
        else:
            out.append(compact(text))
        i = k
    return out


class Member:
    pass


def parse_params(hdr):
    if "(" not in hdr:
        return [], []
    a = hdr.index("(")
    b = match(hdr, a)
    inner = hdr[a + 1 : b]
    parts, depth, cur = [], 0, ""
    for ch in inner:
        if ch in "<(":
            depth += 1
        elif ch in ">)":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur)
    types, names = [], []
    for p in parts:
        p = re.sub(r"@\w+(\.\w+)*(\s*\([^)]*\))?", " ", p)
        toks = [t for t in p.split() if t != "final"]
        if not toks:
            continue
        names.append(toks[-1])
        types.append(re.sub(r"<.*>", "", "".join(toks[:-1])).split(".")[-1])
    return types, names


def strip_annotations(s):
    return re.sub(r"@\w+(\.\w+)*(\s*\((?:[^()]|\([^()]*\))*\))?", " ", s)


def statements(m, a, b):
    """Top-level statements of the block body m[a:b] as (start, end, first_word)."""
    out, i = [], a
    while True:
        while i < b and m[i].isspace():
            i += 1
        if i >= b:
            break
        s, k, end = i, i, None
        w = first_word(m[s : s + 30])
        while k < b:
            ch = m[k]
            if ch in "([":
                k = match(m, k) + 1
                continue
            if ch == ";":
                end = k + 1
                break
            if ch == "{":
                e = match(m, k) + 1
                t = e
                while t < b and m[t].isspace():
                    t += 1
                nw = first_word(m[t : t + 12])
                if nw in ("else", "catch", "finally") or (w == "do" and nw == "while"):
                    k = t
                    continue
                if w in BLOCK_WORDS or m[s] == "{":
                    end = e
                    break
                k = e
                continue
            k += 1
        end = end or b
        out.append((s, end, w))
        i = end
    return out


def parse_java(src):
    m = mask(src)
    mc = mask(src, strings=False)
    starts = [0] + [i + 1 for i, ch in enumerate(src) if ch == "\n"]
    line = lambda off: bisect.bisect_right(starts, off)  # 1-based
    cm = re.search(r"\b(class|interface|record|enum)\s+(\w+)", m)
    cls = cm.group(2)
    ob = m.index("{", cm.end())
    cb = match(m, ob)
    decl_start = src.rfind("\n", 0, max(src.rfind("\n", 0, cm.start()), 0)) + 1
    # class declaration line(s), including annotations directly above it
    hdr_lines = src[:ob].splitlines()
    cls_decl = []
    for ln in reversed(hdr_lines):
        if ln.strip().startswith(("import ", "package ")) or not ln.strip():
            break
        cls_decl.insert(0, ln.strip())
    members, i = [], ob + 1
    while True:
        raw = i
        while i < cb and m[i].isspace():
            i += 1
        if i >= cb:
            break
        j, k, end, hdr_end = i, i, None, None
        while k < cb:
            ch = m[k]
            if ch in "([":
                k = match(m, k) + 1
                continue
            if ch == ";":
                end, hdr_end = k + 1, k
                break
            if ch == "{":
                hdr_end = k
                e = match(m, k) + 1
                t = e
                while t < cb and m[t].isspace():
                    t += 1
                if t < cb and m[t] == ";":
                    e = t + 1
                end = e
                break
            k += 1
        if end is None:
            break
        mem = Member()
        disp = raw
        while disp < j and src[disp].isspace():
            disp += 1
        mem.start, mem.code_start, mem.end = disp, j, end
        mem.first_line, mem.last_line = line(disp), line(end - 1)
        mem.text = src[disp:end]
        hdr_raw = src[j:hdr_end]
        hdr = strip_annotations(m[j:hdr_end])
        mem.header_src = hdr_raw
        mem.annotations = re.findall(r"@(\w+)", m[j:hdr_end])
        mem.norm = re.sub(r"\s+", " ", mc[j:end]).strip()
        if re.search(r"\b(class|interface|record|enum)\s+[A-Za-z_]", hdr):
            mem.kind = "type"
            mem.name = re.search(r"\b(?:class|interface|record|enum)\s+(\w+)", hdr).group(1)
            mem.key = "type:" + mem.name
            mem.types, mem.params = [], []
        elif "(" in hdr.split("=")[0]:
            pre = hdr[: hdr.index("(")].split()
            mem.name = pre[-1]
            mem.kind = "ctor" if mem.name == cls else "method"
            mem.types, mem.params = parse_params(hdr)
            mem.key = "%s:%s(%s)" % (mem.kind, mem.name, ",".join(mem.types))
            mem.private = "private" in pre
        else:
            left = hdr.split("=")[0].split()
            mem.name = left[-1]
            mem.kind = "const" if ("static" in left and "final" in left) else "field"
            mem.key = "field:" + mem.name
            mem.types, mem.params = [], []
            mem.value = short(src[j:hdr_end].split("=", 1)[1], 40) if "=" in src[j:hdr_end] else None
        mem.body = None
        if mem.kind in ("method", "ctor") and m[hdr_end] == "{":
            bo, bc = hdr_end, match(m, hdr_end)
            mem.body = (bo, bc)
            mem.stmts = statements(m, bo + 1, bc)
        members.append(mem)
        i = end
    return dict(src=src, m=m, cls=cls, cls_decl=cls_decl, members=members, line=line,
                class_body=(ob, cb), header_end_line=line(decl_start))

# ---------------------------------------------------------------- labels

def guard_throw(m, s, e):
    """If m[s:e] is `if (cond) { throw new X(..); }` return (cond_span, X)."""
    a = m.index("(", s)
    b = match(m, a)
    rest = m[b + 1 : e]
    t = re.match(r"\s*\{?\s*throw\s+(?:new\s+(\w+))?", rest)
    if t and "else" not in rest and rest.count(";") == 1:
        return (a + 1, b), t.group(1) or "exception"
    return None


def catch_clauses(m, s, e):
    out = []
    for cm in re.finditer(r"\bcatch\s*\(", m[s:e]):
        a = s + cm.end() - 1
        b = match(m, a)
        types = re.sub(r"\s+\w+\s*$", "", m[a + 1 : b]).strip()
        bo = m.index("{", b)
        bc = match(m, bo)
        out.append((types, bo + 1, bc))
    return out


def try_part(m, s):
    t = m.index("try", s)
    bo = m.index("{", t)
    return bo + 1, match(m, bo)


def summarise_catch(src, m, a, b, in_loop):
    parts, ends = [], False
    for s, e, w in statements(m, a, b):
        if w == "if":
            g = guard_throw(m, s, e)
            if g:
                parts.append("gives up (throws) when %s" % short(src[g[0][0] : g[0][1]], 40))
                continue
        if w == "throw":
            parts.append("rethrows")
            ends = True
            continue
        if w == "return":
            parts.append("returns")
            ends = True
            continue
        cs = outer_calls(src, m, s, e)
        if any(re.match(r"(LOG|log|logger|LOGGER)\b", c) for c in cs):
            parts.append("logs a warning")
        elif cs:
            parts.append(", ".join(cs))
        elif "=" in m[s:e]:
            parts.append("updates " + first_word(m[s:e]))
    if not ends:
        parts.append("then tries again" if in_loop else "and carries on")
    return ", ".join(parts) if parts else "does nothing"


def label_statement(src, m, s, e, w):
    """Returns (title, kind) for one top-level statement."""
    body = m[s:e]
    if w == "if":
        g = guard_throw(m, s, e)
        cond_a = m.index("(", s)
        cond = short(src[cond_a + 1 : match(m, cond_a)], 50)
        if g:
            return "Guard: if %s → throw %s" % (cond, g[1]), "guard"
        bits = []
        cs = outer_calls(src, m, match(m, cond_a) + 1, e)
        if cs:
            bits.append(" → ".join(cs[:3]))
        if re.search(r"\breturn\b", body):
            bits.append("may return early")
        if re.search(r"\belse\b", body):
            bits.append("has an else branch")
        return "If %s: %s" % (cond, "; ".join(bits) or "…"), "branch"
    if w in ("for", "while", "do"):
        cc = catch_clauses(m, s, e)
        if cc and "try" in body:
            ta, tb = try_part(m, s)
            tries = " → ".join(outer_calls(src, m, ta, tb)[:3])
            types, a, b = cc[0]
            return "Retry loop: tries %s; on %s → %s" % (tries, types, summarise_catch(src, m, a, b, True)), "loop"
        hdr_a = m.index("(", s) if "(" in body else s
        return "Loop %s" % short(src[hdr_a : match(m, hdr_a) + 1], 50), "loop"
    if w == "try":
        ta, tb = try_part(m, s)
        tries = " → ".join(outer_calls(src, m, ta, tb)[:3]) or "block"
        cc = catch_clauses(m, s, e)
        if cc:
            types, a, b = cc[0]
            return "Try %s; on %s → %s" % (tries, types, summarise_catch(src, m, a, b, False)), "try"
        return "Try %s (with finally)" % tries, "try"
    if w == "return":
        return "Returns %s" % short(compact(src[s + 6 : e].rstrip().rstrip(";")), 70), "return"
    if w == "throw":
        x = re.search(r"new\s+(\w+)", body)
        return "Throws %s" % (x.group(1) if x else "exception"), "throw"
    if w in ("this", "super") and re.match(r"\s*(this|super)\s*\(", body):
        a0 = m.index("(", s)
        args = [x.strip() for x in re.split(r",(?![^(]*\))", src[a0 + 1 : match(m, a0)])]
        filled = [x for x in args if not re.fullmatch(r"[a-z]\w*", x)]
        return ("Delegates to the %d-argument constructor" % len(args)
                + (", filling in " + ", ".join(filled) if filled else "")), "simple"
    return None, "simple"


def label_run(src, m, run):
    """Label for consecutive simple statements."""
    texts = [m[s:e] for s, e, _ in run]
    stored = [re.match(r"\s*this\s*\.\s*(\w+)\s*=", t) for t in texts]
    if all(stored):
        return "Stores " + ", ".join(x.group(1) for x in stored)
    cs = []
    for s0, e0, _ in run:
        cs += outer_calls(src, m, s0, e0)
    if cs:
        return " → ".join(cs[:4]) + (" …" if len(cs) > 4 else "")
    one = [short(compact(src[s0:e0].rstrip().rstrip(";")), 50) for s0, e0, _ in run]
    return "Sets " + "; ".join(re.sub(r"^[\w<>\[\],.? ]+?\s+(\w+\s*=)", r"\1", x) for x in one)

# ---------------------------------------------------------------- Witness data

def parse_lines(spec, path):
    """'src/...java:12-14' or 'head src/...java:12' -> (a, b) if it refers to path."""
    spec = spec.split()[-1]
    p, _, r = spec.rpartition(":")
    if not p.endswith(path) and not path.endswith(p):
        return None
    a, _, b = r.partition("-")
    try:
        return int(a), int(b or a)
    except ValueError:
        return None


def test_info(t):
    mm = re.match(r"(\S+) \(base: (\w+), head: (\w+)\)", t)
    return (mm.group(1), mm.group(2), mm.group(3)) if mm else (t, "?", "?")


def subject_matches(subject, cls, mem):
    mm = re.match(r"([\w$]+)(?:\.([\w$]+))?\((.*)\)$", subject)
    if not mm:
        return False
    owner, name, args = mm.group(1), mm.group(2), mm.group(3)
    if owner != cls:
        return False
    name = name or owner
    types = [re.sub(r"<.*>", "", a.strip()).split(".")[-1] for a in args.split(",") if a.strip()]
    return mem.kind in ("method", "ctor") and mem.name == name and mem.types == types

# ---------------------------------------------------------------- rendering

TOKEN = re.compile(r'(?P<c>/\*[\s\S]*?\*/|//[^\n]*)|(?P<s>"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')'
                   r'|(?P<a>@\w+)|(?P<n>\b\d[\d_]*[lLfFdD]?\b)|(?P<w>\b[A-Za-z_]\w*\b)|(?P<o>[\s\S])')


def highlight_lines(text):
    lines, cur = [], []
    for mm in TOKEN.finditer(text):
        kind = mm.lastgroup
        tok = mm.group(0)
        cls = {"c": "tc", "s": "ts", "a": "ta", "n": "tn"}.get(kind)
        if kind == "w":
            cls = "tk" if tok in KEYWORDS else ("tt" if tok[:1].isupper() else None)
        pieces = tok.split("\n")
        for idx, piece in enumerate(pieces):
            if idx:
                lines.append("".join(cur))
                cur = []
            if piece:
                esc = html.escape(piece)
                cur.append('<span class="%s">%s</span>' % (cls, esc) if cls else esc)
    lines.append("".join(cur))
    return lines


def chips_for(claims, unknowns=(), no_evidence=False, note=False):
    out = []
    tests = {}
    for c in claims:
        for t in c.get("supporting_tests", []):
            name, base, head = test_info(t)
            tests[name] = (base, head)
    passing = [n for n, (b, h) in tests.items() if h == "pass"]
    failing = [n for n, (b, h) in tests.items() if h != "pass"]
    if passing:
        out.append('<span class="chip ok" title="%s">✓ %d test%s</span>' % (
            html.escape("\n".join(sorted(passing))), len(passing), "" if len(passing) == 1 else "s"))
    if failing:
        out.append('<span class="chip bad" title="%s">✗ %d failing</span>' % (
            html.escape("\n".join(sorted(failing))), len(failing)))
    for c in claims:
        if c.get("risk"):
            tip = c["statement"] + ("\n" + "\n".join(c.get("limitations", [])) if c.get("limitations") else "")
            out.append('<span class="chip warn" title="%s">⚠ look here</span>' % html.escape(tip))
            if note:
                out.append('<div class="note">%s</div>' % "<br>".join(
                    html.escape(x) for x in [c["statement"]] + c.get("limitations", [])))
            break
    if unknowns:
        out.append('<span class="chip warn" title="%s">? %d unknown</span>' % (
            html.escape("\n".join(unknowns)), len(unknowns)))
    if no_evidence:
        out.append('<span class="chip none">no evidence</span>')
    return "".join(out)


def claims_list(claims):
    if not claims:
        return ""
    lv = lambda c: c["level"].split("_")[0]
    items = "".join(
        '<li><span class="lvl %s">%s</span>%s%s</li>' % (
            lv(c).lower(), lv(c), html.escape(c["statement"]),
            "".join('<div class="lim">%s</div>' % html.escape(x) for x in c.get("limitations", [])))
        for c in sorted(claims, key=lambda c: c["id"]))
    return '<details class="ev"><summary>What Witness established (%d)</summary><ul>%s</ul></details>' % (
        len(claims), items)


def build_file(rel, base_src, head_src, vbe, agent_files):
    P = parse_java(head_src)
    B = parse_java(base_src) if base_src else None
    src, m, line = P["src"], P["m"], P["line"]
    base_norm = {mb.key: mb for mb in (B["members"] if B else [])}
    claims = vbe.get("claims", [])
    unknowns = vbe.get("unknowns", []) + vbe.get("project_unknowns", [])

    # claim -> line ranges in this file
    def claim_ranges(c):
        rs = [parse_lines(s, rel) for s in c.get("slice", [])]
        return [r for r in rs if r]

    def unk_lines(a, b):
        out = []
        by_id = {c["id"]: c for c in claims}
        for u in unknowns:
            if isinstance(u, str):  # older reports list unknown claims by id
                c = by_id.get(u)
                if not c:
                    continue
                for r in claim_ranges(c):
                    if r[0] <= b and r[1] >= a:
                        out.append("%s (line %d)" % (c["statement"], r[0]))
                        break
                continue
            r = parse_lines(u.get("location", ""), rel) if u.get("location") else None
            if r and r[0] <= b and r[1] >= a:
                out.append("%s: %s (line %d)" % (u.get("reason", "unknown"), u.get("detail", ""), r[0]))
        return out

    # added lines per member
    added = set()
    for mem in P["members"]:
        bm = base_norm.get(mem.key)
        mem.status = "new" if not bm else ("changed" if bm.norm != mem.norm else "same")
        if mem.status == "new":
            added.update(range(mem.first_line, mem.last_line + 1))
        elif mem.status == "changed":
            hl = [l.strip() for l in mem.text.splitlines()]
            bl = [l.strip() for l in bm.text.splitlines()]
            for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, bl, hl).get_opcodes():
                if op in ("replace", "insert"):
                    added.update(range(mem.first_line + j1, mem.first_line + j2))
        mem.claims = [c for c in claims if subject_matches(c.get("subject", ""), P["cls"], mem)]
    removed = [k for k in base_norm if k not in {mm.key for mm in P["members"]}]

    # group consecutive fields / consts / ctors into one card
    cards = []
    for mem in P["members"]:
        g = {"field": "fields", "const": "consts", "ctor": "ctors"}.get(mem.kind)
        if g and cards and cards[-1]["group"] == g:
            cards[-1]["members"].append(mem)
        else:
            cards.append({"group": g or mem.kind, "members": [mem]})

    hl = highlight_lines(src)
    out_cards, outline, plumb = [], [], []
    for ci, card in enumerate(cards):
        mems = card["members"]
        sts = {mm.status for mm in mems}
        status = "new" if sts == {"new"} else ("same" if sts == {"same"} else "changed")
        g = card["group"]
        first, mem0 = mems[0], mems[0]
        meta = []
        if g == "consts":
            title = "Constants: " + ", ".join("%s = %s" % (mm.name, mm.value) if mm.value else mm.name for mm in mems)
        elif g == "fields":
            title = "Fields: " + ", ".join(mm.name for mm in mems)
        elif g == "ctors":
            title = "Constructor%s" % ("s (%d ways to build it)" % len(mems) if len(mems) > 1 else "")
        elif g == "type":
            kindword = re.search(r"\b(class|interface|record|enum)\s+[A-Za-z_]", strip_annotations(mem0.header_src)).group(1)
            title = "%s %s" % (kindword, mem0.name)
        else:
            mp = re.search(r'@(Get|Post|Put|Delete|Patch|Request)Mapping\s*\(\s*(?:value\s*=\s*)?"([^"]*)"', mem0.header_src)
            sig = "%s(%s)" % (mem0.name, ", ".join(mem0.params))
            title = ("%s %s  ·  %s" % (mp.group(1).upper().replace("REQUEST", "ANY"), mp.group(2), sig)) if mp else sig
            if getattr(mem0, "private", False):
                meta.append("private helper")
        for mm in mems:
            for a in mm.annotations:
                if a not in ("Override", "Value", "FunctionalInterface") and not a.endswith("Mapping") and a not in meta:
                    meta.append("@" + a)
            for key, dflt in re.findall(r'@Value\s*\(\s*"\$\{([^:}]+):?([^}]*)\}"', mm.header_src):
                meta.append("config %s (default %s)" % (key, dflt or "none"))
        card_claims = [c for mm in mems for c in mm.claims]
        a, b = mems[0].first_line, mems[-1].last_line
        card_unk = unk_lines(a, b)
        plumbing = g in ("fields", "consts", "type")
        no_ev = status != "same" and not card_claims and not plumbing
        chips = chips_for(card_claims, card_unk, no_ev)

        # code rows with sub-block labels
        labels = {}  # line -> (title, chips)
        for mm in mems:
            if len(mems) > 1 and mm.kind == "ctor":
                ann = [x for x in mm.annotations if x not in ("Value",)]
                labels.setdefault(mm.first_line, ("new %s(%s)%s" % (P["cls"], ", ".join(mm.params),
                                                  "".join("  ·  @" + x + (" (Spring uses this one)" if x == "Autowired" else "") for x in ann)), "sig",
                                                  chips_for(mm.claims) if mm.claims else ""))
            if not mm.body:
                continue
            run = []

            def flush():
                if run:
                    t = label_run(src, m, run)
                    s0, e0 = run[0][0], run[-1][1]
                    labels.setdefault(line(s0), (t, "simple", sub_chips(mm, line(s0), line(e0 - 1))))
                    run.clear()

            def sub_chips(mm, la, lb):
                cs = [c for c in mm.claims if any(r[0] <= lb and r[1] >= la for r in claim_ranges(c))]
                return chips_for([c for c in cs if c.get("risk")] or [], unk_lines(la, lb), note=True) if cs or unk_lines(la, lb) else ""

            for s, e, w in mm.stmts:
                t, kind = label_statement(src, m, s, e, w)
                if t is None:
                    run.append((s, e, w))
                    continue
                flush()
                labels.setdefault(line(s), (t, kind, sub_chips(mm, line(s), line(e - 1))))
            flush()

        rows = []
        for ln in range(a, b + 1):
            if ln in labels:
                t, kind, ch = labels[ln]
                ind = len(src.splitlines()[ln - 1]) - len(src.splitlines()[ln - 1].lstrip())
                rows.append('<div class="lbl k-%s" style="--ind:%dch"><span>%s</span>%s</div>' % (
                    kind, ind, html.escape(t), ch))
            cls = "row add" if ln in added else "row"
            rows.append('<div class="%s"><span class="ln">%d</span><code>%s</code></div>' % (cls, ln, hl[ln - 1] or " "))
        cid = "%s-%d" % (re.sub(r"\W", "-", rel), ci)
        pill = {"new": "NEW", "changed": "CHANGED", "same": "unchanged"}[status]
        open_attr = "" if (status == "same" or plumbing) else " open"
        out_cards.append(
            '<details class="card s-%s" id="%s"%s><summary><span class="pill">%s</span><span class="ttl">%s</span>'
            '<span class="chips">%s</span></summary>%s<div class="code">%s</div>%s</details>' % (
                status, cid, open_attr, pill, html.escape(title), chips,
                '<div class="meta">%s</div>' % " · ".join(html.escape(x) for x in meta) if meta else "",
                "".join(rows), claims_list(card_claims)))
        if plumbing:
            plumb.append((status, g, len(mems), cid))
        else:
            subs = "".join('<div class="sub k-%s">%s%s</div>' % (k, html.escape(t), ch)
                           for ln_, (t, k, ch) in sorted(labels.items()) if k != "sig")
            outline.append('<a class="ol s-%s" href="#%s"><span class="dot"></span><span class="olt">%s</span>%s</a>%s' % (
                status, cid, html.escape(title), chips, '<div class="subs">%s</div>' % subs if subs and status != "same" else ""))

    if plumb:
        word = {"fields": "field", "consts": "constant", "type": "nested type"}
        bits = []
        for st, g, n, cid in plumb:
            bits.append('<a href="#%s" class="pl s-%s">%d %s%s</a>' % (cid, st, n, word[g], "" if n == 1 else "s"))
        outline.append('<div class="plumb">Setup: %s</div>' % ", ".join(bits))
    af = next((f for f in agent_files if rel.endswith(f["file"]) or f["file"].endswith(rel)), None)
    agent = ""
    if af:
        ok = af["status"] == "verified"
        agent = '<span class="chip %s">%s</span>' % (
            "ok" if ok else "bad", "Agent ran passing tests after its last edit" if ok else "Not tested after the agent's last edit")
    rem = ('<div class="removed">Removed: %s</div>' % ", ".join(html.escape(k.split(":", 1)[1]) for k in removed)) if removed else ""
    nchanged = sum(1 for c in out_cards if 's-same"' not in c[:40])
    return dict(rel=rel, cls=P["cls"], decl=" ".join(P["cls_decl"]), agent=agent, cards=out_cards,
                outline=outline, removed=rem, new_file=B is None)


CSS = """
:root{--bg:#fbfbfa;--panel:#fff;--ink:#1d1d1b;--mute:#6b6b66;--line:#e6e5e0;--code:#f6f6f3;--add:#e9f6ec;--addbar:#3aa45b;
--new:#1f8a4c;--chg:#b26a00;--same:#9a9a94;--warn:#b54708;--warnbg:#fff4e5;--ok:#1f7a45;--okbg:#e8f5ec;--bad:#b42318;--badbg:#fdecea;
--lbl:#eef2fb;--lblink:#29457a;--tk:#8f3fb0;--ts:#b4561b;--tc:#8a8a84;--ta:#9a6a00;--tn:#1660a8;--tt:#2a6f7a}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#161615;--panel:#1e1e1c;--ink:#ecebe6;--mute:#9b9a94;--line:#33332f;
--code:#1a1a18;--add:#173322;--addbar:#4cc073;--new:#5fd08d;--chg:#f0a43a;--same:#77776f;--warn:#f5a25d;--warnbg:#3a2614;--ok:#6fd49a;
--okbg:#163323;--bad:#ff8a80;--badbg:#3b1a17;--lbl:#1f2738;--lblink:#a9c1f0;--tk:#d29cf0;--ts:#f0a875;--tc:#7d7d76;--ta:#e0b85a;--tn:#79b8ff;--tt:#7fd1dc}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{padding:18px 24px;border-bottom:1px solid var(--line);background:var(--panel)}
header h1{font-size:17px;margin:0 0 4px}header p{margin:0;color:var(--mute);font-size:13px}
.wrap{display:grid;grid-template-columns:300px 1fr;gap:0;min-height:calc(100vh - 70px)}
nav{border-right:1px solid var(--line);padding:16px;position:sticky;top:0;align-self:start;max-height:100vh;overflow:auto}
nav h3{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--mute);margin:14px 0 6px}
nav a.f{display:block;color:var(--ink);text-decoration:none;font-weight:600;padding:3px 0;font-size:13px}
main{padding:20px 24px;min-width:0}
section.file{margin-bottom:40px}
.fh{display:flex;flex-wrap:wrap;align-items:baseline;gap:10px;margin-bottom:4px}.fh h2{font-size:18px;margin:0}
.path{color:var(--mute);font:12px ui-monospace,Menlo,monospace}.decl{font:12px ui-monospace,Menlo,monospace;color:var(--mute);margin-bottom:10px}
.glance{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin:10px 0 16px}
.glance h4{margin:0 0 6px;font-size:12px;color:var(--mute);text-transform:uppercase;letter-spacing:.06em}
a.ol{display:flex;align-items:center;gap:8px;padding:4px 2px;color:var(--ink);text-decoration:none;border-radius:6px}
a.ol:hover{background:var(--code)}.olt{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--same);flex:none}.s-new .dot{background:var(--new)}.s-changed .dot{background:var(--chg)}
a.ol.s-same{color:var(--mute)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;margin:10px 0;overflow:hidden}
.card>summary{list-style:none;display:flex;align-items:center;gap:10px;padding:10px 12px;cursor:pointer}
.card>summary::-webkit-details-marker{display:none}
.card.s-new{border-left:4px solid var(--new)}.card.s-changed{border-left:4px solid var(--chg)}.card.s-same{border-left:4px solid var(--line)}
.pill{font-size:10px;font-weight:700;letter-spacing:.06em;padding:2px 6px;border-radius:4px;color:#fff;background:var(--same);flex:none}
.s-new .pill{background:var(--new)}.s-changed .pill{background:var(--chg)}.s-same .pill{background:transparent;color:var(--mute);border:1px solid var(--line)}
.ttl{font-weight:600;flex:1;min-width:0}.s-same .ttl{font-weight:500;color:var(--mute)}
.chips{display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end}
.chip{font-size:11px;padding:1px 7px;border-radius:999px;white-space:nowrap;cursor:default}
.chip.ok{background:var(--okbg);color:var(--ok)}.chip.bad{background:var(--badbg);color:var(--bad)}.chip.warn{background:var(--warnbg);color:var(--warn);font-weight:600}
.chip.none{border:1px dashed var(--mute);color:var(--mute)}
.meta{padding:0 12px 8px 12px;color:var(--mute);font-size:12px}
.code{background:var(--code);border-top:1px solid var(--line);font:12.5px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace;overflow-x:auto;padding:4px 0}
.row{display:flex;white-space:pre;border-left:3px solid transparent}.row.add{background:var(--add);border-left-color:var(--addbar)}
.ln{width:3.2em;text-align:right;padding-right:12px;color:var(--mute);opacity:.6;flex:none;user-select:none}
.row code{font:inherit}
.lbl{display:flex;align-items:center;gap:8px;margin:6px 8px 2px calc(3.2em + 12px + var(--ind));padding:3px 8px;border-radius:6px;
background:var(--lbl);color:var(--lblink);font:600 12px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;width:max-content;
max-width:calc(100% - 3.2em - 28px - var(--ind));flex-wrap:wrap}
.note{flex-basis:100%;font-weight:400;color:var(--warn);font-size:12px;border-top:1px solid currentColor;padding-top:3px;opacity:.95}
.lbl span:first-child{white-space:normal}
.lbl.k-guard{background:var(--warnbg);color:var(--warn)}.lbl.k-sig{background:transparent;color:var(--ink);padding-left:0;font-size:12.5px}
.tk{color:var(--tk)}.ts{color:var(--ts)}.tc{color:var(--tc);font-style:italic}.ta{color:var(--ta)}.tn{color:var(--tn)}.tt{color:var(--tt)}
details.ev{border-top:1px solid var(--line);padding:6px 12px;font-size:12.5px}details.ev summary{cursor:pointer;color:var(--mute)}
details.ev ul{margin:6px 0;padding-left:0;list-style:none}details.ev li{padding:3px 0}
.lvl{display:inline-block;font:700 10px ui-monospace,Menlo,monospace;padding:1px 4px;border-radius:3px;margin-right:6px;background:var(--code);color:var(--mute)}
.lvl.l3{background:var(--okbg);color:var(--ok)}.lvl.l2{background:var(--lbl);color:var(--lblink)}
.lim{color:var(--warn);font-size:12px;margin-left:34px}
.removed{color:var(--bad);font-size:13px;margin:8px 0}
.subs{margin:0 0 6px 18px;border-left:2px solid var(--line);padding-left:10px}
.sub{font-size:12.5px;color:var(--mute);padding:1px 0;display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.sub.k-guard{color:var(--warn)}.sub.k-loop,.sub.k-try{color:var(--lblink)}
.plumb{font-size:12.5px;color:var(--mute);margin-top:6px;padding-top:6px;border-top:1px solid var(--line)}
.plumb a{color:var(--mute)}.plumb a.s-new{color:var(--new)}.plumb a.s-changed{color:var(--chg)}
.legend{font-size:12px;color:var(--mute);line-height:1.8}
@media (max-width:820px){.wrap{grid-template-columns:1fr}nav{position:static;max-height:none;border-right:0;border-bottom:1px solid var(--line)}
main{padding:16px}.card>summary{flex-wrap:wrap}.chips{justify-content:flex-start}}
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--head", required=True)
    ap.add_argument("--vbe", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="Witness · block view")
    a = ap.parse_args()
    vbe = json.load(open(a.vbe))
    agent_files = (vbe.get("agent_context") or {}).get("files", [])
    root = "src/main/java"
    files = []
    for d, _, fs in os.walk(os.path.join(a.head, root)):
        for f in sorted(fs):
            if not f.endswith(".java"):
                continue
            rel = os.path.relpath(os.path.join(d, f), a.head)
            head = open(os.path.join(a.head, rel)).read()
            bp = os.path.join(a.base, rel)
            base = open(bp).read() if os.path.exists(bp) else None
            if base == head:
                continue
            files.append(build_file(rel, base, head, vbe, agent_files))
    files.sort(key=lambda f: f["rel"])
    nav = "".join('<a class="f" href="#%s">%s</a>' % (re.sub(r"\W", "-", f["rel"]), f["cls"] + ".java") for f in files)
    secs = []
    for f in files:
        secs.append(
            '<section class="file" id="%s"><div class="fh"><h2>%s.java</h2>%s%s</div><div class="path">%s</div>'
            '<div class="decl">%s</div><div class="glance"><h4>At a glance</h4>%s</div>%s%s</section>' % (
                re.sub(r"\W", "-", f["rel"]), f["cls"], ' <span class="chip ok">new file</span>' if f["new_file"] else "",
                f["agent"], html.escape(f["rel"]), html.escape(f["decl"]), "".join(f["outline"]), f["removed"],
                "".join(f["cards"])))
    claims = vbe.get("claims", [])
    flagged = sum(1 for c in claims if c.get("risk"))
    unk = len(vbe.get("unknowns", [])) + len(vbe.get("project_unknowns", []))
    page = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Witness block view</title><style>%s</style></head><body>
<header><h1>%s</h1><p>%d files changed · %d claims · %d flagged · %d unknown · labels come from code structure and Witness evidence, not from a language model</p></header>
<div class="wrap"><nav><h3>Files</h3>%s<h3>Legend</h3><div class="legend"><span class="pill" style="background:var(--new)">NEW</span> new code<br>
<span class="pill" style="background:var(--chg)">CHANGED</span> edited code, green lines are the edits<br>
<span class="chip ok">✓ tests</span> passing tests exercise it (hover for names)<br><span class="chip warn">⚠ look here</span> Witness wants a human to check<br>
<span class="chip none">no evidence</span> changed but nothing backs it</div></nav><main>%s</main></div></body></html>""" % (
        CSS, html.escape(a.title), len(files), len(claims), flagged, unk, nav, "".join(secs))
    open(a.out, "w").write(page)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
