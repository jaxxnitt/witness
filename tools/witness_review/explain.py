"""Plain-English explanations of code, written by Claude, for the code map.

Backends, in order:
  1. the Anthropic API, when the `anthropic` package is installed and a credential is set
     (ANTHROPIC_API_KEY, or a profile from `ant auth login`);
  2. the `claude` command (Claude Code), using whatever login it already has.
WITNESS_EXPLAIN=api|claude|off forces one. Every answer is cached in the user's cache folder (never the repository) by a hash of
the exact prompt, so a file is explained again only when it (or what it connects to) changes.
"""
import atexit
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

from . import tree as T

MODEL = os.environ.get("WITNESS_EXPLAIN_MODEL", "claude-opus-5-6")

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

LINES_TASK = """Annotate `{name}` in `{path}` line by line for a developer who wants to follow it without reading closely.

Return ONLY a JSON array, no prose before or after. Each item: {{"from": first line, "to": last line, "note": "..."}}.
Rules:
- Cover the code from top to bottom. Group lines that do one thing (usually 1-5 lines); give a block of trivial lines one short note.
- Each note is one plain-English sentence (at most ~20 words) saying what those lines do and why, not restating syntax.
- Say "bug?" or "risky:" at the start of a note when something looks wrong.
- Use the line numbers shown at the start of each line.{changed_note}

{numbered}"""

MAX_LINES = 600  # lines annotated per request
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
    # WITNESS_EXPLAIN_CACHE: a folder shared with another machine, for the split run (see answer_queue)
    # by default in the user's own cache folder, never in the repository: a pull request can commit files there and
    # plant answers that silence its own review
    from .codemap import _cache_dir as scans
    import hashlib
    d = os.environ.get("WITNESS_EXPLAIN_CACHE") or os.path.join(  # one folder per repository, as before
        os.path.dirname(scans()), "explain", hashlib.sha256(os.path.realpath(root).encode()).hexdigest()[:16])
    os.makedirs(d, exist_ok=True)
    ig = os.path.join(d, ".gitignore")
    if not os.path.exists(ig):  # cached answers never belong in the repository
        with open(ig, "w") as fh:
            fh.write("*\n")
    return d


