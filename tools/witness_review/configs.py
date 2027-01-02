"""Passwords and keys in configuration files (YAML, .env, Terraform, a Dockerfile, a shell script, a Makefile), hidden before
anything of one goes to a model. There a value needs no quotes, so `detectors.hide`, made for source code, doesn't see it. Hiding
prefers a harmless value hidden to a password sent: the name of the setting decides, not how random its value looks."""
import base64
import functools
import os
import re
import urllib.parse

FILES = re.compile(r"(?i)(^|/)(\.env[^/]*|[^/]+\.env(\.\w+)?|\.envrc|\.npmrc|\.yarnrc(\.yml)?|\.pypirc|pip\.conf|Dockerfile[^/]*|"
                   r"[^/]+\.dockerfile|Containerfile|(GNU)?Makefile[^/]*|\.(ba|z|k)?shrc|\.(bash_|z)?profile|[^/]+\.(mk|zsh|ksh|ya?ml|ini|toml|properties|conf|cfg|config|tf|tfvars|hcl|sh|bash|json|json5|jsonc))$")
NOT_SETTINGS = re.compile(r"(?i)(^|/)(package(-lock)?\.json|npm-shrinkwrap\.json|pnpm-lock\.ya?ml|[^/]+\.lock|"
                          r"[^/]*[._-]lock\.(json|ya?ml|toml|hcl)|tsconfig[^/]*\.json)$")
SCRIPT = re.compile(r"#![^\n]*\b((ba|da|z|k|a)?sh|make)\b")  # a shell script or a Makefile, whatever its name
MAKEFILE = re.compile(r"(?i)(^|/)((GNU)?Makefile[^/]*|[^/]+\.mk)$")
WORD = (r"(?:passw(?:or)?d|passphrase|(?<![a-z\d])(?<!to_)pass|(?-i:(?<=[a-z\d])Pass)|(?<![a-z])pwd|(?-i:(?<=[a-z\d])Pwd)|dbpwd|secret|token|"
        r"credential|requirepass|(?:api|auth|access|secret|private|signing|encryption|account|master)[_.-]?key|_auth)s?"
        r"(?:[_.-]?(?:base|prod|production|dev|development|staging|stage|test|old|new|live|main|primary|secondary|backup|\d+))?")
QUICK = re.compile(r"(?i)pass|pwd|secret|token|credential|key|_auth")  # most lines have none of these
# where a setting starts: the line (after a diff mark, a list's dash), `{` or `,` in JSON, `export`, ENV, --env, a second NAME=
START = (r"(?:^[+\- ]?[ \t]*(?:\#[ \t]*)?(?:-[ \t]+)?|(?:(?<!\$)\{|[,;])[ \t]*|\b(?:export|ENV|ARG|set|declare|readonly|local|typeset|-e|--env|--build-arg)[ \t]+"
         r"(?:-\w+[ \t]+)*|(?<=\S)[ \t]+(?=[A-Z_][A-Z\d_]*=))")
