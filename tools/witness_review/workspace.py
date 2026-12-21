"""One map across many repositories: which service calls which, down to the function and line. Uses no AI.

Each repository is mapped on its own (functions, calls, folders), then the contracts between services
(HTTP routes, gRPC methods, messages) link a calling function in one repository to the function serving it in
another. Calls that reach no route, or send a method the route does not accept, are listed as problems.

  python -m witness_review workspace REPO_OR_MANIFEST... [--out workspace.html] [--json out.json]
  python -m witness_review workspace --config witness-workspace.json

A repository can be given as a folder (scanned now) or as the contracts.json its team published
(`witness-review contracts`), for repositories you can't clone. Published manifests add contracts but no code.
"""
import argparse
import json
import os
import re
import sys
import time

from . import codemap as C
from . import contracts as K


def _repo_name(root):
    return os.path.basename(os.path.abspath(root.rstrip("/")))


def load(inputs):
    """[(name, graph or None, manifest)] for folders and published manifests."""
    out, seen = [], set()
    for x in inputs:
        if os.path.isfile(x):
            with open(x) as fh:
                mf = json.load(fh)
            out.append((mf["repo"], None, mf))
            continue
        root = C.repo_root(x) if os.path.isdir(os.path.join(x, ".git")) else os.path.abspath(x)
        name = _repo_name(root)
        if name in seen:
            name = name + "-" + str(len(seen))
        seen.add(name)
        C.load_scan_cache(root)
        g = C.build(root)
        C.save_scan_cache(root, g)
        mf = K.extract(root, g)
        mf["repo"] = name
        out.append((name, g, mf))
    return out


def merge(items):
    """A single code map with one top folder per repository, plus the contract links between them."""
    W = C.Graph(os.getcwd())
    W.add(("dir", "", ""), kind="dir", name="workspace", parent=None, path="")
    ids = {}  # (repo, key) -> merged id
    stats = {"files": 0, "loc": 0, "functions": 0, "calls": 0, "unresolvedCalls": 0, "seconds": 0}
    for name, g, mf in items:
        top = W.add(("dir", name, ""), kind="dir", name=name, parent=0, path=name)
        if g is None:
            W.nodes[top]["published"] = True
            continue
        remap = {}
        for nd in g.nodes:
            if nd["kind"] == "dir" and nd.get("path", "") == "":
                remap[nd["id"]] = top
                continue
            d = dict(nd)
            d.pop("id", None)
            if d.get("path") is not None:
                d["path"] = name + "/" + d["path"] if d["path"] else name
            key = (nd["kind"], d.get("path"), nd.get("qual", "") if nd["kind"] in ("fn", "class") else "")
            if nd["kind"] == "class":
                key = ("class", d.get("path"), str(nd.get("line")))
            d["parent"] = None
            remap[nd["id"]] = W.add(key, **d)
        for nd in g.nodes:
            if nd["id"] in remap and nd.get("parent") is not None and remap[nd["id"]] != top:
                W.nodes[remap[nd["id"]]]["parent"] = remap[nd["parent"]]
        for (a, b), w in g.edges.items():
            W.edges[(remap[a], remap[b])] = w
        for (a, b), lines in g.sites.items():
            W.sites[(remap[a], remap[b])] = lines
        for t, calls in g.outside.items():
            W.outside[remap[t]] = [(remap[f], ln) for f, ln in calls]
        for k, v in g.stats.items():
            stats[k] = stats.get(k, 0) + v
        for p, info in g.files.items():
            W.files[name + "/" + p] = info
            ids[(name, "file", p)] = remap[g.by_key[("file", p, "")]]
        for (p, q), nid in g.fn_ids.items():
            ids[(name, "fn", p, q)] = remap[nid]
    W.stats = stats
    W.ids = ids
    return W


def _node_for(W, repo, rec):
    if rec.get("fn"):
        nid = W.ids.get((repo, "fn", rec["file"], rec["fn"]))
        if nid is not None:
            return nid
        # an overload or a method named from its declaration: the function of that name in the file
        short = rec["fn"].split(".")[-1]
        for (r, kind, *rest), v in W.ids.items():
            if r == repo and kind == "fn" and rest[0] == rec["file"] and rest[1].split(".")[-1] == short:
                return v
    return W.ids.get((repo, "file", rec["file"]))