PRICES = {"claude-fable-5-2": (8.0, 40.0), "claude-opus-5-6": (4.0, 20.0), "claude-sonnet-5-6": (2.0, 10.0),
          "claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}


def _ask_api(prompt, system=None, model=None, effort="low"):
    import anthropic
    client = anthropic.Anthropic()
    # Server-side fallback: if the model declines, the API reruns the request on a fallback model.
    def call(m):  # thinking is always on and counts toward max_tokens: leave room for the answer after it
        with client.beta.messages.stream(  # not create(): the client refuses to send a long answer's request without streaming
            model=m, max_tokens=8000 if effort == "low" else 32000, system=system or SYSTEM,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": effort},
            messages=[{"role": "user", "content": prompt}],
        ) as s:
            return s.get_final_message()
    m = model or MODEL
    try:
        r = call(m)
    except anthropic.BadRequestError as e:  # Opus 5.6 needs 30-day retention: a zero-retention org uses Opus 5.5
        if m != "claude-opus-5-6" or "retention" not in str(e).lower():
            raise
        r = call("claude-opus-5-5")
    u = r.usage
    pin, pout = PRICES.get(r.model, PRICES.get(model or MODEL, (4.0, 20.0)))  # $ per million tokens
    cost = (u.input_tokens * pin + u.output_tokens * pout + (u.cache_creation_input_tokens or 0) * pin * 1.25 +
            (u.cache_read_input_tokens or 0) * pin * 0.05) / 1e6
    if r.stop_reason == "refusal":
        SPENT[0] += cost  # an answer that can't be used is paid for all the same
        raise RuntimeError("the model declined to explain this code")
    text = "".join(b.text for b in r.content if b.type == "text").strip()
    if not text and r.stop_reason == "max_tokens":
        SPENT[0] += cost
        raise RuntimeError("the model ran out of tokens while thinking, before it answered")
    return text, round(cost, 4), r.model


@functools.lru_cache(maxsize=1)
def _empty():
    """An empty folder to ask from: the CLI reads instructions from the folder it starts in."""
    d = tempfile.mkdtemp(prefix="witness-ask-")
    atexit.register(shutil.rmtree, d, True)
    return d


@functools.lru_cache(maxsize=1)
def _alone():
    """Flags that keep the user's own Claude Code setup (hooks, MCP servers, plugins, CLAUDE.md) out of a review: it
    would change the answer, and the pull request's text must reach nothing but the model."""
    try:
        said = subprocess.run(["claude", "--help"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        said = ""
    out = [f for f in ("--safe-mode", "--strict-mcp-config", "--disable-slash-commands") if f in said]
    return out + (["--setting-sources", ""] if "--setting-sources" in said else [])


def _ask_claude(prompt, system=None, model=None, effort="low"):
    cmd = ["claude", "-p", "--tools", "", "--no-session-persistence", "--output-format", "json",
           "--effort", effort, "--system-prompt", system or SYSTEM] + _alone()
    if model or os.environ.get("WITNESS_EXPLAIN_MODEL"):
        cmd += ["--model", model or MODEL]
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=300,
                       cwd=_empty(), env=dict(os.environ, CLAUDE_CODE_DISABLE_CLAUDE_MDS="1"))
    try:
        out = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError((r.stderr or r.stdout or "claude gave no answer").strip()[:300])
    if out.get("is_error") or out.get("subtype", "success") != "success":
        raise RuntimeError(str(out.get("result") or out.get("subtype"))[:300])
    model = next(iter(out.get("modelUsage") or {}), "") if isinstance(out.get("modelUsage"), dict) else ""
    return (out.get("result") or "").strip(), round(out.get("total_cost_usd") or 0, 4), model


def _ask_local(prompt, system=None, model=None):
    """An open model served by Ollama on this machine (model "local:<name>"). Free; nothing leaves the machine."""
    import urllib.request
    host = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434")
    body = {"model": model[len("local:"):], "stream": False,
            "messages": [{"role": "system", "content": system or SYSTEM}, {"role": "user", "content": prompt}],
            "options": {"temperature": 0, "num_ctx": int(os.environ.get("WITNESS_LOCAL_CTX", "16384"))}}
    req = urllib.request.Request("http://%s/api/chat" % host, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        out = json.loads(r.read())
    return (out.get("message") or {}).get("content", "").strip(), 0.0, model


def _key(prompt, system, model, eff):
    seed = SYSTEM + "\0" + prompt if system is None and model is None else \
        system + "\0" + (model or "") + "\0" + prompt  # saved explanations keep their old key
    if eff != "low":
        seed = eff + "\0" + seed  # an answer at one effort is not reused for another
    return hashlib.sha256(seed.encode()).hexdigest()[:32]


_TMP = re.compile(r"""[^\s"'(<>]*?/((?:witness-[a-z]+(?:-[a-z]+)*-)|tmp)[a-z0-9_]{8}(?=[/\s"':),>]|$)""")
# inside it, one run's own folder and the temporary files the code made there, whatever their ending
_RUN = re.compile(r"(<(?:tmp)+>/run)[a-z0-9_]{8}\b|(<(?:tmp)+>[^\s\"'(<>]*/tmp)[a-z0-9_]{8}(?![a-z0-9_])|"
                  r"(/xcrun_db-)\w{8}\b")  # the last: macOS's own, named in what git prints there
_ADDR = re.compile(r"\b0x[0-9a-fA-F]{6,}\b")


def _stable(prompt, root):
    """The prompt without what changes from one run to the next: temporary folders, memory addresses, this machine's
    path to the repository. The same question then has the same cache key every run (a split run converges), and no
    local path is sent to the model."""
    for r in sorted({os.path.realpath(root), os.path.abspath(root)}, key=len, reverse=True):
        if len(r) > 1:
            prompt = prompt.replace(r + os.sep, "")
    prompt = _TMP.sub(lambda m: "<%stmp>" % m.group(1), prompt)
    for _ in "ab":  # the folder, then a file in it
        prompt = _RUN.sub(lambda m: m.group(m.lastindex), prompt)
    return _ADDR.sub("0x…", prompt)


SPENT = [0.0]  # dollars this process has paid for fresh answers (saved answers are free)


def paid(asked):
    """What the review says it cost: what this run spent on new answers. In a split run another machine pays, so there
    it is what the answers cost (asked)."""
    return asked if os.environ.get("WITNESS_EXPLAIN", "").lower() == "queue" else round(SPENT[0], 4)


def cap():
    """The most one run may spend on the model, in dollars (WITNESS_MAX_COST, default 2; 0 for no limit)."""
    try:
        return float(os.environ.get("WITNESS_MAX_COST", "2"))
    except ValueError:
        return 2.0


def ask(root, prompt, refresh=False, saved_only=False, system=None, model=None, effort=None):
    """{"text", "cost", "model", "cached", "seconds"} or {"error"}; with saved_only, {"none": True} when nothing is saved."""
    eff = effort or os.environ.get("WITNESS_EXPLAIN_EFFORT", "low")
    from . import configs
    from .detectors import hide, marker, HIDDEN
    prompt = hide(_stable(prompt, root))
    if HIDDEN in prompt:
        prompt += "\n\n(%s N]: a secret in the code, replaced before it was sent to you. Judge the code as if the real value " \
                  "stood there, and never write the marker in code.)" % HIDDEN
    key = _key(prompt, system, model, eff)
    path = os.path.join(_cache_dir(root), key + ".json")
    if not refresh and os.path.exists(path):
        with open(path) as fh:
            d = json.load(fh)
        d["cached"] = True
        return d
    if saved_only:
        return {"none": True}
    if os.environ.get("WITNESS_EXPLAIN", "").lower() == "queue":
        # split run: this machine has no model access (a sandbox running untrusted code). Leave the question for
        # `witness-review answer-queue` on a machine that has it; the next run here reads the answer from the cache.
        q = os.path.join(_cache_dir(root), "queue")
        os.makedirs(q, exist_ok=True)
        T.share(q, key + ".json", json.dumps({"prompt": prompt, "system": system, "model": model, "effort": eff}))
        return {"error": "question queued for the model (split run)"}
    b = "local" if (model or "").startswith("local:") else backend()
    if b is None:
        return {"error": "No AI available. Install Claude Code (the `claude` command) and sign in, "
                         "or `pip install anthropic` and run `ant auth login` (or set ANTHROPIC_API_KEY)."}
    if 0 < cap() <= SPENT[0]:  # a hard stop: every stage already copes with an answer that didn't come
        return {"error": "this run's AI budget ($%.2f, WITNESS_MAX_COST) is used up" % cap()}
    t0 = time.time()
    try:
        text, cost, model = _ask_local(prompt, system, model) if b == "local" else \
            _ask_api(prompt, system, model, eff) if b == "api" else _ask_claude(prompt, system, model, eff)
    except subprocess.TimeoutExpired:
        return {"error": "Claude took too long to answer."}
    except Exception as e:  # noqa: BLE001 - shown to the user as is
        return {"error": "Could not get an explanation: %s" % e}
    text = configs.known(text, marker(text))  # the answer is saved and quoted
    d = {"text": text, "cost": cost, "model": model, "backend": b, "seconds": round(time.time() - t0, 1),
         "created": time.strftime("%Y-%m-%d %H:%M")}
    T.share(os.path.dirname(path), os.path.basename(path), json.dumps(d))
    SPENT[0] += cost or 0
    d["cached"] = False
    return d


QUEUE_MAX_CHARS = 400_000


def answer_queue(cache, limit=200, budget=None, log=print):
    """Answer the questions a split run queued in CACHE/queue, writing each answer where `ask` looks for it.
    Runs no code from the queue: each question is sent as text to the model with no tools, so a question written by
    untrusted code can at most spend model time, which `limit` and `budget` cap. Returns (answered, cost)."""
    q = os.path.join(cache, "queue")
    if os.path.islink(q):  # its files are read, and removed once answered
        raise RuntimeError("%s is a link, not a folder" % q)
    names = sorted(f for f in os.listdir(q) if f.endswith(".json")) if os.path.isdir(q) else []
    done, spent = 0, 0.0
    b = backend()
    if b is None:
        raise RuntimeError("no model access here: install Claude Code and sign in, or set ANTHROPIC_API_KEY")
    for name in names:
        if done >= limit or (budget is not None and spent >= budget):
            log("witness: stopped at the limit (%d answered, $%.2f)" % (done, spent))
            break
        src = os.path.join(q, name)
        try:
            with open(src) as fh:
                r = json.load(fh)
            prompt, system, model, eff = r["prompt"], r.get("system"), r.get("model"), r.get("effort") or "low"
            ok = isinstance(prompt, str) and len(prompt) <= QUEUE_MAX_CHARS and \
                all(x is None or isinstance(x, str) for x in (system, model)) and \
                eff in ("low", "medium", "high", "xhigh", "max") and (system or "").__len__() <= QUEUE_MAX_CHARS
        except (ValueError, KeyError, OSError, TypeError):
            ok = False
        key = name[:-5]
        if not ok or _key(prompt, system, model, eff) != key:  # a file named for one question holding another
            log("witness: skipped %s (not a well-formed question)" % name)
            os.remove(src)
            continue
        if model and model.startswith("local:"):
            model = None
        t0 = time.time()
        try:
            text, cost, used = _ask_api(prompt, system, model, eff) if b == "api" else \
                _ask_claude(prompt, system, model, eff)
        except Exception as e:  # noqa: BLE001 - left in the queue; the next pass retries it
            log("witness: %s: %s" % (name, str(e)[:200]))
            continue
        T.share(cache, key + ".json", json.dumps({
            "text": text, "cost": cost, "model": used, "backend": b, "seconds": round(time.time() - t0, 1),
            "created": time.strftime("%Y-%m-%d %H:%M")}))
        os.remove(src)
        done += 1
        spent += cost or 0
    return done, round(spent, 4)


def answer_queue_main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="witness-review answer-queue", description="Answer the model questions a "
                                 "split run left in CACHE/queue (run it where you have model access).")
    ap.add_argument("cache", help="the folder given to the split run as WITNESS_EXPLAIN_CACHE")
    ap.add_argument("--limit", type=int, default=200, help="most questions to answer in this pass")
    ap.add_argument("--budget", type=float, help="stop once this many dollars are spent")
    a = ap.parse_args(argv)
    n, cost = answer_queue(a.cache, a.limit, a.budget)
    left = len([f for f in os.listdir(os.path.join(a.cache, "queue")) if f.endswith(".json")]) \
        if os.path.isdir(os.path.join(a.cache, "queue")) else 0
    print(json.dumps({"answered": n, "cost": cost, "left": left}))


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


def lines_prompt(data, nid):
    """(prompt, first line, last line) for a line-by-line annotation of a function, class or file."""
    nodes = data["nodes"]
    n = nodes[nid]
    src = (data.get("sources") or {}).get(n.get("path")) or ""
    lines = src.splitlines()
    first, last = (n.get("line", 1), n.get("end", len(lines))) if n["kind"] in ("fn", "class") else (1, len(lines))
    last = min(last, first + MAX_LINES - 1, len(lines))
    if not lines or first > last:
        return None, first, last
    changed = set()
    for x in nodes:
        if x.get("path") == n["path"] and x["kind"] == "file":
            changed = set(x.get("added") or (range(1, len(lines) + 1) if x.get("status") == "A" else []))
    marked = [i for i in range(first, last + 1) if i in changed]
    note = ("\n- Lines marked with * were changed in the code change under review; say what each changed group "
            "does now.") if marked and len(marked) < (last - first + 1) else ""
    numbered = "\n".join("%s%d| %s" % ("*" if i in changed and note else "", i, lines[i - 1])
                          for i in range(first, last + 1))
    return LINES_TASK.format(name=n.get("qual") or n["name"], path=n["path"], changed_note=note,
                             numbered=numbered), first, last


def parse_notes(text, first, last):
    """The JSON array of notes from Claude's answer, cleaned: in range, in order, no overlaps."""
    import re
    m = re.search(r"\[.*\]", text or "", re.S)
    if not m:
        return None
    try:
        raw = json.loads(m.group(0))
    except ValueError:
        return None
    out, prev = [], first - 1
    for it in raw if isinstance(raw, list) else []:
        try:
            a, b, t = int(it["from"]), int(it.get("to", it["from"])), str(it["note"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        a, b = max(a, first, prev + 1), min(max(a, b), last)
        if a > b or not t:
            continue
        out.append({"from": a, "to": b, "note": t})
        prev = b
    return out or None


def explain_lines(root, data, nid, refresh=False):
    prompt, first, last = lines_prompt(data, nid)
    if prompt is None:
        return {"error": "No source to annotate."}
    r = ask(root, prompt, refresh)
    if r.get("error"):
        return r
    notes = parse_notes(r.get("text"), first, last)
    if notes is None:
        return {"error": "Claude's answer could not be read as line notes. Press Redo to ask again."}
    total = last - first + 1
    out = {k: v for k, v in r.items() if k != "text"}
    out.update(notes=notes, first=first, last=last, truncated=total >= MAX_LINES)
    return out