VALUE = r"""(?:"(?P<d>(?:\\.|[^"\\\n])+)"|'(?P<s>[^'\n]+)'|(?P<u>[^\s"'#,;{}\[\]()=|>][^\s,;"'}]*))"""
PAIR = re.compile(r"""(?i)%s["']?(?P<k>[\w./:@-]{0,80}?%s)["']?[ \t]*(?::|=>|[:?+]{0,2}=(?!=))[ \t]*(?:&\w+[ \t]+)?%s""" % (START, WORD, VALUE))
ENV = re.compile(r"(?i)^[+\- ]?[ \t]*ENV[ \t]+(?P<k>\w{0,80}?%s)[ \t]+%s" % (WORD, VALUE))
# a program's option (`--password x`), and the value used when a variable isn't set (`${TOKEN:-x}`)
FLAG = re.compile(r"""(?i)(?:^|(?<=[\s"'\[]))--(?P<k>[\w-]{0,40}?%s)(?:=|[ \t]+|["'],[ \t]*)%s""" % (WORD, VALUE))
INLINE = re.compile(r"""(?i)["']?name["']?[ \t]*[:=][ \t]*["']?(?P<k>[\w.-]{0,80}?%s)["']?[ \t]*,[ \t]*["']?value["']?[ \t]*[:=][ \t]*%s""" % (WORD, VALUE))
UNSET = re.compile(r"(?i)\$\{(?P<k>\w{0,80}?%s):?[-=](?P<d>)(?P<s>)(?P<u>[^}\s]+)\}" % WORD)
# two lines: `name: DB_PASSWORD` then `value: x` (Kubernetes); `variable "db_password" {` then `default = "x"` (Terraform)
NAMED = re.compile(r"""(?i)["']?name["']?[ \t]*[:=][ \t]*["']?(?P<k>[\w.-]*?%s)["']?[ \t]*,?[ \t]*$|"""
                   r"""^[+\- ]?[ \t]*variable[ \t]+"(?P<v>\w*?%s)\"""" % (WORD, WORD))
ANY_NAME = re.compile(r"""(?i)^[+\- ]?[ \t]*(?:-[ \t]+)?["']?name["']?[ \t]*[:=]""")
ITS_VALUE = re.compile(r"""(?i)^[+\- ]?[ \t]*(?:-[ \t]+)?["']?(?:value|default)["']?[ \t]*[:=][ \t]*%s""" % VALUE)
# `password: |` or just `password:`, with the value on the deeper lines below
BELOW = re.compile(r"""(?i)^[+\- ]?(?P<pad>[ \t]*)(?:-[ \t]+)?["']?[\w.-]{0,80}?%s["']?[ \t]*:[ \t]*(?P<text>[|>][+-]?\d?)?[ \t]*$""" % WORD)
HARMLESS_NAME = re.compile(r"(?i)(^|[_.-])(id|pad|eos|bos|unk|mask|sep|cls|start|end|stop|cancell?ation|public|max|min|next|page|csrf|xsrf|"
                           r"num|input|output)[_.-]?(token|key)$|nopasswd$|(existing|credentials)_?secret$")
HARMLESS = re.compile(r"""(?x)^(?:
    (?i:true|false|yes|no|on|off|null|nil|none|undefined|str|string|bytes|bool|boolean|object|required|optional|read|write|
        inherit|redacted|password|secret|token|change[_-]?me|example\S*|your[_-]\S*|replace[_-].*|x+)
    |~|-?\d{1,5}|\*+|\.+|<.*>|\[[A-Z_]+\]|\\?\$.*|\{\{.*|\{%.*|%\w+%|@\w+@|[&*]\w+|![A-Za-z:]*|[|>][+-]?\d?   # empty, or filled in later
    |[A-Z]+(?:_[A-Z]+\d?)+|[A-Za-z_][\w.]*\((?:.*\)|[A-Za-z$"'{\[(][^)]*)?|(?:env|vault|arn|op):.*|os\.environ/\w+|:\w+             # a name to look up, a call
    |(?:var|local|data|module|random_\w+|aws_\w+|google_\w+|azurerm_\w+|kubernetes_\w+|each|self|path|env|secrets|vars|process|os|
        config|settings)\.[\w.\[\]"'*-]+
    |[~^>=<v]*\d+(?:\.\d+)+(?:[+-][\w.]+)?|(?:/[\w.-]+/|\.\.?/)[\w./-]*(?::r[ow])?|https?://[^@\s]+               # a version, a path, a URL
    |[^\x00-\x7f]+)$""")


def _secret(name, value):
    if HARMLESS_NAME.search(name) or HARMLESS.match(value) or "[redacted" in value:
        return False
    if len(value) < (4 if re.search(r"(?i)pass|pwd", name) else 8):
        return False
    letters = lambda t: re.sub(r"[^a-z]", "", t.lower())
    if letters(value) == letters(name) or not re.search(r"(?i)pass|pwd", name) and re.fullmatch(r"[a-z]+([.-][a-z]+)+", value):
        return False  # a label ("New password"), the name of a thing (`secret: checkout-secrets`)
    return not re.search(r"\s", value.strip()) or bool(re.search(r"\d", value))  # words with spaces: a label, a sentence


