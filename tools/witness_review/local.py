"""`witness-review` alone, in a repository: the whole review of your uncommitted change (or of your branch, when everything is committed),
printed here. Nothing is posted. It is the review of `pr-comments`; this file only starts it and prints it."""
import atexit
import os
import re
import shutil
import sys
import tempfile
import textwrap
import threading
import time

from . import codemap as C
from . import explain as X
from . import review as V

def how_to_log_in(what=""):
    if X.services.WHY[0]:
        return X.services.WHY[0] + "."
    key = X.services.found()
    return "For the full review, log in to Claude Code (run `claude` once) or set ANTHROPIC_API_KEY, then run `witness-review%s` again." % what + (
        "\nFound %s, and sent nothing: `WITNESS_EXPLAIN=key witness-review%s` reviews with it." % (key, what) if key else "")


def asked(argv):
    """The base when the command was given alone, or with --base only: "" is the usual one. None for any other command line, and wherever nobody typed it
    (a commit hook, a CI job): those get the exact checks, and no model is asked."""
    if any(os.environ.get(k) for k in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "JENKINS_URL", "TEAMCITY_VERSION", "GIT_INDEX_FILE", "WITNESS_IN_BEHAVIOUR_CHECK")) or (
            os.environ.get("PATH", "").split(os.pathsep)[0].endswith("git-core")) or os.environ.get("WITNESS_AI", "").lower() in ("off", "0", "false", "no"):
        return None
    m = re.fullmatch(r"(?:--base[= ](\S+))?", " ".join(argv))
    return m and (m.group(1) or "")


def main(root, base, what=None, more=()):
    from . import prcomments as PC
    with_new_files(root)
    changed = C.names(root, "diff", "--name-only", "--no-renames", base)
    head = C.git(root, "rev-parse", "HEAD").strip()
    if not changed:
        print("Witness: nothing has changed against %s." % base[:12])
        return 0
    what = what or ("your uncommitted change" if C.git(root, "rev-parse", base).strip() == head else "this branch since %s" % base[:12])
    print("Witness reviews %s: %d file%s. The diff, the changed code and what the reviewer looks up in files that git doesn't ignore go to "
          "%s (%s, with your %s); nothing is posted.%s" % (
              what, len(changed), "" if len(changed) == 1 else "s", *X.reviewer(X.backend(), V.MODEL), "Claude login" if X.backend() == "claude" else "API key", "" if more else " `witness-review --no-ai` sends nothing."), flush=True)
    err, sys.stderr = sys.stderr, Progress(sys.stderr)
    try:
        return PC.main(["--repo", root, "--base", base, "--local", "--require-ai", *more])  # a script sees that a review didn't finish
    finally:
        sys.stderr.stop()
        sys.stderr = err


def with_new_files(root):
    """Files you just made and haven't added are part of your change: git sees them through a copy of its index, and yours stays as it is."""
    top = tempfile.mkdtemp(prefix="witness-index-")
    atexit.register(shutil.rmtree, top, True)
    mine, own = os.path.join(root, C.git(root, "rev-parse", "--git-path", "index").strip()), os.path.join(top, "index")
    if os.path.isfile(mine):
        with open(mine, "rb") as fh, open(own, "wb") as to:
            to.write(fh.read())
        C.INDEX[os.path.realpath(root)] = own
        new = C.names(root, "ls-files", "--others", "--exclude-standard")
        for k in range(0, len(new), 500):  # one git can't add (a repository without a commit inside this one) must not keep the others out
            part = [x for x in new[k:k + 500] if not x.endswith("/")]
            part and C.git(root, "--literal-pathspecs", "add", "--intent-to-add", "--", *part)
        if any(x.endswith("/") for x in new):
            print("Witness: not part of this review, a repository of its own: %s" % ", ".join(x for x in new if x.endswith("/")), file=sys.stderr)


