"""What Witness reads off a line or a function without running it: whether it talks to something outside the program, and what a function
takes, gives back and raises."""
import re
from collections import defaultdict

IO = [
    ("database", re.compile(
        r"cursor\.execute|\bsession\.(query|add|commit|execute)\b|\.objects\.(filter|get|all|create|exclude)\b|"
        r"\b(SELECT\s+[\w*]|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b|\bdb\.(Query|Exec|QueryRow|Begin)\b|"
        r"sql\.Open\(|EntityManager|JdbcTemplate|\.findBy\w*\(|\.findAll\(|\.saveAndFlush\(|mongoose\.|"
        r"\.aggregate\(\[|\bDbContext\b|SaveChanges(Async)?\(|\bredis\.|\bprisma\.|\.collection\(['\"]|"
        r"sqlalchemy|psycopg|pymongo|\bgorm\.|\.Preload\(")),
    ("network", re.compile(
        r"\brequests\.(get|post|put|delete|patch|request|Session)\b|\bhttpx\.|urllib\.request|\bfetch\(|\baxios\b|"
        r"http\.(Get|Post|NewRequest|DefaultClient)\b|\bHttpClient\b|RestTemplate|WebClient|grpc\.(Dial|NewClient)|"
        r"\.newCall\(|OkHttpClient|\baiohttp\.|FeignClient|\bsuperagent\b|got\(|http\.request\(")),
    ("files", re.compile(
        r"(?<![\w.])open\([^)]*['\"][rwab+]{1,3}['\"]|\bfs\.(read|write|append|mkdir|unlink|createReadStream|"
        r"createWriteStream)\w*|os\.(Open|Create|ReadFile|WriteFile|Remove|MkdirAll)\b|Files\.(read|write|newBuffered|"
        r"copy|delete|lines)\w*|File(Input|Output)Stream|File\.(Read|Write|Open|Delete)\w*|ioutil\.|shutil\.|"
        r"Path\([^)]*\)\.(read|write)_")),
    ("messages", re.compile(
        r"\bkafka|\bKafka|\brabbit|\bRabbit|\bamqp|\bsqs\b|\bSQS\b|\bpubsub\b|PubSub|\bnats\.|convertAndSend|"
        r"basic_publish|\bIEventBus\b|\bPublishAsync\(|@\w*Listener\b|\bcelery\b|\.delay\(")),
    ("processes", re.compile(
        r"\bsubprocess\.|exec\.Command|child_process|Runtime\.getRuntime\(\)\.exec|Process\.Start|ProcessBuilder|"
        r"os\.system\(")),
]
COMMENT = ("//", "#", "*", "/*", "--", "<!--")


def _code_lines(text):
    """(line number, line) for lines that aren't comments."""
    out, in_block = [], False
    for i, ln in enumerate(text.splitlines(), 1):
        s = ln.strip()
        if in_block:
            if "*/" in s:
                in_block = False
            continue
        if s.startswith("/*") and "*/" not in s:
            in_block = True
            continue
        if not s or s.startswith(COMMENT):
            continue
        out.append((i, ln))
    return out


def io_lines(text):
    """{kind: [line, ...]} for lines that talk to something outside the program."""
    out = defaultdict(list)
    for i, ln in _code_lines(text):
        for kind, rx in IO:
            if rx.search(ln):
                out[kind].append(i)
    return dict(out)


PARAM_SRC = [
    (re.compile(r"@PathVariable|\[FromRoute\]"), "from the URL path"),
    (re.compile(r"@RequestParam|\[FromQuery\]"), "from the query string"),
    (re.compile(r"@RequestBody|\[FromBody\]"), "from the request body"),
    (re.compile(r"@ModelAttribute|\[FromForm\]"), "from the submitted form"),
    (re.compile(r"@RequestHeader|\[FromHeader\]"), "from a request header"),
]
THROW = re.compile(r"\b(?:throw\s+new|raise|new)\s+([A-Z]\w*(?:Exception|Error))\s*\(\s*(?:f?[\"']([^\"'\n]{0,120}))?")
RETURN = re.compile(r"^\s*return\b\s*(.*?);?\s*$")


