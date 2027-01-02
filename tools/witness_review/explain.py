"""Plain-English explanations of code, written by Claude, for the code map.

Backends, in order:
  1. the Anthropic API, when the `anthropic` package is installed and a credential is set
     (ANTHROPIC_API_KEY, or a profile from `ant auth login`);
  2. the `claude` command (Claude Code), using whatever login it already has;
  3. another service whose key was passed to the Action, or is set with WITNESS_EXPLAIN=key (services.py).
WITNESS_EXPLAIN=api|claude|key|off forces one. Every answer is cached in the user's cache folder (never the repository) by a hash of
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

from . import services
from . import tree as T
from .sandbox import OutOfTime, left

MODEL = "claude-opus-5-6"

SYSTEM = "You are an expert software engineer. Use only what is given; if you cannot tell, say so."


def backend():
    forced = os.environ.get("WITNESS_EXPLAIN", "").lower()
    services.WHY[0] = ""
    if forced == "off":
        return None
    if not forced and os.environ.get("WITNESS_API_URL", "").strip():
        return "key" if services.ready() else None  # set for Witness and nothing else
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
    # last, so that it never takes over from a Claude login; and only when asked for, or passed to the Action: a key can be there for something else
    if (forced == "key" or not forced and os.environ.get("WITNESS_KEY_PASSED")) and services.ready():
        return "key"
    return None


def reviewer(b, model):
    """Who gets the questions, and which model answers them, as shown to the user."""
    return (services.service()[0], services.model(model)) if b == "key" else ("Anthropic", model)


def _cache_dir(root):
    # WITNESS_EXPLAIN_CACHE: a folder shared with another machine, for the split run (see answer_queue)
    # by default in the user's own cache folder, never in the repository: a pull request can commit files there and
    # plant answers that silence its own review
    from .codemap import _cache_dir as scans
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


CUT = "\n\n<<<the question goes on>>>\n\n"  # a question that starts like the last one, up to here: the model's service has read that part, at a fraction of its price


def _parts(prompt):
    """A prompt as the messages API takes it, in the parts that CUT makes of it. The first is marked to be kept: other questions start with it."""
    parts = [{"type": "text", "text": t} for t in prompt.split(CUT) if t.strip()]
    if len(parts) > 1:
        parts[0]["cache_control"] = {"type": "ephemeral"}
    return parts


def _ask_api(prompt, system=None, model=None, effort="low"):
    import anthropic
    # Server-side fallback: if the model declines, the API reruns the request on a fallback model.
    def call(m, tries=3):  # each try gets what time is left: the client's own retries would each take the whole limit
        client = anthropic.Anthropic(timeout=left(300), max_retries=0)
        try:
            return once(client, m)
        except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError):
            if tries < 2:
                raise
        time.sleep(left(4 if tries == 3 else 15))
        return call(m, tries - 1)

    def once(client, m):  # thinking is always on and counts toward max_tokens: leave room for the answer after it
        with client.beta.messages.stream(  # not create(): the client refuses to send a long answer's request without streaming
            model=m, max_tokens=8000 if effort == "low" else 32000, system=system or SYSTEM,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": effort},
            messages=[{"role": "user", "content": parts}],
        ) as s:
            for _ in s:
                left(1)  # the client's own limit counts from one part of the answer to the next
            return s.get_final_message()
    m, parts = model or MODEL, _parts(prompt)
    if len(parts) > 1:  # the next question goes on from here
        parts[-1]["cache_control"] = {"type": "ephemeral"}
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
    cmd = ["claude", "-p", "--tools", "", "--no-session-persistence", "--output-format", "stream-json" if CUT in prompt else "json",
           "--effort", effort, "--system-prompt", system or SYSTEM] + _alone()
    if model:
        cmd += ["--model", model or MODEL]
    if CUT in prompt:
        cmd += ["--input-format", "stream-json", "--verbose"]
        prompt = json.dumps({"type": "user", "message": {"role": "user", "content": _parts(prompt)}}) + "\n"
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=left(300),
                       cwd=_empty(), env=dict(os.environ, CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", FORCE_PROMPT_CACHING_5M="1"))
    try:
        out = json.loads(r.stdout if "--verbose" not in cmd else next(x for x in r.stdout.splitlines()[::-1] if '"result"' in x))
    except (ValueError, StopIteration):
        raise RuntimeError(services.keyless(r.stderr or r.stdout or "claude gave no answer").strip()[:300])
    if out.get("is_error") or out.get("subtype", "success") != "success":
        raise RuntimeError(services.keyless(str(out.get("result") or out.get("subtype")))[:300])
    model = next(iter(out.get("modelUsage") or {}), "") if isinstance(out.get("modelUsage"), dict) else ""
    return (out.get("result") or "").strip(), round(out.get("total_cost_usd") or 0, 4), model


def _ask_service(prompt, system=None, model=None, effort="low"):
    text, cost, model, why = services.ask(prompt.replace(CUT, "\n\n"), system or SYSTEM, model, effort)
    if not text:
        SPENT[0] += cost  # as in _ask_api
        raise RuntimeError("the model gave no answer (%s)" % (why or "it was empty"))
    return text, cost, model


def _put(b, *question):
    return {"api": _ask_api, "key": _ask_service}.get(b, _ask_claude)(*question)


def _key(prompt, system, model, eff):
    seed = SYSTEM + "\0" + prompt if system is None and model is None else \
        (system or "") + "\0" + (model or "") + "\0" + prompt  # saved explanations keep their old key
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
STOPPED = [False]  # whether a question wasn't asked for its cost


def paid(asked):
    """What the review says it cost: what this run spent on new answers. In a split run another machine pays, so there
    it is what the answers cost (asked)."""
    return asked if os.environ.get("WITNESS_EXPLAIN", "").lower() == "queue" else round(SPENT[0], 4)


def cap(name="WITNESS_MAX_COST", usual=2.0):
    """The most one run may spend on the model, in dollars (0 for no limit), or another setting that is a number."""
    try:
        return float(os.environ.get(name, usual))
    except ValueError:
        return usual


def ask(root, prompt, refresh=False, saved_only=False, system=None, model=None, effort=None, extra=False):
    """{"text", "cost", "model", "cached", "seconds"} or {"error"}; with saved_only, {"none": True} when nothing is saved. `extra`: a
    question the review is whole without."""
    eff = effort or "low"
    from . import configs
    from .detectors import hide, marker, HIDDEN
    if os.environ.get("WITNESS_EXPLAIN", "").lower() != "queue" and backend() == "key":
        model = services.model(model)  # in the key of the saved answer too: another service's answer is not this one's
    prompt = hide(_stable(prompt, root))
    if HIDDEN in prompt:
        prompt += "\n\n(%s N]: a secret in the code, replaced before it was sent to you. Judge the code as if the real value " \
                  "stood there, and never write the marker in code.)" % HIDDEN
    key = _key(prompt, system, model, eff)
    path = os.path.join(_cache_dir(root), key + ".json")
    if not refresh and os.path.exists(path):
        with open(path) as fh:
            d = json.load(fh)
        d.update(cached=True, saved=path)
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
    b = backend()
    if b is None:
        return {"error": "No AI available. %s" % services.WHY[0] if services.WHY[0] else "No AI available. Install Claude Code (the `claude` command) and sign in, "
                         "or `pip install anthropic` and run `ant auth login` (or set ANTHROPIC_API_KEY)."}
    pin, pout = services.price(model) if b == "key" else PRICES.get(model or MODEL, (4.0, 20.0))
    least = (len(prompt) + len(system or "")) / 4 * pin / 1e6 + 300 * pout / 1e6  # an answer of a few lines
    if 0 < cap() <= SPENT[0] + least:  # a hard stop: every stage already copes with an answer that didn't come
        STOPPED[0] = STOPPED[0] or not extra
        return {"error": "this run's AI budget ($%.2f, WITNESS_MAX_COST) is used up%s" % (
            cap(), "" if cap() <= SPENT[0] else ": the next question costs at least $%.2f more" % least)}
    t0 = time.time()
    likely = least + (4000 if eff == "high" else 700) * pout / 1e6
    SPENT[0] += likely  # questions asked side by side see each other
    try:
        text, cost, model = _put(b, prompt, system, model, eff)
    except (subprocess.TimeoutExpired, OutOfTime):
        return {"error": "The model took too long to answer."}
    except Exception as e:  # noqa: BLE001 - shown to the user as is
        return {"error": "Could not get an explanation: %s" % services.keyless(str(e))}
    finally:
        SPENT[0] -= likely
    text = configs.known(text, marker(text))  # the answer is saved and quoted
    d = {"text": text, "cost": cost, "model": model, "backend": b, "seconds": round(time.time() - t0, 1),
         "created": time.strftime("%Y-%m-%d %H:%M")}
    T.share(os.path.dirname(path), os.path.basename(path), json.dumps(d))
    SPENT[0] += cost or 0
    d.update(cached=False, saved=path)
    return d


def forget(answer):
    """Drops a saved answer that can't be used: the next run asks again."""
    if answer.get("saved") and os.path.exists(answer["saved"]):
        os.remove(answer["saved"])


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
        raise RuntimeError("no model access here: " + services.WHY[0] if services.WHY[0] else "no model access here: install Claude Code and sign in, or set ANTHROPIC_API_KEY")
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
                isinstance(system, str) and (model is None or isinstance(model, str)) and \
                eff in ("low", "medium", "high", "xhigh", "max") and len(system) <= QUEUE_MAX_CHARS
        except (ValueError, KeyError, OSError, TypeError):
            ok = False
        key = name[:-5]
        if not ok or _key(prompt, system, model, eff) != key:  # a file named for one question holding another
            log("witness: skipped %s (not a well-formed question)" % name)
            os.remove(src)
            continue
        t0 = time.time()
        try:
            text, cost, used = _put(b, prompt, system, model, eff)
        except Exception as e:  # noqa: BLE001 - left in the queue; the next pass retries it
            log("witness: %s: %s" % (name, services.keyless(str(e))[:200]))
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