def secrets(line, named=""):
    """[(name, value, where it starts in the line)]. `named`: the setting whose value this line may be."""
    found = [(m["k"], m) for rx in (PAIR, ENV, FLAG, INLINE, UNSET) for m in rx.finditer(line)] if QUICK.search(line) else []
    m = ITS_VALUE.match(line) if named else None
    out = {}
    for name, m in found + ([(named, m)] if m else []):
        k = "d" if m["d"] else "s" if m["s"] else "u"
        if _secret(name, m[k]):
            out[m.start(k)] = (name, m[k], m.start(k))
    return [out[at] for at in sorted(out)]


def scan(text):
    """[(line number from 0, name, value, where it starts)] for every secret in a configuration file or its diff."""
    # a document that holds a Kubernetes Secret: each value under its `data:` is one, whatever its name
    sealed = [re.search(r"(?m)^[+\- ]?[ \t]*(?:- +)?[\"']?kind[\"']?:[ \t]*[\"']?Secret\b", x) for x in re.split(r"(?m)^[+\- ]?---", text)]
    at = 0  # the document this line is in
    out, named, left, below, before = [], "", 0, None, ""
    for i, line in enumerate(text.split("\n")):
        bare = line[1:] if line[:1] in "+-" else line
        at += bool(re.match(r"[+\- ]?---", line))
        if below is not None and bare.strip():  # a value written under its name
            if len(bare) - len(bare.lstrip()) <= below[0]:
                below = None
            elif below[1] == "data":  # whatever it looks like, but for a template's `{{ .x }}`
                value = re.sub(r"""^["']?[\w./-]+["']?:(\s+|$)""", "", bare.strip())
                if value.startswith("#"):
                    out += [(i, *x) for x in secrets(line)]
                elif value and not re.match(r"[|>][+-]?\d?$|\{\{[^\"']*\}\}$", value):
                    out.append((i, "", value, line.rindex(value)))  # its name can hold the same word
                continue
            elif below[1] or not re.search(r":(\s|$)", bare):
                value = re.sub(r"^- +", "", bare.strip()).strip("\"'")
                if value and _secret("password", value):
                    out.append((i, "", value, line.rindex(value)))
                continue
        out += [(i, *x) for x in secrets(line, named if left else "")]
        quick = QUICK.search(line)
        n = NAMED.search(line) if quick else None
        starts = re.match(r"[+\- ]?[ \t]*-[ \t]", line)  # a new item of a list: the line above is another one's
        if n and n["k"] and not starts and before:  # `value: x` above its `name:`
            have = {(at, start) for at, _, _, start in out}
            out += [(i - 1, *x) for x in secrets(before, n["k"]) if (i - 1, x[2]) not in have]
        if n and not line.rstrip().endswith("}"):
            named, left = n["k"] or n["v"], 3 if n["k"] else 12
        else:  # another thing's name, or the end of this one
            left = 0 if n or bare.strip() == "}" or ANY_NAME.match(line) else max(0, left - 1)
        b = BELOW.match(line) if quick else None
        if b and (b["text"] or re.search(r"(?i)pass|pwd", line)):  # `secrets:` with a list below holds names
            below = (len(bare) - len(bare.lstrip()), bool(b["text"]))
        if sealed[at] and re.match(r"""[+\- ]?\s*["']?(stringData|data)["']?:\s*(#.*)?$""", line):
            below = (len(bare) - len(bare.lstrip()), "data")
        before = line
    return sorted(out, key=lambda x: (x[0], x[3]))


