"""Passwords and keys in configuration files (YAML, .env, Terraform, a Dockerfile, a shell script), hidden before a diff of
one goes to a model. There a value needs no quotes, so `detectors.hide`, made for source code, doesn't see it. Hiding
prefers a harmless value hidden to a password sent: the name of the setting decides, not how random its value looks."""
import re

FILES = re.compile(r"(?i)(^|/)(\.env[^/]*|[^/]+\.env(\.\w+)?|\.envrc|\.npmrc|\.yarnrc(\.yml)?|\.pypirc|pip\.conf|Dockerfile[^/]*|"
                   r"[^/]+\.dockerfile|Containerfile|[^/]+\.(ya?ml|ini|toml|properties|conf|cfg|config|tf|tfvars|hcl|sh|bash|json|json5|jsonc))$")
NOT_SETTINGS = re.compile(r"(?i)(^|/)(package(-lock)?\.json|npm-shrinkwrap\.json|pnpm-lock\.ya?ml|[^/]+\.lock|"
                          r"[^/]*[._-]lock\.(json|ya?ml|toml|hcl)|tsconfig[^/]*\.json)$")
WORD = (r"(?:passw(?:or)?d|passphrase|(?<![a-z\d])(?<!to_)pass|(?-i:(?<=[a-z\d])Pass)|(?<![a-z])pwd|(?-i:(?<=[a-z\d])Pwd)|dbpwd|secret|token|"
        r"credential|requirepass|(?:api|auth|access|secret|private|signing|encryption|account|master)[_.-]?key|_auth)s?"
        r"(?:[_.-]?(?:base|prod|production|dev|development|staging|stage|test|old|new|live|main|primary|secondary|backup|\d+))?")
QUICK = re.compile(r"(?i)pass|pwd|secret|token|credential|key|_auth")  # most lines have none of these
# where a setting starts: the line (after a diff mark, a list's dash), `{` or `,` in JSON, `export`, ENV, --env, a second NAME=
START = (r"(?:^[+\- ]?[ \t]*(?:\#[ \t]*)?(?:-[ \t]+)?|(?:(?<!\$)\{|[,;])[ \t]*|\b(?:export|ENV|ARG|set|declare|-e|--env|--build-arg)[ \t]+|"
         r"(?<=\S)[ \t]+(?=[A-Z_]+=))")
VALUE = r"""(?:"(?P<d>(?:\\.|[^"\\\n])+)"|'(?P<s>[^'\n]+)'|(?P<u>[^\s"'#,;{}\[\]()=|>][^\s,;"'}]*))"""
PAIR = re.compile(r"""(?i)%s["']?(?P<k>[\w./:@-]{0,80}?%s)["']?[ \t]*(?::|=>|=(?!=))[ \t]*(?:&\w+[ \t]+)?%s""" % (START, WORD, VALUE))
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
    |[A-Z]+(?:_[A-Z]+\d?)+|[A-Za-z_][\w.]*\((?:.*\)|[A-Za-z$"'{\[(].*)?|(?:env|vault|arn|op):.*|os\.environ/\w+|:\w+             # a name to look up, a call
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


def hide(path, text, mark, known=()):
    """The text of a configuration file, or its diff, with each secret replaced by mark(secret). `known`: those of the whole
    file, where a diff may not show the `kind: Secret` or the `data:` a value stands under."""
    if not FILES.search(path) or NOT_SETTINGS.search(path):
        return text
    lines = text.split("\n")
    found = {(i, at): v for i, _, v, at in scan(text)}
    done = {i for i, _ in found}
    for i, line in enumerate(lines if known else ()):
        at = re.match(r"""[+\- ]?\s*(?:- +)?(?:[\w./"'-]+:\s+)?""", line).end()
        value = next((v for v in (line[at:].rstrip(), line[at:].strip().strip("\"'")) if v in known), None)
        if value and i not in done and not HARMLESS.match(value):
            found[i, line.index(value, at)] = value
    for (i, at), value in sorted(found.items(), reverse=True):  # from the end, so the places before it stay right
        lines[i] = lines[i][:at] + mark(value) + lines[i][at + len(value):]
    return "\n".join(lines)
