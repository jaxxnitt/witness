"""The lock: behaviours a person approved can't be changed by anyone else, and some are sealed away from the agent.

    witness-review approve     go through new or changed behaviours and approve them (needs a real terminal)
    witness-review check       the gate: the lock is intact, and every approved behaviour holds, sealed ones included

When you approve a behaviour, Witness:

- records a fingerprint of each of its tests in behaviours.lock (commit this file). The lock is signed with a key
  kept outside the repository, so a hand edit to it shows up.
- moves a random ~30% of the newly approved tests out of the repository, into ~/.witness/sealed/<repo>/. Their
  claims stay in the map, so the agent knows what the code must do, but not the exact cases it will be judged
  on. It can't write code that only fits the examples it sees. `check` and `verify` put them back in a temporary
  copy of the project to run them.

Any later change to an approved test (an edited assert, a removed case, a deleted test) is reported by `check`
and by the pre-commit review, until a person approves it again.

Locally this stops honest mistakes and most cheating, not a determined agent with shell access: it could read
the sealed folder. `approve` adds a deny rule for it to the project's Claude Code settings. The real guarantee
comes from keeping the sealed store where the agent never runs (in CI).
"""
import argparse
import difflib
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import shutil
import sys
import tempfile
import time

from . import behaviour as B
from . import blocks
from . import langs as L

LOCK_NAME = "behaviours.lock"
SCHEMA = "witness-lock/1"
SEAL_SHARE = 0.3
SEALED_PREFIX = "test_witness_sealed_"


# ---------------------------------------------------------------- fingerprints and files

def fingerprint(feature, claim, text):
    norm = "\n".join(l.rstrip() for l in (text or "").splitlines() if l.strip())
    return hashlib.sha256(json.dumps([list(feature), claim, norm]).encode()).hexdigest()[:20]


def lock_path(root):
    return os.path.join(root, LOCK_NAME)


def store_dir(root, lock):
    base = os.environ.get("WITNESS_SEALED_DIR") or os.path.join(os.path.expanduser("~"), ".witness", "sealed")
    return os.path.join(base, lock["repo"])


def _canonical(lock):
    return json.dumps({k: v for k, v in lock.items() if k != "signature"}, sort_keys=True).encode()


def sign(lock, key):
    return hmac.new(key, _canonical(lock), hashlib.sha256).hexdigest()


def load_lock(root, text=None):
    try:
        if text is None:
            with open(lock_path(root)) as fh:
                text = fh.read()
        lock = json.loads(text)
        return lock if lock.get("schema") == SCHEMA else None
    except (OSError, ValueError):
        return None


def load_store(root, lock):
    d = store_dir(root, lock)
    store = {"tests": [], "approved": {}}
    try:
        with open(os.path.join(d, "store.json")) as fh:
            store.update(json.load(fh))
    except (OSError, ValueError):
        store["missing"] = True
    try:
        with open(os.path.join(d, "key"), "rb") as fh:
            store["key"] = fh.read()
    except OSError:
        store["key"] = None
    return store


def signature_ok(lock, key):
    """True / False, or None when the key isn't on this machine (so the signature can't be checked)."""
    if key is None:
        return None
    return hmac.compare_digest(lock.get("signature", ""), sign(lock, key))


def current_tests(root, files=None):
    """{(path, name): {...}} for every tagged test in the repository (or in the given {path: source})."""
    out = {}
    paths = sorted(files) if files is not None else sorted(B.list_files(root))
    for p in paths:
        if os.path.basename(p).startswith(SEALED_PREFIX) or not (L.is_test_path(p) and L.language_of(p)):
            continue
        src = files[p] if files is not None else B.read(os.path.join(root, p))
        if src is None or L.parser_for(L.language_of(p)) is None:
            continue
        tests, tagged, _ = B.scan_file(p, src)
        funcs = {(f.start, f.qual): f for f in tests}
        lines = src.splitlines()
        for t in tagged:
            f = funcs[(t["test"]["line"], t["test"]["name"])]
            tag_lines = [n for n, _ in B.tags_above(lines, f.start)]
            key = (p, f.qual)
            e = out.setdefault(key, {"path": p, "name": f.qual, "line": f.start, "end": f.end,
                                     "first": min(tag_lines + [f.start]), "text": f.text, "behaviours": [],
                                     "generated": t["test"]["generated"], "cases": t["test"]["cases"],
                                     "skipped": t["test"]["skipped"], "lang": L.language_of(p)})
            e["behaviours"].append((t["feature"], t["claim"]))
    for e in out.values():
        e["fingerprint"] = fingerprint(*_spec(e), e["text"])
    return out


