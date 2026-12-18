"""Build the frozen agent-PR list described in PROTOCOL.md. Needs the gh CLI, logged in. Writes prs.json."""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
from witness_review import langs as L  # noqa: E402

WINDOW = "2026-11-01..2026-12-15"
SOURCES = [("claude-code", ['"Generated with Claude Code" in:body'], None),
           ("codex", ['"chatgpt.com/codex" in:body'], None),
           ("claude-coauthor", ['"Co-Authored-By: Claude" in:body'], None),
           ("copilot", [], "app/copilot-swe-agent"),
           ("devin", [], "devin-ai-integration[bot]")]
PER_SOURCE, MIN_TESTS, PER_REPO = 20, 30, 2


def gh(*args):
    r = subprocess.run(["gh"] + list(args), capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None


def search(query, author):
    args = ["search", "prs", "--merged", "--language=python", "--merged-at", WINDOW, "--sort", "created",
            "--order", "desc", "--limit", "300", "--json", "url,repository,number,body,author"] + query
    if author:
        args += ["--author", author]
    for attempt in range(5):  # GitHub's search API rate-limits bursts; an empty answer here is that, not "no PRs"
        got = gh(*args)
        if got:
            return got
        time.sleep(30 * (attempt + 1))
    raise SystemExit("search returned nothing after retries: %s %s" % (query, author or ""))


def details(repo, num):
    pr = gh("api", "repos/%s/pulls/%d" % (repo, num))
    files = gh("api", "repos/%s/pulls/%d/files?per_page=100" % (repo, num)) or []
    meta = gh("api", "repos/%s" % repo)
    return pr, files, meta


def eligible(pr, files, meta, repo):
    if not pr or not meta or not pr.get("merged_at"):
        return None
    paths = [f["filename"] for f in files]
    if repo.split("/")[0].lower() == "jaxxnitt" or meta.get("archived") or meta.get("fork"):
        return None
    if not 1 <= pr["changed_files"] <= 50 or pr["additions"] + pr["deletions"] > 3000 or meta.get("size", 0) > 300_000:
        return None
    if not any(L.language_of(p) for p in paths):
        return None
    return {"url": pr["html_url"], "repo": repo, "number": pr["number"], "base": pr["base"]["sha"],
            "head": pr["head"]["sha"], "files": pr["changed_files"], "lines": pr["additions"] + pr["deletions"],
            "tests": any(L.is_test_path(p) for p in paths)}


def main():
    seen, per_repo, chosen, lists = set(), {}, [], {}
    claude_code = set()
    for name, query, author in SOURCES:
        lists[name] = search(query, author)
        if name == "claude-code":
            claude_code = {x["url"] for x in lists[name]}
    cursor = {name: 0 for name, _, _ in SOURCES}

    def take(name, need_tests=False):
        items = lists[name]
        while cursor[name] < len(items):
            x = items[cursor[name]]
            cursor[name] += 1
            repo = x["repository"]["nameWithOwner"]
            if x["url"] in seen or per_repo.get(repo, 0) >= PER_REPO:
                continue
            if name == "claude-coauthor" and x["url"] in claude_code:
                continue
            e = eligible(*details(repo, x["number"]), repo)
            if e is None or need_tests and not e["tests"]:
                continue
            seen.add(x["url"])
            per_repo[repo] = per_repo.get(repo, 0) + 1
            e["source"] = name
            return e
        return None

    for name, _, _ in SOURCES:
        for _ in range(PER_SOURCE):
            e = take(name)
            if e:
                chosen.append(e)
    while sum(e["tests"] for e in chosen) < MIN_TESTS:
        added = False
        for name, _, _ in SOURCES:
            if sum(e["tests"] for e in chosen) >= MIN_TESTS:
                break
            e = take(name, need_tests=True)
            if e:
                chosen.append(e)
                added = True
        if not added:
            break
    json.dump({"window": WINDOW, "prs": chosen, "cursor": cursor}, open(os.path.join(HERE, "prs.json"), "w"), indent=1)
    print("%d pull requests, %d change tests" % (len(chosen), sum(e["tests"] for e in chosen)))


if __name__ == "__main__":
    main()