def _found(path, text):
    """What `scan` finds; in a Makefile `test-pass: lint` is a target and what it needs, not a value."""
    target, lines, make = re.compile(r"[+\- ]?[^\s:=#][^:=]*:[ \t]*$"), text.split("\n"), MAKEFILE.search(path)
    return [(i, v, at) for i, name, v, at in scan(text) if not make or name and not target.match(lines[i][:at])]


KNOWN = {}  # every secret in the settings files of the repositories read so far -> where it is hidden (see `add`)


def _anywhere(v):
    """Where a secret is hidden whatever is round it, or None when only on its own line: an ordinary word would take the code
    that uses the word with it. No expression counts, so a change can't have its own code hidden by calling it a secret."""
    from .detectors import looks_random
    bare = re.sub(r"%[0-9A-Fa-f]{2}", "", v)  # percent-encoded text says nothing about it
    made = len(v) >= 12 and not re.search(r"\s", v) and any(re.search(r"\d", x) and re.search(r"[a-z]", x) and re.search(r"[A-Z]", x) for x in re.findall(r"[\w+/-]{8,}", v))
    if len(bare) < 8 or not made and not re.fullmatch(r"[\w.+/@!#$%^&*?~-]+={0,2}", v) or not (
            re.search(r"\d", bare) and re.search(r"[A-Za-z]", bare) or re.search(r"[!@#$%^&*?~]", bare) or looks_random(bare)):
        return None
    ident = re.fullmatch(r"[A-Za-z_][\w.]*", v)  # it could be a name in code: never where it is called
    if ident and re.fullmatch(r"[A-Za-z_.]+\d{0,3}", v) and not looks_random(v):  # and looks like one: only written out as a value
        return re.compile(r"((?<=[\"'`=:/@]))(%s)(?![\w(\[]|\.\w)" % re.escape(v))
    edge = "" if len(bare) >= 16 else r"[A-Za-z0-9]"
    return re.compile(r"(%s)(%s)%s%s" % ("(?<!%s)" % edge if edge else "", re.escape(v), "(?!%s)" % edge if edge else "", r"(?!\()" if ident and not looks_random(v) else ""))


def add(path, text):
    """Remember the secrets of one settings file, so that they are hidden in every text that quotes it."""
    if not text or NOT_SETTINGS.search(path) or not (FILES.search(path) or SCRIPT.match(text)):
        return
    lines, words = text.split("\n"), lambda t: r"\s+".join(map(re.escape, re.split(r"\s+", t)))
    for i, v, at in _found(path, text):
        before, after = lines[i][:at].lstrip(), lines[i][at + len(v):].rstrip()
        rx = [_anywhere(v)]
        if re.search(r"\w", before):  # its line, wherever that is quoted
            rx.append(re.compile(r"(?<!\w)(%s)(%s)(?=%s(?!\w))" % (words(before), re.escape(v), words(after))))
        elif not before:  # nothing but the value: a whole line, numbered or in a diff
            rx.append(re.compile(r"(?m)(^[\d \t|:+-]*)(%s)(?=%s\s*$)" % (re.escape(v), words(after))))
        have = KNOWN.setdefault(v, [])
        have += [x for x in rx if x and x not in have]


def learn(root, base=None, fresh=False):
    """`add` for every settings file git lists in a repository, as it is now and, of a changed one, as it was at base.
    fresh: forget what another repository had."""
    from . import codemap as C, langs as L
    if fresh:
        KNOWN.clear()
    was = C.names(root, "diff", "--name-only", "--no-renames", base, "--", may_fail=True) if base else []
    every = C.names(root, "ls-files", "--cached", "--others", "--exclude-standard", may_fail=True)
    for p in dict.fromkeys(was + [p for p in every if FILES.search(p)] + C.names(root, "grep", "-laiE", "--untracked", QUICK.pattern[4:], may_fail=True)):
        if FILES.search(p) or "." not in os.path.basename(p) or p in was and not L.language_of(p):
            try:
                with open(os.path.join(root, p), "rb") as fh:
                    add(p, _whole(fh.read(LARGEST)))
            except OSError:
                pass
            add(p, _whole((C.blob(root, "%s:%s" % (base, p)) or b"")[:LARGEST]) if p in was else None)


