"""Learn, per repository, which kinds of Witness comment developers act on.

A Witness comment on a pull request that was later merged counts as:
- acted on: someone reacted 👍, or the lines it was on changed before the merge (GitHub then marks the comment
  outdated: its `line` is null);
- dismissed: someone reacted 👎, or the pull request merged with those lines unchanged.
Comments on pull requests closed without merging are left out.

Nothing is stored: the history is read from the repository's recent pull requests on each run, with the token the
review already has. A kind of comment developers rarely act on goes into the summary instead of on the line. A bug
Witness showed by running the code is never made quieter.
"""
import json
import re
import sys
import urllib.error

MARK = re.compile(r"<!-- witness:(.*?) -->")
KIND = re.compile(r"<!-- witness-kind:(.*?) -->")
MIN_SEEN = 5  # comments of a kind before its rate is trusted
QUIET_BELOW = 0.15  # acted on less often than this: summary only
NEVER_QUIET = {"ai-proven", "behaviour-bug"}  # shown by running code: the evidence outranks habit


def kind_of(c):
    """A comment's kind: what it says, coarse enough to learn from a few dozen pull requests."""
    if c.get("kind"):
        return c["kind"]
    return kind_from_key(c.get("key") or "")


def kind_from_key(key):
    """For comments posted before kinds were marked: the kind as far as the key tells it."""
    if key.startswith("oldtest::"):
        return "old-test-fails"
    parts = key.split("::")
    tag = parts[2] if len(parts) > 3 else ""
    return {"proof": "ai-proven", "q": "ai-unproven", "lead": "ai-unproven", "diff": "behaviour-change"}.get(
        tag, "facts")


def outcome(c, merged):
    """'acted', 'dismissed' or None (not counted) for one past Witness review comment (a GitHub API object)."""
    r = c.get("reactions") or {}
    if r.get("-1"):
        return "dismissed"
    if r.get("+1"):
        return "acted"
    if not merged:
        return None
    if c.get("line") is None and c.get("original_line") is not None:  # outdated: the lines changed afterwards
        return "acted"
    return "dismissed"


def history(api_get, slug, prs=30):
    """[(kind, outcome)] over Witness's comments on the repository's last `prs` closed pull requests.
    api_get(path) returns parsed JSON for a GitHub REST path, or raises."""
    out = []
    pulls = api_get("/repos/%s/pulls?state=closed&sort=updated&direction=desc&per_page=%d" % (slug, prs)) or []
    for p in pulls:
        merged = bool(p.get("merged_at"))
        try:
            cs = api_get("/repos/%s/pulls/%d/comments?per_page=100" % (slug, p["number"])) or []
        except urllib.error.HTTPError:
            continue
        for c in cs:
            body = c.get("body") or ""
            m = MARK.search(body)
            if not m or c.get("in_reply_to_id"):
                continue
            k = KIND.search(body)
            o = outcome(c, merged)
            if o:
                out.append((k.group(1) if k else kind_from_key(m.group(1)), o))
    return out


def rates(hist):
    """{kind: (acted, seen)}"""
    r = {}
    for k, o in hist:
        a, n = r.get(k, (0, 0))
        r[k] = (a + (o == "acted"), n + 1)
    return r


def quiet_kinds(r):
    """Kinds this repository's developers rarely act on."""
    return {k for k, (a, n) in r.items() if n >= MIN_SEEN and a / n < QUIET_BELOW and k not in NEVER_QUIET}


def summary_line(r, quieted):
    """One line for the review summary, so the reader knows why a kind of comment moved."""
    seen = sum(n for _, n in r.values())
    if not seen:
        return ""
    acted = sum(a for a, _ in r.values())
    s = "Witness learned from %d of its past comments in this repository (%d%% acted on)." % (seen, 100 * acted // seen)
    if quieted:
        s += " Listed here instead of on the line, as rarely acted on: %s." % ", ".join(
            "%s (%d of %d)" % (k, r[k][0], r[k][1]) for k in sorted(quieted))
    return s


def report_main(argv):
    """witness-review learned --slug OWNER/REPO: how often developers acted on each kind of Witness comment."""
    import argparse
    import os
    from .prcomments import _api
    ap = argparse.ArgumentParser(prog="witness-review learned", description=report_main.__doc__)
    ap.add_argument("--slug", required=True)
    ap.add_argument("--prs", type=int, default=30, help="closed pull requests to read (default 30)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("witness: set $GITHUB_TOKEN", file=sys.stderr)
        return 1
    r = rates(history(lambda p: _api("GET", "https://api.github.com" + p, token), a.slug, a.prs))
    if a.json:
        print(json.dumps({k: {"acted": x, "seen": n} for k, (x, n) in r.items()}, indent=2))
        return 0
    if not r:
        print("No Witness comments on the last %d closed pull requests of %s." % (a.prs, a.slug))
        return 0
    for k, (x, n) in sorted(r.items(), key=lambda t: -t[1][1]):
        print("%-18s acted on %3d of %3d (%d%%)" % (k, x, n, 100 * x // n))
    q = quiet_kinds(r)
    if q:
        print("Quiet (summary only) from now on: " + ", ".join(sorted(q)))
    return 0
