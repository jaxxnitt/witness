#!/usr/bin/env python3
"""Removes personal identifiers from recorded sessions before they are committed.

    tools/redact_sessions.py demo/sessions

Replaces the home directory path, the local user name, email addresses, and the Claude
account/organization ids found in the transcripts with placeholders. The analysis results
do not depend on any of these, so the totals in SUMMARY.md are unchanged.
"""
import getpass
import glob
import json
import os
import re
import sys

root = sys.argv[1] if len(sys.argv) > 1 else "demo/sessions"
home = os.path.expanduser("~")
user = getpass.getuser()
subs = []
ids = set()
for t in glob.glob(os.path.join(root, "*", "transcript.jsonl")):
    for line in open(t, encoding="utf-8"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            for key, label in (("accountUuid", "[account-id]"), ("organizationUuid", "[org-id]")):
                if e.get(key):
                    ids.add((e[key], label))
subs += sorted(ids)
subs += [(home, "~"), ("-" + home.strip("/").replace("/", "-"), "-[home]")]
if len(user) > 2:
    subs.append((user, "[user]"))
email = re.compile(r"[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com|anthropic\.com)[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

changed = 0
for path in glob.glob(os.path.join(root, "**", "*"), recursive=True):
    if not os.path.isfile(path):
        continue
    try:
        text = open(path, encoding="utf-8").read()
    except UnicodeDecodeError:
        continue
    new = text
    for old, placeholder in subs:
        new = new.replace(old, placeholder)
    new = email.sub("[email]", new)
    if new != text:
        open(path, "w", encoding="utf-8").write(new)
        changed += 1
print(f"redacted {changed} files under {root}")
