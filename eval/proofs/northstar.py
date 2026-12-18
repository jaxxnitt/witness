"""The north star, PC@0: share of real bugs Witness catches with an execution proof, while it reports zero proven
bugs on the matching correct changes.

  python eval/proofs/northstar.py fresh-replay [fresh-baseline-opus]

A catch is a behaviour change found by running code (diffexec or replay) on a function the real fix touched, that
the judge (when there is one) calls a bug. A false alarm is any such finding on the correct change.
"""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def on(fn, truth):
    return bool(fn) and (fn in truth or fn.split(".")[-1] in truth)


# Findings on a "correct" change that turned out to be real bugs in that upstream fix, each checked by running it.
AUDITED = {
    ("boltons-1", "SpooledIOBase.truncate"):
        "boltons' fix leaves the position past the end after truncate(0), and __next__ then yields b'' forever: "
        "iter(SpooledBytesIO()) after write(b'abc'); truncate(0) gives [] before the fix and endless b'' after it.",
    ("tomlkit-2", "OutOfOrderTableProxy._remove_child_table"):
        "tomlkit's fix leaves the parent proxy's indices stale: parse '[a.b.c]\\nx = 1\\n[y]\\nz = 2\\n[a.b.d]\\nw = 3"
        "\\n[a.e]\\nq = 4', then a = doc['a']; del a['b']['c']; del a['e'] raises IndexError. Still raises on tomlkit "
        "master cb9cb4c (2026-12-04); before the fix it worked.",
}
_YTDL7 = ("youtube-dl's fix d01949dc8 breaks a double-quoted JS string with an escaped backslash before a quote: "
          "json.loads(js_to_json('{\"a\": \"a\\\\\\\\\\'\"}')) parses before the fix and raises 'Invalid \\\\escape' "
          "after it. Upstream repaired it in bd1e48444 (2016-03-13).")
_YTDL9 = ("youtube-dl's fix cf2ac6d makes a '/' choice followed by ',' crash with AttributeError on None.type "
          "(worked before). That commit is BugsInPy youtube-dl-8's buggy commit; upstream fixed it next in f5f4a27.")
_TQDM9 = ("tqdm's fix d877c1d makes `if self.iterable` take the iterable's truth value, so array-likes whose bool "
          "raises (numpy arrays) crash in len() and iteration; worked before. Upstream fixed it in bb53160 "
          "(2016-06-26, 'Merge branch numpy').")
_YTDL19 = ("youtube-dl's fix expands environment variables before %-formatting, so an env var holding a path with '%' "
           "(e.g. /data/100%done) crashes prepare_filename with TypeError; worked before. Still crashes on youtube-dl "
           "master 41b856099 (2026-11-28).")
AUDITED.update({
    ("cookiecutter-4", "generate_files"):
        "cookiecutter's fix deletes the project dir when pre_gen_project fails, even a pre-existing one kept with "
        "overwrite_if_exists=True (user files lost). Upstream later deletes only a dir it created "
        "(delete_project_on_failure = output_directory_created and ...).",
    ("httpie-1", "get_filename_max_length"):
        "httpie's fix calls os.pathconf, which Windows lacks, and catches only OSError, so downloads that pick a filename "
        "raise AttributeError there. Upstream later added `hasattr(os, 'pathconf')`.",
    ("thefuck-11", "get_new_command"):
        "thefuck's fix pops the token after -u unconditionally, so `git push -u` raises IndexError. Upstream later added "
        "'In case of `git push -u` we don't have next argument' (master c7e7e1d).",
    ("thefuck-3", "Fish.info"):
        "thefuck's fix takes split()[-1] of `fish --version`, so empty stdout raises IndexError where the old code returned "
        "'Fish Shell '. Upstream later wrapped the version lookup in try/except (master c7e7e1d, Generic.info).",
    ("tqdm-9", "tqdm.__len__"): _TQDM9,
    ("youtube-dl-19", "YoutubeDL.prepare_filename"): _YTDL19,
    ("youtube-dl-7", "js_to_json"): _YTDL7,
    ("youtube-dl-7", "js_to_json.fix_kv"): _YTDL7,
    ("youtube-dl-9", "YoutubeDL.build_format_selector"): _YTDL9,
    ("youtube-dl-9", "YoutubeDL.build_format_selector._parse_format_selection"): _YTDL9,
    # fresh set #2 (u2), audited 2026-12-17 against upstream master
    ("thefuck-15", "match"):
        "the fix drops the \"Did you forget to 'git add'?\" check, so the rule fires on `git checkout nosuchbranch` "
        "and suggests `git add`; upstream later added a Path(pathspec).exists() check.",
    ("thefuck-24", "SortedCorrectedCommandsSequence._remove_duplicates"):
        "the fix compares command.script (str) with a CorrectedCommand, always unequal, and keeps the lowest-priority "
        "duplicate; upstream organize_commands compares commands and sorts by priority.",
    ("thefuck-27", "get_new_command"):
        "str.replace('open ', 'open http://') rewrites every 'open ' in the script; still on master.",
    ("thefuck-31", "get_new_command"):
        "str.replace of ' diff' turns `git difftool` into `git diff --stagedtool`; upstream switched to replace_argument.",
    ("youtube-dl-24", "_match_one"):
        "strval or intval treats an empty strval as missing, so `title = ` never matches an empty title; still on master.",
})