def _spec(e):
    """One (feature, claim) to fingerprint a test by: all its tags, joined, so changing any tag changes it."""
    feats = sorted((" > ".join(f), c) for f, c in e["behaviours"])
    return [x[0] for x in feats], " | ".join(x[1] for x in feats)


# ---------------------------------------------------------------- status

def status(root, files=None):
    """Compare the repository with the lock: what's approved and intact, changed, removed, or still proposed."""
    lock = load_lock(root)
    cur = current_tests(root, files)
    st = {"lock": lock, "current": cur, "problems": [], "proposed": [], "approved": [], "sealed": [],
          "signature": None, "store": None}
    if lock is None:
        st["proposed"] = sorted(cur.values(), key=lambda e: (e["path"], e["line"]))
        return st
    store = load_store(root, lock)
    st["store"] = store
    st["signature"] = signature_ok(lock, store["key"])
    if st["signature"] is False:
        st["problems"].append({"kind": "lock-edited", "path": LOCK_NAME, "line": 1, "name": None, "claim": None,
                               "text": "behaviours.lock was changed outside `witness-review approve`: its signature "
                                       "doesn't match. Approved behaviour can only be changed by approving it."})
    locked = set()
    sealed_by_id = {s["id"]: s for s in store["tests"]}
    for b in lock["behaviours"]:
        for t in b["tests"]:
            key = (t["path"], t["name"])
            locked.add(key)
            e = cur.get(key)
            if e is None:
                st["problems"].append({"kind": "removed", "path": t["path"], "line": 1, "name": t["name"],
                                       "claim": b["claim"], "feature": b["feature"],
                                       "text": "An approved test was removed: `%s` (%s)" % (t["name"], b["claim"])})
            elif e["fingerprint"] != t["fingerprint"]:
                old = store["approved"].get("%s::%s" % key)
                st["problems"].append({"kind": "changed", "path": t["path"], "line": e["line"], "name": t["name"],
                                       "claim": b["claim"], "feature": b["feature"],
                                       "text": "An approved test was changed: `%s` (%s)" % (t["name"], b["claim"]),
                                       "diff": _diff(old, e["text"]) if old else None})
            else:
                st["approved"].append(dict(e, feature=b["feature"], claim=b["claim"]))
        for s in b.get("sealed", []):
            full = sealed_by_id.get(s["id"])
            entry = {"id": s["id"], "feature": b["feature"], "claim": b["claim"]}
            if full is None:
                entry["missing"] = True
                if not store.get("missing"):
                    st["problems"].append({"kind": "sealed-missing", "path": LOCK_NAME, "line": 1, "name": None,
                                           "claim": b["claim"], "feature": b["feature"],
                                           "text": "A sealed test is missing from the sealed store (%s)" % b["claim"]})
            elif full["fingerprint"] != s["fingerprint"]:
                st["problems"].append({"kind": "sealed-changed", "path": LOCK_NAME, "line": 1, "name": None,
                                       "claim": b["claim"], "feature": b["feature"],
                                       "text": "A sealed test was changed in the sealed store (%s)" % b["claim"]})
            else:
                entry.update(full)
            st["sealed"].append(entry)
    st["proposed"] = sorted((e for k, e in cur.items() if k not in locked), key=lambda e: (e["path"], e["line"]))
    return st


def _diff(old, new):
    return "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(), "approved", "now", lineterm="", n=1))


# ---------------------------------------------------------------- approving and sealing

def _group(entries):
    groups = {}
    for e in entries:
        for f, c in e["behaviours"]:
            groups.setdefault((tuple(f), c), []).append(e)
    return groups


