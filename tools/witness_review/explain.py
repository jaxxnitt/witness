"""Plain-English explanations of code, written by Claude, for the code map.

Backends, in order:
  1. the Anthropic API, when the `anthropic` package is installed and a credential is set
     (ANTHROPIC_API_KEY, or a profile from `ant auth login`);
  2. the `claude` command (Claude Code), using whatever login it already has.
WITNESS_EXPLAIN=api|claude|off forces one. Every answer is cached under .witness/explain/ by a hash of
the exact prompt, so a file is explained again only when it (or what it connects to) changes.
"""
import hashlib
import json
import os
import shutil
import subprocess
import time

MODEL = os.environ.get("WITNESS_EXPLAIN_MODEL", "claude-opus-5-5")

SYSTEM = """You explain code to a developer who has not read it and does not want to.
Write plain English, short sentences, no filler, no praise. Never paste code back; name functions in backticks.
Say what the code is FOR before how it works. If something looks wrong, risky or surprising, say so plainly.
Use only what is given; if you cannot tell, say what you cannot tell."""

FILE_TASK = """Explain the file `{path}`.

Format (markdown, keep each part short):
**What it's for:** one or two sentences.
**How it works:** 3-6 bullets, each naming the key function or class and what it does.
**Connections:** one or two sentences on what it relies on and what relies on it (use the lists below).
**Watch out:** only if something looks risky or surprising; otherwise leave this line out.

Other files it uses: {uses}
Files that use it: {used_by}

```
{source}
```"""

FOLDER_TASK = """Explain the folder `{path}` in a codebase: what this part of the system is for and how its files divide the work.

Format (markdown): **What it's for:** one or two sentences. Then up to 8 bullets, one per important file, saying its job.
Use the file names and their functions below.

{listing}"""

FUNC_TASK = """Explain `{name}` in `{path}`.

Format (markdown): **What it does:** one or two sentences. **How:** up to 4 bullets. **Watch out:** only if something looks risky.

Called by: {callers}
Calls: {calls}

```
{source}
```"""

CHANGE_TASK = """A code change touched `{name}` in `{path}` ({status}). Explain the change for the reviewer.

Format (markdown, short):
**What changed:** in plain words, what the code does differently now (not a line-by-line diff).
**Why it matters:** what behaviour this affects, given its callers.
**What could break:** concrete risks; name callers or inputs. Say "nothing obvious" if so.
**Check before merging:** one to three specific things to verify.
{findings_note}
Callers: {callers}
Tests that reach it: {tests}

Diff (lines starting with - were removed, + were added):
```
{diff}
```"""

FINDINGS_NOTE = """**Witness's warnings:** for each warning below, say in one line whether it looks like a real problem here, and why.
Warnings: {findings}
"""

MAX_SOURCE = 60_000  # characters of code sent per request


def backend():
    forced = os.environ.get("WITNESS_EXPLAIN", "").lower()
    if forced == "off":
        return None
    if forced in ("", "api"):
        try:
            import anthropic  # noqa: F401
            if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or \
                    os.path.isdir(os.path.expanduser("~/.config/anthropic")) or forced == "api":
                return "api"
        except ImportError:
            if forced == "api":
                return None
    if forced in ("", "claude") and shutil.which("claude"):
        return "claude"
    return None


def _cache_dir(root):
    d = os.path.join(root, ".witness", "explain")
    os.makedirs(d, exist_ok=True)
    ig = os.path.join(d, ".gitignore")
    if not os.path.exists(ig):  # cached answers never belong in the repository
        with open(ig, "w") as fh:
            fh.write("*\n")
    return d


def _ask_api(prompt):
    import anthropic
    client = anthropic.Anthropic()
    # Server-side fallback: if the model declines, the API reruns the request on a fallback model.
    r = client.beta.messages.create(
        model=MODEL, max_tokens=4000, system=SYSTEM,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": prompt}],
    )
    if r.stop_reason == "refusal":
        raise RuntimeError("the model declined to explain this code")
    text = "".join(b.text for b in r.content if b.type == "text").strip()
    u = r.usage
    cost = (u.input_tokens * 4 + u.output_tokens * 20) / 1e6
    return text, round(cost, 4), r.model


def _ask_claude(prompt):
    cmd = ["claude", "-p", "--tools", "", "--no-session-persistence", "--output-format", "json",
           "--effort", os.environ.get("WITNESS_EXPLAIN_EFFORT", "low"), "--system-prompt", SYSTEM]
    if os.environ.get("WITNESS_EXPLAIN_MODEL"):
        cmd += ["--model", MODEL]
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=300,
                       cwd=os.path.expanduser("~"))
    try:
        out = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError((r.stderr or r.stdout or "claude gave no answer").strip()[:300])
    if out.get("is_error") or out.get("subtype", "success") != "success":
        raise RuntimeError(str(out.get("result") or out.get("subtype"))[:300])
    model = next(iter(out.get("modelUsage") or {}), "") if isinstance(out.get("modelUsage"), dict) else ""
    return (out.get("result") or "").strip(), round(out.get("total_cost_usd") or 0, 4), model


