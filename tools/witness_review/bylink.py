"""`witness-review https://github.com/OWNER/REPO/pull/123`: the review of a pull request you need not own, printed here.

It is a stranger's code: two commits of it are fetched as data into a folder of their own, nothing of it is run, nothing is posted, and
no token is read or asked for. A private one works when your own git may read it."""
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

from . import codemap as C

LINK = re.compile(r"(?i:https://)?([A-Za-z0-9.-]+(?::\d{1,5})?)/([A-Za-z0-9][\w-]*)/([\w.-]+?)(?:\.git)?(?:/pull/([0-9]{1,9})(?:/[\w./-]*)?)?/?(?:[?#]\S*)?", re.A)
NO_FILTERS = "* -filter -ident -text -eol -working-tree-encoding\n"  # your own git-lfs would fetch from wherever the project says


class Refused(Exception):
    """Why there is no review, in words for the person who asked."""


def link(text):
    """(server, owner, project, number) of a pull request's address, or None when the text is no address at all."""
    if not re.match(r"(?i)[a-z+]+://|(www\.)?github\.com/|git@", text):
        return None
    m, own = LINK.fullmatch(text), re.sub(r":443\Z", "", urllib.parse.urlparse(os.environ.get("GITHUB_SERVER_URL") or "").netloc.lower())
    host = m and re.sub(r":443\Z", "", m.group(1).lower()).replace("www.github.com", "github.com")
    if not m or m.group(3) in (".", "..") or m.group(3).startswith("-"):
        raise Refused("this is not a pull request's address. It looks like https://github.com/OWNER/PROJECT/pull/123")
    if host not in ("github.com", own):
        raise Refused("only pull requests on github.com can be reviewed by their address, or on your company's server, named in GITHUB_SERVER_URL")
    if not m.group(4):
        raise Refused("a whole project can't be reviewed yet, only a pull request: https://%s/%s/%s/pull/123" % (host, m.group(2), m.group(3)))
    return host, m.group(2), m.group(3), m.group(4)


def _ask(host, path):
    """GitHub's public answer, without any token; None when there is none."""
    api = "https://api.github.com" if host == "github.com" else "https://%s/api/v3" % host
    try:
        with urllib.request.urlopen(urllib.request.Request(api + path, headers={"Accept": "application/vnd.github+json", "User-Agent": "witness-review"}), timeout=20) as r:
            return json.loads(r.read())
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _git(at, *args):
    r = subprocess.run(["git", "-C", at, *args], capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                       env=dict(C.git_env(), GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1"))
    if r.returncode:
        raise Refused("git %s: %s" % (args[0], re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", r.stderr.strip())[-300:] or "nothing found, and git gives no reason"))
    return r.stdout.strip()


def _new(top, name):
    at = os.path.join(top, name)
    subprocess.run(["git", "init", "-q", "--template=", at], check=True, env=C.git_env())
    os.makedirs(os.path.join(at, ".git", "info"), exist_ok=True)
    with open(os.path.join(at, ".git", "info", "attributes"), "w") as fh:
        fh.write(NO_FILTERS)
    return at


def fetch(top, host, owner, name, number, url=None):
    """(the folder with the pull request checked out, the commit it left the main branch at, its title and description or "")"""
    url = url or "https://%s/%s/%s" % (host, owner, name)
    get = ("fetch", "-q", "--no-tags", "--no-recurse-submodules")
    pr = _ask(host, "/repos/%s/%s/pulls/%s" % (owner, name, number)) or {}
    sha = lambda x: x if re.fullmatch(r"[0-9a-f]{40,64}", str(x)) else None
    head, base = (sha((pr.get(k) or {}).get("sha")) for k in ("head", "base"))
    left = head and base and sha((((_ask(host, "/repos/%s/%s/compare/%s...%s?per_page=1" % (owner, name, base, head)) or {}).get("merge_base_commit")) or {}).get("sha"))
    if not left:  # its commits without their files are enough to find where it left
        at = _new(top, "commits")
        _git(at, *get, "--filter=tree:0", url, "+refs/pull/%s/head:refs/witness/head" % number, "+%s:refs/witness/base" % (base or "HEAD"))
        if not base:
            print("Witness: GitHub didn't say which branch this pull request goes to, so the project's main branch is taken. If that is wrong, commits of the other branch are reviewed too.")
        head, left = _git(at, "rev-parse", "refs/witness/head"), _git(at, "merge-base", "refs/witness/base", "refs/witness/head")
        if head == left:
            raise Refused("this pull request is part of the main branch already, and GitHub didn't say what it changed. Try again later")
    at = _new(top, "code/" + re.sub(r"\W", "-", name).strip("-") or "project")
    _git(at, *get, "--depth=1", url, "+%s:refs/witness/base" % left, "+%s:refs/witness/head" % head)
    _git(at, "-c", "advice.detachedHead=false", "checkout", "-q", head)
    return at, left, "\n\n".join(x for x in (pr.get("title"), pr.get("body")) if isinstance(x, str) and x)


def main(text):
    from . import local
    from .explain import backend
    try:
        where = link(text)
        if os.environ.get("WITNESS_AI", "").lower() in ("off", "0", "false", "no"):
            raise Refused("a pull request is reviewed by its address with AI only, and WITNESS_AI turns it off")
        if not backend():
            raise Refused("a pull request is reviewed by its address with AI only. " + local.how_to_log_in(" " + shlex.quote(text)))
        top = tempfile.mkdtemp(prefix="witness-pull-")
        try:
            print("Witness fetches pull request %s of %s/%s. Nothing of it is run, and nothing is posted." % (where[3], where[1], where[2]), flush=True)
            at, base, said = fetch(top, *where)
            if not said:
                print("Witness: GitHub gave no title and description, so its last commit message stands in for them.")
            with open(os.path.join(top, "said.txt"), "w", encoding="utf-8") as fh:
                fh.write(said)
            os.environ.update(WITNESS_NO_RUN="1", WITNESS_CACHE_DIR=os.path.join(top, "cache"))
            os.environ.pop("GITHUB_EVENT_PATH", None)  # words of another pull request, your own perhaps
            return local.main(at, base, "pull request %s of %s/%s" % (where[3], where[1], where[2]), ["--intent", os.path.join(top, "said.txt")])
        finally:
            shutil.rmtree(top, ignore_errors=True)
    except Refused as e:
        print("Witness: %s." % str(e).rstrip("."), file=sys.stderr)
        return 1