LARGEST = 5_000_000


def _whole(data):
    """A settings file as this module reads it, also where the review doesn't: large, in UTF-16, or all on one line."""
    wide = data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\0" in data[:200]
    text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-16-be" if data[:1] == b"\0" else "utf-16-le" if wide else "utf-8", "replace")
    return "\n".join("\n".join(_cut(x)) if len(x) > 20000 else x for x in text.split("\n"))


def _cut(line):
    """A very long line in pieces that end at a separator; read once from left to right, also where none comes for megabytes."""
    at, sep = 0, re.compile("[,;{]")
    while True:
        m = sep.search(line, at + 1000)
        if not m:
            yield line[at:]
            return
        yield line[at:m.end()]
        at = m.end()


@functools.lru_cache(maxsize=None)
def _written(v):
    """A long secret as code can print it in one step: backwards, in hex, in base64 (wherever in a longer text it stands), for a URL."""
    raw = v.encode()
    return [] if len(v) < 12 else [x for x in {v[::-1], raw.hex(), raw.hex().upper(), urllib.parse.quote(v, safe=""), *(
        base64.b64encode(b"a" * k + raw).decode()[4 * (k > 0):-4] for k in range(3))} if x != v]


@functools.lru_cache(maxsize=2)
def _starts(every):
    """The first three characters of each secret, as it is and as code can print it -> the secrets."""
    out = {}
    for v in every:
        for x in [v, *_written(v)]:
            out.setdefault(x[:3], {})[v] = 1
    return out


def known(text, mark):
    """Any text with the secrets `add` has seen replaced by mark(secret)."""
    starts = _starts(tuple(KNOWN))
    near = {v for k in {text[i:i + 3] for i in range(len(text) if starts else 0)} & starts.keys() for v in starts[k]}
    near = [v for v in KNOWN if v in near] if near else []  # few of thousands, in the same order
    for v in near:
        for x in _written(v):
            text = text.replace(x, mark(v)) if x in text else text
    for v in sorted((v for v in near if v in text), key=len, reverse=True):  # one can be a part of another
        for rx in KNOWN[v]:
            text = rx.sub(lambda m: m.group(1) + mark(v), text)
    for v in near:  # and one that a text cut to a length ends with: at least ten characters of it, with a digit
        at = text.find(v[:10]) if len(v) >= 16 else -1
        at = at if re.search(r"\d", v[:10]) else -1
        while at >= 0:
            n = len(os.path.commonprefix([text[at:at + len(v)], v]))
            cut = n < len(v) and not re.match(r"[A-Za-z0-9(]", text[at + n:])
            text = text[:at] + mark(v) + text[at + n:] if cut else text
            at = text.find(v[:10], at + 1)
    return text


def hide(path, text, mark, known=()):
    """The text of a configuration file, or its diff, with each secret replaced by mark(secret). `known`: those of the whole
    file, where a diff may not show the `kind: Secret` or the `data:` a value stands under."""
    if not (FILES.search(path) or SCRIPT.match(text)) or NOT_SETTINGS.search(path):
        return text
    lines = text.split("\n")
    found = {(i, at): v for i, v, at in _found(path, text)}
    done = {i for i, _ in found}
    for i, line in enumerate(lines if known else ()):
        at = re.match(r"""[+\- ]?\s*(?:- +)?(?:[\w./"'-]+:\s+)?""", line).end()
        value = next((v for v in (line[at:].rstrip(), line[at:].strip().strip("\"'")) if v in known), None)
        if value and i not in done and not HARMLESS.match(value):
            found[i, line.index(value, at)] = value
    for (i, at), value in sorted(found.items(), reverse=True):  # from the end, so the places before it stay right
        lines[i] = lines[i][:at] + mark(value) + lines[i][at + len(value):]
    return "\n".join(lines)
