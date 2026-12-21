"""Download the recorded demo sessions (demo/sessions/session-*) and the generated example output
(examples/demo-vbe/). They live in a release download instead of the repository;
tools/record_sessions.sh makes the sessions again. Usage: python demo/fetch.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from fetch_data import fetch  # noqa: E402

if __name__ == "__main__":
    fetch("demo")
