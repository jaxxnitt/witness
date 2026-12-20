"""Download the raw benchmark runs (one folder per run, one JSON file per bug) into eval/proofs/, so compare.py and
report.py can score them. They live in a release download instead of the repository to keep the code readable.
Usage: python eval/proofs/fetch.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
from fetch_data import fetch  # noqa: E402

if __name__ == "__main__":
    fetch("eval-runs")
