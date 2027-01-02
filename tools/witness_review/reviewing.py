"""The comment that says a review is under way: `start` posts it, `stop` takes it away again.

A review takes minutes, and without this nobody knows that one is coming. It is a comment of its own, never the review itself: the
review's comments are kept and brought up to date, this one is always deleted. Its mark names the run, so that a run that was
stopped late doesn't delete the comment of the run that replaced it. A killed machine leaves it behind; the next run takes it over.
Nothing here ever fails the job: it is only a courtesy."""
import argparse
import http.client
import os
import re
import sys
import time

from . import prcomments as PC

MARK = re.compile(r"\A<!-- witness-reviewing:([\w.-]+) -->")
ERRORS = (OSError, ValueError, http.client.HTTPException)


def body(run, now=None):
    from .__main__ import version
    web = PC.server()[0]
    tag = (re.match(r"[\w.]+", version()) or ["unknown"])[0]  # a release's own picture: one changed later on `main` breaks no old comment
    link = os.environ.get("GITHUB_REPOSITORY") and os.environ.get("GITHUB_RUN_ID")
    return ('<!-- witness-reviewing:%s -->\n<img src="https://raw.githubusercontent.com/jaxxnitt/witness/v%s/assets/reviewing.svg" width="360" '
            'alt="">\n\n**Witness is reviewing this pull request.** Started at %s UTC%s. This comment goes away when the review is done.' % (
                run, tag, time.strftime("%H:%M", time.gmtime(now)),
                " ([watch the run](%s/%s/actions/runs/%s))" % (web, os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"]) if link else ""))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="witness-review reviewing")
    ap.add_argument("what", choices=["start", "stop"])
    ap.add_argument("--slug", required=True)
    ap.add_argument("--pr", required=True)
    ap.add_argument("--run", required=True, help="whose comment it is")
    a = ap.parse_args(argv)
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    talk = "%s/repos/%s/issues" % (PC.server()[1], a.slug)
    one = talk + "/comments/%s"
    try:
        me = PC._me(token)
        if not me:  # it could not be found again, and would stay
            print("witness: no \"reviewing\" comment, because GitHub doesn't say whose token this is", file=sys.stderr)
            return 0
        there = [c for c in PC._posted("%s/%s/comments" % (talk, a.pr), token, me) if MARK.match(c.get("body") or "")]
        if a.what == "start":
            old, there = there[:1], there[1:]  # taken over, so nobody gets a second message about it
            PC._api("PATCH" if old else "POST", one % old[0]["id"] if old else "%s/%s/comments" % (talk, a.pr), token, {"body": body(a.run)})
        else:
            there = [c for c in there if MARK.match(c["body"]).group(1) == a.run]
        for c in there:
            PC._api("DELETE", one % c["id"], token)
    except ERRORS as e:
        print("witness: could not %s the \"reviewing\" comment (%s)" % ("post" if a.what == "start" else "delete", e), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
