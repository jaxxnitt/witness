"""Learn, per repository, which kinds of Witness comment developers act on.

A Witness comment on a pull request that was later merged counts as:
- acted on: a person reacted 👍, or after the comment the pull request changed the lines it was on (within 3 lines)
  or a file the comment points to (a caller left behind is fixed at the call, not at the definition);
- dismissed: a person reacted 👎, or the pull request merged without either change.
Reactions from bots don't count. Comments on pull requests closed without merging are left out.

Nothing is stored: the history is read from the repository's recent pull requests, with the token the review already
has. Off by default on pull requests. WITNESS_LEARN=report adds one summary line with the rates; WITNESS_LEARN=on also
moves a kind of comment developers almost never act on into the summary. Bugs shown by running code, failing old
tests, removed functions still called and AI findings are never moved.
"""
import json
import re
import sys
import urllib.error

MARK = re.compile(r"<!-- witness:(.*?) -->")
KIND = re.compile(r"<!-- witness-kind:(.*?) -->")
# quiet only on strong evidence: at a healthy 30% acted-on rate, "1 or fewer of 8" happens by chance a quarter of the
# time; "none of 14" or "at most 1 of 25" almost never (under 1%)
QUIET_IF = ((0, 14), (1, 25))  # (most acted on, at least seen)
NEAR = 3  # lines either side of the comment that count as "its lines"
SAMPLE_EVERY = 4  # a quiet kind still goes on the line on one pull request in this many, so its rate stays current
# shown by running code, or exact facts that break things: the evidence outranks habit. And every AI finding Witness
# couldn't prove is one kind, most of the bugs it catches: never quieted in one step
NEVER_QUIET = {"ai-proven", "behaviour-bug", "old-test-fails", "removed-still-called", "ai-unproven"}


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


def _touched(patch):
    """Old-side line numbers a unified diff patch changes or deletes."""
    out, old = set(), 0
    for ln in (patch or "").splitlines():
        m = re.match(r"@@ -(\d+)", ln)
        if m:
            old = int(m.group(1))
        elif ln.startswith("-"):
            out.add(old)
            old += 1
        elif ln.startswith("+"):
            out.add(old)  # an insertion at this point
        else:
            old += 1
    return out


POINTS = re.compile(r"`([\w./-]+\.\w+):\d+`|/blob/[0-9a-f]+/([\w./-]+\.\w+)#L\d+")


def outcome(c, merged, later=None, people=None):
    """'acted', 'dismissed' or None (not counted) for one past Witness review comment (a GitHub API object).
    later: {path: patch} of what the pull request changed after the comment (None if unknown: then GitHub's
    outdated mark stands in). people(c): (thumbs up, thumbs down) from people, not bots; default the raw counts."""
    up, down = people(c) if people else ((c.get("reactions") or {}).get("+1", 0), (c.get("reactions") or {}).get("-1", 0))
    if down:
        return "dismissed"
    if up:
        return "acted"
    if not merged:
        return None
    if later is None:
        return "acted" if c.get("line") is None and c.get("original_line") is not None else "dismissed"
    at = c.get("original_line") or c.get("line") or 0
    if any(abs(n - at) <= NEAR for n in _touched(later.get(c.get("path")))):
        return "acted"
    pointed = {a or b for a, b in POINTS.findall(c.get("body") or "")} - {c.get("path")}
    return "acted" if pointed & set(later) else "dismissed"


def _pages(api_get, path, most=3):
    out = []
    for page in range(1, most + 1):
        got = api_get("%s&page=%d" % (path, page)) or []
        out += got
        if len(got) < 100:
            break
    return out


def history(api_get, slug, prs=30, me=None):
    """[(kind, outcome)] over Witness's comments on the repository's last `prs` closed pull requests.
    api_get(path) returns parsed JSON for a GitHub REST path, or raises."""
    out = []
    pulls = api_get("/repos/%s/pulls?state=closed&sort=updated&direction=desc&per_page=%d" % (slug, prs)) or []
    for p in pulls:
        merged = bool(p.get("merged_at"))
        try:
            cs = _pages(api_get, "/repos/%s/pulls/%d/comments?per_page=100" % (slug, p["number"]))
        except urllib.error.HTTPError:
            continue
        ours = [c for c in cs if (MARK.search(c.get("body") or "") or KIND.search(c.get("body") or "")) and not c.get("in_reply_to_id") and (
            me is None or (c.get("user") or {}).get("login", "").replace("[bot]", "") == me)]  # anyone can write a marker
        later = {}  # what changed after each commit a comment was made on, read once per commit

        def changed_after(sha):
            if sha not in later:
                head = (p.get("head") or {}).get("sha")
                try:
                    got = api_get("/repos/%s/compare/%s...%s" % (slug, sha, head)) if sha and head else None
                    later[sha] = {f["filename"]: f.get("patch") or "@@ -1 +1 @@\n-" for f in (got or {}).get("files") or []}
                except urllib.error.HTTPError:
                    later[sha] = None
            return later[sha]

        def people(c):
            r = c.get("reactions") or {}
            if not (r.get("+1") or r.get("-1")):
                return 0, 0
            try:
                rs = api_get("/repos/%s/pulls/comments/%d/reactions?per_page=100" % (slug, c["id"])) or []
            except (urllib.error.HTTPError, KeyError):
                return r.get("+1", 0), r.get("-1", 0)
            human = [x for x in rs if (x.get("user") or {}).get("type") != "Bot"]
            return sum(x.get("content") == "+1" for x in human), sum(x.get("content") == "-1" for x in human)

        for c in ours:
            body = c.get("body") or ""
            k = KIND.search(body)
            o = outcome(c, merged, changed_after(c.get("original_commit_id")) if merged else None, people)
            if o:
                out.append((k.group(1) if k else kind_from_key(MARK.search(body).group(1)), o))
    return out


def rates(hist):
    """{kind: (acted, seen)}"""
    r = {}
    for k, o in hist:
        a, n = r.get(k, (0, 0))
        r[k] = (a + (o == "acted"), n + 1)
    return r


def quiet_kinds(r, pr=None):
    """Kinds this repository's developers rarely act on. On one pull request in SAMPLE_EVERY (by number) nothing is
    quiet, so those kinds keep being measured instead of falling silent for good."""
    if pr is not None and int(pr) % SAMPLE_EVERY == 0:
        return set()
    return {k for k, (a, n) in r.items() if k not in NEVER_QUIET and any(a <= most and n >= least
                                                                          for most, least in QUIET_IF)}


def summary_line(r, quieted):
    """One line for the review summary, so the reader knows why a kind of comment moved."""
    seen = sum(n for _, n in r.values())
    if not seen:
        return ""
    acted = sum(a for a, _ in r.values())
    s = "Experimental: Witness read %d of its past comments in this repository (%d%% acted on)." % (seen, 100 * acted // seen)
    if quieted:
        s += " Listed here instead of on the line, as rarely acted on: %s." % ", ".join(
            "%s (%d of %d)" % (k, r[k][0], r[k][1]) for k in sorted(quieted))
    return s


def report_main(argv):
    """witness-review learned --slug OWNER/REPO: how often developers acted on each kind of Witness comment."""
    import argparse
    import os
    from .prcomments import _api, server
    ap = argparse.ArgumentParser(prog="witness-review learned", description=report_main.__doc__)
    ap.add_argument("--slug", required=True)
    ap.add_argument("--prs", type=int, default=30, help="closed pull requests to read (default 30)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("witness: set $GITHUB_TOKEN", file=sys.stderr)
        return 1
    r = rates(history(lambda p: _api("GET", server()[1] + p, token), a.slug, a.prs))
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