def build(inputs):
    t0 = time.time()
    items = load(inputs)
    W = merge(items)
    joined = K.join([mf for _, _, mf in items])
    contracts = []
    for l in joined["links"]:
        a = _node_for(W, l["from"]["repo"], l["from"])
        b = _node_for(W, l["to"][0]["repo"], l["to"][0]) if l["to"] else W.by_key.get(("dir", l["dst"][0], ""))
        if a is None or b is None:
            continue
        W.edges[(a, b)] = W.edges.get((a, b), 0) + 1
        W.sites.setdefault((a, b), []).append(l["from"]["line"])
        f = l["from"]
        call = ("%s %s" % (f.get("method") or "", f.get("path") or "")).strip() if l["kind"] == "http" and f.get("path") \
            else l["key"]
        contracts.append({"a": a, "b": b, "kind": l["kind"], "key": l["key"], "call": call, "line": l["from"]["line"],
                          "src": l["src"][1], "dst": l["dst"][1], "level": l.get("level", "route")})
    problems = []
    for u in joined["unlinked"]:
        c = u["consumer"]
        if not (u.get("mismatch") or u["reason"].startswith("no matching route")):
            continue
        nid = _node_for(W, c["repo"], c)
        what = "%s %s" % (c.get("method") or "", c.get("raw") or c.get("path") or "")
        mm = re.match(r"method mismatch: sends (\w+), (\S+) accepts (.+)", u["reason"])
        text = ("Sends %s to %s, but that route only accepts %s." % (mm.group(1), c.get("raw"), mm.group(3))) if mm else \
            ("Calls %s, but %s serves no route that matches. Either the route is defined in a way Witness can't read "
             "(a gateway, Spring Data REST, a route table), or this call fails." % (what.strip(), u["service"][1]))
        problems.append({"node": nid, "text": text, "line": c["line"], "file": c["repo"] + "/" + c["file"],
                         "mismatch": bool(u.get("mismatch"))})
        if nid is not None:
            W.nodes[nid].setdefault("findings", []).append(
                {"severity": "high" if u.get("mismatch") else "medium", "text": text, "line": c["line"],
                 "detector": "contract"})
    W.stats["seconds"] = round(time.time() - t0, 2)
    return W, joined, contracts, problems, items


def to_data(W, contracts, joined, items):
    data = C.to_json(W, None, embed_sources=False)
    data["root"] = "workspace"
    data["edges"] = [[a, b, w] for (a, b), w in W.edges.items()]
    xs = {(c["a"], c["b"]) for c in contracts}
    for e in data["edges"]:
        if (e[0], e[1]) in xs:
            e.append(1)
    data["contracts"] = contracts
    data["services"] = [{"repo": s["repo"], "name": s["name"]} for s in joined["services"]]
    srcs, total = {}, 0
    for name, g, mf in items:
        if g is None:
            continue
        for p in g.files:
            t = C.read_text(os.path.join(g.root, p))
            if t is None or total + len(t) > 8_000_000:
                continue
            srcs[name + "/" + p] = t
            total += len(t)
    data["sources"] = srcs
    return data


def report(joined, contracts, problems):
    lines = [K.summary(joined)]
    if problems:
        lines.append("")
        lines.append("Calls that can't reach what they ask for (%d):" % len(problems))
        for p in problems:
            lines.append("  %s:%d  %s" % (p["file"], p["line"], p["text"]))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="witness-review workspace", description=__doc__.split("\n\n")[0])
    ap.add_argument("inputs", nargs="*", help="repository folders or published contracts.json files")
    ap.add_argument("--config", help="a JSON file: {\"repos\": [paths...]}")
    ap.add_argument("--out", default="witness-workspace.html")
    ap.add_argument("--json", help="also write the links and problems as JSON")
    a = ap.parse_args(argv)
    inputs = list(a.inputs)
    if a.config:
        with open(a.config) as fh:
            cfg = json.load(fh)
        base = os.path.dirname(os.path.abspath(a.config))
        inputs += [p if os.path.isabs(p) else os.path.join(base, p) for p in cfg.get("repos", [])]
    if not inputs:
        ap.error("give repository folders, contracts.json files or --config")
    W, joined, contracts, problems, items = build(inputs)
    print(report(joined, contracts, problems))
    data = to_data(W, contracts, joined, items)
    with open(a.out, "w") as fh:
        fh.write(C.render_html(data))
    print("\nmap: " + os.path.relpath(a.out) + "  (%d repositories, %s functions, %.1fs)"
          % (len(items), format(W.stats.get("functions", 0), ","), W.stats["seconds"]))
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"links": joined["links"], "unlinked": joined["unlinked"], "problems": problems,
                       "services": joined["services"]}, fh, indent=1, default=list)
    return 0


if __name__ == "__main__":
    sys.exit(main())