def approve(root, decide, seal_share=SEAL_SHARE, rng=None, log=print):
    """Ask decide(kind, feature, claim, entries, problems) -> 'y'|'n'|'q' for each proposed or changed behaviour.
    Writes the lock and the sealed store; returns a summary."""
    rng = rng or random.SystemRandom()
    st = status(root)
    lock = st["lock"] or {"schema": SCHEMA, "repo": secrets.token_hex(8), "behaviours": [],
                          "note": "Approved behaviours, written by `witness-review approve`. Don't edit by hand: "
                                  "it is signed, and `witness-review check` reports any change."}
    d = store_dir(root, lock)
    os.makedirs(d, exist_ok=True)
    store = load_store(root, lock)
    if store["key"] is None:
        store["key"] = secrets.token_bytes(32)
        with open(os.path.join(d, "key"), "wb") as fh:
            fh.write(store["key"])
        os.chmod(os.path.join(d, "key"), 0o600)
    if st["signature"] is False:
        log("! behaviours.lock was edited by hand since it was last approved. Approving re-signs it.")

    by_claim = {(tuple(b["feature"]), b["claim"]): b for b in lock["behaviours"]}
    problems = {}
    for p in st["problems"]:
        if p.get("claim"):
            problems.setdefault((tuple(p["feature"]), p["claim"]), []).append(p)
    queue = [("changed", k, [st["current"][(p["path"], p["name"])] for p in ps if p["kind"] == "changed"], ps)
             for k, ps in problems.items()]
    queue += [("proposed", k, es, []) for k, es in _group(st["proposed"]).items() if k not in problems]
    approved_new, accepted, skipped = [], 0, 0
    for kind, (feature, claim), entries, ps in queue:
        ans = decide(kind, list(feature), claim, entries, ps)
        if ans == "q":
            break
        if ans != "y":
            skipped += 1
            continue
        accepted += 1
        b = by_claim.get((feature, claim))
        if b is None:
            b = by_claim[(feature, claim)] = {"feature": list(feature), "claim": claim, "tests": [], "sealed": []}
            lock["behaviours"].append(b)
        b["approved"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        gone = {(p["path"], p["name"]) for p in ps if p["kind"] == "removed"}
        b["tests"] = [t for t in b["tests"] if (t["path"], t["name"]) not in gone]
        b["sealed"] = [s for s in b.get("sealed", []) if not any(p["kind"].startswith("sealed") for p in ps)]
        for e in entries:
            t = {"path": e["path"], "name": e["name"], "fingerprint": e["fingerprint"]}
            b["tests"] = [x for x in b["tests"] if (x["path"], x["name"]) != (e["path"], e["name"])] + [t]
            store["approved"]["%s::%s" % (e["path"], e["name"])] = e["text"]
            if kind == "proposed":
                approved_new.append(e)

    # seal a random share of the newly approved tests (pytest only for now: that's what check/verify can run)
    candidates = [e for e in {(e["path"], e["name"]): e for e in approved_new}.values()
                  if e["lang"] == "python" and not e["skipped"]]
    n = round(len(candidates) * seal_share) if seal_share else 0
    if seal_share and n == 0 and len(candidates) >= 3:
        n = 1
    sealed = rng.sample(candidates, n) if n else []
    for e in sealed:
        sid = secrets.token_hex(6)
        module = B.read(os.path.join(root, e["path"]))
        store["tests"].append({"id": sid, "path": e["path"], "name": e["name"], "fingerprint": e["fingerprint"],
                               "behaviours": e["behaviours"], "source": e["text"], "module": module,
                               "generated": e["generated"], "cases": e["cases"],
                               "sealed": time.strftime("%Y-%m-%dT%H:%M:%S")})
        for f, c in e["behaviours"]:
            b = by_claim[(tuple(f), c)]
            b["tests"] = [t for t in b["tests"] if (t["path"], t["name"]) != (e["path"], e["name"])]
            b.setdefault("sealed", []).append({"id": sid, "fingerprint": e["fingerprint"]})
        store["approved"].pop("%s::%s" % (e["path"], e["name"]), None)
    _remove_tests(root, sealed)

    lock["behaviours"].sort(key=lambda b: ([x.lower() for x in b["feature"]], b["claim"].lower()))
    lock["signature"] = sign(lock, store["key"])
    with open(lock_path(root), "w") as fh:
        json.dump(lock, fh, indent=1, sort_keys=True)
        fh.write("\n")
    with open(os.path.join(d, "store.json"), "w") as fh:
        json.dump({k: v for k, v in store.items() if k in ("tests", "approved")}, fh, indent=1)
    return {"accepted": accepted, "skipped": skipped, "sealed": sealed, "store": d}


def _remove_tests(root, entries):
    """Cut sealed tests (with their tags) out of the repository's test files."""
    by_file = {}
    for e in entries:
        by_file.setdefault(e["path"], []).append(e)
    for path, es in by_file.items():
        full = os.path.join(root, path)
        lines = B.read(full).splitlines(True)
        for e in sorted(es, key=lambda e: -e["first"]):
            a, z = e["first"] - 1, e["end"]
            while z < len(lines) and not lines[z].strip():  # and the blank lines after it
                z += 1
            if z >= len(lines):  # last in the file: drop the blank lines before it instead
                while a > 0 and not lines[a - 1].strip():
                    a -= 1
            del lines[a:z]
        with open(full, "w") as fh:
            fh.write("".join(lines))


def sealed_modules(st):
    """{path in the project: source} for each sealed test: its original file, with only that test kept."""
    out = {}
    for s in st["sealed"]:
        if "module" not in s:
            continue
        src = s["module"]
        mod = blocks.parse(s["path"], src)
        lines = src.splitlines(True)
        drop = []
        for f in mod.functions:
            if B.is_test(f, src.splitlines(), mod.lang) and f.qual != s["name"]:
                tag_lines = [n for n, _ in B.tags_above(src.splitlines(), f.start)]
                drop.append((min(tag_lines + [f.start]) - 1, f.end))
        for a, z in sorted(drop, reverse=True):
            del lines[a:z]
        path = os.path.join(os.path.dirname(s["path"]), SEALED_PREFIX + s["id"] + ".py").replace(os.sep, "/")
        out[path] = "".join(lines)
    return out


def write_sealed(ws, st):
    for p, src in sealed_modules(st).items():
        with open(os.path.join(ws, p), "w") as fh:
            fh.write(src)


def deny_sealed_store(root):
    """Add Claude Code deny rules so an agent in this project isn't allowed to read the sealed store or the key."""
    path = os.path.join(root, ".claude", "settings.json")
    try:
        with open(path) as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        cfg = {}
    deny = cfg.setdefault("permissions", {}).setdefault("deny", [])
    rules = ["Read(~/.witness/**)", "Edit(~/.witness/**)", "Bash(*.witness/sealed*)"]
    added = [r for r in rules if r not in deny]
    if added:
        deny += added
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump(cfg, fh, indent=2)
            fh.write("\n")
    return added


# ---------------------------------------------------------------- the gate

def check(root, python=None, run=True):
    from . import verify as V
    st = status(root)
    res = {"status": st, "ran": False, "failed": [], "passed": []}
    if not run or st["lock"] is None:
        return res
    python = python or V.find_python(root)
    tmp = tempfile.mkdtemp(prefix="witness-check-")
    try:
        ws = os.path.join(tmp, "ws")
        V.copy_project(root, ws)
        write_sealed(ws, st)
        probe = os.path.join(tmp, "probe")
        os.makedirs(probe)
        shutil.copy(os.path.join(os.path.dirname(__file__), "witness_probe.py"), probe)
        r = V.run_pytest(python, ws, probe)
        if r.get("timeout") or (r.get("exit") not in (0, 1) and not r.get("passed")):
            raise SystemExit("Couldn't run the tests with %s.\n%s" % (python, r.get("stdout", "")))
        res.update(ran=True, failed=r["failed"], passed=r["passed"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return res


def behaviour_results(res):
    """[(feature, claim, sealed_count, ok)] for every approved behaviour, from a check() result."""
    st = res["status"]
    failed = {n.split("[", 1)[0] for n in res["failed"]}
    rows = {}
    for b in st["lock"]["behaviours"]:
        rows[(tuple(b["feature"]), b["claim"])] = {"feature": b["feature"], "claim": b["claim"], "sealed": 0,
                                                   "ok": True, "failing": [], "live": 0}
    for e in st["approved"]:
        for f, c in e["behaviours"]:
            r = rows.get((tuple(f), c))
            if r and not e["skipped"]:
                r["live"] += 1
            if r and "%s::%s" % (e["path"], e["name"].replace(".", "::")) in failed:
                r["ok"] = False
                r["failing"].append(e["name"])
    for s in st["sealed"]:
        r = rows.get((tuple(s["feature"]), s["claim"]))
        if not r:
            continue
        r["sealed"] += 1
        r["live"] += 1
        p = os.path.join(os.path.dirname(s.get("path", "")), SEALED_PREFIX + s["id"] + ".py").replace(os.sep, "/")
        if s.get("missing") or any(n.startswith(p + "::") for n in failed):
            r["ok"] = False
            r["failing"].append("a sealed test" if not s.get("missing") else "a sealed test (not available here)")
    for p in st["problems"]:
        r = rows.get((tuple(p.get("feature") or ()), p.get("claim")))
        if r:
            r["ok"] = False
    for r in rows.values():
        r["unchecked"] = r["ok"] and not r["live"]
    return sorted(rows.values(), key=lambda r: ([x.lower() for x in r["feature"]], r["claim"].lower()))


def render_check(res):
    st = res["status"]
    out = []
    if st["lock"] is None:
        return ("No behaviours approved yet. Run `witness-review approve` in a terminal to approve the %s tagged "
                "now.\n" % B._n(len(st["proposed"]), "test"))
    rows = behaviour_results(res)
    bad = [r for r in rows if not r["ok"]]
    nsealed = sum(r["sealed"] for r in rows)
    for p in st["problems"]:
        out.append("✗ %s%s" % (p["text"], "  (%s:%d)" % (p["path"], p["line"]) if p["name"] else ""))
        if p.get("diff"):
            out += ["    " + l for l in p["diff"].splitlines()[2:]]
    if st["signature"] is None:
        out.append("· The lock's signing key isn't on this machine, so a hand edit to behaviours.lock can't be detected here.")
    if res["ran"]:
        for r in rows:
            out.append("%s %s › %s%s%s" % ("–" if r["unchecked"] else "✓" if r["ok"] else "✗", " › ".join(r["feature"]), r["claim"],
                                          "  (sealed)" if r["sealed"] else "",
                                          "  (skipped: nothing checks it)" if r["unchecked"] else
                                          "" if r["ok"] or not r["failing"] else "  fails: " + ", ".join(r["failing"])))
    other = [n for n in res["failed"] if not n.startswith("collect::")]
    out.append("")
    if not bad and not st["problems"] and res["ran"]:
        unchecked = sum(r["unchecked"] for r in rows)
        out.append("All %s hold, including %s the agent never saw.%s" % (
            B._n(len(rows) - unchecked, "checked approved behaviour"), B._n(nsealed, "sealed test"),
            " %s approved but skipped, so nothing checks %s." % (
                B._n(unchecked, "behaviour is", "behaviours are"), "it" if unchecked == 1 else "them") if unchecked else ""))
    elif res["ran"]:
        out.append("%d of %s fail%s." % (len(bad), B._n(len(rows), "approved behaviour"), "s" if len(bad) == 1 else ""))
    if st["proposed"]:
        out.append("%s not approved yet (proposed): run `witness-review approve` to review %s." % (
            B._n(len(st["proposed"]), "tagged test is", "tagged tests are"), "it" if len(st["proposed"]) == 1 else "them"))
    if res["ran"] and other and not bad:
        out.append("%s failing outside approved behaviour." % B._n(len(other), "test is", "tests are"))
    return "\n".join(out) + "\n"


def passed(res):
    return not res["status"]["problems"] and all(r["ok"] for r in behaviour_results(res)) if res["status"]["lock"] else True


# ---------------------------------------------------------------- inside the review (pre-commit hook, CI, IDE)

def review_findings(root, changes, findings):
    """Report changes to approved tests, and hand edits to the lock, as findings of the normal review."""
    from . import detectors
    lock_change = next((fc for fc in changes if fc.path == LOCK_NAME), None)
    lock = load_lock(root, lock_change.head if lock_change and lock_change.head is not None else None)
    if lock is None:
        if lock_change and lock_change.status == "D":
            findings.append(detectors.finding("locked-behaviour", "critical", LOCK_NAME, 1,
                                              "behaviours.lock was deleted: every approved behaviour is unlocked."))
        return
    store = load_store(root, lock)
    if lock_change and signature_ok(lock, store["key"]) is False:
        findings.append(detectors.finding("locked-behaviour", "critical", LOCK_NAME, 1,
                                          "behaviours.lock was edited by hand: only `witness-review approve` may "
                                          "change approved behaviour."))
    changed = {fc.path: fc for fc in changes if L.is_test_path(fc.path)}
    if not changed:
        return
    files = {p: fc.head for p, fc in changed.items() if fc.head is not None}
    cur = current_tests(root, files)
    for b in lock["behaviours"]:
        for t in b["tests"]:
            if t["path"] not in changed:
                continue
            e = cur.get((t["path"], t["name"]))
            if e is None:
                findings.append(detectors.finding(
                    "locked-behaviour", "critical", t["path"], 1,
                    "An approved test was removed: `%s` (behaviour: %s). Only a person can change approved "
                    "behaviour, with `witness-review approve`." % (t["name"], b["claim"])))
            elif e["fingerprint"] != t["fingerprint"]:
                findings.append(detectors.finding(
                    "locked-behaviour", "critical", t["path"], e["line"],
                    "An approved test was changed: `%s` (behaviour: %s). Only a person can change approved "
                    "behaviour, with `witness-review approve`." % (t["name"], b["claim"]), end=e["end"]))


# ---------------------------------------------------------------- command line

def _ask_terminal(kind, feature, claim, entries, problems):
    print()
    print("%s  %s › %s" % ("CHANGED " if kind == "changed" else "PROPOSED", " › ".join(feature), claim))
    for e in entries:
        print("   %s:%d  %s%s" % (e["path"], e["line"], e["name"], "  (skipped)" if e["skipped"] else ""))
    for p in problems:
        if p["kind"] == "removed":
            print("   removed: %s" % p["name"])
        elif p.get("diff"):
            print("\n".join("   " + l for l in p["diff"].splitlines()[2:]))
    while True:
        ans = input("   Approve? [y]es / [n]o / [q]uit: ").strip().lower()[:1]
        if ans in ("y", "n", "q"):
            return ans


def main_approve(argv=None):
    ap = argparse.ArgumentParser(prog="witness-review approve",
                                 description="Approve new or changed behaviours, lock them, and seal some away.")
    ap.add_argument("--repo")
    ap.add_argument("--seal", type=float, default=SEAL_SHARE, metavar="SHARE",
                    help="share of newly approved tests to seal away from the agent (default 0.3; 0 seals none)")
    ap.add_argument("--no-deny-rule", action="store_true",
                    help="don't add the Claude Code deny rule for the sealed store to .claude/settings.json")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.repo or B.repo_root(os.getcwd()))
    if not sys.stdin.isatty():
        raise SystemExit("`witness-review approve` needs a person at a terminal: approval is the one step an agent "
                         "can't do for you. Run it yourself in a terminal.")
    r = approve(root, _ask_terminal, seal_share=a.seal)
    print()
    print("Approved %s%s." % (B._n(r["accepted"], "behaviour"),
                              ", left %d for later" % r["skipped"] if r["skipped"] else ""))
    if r["sealed"]:
        print("Sealed %s away from the agent (moved to %s):" % (B._n(len(r["sealed"]), "test"), r["store"]))
        for e in r["sealed"]:
            print("   %s › %s" % (" › ".join(e["behaviours"][0][0]), e["behaviours"][0][1]))
        print("Their claims stay in the map; the tests run only in `witness-review check` and `verify`.")
    if not a.no_deny_rule and r["accepted"]:
        added = deny_sealed_store(root)
        if added:
            print("Added to .claude/settings.json so Claude Code may not read the sealed store: %s" % ", ".join(added))
    print("Commit %s." % LOCK_NAME)


def main_check(argv=None):
    ap = argparse.ArgumentParser(prog="witness-review check",
                                 description="The gate: the lock is intact and every approved behaviour holds.")
    ap.add_argument("--repo")
    ap.add_argument("--python")
    ap.add_argument("--no-run", action="store_true", help="only check the lock, don't run the tests")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.repo or B.repo_root(os.getcwd()))
    res = check(root, a.python, run=not a.no_run)
    if a.json:
        st = res["status"]
        print(json.dumps({"passed": passed(res), "problems": st["problems"],
                          "behaviours": behaviour_results(res) if st["lock"] else [],
                          "proposed": [{"path": e["path"], "name": e["name"]} for e in st["proposed"]]}, indent=1))
    else:
        sys.stdout.write(render_check(res))
    sys.exit(0 if passed(res) else 2)
