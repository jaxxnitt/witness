"""Missing flags on new or edited Python login cookies."""
import ast
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


LOGIN = re.compile(r"(?:__(?:Host|Secure)-)?(?:session(?:[_-]?id)?|(?:connect\.)?sid|login|auth|remember[_-]?me|"
                   r"(?:access|refresh|auth|session|remember)[_-]?token|jwt)", re.I)
FALCON = re.compile(r"^\s*(?:import|from)\s+falcon\b", re.M)  # sets both flags unless it is told not to


def _clears_cookie(options):
    """Max-Age takes precedence. http.cookies reads integer expires as seconds from now."""
    age = options.get("max_age")
    has_age = age is not None and not (isinstance(age, ast.Constant) and age.value is None)
    node = age if has_age else options.get("expires")
    if not isinstance(node, (ast.Constant, ast.UnaryOp)):
        return False
    try:
        value = ast.literal_eval(node)
        # Like http.cookies, include bool with int. A float expires isn't formatted as a date.
        if isinstance(value, int) or (has_age and isinstance(value, float)):
            return value <= 0
        if not has_age and isinstance(value, str):
            date = parsedate_to_datetime(value)
            return date.tzinfo is not None and date <= datetime.now(timezone.utc)
    except (ValueError, TypeError, OverflowError, IndexError):  # IndexError: an empty date, before Python 3.10
        return False
    return False


def _calls(mod):
    if not mod or not mod.parsed:
        return
    todo = [mod._tree.root_node]
    while todo:
        node = todo.pop()
        todo.extend(reversed(node.named_children))
        if node.type != "call" or node.has_error:
            continue
        func = node.child_by_field_name("function")
        method = func.child_by_field_name("attribute") if func.type == "attribute" else None
        if not method or mod._p.text(method) != "set_cookie":
            continue
        yield method.start_point[0] + 1, node, mod._p.text(node).replace("\r\n", "\n")


def _matching_lines(fc):
    """The lines outside the diff pair up in order, even when a call straddles a hunk."""
    removed = {n for n, _ in fc.removed}
    base = (n for n, _ in enumerate(fc.base.splitlines(), 1) if n not in removed)
    head = (n for n, _ in enumerate(fc.head.splitlines(), 1) if n not in fc.added_lines)
    return dict(zip(head, base))


def _place(text, line, source):
    """(the call without its line breaks and indentation, how far its line is indented)"""
    return " ".join(source.split()), re.match(r"\s*", text.splitlines()[line - 1])[0]


def questions(fc):
    calls = list(_calls(fc.base_mod))
    old = {(line, source) for line, _, source in calls}
    removed = {n for n, _ in fc.removed}
    gone = [_place(fc.base, line, source) for line, _, source in calls if line in removed]
    to_base = _matching_lines(fc) if old and fc.head else {}
    for line, node, source in _calls(fc.head_mod):
        end = node.end_point[0] + 1
        # A deletion counts only between two lines of this call. Exclude the receiver in a chain.
        if fc.added_lines.isdisjoint(range(line, end + 1)) and fc.deleted_after.isdisjoint(range(line, end)):
            continue
        # Adjacent calls can share an opening or closing line in the diff. A surviving line
        # at the same offset in an identical base call identifies the unchanged copy.
        if any((to_base[n] - (n - line), source) in old for n in range(line, end + 1) if n in to_base):
            continue
        call, indent = _place(fc.head, line, source)
        was = next((x for x in gone if x[0] == call and x[1] != indent), None)
        if was:  # only put under an `if`, say
            gone.remove(was)
            continue
        question = _question(fc.head_mod._p.text(node.child_by_field_name("arguments")), bool(FALCON.search(fc.head)))
        if question:
            yield line, question


def _question(args, safe=False):
    """Let Python handle literal spelling, positional arguments and unpacking."""
    try:
        call = ast.parse("set_cookie" + args, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None
    options = {kw.arg: kw.value for kw in call.keywords}
    # Unpacked options can supply either flag, and so can a seventh argument. Before it stand lifetime, domain and path.
    if len(call.args) > 6 or None in options or any(isinstance(a, ast.Starred) for a in call.args):
        return None
    name = call.args[0] if call.args else options.get("key", options.get("name"))
    if not (isinstance(name, ast.Constant) and isinstance(name.value, str) and LOGIN.fullmatch(name.value)):
        return None
    value = call.args[1] if len(call.args) > 1 else options.get("value")
    if isinstance(value, ast.Constant) and not value.value:
        return None  # it is being cleared
    third, fourth = (call.args[2:4] + [None, None])[:2]  # max_age and expires, in Falcon the other way round
    if any(_clears_cookie({"max_age": a, "expires": b, **options}) for a, b in ((third, fourth), (fourth, third))):
        return None
    missing = []
    for flags, reason in ((("secure",), "Secure to keep it off plain HTTP"),
                          (("httponly", "http_only"), "HttpOnly to keep page scripts from reading it")):
        values = [options[flag] for flag in flags if flag in options]
        if not values and not safe or values and all(isinstance(value, ast.Constant) and not value.value for value in values):
            missing.append(reason)
    if missing:
        return "Should this login cookie use %s?" % " and ".join(missing)
