"""Download data kept out of the repository (benchmark runs, recorded demo sessions) from a GitHub release and
extract it in place. The checksum is pinned here, so a changed download is refused.
Usage: python tools/fetch_data.py eval-runs|demo"""
import hashlib
import io
import os
import sys
import tarfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = "https://github.com/jaxxnitt/witness/releases/download/"
DATA = {  # name: (url, sha256, folders the archive may write to)
    "eval-runs": (REL + "eval-runs-2026-12-20/witness-eval-runs.tar.gz",
                  "27e213ba4f69d01c3787487cb33969cf031d613330428562e0474887e107b480", ["eval/proofs"]),
    "demo": (REL + "demo-data-2026-12-20/witness-demo-data.tar.gz",
             "0a54c5332224a0cece25da1373d6984e7c6358f10c587b547bcf7aa6e4eb624a",
             ["demo/sessions", "examples/demo-vbe"]),
}


def _allowed(norm, isdir, prefixes):
    for p in prefixes:
        p = os.path.normpath(p)
        if norm == p or norm.startswith(p + os.sep) or (isdir and (p + os.sep).startswith(norm + os.sep)):
            return True
    return False


def fetch(name, url=None):
    u, sha, prefixes = DATA[name]
    data = urllib.request.urlopen(url or u, timeout=60).read()
    got = hashlib.sha256(data).hexdigest()
    if got != sha:
        sys.exit("download does not match the expected checksum (%s); not extracting" % got)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = tar.getmembers()
        for m in members:  # only plain files and folders, only where this data belongs
            norm = os.path.normpath(m.name)
            if not (m.isfile() or m.isdir()) or os.path.isabs(norm) or ".." in norm.split(os.sep) \
                    or not _allowed(norm, m.isdir(), prefixes):
                sys.exit("unexpected entry in the archive: %r" % m.name)
        tar.extractall(ROOT, members=members)
    n = sum(m.isfile() for m in members)
    print("extracted %d files into %s" % (n, ", ".join(p + "/" for p in prefixes)))
    return n


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in DATA:
        sys.exit(__doc__)
    fetch(sys.argv[1])
