"""What stands above the count of bugs: what the pull request does, whether it does what it says, and how much a mistake in it could cost.

The reviewer answers one more question at the end of its own conversation, with its findings already given. It names the business rules the
change touches, each with its line; what follows from them is worked out here, by a fixed table, so that the same answers always give the
same risk. Open bugs only raise it, and finding none never lowers it.
"""
import re

ABOUT = """One more question about this pull request, after your review. Your findings stand; these are their numbers:
%s
Answer with JSON only:
{"does": ["at most three short points: what is different now for the people who use this project; behaviour, not files; no praise; at most 20 words each; one point for a very small change"],
 "keeps": "yes" | "mostly" | "no" | "none", "why": "one sentence of at most 25 words: what of it isn't kept, or for yes what you followed to see it", "gap": [<numbers of the findings above that are the part not kept>],
 "missing": [<a part not kept that is a bug and not among them: the same fields as in "bugs">],
 "rules": [{"rule": "how refunds are calculated", "kind": "money" | "access" | "data" | "other", "at": "path:line", "undo": true | false}]}
- does: only what the diff or a run shows. Where a run or a try shows it and the change means it, one point may give the old and the new result.
- keeps: whether the change does what its title, description and documentation promise, in each ordinary case; "none" when they promise nothing that can be checked.
- rules: each business rule whose outcome this change can alter, right or wrong, for the people who use the project; [] for documentation, tests, formatting, renames, build files and code moved as it was.
  "rule" completes the sentence "This changes ...", in at most ten plain words. kind: "money": prices, payments, billing; "access": login, permissions, secrets, who sees what; "data": what is stored, deleted, migrated or sent on
  to others; "other": any other rule that decides a result, a limit or a state. at: the changed line that decides it. undo: false only when taking the change back later doesn't bring back what it did to stored data or sent out."""

WIDE = 10  # places that use a changed function
LEVELS = ("Low", "Medium", "High")


def _line(text, n=300):
    """A model's words as part of one line of ours, or "" when they judge the merge, which is not theirs to do."""
    from . import codemap as C, review as V
    t = re.sub(r"\A[-*•#>]+ (?![\d=])", "", re.sub(r"\s+", " ", C.not_ours(re.sub(r"\*\*|[✅❌ⓘ]|(?i:merge risk)|[\x00-\x08\x0e-\x1f\x7f]", "", V._words(str(text or ""), n)))).strip())
    return "" if re.search(r"(?i)\b(safe|ready|fine|ok(ay)?) to merge\b|\blgtm\b", t) else t


def question(bugs):
    return ABOUT % ("\n".join("%d. %s line %s: %s" % (n, b.get("file"), b.get("line"), b.get("issue")) for n, b in enumerate(bugs, 1)) or "(none)")


def read(ctx, said, bugs):
    """What the answer says, in the shapes used below; marks the findings that are the gap between promise and code."""
    does = [x for x in map(_line, said["does"] if isinstance(said.get("does"), list) else []) if x][:3]
    keeps = str(said.get("keeps")).strip(" .!").lower()
    gaps = {int(n) for n in said["gap"] if re.fullmatch(r"\d{1,3}", str(n))} if isinstance(said.get("gap"), list) else set()
    keeps = "mostly" if keeps == "yes" and gaps else keeps
    for n, b in enumerate(bugs, 1):
        if n in gaps and keeps in ("mostly", "no"):
            b["gap"] = True
    rules = said.get("rules") if isinstance(said.get("rules"), list) else [said.get("rules")]
    rules = [r for r in map(lambda r: _rule(ctx, r), rules) if r]
    return {"does": does, "keeps": keeps if keeps in ("yes", "mostly", "no") and str(ctx.get("intent") or "").strip() else "", "why": _line(said.get("why")), "rules": rules}


def _rule(ctx, r):
    """One business rule with the facts Witness has about its line: how many places use that code, and whether a test reaches it."""
    what = re.sub(r"(?i)\Athis changes ", "", _line(r.get("rule"), 100)).rstrip(".") if isinstance(r, dict) else ""
    if not what:
        return None
    at = re.search(r"([^\s`'\"\[\]]+?):(\d{1,7})", str(r.get("at"))) or ["", "", "0"]  # without a place it stands without those facts
    at, kind = ["", re.sub(r"\A(\./)+", "", at[1]), at[2]], str(r.get("kind")).strip().lower()
    g, line = ctx["g"], int(at[2])
    f = min((f for f in ctx.get("facts") or [] if f["path"] == at[1] and f["status"] != "D" and g.nodes[f["id"]]["line"] <= line <= g.nodes[f["id"]]["end"]),
            key=lambda f: g.nodes[f["id"]]["end"] - g.nodes[f["id"]]["line"], default=None)
    used = {c for c in g.nodes[f["id"]].get("callers") or [] if not g.nodes[c].get("test")} if f else ()
    return {"rule": what, "kind": kind if kind in ("money", "access", "data") else "other", "undo": str(r.get("undo")).lower() != "false",
            "used": len(used), "untested": bool(f and not f["tests"] and not f["routeTests"] and not f.get("probably")), "at": "%s:%d" % (at[1], line)}


def _weigh(r):
    """0 to 2: a rule about money, access or data weighs one, and so does a wide reach, no way back, or no test; more of these weigh no more than one."""
    return (r["kind"] != "other") + (r["used"] >= WIDE or not r["undo"] or r["untested"])


def risk(about, found, unrated=""):
    """The line about the merge risk. `found` are the open findings, `unrated` why this review can't say it."""
    bad = [b for b in found if b.get("severity") in ("critical", "high")]
    some = [b for b in found if b.get("severity") not in ("critical", "high", "low")]  # one without a severity counts as medium
    rules = sorted(about["rules"], key=lambda r: (-_weigh(r), r["kind"] == "other", -r["used"])) if about else []
    level = max([_weigh(r) for r in rules] + [2 if bad else 1 if some else 0])
    unrated = unrated or ("" if about else "the reviewer gave no answer about it")
    if unrated and not bad:
        return "**Merge risk: not rated.** %s%s." % (unrated[0].upper(), unrated[1:])
    why = []
    if rules:
        r = rules[0]
        facts = ["%d places use it" % r["used"]] * (r["used"] >= WIDE) + ["it can't simply be undone"] * (not r["undo"]) + ["no test reaches it"] * r["untested"]
        why.append("It changes %s%s." % (r["rule"], "; " + ", ".join(facts) if facts else ""))
    elif not unrated:
        why.append("It changes no business rule.")
    worst = bad or some
    if worst:
        why.append("%d %s finding%s open." % (len(worst), "serious" if bad else "medium", " is" if len(worst) == 1 else "s are"))
    return "**Merge risk: %s.** %s" % (LEVELS[level], " ".join(why))


def lines(about, found, unrated=""):
    """What stands above the count of bugs; `found` are the open findings, without those taken back."""
    if not about:
        return risk(about, found, unrated)
    out = ["**What this pull request does**\n" + "\n".join("- " + x for x in about["does"])] if about["does"] else []
    keeps = about["keeps"]
    if keeps == "yes" or keeps and any(b.get("gap") for b in found):  # a gap never stands here alone
        out.append(("**Does it do what it says?** %s. %s" % (keeps.capitalize(), about["why"])).rstrip())
    return "\n\n".join(out + [risk(about, found, unrated)])
