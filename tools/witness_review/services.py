"""AI services other than Anthropic: whatever answers OpenAI's "chat completions" with a key of the user's own.

Witness is built and measured with Claude. A Claude model's name stands for its size here (the reviewer's, the middle one,
the small one), and each service has a model for each; WITNESS_LEAD_MODEL names another for the review itself.
"""
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .sandbox import left

# key: name, address, (model, dollars per million tokens in, out) for the review, a second look and small questions
SERVICES = {
    "OPENROUTER_API_KEY": ("OpenRouter", "https://openrouter.ai/api/v1", (
        ("anthropic/claude-opus-5.6", 4.0, 20.0), ("anthropic/claude-sonnet-5.6", 2.0, 10.0), ("anthropic/claude-haiku-5.5", 0.10, 0.50))),
    "OPENAI_API_KEY": ("OpenAI", "https://api.openai.com/v1", (
        ("gpt-6.3-astra", 8.0, 40.0), ("gpt-6.2-sol", 2.0, 10.0), ("gpt-6.1-terra", 1.0, 5.0))),
    "GEMINI_API_KEY": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", (
        ("gemini-4-carbon", 4.0, 20.0), ("gemini-4-neon", 3.0, 15.0), ("gemini-helium", 1.5, 7.5))),
    "XAI_API_KEY": ("xAI", "https://api.x.ai/v1", (("grok-4.7", 2.0, 6.0),) * 3),
}
UNKNOWN = (8.0, 40.0)  # a model without a price here counts as a dear one, so that the cost limit still holds
KEYS = tuple(SERVICES) + ("WITNESS_API_KEY",)


WHY = [""]  # why the key or address that is set can't be used


class Wrong(ValueError):
    """A key, an address or a model's name that can't be right, said without repeating it."""


def ready():
    """Whether there is a service to ask. A wrong setting costs the AI review, never the exact checks: WHY says what is wrong."""
    try:
        WHY[0] = ""
        return bool(service() and model("claude-opus-5-6"))
    except Wrong as e:
        WHY[0] = str(e)


def found():
    """The variable of a key that is there, but was perhaps set for something else: Witness uses it only when told to."""
    return next((var for var in SERVICES if os.environ.get(var, "").strip()), None)


def keyless(text):
    """text without the value of any key: a service's answer can repeat it, and an error ends up in a public log."""
    for var in KEYS + ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        key = os.environ.get(var, "").strip()
        for part in sorted({key, *key.split()}, key=len, reverse=True):  # one with a line break in it comes back in pieces
            if len(part) > (7 if part == key else 3):
                text = text.replace(part, "(the key)")
    return text


def _key(var):
    key = os.environ.get(var, "").strip()
    if not re.fullmatch(r"[!-~]*", key):  # the error of whatever sends it would repeat it
        raise Wrong("%s has a line break, a space or another character in it that no key has. Set it again, in one piece" % var)
    return key


def service():
    """(name, address, models, key) of the service whose key is set, or None. WITNESS_API_URL with WITNESS_API_KEY is any other one."""
    url = os.environ.get("WITNESS_API_URL", "").strip().rstrip("/")
    if url:
        if "@" in url:
            raise Wrong("WITNESS_API_URL can't hold an @, so no name or password either. The key goes in WITNESS_API_KEY")
        try:
            host = urllib.parse.urlsplit(url)
            host.port
        except ValueError:
            raise Wrong("WITNESS_API_URL is no address") from None
        if host.scheme != "https" and host.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise Wrong("WITNESS_API_URL has to start with https://")
        return host.hostname, url, (), _key("WITNESS_API_KEY")
    for var, (name, url, models) in SERVICES.items():
        if os.environ.get(var, "").strip():
            return name, url, models, _key(var)
    if os.environ.get("WITNESS_API_KEY", "").strip():
        raise Wrong("WITNESS_API_KEY needs the address of its service, in WITNESS_API_URL")
    return None


def model(name):
    """This service's model for a Claude model's name; any other name stays as it is."""
    models = service()[2]
    if name and not name.startswith("claude-"):
        return name
    if models:
        return models[1 if "sonnet" in (name or "") else 2 if "haiku" in (name or "") else 0][0]
    lead = os.environ.get("WITNESS_LEAD_MODEL", "")
    if not lead or lead.startswith("claude-"):
        raise Wrong("WITNESS_API_URL needs the name of a model there, in WITNESS_LEAD_MODEL")
    return lead


def price(name):
    return next((m[1:] for _, _, models in SERVICES.values() for m in models if m[0] == name), UNKNOWN)


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):  # it would take the key along to the other address
        return None


def _post(req, seconds):
    """(status, body): the whole answer within `seconds`. The library's own limit starts again with every byte that comes."""
    got = []

    def go():
        try:
            with urllib.request.build_opener(_Stay).open(req, timeout=seconds) as r:
                got.append((200, r.read(50_000_000)))
        except urllib.error.HTTPError as e:
            got.append((e.code, e.read(2000)))
        except Exception as e:  # noqa: BLE001 - raised where the answer is waited for
            got.append(e)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(seconds)
    if not got:
        raise urllib.error.URLError("its answer took too long")
    if isinstance(got[0], Exception):
        raise got[0]
    return got[0]


def ask(prompt, system, name, effort):
    """(text, dollars, model)"""
    who, url, _, key = service()
    name = model(name)
    body = {"model": name, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "reasoning_effort": effort if effort in ("low", "medium") else "high"}
    head = {"Content-Type": "application/json", "User-Agent": "witness-review"}
    if key:
        head["Authorization"] = "Bearer " + key
    tries = 3
    while True:
        try:
            code, got = _post(urllib.request.Request(url + "/chat/completions", json.dumps(body).encode(), head), left(300))
            if code == 200:
                try:
                    d = json.loads(got)
                except ValueError:
                    raise ConnectionError("its answer was cut off, or is no JSON") from None
                wrong = d.get("error") if isinstance(d, dict) else None
                if not wrong or d.get("choices"):
                    break
                code, got = 502, json.dumps(wrong).encode()  # some say so under a 200
            said = got.decode("utf-8", "replace")
            if code == 400 and "effort" in said and "reasoning_effort" in body:
                del body["reasoning_effort"]  # a model that has no such setting
                continue
            if code in (401, 403) or code in (400, 502) and re.search(r"(?i)api.?key", said):  # its answer can hold a part of the key
                raise RuntimeError("%s did not accept the key (error %d)" % (who, code))
            tries -= 1
            if not tries or code != 429 and code < 500 or "insufficient_quota" in said:
                raise RuntimeError("%s answered with error %d: %s" % (who, code, " ".join(keyless(said).split())[:200]))
        except (urllib.error.URLError, ConnectionError, http.client.HTTPException) as e:
            tries -= 1
            if not tries:
                raise RuntimeError("could not reach %s: %s" % (who, getattr(e, "reason", e))) from None
        time.sleep(left(4 if tries == 2 else 15))
    u, (pin, pout) = d.get("usage") or {}, price(name)
    cost = u.get("cost")  # OpenRouter says what it took
    if not isinstance(cost, (int, float)):
        cost = ((u.get("prompt_tokens") or len(prompt + system) / 4) * pin + (u.get("completion_tokens") or 0) * pout) / 1e6
    said = (d.get("choices") or [{}])[0]
    text = (said.get("message") or {}).get("content") or ""
    if isinstance(text, list):
        text = "".join(str(x.get("text") or "") for x in text if isinstance(x, dict))
    text = text.strip()
    return text, round(cost, 4), name, said.get("finish_reason")
