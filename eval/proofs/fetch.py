"""Download the raw benchmark runs (one folder per run, one JSON file per bug) into eval/proofs/, so compare.py and
report.py can score them. They live in a release download instead of the repository to keep the code readable.
Usage: python eval/proofs/fetch.py"""
import hashlib
import io
import os
import sys
import tarfile
import urllib.request

URL = "https://github.com/jaxxnitt/witness/releases/download/eval-runs-2026-12-20/witness-eval-runs.tar.gz"
SHA256 = "27e213ba4f69d01c3787487cb33969cf031d613330428562e0474887e107b480"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    data = urllib.request.urlopen(URL, timeout=60).read()
    got = hashlib.sha256(data).hexdigest()
    if got != SHA256:
        sys.exit("download does not match the expected checksum (%s); not extracting" % got)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = tar.getmembers()
        for m in members:  # only plain files and folders under eval/proofs/
            norm = os.path.normpath(m.name)
            inside = norm.startswith(os.path.join("eval", "proofs")) or (m.isdir() and norm == "eval")
            if not (m.isfile() or m.isdir()) or os.path.isabs(norm) or ".." in norm.split(os.sep) or not inside:
                sys.exit("unexpected entry in the archive: %r" % m.name)
        tar.extractall(ROOT, members=members)
    print("extracted %d files into eval/proofs/" % sum(m.isfile() for m in members))


if __name__ == "__main__":
    main()
