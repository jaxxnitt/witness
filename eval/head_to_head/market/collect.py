"""Pull every bot comment/review on review-bench PRs into bots.json."""
import json, subprocess, sys
R = "jaxxnitt/review-bench"
def gh(path):
    return json.loads(subprocess.check_output(["gh", "api", "--paginate", "--slurp", path]))
out = {}
for pr in [p for page in gh(f"repos/{R}/pulls?state=all&per_page=100") for p in page]:
    n = pr["number"]; head = pr["head"]["ref"]
    rec = {"head": head, "title": pr["title"], "items": []}
    for kind, path in [("review", f"repos/{R}/pulls/{n}/reviews?per_page=100"),
                       ("inline", f"repos/{R}/pulls/{n}/comments?per_page=100"),
                       ("issue", f"repos/{R}/issues/{n}/comments?per_page=100")]:
        for page in gh(path):
            for c in page:
                u = c["user"]["login"]
                if u == "jaxxnitt":
                    continue
                rec["items"].append({"kind": kind, "user": u, "path": c.get("path"), "line": c.get("line"),
                                     "body": c.get("body") or ""})
    out[head] = rec
json.dump(out, open(sys.argv[1] if len(sys.argv) > 1 else "bots.json", "w"), indent=1)
from collections import Counter
print(len(out), "PRs;", Counter(i["user"] for r in out.values() for i in r["items"]))