class Progress:
    """In place of stderr: one line that says how far the review is. What Witness logs is kept, and shown if it breaks."""

    def __init__(self, out):
        self.out, self.log, self.step, self.t0, self.done, self.found = out, [], "reading the change", time.time(), threading.Event(), 0
        self.live = out.isatty()
        self.lock = threading.Lock()
        threading.Thread(target=self.tick, daemon=True).start()

    def write(self, text):
        self.log.append(text)
        if text.startswith("witness: found "):
            self.found += 1
            self.step = "testing what it found (%d)" % self.found
        elif "Traceback (most recent call last)" in text:
            with self.lock:
                self.out.write(("\r\033[K" if self.live else "") + text)
        return len(text)

    def tick(self):
        last = ""
        while not self.done.wait(1 if self.live else 15):
            with self.lock:
                if self.live:
                    self.out.write("\r\033[KWitness: %s, %d s" % (self.step, time.time() - self.t0))
                elif self.step != last:
                    self.out.write("Witness: %s\n" % self.step)
                last = self.step
                self.out.flush()

    def stop(self):
        self.done.set()
        with self.lock:
            self.out.write("\r\033[K" if self.live else "")
            self.out.flush()

    def flush(self):
        self.out.flush()

    def isatty(self):
        return self.live


def text(cs, summary, seconds):
    """The review for a terminal: the count, then each finding, the most serious first."""
    from . import prcomments as PC
    wide = min(100, shutil.get_terminal_size((100, 24)).columns)
    order = ["critical", "high", "medium", "low"]
    top = summary.split("\n")
    at = next((k + 2 for k, x in enumerate(top) if x.startswith("**Merge risk")), 0)  # what stands above the count
    first = plain(top[at])  # "(cost $0.09)" -> "(cost $0.09, 37 s)"
    out = [""] + [y for x in top[:at] for y in textwrap.wrap(plain(x), wide, subsequent_indent="  " * x.startswith("- ")) or [""]]
    out += [re.sub(r"(\(cost \$[\d.]+)?\)?$", lambda m: "%s%d s)" % (m.group(1) + ", " if m.group(1) else " (", seconds), first, count=1), ""]
    for k, c in enumerate(sorted(cs, key=lambda c: order.index(c["severity"]) if c.get("severity") in order else 2), 1):
        head, *rest = plain(re.sub(r" \[ⓘ\]\([^)\n]*\)", "", c["body"])).split("\n\n")
        head = re.sub(r"^Bug(?: in (\S+))?: ", lambda m: "%s: " % m.group(1) if m.group(1) else "", head)
        out.append("%d. %s:%s%s" % (k, c["path"], c["line"], "  " + c["severity"] if c.get("severity") else ""))
        for part in "\n".join([head] + [x for x in rest if not x.startswith("Severity:")]).split("\n"):
            out += textwrap.wrap(part, wide, initial_indent="   ", subsequent_indent="   ", break_long_words=False, break_on_hyphens=False)
        out.append("")
    head, _, folded = "\n".join(top[at + 1:]).partition(PC.FOLD)  # what the count can't say: what is missing, and what was left off the lines
    for x in [head] + [x for x in re.split(r"\n(?=\n?\*\*)", folded) if re.match(r"\s*\*\*(Not re|Not run|Seen by|Also worth)", x)]:
        out += [y for part in plain(x).strip().split("\n") if part for y in textwrap.wrap(part, wide, subsequent_indent="  " * part.startswith("- "))] + [""] * bool(x.strip())
    if any(c.get("ran") for c in cs):
        out.append("Ran it: what came out when Witness ran the code. Whether a difference is wanted is for you to decide.")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", "\n".join(out))


def plain(body):
    """Markdown as words. What is folded on GitHub (a whole test, a fix's reasons) is left out."""
    t = re.sub(r"(?s)<details>.*?</details>|<!--.*?-->", "", body)
    t = re.sub(r"\[([^\]\n]*)\]\([^)\n]*\)", r"\1", t)
    t = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"\1", t)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"^[🔴🟠🟡]\s*", "", t.replace("&lt;", "<").replace("\\*", "*"))).strip()
