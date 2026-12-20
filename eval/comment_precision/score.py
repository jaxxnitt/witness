"""Score labelled review comments per source: share false, share false-or-noise, number useful.
Usage: python eval/comment_precision/score.py KEY.json LABELS.json
KEY maps item id -> {"source" or "kind", "url"}; LABELS has {"labels": {id: {"truth", "use", "note"}}}."""
import json
import sys
from collections import defaultdict


def main(key_path, labels_path):
    key = json.load(open(key_path))
    labels = json.load(open(labels_path))["labels"]
    by = defaultdict(list)
    for i, v in key.items():
        if i in labels:
            by[v.get("source") or v.get("kind")].append(labels[i])
    print("| source | items | false | false or noise | useful |")
    print("|---|---|---|---|---|")
    for s, xs in sorted(by.items(), key=lambda kv: -len(kv[1])):
        n = len(xs)
        false = sum(x["truth"] == "false" for x in xs)
        bad = sum(x["truth"] == "false" or x["use"] == "noise" for x in xs)
        print("| %s | %d | %.0f%% | %.0f%% | %d |" % (s, n, 100 * false / n, 100 * bad / n,
                                                       sum(x["use"] == "useful" for x in xs)))


if __name__ == "__main__":
    main(*sys.argv[1:3])
