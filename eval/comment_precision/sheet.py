"""Turn results.json into the blind labelling sheet PROTOCOL.md describes.
Writes labels.html (open it in a browser; labels are kept as you go and exported as JSON) and key.json (which item
came from which reviewer; don't open it until labelling is done).
Usage: python eval/comment_precision/sheet.py WORK_DIR"""
import json
import os
import random
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def code_near(work, rec, path, line, commit=None):
    if not path or not line:
        return ""
    d = os.path.join(work, rec["repo"].replace("/", "__") + "-%d" % rec["number"])
    r = subprocess.run(["git", "-C", d, "show", "%s:%s" % (commit or rec["head"], path)], capture_output=True, text=True)
    lines = r.stdout.split("\n")
    lo, hi = max(0, line - 6), min(len(lines), line + 5)
    return "\n".join("%5d  %s" % (k + 1, lines[k]) for k in range(lo, hi))


def clean(text):
    """Remove reviewer names and bot markup so the labeller can't tell which reviewer wrote an item."""
    t = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    t = re.sub(r"<details>\s*<summary>(?:(?!</summary>).)*?(Prompt to fix|Review info|Run configuration)(?:(?!</details>).)*?</details>", "", t, flags=re.S | re.I)
    t = re.sub(r"<details>\s*<summary>(?:(?!</summary>).)*Prompt to fix.*", "", t, flags=re.S | re.I)
    t = re.sub(r"<picture>.*?</picture>|<img[^>]*>", "", t, flags=re.S)
    t = re.sub(r"</?(details|summary|dl|dd|dt|br|sub|h6|div|p|ol|ul|li)[^>]*>", "", t)
    t = re.sub(r"(?i)coderabbit(ai)?(\[bot\])?|\bwitness\b(?!-)", "the reviewer", t)
    t = re.sub(r"✅ Addressed in commit \w+", "", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def items(results, work):
    out = []
    for rec in results:
        if rec.get("error"):
            continue
        for c in rec.get("inline", []):
            out.append(("witness", rec, c["path"], c["line"], re.sub(r"\n*<!-- witness:.*?-->", "", c["body"]), None))
        summary = rec.get("summary", "")
        if "**To make this pull request easier to trust:**" in summary:
            for ln in summary.split("**To make this pull request easier to trust:**", 1)[1].split("\n"):
                if ln.startswith("- "):
                    out.append(("witness-guidance", rec, None, None, ln[2:], None))
        for b in rec.get("bots", []):
            if b["kind"] == "review" and "Actionable comments" in b["text"]:
                continue  # an index of the bot's own inline comments, already items
            out.append((b["by"], rec, b["file"], b["line"], b["text"], b.get("commit")))
    random.Random(20261218).shuffle(out)
    rows, key = [], {}
    for n, (src, rec, path, line, text, commit) in enumerate(out, 1):
        key[n] = {"source": src, "url": rec["url"]}
        # a comment written on an earlier commit is judged as of that commit: a later push may have fixed what it found
        early = commit and commit != rec["head"]
        rows.append({"id": n, "url": rec["url"], "files": rec["url"] + "/files", "path": path, "line": line,
                     "code": code_near(work, rec, path, line, commit if early else None),
                     "text": ("[Written on commit %s, before the final version: judge it as of that commit.]\n\n" %
                              commit[:10] if early else "") + clean(text), "commit": commit if early else None})
    return rows, key


PAGE = """<!doctype html><meta charset="utf-8"><title>Label review comments</title>
<style>body{font:15px system-ui;max-width:980px;margin:24px auto;padding:0 16px;color:#222}
.item{border:1px solid #ddd;border-radius:8px;padding:14px;margin:14px 0}.done{border-color:#7c7}
pre{background:#f6f8fa;padding:8px;overflow:auto;font-size:12px}.text{white-space:pre-wrap;background:#fffbe6;padding:8px}
button{margin:4px 6px 0 0;padding:6px 12px;border:1px solid #bbb;border-radius:6px;background:#fff;cursor:pointer}
button.on{background:#2d6cdf;color:#fff;border-color:#2d6cdf}#bar{position:sticky;top:0;background:#fff;padding:8px 0;border-bottom:1px solid #eee}
textarea{width:100%;height:36px}</style>
<div id="bar">Labeller: <input id="who" placeholder="your name"> <b id="count"></b>
<button onclick="exp()">Export labels</button></div>
<p><b>True</b>: every factual statement in the comment is correct for this pull request. <b>Useful</b>: a careful
reviewer of this pull request would want to read it before merging. Open the pull request link when unsure.</p>
<div id="list"></div>
<script>
const ITEMS = __ITEMS__;
const KEY = "witness-labels-v1";
let L = JSON.parse(localStorage.getItem(KEY) || "{}");
function esc(s){return (s||"").replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]))}
function render(){
  document.getElementById("list").innerHTML = ITEMS.map(it => {
    const l = L[it.id] || {};
    const b = (f,v,t) => `<button class="${l[f]===v?'on':''}" onclick="set(${it.id},'${f}','${v}')">${t}</button>`;
    return `<div class="item ${l.truth&&l.use?'done':''}"><b>#${it.id}</b> <a href="${it.url}" target="_blank">${esc(it.url)}</a>
      ${it.path?` · <a href="${it.files}" target="_blank">${esc(it.path)}:${it.line||''}</a>`:''}
      ${it.code?`<pre>${esc(it.code)}</pre>`:''}<div class="text">${esc(it.text)}</div>
      ${b('truth','true','True')}${b('truth','false','False')}${b('truth','unsure','Can\\'t tell')} &nbsp;
      ${b('use','useful','Useful')}${b('use','noise','Noise')}
      <textarea placeholder="note (optional)" onchange="note(${it.id},this.value)">${esc(l.note||'')}</textarea></div>`;
  }).join("");
  document.getElementById("count").textContent = Object.values(L).filter(l=>l.truth&&l.use).length + " / " + ITEMS.length + " labelled";
}
function save(){localStorage.setItem(KEY, JSON.stringify(L)); render()}
function set(id,f,v){(L[id]=L[id]||{})[f]=v; save()}
function note(id,v){(L[id]=L[id]||{}).note=v; localStorage.setItem(KEY, JSON.stringify(L))}
function exp(){const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([JSON.stringify({labeller:document.getElementById("who").value,labels:L},null,1)],{type:"application/json"}));
  a.download="labels-"+(document.getElementById("who").value||"me")+".json";a.click()}
render();
</script>"""


def main():
    work = sys.argv[1]
    results = json.load(open(os.path.join(HERE, "results.json")))["results"]
    rows, key = items(results, work)
    open(os.path.join(HERE, "labels.html"), "w").write(PAGE.replace("__ITEMS__", json.dumps(rows).replace("</", "<\\/")))
    json.dump(key, open(os.path.join(HERE, "key.json"), "w"), indent=1)
    print("%d items from %d pull requests" % (len(rows), len({k["url"] for k in key.values()})))


if __name__ == "__main__":
    main()
