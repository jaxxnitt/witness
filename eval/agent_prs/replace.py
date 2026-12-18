"""Replace pull requests that errored in results.json with the next eligible one from the same signature, continuing
each signature's list where pick.py stopped (PROTOCOL.md). Appends to prs.json; run.py then reviews the new ones."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pick as P  # noqa: E402


def main():
    sel = json.load(open(os.path.join(HERE, "prs.json")))
    res = {r["url"]: r for r in json.load(open(os.path.join(HERE, "results.json")))["results"]}
    chosen = sel["prs"]
    replaced = {p.get("replaces") for p in chosen}
    per_repo = {}
    for p in chosen:
        per_repo[p["repo"]] = per_repo.get(p["repo"], 0) + 1
    seen = {p["url"] for p in chosen}
    for p in list(chosen):
        if not res.get(p["url"], {}).get("error") or p["url"] in replaced:
            continue
        name = p["source"]
        query, author = next((q, a) for n, q, a in P.SOURCES if n == name)
        items = P.search(query, author)
        claude_code = {x["url"] for x in P.search(*P.SOURCES[0][1:])} if name == "claude-coauthor" else set()
        i = sel["cursor"][name]
        while i < len(items):
            x = items[i]
            i += 1
            repo = x["repository"]["nameWithOwner"]
            if x["url"] in seen or per_repo.get(repo, 0) >= P.PER_REPO or x["url"] in claude_code:
                continue
            e = P.eligible(*P.details(repo, x["number"]), repo)
            if e:
                e.update(source=name, replaces=p["url"])
                chosen.append(e)
                seen.add(e["url"])
                per_repo[repo] = per_repo.get(repo, 0) + 1
                print("replaced", p["url"], "with", e["url"])
                break
        sel["cursor"][name] = i
    json.dump(sel, open(os.path.join(HERE, "prs.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