def _split_params(s):
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch in "(<[{":
            depth += 1
        elif ch in ")>]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return [p.strip() for p in out]


def function_facts(lang, lines, f):
    """{params, ret, throws} of one function: what it takes, gives back and raises, read from its code."""
    start, end = f["start"], f["end"]
    body = lines[start - 1:end]
    k = 0
    while k < len(body) - 1 and re.match(r"\s*(@[\w.]+(\(.*\))?\s*$|\[[^\]]*\]\s*$)", body[k]):
        k += 1  # the declaration starts with its own annotations
    sig = ""
    for ln in body[k:]:
        sig += " " + ln.strip()
        if re.search(r"\)\s*(\{|:|=>|->|throws\b|where\b)", sig) or (sig.count("(") and sig.count("(") == sig.count(")")):
            break
    out = {}
    # inputs
    m = re.search(r"\((.*)\)", sig)
    params = []
    if m:
        for p in _split_params(m.group(1))[:10]:
            if not p or p in ("self", "cls") or p.startswith(("*", "this ")):
                continue
            bare = re.sub(r"@[\w.]+(\((?:[^()]|\([^()]*\))*\))?|\[[^\]]*\]", " ", p).strip()
            name = re.sub(r"[:=].*$", "", p).strip() if lang in ("python", "typescript", "tsx", "javascript", "kotlin",
                                                                  "rust", "swift") else \
                (bare.split()[0] if lang == "go" else re.sub(r"\s*=.*$", "", bare).split()[-1] if bare.split() else bare)
            name = name.strip("?&*[]")
            src = next((t for rx, t in PARAM_SRC if rx.search(p)), None)
            if re.search(r"required\s*=\s*false", p) or (lang in ("python", "typescript", "javascript") and "=" in bare) \
                    or re.search(r"\?\s*[:,=]|\?$", bare):
                src = (src + ", optional") if src else "optional"
            if re.match(r"^[A-Za-z_]\w*$", name):
                params.append([name, src])
    if params:
        out["params"] = params
    # what it gives back, and when
    rets, throws = [], []
    for i in range(1, len(body)):
        ln = body[i]
        r = RETURN.match(ln)
        if r and r.group(1):
            cond = None
            ind = len(ln) - len(ln.lstrip())
            for j in range(i - 1, max(0, i - 12) - 1, -1):
                prev = body[j]
                if prev.strip() in ("", "{"):
                    continue
                if len(prev) - len(prev.lstrip()) < ind:
                    mm = re.match(r"\s*(?:\}\s*else\s+)?(?:if|elif)\s*\((.*)\)\s*\{?\s*$", prev) or \
                        re.match(r"\s*(?:if|elif)\s+(.*?):\s*$", prev) or re.match(r"\s*if\s+(.*?)\s*\{\s*$", prev)
                    if mm:
                        cond = mm.group(1).strip()
                    break
            expr = r.group(1)
            if re.fullmatch(r"[A-Z][A-Z0-9_]+", expr):  # a constant: show its value
                mv = re.search(r"\b%s\s*=\s*(\"[^\"\n]*\"|'[^'\n]*'|-?\d+)" % expr, "\n".join(lines))
                if mv:
                    expr += " (= %s)" % mv.group(1)
            rets.append([start + i, expr[:90], cond[:80] if cond else None])

    joined = "\n".join(body)
    for t in THROW.finditer(joined):
        throws.append([start + joined.count("\n", 0, t.start()), t.group(1), (t.group(2) or "").strip()[:100]])
    if rets:
        out["ret"] = rets[:6]
    if throws:
        out["throws"] = throws[:4]
    return out