def flagged(side):
    """Findings from running code that would be posted as bugs."""
    return [d for d in side.get("diffs") or [] if (d.get("judge") or {}).get("verdict", "bug") == "bug"]


def score(dirn):
    rows = {}
    for f in sorted(glob.glob(os.path.join(HERE, dirn, "*.json"))):
        d = json.load(open(f))
        truth = {t.split("::")[-1] for t in d.get("truth", [])}
        if d.get("error") or not truth:
            continue
        bug, clean = d.get("bug") or {}, d.get("clean") or {}
        found = [x for x in bug.get("diffs") or [] if on(x["function"], truth)]
        rows[d["case"]] = {
            "found": bool(found),                                  # a behaviour change on the bug, judged or not
            "caught": any(on(x["function"], truth) for x in flagged(bug)),
            "false": len([x for x in flagged(clean) if (d["case"], x["function"]) not in AUDITED]),
            "real_on_clean": [x["function"] for x in flagged(clean) if (d["case"], x["function"]) in AUDITED],
            "clean_found": len(clean.get("diffs") or []),
            "seconds": (bug.get("seconds") or 0) + (clean.get("seconds") or 0),
            "judged": [(x["function"], (x.get("judge") or {}).get("verdict")) for x in found],
            "clean_judged": [(x["function"], (x.get("judge") or {}).get("verdict"), (x.get("judge") or {}).get("why", "")[:120])
                             for x in clean.get("diffs") or []],
        }
    return rows


def main():
    rows = score(sys.argv[1])
    n = len(rows)
    caught = sum(r["caught"] for r in rows.values())
    false = sum(r["false"] for r in rows.values())
    print("%s: %d bugs" % (sys.argv[1], n))
    print("  behaviour change found on the bug (before judging): %d" % sum(r["found"] for r in rows.values()))
    print("  caught (found and judged a bug):                    %d" % caught)
    print("  false alarms on correct changes:                    %d (changes found there: %d)" % (
        false, sum(r["clean_found"] for r in rows.values())))
    real = [(k, f) for k, r in rows.items() for f in r["real_on_clean"]]
    if real:
        print("  real bugs found in a 'correct' upstream fix (audited, see AUDITED): %s" % real)
    print("  PC@0 = %s" % ("%d/%d = %.0f%%" % (caught, n, 100.0 * caught / n) if not false and n else
                           "not met (%d false alarms); caught %d/%d" % (false, caught, n)))
    print("  median seconds per bug (both PRs): %.0f" % sorted(r["seconds"] for r in rows.values())[n // 2] if n else "")
    for k, r in rows.items():
        print("  %-14s caught=%-5s judged=%s clean=%s" % (k, r["caught"], r["judged"], r["clean_judged"]))
    if len(sys.argv) > 2:  # which of these does the model alone catch?
        alone = {}
        for f in glob.glob(os.path.join(HERE, sys.argv[2], "*.json")):
            d = json.load(open(f))
            truth = {t.split("::")[-1] for t in d.get("truth", [])}
            alone[d["case"]] = any(on(x.get("function"), truth) for x in (d.get("bug") or {}).get("bugs") or [])
        print("  caught by Witness, missed by %s: %s" % (sys.argv[2], sorted(k for k in rows if rows[k]["caught"] and not alone.get(k))))
        print("  caught by %s, missed by Witness: %s" % (sys.argv[2], sorted(k for k in rows if alone.get(k) and not rows[k]["caught"])))


if __name__ == "__main__":
    main()

# Red/orange questions Witness posts on a correct fix that were checked by hand and are fair: the change really does
# remove what the question names (case, first 60 characters of the question after its icon).
AUDITED_QUESTIONS = {
    # real regression in the upstream fix: del a['b']['c']; del a['b'] works before it and raises IndexError after
    ("tomlkit-2", '**Behaviour changed** in `OutOfOrderTableProxy._remove_child'),
}
