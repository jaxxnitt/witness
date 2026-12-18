"""Build the frozen pull-request list described in PROTOCOL.md (70 merged, 30 closed unmerged). Needs the gh CLI.
Writes prs.json."""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "agent_prs"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
import pick as P  # noqa: E402  (eval/agent_prs/pick.py: signatures, gh, details)
from witness_review import langs as L  # noqa: E402

WINDOW = "2026-12-01..2026-12-17"
WANT = {"merged": 70, "closed": 30}
OLD = {x["url"] for x in json.load(open(os.path.join(HERE, "..", "agent_prs", "prs.json")))["prs"]}


def search(query, author, state):
    args = ["search", "prs", "--language=python", "--created", WINDOW, "--sort", "created", "--order", "desc",
            "--limit", "300", "--json", "url,repository,number,author"] + query
    args += ["--merged"] if state == "merged" else ["--state", "closed", "--", "-is:merged"]
    if author:
        args[2:2] = ["--author", author]
    for attempt in range(5):
        got = P.gh(*args)
        if got is not None:
            return got
        time.sleep(30 * (attempt + 1))
    return []


def eligible(pr, files, meta, repo, state):
    if not pr or not meta or repo.split("/")[0].lower() == "jaxxnitt" or meta.get("archived") or meta.get("fork"):
        return None
    if (state == "merged") != bool(pr.get("merged_at")):
        return None
    paths = [f["filename"] for f in files]
    if not 1 <= pr["changed_files"] <= 50 or pr["additions"] + pr["deletions"] > 3000 or meta.get("size", 0) > 300_000:
        return None
    if not any(p.endswith(".py") and not L.is_test_path(p) for p in paths):
        return None
    return {"url": pr["html_url"], "repo": repo, "number": pr["number"], "base": pr["base"]["sha"],
            "head": pr["head"]["sha"], "state": state, "files": pr["changed_files"],
            "lines": pr["additions"] + pr["deletions"], "tests": any(L.is_test_path(p) for p in paths)}


def main():
    chosen, per_repo, seen = [], {}, set(OLD)
    for state, n in WANT.items():
        lists = {name: search(q, a, state) for name, q, a in P.SOURCES}
        print(state, {k: len(v) for k, v in lists.items()}, flush=True)
        cursor = {k: 0 for k in lists}
        got = 0
        while got < n and any(cursor[k] < len(lists[k]) for k in lists):
            for name in lists:  # round-robin across the agent signatures
                if got >= n:
                    break
                while cursor[name] < len(lists[name]):
                    x = lists[name][cursor[name]]
                    cursor[name] += 1
                    repo = x["repository"]["nameWithOwner"]
                    if x["url"] in seen or per_repo.get(repo, 0) >= 2:
                        continue
                    e = eligible(*P.details(repo, x["number"]), repo, state)
                    if e is None:
                        continue
                    e["source"] = name
                    seen.add(x["url"])
                    per_repo[repo] = per_repo.get(repo, 0) + 1
                    chosen.append(e)
                    got += 1
                    break
        print(state, got, flush=True)
    json.dump({"window": WINDOW, "prs": chosen}, open(os.path.join(HERE, "prs.json"), "w"), indent=1)
    print("%d pull requests (%d merged, %d closed)" % (len(chosen), sum(e["state"] == "merged" for e in chosen),
                                                     sum(e["state"] == "closed" for e in chosen)))


if __name__ == "__main__":
    main()