def ask(root, prompt, refresh=False):
    """{"text", "cost", "model", "cached", "seconds"} or {"error"}."""
    key = hashlib.sha256((SYSTEM + "\0" + prompt).encode()).hexdigest()[:32]
    path = os.path.join(_cache_dir(root), key + ".json")
    if not refresh and os.path.exists(path):
        with open(path) as fh:
            d = json.load(fh)
        d["cached"] = True
        return d
    b = backend()
    if b is None:
        return {"error": "No AI available. Install Claude Code (the `claude` command) and sign in, "
                         "or `pip install anthropic` and run `ant auth login` (or set ANTHROPIC_API_KEY)."}
    t0 = time.time()
    try:
        text, cost, model = _ask_api(prompt) if b == "api" else _ask_claude(prompt)
    except subprocess.TimeoutExpired:
        return {"error": "Claude took too long to answer."}
    except Exception as e:  # noqa: BLE001 - shown to the user as is
        return {"error": "Could not get an explanation: %s" % e}
    d = {"text": text, "cost": cost, "model": model, "backend": b, "seconds": round(time.time() - t0, 1),
         "created": time.strftime("%Y-%m-%d %H:%M")}
    with open(path, "w") as fh:
        json.dump(d, fh)
    d["cached"] = False
    return d


# ---- prompts built from the code map -----------------------------------------------------------

def _names(nodes, ids, limit=25):
    seen = []
    for i in ids:
        n = nodes[i]
        s = n["path"] if n["kind"] == "file" else "%s (%s)" % (n.get("qual") or n["name"], n.get("path", ""))
        if s not in seen:
            seen.append(s)
    more = len(seen) - limit
    return ", ".join(seen[:limit]) + (" and %d more" % more if more > 0 else "") if seen else "none found"


def _subtree(nodes, kids, nid):
    out, stack = [], [nid]
    while stack:
        x = stack.pop()
        out.append(x)
        stack += kids.get(x, [])
    return set(out)


def prompt_for(data, nid, mode="auto"):
    """Build the prompt for one node of a code map (as made by codemap.to_json)."""
    nodes = data["nodes"]
    n = nodes[nid]
    kids = {}
    for x in nodes:
        if x.get("parent") is not None:
            kids.setdefault(x["parent"], []).append(x["id"])
    inside = _subtree(nodes, kids, nid)
    srcs = data.get("sources") or {}
    file_of = lambda i: nodes[i]["path"] if nodes[i].get("path") else None  # noqa: E731

    def related(direction):
        out = []
        for a, b, _w in data["edges"]:
            if direction == "uses" and a in inside and b not in inside:
                out.append(b)
            if direction == "used_by" and b in inside and a not in inside:
                out.append(a)
        return out

    if mode == "change" or (mode == "auto" and n.get("status") and n["kind"] == "fn"):
        fnote = ""
        fs = n.get("findings") or []
        if fs:
            fnote = FINDINGS_NOTE.format(findings="; ".join("line %s: %s" % (f["line"], f["text"]) for f in fs))
        return CHANGE_TASK.format(
            name=n.get("qual") or n["name"], path=n.get("path"),
            status={"A": "new", "M": "changed", "D": "deleted"}.get(n.get("status"), "changed"),
            findings_note=fnote, callers=_names(nodes, n.get("callers") or []),
            tests=_names(nodes, n.get("reachedBy") or [], 10),
            diff="\n".join(n.get("diff") or [])[:MAX_SOURCE])
    if n["kind"] in ("fn", "class"):
        lines = (srcs.get(n["path"]) or "").splitlines()
        return FUNC_TASK.format(name=n.get("qual") or n["name"], path=n["path"],
                                callers=_names(nodes, related("used_by")), calls=_names(nodes, related("uses")),
                                source="\n".join(lines[n["line"] - 1:n["end"]])[:MAX_SOURCE])
    if n["kind"] == "file":
        files = lambda ids: sorted({f for f in (file_of(i) for i in ids) if f and f != n["path"]})  # noqa: E731
        src = srcs.get(n["path"]) or ""
        if len(src) > MAX_SOURCE:
            src = src[:MAX_SOURCE] + "\n… (file continues; %d more characters not shown)" % (len(src) - MAX_SOURCE)
        return FILE_TASK.format(path=n["path"], uses=", ".join(files(related("uses"))[:30]) or "none found",
                                used_by=", ".join(files(related("used_by"))[:30]) or "none found", source=src)
    # folder: file names with their functions
    rows = []
    for i in sorted(inside, key=lambda i: nodes[i].get("path") or ""):
        x = nodes[i]
        if x["kind"] == "file":
            fns = [nodes[j]["name"] for j in kids.get(i, []) if nodes[j]["kind"] in ("fn", "class")][:15]
            rows.append("- %s (%s lines): %s" % (x["path"], x.get("loc", 0), ", ".join(fns) or "no functions"))
    return FOLDER_TASK.format(path=n.get("path") or data.get("root"), listing="\n".join(rows[:150]))
