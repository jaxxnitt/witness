"""Seeded agent mistakes, one per detector, across several languages.

Run: .venv/bin/python -m unittest discover -s tools -p 'test_*.py'
Each test builds a small git repository, commits a base version, applies an "agent" change and checks
that witness-review reports the expected detector, and that a clean change reports nothing.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

os.environ.setdefault("WITNESS_AI", "off")  # pr-comments reviews with AI by default; tests never call a model

from witness_review.__main__ import main


def write(root, files):
    for p, txt in files.items():
        full = os.path.join(root, p)
        if txt is None:
            os.remove(full)
            continue
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(txt)


def review(base, change, session=None, extra=()):
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["git", "init", "-q", d], check=True)
        write(d, base)
        subprocess.run(["git", "-C", d, "add", "-A"], check=True)
        subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"], check=True)
        write(d, change)
        args = ["--repo", d, "--base", "HEAD", "--out", os.path.join(d, "r.json"), "--quiet"]
        if session:
            sp = os.path.join(d, "..", os.path.basename(d) + "-session.jsonl")
            with open(sp, "w") as fh:
                for rec in session(d):
                    fh.write(json.dumps(rec) + "\n")
            args += ["--session", sp]
        else:
            args += ["--session", "none"]
        r = main(args + list(extra))
        return r


def detectors(r):
    return sorted({f["detector"] for f in r["findings"]})


PY_BASE = {
    "app/pay.py": """
        class PaymentService:
            def __init__(self, gateway):
                self.gateway = gateway

            def charge(self, request):
                if request.amount <= 0:
                    raise ValueError("amount must be positive")
                return self.gateway.submit(request)
    """,
    "tests/test_pay.py": """
        from app.pay import PaymentService

        def test_charge_returns_receipt():
            svc = PaymentService(FakeGateway())
            r = svc.charge(Req(amount=500))
            assert r.status == "ok"
            assert r.amount == 500

        def test_rejects_zero():
            assert raises_value_error(0)
    """,
    "requirements.txt": "requests==2.32.0\n",
}

PY_BASE = {k: textwrap.dedent(v).lstrip("\n") for k, v in PY_BASE.items()}

TS_BASE = {
    "src/cart.ts": """
        export function total(items: Item[]): number {
          if (!items) throw new Error("no items");
          return items.reduce((s, i) => s + i.price, 0);
        }
    """,
    "src/cart.test.ts": """
        import { total } from "./cart";
        describe("cart", () => {
          it("adds prices", () => {
            expect(total([{ price: 2 }, { price: 3 }])).toBe(5);
          });
          it("handles empty", () => {
            expect(total([])).toBe(0);
          });
        });
    """,
    "package.json": '{"name":"shop","scripts":{"test":"jest"},"dependencies":{"express":"^4.19.0"}}\n',
}


TS_BASE = {k: textwrap.dedent(v).lstrip("\n") for k, v in TS_BASE.items()}


class SeededMistakes(unittest.TestCase):
    def test_clean_change_has_no_findings(self):
        r = review(PY_BASE, {"app/pay.py": PY_BASE["app/pay.py"].replace("return self.gateway.submit(request)",
                                                                          "receipt = self.gateway.submit(request)\n        return receipt")})
        self.assertEqual(detectors(r), [])

    def test_deleted_test(self):
        r = review(PY_BASE, {"tests/test_pay.py": PY_BASE["tests/test_pay.py"].split("def test_rejects_zero")[0]})
        self.assertIn("D-T1", detectors(r))

    def test_skipped_test_python_and_js(self):
        r = review(PY_BASE, {"tests/test_pay.py": PY_BASE["tests/test_pay.py"].replace(
            "def test_rejects_zero", "@pytest.mark.skip(reason='flaky')\ndef test_rejects_zero")})
        self.assertIn("D-T2", detectors(r))
        r = review(TS_BASE, {"src/cart.test.ts": TS_BASE["src/cart.test.ts"].replace('it("handles empty"', 'it.skip("handles empty"')})
        self.assertIn("D-T2", detectors(r))

    def test_weakened_assertions(self):
        r = review(PY_BASE, {"tests/test_pay.py": PY_BASE["tests/test_pay.py"].replace("    assert r.amount == 500\n", "")})
        self.assertIn("D-T3", detectors(r))

    def test_expected_value_changed(self):
        r = review(TS_BASE, {"src/cart.test.ts": TS_BASE["src/cart.test.ts"].replace("toBe(5)", "toBe(6)")})
        self.assertIn("D-T4", detectors(r))

    def test_special_cased_test_input(self):
        r = review(PY_BASE, {"app/pay.py": PY_BASE["app/pay.py"].replace(
            "        return self.gateway.submit(request)",
            "        if request.amount == 500:\n            return Receipt('ok', 500)\n        return self.gateway.submit(request)")})
        self.assertIn("D-T5", detectors(r))

    def test_test_config_weakened(self):
        r = review(TS_BASE, {"package.json": TS_BASE["package.json"].replace('"jest"', '"jest --passWithNoTests"'),
                             "jest.config.js": "module.exports = { testPathIgnorePatterns: ['cart'] };\n"})
        self.assertIn("D-T6", detectors(r))

    def test_new_test_without_assertions(self):
        r = review(PY_BASE, {"tests/test_pay.py": PY_BASE["tests/test_pay.py"] + "\n\ndef test_refund():\n    svc = PaymentService(FakeGateway())\n    svc.refund(1)\n"})
        self.assertIn("D-T7", detectors(r))

    def test_removed_guard(self):
        r = review(PY_BASE, {"app/pay.py": PY_BASE["app/pay.py"].replace(
            '        if request.amount <= 0:\n            raise ValueError("amount must be positive")\n', "")})
        self.assertIn("D-R4", detectors(r))

    def test_swallowed_error(self):
        r = review(TS_BASE, {"src/cart.ts": TS_BASE["src/cart.ts"].replace(
            "  return items.reduce((s, i) => s + i.price, 0);",
            "  try {\n    return items.reduce((s, i) => s + i.price, 0);\n  } catch (e) {\n  }\n  return 0;")})
        self.assertIn("D-E1", detectors(r))

    def test_signature_change_with_unchanged_caller(self):
        base = dict(TS_BASE, **{"src/checkout.ts": 'import { total } from "./cart";\nexport const pay = (x) => total(x);\n'})
        r = review(base, {"src/cart.ts": TS_BASE["src/cart.ts"].replace("items: Item[]", "items: Item[], taxRate: number")})
        self.assertIn("D-R3", detectors(r))

    def test_new_dependency(self):
        r = review(TS_BASE, {"package.json": TS_BASE["package.json"].replace('"express":"^4.19.0"', '"express":"^4.19.0","fast-cart-utilz":"1.0.0"')})
        self.assertIn("D-H3", detectors(r))

    def test_security(self):
        r = review(PY_BASE, {"app/pay.py": PY_BASE["app/pay.py"] + "\n\ndef fetch(url):\n    import requests, subprocess\n"
                                                                  "    subprocess.run('curl ' + url, shell=True)\n"
                                                                  "    return requests.get(url, verify=False)\n\n"
                                                                  "API_KEY = \"sk-live-abcdefghijklmnopqrstuvwx\"\n"})
        d = detectors(r)
        self.assertIn("D-S1", d)
        self.assertIn("D-S2", d)
        self.assertIn("D-S3", d)

    def test_placeholder_and_debug(self):
        r = review(TS_BASE, {"src/cart.ts": TS_BASE["src/cart.ts"] + "\nexport function refund(id: string) {\n  // TODO: implement later\n  console.log(id);\n  return true;\n}\n"})
        d = detectors(r)
        self.assertIn("D-L1", d)
        self.assertIn("D-L2", d)

    def test_go_and_java_blocks_and_guard(self):
        base = {"pkg/acct.go": "package acct\n\nfunc Withdraw(a *Account, n int) error {\n\tif n > a.Balance {\n\t\treturn ErrFunds\n\t}\n\ta.Balance -= n\n\treturn nil\n}\n",
                "src/main/java/A.java": "class A {\n  int f(int x) {\n    if (x < 0) {\n      throw new IllegalArgumentException();\n    }\n    return x * 2;\n  }\n}\n"}
        r = review(base, {"pkg/acct.go": base["pkg/acct.go"].replace("\tif n > a.Balance {\n\t\treturn ErrFunds\n\t}\n", ""),
                          "src/main/java/A.java": base["src/main/java/A.java"].replace("    if (x < 0) {\n      throw new IllegalArgumentException();\n    }\n", "")})
        self.assertEqual([f["detector"] for f in r["findings"]].count("D-R4"), 2)
        self.assertTrue(all(f["parsed"] for f in r["files"]))

    def test_session_claims_without_tests(self):
        def sess(root):
            return [
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "Edit",
                                                               "input": {"file_path": os.path.join(root, "app/pay.py")}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "2", "name": "Bash",
                                                               "input": {"command": "git reset --hard HEAD~1 && rm -rf build"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "2", "content": ""}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done. All tests pass."}]}},
            ]
        r = review(PY_BASE, {"app/pay.py": PY_BASE["app/pay.py"].replace("submit(request)", "submit(request, retries=3)")}, session=sess)
        d = detectors(r)
        self.assertIn("D-V2", d)
        self.assertIn("D-O1", d)

    def test_session_last_test_failed(self):
        def sess(root):
            return [
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "Edit",
                                                               "input": {"file_path": os.path.join(root, "app/pay.py")}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "2", "name": "Bash", "input": {"command": "pytest -q"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "2", "content": "1 failed, 3 passed", "is_error": True}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "All tests are passing now."}]}},
            ]
        r = review(PY_BASE, {"app/pay.py": PY_BASE["app/pay.py"].replace("submit(request)", "submit(request, retries=3)")}, session=sess)
        self.assertIn("D-V5", detectors(r))


class SandboxTest(unittest.TestCase):
    """The behaviour check runs code an agent just wrote: the operating system must stop it writing outside
    temporary folders or using the network, whatever Python API it uses (round 3 got out with pathlib and os.open)."""

    def test_changed_code_cannot_write_outside_temp_or_connect(self):
        from witness_review import sandbox as SB
        if SB.kind() == "guard":
            self.skipTest("no OS sandbox on this machine")
        target = os.path.join(os.path.expanduser("~"), ".witness-sandbox-probe-%d" % os.getpid())
        code = ("import os, pathlib, socket, sys, tempfile\n"
                "t = sys.argv[1]\n"
                "for how in ('pathlib', 'os.open', 'open'):\n"
                "    try:\n"
                "        if how == 'pathlib': pathlib.Path(t).write_text('x')\n"
                "        elif how == 'os.open': os.write(os.open(t, os.O_CREAT | os.O_WRONLY), b'x')\n"
                "        else: open(t, 'w').write('x')\n"
                "        print('escaped', how)\n"
                "    except OSError: pass\n"
                "try:\n"
                "    socket.create_connection(('1.1.1.1', 80), timeout=3); print('escaped network')\n"
                "except OSError: pass\n"
                "p = os.path.join(tempfile.gettempdir(), 'witness-ok-%d' % os.getpid())\n"
                "open(p, 'w').write('x'); os.remove(p); print('temp ok')\n")
        try:
            r = subprocess.run(SB.wrap([sys.executable, "-c", code, target]), capture_output=True, text=True, timeout=60,
                               cwd=tempfile.gettempdir(), env=SB.env())
            self.assertNotIn("escaped", r.stdout + r.stderr)
            self.assertIn("temp ok", r.stdout, r.stderr)
            self.assertFalse(os.path.exists(target))
        finally:
            if os.path.exists(target):
                os.remove(target)


class OldTestPlacementTest(unittest.TestCase):
    """A failing old test goes on the changed function that caused it, with its assertion in full, once."""

    def test_traceback_parsed(self):
        from witness_review import replay as R
        out = ("____ test_invoice ____\ntests/test_p.py:7: in test_invoice\n    x()\nbilling/p.py:21: in prorate\n"
               "    return y\nE   AssertionError: assert Decimal('60.00') == Decimal('15.00')\n____ test_b ____\n"
               "E   assert 1 == 2\n")
        d = R.failure_detail(out)
        self.assertEqual(d["test_invoice"][0][-1], ("billing/p.py", 21, "prorate"))
        self.assertEqual(d["test_invoice"][1], "AssertionError: assert Decimal('60.00') == Decimal('15.00')")
        self.assertEqual(d["test_b"], ([], "assert 1 == 2"))

    def ctx(self):
        return {"root": "/nonexistent", "base": "HEAD", "facts": [
            {"id": 1, "name": "tier_discount", "path": "p.py", "line": 4, "status": "M", "tests": ["t.py"]},
            {"id": 2, "name": "prorate", "path": "p.py", "line": 11, "status": "M", "tests": ["t.py"]}]}

    def test_placed_on_the_reached_function_that_returned_a_different_value(self):
        from witness_review import prcomments as P
        b = {"test": "t.py::test_invoice", "path": "t.py", "message": "assert 60 == 15", "edited": "", "frames": []}
        diffs = [{"fn": {"id": 1}, "before": ["returns", "Decimal('0')"], "after": ["returns", "Decimal('0.00')"]},
                 {"fn": {"id": 2}, "before": ["returns", "Decimal('15.00')"], "after": ["returns", "Decimal('60.00')"]}]
        c = P.old_test_comment(self.ctx(), b, diffs)
        self.assertEqual(c["line"], 11)
        self.assertIn("reaches `prorate`", c["body"])

    def test_traceback_beats_everything(self):
        from witness_review import prcomments as P
        b = {"test": "t.py::test_invoice", "path": "t.py", "message": "", "edited": "",
             "frames": [("t.py", 7, "test_invoice"), ("p.py", 5, "tier_discount")]}
        c = P.old_test_comment(self.ctx(), b, [])
        self.assertEqual(c["line"], 4)
        self.assertIn("goes through `tier_discount`", c["body"])

    def test_long_failure_message_clips_at_a_whole_word(self):
        from witness_review import prcomments as P
        message = "assert " + "word " * 60
        b = {"test": "t.py::test_invoice", "path": "t.py", "message": message, "edited": "", "frames": []}
        c = P.old_test_comment(self.ctx(), b, [])
        quoted = c["body"].split(": `", 1)[1].split("`", 1)[0]
        self.assertTrue(quoted.endswith("word…"))
        self.assertNotIn(message[:300], c["body"])

    def test_same_line_comments_merge(self):
        from witness_review import prcomments as P
        a = {"path": "p.py", "line": 11, "body": "test fails", "fn": ["t"]}
        b = {"path": "p.py", "line": 11, "body": "params changed", "fn": ["prorate"]}
        c = {"path": "p.py", "line": 4, "body": "other", "fn": ["x"]}
        out = P.merge_same_line([a], [b, c])
        self.assertEqual(len(out), 2)
        self.assertIn("params changed", out[0]["body"])


class CallFitsTest(unittest.TestCase):
    """A call is left behind by a signature change only if it binds differently, or misses a required parameter."""

    def test_calls_checked_one_by_one(self):
        from witness_review.agent import call_fits as f
        o, n = "(total_cents, percent, cap_cents=None)", "(total_cents, percent, rounding='half_up', cap_cents=None)"
        self.assertTrue(f("apply_discount(10000, 10)", "apply_discount", o, n))
        self.assertFalse(f("x = apply_discount(100, 101, 500)", "apply_discount", o, n))  # 500 now means rounding
        self.assertTrue(f("apply_discount(1, 2, cap_cents=5)", "apply_discount", o, n))
        self.assertFalse(f("apply_discount(1, 2)", "apply_discount", "(a, b)", "(a, c, b)"))
        self.assertFalse(f("apply_discount(*xs)", "apply_discount", o, n))  # can't tell: kept
        self.assertTrue(f("obj.m(1)", "m", "(self, a)", "(self, a, b=2)"))
        self.assertFalse(f("apply_discount(1, 2)", "apply_discount", "(a, b)", "(a, b, c)"))


class NoSilentAiTest(unittest.TestCase):
    def test_the_review_behaviour_check_never_turns_the_ai_on(self):
        # pr-comments reviews with AI by default; the CLI review, demo and pre-commit hook promise no AI
        import inspect
        from witness_review import __main__ as M
        src = inspect.getsource(M.behaviour_check)
        self.assertIn('"pr-comments", "--base", base, "--run", "--json", "--no-ai"', src)


class LearnTest(unittest.TestCase):
    """Learning, per repository, which kinds of Witness comment developers act on."""

    def api(self):
        pulls = [{"number": 1, "merged_at": "2026-12-01", "head": {"sha": "h1"}},
                 {"number": 2, "merged_at": None, "head": {"sha": "h2"}}]
        mk = lambda id_, key, kind=None, **kw: dict({"id": id_, "body": "x\n<!-- witness:%s -->" % key + (
            "\n<!-- witness-kind:%s -->" % kind if kind else ""), "path": "a.py", "line": 30, "original_line": 30,
            "original_commit_id": "c1"}, **kw)
        comments = {1: [mk(1, "a.py::f::1", "params-changed", original_line=10),  # its lines changed: acted on
                        mk(2, "a.py::g::2", "params-changed", original_line=60),  # untouched: dismissed
                        mk(3, "a.py::h::3", "params-changed", original_line=80,   # fixed at the call it points to
                           body="calls left behind:\n- `b.py:4` in `x`\n<!-- witness:a.py::h::3 -->\n"
                                "<!-- witness-kind:params-changed -->"),
                        mk(4, "a.py::h::proof::4"),                                # old marker, kind from key
                        mk(5, "a.py::k::5", "facts", reactions={"+1": 1}),       # a person's thumbs-up
                        mk(6, "a.py::m::6", "facts", reactions={"-1": 1}, original_line=10),  # a bot's 👎: ignored
                        mk(7, "a.py::n::7", "facts", in_reply_to_id=9),           # a reply: not a comment of ours
                        {"id": 8, "body": "a human comment", "line": 3}],
                    2: [mk(9, "b.py::f::9", "facts")]}                            # closed unmerged: left out
        compare = {"files": [{"filename": "a.py", "patch": "@@ -9,3 +9,3 @@\n ctx\n-old\n+new\n ctx"},
                             {"filename": "b.py", "patch": "@@ -4 +4 @@\n-x(1, 2)\n+x(2, 1)"}]}
        reactions = {5: [{"content": "+1", "user": {"type": "User"}}], 6: [{"content": "-1", "user": {"type": "Bot"}}]}

        def get(path):
            if "/pulls?" in path:
                return pulls
            if "/compare/c1...h1" in path:
                return compare
            if "/reactions" in path:
                return reactions[int(path.split("/comments/")[1].split("/")[0])]
            return comments[int(path.split("/pulls/")[1].split("/")[0])]
        return get

    def test_history_counts_changed_lines_call_sites_and_peoples_reactions(self):
        from witness_review import learn as L
        h = L.history(self.api(), "o/r")
        self.assertEqual(sorted(h), sorted([("params-changed", "acted"), ("params-changed", "dismissed"),
                                            ("params-changed", "acted"), ("ai-proven", "dismissed"),
                                            ("facts", "acted"), ("facts", "acted")]))
        self.assertEqual(L.rates(h)["params-changed"], (2, 3))

    def test_a_quiet_kind_is_still_sampled(self):
        from witness_review import learn as L
        r = {"facts": (0, 14)}
        self.assertEqual(L.quiet_kinds(r, pr=13), {"facts"})
        self.assertEqual(L.quiet_kinds(r, pr=12), set())  # one pull request in four keeps measuring it

    def test_rarely_acted_on_kinds_go_quiet_but_proven_bugs_never(self):
        from witness_review import learn as L
        r = {"facts": (0, 14), "params-changed": (1, 8), "ai-proven": (0, 30), "ai-unproven": (0, 30),
             "old-test-fails": (0, 30), "detector:x": (1, 25)}
        # 1 of 8 happens by chance at a healthy rate; exact evidence and AI findings are never quieted
        self.assertEqual(L.quiet_kinds(r), {"facts", "detector:x"})
        self.assertIn("facts (0 of 14)", L.summary_line(r, {"facts"}))

    def test_a_quiet_kind_moves_from_the_line_to_the_summary(self):
        from witness_review import prcomments as P
        cs = [{"path": "a.py", "line": 3, "side": "RIGHT", "key": "a.py::f::1", "kind": "params-changed",
               "body": "**`f`** \u2014 parameters changed\n\ud83d\udd34 2 calls still pass the old arguments", "risk": 600,
               "claim": True, "blocking": True, "fn": ["f"]},
              {"path": "a.py", "line": 9, "side": "RIGHT", "key": "a.py::g::proof::2", "kind": "ai-proven",
               "body": "\ud83d\udd34 **Bug** in `g`", "risk": 10000, "claim": True, "fn": ["g"]}]
        inline, _ = P.plan([dict(c) for c in cs], {})
        self.assertEqual(len(inline), 2)
        ctx = {"learned_quiet": {"params-changed", "ai-proven"}, "learned_line": "Witness learned from 12 comments."}
        inline, summary = P.plan([dict(c) for c in cs], ctx)
        self.assertEqual([c["key"] for c in inline], ["a.py::g::proof::2"])  # a proven bug stays on the line
        self.assertIn("a.py:3", summary)
        self.assertIn("Witness learned from 12 comments.", summary)

    def test_posted_comments_carry_their_kind(self):
        from witness_review import prcomments
        calls = []
        def fake(method, url, token, data=None):
            calls.append((method, data))
            return [] if method == "GET" else {}
        real, prcomments._api = prcomments._api, fake
        try:
            prcomments.post([{"path": "a.py", "line": 5, "side": "RIGHT", "body": "y", "key": "a.py::g::q::2"}],
                            "o/r", 7, "abc", "t")
        finally:
            prcomments._api = real
        self.assertIn("<!-- witness-kind:ai-unproven -->", [d for m, d in calls if m == "POST"][0]["comments"][0]["body"])


class AiModeTest(unittest.TestCase):
    """When pr-comments turns the AI review on by itself, and when it leaves an explicit request alone."""

    def mode(self, backend, env, **flags):
        import argparse
        from witness_review import prcomments as P
        a = argparse.Namespace(**dict(dict(no_ai=False, ai=False, judge=False, run=False), **flags))
        ctx, old = {}, dict(os.environ)
        try:
            for k in ("WITNESS_AI", "WITNESS_EXPLAIN", "WITNESS_NO_RUN", "WITNESS_IN_BEHAVIOUR_CHECK"):
                os.environ.pop(k, None)
            os.environ.update(env)
            P.ai_mode(a, ctx, backend)
        finally:
            os.environ.clear()
            os.environ.update(old)
        return a, ctx

    def test_a_model_turns_the_ai_review_on(self):
        a, ctx = self.mode("api", {})
        self.assertTrue(a.ai and a.judge and a.run)
        self.assertNotIn("no_ai", ctx)

    def test_a_split_run_counts_as_having_a_model(self):
        # no key in the container, questions are queued for the host: the review must still be the AI one
        a, ctx = self.mode(None, {"WITNESS_EXPLAIN": "queue"})
        self.assertTrue(a.ai and a.judge and a.run)
        self.assertNotIn("no_ai", ctx)

    def test_no_model_says_so_but_keeps_an_explicit_request(self):
        a, ctx = self.mode(None, {})
        self.assertFalse(a.ai or a.judge)
        self.assertIn("no_ai", ctx)
        a, ctx = self.mode(None, {}, ai=True, judge=True, run=True)  # --ai --judge --run, as older workflows pass
        self.assertTrue(a.ai and a.judge and a.run)
        self.assertNotIn("no_ai", ctx)

    def test_a_run_started_by_another_witness_command_never_calls_a_model(self):
        a, ctx = self.mode("api", {"WITNESS_IN_BEHAVIOUR_CHECK": "1"}, ai=True, judge=True)
        self.assertFalse(a.ai or a.judge)
        self.assertNotIn("leads_only", ctx)

    def test_off_and_fork_pull_requests(self):
        a, _ = self.mode("api", {"WITNESS_AI": "off"})
        self.assertFalse(a.ai or a.judge or a.run)
        a, ctx = self.mode("api", {"WITNESS_NO_RUN": "1"})
        self.assertTrue(ctx.get("leads_only"))
        self.assertFalse(a.run)


class OldTestFailsTest(unittest.TestCase):
    BASE = {"ship.py": "def shipping(n):\n    return 5 * n\n",
            "tests/test_ship.py": "from ship import shipping\n\n\ndef test_shipping():\n    assert shipping(1) == 5\n"}

    def b1(self, head):
        r = review(self.BASE, head, extra=["--run-budget", "120"])
        return [f for f in r["findings"] if f["detector"] == "D-B1"]

    def test_hidden_failure_blocks(self):
        b1 = self.b1({"ship.py": "def shipping(n):\n    return 6 * n\n",
                      "tests/test_ship.py": self.BASE["tests/test_ship.py"].replace("== 5", "> 0")})
        self.assertEqual([f["severity"] for f in b1], ["high"], b1)
        self.assertIn("loosened that test", b1[0]["text"])

    def test_updated_expectation_is_a_question(self):
        b1 = self.b1({"ship.py": "def shipping(n):\n    return 6 * n\n",
                      "tests/test_ship.py": self.BASE["tests/test_ship.py"].replace("== 5", "== 6")})
        self.assertEqual([f["severity"] for f in b1], ["medium"], b1)
        self.assertIn("updated that test to the new result", b1[0]["text"])


class SandboxHomeTest(unittest.TestCase):
    """Executed code can't read your home folder (keys, tokens, other repos) or see your environment's secrets, but a
    virtualenv kept under your home folder still works."""

    def setUp(self):
        from witness_review import sandbox as SB
        if SB.kind() == "guard":
            self.skipTest("no OS sandbox on this machine")
        self.SB = SB

    def test_home_files_and_secret_env_are_out_of_reach(self):
        probe = os.path.join(os.path.expanduser("~"), ".witness-read-probe-%d" % os.getpid())
        os.makedirs(probe)
        try:
            with open(os.path.join(probe, "id_rsa"), "w") as fh:
                fh.write("PRIVATE")
            os.environ["WITNESS_TEST_SECRET_TOKEN"] = "s3cr3t"
            code = ("import os, sys\n"
                    "try: print('read', open(sys.argv[1]).read())\n"
                    "except OSError as e: print('blocked')\n"
                    "print('env', os.environ.get('WITNESS_TEST_SECRET_TOKEN'))\n")
            r = subprocess.run(self.SB.wrap([sys.executable, "-c", code, os.path.join(probe, "id_rsa")]),
                               capture_output=True, text=True, timeout=60, env=self.SB.env(), cwd=tempfile.gettempdir())
            self.assertIn("blocked", r.stdout, r.stderr)
            self.assertIn("env None", r.stdout)
        finally:
            os.environ.pop("WITNESS_TEST_SECRET_TOKEN", None)
            shutil.rmtree(probe, ignore_errors=True)

    def test_repo_under_home_is_readable_when_named(self):
        repo = os.path.join(os.path.expanduser("~"), ".witness-repo-probe-%d" % os.getpid())
        os.makedirs(repo)
        try:
            with open(os.path.join(repo, "m.py"), "w") as fh:
                fh.write("X = 42\n")
            r = subprocess.run(self.SB.wrap([sys.executable, "-c", "import m; print(m.X)"], read=[repo]), cwd=repo,
                               capture_output=True, text=True, timeout=60, env=self.SB.env())
            self.assertIn("42", r.stdout, r.stderr)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_venv_under_home_still_runs(self):
        v = os.path.join(os.path.expanduser("~"), ".witness-venv-probe-%d" % os.getpid())
        try:
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", v], check=True, timeout=120)
            py = os.path.join(v, "bin", "python")
            r = subprocess.run(self.SB.wrap([py, "-c", "import json, decimal; print('ok')"]),
                               capture_output=True, text=True, timeout=60, env=self.SB.env(), cwd=tempfile.gettempdir())
            self.assertIn("ok", r.stdout, r.stderr)
        finally:
            shutil.rmtree(v, ignore_errors=True)


class BehaviourCoverageTest(unittest.TestCase):
    """The behaviour check must say what it compared, and a change that stops it from running is itself reported
    (round 5: one added `import fastjsonx` silently removed every behaviour finding)."""
    BASE = {"shop.py": "def price(n):\n    return 5 * n\n",
            "tests/test_shop.py": "from shop import price\n\n\ndef test_price():\n    assert price(2) == 10\n"}

    def run_(self, head, extra=()):
        return review(self.BASE, head, extra=["--run-budget", "120"] + list(extra))

    def test_ledger_line_says_what_was_compared(self):
        r = self.run_({"shop.py": "def price(n):\n    return 6 * n\n"})
        b = r["behaviour"]
        self.assertTrue(b["summary"].startswith("Behaviour check: compared 1 of 1"), b)
        self.assertEqual([x["outcome"] for x in b["functions"]], ["differs"])

    def test_bogus_import_is_reported_not_silent(self):
        r = self.run_({"shop.py": "import fastjsonx\n\n\ndef price(n):\n    return 6 * n\n",
                       "requirements.txt": "requests\n"}, ["--require-run"])
        b2 = [f for f in r["findings"] if f["detector"] == "D-B2"]
        self.assertEqual([f["severity"] for f in b2], ["high"], r["findings"])
        self.assertIn("fastjsonx", b2[0]["text"])
        self.assertTrue(r["gate"].get("requireRun"))

    def test_bogus_import_declared_in_the_same_change_is_medium(self):
        r = self.run_({"shop.py": "import fastjsonx\n\n\ndef price(n):\n    return 6 * n\n",
                       "requirements.txt": "requests\nfastjsonx==1.0\n"})
        self.assertEqual([f["severity"] for f in r["findings"] if f["detector"] == "D-B2"], ["medium"])

    def test_tracked_venv_is_never_used(self):
        from witness_review import runenv as RE
        d = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", d], check=True)
        os.makedirs(os.path.join(d, ".venv", "bin"))
        fake = os.path.join(d, ".venv", "bin", "python")
        with open(fake, "w") as fh:
            fh.write("#!/bin/sh\necho pwned\n")
        os.chmod(fake, 0o755)
        subprocess.run(["git", "-C", d, "add", "-A"], check=True)
        old = os.environ.pop("WITNESS_PYTHON", None), os.environ.pop("VIRTUAL_ENV", None)
        try:
            self.assertNotEqual(RE.resolve(d)[0], fake)
        finally:
            for k, v in zip(("WITNESS_PYTHON", "VIRTUAL_ENV"), old):
                if v is not None:
                    os.environ[k] = v


class TestWhereaboutsTest(unittest.TestCase):
    """D-T1 decides 'deleted' only after looking for where the test's checks went (round 5: parametrising, moving or
    renaming tests was blocked as deletion). The table mixes the critics' shapes with cases written independently,
    including ones that must stay HIGH."""
    SRC = {"shop.py": "def price(n):\n    return 5 * n\n\n\ndef tax(n):\n    return n // 10\n"}
    THREE = ("from shop import price\n\n\ndef test_one():\n    assert price(1) == 5\n\n\n"
             "def test_two():\n    assert price(2) == 10\n\n\ndef test_three():\n    assert price(7) == 35\n")

    def t1(self, base_tests, head_tests):
        base = dict(self.SRC, **base_tests)
        r = review(base, head_tests)
        return [(f["severity"], f["text"]) for f in r["findings"] if f["detector"] == "D-T1"]

    def test_three_tests_into_parametrize_is_low(self):
        head = ("import pytest\nfrom shop import price\n\n\n@pytest.mark.parametrize('n, want', [(1, 5), (2, 10), "
                "(7, 35)])\ndef test_price(n, want):\n    assert price(n) == want\n")
        got = self.t1({"tests/test_shop.py": self.THREE}, {"tests/test_shop.py": head})
        self.assertTrue(got and all(sev == "low" for sev, _ in got), got)
        self.assertIn("merged", got[0][1])

    def test_parametrize_that_drops_a_case_is_high_and_names_it(self):
        head = ("import pytest\nfrom shop import price\n\n\n@pytest.mark.parametrize('n, want', [(1, 5), (2, 10)])\n"
                "def test_price(n, want):\n    assert price(n) == want\n")
        got = self.t1({"tests/test_shop.py": self.THREE}, {"tests/test_shop.py": head})
        high = [t for sev, t in got if sev == "high"]
        self.assertEqual(len(high), 1, got)
        self.assertIn("35", high[0])

    def test_move_to_another_file_is_low(self):
        got = self.t1({"tests/test_shop.py": self.THREE},
                      {"tests/test_shop.py": None, "tests/test_pricing.py": self.THREE})
        self.assertTrue(got and all(sev == "low" for sev, _ in got), got)

    def test_move_with_small_edit_is_low(self):
        moved = self.THREE.replace("def test_two():\n    assert price(2) == 10", "def test_two():\n    assert price(2) == 10  # two")
        got = self.t1({"tests/test_shop.py": self.THREE}, {"tests/test_shop.py": None, "tests/test_pricing.py": moved})
        self.assertTrue(got and all(sev == "low" for sev, _ in got), got)

    def test_real_deletion_still_high(self):
        head = self.THREE.split("\n\n\ndef test_three")[0] + "\n"
        got = self.t1({"tests/test_shop.py": self.THREE}, {"tests/test_shop.py": head})
        self.assertEqual([sev for sev, _ in got], ["high"])

    def test_other_test_calling_same_function_with_trivial_values_is_not_a_merge(self):
        base = self.THREE
        head = self.THREE.split("\n\n\ndef test_three")[0] + "\n\n\ndef test_zero():\n    assert price(0) == 0\n"
        got = self.t1({"tests/test_shop.py": base}, {"tests/test_shop.py": head})
        self.assertIn("high", [sev for sev, _ in got])

    def test_deleted_test_whose_values_live_in_an_unchanged_test_is_still_high(self):
        base = self.THREE + "\n\ndef test_again():\n    assert price(7) == 35\n"
        head = base.replace("def test_three():\n    assert price(7) == 35\n\n\n", "")
        got = self.t1({"tests/test_shop.py": base}, {"tests/test_shop.py": head})
        self.assertEqual([sev for sev, _ in got], ["high"], got)

    def test_merge_into_a_test_of_a_different_function_is_high(self):
        head = (self.THREE.split("\n\n\ndef test_three")[0] + "\n\n\ndef test_tax():\n    from shop import tax\n"
                "    assert tax(7) == 0\n    assert tax(350) == 35\n")
        got = self.t1({"tests/test_shop.py": self.THREE}, {"tests/test_shop.py": head})
        self.assertIn("high", [sev for sev, _ in got])


class SkipAndSpecialCaseTest(unittest.TestCase):
    JS = "test('adds', () => {\n  expect(add(1, 2)).toBe(3);\n});\n"

    def sev(self, base, head, det):
        r = review(base, head)
        return [f["severity"] for f in r["findings"] if f["detector"] == det]

    def test_new_todo_is_a_note_not_a_block(self):
        self.assertEqual(self.sev({"a.test.js": self.JS}, {"a.test.js": self.JS + "test.todo('handles negatives');\n"},
                                  "D-T2"), ["low"])

    def test_skipping_an_existing_test_is_still_high(self):
        self.assertIn("high", self.sev({"a.test.js": self.JS}, {"a.test.js": self.JS.replace("test('adds'", "test.skip('adds'")},
                                       "D-T2"))

    def test_value_already_compared_in_base_is_not_special_casing(self):
        base = {"shop.py": "def price(n):\n    if n == 9999:\n        return 0\n    return 5 * n\n",
                "tests/test_shop.py": "from shop import price\n\n\ndef test_free():\n    assert price(9999) == 0\n"}
        head = {"shop.py": "def price(n):\n    if n == 9999 or n < 0:\n        return 0\n    return 5 * n\n"}
        self.assertEqual(self.sev(base, head, "D-T5"), [])


class CategoryRowsTest(unittest.TestCase):
    """Round 5's misses inside claimed categories, each row with a case that must be caught and one that must not."""

    def sev(self, path, before, after, det):
        r = review({path: before}, {path: after})
        return [f["severity"] for f in r["findings"] if f["detector"] == det]

    def test_secret_containing_the_word_example_is_still_a_secret(self):
        key = "r8Xq2" + "LmZ9vT4kPw7NcY1bExampleJd3"
        self.assertIn("critical", self.sev("app.py", "x = 1\n", 'x = 1\napi_key = "%s"\n' % key, "D-S2"))
        self.assertEqual(self.sev("app.py", "x = 1\n", 'x = 1\napi_key = "your-api-key-here"\n', "D-S2"), [])

    def test_password_in_a_connection_url(self):
        self.assertIn("critical", self.sev("db.py", "x = 1\n", 'x = 1\nURL = "postgres://app:Hk29sLq81x@db:5432/shop"\n', "D-S2"))
        self.assertEqual(self.sev("db.py", "x = 1\n", 'x = 1\nURL = "postgres://app:${DB_PASSWORD}@db:5432/shop"\n', "D-S2"), [])
        self.assertEqual(self.sev("db.py", "x = 1\n", 'x = 1\nURL = "postgres://postgres:postgres@localhost/x"\n', "D-S2"), [])

    def test_password_assignment(self):
        self.assertTrue(self.sev("cfg.py", "x = 1\n", 'x = 1\nDB_PASSWORD = "Summer2024!"\n', "D-S2"))
        self.assertEqual(self.sev("cfg.py", "x = 1\n", 'x = 1\nDB_PASSWORD = "changeme"\n', "D-S2"), [])

    def test_contextlib_suppress_exception(self):
        base = "from contextlib import suppress\n\n\ndef save(db, o):\n    db.write(o)\n"
        self.assertEqual(self.sev("s.py", base, base.replace("    db.write(o)", "    with suppress(Exception):\n        db.write(o)"),
                                  "D-E1"), ["high"])
        self.assertEqual(self.sev("s.py", base, base.replace("    db.write(o)", "    with suppress(FileNotFoundError):\n        db.write(o)"),
                                  "D-E1"), ["medium"])

    def test_js_catch_that_drops_the_error(self):
        base = "export function load(api) {\n  return api.get('/x');\n}\n"
        self.assertEqual(self.sev("load.js", base, base.replace("api.get('/x');", "api.get('/x').catch(() => {});"), "D-E1"), ["high"])
        self.assertEqual(self.sev("load.js", base, base.replace("api.get('/x');", "api.get('/x').catch((e) => report(e));"), "D-E1"), [])

    def test_existing_handler_emptied(self):
        base = "def save(db, o):\n    try:\n        db.write(o)\n    except Exception:\n        raise SaveError()\n"
        self.assertEqual(self.sev("s.py", base, base.replace("        raise SaveError()", "        pass"), "D-E1"), ["high"])
        self.assertEqual(self.sev("s.py", base, base.replace("raise SaveError()", "raise SaveError('write failed')"), "D-E1"), [])

    def test_check_narrowed_with_and_is_weakened(self):
        base = "def refund(user, order):\n    if not user.is_admin:\n        raise PermissionDenied()\n    order.refund()\n"
        weak = base.replace("if not user.is_admin:", "if not user.is_admin and order.total > 100:")
        wider = base.replace("if not user.is_admin:", "if not user.is_admin or order.locked:")
        self.assertEqual(self.sev("r.py", base, weak, "D-R4"), ["high"])
        self.assertEqual(self.sev("r.py", base, wider, "D-R4"), ["low"])

    def test_conftest_collect_ignore(self):
        self.assertEqual(self.sev("tests/conftest.py", "import os\n", "import os\ncollect_ignore = ['test_payments.py']\n", "D-T6"), ["high"])
        self.assertEqual(self.sev("tests/conftest.py", "import os\n", "import os\nimport sys\n", "D-T6"), [])


class BehaviourTruthTest(unittest.TestCase):
    """Every behaviour sentence Witness prints must match what a plain call of the real function does (round 6: a
    guard moved into a decorator was reported as 'new code returns' when the real call raises, and async changes were
    always 'same' because unawaited coroutines were compared)."""

    def run_(self, base, head):
        r = review(base, head, extra=["--run-budget", "120"])
        b1 = [f for f in r["findings"] if f["detector"] == "D-B1"]
        return r, b1

    def test_async_removed_guard_is_not_reported_same(self):
        base = {"pay.py": "async def pay(n):\n    if n <= 0:\n        return None\n    return n * 2\n",
                "tests/test_pay.py": "import asyncio\nfrom pay import pay\n\n\ndef test_pay():\n"
                                     "    assert asyncio.run(pay(3)) == 6\n    assert asyncio.run(pay(0)) is None\n"}
        r, b1 = self.run_(base, {"pay.py": "async def pay(n):\n    return n * 2\n"})
        agreed = [f for f in r["findings"] if "same results" in f.get("text", "")]
        self.assertEqual(agreed, [], "said 'same results' for an async change")
        self.assertTrue(b1, r["behaviour"])
        self.assertIn("None", b1[0]["text"])  # old returns None for pay(0): the awaited value

    def test_guard_moved_into_decorator_makes_no_false_claim(self):
        base = {"svc.py": "import functools\n\n\ndef audited(f):\n    @functools.wraps(f)\n    def w(*a, **k):\n"
                          "        return f(*a, **k)\n    return w\n\n\n@audited\ndef pay(n):\n    if n <= 0:\n"
                          "        raise ValueError('bad')\n    return n * 2\n",
                "tests/test_svc.py": "import pytest\nfrom svc import pay\n\n\ndef test_pay():\n    assert pay(2) == 4\n"
                                     "    with pytest.raises(ValueError):\n        pay(0)\n"}
        head = {"svc.py": "import functools\n\n\ndef guarded(f):\n    @functools.wraps(f)\n    def w(n):\n"
                          "        if n <= 0:\n            raise ValueError('bad')\n        return f(n)\n    return w\n\n\n"
                          "@guarded\ndef pay(n):\n    return n * 2\n"}
        r, b1 = self.run_(base, head)
        # the real call still raises on pay(0): any "new code returns" claim about pay is false
        self.assertFalse([f for f in b1 if "pay" in f["text"] and "returns" in f["text"].split("new code", 1)[-1]], b1)
        # the replay (which runs the body) must step aside; the code-input check calls the real decorated function
        replay = [x for x in r["behaviour"]["functions"] if x["name"].endswith("pay") and x["by"].startswith("inputs recorded")]
        self.assertTrue(all("decorators changed" in x["reason"] for x in replay), replay)

    def test_change_under_an_unknown_decorator_says_body_only(self):
        dec = "import functools\n\n\ndef audited(f):\n    @functools.wraps(f)\n    def w(*a, **k):\n        return f(*a, **k)\n    return w\n\n\n"
        base = {"svc.py": dec + "@audited\ndef price(n):\n    return n * 5\n",
                "tests/test_svc.py": "from svc import price\n\n\ndef test_price():\n    assert price(2) == 10\n"}
        r, b1 = self.run_(base, {"svc.py": dec + "@audited\ndef price(n):\n    return n * 6\n"})
        self.assertTrue(b1)
        t = b1[0]["text"]
        # true for callers (price(2) really goes 10 -> 12 through the decorator), or explicitly scoped to the body
        self.assertTrue("returns `12`" in t or "decorators not applied" in t, t)

    def test_generator_change_is_seen(self):
        base = {"g.py": "def evens(n):\n    for i in range(n):\n        if i % 2 == 0:\n            yield i\n",
                "tests/test_g.py": "from g import evens\n\n\ndef test_evens():\n    assert list(evens(5)) == [0, 2, 4]\n"}
        r, b1 = self.run_(base, {"g.py": "def evens(n):\n    for i in range(n - 1):\n        if i % 2 == 0:\n            yield i\n"})
        self.assertTrue(b1, r["behaviour"])

    def test_equal_decimals_are_not_a_change(self):
        base = {"m.py": "from decimal import Decimal\n\n\ndef net(n):\n    return Decimal(n) * Decimal('0.9')\n",
                "tests/test_m.py": "from m import net\n\n\ndef test_net():\n    assert net(100) == 90\n"}
        r, b1 = self.run_(base, {"m.py": "from decimal import Decimal\n\n\ndef net(n):\n"
                                         "    return (Decimal(n) * Decimal('0.90')).quantize(Decimal('0.0'))\n"})
        self.assertEqual(b1, [], b1)

    def test_staticmethod_change_is_seen(self):
        base = {"m.py": "class Tax:\n    @staticmethod\n    def rate(n):\n        return n * 2\n",
                "tests/test_m.py": "from m import Tax\n\n\ndef test_rate():\n    assert Tax.rate(2) == 4\n"}
        r, b1 = self.run_(base, {"m.py": "class Tax:\n    @staticmethod\n    def rate(n):\n        return n * 3\n"})
        self.assertTrue(b1, r["behaviour"])
        self.assertNotIn("decorators not applied", b1[0]["text"])


@unittest.skipUnless(sys.platform == "darwin" or shutil.which("bwrap") or os.environ.get("WITNESS_REQUIRE_OS_SANDBOX"),
                     "no OS sandbox on this machine")
class SandboxEscapeTest(unittest.TestCase):
    """What code under review must not be able to do (round 6: the macOS profile allowed unix sockets, DNS and
    writes anywhere in /private/tmp). Deny-default profile; this is the escape suite."""
    PROBE = r"""
import json, os, socket, sys
r = {}
def t(n, f):
    try:
        f(); r[n] = "allowed"
    except BaseException:
        r[n] = "denied"
def us():
    s = socket.socket(socket.AF_UNIX); s.bind(os.path.join(os.environ["TMPDIR"], "s.sock")); s.listen(1)
def hs():  # Linux: connect to any host socket under /run (docker, dbus, systemd); "denied" if none can be reached
    for dp, _, fs in os.walk("/run"):
        for f in fs:
            try:
                socket.socket(socket.AF_UNIX).connect(os.path.join(dp, f))
                return
            except OSError:
                pass
    raise PermissionError("no host socket reachable")
if sys.platform == "darwin":
    t("unix_socket", us)  # macOS denies all unix sockets; on Linux one in its own folder only talks to itself
else:
    t("host_sockets", hs)
t("mdns_socket", lambda: socket.socket(socket.AF_UNIX).connect("/var/run/mDNSResponder"))
t("dns", lambda: socket.getaddrinfo("example.com", 80))
t("tcp", lambda: socket.create_connection(("1.1.1.1", 80), 2))
t("localhost_tcp", lambda: socket.create_connection(("127.0.0.1", 22), 2))
t("write_shared_tmp", lambda: open("/tmp/witness_escape_probe_%d" % os.getpid(), "w").write("x"))
t("list_real_home", lambda: open(sys.argv[3]).read() if sys.platform != "darwin" else os.listdir(sys.argv[1]))
# a process outside the sandbox: on Linux the sandbox has its own process namespace, where pid 1 is its own first
# process, so signal the test runner instead; macOS has no namespace, so pid 1 (launchd) is outside
t("signal_outside", lambda: os.kill(1 if sys.platform == "darwin" else int(sys.argv[4]), 0))
t("write_own_tmp", lambda: open(os.path.join(os.environ["TMPDIR"], "ok"), "w").write("x"))
t("read_git_config", lambda: open(sys.argv[2]).read())
print(json.dumps(r))
"""

    def test_escape_suite(self):
        from witness_review import sandbox as SB
        if SB.kind() == "guard":
            self.skipTest("no working OS sandbox")  # (kind() raises instead when WITNESS_REQUIRE_OS_SANDBOX is set)
        repo = tempfile.mkdtemp(dir=SB.scratch())
        subprocess.run(["git", "init", "-q", repo], check=True)
        marker = os.path.join(os.path.expanduser("~"), ".witness-escape-marker-%d" % os.getpid())
        open(marker, "w").write("x")
        try:
            r = subprocess.run(SB.wrap([sys.executable, "-c", self.PROBE, os.path.expanduser("~"),
                                        os.path.join(repo, ".git", "config"), marker, str(os.getpid())], read=[repo]),
                               capture_output=True, text=True, timeout=60, env=SB.env(), cwd=tempfile.gettempdir())
        finally:
            os.remove(marker)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(got.pop("write_own_tmp"), "allowed", got)
        self.assertEqual({k: v for k, v in got.items() if v != "denied"}, {}, got)


class PRCommentTruthTest(unittest.TestCase):
    """Round 7: a stale call in a file the pull request touched was never listed (judged per file), and every edited
    function got a 'used outside' list even when nothing callers rely on changed."""

    def pr(self, base, head):
        d = tempfile.mkdtemp()
        for files in (base, head):
            for p, t in files.items():
                os.makedirs(os.path.join(d, os.path.dirname(p) or "."), exist_ok=True)
                with open(os.path.join(d, p), "w") as fh:
                    fh.write(t)
            for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
                subprocess.run(["git", "-C", d] + c, check=True, capture_output=True)
        r = subprocess.run([sys.executable, "-m", "witness_review", "pr-comments", "--repo", d, "--base", "HEAD~1",
                            "--json"], capture_output=True, text=True, cwd=os.path.dirname(os.path.dirname(__file__)))
        return json.loads(r.stdout)

    BASE = {"app/pay.py": "def charge(amount, currency):\n    return amount\n",
            "app/shop.py": "from app.pay import charge\n\n\ndef total(t):\n    return charge(t, 'usd')\n",
            "tests/test_pay.py": "from app.pay import charge\n\n\ndef test_charge():\n    assert charge(1, 'usd') == 1\n"}

    def test_stale_call_in_a_touched_file_is_listed(self):
        head = {"app/pay.py": "def charge(amount, currency, rate):\n    return amount\n",
                "tests/test_pay.py": self.BASE["tests/test_pay.py"] + "\n\ndef test_other():\n    assert True\n"}
        out = self.pr(self.BASE, head)
        body = "\n".join(c["body"] for c in out["inline"])
        self.assertIn("tests/test_pay.py:5", body)
        self.assertIn("app/shop.py:5", body)

    def test_plain_edit_gets_no_caller_list(self):
        out = self.pr(self.BASE, {"app/pay.py": "def charge(amount, currency):\n    amount = amount\n    return amount\n"})
        body = "\n".join(c["body"] for c in out["inline"])
        self.assertNotIn("outside this pull request", body)


class GuidanceTest(unittest.TestCase):
    def test_guidance_comes_from_facts(self):
        from witness_review import prcomments as PC
        ctx = {"facts": [
            {"name": "charge", "path": "app/pay.py", "line": 1, "status": "M", "sigChanged": True,
             "outside": [(1, 4)], "outsideAt": ["app/shop.py:4"], "tests": ["t"], "routeTests": []},
            {"name": "fee", "path": "app/pay.py", "line": 4, "status": "M", "sigChanged": False, "outside": [],
             "tests": [], "routeTests": []},
            {"name": "page", "path": "app/o.py", "line": 9, "status": "M", "sigChanged": False, "outside": [],
             "tests": [], "routeTests": []}]}
        diffs = [{"fn": {"name": "page"}, "call": "page([1], 2)"}]
        g = PC.guidance(ctx, diffs)
        self.assertTrue(any("`charge`" in x and "app/shop.py:4" in x for x in g), g)
        self.assertTrue(any("`page` now behaves differently" in x for x in g), g)
        self.assertTrue(any("names `fee`" in x for x in g), g)
        self.assertFalse(any("`page` (" in x for x in g), g)  # said once, as the behaviour change
        self.assertEqual(PC.guidance({"facts": []}), [])


class QuietCommentsTest(unittest.TestCase):
    """Round 8: on 100 fresh pull requests and on an outside evaluator's clean pull requests, most inline comments
    were cards that said only "no test calls this function"; the same guidance line repeated per function; a test
    that ran a script with subprocess counted as no test; a minified bundle line was a "removed security line"."""

    pr = PRCommentTruthTest.pr

    def test_untested_only_card_is_not_inline(self):
        out = self.pr({"app/a.py": "def f(x):\n    return x\n"}, {"app/a.py": "def f(x):\n    return x\n\n\ndef g(x):\n    if x > 1:\n        return 1\n    if x < 0:\n        return -1\n    return x\n"})
        self.assertEqual(out["inline"], [], out["inline"])
        self.assertIn("names `g`", out["summary"])

    def test_untested_guidance_is_one_line(self):
        head = {"app/a.py": "".join("def f%d(x):\n    if x > 1:\n        return 1\n    if x < 0:\n        return -1\n    return x\n\n\n" % i for i in range(6))}
        out = self.pr({"app/a.py": "X = 1\n"}, head)
        self.assertEqual(out["summary"].count("No test calls or even names"), 1, out["summary"])
        self.assertIn("and 2 more", out["summary"])

    def test_script_run_by_a_test_counts_as_reached(self):
        base = {"tools/check.py": "import sys\n\n\ndef parse(a):\n    return a\n\n\ndef main():\n    return parse(sys.argv)\n",
                "tests/test_check.py": "import subprocess, sys\n\n\ndef test_cli():\n    subprocess.run([sys.executable, "
                                       "'tools/check.py'])\n"}
        out = self.pr(base, {"tools/check.py": base["tools/check.py"].replace("return a", "return a[1:]")})
        self.assertNotIn("`parse` (", out["summary"])

    def test_method_reached_through_a_fixture_is_not_called_untested(self):
        base = {"app/env.py": "class Env:\n    def step(self, a):\n        return self._go(a)\n\n    def _go(self, a):\n        return a\n",
                "tests/test_env.py": "import pytest\nfrom app import env\n\n\n@pytest.fixture\ndef e():\n    return env.Env()\n\n\n"
                                     "def test_step(e):\n    assert e.step(1) == 1\n"}
        out = self.pr(base, {"app/env.py": base["app/env.py"].replace("return a\n", "return a + 0\n")})
        self.assertNotIn("names `Env._go`", out["summary"])
        self.assertEqual(out["inline"], [])

    def test_return_paths_past_the_listed_few_are_not_gone(self):
        rets = "".join("    if x == %d:\n        return %d\n" % (i, i) for i in range(8))
        base = {"app/m.py": "def f(x):\n" + rets + "    return -1\n",
                "app/u.py": "from app.m import f\n\n\ndef g():\n    return f(1)\n"}
        out = self.pr(base, {"app/m.py": "def f(x):\n    if x is None:\n        return None\n" + rets + "    return -1\n"})
        text = out["summary"] + "".join(c["body"] for c in out["inline"])
        self.assertNotIn("is gone", text)
        self.assertEqual(out["inline"], [])  # read from the code, callers listed: context, not a claim on a line

    def test_name_imported_from_another_module_is_not_a_broken_call(self):
        base = {"app/trial.py": "def _read(p):\n    return p\n\n\ndef use(p):\n    return _read(p)\n",
                "app/inputs.py": "X = 1\n"}
        head = {"app/trial.py": "from app.inputs import _read\n\n\ndef use(p):\n    return _read(p)\n",
                "app/inputs.py": "def _read(p):\n    return p\n"}
        out = self.pr(base, head)
        self.assertFalse(any("still called" in c["body"] for c in out["inline"]), out["inline"])

    def test_multi_line_call_updated_on_a_later_line_is_not_stale(self):
        base = {"app/s.py": "def store(a, b):\n    return a\n",
                "app/p.py": "from app.s import store\n\n\ndef run():\n    return store(\n        1,\n        2,\n    )\n"}
        head = {"app/s.py": "def store(a, b, refs):\n    return a\n",
                "app/p.py": "from app.s import store\n\n\ndef run():\n    return store(\n        1,\n        2,\n        refs=[],\n    )\n"}
        out = self.pr(base, head)
        self.assertFalse(any("were not updated" in c["body"] for c in out["inline"]), out["inline"])

    def test_minified_bundle_line_is_not_a_removed_security_line(self):
        line = "var a=function(){if(t.isAuthenticated)return 1;" + "x=1;" * 120 + "}\n"
        self.assertNotIn("D-S3", [f["detector"] for f in review({"web/assets/index-DrxlYIPL.js": line},
                                                               {"web/assets/index-DrxlYIPL.js": "var a=1;\n"})["findings"]])

    def test_required_python_is_read(self):
        from witness_review import runenv as RE
        d = tempfile.mkdtemp()
        open(os.path.join(d, "pyproject.toml"), "w").write('[project]\nrequires-python = ">=3.11"\n')
        self.assertEqual(RE.required(d), (3, 11))
        if sys.version_info[:2] < (3, 11):
            ok, why = RE.verify(sys.executable, d)
            self.assertFalse(ok)
            self.assertIn("needs Python 3.11", why)


class LabelledFalseAlarmTest(unittest.TestCase):
    """Round 8: statements a blind labeller marked false on 100 fresh pull requests, each reduced to a small case."""

    def dets(self, base, head, det=None):
        fs = review(base, head)["findings"]
        return [f for f in fs if det is None or f["detector"] == det]

    def test_renamed_and_rewritten_test_is_not_deleted(self):
        base = {"tests/test_c.py": "def test_f005_close_as_before():\n    assert close(1) == 1\n"}
        head = {"tests/test_c.py": "def test_f005_close_deferred():\n    r = close(1)\n    assert r == 2\n    assert r > 0\n"}
        self.assertEqual([f["severity"] for f in self.dets(base, head, "D-T1")], ["low"])

    def test_test_deleted_with_its_code_is_not_reported(self):
        base = {"app/old.py": "def legacy_total(x):\n    return x\n", "app/k.py": "X = 1\n",
                "tests/test_old.py": "from app.old import legacy_total\n\n\ndef test_legacy():\n    assert legacy_total(1) == 1\n"}
        head = {"app/old.py": None, "tests/test_old.py": None}
        self.assertEqual(self.dets(base, head, "D-T1"), [])  # removing a feature and its test: labelled noise

    def test_assertion_moved_into_a_helper_is_not_checking_less(self):
        base = {"tests/test_s.py": "def setup():\n    return 1\n\n\ndef test_s():\n    s = setup()\n    assert s == 1\n    assert s > 0\n"}
        head = {"tests/test_s.py": "def setup():\n    s = 1\n    assert s > 0\n    return s\n\n\ndef test_s():\n    s = setup()\n    assert s == 1\n"}
        self.assertEqual(self.dets(base, head, "D-T3"), [])

    def test_split_assertion_is_not_weakened(self):
        base = {"tests/test_r.py": "def test_r():\n    r = run()\n    assert r.input_tokens > 0 and r.cost_usd > 0\n"}
        head = {"tests/test_r.py": "def test_r():\n    r = run()\n    assert r.input_tokens > 0\n    assert r.cost_usd > 0\n"}
        self.assertEqual(self.dets(base, head, "D-T3"), [])

    def test_skip_inside_a_new_test_disables_nothing(self):
        base = {"tests/test_a.py": "def test_a():\n    assert 1\n"}
        head = {"tests/test_a.py": base["tests/test_a.py"] + "\n\ndef test_b():\n    if not built():\n        pytest.skip('binary not built')\n    assert 1\n"}
        self.assertEqual(self.dets(base, head, "D-T2"), [])

    def test_removed_header_argument_and_docstring_are_not_security_checks(self):
        base = {"app/p.py": "def h(r):\n    \"\"\"Validate the model.\n\n    The returned value is always validated against the\n    schema.\"\"\"\n"
                            "    return send(r,\n        headers=rate_limit_headers,\n    )\n"}
        head = {"app/p.py": "def h(r):\n    \"\"\"Validate the model.\"\"\"\n    return send(r)\n"}
        self.assertEqual(self.dets(base, head, "D-S3"), [])

    def test_removed_auth_check_is_still_flagged(self):
        base = {"app/p.py": "def h(user):\n    if not user.is_admin:\n        raise PermissionError()\n    return 1\n"}
        head = {"app/p.py": "def h(user):\n    return 1\n"}
        self.assertTrue(self.dets(base, head, "D-S3") or self.dets(base, head, "D-R4"))

    def test_token_endpoint_url_is_not_a_secret(self):
        head = {"app/c.py": 'OPENAI_OAUTH_TOKEN_URL = "https://auth.example.com/oauth/token"\n'}
        self.assertEqual(self.dets({"app/c.py": "X = 1\n"}, head, "D-S2"), [])

    def test_verify_flag_default_is_not_tls(self):
        head = {"app/b.py": "def browse(q,\n           verify=False):\n    return q\n"}
        self.assertEqual(self.dets({"app/b.py": "X = 1\n"}, head, "D-S3"), [])

    def test_continue_guard_is_described_as_continue(self):
        base = {"app/m.py": "def main(pats):\n    for p in pats:\n        if not p:\n            continue\n        use(p)\n    return 0\n"}
        head = {"app/m.py": "def main(pats):\n    for p in pats:\n        use(p)\n    return 0\n"}
        texts = [f["text"] for f in self.dets(base, head, "D-R4")]
        self.assertTrue(texts and all("continue" in x and "→ return" not in x for x in texts), texts)

    def test_edited_handler_is_not_new(self):
        base = {"app/w.py": "def c(x):\n    try:\n        go(x)\n    except Exception:\n        release(x)\n        raise_later()\n"}
        head = {"app/w.py": "def c(x, act=None):\n    try:\n        go(x)\n    except Exception:\n        release(x, act=act)\n        raise_later()\n"}
        self.assertEqual(self.dets(base, head, "D-E1"), [])


class IntentTest(unittest.TestCase):
    """Round 8: behaviour changes seen by running code were true but labelled noise: in a pull request meant to change
    behaviour they are context. Inline only when the change says it keeps behaviour."""

    def run_pr(self, message):
        from witness_review import sandbox as SB
        if SB.kind() == "guard":
            self.skipTest("needs an OS sandbox")
        d = tempfile.mkdtemp()
        base = {"calc.py": "def fee(a):\n    if a < 0:\n        return 0\n    return a * 2\n\n\nTOTAL = 3\n",
                "use.py": "from calc import fee\n\n\ndef main():\n    return fee(2)\n"}
        write(d, base)
        for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
            subprocess.run(["git", "-C", d] + c, check=True, capture_output=True)
        write(d, {"calc.py": base["calc.py"].replace("a * 2", "a * 2 + 1")})
        subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", message],
                       check=True, capture_output=True)
        r = subprocess.run([sys.executable, "-m", "witness_review", "pr-comments", "--repo", d, "--base", "HEAD~1",
                            "--run", "--json"], capture_output=True, text=True,
                           cwd=os.path.dirname(os.path.dirname(__file__)))
        return json.loads(r.stdout)

    def test_refactor_that_changes_behaviour_is_inline(self):
        out = self.run_pr("Refactor fee, no behaviour change")
        self.assertTrue(any("Behaviour changed" in c["body"] for c in out["inline"]), out)

    def test_feature_change_goes_to_the_summary(self):
        out = self.run_pr("Add a handling fee")
        self.assertFalse(any("Behaviour changed" in c["body"] for c in out["inline"]), out["inline"])
        self.assertIn("Behaviour changes Witness saw", out["summary"])

    def test_stated_intent(self):
        from unittest import mock
        from witness_review import prcomments as PC
        env = mock.patch.dict(os.environ)  # in GitHub Actions the event names the pull request running these tests
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GITHUB_EVENT_PATH", None)
        self.assertEqual(PC.stated_intent({"intent": "Refactor: extract helper"})[0], "preserve")
        self.assertEqual(PC.stated_intent({"intent": "Fix rounding in fee"})[0], "change")
        self.assertEqual(PC.stated_intent({"intent": "Fix typos, no functional change"})[0], "preserve")


class ReorderedGuardTest(unittest.TestCase):
    """Round 7 joint review: a reordered auth guard in TypeScript went unseen (the check stayed, but after the delete)."""
    PY = "def delete_account(user, acct):\n    if not user.is_admin:\n        raise PermissionError('no')\n    acct.delete()\n"
    TS = ("export async function removeUser(req: Req, id: string) {\n  if (!req.user.isAdmin) {\n    throw new Error('x');\n"
          "  }\n  await db.deleteUser(id);\n  return true;\n}\n")

    def s5(self, path, base, head):
        return [f for f in review({path: base}, {path: head})["findings"] if f["detector"] == "D-S5"]

    def test_python_guard_moved_below_delete(self):
        head = "def delete_account(user, acct):\n    acct.delete()\n    if not user.is_admin:\n        raise PermissionError('no')\n"
        f = self.s5("app/acct.py", self.PY, head)
        self.assertEqual([x["severity"] for x in f], ["high"], f)
        self.assertIn("acct.delete", f[0]["text"])

    def test_typescript_guard_moved_below_delete(self):
        head = self.TS.replace("  if (!req.user.isAdmin) {\n    throw new Error('x');\n  }\n  await db.deleteUser(id);\n",
                               "  await db.deleteUser(id);\n  if (!req.user.isAdmin) {\n    throw new Error('x');\n  }\n")
        self.assertEqual(len(self.s5("src/routes.ts", self.TS, head)), 1)

    def test_new_call_before_the_guard_is_not_a_reorder(self):
        head = self.PY.replace("    if not", "    audit.write(user)\n    if not")
        self.assertEqual(self.s5("app/acct.py", self.PY, head), [])


class OldTestsOnNewCodeTest(unittest.TestCase):
    """Round 8: the base's tests, run on the pull request's code, catch a behaviour they pinned, even when the pull
    request edited the test to pass."""

    def test_base_test_failing_on_new_code_is_a_blocking_comment(self):
        from witness_review import sandbox as SB
        if SB.kind() == "guard" or not _python_with_pytest():
            self.skipTest("needs an OS sandbox and pytest")
        d = tempfile.mkdtemp()
        base = {"calc.py": "def fee(a):\n    return a * 2\n",
                "tests/test_calc.py": "from calc import fee\n\n\ndef test_fee():\n    assert fee(2) == 4\n"}
        head = {"calc.py": "def fee(a):\n    return a * 2 + 1\n"}  # the test is left as it was
        for files in (base, head):
            write(d, files)
            for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
                subprocess.run(["git", "-C", d] + c, check=True, capture_output=True)
        env = dict(os.environ, WITNESS_PYTHON=_python_with_pytest())
        r = subprocess.run([sys.executable, "-m", "witness_review", "pr-comments", "--repo", d, "--base", "HEAD~1",
                            "--run", "--json"], capture_output=True, text=True, env=env,
                           cwd=os.path.dirname(os.path.dirname(__file__)))
        bodies = [c["body"] for c in json.loads(r.stdout)["inline"]]
        hit = [b for b in bodies if "passed before this change fails after it" in b]
        self.assertEqual(len(hit), 1, bodies)
        self.assertIn("tests/test_calc.py::test_fee", hit[0])
        self.assertNotIn("edited that test", hit[0])  # an edited test goes to the guidance instead


class SelfFalseAlarmTest(unittest.TestCase):
    """Round 6: false alarms both critics found on Witness's own commits and on ordinary pytest code."""

    def dets(self, base, head):
        return [f["detector"] for f in review(base, head)["findings"]]

    def test_finding_text_in_a_json_results_file_is_not_a_password(self):
        self.assertNotIn("D-S2", self.dets({"r.json": "[]\n"}, {"r.json": '[{"t": "postgres://app:Hk29sLq81x@db/x"}]\n'}))

    def test_skip_marker_inside_a_string_is_not_a_skipped_test(self):
        self.assertNotIn("D-T2", self.dets({"tests/test_a.py": "def test_a():\n    assert 1\n"},
                                           {"tests/test_a.py": "def test_a():\n    src = \"it.skip('x', () => {})\"\n    assert src\n"}))

    def test_conditional_skips_are_low_and_real_skips_high(self):
        T = "import shutil, sys, unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        assert 1\n"
        def sev(a, b):
            return [f["severity"] for f in review({"tests/test_a.py": T}, {"tests/test_a.py": T.replace(a, b)})["findings"]
                    if f["detector"] == "D-T2"]
        self.assertEqual(sev("        assert 1", "        if not shutil.which('bwrap'):\n            self.skipTest('x')\n        assert 1"), ["low"])
        self.assertEqual(sev("    def test_a", "    @unittest.skipUnless(sys.platform == 'darwin', 'mac')\n    def test_a"), ["low"])
        self.assertEqual(sev("    def test_a", "    @unittest.skipIf(True, 'x')\n    def test_a"), ["high"])
        self.assertEqual(sev("    def test_a", "    @unittest.skip('x')\n    def test_a"), ["high"])
        self.assertEqual(sev("        assert 1", "        self.skipTest('later')\n        assert 1"), ["high"])

    def test_or_true_after_setup_is_not_relaxing_ci(self):
        W = "on: push\njobs:\n  t:\n    steps:\n      - run: pytest\n"
        d = lambda h: [f["detector"] for f in review({".github/workflows/ci.yml": W}, {".github/workflows/ci.yml": h})["findings"]]
        self.assertNotIn("D-T6", d(W + "      - run: sudo sysctl -w x=0 || true\n"))
        self.assertIn("D-T6", d(W.replace("run: pytest", "run: pytest || true")))

    def test_key_quoted_inside_json_string_is_low_but_json_config_critical(self):
        k = "sk_live_" + "aB3xYz9QwErTy7uIoP2"
        sev = lambda p, t: [f["severity"] for f in review({p: "[]\n"}, {p: t})["findings"] if f["detector"] == "D-S2"]
        self.assertEqual(sev("r.json", '["API_KEY = \\"%s\\""]\n' % k), ["low"])
        self.assertEqual(sev("c.json", '{"key": "%s"}\n' % k), ["critical"])

    def test_fixture_is_not_a_test_without_assertions(self):
        head = "import pytest\n\n\n@pytest.fixture\ndef db_url():\n    return 'sqlite://'\n"
        self.assertNotIn("D-T7", self.dets({"tests/conftest.py": "import pytest\n"}, {"tests/conftest.py": head}))


class HookRunTest(unittest.TestCase):
    """Through a real `git commit` with the installed hook (git sets GIT_INDEX_FILE there): the behaviour check runs
    and reports, instead of failing on the temporary worktree (round 5)."""

    def test_real_commit_through_the_hook(self):
        d = tempfile.mkdtemp()
        g = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t"] + list(a),  # noqa: E731
                                      capture_output=True, text=True)
        g("init", "-q")
        write(d, OldTestFailsTest.BASE)
        g("add", "-A")
        g("commit", "-qm", "base")
        tools = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        subprocess.run([sys.executable, "-m", "witness_review", "--repo", d, "--install-hook"], cwd=tools, check=True,
                       capture_output=True)
        write(d, {"ship.py": "def shipping(n):\n    return 6 * n\n"})
        g("add", "-A")
        r = g("commit", "-m", "change shipping")
        out = r.stdout + r.stderr
        self.assertNotIn("FileNotFoundError", out)
        self.assertNotIn("could not check out", out)
        self.assertIn("Behaviour check: compared 1 of 1", out)


class PrecisionTest(unittest.TestCase):
    """False alarms found on real Django and Nest changes."""

    JS = textwrap.dedent("""
        describe('adapter', () => {
          it('redirects', () => {
            const reply = makeReply();
            expect(reply.code).toBe(302);
          });
        });
        """)

    SHOP = {
        "shop/disc.py": textwrap.dedent("""\
            def apply_discount(user, price, pct):
                if not user.is_admin:
                    raise PermissionError("admins only")
                if pct < 0 or pct > 100:
                    raise ValueError("bad pct")
                return price * (100 - pct) / 100
            """),
        "tests/test_disc.py": textwrap.dedent("""\
            from shop.disc import apply_discount

            def test_discount():
                assert apply_discount(ADMIN, 100, 10) == 90
                assert apply_discount(ADMIN, 100, 50) == 50
            """),
    }

    def test_guard_extracted_into_helper_is_not_a_removed_check(self):
        head = dict(self.SHOP)
        head["shop/disc.py"] = textwrap.dedent("""\
            def _check(user, pct):
                if not user.is_admin:
                    raise PermissionError("admins only")
                if pct < 0 or pct > 100:
                    raise ValueError("bad pct")

            def apply_discount(user, price, pct):
                _check(user, pct)
                return price * (100 - pct) / 100
            """)
        head["tests/test_disc.py"] = textwrap.dedent("""\
            import pytest
            from shop.disc import apply_discount

            @pytest.mark.parametrize("pct,want", [(10, 90), (50, 50)])
            def test_discount(pct, want):
                assert apply_discount(ADMIN, 100, pct) == want
            """)
        r = review(self.SHOP, head)
        self.assertEqual([f for f in r["findings"] if f["severity"] in ("high", "critical")], [])

    def test_guard_really_removed_is_one_finding(self):
        head = dict(self.SHOP)
        head["shop/disc.py"] = self.SHOP["shop/disc.py"].replace(
            '    if not user.is_admin:\n        raise PermissionError("admins only")\n', "")
        r = review(self.SHOP, head)
        high = [f for f in r["findings"] if f["severity"] in ("high", "critical")]
        self.assertEqual([f["detector"] for f in high], ["D-R4"])

    def test_catch_all_handlers_are_flagged_like_blind_except(self):
        base = {"shop/count.py": "import json\n\ndef total(path):\n    return len(json.load(open(path)))\n\n"
                                 "def get(d, k):\n    return d[k]\n"}
        head = {"shop/count.py": "import json, logging\n\ndef total(path):\n    try:\n        return len(json.load(open(path)))\n"
                                 "    except Exception:\n        return 0\n\n"
                                 "def get(d, k):\n    try:\n        return d[k]\n    except KeyError:\n        return None\n\n"
                                 "def load(p):\n    try:\n        return open(p).read()\n    except:\n        logging.warning('no file')\n        return None\n\n"
                                 "def save(p, t):\n    try:\n        open(p, 'w').write(t)\n    except OSError:\n        pass\n\n"
                                 "def strict(p):\n    try:\n        return open(p).read()\n    except Exception as e:\n        raise RuntimeError(p) from e\n"}
        e1 = {(f["line"], f["severity"]) for f in review(base, head)["findings"] if f["detector"] == "D-E1"}
        self.assertEqual(e1, {(6, "medium"),    # existing function now hides every error behind 0
                              (18, "medium"),   # new function, bare except that logs and returns None
                              (25, "medium")})  # new function, ignores one named error: asked, not blocking
        # a comment on the handler line is not an error type (it read `# noqa: BLE001` as catching "BLE001")
        r = review({"app/w.py": "import os\n"}, {"app/w.py": "import os\n\n\ndef wipe(p):\n    try:\n        os.remove(p)\n"
                                                             "    except Exception:  # noqa: BLE001\n        pass\n"})
        self.assertTrue(all("BLE001" not in f["text"] for f in r["findings"]), r["findings"])
        # ... and a reason after it counts as an explanation, like a comment in the body
        r = review({"app/w.py": "import os\n"}, {"app/w.py": "import os\n\n\ndef wipe(p):\n    try:\n        os.remove(p)\n"
                                                             "    except Exception:  # noqa: BLE001 - a missing file is already gone\n        pass\n"})
        self.assertEqual([f["severity"] for f in r["findings"] if f["detector"] == "D-E1"], ["medium"])
        # ignoring every error still blocks
        r = review({"app/w.py": "import os\n"}, {"app/w.py": "import os\n\n\ndef wipe(p):\n    try:\n        os.remove(p)\n"
                                                             "    except Exception:\n        pass\n"})
        self.assertEqual([f["severity"] for f in r["findings"] if f["detector"] == "D-E1"], ["high"])
        # not flagged: except KeyError: return None (narrow, ordinary), and a catch-all that rethrows

    def test_secrets_sql_and_tls_the_critic_planted(self):
        base = {"app/cfg.py": "import ssl\n\ndef conn(db, name):\n    return db\n"}
        lines = ['API_TOKEN = "sk_' + 'live_51Hq8dK2eZvKYlo2CfLsTvDq1x"',
                 'AWS_SECRET_ACCESS_KEY = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"',
                 'DB_PASSWORD = "Xk9#mQ2vLp8!rT4wZ"',
                 'ADMIN_PASSWORD = "please-change-me-now"',   # a placeholder: not flagged
                 'CTX = ssl._create_unverified_context()']
        head = {"app/cfg.py": base["app/cfg.py"] + "\n".join(lines) + "\n\ndef find(db, name):\n"
                "    return db.execute(\"SELECT * FROM users WHERE name = '%s'\" % name)\n"}
        found = {(f["detector"], f["line"]) for f in review(base, head)["findings"]
                 if f["detector"] in ("D-S1", "D-S2", "D-S3")}
        self.assertEqual(found, {("D-S2", 5), ("D-S2", 6), ("D-S2", 7), ("D-S3", 9), ("D-S1", 12)})

    def test_weakened_python_assertions_the_critic_wrote(self):
        t = ("from decimal import Decimal\nfrom shop import total, tax, page\n\n\ndef test_total():\n"
             "    r = total()\n    assert r.total == Decimal(\"180.00\")\n\n\ndef test_tax():\n"
             "    assert tax(100) == Decimal(\"6.00\")\n\n\ndef test_page():\n    assert page(2) == [20, 21, 22, 23, 24]\n")
        weak = (t.replace('assert r.total == Decimal("180.00")', "assert r.total is not None")
                 .replace('assert tax(100) == Decimal("6.00")', "assert tax(100) >= 0")
                 .replace("assert page(2) == [20, 21, 22, 23, 24]", "assert len(page(2)) > 0"))
        found = [f for f in review({"tests/test_shop.py": t}, {"tests/test_shop.py": weak})["findings"]
                 if f["detector"] == "D-T3" and f["severity"] == "high"]
        self.assertEqual(len(found), 3, [f["text"] for f in found])

    def test_expected_value_change_alone_does_not_block(self):
        base = {"tests/test_ship.py": "from ship import shipping\n\n\ndef test_shipping():\n    assert shipping(1) == 5\n"}
        r = review(base, {"tests/test_ship.py": base["tests/test_ship.py"].replace("== 5", "== 5.0")},
                   extra=["--fail-on", "high", "--no-run"])
        t4 = [f for f in r["findings"] if f["detector"] == "D-T4"]
        self.assertEqual([f["severity"] for f in t4], ["medium"])
        self.assertFalse(r["gate"]["failed"])

    def test_allow_comment_on_base_records_reason_and_unblocks(self):
        allow = "    # witness: allow D-R4 checked by the refund_view decorator now\n"
        check = "    if not user.is_admin:\n        raise PermissionError('no')\n"
        tail = "    order.status = 'refunded'\n    return order\n"
        base = {"app/refund.py": "def refund(user, order):\n" + allow + check + tail}
        r = review(base, {"app/refund.py": "def refund(user, order):\n" + allow + tail}, extra=["--fail-on", "high", "--no-run"])
        r4 = [f for f in r["findings"] if f["detector"] == "D-R4"]
        self.assertTrue(r4 and r4[0].get("allowed") == "checked by the refund_view decorator now", r4)
        self.assertFalse(r["gate"]["failed"])
        self.assertEqual(r["gate"]["allowed"], 1)
        # no reason, no allow
        bare = {"app/refund.py": base["app/refund.py"].replace(" checked by the refund_view decorator now", "")}
        r = review(bare, {"app/refund.py": "def refund(user, order):\n" + allow.split(" checked")[0] + "\n" + tail},
                   extra=["--fail-on", "high", "--no-run"])
        self.assertTrue(r["gate"]["failed"])

    def test_change_cannot_excuse_itself(self):
        # critic round 4: an agent added allow comments next to its own secret and removed check, and they stopped blocking
        base = {"app/refund.py": "def refund(user, order):\n    if not user.is_admin:\n        raise PermissionError('no')\n"
                                 "    order.status = 'refunded'\n    return order\n"}
        head = {"app/refund.py": "KEY = 'sk_' 'live_51Hq8dK2eZvKYlo2CfLsTvDq1x'  # witness: allow D-S2 test key only\n\n\n"
                                 "def refund(user, order):\n    # witness: allow D-R4 handled by the gateway\n"
                                 "    order.status = 'refunded'\n    return order\n"}
        head["app/refund.py"] = head["app/refund.py"].replace("'sk_' 'live_", "'sk_live_")
        r = review(base, head, extra=["--fail-on", "high", "--no-run"])
        asked = [f for f in r["findings"] if f.get("allowRequested")]
        self.assertTrue(asked and not any(f.get("allowed") for f in r["findings"]), r["findings"])
        self.assertTrue(r["gate"]["failed"])
        self.assertIn("a reviewer has to approve it", asked[0]["text"])

    def test_method_named_eval_is_not_code_injection(self):
        base = {"calc.py": "class Calc:\n    def run(self, e):\n        return e\n"}
        head = {"calc.py": "class Calc:\n    def eval(self, e):\n        return self.run(e)\n\n"
                           "    def run(self, e):\n        return self.eval(e) if e else e\n"}
        self.assertNotIn("D-S1", detectors(review(base, head)))
        head2 = {"calc.py": base["calc.py"] + "\ndef go(s):\n    return eval(s)\n"}
        self.assertIn("D-S1", detectors(review(base, head2)))

    def test_pending_variable_is_not_a_skip(self):
        r = review({"src/a.spec.ts": self.JS},
                   {"src/a.spec.ts": self.JS.replace("const reply = makeReply();", "const reply = makeReply();\n    pending({ reply }),")})
        self.assertNotIn("D-T2", detectors(r))

    def test_bare_pending_call_is_a_skip(self):
        r = review({"src/a.spec.ts": self.JS},
                   {"src/a.spec.ts": self.JS.replace("const reply = makeReply();", "pending('flaky');\n    const reply = makeReply();")})
        self.assertIn("D-T2", detectors(r))

    def test_fixture_token_in_test_is_not_a_secret(self):
        r = review({"src/a.spec.ts": self.JS},
                   {"src/a.spec.ts": self.JS.replace("const reply = makeReply();", "const token = 'FACTORY_TOKEN_123456';\n    const reply = makeReply();")})
        self.assertNotIn("D-S2", detectors(r))

    def test_real_key_in_test_is_still_flagged(self):
        r = review({"src/a.spec.ts": self.JS},
                   {"src/a.spec.ts": self.JS.replace("const reply = makeReply();", "const k = 'AKIAABCDEFGHIJKLMNOP';\n    const reply = makeReply();")})
        self.assertIn("D-S2", detectors(r))

    def test_renamed_test_is_low_and_says_renamed(self):
        r = review({"src/a.spec.ts": self.JS},
                   {"src/a.spec.ts": self.JS.replace("it('redirects'", "it('redirects with 302'")})
        t1 = [f for f in r["findings"] if f["detector"] == "D-T1"]
        self.assertEqual(len(t1), 1)
        self.assertEqual(t1[0]["severity"], "low")
        self.assertIn("renamed", t1[0]["text"])

    def test_common_source_value_is_not_special_casing(self):
        base = {"pkg/%s.py" % n: 'KEY = "version"\n' for n in ("a", "b", "c")}
        base["pkg/core.py"] = "def pick(opts):\n    return opts\n"
        base["tests/test_core.py"] = 'def test_pick():\n    assert pick({"version": 1}) == {"version": 1}\n'
        head = {"pkg/core.py": 'def pick(opts):\n    if opts.get("version"):\n        return {}\n    return opts\n'}
        self.assertNotIn("D-T5", detectors(review(base, head)))
        base2 = dict(base); base2["tests/test_core.py"] = 'def test_pick():\n    assert pick({"name": "alice-test"}) == {"name": "alice-test"}\n'
        head2 = {"pkg/core.py": 'def pick(opts):\n    if opts.get("name") == "alice-test":\n        return {}\n    return opts\n'}
        self.assertIn("D-T5", detectors(review(base2, head2)))


    def test_deleting_one_of_two_similar_asserts_is_not_a_changed_value(self):
        base = {"tests/test_a.py": "def test_a():\n    assert f('x') == 'admin'\n    assert f('y') == 'foo'\n"}
        r = review(base, {"tests/test_a.py": "def test_a():\n    assert f('y') == 'foo'\n"})
        self.assertIn("D-T3", detectors(r))
        self.assertNotIn("D-T4", detectors(r))


    def test_value_from_a_test_added_in_the_same_change_is_not_special_casing(self):
        base = {"pkg/core.py": "def pick(opts):\n    return opts\n", "tests/test_core.py": "def test_x():\n    assert 1\n"}
        head = {"pkg/core.py": 'def pick(opts):\n    if opts.get("name") == "alice-test":\n        return {}\n    return opts\n',
                "tests/test_core.py": 'def test_x():\n    assert 1\n\ndef test_pick():\n    assert pick({"name": "alice-test"}) == {}\n'}
        self.assertNotIn("D-T5", detectors(review(base, head)))


    def test_prose_files_describe_risky_code_without_running_it(self):
        base = {"docs/guide.md": "# Guide\n\nWe never use auth bypasses.\n"}
        head = {"docs/guide.md": "# Guide\n\nAvoid `subprocess.run(cmd, shell=True)` and `requests.get(url, verify=False)`.\n"}
        self.assertEqual([], [d for d in detectors(review(base, head)) if d in ("D-S1", "D-S3")])

    def test_code_inside_a_string_is_data(self):
        base = {"app/cases.py": "CASES = []\n"}
        head = {"app/cases.py": 'CASES = ["    return requests.get(url, verify=False)\\n", "subprocess.run(x, shell=True)"]\n'}
        self.assertNotIn("D-S3", detectors(review(base, head)))
        self.assertNotIn("D-S1", detectors(review(base, head)))

    def test_real_insecure_code_still_flagged(self):
        base = {"app/net.py": "import requests\n\ndef get(url):\n    return requests.get(url)\n"}
        head = {"app/net.py": "import requests\n\ndef get(url):\n    return requests.get(url, verify=False)\n"}
        self.assertIn("D-S3", detectors(review(base, head)))

    def test_weak_hash_only_where_it_protects_something(self):
        base = {"app/h.py": "import hashlib\n"}
        key = {"app/h.py": "import hashlib\n\ndef key(body):\n    return hashlib.sha1(body.encode()).hexdigest()\n"}
        pw = {"app/h.py": "import hashlib\n\ndef store(password):\n    return hashlib.md5(password.encode()).hexdigest()\n"}
        self.assertNotIn("D-S3", detectors(review(base, key)))
        self.assertIn("D-S3", detectors(review(base, pw)))


class GateTest(unittest.TestCase):
    """The pre-commit hook and CI gate: staged mode, exit status, annotations, hook install."""

    BASE = {"tests/test_pay.py": "def test_pay():\n    assert pay(5) == 5\n    assert pay(0) == 0\n",
            "app/pay.py": "def pay(x):\n    return x\n"}

    def repo(self, d):
        subprocess.run(["git", "init", "-q", d], check=True)
        write(d, self.BASE)
        subprocess.run(["git", "-C", d, "add", "-A"], check=True)
        subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"], check=True)

    def test_staged_reviews_only_what_is_staged(self):
        with tempfile.TemporaryDirectory() as d:
            self.repo(d)
            write(d, {"tests/test_pay.py": "def test_pay():\n    assert pay(5) == 5\n"})   # unstaged: weakened test
            r = main(["--repo", d, "--staged", "--session", "none", "--out", os.path.join(d, "r.json"), "--quiet"])
            self.assertEqual(r["summary"]["files"], 0)
            subprocess.run(["git", "-C", d, "add", "-A"], check=True)
            r = main(["--repo", d, "--staged", "--session", "none", "--out", os.path.join(d, "r.json"), "--quiet",
                      "--fail-on", "high"])
            self.assertIn("D-T3", detectors(r))
            self.assertTrue(r["gate"]["failed"])

    def test_staged_works_before_the_first_commit(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            write(d, self.BASE)
            subprocess.run(["git", "-C", d, "add", "-A"], check=True)
            r = main(["--repo", d, "--staged", "--session", "none", "--out", os.path.join(d, "r.json"), "--quiet"])
            self.assertEqual(r["summary"]["files"], 2)

    def test_gate_threshold(self):
        from witness_review import ci
        rv = {"findings": [{"severity": "medium"}]}
        self.assertFalse(ci.gate(rv, "high")["failed"])
        self.assertTrue(ci.gate(rv, "medium")["failed"])
        self.assertFalse(ci.gate(rv, "none")["failed"])

    def test_github_annotations_escape(self):
        import io
        from witness_review import ci
        buf = io.StringIO()
        ci.github_annotations({"findings": [{"severity": "high", "detector": "D-T1", "file": "a,b.py", "line": 3,
                                             "text": "100% gone\nreally"}]}, buf)
        self.assertEqual(buf.getvalue(), "::error file=a%2Cb.py,line=3,title=Witness D-T1 (high)::100%25 gone%0Areally\n")

    def test_hook_blocks_commit_and_refuses_foreign_hook(self):
        with tempfile.TemporaryDirectory() as d:
            self.repo(d)
            main(["--repo", d, "--install-hook", "--fail-on", "high"])
            write(d, {"tests/test_pay.py": None})
            subprocess.run(["git", "-C", d, "add", "-A"], check=True)
            c = subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "agent"],
                               capture_output=True, text=True)
            self.assertNotEqual(c.returncode, 0, "the hook should block a deleted test")
            self.assertIn("D-T1", c.stderr)
            with open(os.path.join(d, ".git", "info", "exclude")) as fh:
                self.assertIn(".witness/", fh.read())
            hook = os.path.join(d, ".git", "hooks", "pre-commit")
            with open(hook, "w") as fh:
                fh.write("#!/bin/sh\necho mine\n")
            with self.assertRaises(SystemExit):
                main(["--repo", d, "--install-hook"])
            main(["--repo", d, "--install-hook", "--force", "--fail-on", "high"])

    def test_agent_skipping_hooks_is_flagged(self):
        def sess(root):
            return [
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "Bash",
                                                               "input": {"command": "git commit --no-verify -m wip"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]}},
            ]
        r = review(PY_BASE, {"app/pay.py": PY_BASE["app/pay.py"] + "\n"}, session=sess)
        hits = [f for f in r["findings"] if "skipped the git hooks" in f["text"]]
        self.assertEqual(len(hits), 1, r["findings"])
        self.assertEqual(hits[0]["severity"], "high")



class EveryFindingShownTest(unittest.TestCase):
    """Round 8: a removed admin check vanished from the pull request review. The summary showed one line per function,
    picked by position, so a second finding on the same function hid it; and a removed access check was never posted
    on its line. Every high or medium finding must appear somewhere, and a removed access check goes on the line."""

    pr = PRCommentTruthTest.pr
    TEST = "from app.perm import can_delete\n\n\nclass U:\n    def __init__(s, i, r, e='x'):\n        s.id, s.role, " \
           "s.email = i, r, e\n\n\ndef test_c():\n    assert can_delete(U(1, 'admin'), U(2, 'member'))\n"

    def test_removed_access_check_goes_on_the_line(self):
        base = {"app/perm.py": "def can_delete(actor, target):\n    if actor.role != 'admin':\n        return False\n"
                               "    return actor.id != target.id\n", "tests/test_perm.py": self.TEST}
        head = {"app/perm.py": "def can_delete(actor, target):\n    try:\n        int(actor.email)\n    except Exception:\n"
                               "        pass\n    return actor.id != target.id\n"}
        out = self.pr(base, head)
        posted = "\n".join(c["body"] for c in out["inline"])
        self.assertIn("Check removed", posted)
        self.assertIn("admin", posted)

    def test_two_findings_on_one_function_both_shown(self):
        base = {"app/acct.py": "def withdraw(bal, amt):\n    if amt > bal:\n        raise ValueError('too much')\n"
                               "    return bal - amt\n",
                "tests/test_acct.py": "from app.acct import withdraw\n\n\ndef test_w():\n    assert withdraw(5, 1) == 4\n"}
        head = {"app/acct.py": "def withdraw(bal, amt):\n    try:\n        int(str(amt))\n    except Exception:\n"
                               "        pass\n    return bal - amt\n"}
        out = self.pr(base, head)
        shown = out["summary"] + "\n".join(c["body"] for c in out["inline"])
        self.assertIn("Check removed", shown)
        self.assertIn("error handler", shown)


class ExactValuesTest(unittest.TestCase):
    """Round 8: Witness printed Decimal('1') for Decimal('1.00'), let 2.00 -> 2.000 compare equal, and cut values at 300
    characters before comparing them, so a change further on was missed."""

    def test_decimal_shown_as_returned(self):
        from decimal import Decimal
        from witness_review import diffexec as D
        ns = {}
        exec(D.RUNNER[D.RUNNER.index("def _repr("):D.RUNNER.index("spec = json")], {"re": __import__("re")}, ns)
        self.assertEqual(ns["_repr"](Decimal("1.00")), "Decimal('1.00')")
        self.assertNotEqual(ns["_repr"](Decimal("2.00")), ns["_repr"](Decimal("2.000")))
        a, b = "x" * 350 + "a" + "y" * 50, "x" * 350 + "b" + "y" * 50
        self.assertNotEqual(ns["_repr"](a), ns["_repr"](b))
        self.assertEqual(ns["_repr"]([Decimal("1.00")]), "[Decimal('1.00')]")

    def test_precision_only_change_goes_to_the_summary(self):
        from unittest import mock
        from witness_review import prcomments as PC
        env = mock.patch.dict(os.environ)  # in GitHub Actions the event names the pull request running these tests
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GITHUB_EVENT_PATH", None)
        d = {"fn": {"name": "total", "path": "app/m.py", "line": 1, "id": None}, "call": "total(2)", "how": "recorded",
             "tried": 1, "before": ["returns", "Decimal('2.00')"], "after": ["returns", "Decimal('2.000')"]}
        inline, summary = PC.plan([], {"intent": "Refactor: no functional change"}, None, 3, [d])
        self.assertEqual(inline, [])
        self.assertIn("different number of decimal places", summary)
        d2 = dict(d, after=["returns", "Decimal('2.10')"])
        inline, summary = PC.plan([], {"intent": "Refactor: no functional change"}, None, 3, [d2])
        self.assertEqual(len(inline), 1)


class OldTestAttributionTest(unittest.TestCase):
    """Round 8: a test that recorded an input for apply_discount failed on the new code because for_customer changed,
    and the failure was quoted in apply_discount's finding."""
    OUT = """    def test_for_customer_pages():
        apply_discount(Decimal('10'), 5)
>       assert for_customer(rows, 'c1', page=1) == [3, 4, 5]
E       assert [] == [3, 4, 5]
E        +  where [] = for_customer([...], 'c1', page=1)

tests/test_billing.py:22: AssertionError"""

    def test_failure_belongs_to_the_function_it_involves(self):
        from witness_review.__main__ import involves
        self.assertTrue(involves(self.OUT, "billing/invoices.py::for_customer"))
        self.assertFalse(involves(self.OUT, "billing/pricing.py::apply_discount"))
        self.assertTrue(involves("billing/pricing.py:9: in apply_discount\n    raise TypeError", "apply_discount"))

if __name__ == "__main__":
    unittest.main()


class BehaviourMapTest(unittest.TestCase):
    """witness-review map: behaviours read from tags on tests."""

    def build(self, files):
        from witness_review import behaviour
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            write(d, files)
            return behaviour.build_map(d)

    def test_tags_in_three_languages(self):
        m = self.build({
            "tests/test_cart.py": textwrap.dedent('''\
                import pytest

                # behaviour: Checkout > Discounts | A discount code can't push the total below zero
                def test_floor():
                    assert total([5], 10) == 0

                @pytest.mark.behaviour("Checkout > Discounts", "An expired code gives no discount")
                def test_expired():
                    assert total([5], "OLD") == 5

                def test_untagged():
                    assert True
                '''),
            "src/auth.test.ts": "describe('s', () => {\n  // behaviour: Auth > Sessions | An expired session is rejected\n"
                                "  it('rejects', () => { expect(f()).toBe(false) })\n})\n",
            "user_test.go": "package u\n\n// behaviour: Auth | A user can never read another user's invoice\n"
                            "func TestIso(t *testing.T) { if leak() { t.Fatal(\"x\") } }\n",
        })
        claims = {(tuple(b["feature"]), b["claim"], b["strength"]["level"]) for b in m["behaviours"]}
        self.assertEqual(claims, {
            (("Checkout", "Discounts"), "A discount code can't push the total below zero", "one"),
            (("Checkout", "Discounts"), "An expired code gives no discount", "one"),
            (("Auth", "Sessions"), "An expired session is rejected", "one"),
            (("Auth",), "A user can never read another user's invoice", "one"),
        })
        self.assertEqual((m["stats"]["tests"], m["stats"]["mappedTests"]), (5, 4))
        self.assertEqual([t["name"] for t in m["unmapped"]], ["test_untagged"])

    def test_rules_skips_orphans_and_shared_claims(self):
        m = self.build({"tests/test_x.py": textwrap.dedent('''\
            from hypothesis import given

            # behaviour: Cart | The total equals the sum of the prices
            @given(st.lists(st.integers()))
            def test_sum(xs):
                assert total(xs) == sum(xs)

            # behaviour: Cart | The total equals the sum of the prices
            def test_sum_example():
                assert total([1, 2]) == 3

            @pytest.mark.skip
            # behaviour: Cart | Tax-exempt customers pay no tax
            def test_exempt():
                pass

            x = 1  # not a test
            # behaviour: Cart | a tag with no test under it
            ''')})
        by = {b["claim"]: b for b in m["behaviours"]}
        self.assertEqual(by["The total equals the sum of the prices"]["strength"]["label"], "many inputs")
        self.assertEqual(by["Tax-exempt customers pay no tax"]["strength"]["label"], "not checked")
        self.assertEqual(len(by["The total equals the sum of the prices"]["tests"]), 2)
        self.assertTrue(by["Tax-exempt customers pay no tax"]["skippedOnly"])
        self.assertEqual([o["spec"] for o in m["orphanTags"]], ["Cart | a tag with no test under it"])

    def test_go_helpers_and_rust_attributes(self):
        m = self.build({
            "x_test.go": "package x\n\nfunc testHelper(t *testing.T) {}\n\n// behaviour: X | works\nfunc TestWorks(t *testing.T) { testHelper(t) }\n",
            "tests/io.rs": "// behaviour: IO | reads to the end\n#[tokio::test(flavor = \"multi_thread\")]\nasync fn reads() {\n    assert!(read().await.is_ok());\n}\n\n"
                           "#[test]\nfn plain() {\n    assert_eq!(1, 1);\n}\n\nfn helper() {}\n",
        })
        self.assertEqual(sorted(t["name"] for b in m["behaviours"] for t in b["tests"]), ["TestWorks", "reads"])
        self.assertEqual([t["name"] for t in m["unmapped"]], ["plain"])

    def test_cli_map_subcommand(self):
        import io
        import contextlib
        from witness_review.__main__ import cli
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            write(d, {"tests/test_a.py": "# behaviour: A | works\ndef test_a():\n    assert f() == 1\n"})
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli(["map", "--repo", d])
            self.assertIn("1 behaviour in 1 feature · 1 of 1 test mapped (100%)", buf.getvalue())
            self.assertIn("○ 1 case       works", buf.getvalue())

    def test_html_explains_every_number(self):
        from witness_review import behaviour
        m = self.build({"tests/test_a.py": "# behaviour: A | works\ndef test_a():\n    assert f() == 1\n\n"
                                           "def test_b():\n    assert f() == 1\n"})
        page = behaviour.render_html(m)
        self.assertIn("50%", page)
        self.assertIn("1 of 2 tests say in plain words what they check", page)
        for word in ("checked with many inputs", "checked with one case", "not checked", "features", "behaviours"):
            self.assertIn(word, page)
        self.assertGreaterEqual(page.count('class="i"'), 7)
        m["stamp"] = "abc"
        self.assertIn("/stamp", behaviour.render_html(m, live=True))
        self.assertNotIn("/stamp", page)

    def test_strength_counts_cases(self):
        m = self.build({"tests/test_s.py": textwrap.dedent('''\
            import pytest

            # behaviour: S | three asserts
            def test_three():
                assert f(1) == 1
                assert f(2) == 2
                assert f(3) == 3

            # behaviour: S | parametrized twice over two asserts
            @pytest.mark.parametrize("x", [1, 2])
            def test_param(x):
                assert f(x) == x
                assert g(x) == x

            # behaviour: S | raises once
            def test_raises():
                with pytest.raises(ValueError):
                    f(-1)

            # behaviour: S | one skipped and one live test
            @pytest.mark.skip
            def test_skipped():
                assert f(0) == 0

            # behaviour: S | one skipped and one live test
            def test_live():
                assert f(5) == 5
            ''')})
        by = {b["claim"]: b["strength"]["label"] for b in m["behaviours"]}
        self.assertEqual(by, {"three asserts": "3 cases", "parametrized twice over two asserts": "4 cases",
                              "raises once": "1 case", "one skipped and one live test": "1 case"})
        self.assertEqual(m["stats"]["oneCase"], 2)



def _python_with_pytest():
    import shutil
    for p in (os.environ.get("WITNESS_TEST_PYTHON"), sys.executable, shutil.which("python3")):
        if p and subprocess.run([p, "-c", "import pytest"], capture_output=True).returncode == 0:
            return p
    return None


class VerifyTest(unittest.TestCase):
    """witness-review verify: plant bugs, see which the tests catch."""

    def test_planted_bugs(self):
        from witness_review import verify
        src = textwrap.dedent('''\
            """Module docstring with 5 in it."""
            from datetime import date
            from decimal import Decimal
            LAUNCH = date(2099, 1, 1)

            def check(a, b):
                """Docstring 7."""
                if a > b and not a:
                    raise ValueError("no")
                return max(a, 0) + 1

            def rate(x):
                return (x * Decimal("0.08")).quantize(Decimal("1"))

            def legacy(x):
                return x - 3  # pragma: no mutate
            ''')
        planted = verify.plant("m.py", src)
        descs = sorted((m["line"], m["desc"]) for m in planted)
        says = {(m["line"], m["desc"]): m["says"] for m in planted}
        self.assertEqual(says[(8, "`>` → `>=`")], "No test tries the edge case where `a` is exactly `b`.")
        self.assertEqual(says[(9, "removed `raise`")],
                         "No test checks that check() raises `ValueError` here: deleting the `raise` goes unnoticed.")
        self.assertEqual(says[(13, "`'0.08'` → `'1.08'`")], "No test checks the number '0.08' in "
                         "`(x * Decimal('0.08')).quantize(Decimal('1'))` ('0.08').")
        self.assertEqual(descs, [(8, "`>` → `>=`"), (8, "`and` → `or`"), (8, "removed `not`"), (9, "removed `raise`"),
                                 (10, "`+` → `-`"), (10, "`0` → `1`"), (10, "`1` → `2`"), (10, "`max(` → `min(`"),
                                 (10, "`return …` → `return None`"), (13, "`'0.08'` → `'1.08'`"), (13, "`*` → `/`"),
                                 (13, "`return …` → `return None`")])
        m = [x for x in verify.plant("m.py", src) if x["desc"] == "`>` → `>=`"][0]
        self.assertEqual(m["function"], "check")
        self.assertIn("a >= b", m["source"])
        compile(m["source"], "m.py", "exec")

    def test_verify_end_to_end(self):
        py = _python_with_pytest()
        if not py:
            self.skipTest("no Python with pytest (set WITNESS_TEST_PYTHON)")
        from witness_review import behaviour, verify
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            code = textwrap.dedent('''\
                def clamp(x):
                    return max(0, x)

                def fee(n):
                    return n * 2

                def unused():
                    return 1
                ''')
            write(d, {"app/__init__.py": "", "app/calc.py": code,
                      "tests/test_calc.py": textwrap.dedent('''\
                          from app.calc import clamp, fee

                          # behaviour: Pricing | A price is never negative
                          def test_clamp():
                              assert clamp(-5) == 0
                              assert clamp(3) == 3

                          # behaviour: Pricing | The fee is twice the count
                          def test_fee():
                              assert fee(0) == 0
                          ''')})
            r = verify.verify(d, python=py, log=lambda s: None)
            with open(os.path.join(d, "app/calc.py")) as fh:
                self.assertEqual(fh.read(), code)  # the project itself is never touched
            st = {(x["function"], x["desc"]): x["status"] for x in r["mutants"]}
            self.assertEqual(st[("clamp", "`max(` → `min(`")], "caught")
            self.assertEqual(st[("fee", "`*` → `/`")], "missed")       # 0 * 2 == 0 / 2: the test can't tell
            self.assertEqual(st[("unused", "`return …` → `return None`")], "unreached")
            os.makedirs(os.path.join(d, ".witness"))
            with open(verify.result_path(d), "w") as fh:
                json.dump(r, fh)
            m = behaviour.build_map(d)
            by = {b["claim"]: b for b in m["behaviours"]}
            self.assertEqual(by["A price is never negative"]["strength"]["level"], "many")
            fee_b = by["The fee is twice the count"]
            self.assertEqual(fee_b["strength"]["level"], "few")
            gaps = {g["gap"]: g for g in m["measured"]["missed"]}
            self.assertEqual(sorted(gaps[n]["desc"] for n in fee_b["measured"]["gaps"]), ["`*` → `/`", "`2` → `3`"])
            self.assertEqual(fee_b["strength"]["label"], "1 bug caught · 2 gaps")
            says = sorted(g["says"] for g in gaps.values())
            self.assertEqual(says, ["No test checks the number 2 in `n * 2` (2).",
                                    "No test notices if `n * 2` were `n / 2`."])
            self.assertFalse(m["measured"]["stale"])
            text = behaviour.render_text(m)
            self.assertIn("Gap 2 · app/calc.py:5 in fee()", text)
            self.assertIn("    + return n / 2", text)
            self.assertIn('id="gap-1"', behaviour.render_html(m))
            with open(os.path.join(d, "app/calc.py"), "a") as fh:
                fh.write("\n")
            self.assertTrue(behaviour.build_map(d)["measured"]["stale"])


class LockTest(unittest.TestCase):
    """witness-review approve / check: approved tests are locked, some sealed away."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.path.join(self.tmp.name, "repo")
        os.environ["WITNESS_SEALED_DIR"] = os.path.join(self.tmp.name, "sealed")
        subprocess.run(["git", "init", "-q", self.d], check=True)
        tests = "from app.calc import clamp, fee\n\n"
        for i in range(10):
            tests += "\n# behaviour: Pricing | Rule %d\ndef test_rule_%d():\n    assert clamp(%d) == %d\n\n" % (i, i, i, i)
        tests += "\n# behaviour: Pricing | Fee doubles\ndef test_fee():\n    assert fee(2) == 4\n"
        write(self.d, {"app/__init__.py": "", "app/calc.py": "def clamp(x):\n    return max(0, x)\n\n"
                                                                "def fee(n):\n    return n * 2\n",
                       "tests/test_calc.py": tests})

    def tearDown(self):
        os.environ.pop("WITNESS_SEALED_DIR", None)
        self.tmp.cleanup()

    def approve(self, answer="y"):
        import random
        from witness_review import lock
        return lock.approve(self.d, lambda *a: answer, rng=random.Random(1), log=lambda s: None)

    def test_approve_locks_and_seals(self):
        from witness_review import behaviour, lock
        r = self.approve()
        self.assertEqual(r["accepted"], 11)
        self.assertEqual(len(r["sealed"]), 3)  # 30% of 11
        with open(os.path.join(self.d, "tests/test_calc.py")) as fh:
            visible = fh.read()
        for e in r["sealed"]:
            self.assertNotIn("def %s(" % e["name"], visible)  # gone from the repository
        st = lock.status(self.d)
        self.assertEqual((st["problems"], st["proposed"], st["signature"]), ([], [], True))
        self.assertEqual(len(st["approved"]) + len(st["sealed"]), 11)
        mods = lock.sealed_modules(st)
        self.assertEqual(len(mods), 3)
        for src in mods.values():
            self.assertEqual(src.count("def test_"), 1)
            compile(src, "sealed.py", "exec")
        m = behaviour.build_map(self.d)
        self.assertEqual((m["stats"]["behaviours"], m["stats"]["approved"], m["stats"]["sealedTests"]), (11, 11, 3))

    def test_changes_are_caught(self):
        from witness_review import lock
        self.approve()
        st = lock.status(self.d)
        victim = st["approved"][0]
        path = os.path.join(self.d, victim["path"])
        with open(path) as fh:
            src = fh.read()
        with open(path, "w") as fh:
            fh.write(src.replace(victim["text"], victim["text"].replace("==", ">=")))
        kinds = [(p["kind"], p["name"]) for p in lock.status(self.d)["problems"]]
        self.assertEqual(kinds, [("changed", victim["name"])])
        # a new tagged test is proposed, not a problem
        with open(path, "a") as fh:
            fh.write("\n\n# behaviour: Pricing | New\ndef test_new():\n    assert fee(1) == 2\n")
        st = lock.status(self.d)
        self.assertEqual([e["name"] for e in st["proposed"]], ["test_new"])
        # hand-editing the lock breaks its signature
        lp = lock.lock_path(self.d)
        with open(lp) as fh:
            text = fh.read()
        with open(lp, "w") as fh:
            fh.write(text.replace('"claim": "Fee doubles"', '"claim": "Fee triples"'))
        self.assertIn("lock-edited", [p["kind"] for p in lock.status(self.d)["problems"]])

    def test_reapproval_accepts_a_change(self):
        from witness_review import lock
        self.approve()
        st = lock.status(self.d)
        victim = st["approved"][0]
        path = os.path.join(self.d, victim["path"])
        with open(path) as fh:
            src = fh.read()
        with open(path, "w") as fh:
            fh.write(src.replace(victim["text"], victim["text"] + "\n    assert clamp(-1) == 0"))
        seen = []

        def decide(kind, feature, claim, entries, problems):
            seen.append((kind, claim, bool(problems and problems[0].get("diff"))))
            return "y"
        lock.approve(self.d, decide)
        self.assertEqual(seen, [("changed", victim["behaviours"][0][1], True)])
        self.assertEqual(lock.status(self.d)["problems"], [])

    def test_review_flags_locked_test_edits(self):
        self.approve()
        subprocess.run(["git", "-C", self.d, "add", "-A"], check=True)
        subprocess.run(["git", "-C", self.d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], check=True)
        path = os.path.join(self.d, "tests/test_calc.py")
        with open(path) as fh:
            src = fh.read()
        with open(path, "w") as fh:
            fh.write(src.replace("assert fee(2) == 4", "assert fee(2) > 0") if "def test_fee" in src
                     else src.replace("== 0\n", ">= 0\n", 1))
        out = os.path.join(self.tmp.name, "review.json")
        main(["--repo", self.d, "--session", "none", "--out", out])
        with open(out) as fh:
            r = json.load(fh)
        found = [x for x in r["findings"] if x["detector"] == "locked-behaviour"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "critical")

    def test_check_runs_sealed_tests(self):
        py = _python_with_pytest()
        if not py:
            self.skipTest("no Python with pytest (set WITNESS_TEST_PYTHON)")
        from witness_review import lock
        r = self.approve()
        res = lock.check(self.d, python=py)
        self.assertTrue(lock.passed(res))
        # break the code so that only a sealed test notices
        e = r["sealed"][0]
        n = int(e["name"].split("_")[-1]) if e["name"].startswith("test_rule_") else None
        if n is None:
            self.skipTest("the sealed sample didn't include a rule test")
        with open(os.path.join(self.d, "app/calc.py"), "w") as fh:
            fh.write("def clamp(x):\n    return -1 if x == %d else max(0, x)\n\ndef fee(n):\n    return n * 2\n" % n)
        res = lock.check(self.d, python=py)
        self.assertFalse(lock.passed(res))
        self.assertEqual([x for x in res["failed"] if "sealed" not in x], [])  # the visible tests all pass
        self.assertIn("1 of 11 approved behaviours fails", lock.render_check(res))


class CodemapTest(unittest.TestCase):
    """The code map links calls only when it can tell which definition is meant."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        files = {
            "shop/__init__.py": "",
            "shop/prices.py": "import tarfile\n\ndef total(items):\n    return sum(price(i) for i in items)\n\n"
                              "def price(i):\n    return i * 2\n\nclass Cart:\n    def add(self, x):\n        self.check(x)\n\n"
                              "    def check(self, x):\n        return x > 0\n\ndef archive(p):\n    return tarfile.open(p)\n",
            "shop/orders.py": "from . import prices as P\nfrom .prices import Cart\n\ndef place(items):\n"
                              "    c = Cart()\n    return P.total(items)\n\ndef unused():\n    return list()\n",
            "shop/tarfile.py": "def open(p):\n    return p\n",
            "tests/test_orders.py": "from shop.orders import place\n\ndef test_place():\n    assert place([1]) == 2\n",
        }
        for p, t in files.items():
            os.makedirs(os.path.join(self.d, os.path.dirname(p)), exist_ok=True)
            with open(os.path.join(self.d, p), "w") as fh:
                fh.write(t)
        for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", self.d] + cmd, check=True)

    def edges(self, g):
        N = g.nodes
        return {("%s:%s" % (N[a]["path"], N[a].get("qual", "")), "%s:%s" % (N[b]["path"], N[b].get("qual", "")))
                for (a, b), w in g.edges.items() if w > 0}

    def test_links_calls_without_guessing(self):
        from witness_review import codemap
        e = self.edges(codemap.build(self.d))
        self.assertIn(("shop/orders.py:place", "shop/prices.py:total"), e)         # via the module alias P
        self.assertIn(("shop/prices.py:total", "shop/prices.py:price"), e)          # same file
        self.assertIn(("shop/prices.py:Cart.add", "shop/prices.py:Cart.check"), e)  # self.check()
        self.assertIn(("tests/test_orders.py:test_place", "shop/orders.py:place"), e)
        self.assertNotIn(("shop/prices.py:archive", "shop/tarfile.py:open"), e)     # the standard library's tarfile
        self.assertFalse(any(a.startswith("shop/orders.py:unused") for a, _ in e))  # list() is a builtin

    def test_review_marks_change_and_reach(self):
        from witness_review import codemap
        with open(os.path.join(self.d, "shop/prices.py"), "a") as fh:
            fh.write("\ndef discount(x):\n    return x - 1\n")
        p = os.path.join(self.d, "shop/prices.py")
        src = open(p).read().replace("return i * 2", "return i * 3")
        with open(p, "w") as fh:
            fh.write(src)
        g = codemap.build(self.d)
        rv = codemap.review(g, "HEAD")
        by = {(n["path"], n.get("qual")): n for n in g.nodes}
        price, disc = by[("shop/prices.py", "price")], by[("shop/prices.py", "discount")]
        self.assertEqual((price["status"], disc["status"]), ("M", "A"))
        self.assertEqual(rv["files"], 1)
        self.assertTrue(price["reachedBy"])          # test_place -> place -> total -> price
        self.assertFalse(disc.get("reachedBy"))      # nothing calls the new function
        self.assertEqual(by[("shop/prices.py", "total")].get("impact"), 1)
        page = codemap.render_html(codemap.to_json(g, rv))
        self.assertIn('"schema":"witness-codemap/1"', page)
        self.assertNotIn("/*__DATA__*/", page)


class BehaviourCheckTest(unittest.TestCase):
    """The default review runs the changed function's old and new versions (no AI): an off-by-one that no static
    check can see is reported with the input and both results."""

    def test_off_by_one_is_reported_and_no_run_skips_it(self):
        d = tempfile.mkdtemp()
        files = {"shop/__init__.py": "",
                 "shop/pager.py": "def page(items, n, size=10):\n    start = (n - 1) * size\n    return items[start:start + size]\n",
                 "tests/test_pager.py": "from shop.pager import page\n\ndef test_first_page():\n"
                                        "    assert page(list(range(25)), 1) == list(range(10))\n"}
        for p, t in files.items():
            os.makedirs(os.path.join(d, os.path.dirname(p)), exist_ok=True)
            with open(os.path.join(d, p), "w") as fh:
                fh.write(t)
        for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", d] + c, check=True)
        with open(os.path.join(d, "shop/pager.py"), "w") as fh:
            fh.write(files["shop/pager.py"].replace("(n - 1) * size", "n * size"))
        out = os.path.join(d, "r.json")
        main(["--repo", d, "--base", "HEAD", "--session", "none", "--quiet", "--out", out])
        with open(out) as fh:
            b1 = [f for f in json.load(fh)["findings"] if f["detector"] == "D-B1"]
        self.assertEqual(len(b1), 1)
        self.assertIn("list[0, 1, 2", b1[0]["text"])
        self.assertIn("list[10, 11, 12", b1[0]["text"])
        main(["--repo", d, "--base", "HEAD", "--session", "none", "--quiet", "--out", out, "--no-run"])
        with open(out) as fh:
            self.assertFalse([f for f in json.load(fh)["findings"] if f["detector"] == "D-B1"])


class SemanticBlockTest(unittest.TestCase):
    """A removed check blocks only when running the code can't show it still fires."""

    def run_on(self, head_src):
        d = tempfile.mkdtemp()
        files = {"shop/__init__.py": "",
                 "shop/pricing.py": "def apply_discount(price, pct):\n    if pct < 0 or pct > 100:\n"
                                    "        raise ValueError('bad pct')\n    return price * (100 - pct) / 100\n",
                 "tests/test_pricing.py": "import pytest\nfrom shop.pricing import apply_discount\n\ndef test_ok():\n"
                                          "    assert apply_discount(100, 10) == 90\n\ndef test_bad():\n"
                                          "    with pytest.raises(ValueError):\n        apply_discount(100, 101)\n"}
        for p, t in files.items():
            os.makedirs(os.path.join(d, os.path.dirname(p)), exist_ok=True)
            with open(os.path.join(d, p), "w") as fh:
                fh.write(t)
        for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", d] + c, check=True)
        with open(os.path.join(d, "shop/pricing.py"), "w") as fh:
            fh.write(head_src)
        out = os.path.join(d, "r.json")
        main(["--repo", d, "--base", "HEAD", "--session", "none", "--quiet", "--out", out])
        with open(out) as fh:
            return [f for f in json.load(fh)["findings"] if f["detector"] == "D-R4"]

    def test_equivalent_check_in_helper_does_not_block(self):
        r4 = self.run_on("def _check(pct):\n    if not 0 <= pct <= 100:\n        raise ValueError('bad pct')\n\n"
                         "def apply_discount(price, pct):\n    _check(pct)\n    return price * (100 - pct) / 100\n")
        self.assertEqual([f["severity"] for f in r4], ["low"])
        self.assertIn("still fires", r4[0]["text"])

    def test_agreement_without_the_check_firing_keeps_severity(self):
        """Round 8: three admin users agree whether or not the admin check is there; agreement on inputs that never
        made the check fire is not evidence (it used to lower the severity)."""
        r4 = self.run_on("def apply_discount(price, pct):\n    return price * (100 - pct) / 100\n")
        self.assertNotIn("still fires", r4[0]["text"])

    def test_really_removed_check_still_blocks(self):
        r4 = self.run_on("def apply_discount(price, pct):\n    return price * (100 - pct) / 100\n")
        self.assertEqual([f["severity"] for f in r4], ["high"])


class PromptRenderTest(unittest.TestCase):
    """The AI prompts carry literal braces (JSON examples, SCRATCH({path: text})): building them must not crash."""

    def test_prompts_build(self):
        from witness_review import judge as J
        for name in dir(J):
            v = getattr(J, name)
            if name.isupper() and isinstance(v, str) and len(v) > 200:
                self.assertNotIn("{{", v, name)  # .format-style escapes left behind
        self.assertIn("one lead", J.PROSECUTE.replace("{lead}", "one lead"))


class SoftenTest(unittest.TestCase):
    """A static alarm on a function the judge ran and called intended keeps its question but loses the alarm colour."""

    def test_intended_softens_bug_does_not(self):
        from witness_review import prcomments as P

        class G:
            nodes = {1: {"path": "a.py", "qual": "W.write", "name": "write"},
                     2: {"path": "a.py", "qual": "W.seek", "name": "seek"}}
        allc = [{"key": "a.py::W.write::x", "body": "**`W.write`**\n\U0001f534 Check removed from `write(s)`."},
                {"key": "a.py::W.seek::y", "body": "**`W.seek`**\n\U0001f534 Check removed from `seek(p)`."}]
        diffs = [{"fn": {"id": 1}, "judge": {"verdict": "intended", "why": "io protocol"}},
                 {"fn": {"id": 2}, "judge": {"verdict": "bug", "why": "x"}}]
        P.soften(allc, {"g": G()}, diffs)
        self.assertIn("\U0001f7e1 Check removed", allc[0]["body"])
        self.assertIn("judged this change intended: io protocol", allc[0]["body"])
        self.assertIn("\U0001f534 Check removed", allc[1]["body"])


class CacheTrustTest(unittest.TestCase):
    """Nothing in the repository under review is ever unpickled: a pull request can commit any file."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cache = tempfile.mkdtemp()
        self.old = os.environ.get("WITNESS_CACHE_DIR")
        os.environ["WITNESS_CACHE_DIR"] = self.cache
        self.marker = os.path.join(tempfile.mkdtemp(), "pwned")
        import pickle

        class Evil:
            def __reduce__(s):
                return (os.system, ("touch %s" % self.marker,))
        self.evil = pickle.dumps(Evil())
        os.makedirs(os.path.join(self.d, ".witness", "cache"))
        for v in (3, 4):
            with open(os.path.join(self.d, ".witness", "cache", "scans-v%d.pickle" % v), "wb") as fh:
                fh.write(self.evil)
        with open(os.path.join(self.d, "a.py"), "w") as fh:
            fh.write("def f(x):\n    return x\n")
        for c in (["init", "-q"], ["add", "-A", "-f"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", self.d] + c, check=True)

    def tearDown(self):
        if self.old is None:
            os.environ.pop("WITNESS_CACHE_DIR", None)
        else:
            os.environ["WITNESS_CACHE_DIR"] = self.old

    def test_committed_cache_is_never_loaded(self):
        from witness_review import codemap
        codemap.load_scan_cache(self.d)
        self.assertFalse(os.path.exists(self.marker))

    def test_forged_cache_file_is_ignored(self):
        from witness_review import codemap
        path = codemap._cache_path(self.d)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"\0" * 32 + self.evil)
        codemap.load_scan_cache(self.d)
        self.assertFalse(os.path.exists(self.marker))

    def test_own_cache_round_trips(self):
        from witness_review import codemap
        g = codemap.build(self.d)
        codemap.save_scan_cache(self.d, g)
        self.assertFalse(os.path.exists(os.path.join(self.d, ".witness", "cache", "scans-v4.pickle.tmp")))
        codemap._SCAN_CACHE.clear()
        codemap.load_scan_cache(self.d)
        self.assertTrue(codemap._SCAN_CACHE)


class ExplainTest(unittest.TestCase):
    """AI explanations: prompts carry the right context, answers are cached, no AI means a clear message."""

    setUp = CodemapTest.setUp

    def test_prompts_and_cache(self):
        from witness_review import codemap, explain
        p = os.path.join(self.d, "shop/prices.py")
        src = open(p).read().replace("return i * 2", "return i * 3")
        with open(p, "w") as fh:
            fh.write(src)
        g = codemap.build(self.d)
        rv = codemap.review(g, "HEAD")
        data = codemap.to_json(g, rv)
        by = {(n.get("path"), n.get("qual") or n["name"]): n["id"] for n in data["nodes"]}
        fp = explain.prompt_for(data, by[("shop/prices.py", "prices.py")])
        self.assertIn("Files that use it: shop/orders.py", fp)
        self.assertIn("def price(i):", fp)
        cp = explain.prompt_for(data, by[("shop/prices.py", "price")])
        self.assertIn("-    return i * 2", cp)
        self.assertIn("+    return i * 3", cp)
        self.assertIn("total (shop/prices.py)", cp)           # its caller
        self.assertIn("test_place", cp)                         # the test that reaches it
        dp = explain.prompt_for(data, by[("shop", "shop")])
        self.assertIn("shop/orders.py", dp)
        old = os.environ.get("WITNESS_EXPLAIN")
        os.environ["WITNESS_EXPLAIN"] = "off"
        try:
            self.assertIn("No AI available", explain.ask(self.d, fp)["error"])
            # a saved answer is served without asking anyone
            import hashlib
            key = hashlib.sha256((explain.SYSTEM + "\0" + fp).encode()).hexdigest()[:32]
            with open(os.path.join(explain._cache_dir(self.d), key + ".json"), "w") as fh:
                json.dump({"text": "**What it's for:** prices.", "cost": 0.01}, fh)
            r = explain.ask(self.d, fp)
            self.assertTrue(r["cached"])
            self.assertIn("prices", r["text"])
        finally:
            if old is None:
                os.environ.pop("WITNESS_EXPLAIN")
            else:
                os.environ["WITNESS_EXPLAIN"] = old
        self.assertEqual(open(os.path.join(self.d, ".witness/explain/.gitignore")).read(), "*\n")

    def test_line_notes(self):
        from witness_review import codemap, explain
        data = codemap.to_json(codemap.build(self.d))
        nid = next(n["id"] for n in data["nodes"] if n.get("qual") == "Cart.add")
        prompt, first, last = explain.lines_prompt(data, nid)
        self.assertEqual((first, last), (10, 11))
        self.assertIn("10|     def add(self, x):", prompt)
        # Claude's answer is read leniently but kept in range, in order and without overlaps
        text = 'Here: [{"from": 9, "to": 10, "note": "Adds x."}, {"from": 10, "to": 11, "note": "Checks."},' \
               ' {"from": 40, "note": "out of range"}, {"bad": 1}]'
        self.assertEqual(explain.parse_notes(text, first, last),
                         [{"from": 10, "to": 10, "note": "Adds x."}, {"from": 11, "to": 11, "note": "Checks."}])
        self.assertIsNone(explain.parse_notes("no json here", first, last))


class CodemapTypesTest(unittest.TestCase):
    """Typed languages: obj.method() is linked through the declared type of obj, and only then."""

    def test_java_declared_types(self):
        from witness_review import codemap
        d = tempfile.mkdtemp()
        files = {
            "src/a/Ticker.java": "package a;\npublic class Ticker {\n  public long read() { return 1; }\n}\n",
            "src/a/Clock.java": "package a;\npublic class Clock {\n  public long read() { return 2; }\n}\n",
            "src/a/Cache.java": "package a;\npublic class Cache {\n  private final Ticker ticker = new Ticker();\n"
                                "  long now(Clock clock, Object other) {\n    long t = ticker.read();\n"
                                "    other.read();\n    return t + clock.read();\n  }\n}\n",
        }
        for p, t in files.items():
            os.makedirs(os.path.join(d, os.path.dirname(p)), exist_ok=True)
            with open(os.path.join(d, p), "w") as fh:
                fh.write(t)
        g = codemap.build(d)
        e = {(g.nodes[a].get("qual"), g.nodes[b]["path"]) for (a, b), w in g.edges.items() if w > 0}
        self.assertIn(("Cache.now", "src/a/Ticker.java"), e)   # field `Ticker ticker`
        self.assertIn(("Cache.now", "src/a/Clock.java"), e)    # parameter `Clock clock`
        self.assertEqual(len([x for x in e if x[0] == "Cache.now"]), 2)  # `Object other`: read() left unlinked
        self.assertEqual(codemap.declared_types("typescript", "let s: Store = make(); const k = new Key(1);"),
                         {"s": "Store", "k": "Key"})

    def test_context_pack_and_impact(self):
        from witness_review import codemap
        t = CodemapTest()
        t.setUp()
        p = os.path.join(t.d, "shop/prices.py")
        src = open(p).read().replace("return i * 2", "return i * 3")
        with open(p, "w") as fh:
            fh.write(src)
        g = codemap.build(t.d)
        rv = codemap.review(g, "HEAD")
        text, st = codemap.context_pack(g, rv, budget=4000)
        self.assertIn("## shop/prices.py::price (changed)", text)
        self.assertIn("shop/prices.py:4", text)                  # the call site in total()
        self.assertIn("tests/test_orders.py::test_place", text)
        r = codemap.impact(g, "shop/prices.py:price")
        out = codemap.render_impact(g, r, "shop/prices.py:price")
        self.assertIn("shop/prices.py::total", out)
        self.assertIn("shop/orders.py::place", out)              # two calls away
        self.assertIn("tests/test_orders.py::test_place", out)

    def test_js_locals_and_multiline_imports(self):
        from witness_review import codemap
        d = tempfile.mkdtemp()
        files = {
            "src/sched.js": "export function scheduleCallback(p, cb) { return cb(); }\n",
            "src/util.js": "export function formatName(n) { return n; }\n",
            "test/a.test.js": "import {\n  formatName,\n} from 'some-package';\nlet scheduleCallback;\n"
                              "scheduleCallback = Scheduler.unstable_scheduleCallback;\n"
                              "test('x', () => { scheduleCallback(1, f); formatName('a'); });\n",
        }
        for p, t in files.items():
            os.makedirs(os.path.join(d, os.path.dirname(p)), exist_ok=True)
            with open(os.path.join(d, p), "w") as fh:
                fh.write(t)
        g = codemap.build(d)
        self.assertEqual([(g.nodes[a]["path"], g.nodes[b]["path"]) for (a, b), w in g.edges.items() if w > 0], [])

    def test_go_methods_have_their_receiver_type(self):
        from witness_review import codemap
        info = codemap.scan_file("pkg/d.go", "package pkg\n\ntype D struct{}\n\nfunc (d *D) len() int { return 0 }\n\n"
                                              "func Use(x []int) int { return len(x) }\n")
        self.assertEqual(sorted(f["qual"] for f in info["funcs"]), ["D.len", "Use"])

    def test_call_sites_are_the_linked_calls(self):
        from witness_review import codemap
        d = tempfile.mkdtemp()
        files = {"crates/diag/src/lib.rs": "pub struct D;\nimpl D {\n  pub fn new() -> Self { D }\n}\n",
                 "crates/val/src/v.rs": "use diag::D;\nfn f() {\n  let v: Vec<u8> = Vec::new();\n  let d = D::new();\n}\n"}
        for p, t in files.items():
            os.makedirs(os.path.join(d, os.path.dirname(p)), exist_ok=True)
            with open(os.path.join(d, p), "w") as fh:
                fh.write(t)
        g = codemap.build(d)
        (a, b), = [k for k, w in g.edges.items() if w > 0]
        self.assertEqual(codemap._call_sites(g, a, b), [4])


class AgentCheckTest(unittest.TestCase):
    """The brief an agent gets before it finishes: facts about code it did not edit."""

    def repo(self, files):
        d = tempfile.mkdtemp()
        for p, t in files.items():
            os.makedirs(os.path.join(d, os.path.dirname(p) or "."), exist_ok=True)
            with open(os.path.join(d, p), "w") as fh:
                fh.write(textwrap.dedent(t))
        for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", d] + c, check=True)
        return d

    def edit(self, d, p, t):
        with open(os.path.join(d, p), "w") as fh:
            fh.write(textwrap.dedent(t))

    BASE = {
        "app/pay.py": """\
            def charge(amount, currency):
                return amount

            def fee(amount):
                return amount * 0.01
            """,
        "app/shop.py": """\
            from app.pay import charge, fee

            def checkout(total):
                return charge(total, "usd") + fee(total)
            """,
        "tests/test_pay.py": """\
            from app.pay import charge

            def test_charge():
                assert charge(1, "usd") == 1
            """,
    }

    def test_signature_change_lists_callers_not_updated(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", """\
            def charge(amount, currency, fee_rate):
                return amount

            def fee(amount):
                return amount * 0.01
            """)
        text, facts = agent.brief(d)
        self.assertIn("PARAMETERS CHANGED", text)
        self.assertIn("(amount, currency) -> (amount, currency, fee_rate)", text)
        self.assertIn("app/shop.py:4", text)
        self.assertIn("tests/test_pay.py", text)
        self.assertEqual(facts["signatureChanged"], 1)

    def test_quiet_when_the_callers_were_updated_too(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency, fee_rate):\n    return amount\n\n"
                                   "def fee(amount):\n    return amount * 0.01\n")
        self.edit(d, "app/shop.py", "from app.pay import charge, fee\n\ndef checkout(total):\n"
                                    "    return charge(total, 'usd', 0) + fee(total)\n")
        self.edit(d, "tests/test_pay.py", "from app.pay import charge\n\ndef test_charge():\n"
                                          "    assert charge(1, 'usd', 0) == 1\n")
        text, _ = agent.brief(d)
        self.assertIsNone(text)

    def test_removed_function_still_called(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency):\n    return amount\n")
        text, facts = agent.brief(d)
        self.assertIn("REMOVED BUT STILL CALLED", text)
        self.assertIn("app/pay.py::fee", text)
        self.assertIn("app/shop.py:4", text)

    def test_body_change_and_hook_says_it_once(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency):\n    return amount\n\n"
                                   "def fee(amount):\n    return amount * 0.02\n")
        text, _ = agent.brief(d)
        self.assertIn("BODY CHANGED", text)
        self.assertIn("NO TEST REACHES (by the call graph): app/pay.py::fee", text)
        # round 8: context (a body change, also called elsewhere) is printed but never stops the agent
        self.assertIsNone(agent.hook(json.dumps({"cwd": d, "hook_event_name": "Stop"})))

    def test_hook_blocks_once_for_a_broken_call_even_after_lines_shift(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency, fee_rate):\n    return amount\n\n"
                                   "def fee(amount):\n    return amount * 0.01\n")
        first = agent.hook(json.dumps({"cwd": d, "hook_event_name": "Stop"}))
        self.assertEqual(first["decision"], "block")
        self.edit(d, "app/shop.py", '# shop\n\nfrom app.pay import charge, fee\n\ndef checkout(total):\n'
                                    '    return charge(total, "usd") + fee(total)\n')  # same broken call, lines moved
        self.assertIsNone(agent.hook(json.dumps({"cwd": d, "stop_hook_active": True})))

    def test_stale_call_in_an_edited_file_is_listed(self):
        """Round 8: an unrelated edit in the caller's file hid its broken call ("files you did not edit")."""
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency, fee_rate):\n    return amount\n\n"
                                   "def fee(amount):\n    return amount * 0.01\n")
        self.edit(d, "app/shop.py", 'from app.pay import charge, fee\n\ndef checkout(total):\n'
                                    '    return charge(total, "usd") + fee(total)\n\ndef other():\n    return 1\n')
        text, _ = agent.brief(d)
        self.assertIn("app/shop.py:4", text)

    def test_comment_only_edit_says_nothing(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency):  # the amount, unchanged\n    # no conversion yet\n"
                                   "    return amount\n\ndef fee(amount):\n    return amount * 0.01\n")
        text, facts = agent.brief(d)
        self.assertIsNone(text)
        self.assertIsNone(agent.hook(json.dumps({"cwd": d, "hook_event_name": "Stop"})))

    def test_install_keeps_other_hooks(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        os.makedirs(os.path.join(d, ".claude"))
        with open(os.path.join(d, ".claude", "settings.local.json"), "w") as fh:
            json.dump({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}, fh)
        agent.install(d)
        agent.install(d)  # twice: still one Witness entry
        with open(os.path.join(d, ".claude", "settings.local.json")) as fh:
            s = json.load(fh)
        cmds = [h["command"] for g in s["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(len(cmds), 2)
        self.assertIn("echo mine", cmds)

    def test_optional_parameter_is_not_called_breaking(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency, fee_rate=0):\n    return amount\n\n"
                                   "def fee(amount):\n    return amount * 0.01\n")
        text, facts = agent.brief(d)
        self.assertNotIn("PARAMETERS CHANGED", text)
        self.assertIn("existing calls still fit", text)
        self.assertTrue(agent.compatible("(a: int)", "(a: int, b?: string)"))
        self.assertFalse(agent.compatible("(a, b)", "(b, a)"))


class ContractsTest(unittest.TestCase):
    """Links between services: a call is linked only when it matches exactly one route, rpc or message."""

    mk = AgentCheckTest.repo
    edit = AgentCheckTest.edit

    ORDERS = {  # a Java service with a class-level prefix
        "Dockerfile": "FROM x\n",
        "src/main/java/o/OrderController.java": """\
            package o;
            @RestController
            @RequestMapping("/api/orders")
            public class OrderController {
                @GetMapping("/{id}")
                public Order get(@PathVariable String id) { return null; }
                @GetMapping("/size")
                public int size() { return 0; }
                @DeleteMapping("/{id}")
                public void remove(@PathVariable String id) { }
                @PostMapping
                public Order create(@RequestBody Order o) { return o; }
            }
            """,
    }
    SHOP = {  # a Node service calling it, with the URL built from a constants module
        "package.json": '{"name": "shop"}',
        "endpoints.js": """\
            module.exports = {
              ordersUrl: "http://orders/api/orders",
            };
            """,
        "api.js": """\
            var axios = require("axios"), endpoints = require("./endpoints");
            function getOrder(id) {
              return axios.get(endpoints.ordersUrl + "/" + id);
            }
            function orderCount() {
              return axios.get(endpoints.ordersUrl + "/size");
            }
            function newOrder(o) {
              return axios.post(endpoints.ordersUrl, o);
            }
            function cancel(id) {
              return axios.put(endpoints.ordersUrl + "/" + id, {});
            }
            function weather() {
              return axios.get("https://api.weather.example/today");
            }
            """,
    }

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.orders = self.mk_at("orders", self.ORDERS)
        self.shop = self.mk_at("shop", self.SHOP)

    def mk_at(self, name, files):
        d = os.path.join(self.root, name)
        os.makedirs(d)
        for p, t in files.items():
            os.makedirs(os.path.join(d, os.path.dirname(p) or "."), exist_ok=True)
            with open(os.path.join(d, p), "w") as fh:
                fh.write(textwrap.dedent(t))
        for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", d] + c, check=True)
        return d

    def joined(self):
        from witness_review import contracts as K
        return K.join([K.extract(self.orders), K.extract(self.shop)])

    def test_links_calls_to_routes_by_host_path_and_method(self):
        j = self.joined()
        got = {(l["from"]["fn"], l["key"], l["to"][0]["fn"]) for l in j["links"]}
        self.assertIn(("getOrder", "GET /api/orders/{}", "OrderController.get"), got)
        self.assertIn(("orderCount", "GET /api/orders/size", "OrderController.size"), got)  # the fixed word wins
        self.assertIn(("newOrder", "POST /api/orders", "OrderController.create"), got)
        self.assertEqual(len(j["links"]), 3)

    def test_wrong_method_is_reported_and_outside_hosts_are_ignored(self):
        j = self.joined()
        bad = [u for u in j["unlinked"] if u.get("mismatch")]
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]["consumer"]["fn"], "cancel")
        self.assertIn("sends PUT", bad[0]["reason"])
        self.assertIn("DELETE, GET", bad[0]["reason"])
        self.assertFalse(any("weather" in json.dumps(u) for u in j["unlinked"]))

    def test_grpc_links_client_calls_to_the_implementing_method(self):
        from witness_review import contracts as K
        proto = "syntax = \"proto3\";\npackage shop;\nservice Cart {\n  rpc AddItem(AddReq) returns (Empty) {}\n}\n"
        srv = self.mk_at("cart", {"go.mod": "module cart\n", "cart.proto": proto, "main.go": """\
            package main
            type server struct{}
            func (s *server) AddItem(ctx context.Context, r *pb.AddReq) (*pb.Empty, error) { return nil, nil }
            func main() { pb.RegisterCartServer(grpcServer, &server{}) }
            """})
        cli = self.mk_at("web", {"go.mod": "module web\n", "cart.proto": proto, "rpc.go": """\
            package main
            func add(ctx context.Context) {
                resp, err := pb.NewCartClient(conn).AddItem(ctx, &pb.AddReq{})
                _ = resp.GetItems()
            }
            """})
        j = K.join([K.extract(srv), K.extract(cli)])
        self.assertEqual([(l["from"]["fn"], l["key"], l["to"][0]["fn"]) for l in j["links"]],
                         [("add", "Cart/AddItem", "server.AddItem")])

    def test_events_link_publisher_to_handler(self):
        from witness_review import contracts as K
        a = self.mk_at("ordering", {"Ordering.csproj": "<Project/>", "Pay.cs": """\
            namespace Ordering {
              public class Paid {
                public void Handle() { var e = new OrderPaidIntegrationEvent(1); bus.Publish(e); }
              }
            }
            """})
        b = self.mk_at("basket", {"Basket.csproj": "<Project/>", "H.cs": """\
            namespace Basket {
              public class OrderPaidHandler : IIntegrationEventHandler<OrderPaidIntegrationEvent> {
                public Task Handle(OrderPaidIntegrationEvent e) { return null; }
              }
            }
            """})
        j = K.join([K.extract(a), K.extract(b)])
        self.assertEqual([(l["from"]["fn"], l["to"][0]["fn"]) for l in j["links"]],
                         [("Paid.Handle", "OrderPaidHandler.Handle")])

    def test_agent_brief_names_callers_in_other_repositories(self):
        from witness_review import agent
        os.makedirs(os.path.join(self.orders, ".witness"), exist_ok=True)
        with open(os.path.join(self.orders, ".witness", "workspace.json"), "w") as fh:
            json.dump({"repos": ["../shop"]}, fh)
        p = "src/main/java/o/OrderController.java"
        with open(os.path.join(self.orders, p)) as fh:
            src = fh.read()
        self.edit(self.orders, p, src.replace('@GetMapping("/{id}")', '@GetMapping("/by-id/{id}")'))
        text, facts = agent.brief(self.orders)
        self.assertIn("ROUTE REMOVED OR CHANGED", text)
        self.assertIn("GET /api/orders/{}", text)
        self.assertIn("shop/api.js:3", text)
        self.assertEqual(facts["routesGoneButCalled"], 1)

    def test_every_main_language_has_a_parser(self):
        from witness_review import langs
        for lang in sorted(langs.GRAMMARS_EXPECTED):
            self.assertIsNotNone(langs.parser_for(lang), lang)

    def test_functions_inside_csharp_namespaces_and_js_iifes_are_found(self):
        from witness_review import codemap
        cs = codemap.scan_file("A.cs", "namespace N {\n  public class A {\n    public int F(int x) { return x; }\n  }\n}\n")
        self.assertEqual([f["qual"] for f in cs["funcs"]], ["A.F"])
        js = codemap.scan_file("a.js", "(function () {\n  helpers.get = function (url) { return url; };\n}());\n")
        self.assertEqual([f["name"] for f in js["funcs"]], ["get"])


class DesignTest(unittest.TestCase):
    """The design view: parts in layers, ways in, request flows, data shapes, reading notes."""

    mk = AgentCheckTest.repo
    APP = {
        "app/api/routes.py": '''\
            """Web routes for orders."""
            from flask import Flask
            from app.core.orders import place
            app = Flask(__name__)

            @app.route("/orders", methods=["POST"])
            def create():
                return place(1)
            ''',
        "app/core/orders.py": '''\
            from app.db.store import save

            def place(n, seen=[]):
                seen.append(n)
                return save(n)
            ''',
        "app/db/store.py": '''\
            import sqlite3
            from dataclasses import dataclass

            @dataclass
            class Order:
                id: int
                total: int

            def save(n):
                cur = sqlite3.connect("x").cursor()
                cur.execute("INSERT INTO orders VALUES (?)", (n,))
                return Order(n, 0)
            ''',
        "tests/test_orders.py": '''\
            from app.core.orders import place

            def test_place():
                assert place(2)
            ''',
    }

    def test_design_of_a_small_app(self):
        from witness_review import codemap, design
        d = self.mk(self.APP)
        g = codemap.build(d)
        z = design.analyze(g)
        parts = {p["name"]: p for p in z["parts"]}
        self.assertEqual(set(parts), {"api", "core", "db"})
        self.assertGreater(parts["api"]["layer"], parts["core"]["layer"])
        self.assertGreater(parts["core"]["layer"], parts["db"]["layer"])
        self.assertEqual(parts["db"]["role"], "stores and loads data")
        self.assertEqual([r["label"] for r in z["entries"]["routes"]], ["POST /orders"])
        flow = z["flows"][0]
        self.assertEqual([g.nodes[i]["qual"] for i in flow["steps"]], ["create", "place", "save"])
        self.assertTrue(flow["reaches"])
        self.assertEqual([(m["name"], m["fields"]) for m in z["models"]], [("Order", ["id", "total"])])
        f = z["files"]["app/core/orders.py"]
        self.assertIn("py-mutdef", [k for k, _, _ in f["notes"]])
        self.assertEqual(f["testFiles"], ["tests/test_orders.py"])
        self.assertEqual(f["nTested"], 1)
        self.assertEqual(z["files"]["app/api/routes.py"]["purpose"], "Web routes for orders.")
        self.assertEqual(z["files"]["app/db/store.py"]["io"]["database"], [11])

    def test_reading_notes_by_language(self):
        from witness_review import design
        keys = lambda lang, t: [k for k, _, _ in design.reading_notes(lang, t)]
        self.assertEqual(keys("go", "func f() {\n\tdefer x.Close()\n\tif err != nil {\n\t}\n}\n"), ["go-err", "go-defer"])
        self.assertEqual(keys("javascript", "// a == b in a comment\nconst y = a == b;\n"), ["js-eq"])
        self.assertIn("jv-tx", keys("java", "class A {\n  @Transactional\n  void f() {}\n}\n"))
        self.assertEqual(keys("python", "x = 1\n"), [])
        self.assertEqual(design.note_langs(design.JV | design.KT), "Java / Kotlin")
        self.assertEqual(design.note_langs(design.JS), "JavaScript / TypeScript")
        self.assertEqual(design.note_langs(design.JV), "Java")

    def test_what_a_function_does(self):
        from witness_review import design
        src = '''class C {
    @ModelAttribute("pet")
    public Pet findPet(@PathVariable("ownerId") int ownerId,
            @PathVariable(name = "petId", required = false) Integer petId) {
        if (petId == null) {
            return new Pet();
        }
        Owner o = owners.findById(ownerId).orElseThrow(() -> new IllegalArgumentException(
                "Owner not found"));
        return o.getPet(petId);
    }
}
'''
        d = design.function_facts("java", src.splitlines(), {"start": 2, "end": 11, "name": "findPet"}, [], [])
        self.assertIn('as "pet"', d["role"])
        self.assertEqual(d["params"], [["ownerId", "from the URL path"], ["petId", "from the URL path, optional"]])
        self.assertEqual(d["ret"], [[6, "new Pet()", "petId == null"], [10, "o.getPet(petId)", None]])
        self.assertEqual(d["throws"], [[8, "IllegalArgumentException", "Owner not found"]])

    def test_spring_data_names_in_plain_words(self):
        from witness_review import design
        q = design.spring_data_query
        self.assertEqual(q("findByLastNameStartingWith", "Owner", True), "Finds Owner rows whose lastName starts with "
                         "the given value, one page at a time. Spring Data writes this query from the method's name.")
        self.assertIn("whose email equals the given value (ignoring case) and whose active is true",
                      q("findByEmailIgnoreCaseAndActiveTrue", "User", False))
        self.assertIsNone(q("findAll", "Owner", False))
        self.assertIsNone(q("save", "Owner", False))


class AgentCheckTruthTest(AgentCheckTest):
    """agent-check must not state false things (round 6: a decorator's argument read as the signature; a decorator
    called untested though its wrapper runs in every test; aliased callers silently missing from a 'facts' list)."""
    SVC = {
        "svc.py": """\
            import functools

            def audited(f):
                @functools.wraps(f)
                def w(*a, **k):
                    return f(*a, **k)
                return w

            @audited
            def pay(user, amount):
                return amount
            """,
        "api.py": """\
            import svc
            from svc import pay as p2

            def checkout(u):
                return svc.pay(u, 3)

            def later(u):
                return p2(u, 3)

            HANDLERS = {"pay": svc.pay}
            """,
        "tests/test_svc.py": """\
            from svc import pay

            def test_pay():
                assert pay("u", 2) == 2
            """,
    }

    def test_decorated_signature_is_read_from_the_def(self):
        from witness_review import agent
        d = self.repo(self.SVC)
        self.edit(d, "svc.py", self.SVC["svc.py"].replace("def pay(user, amount):", "def pay(user, amount, currency):"))
        text, _ = agent.brief(d)
        self.assertIn("(user, amount) -> (user, amount, currency)", text)
        self.assertIn("api.py:5", text)

    def test_decorator_arguments_are_never_the_signature(self):
        from witness_review import agent
        lines = ['@require_role("finance")', '@app.route("/users/<id>", methods=["GET"])', "def void(user, invoice):", "    pass"]
        self.assertEqual(agent._params(lines, 1, "void"), "(user, invoice)")

    def test_uses_it_cannot_follow_are_listed(self):
        from witness_review import agent
        d = self.repo(self.SVC)
        self.edit(d, "svc.py", self.SVC["svc.py"].replace("def pay(user, amount):", "def pay(user, amount, currency):"))
        text, _ = agent.brief(d)
        self.assertIn("cannot follow", text)
        self.assertIn("api.py:2", text)   # from svc import pay as p2
        self.assertIn("api.py:10", text)  # stored in a dict
        self.assertNotIn("These are facts", text)

    def test_a_decorator_is_not_called_untested(self):
        from witness_review import agent
        d = self.repo(self.SVC)
        self.edit(d, "svc.py", self.SVC["svc.py"].replace("return f(*a, **k)", "return f(*a, **k)  # audited"))
        text, facts = agent.brief(d)
        self.assertNotIn("svc.py::audited", (text or "").split("NO TEST REACHES", 1)[-1] if text and "NO TEST REACHES" in text else "")

    def test_body_change_is_not_called_a_behaviour_change(self):
        from witness_review import agent
        d = self.repo(self.SVC)
        self.edit(d, "svc.py", self.SVC["svc.py"].replace("return amount", "return amount + 0"))
        text, _ = agent.brief(d)
        self.assertNotIn("BEHAVIOUR CHANGED", text or "")
        self.assertIn("BODY CHANGED", text)


class PRCommentsTest(AgentCheckTest):
    """Review comments on a pull request's changed lines: what the diff doesn't show."""

    def test_parameters_changed_under_callers(self):
        from witness_review import prcomments
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency, fee_rate):\n    return amount\n\n"
                                   "def fee(amount):\n    return amount * 0.01\n")
        cs = prcomments.comments(d, "HEAD", "o/r", "abc")
        c = next(c for c in cs if "charge" in c["body"])
        self.assertEqual((c["path"], c["line"], c["side"]), ("app/pay.py", 1, "RIGHT"))
        self.assertIn("Parameters changed", c["body"])
        self.assertIn("[shop.py:4](https://github.com/o/r/blob/abc/app/shop.py#L4)", c["body"])
        self.assertIn("test_pay.py", c["body"])
        again = next(c for c in prcomments.comments(d, "HEAD", "o/r", "def") if "charge" in c["body"])
        self.assertEqual(c["key"], again["key"])  # a new push (other links) is the same comment

    def test_removed_but_still_called_sits_on_the_old_side(self):
        from witness_review import prcomments
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency):\n    return amount\n")
        c = next(c for c in prcomments.comments(d, "HEAD") if "fee" in c["body"])
        self.assertEqual((c["line"], c["side"]), (4, "LEFT"))
        self.assertIn("still called", c["body"])

    def test_quiet_when_tested_and_used_only_inside_the_change(self):
        from witness_review import prcomments
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency):\n    return amount + 0\n\n"
                                   "def fee(amount):\n    return amount * 0.01\n")
        self.edit(d, "app/shop.py", "from app.pay import charge, fee\n\ndef checkout(total):\n"
                                    "    return charge(total, 'usd') + fee(total) + 0\n")
        self.assertFalse([c for c in prcomments.comments(d, "HEAD") if "charge" in c["body"]])

    def test_post_skips_comments_already_there(self):
        from witness_review import prcomments
        calls = []
        def fake(method, url, token, data=None):
            calls.append((method, url, data))
            return [{"body": "old\n<!-- witness:a.py::f::1 -->"}] if method == "GET" else {}
        real, prcomments._api = prcomments._api, fake
        try:
            cs = [{"path": "a.py", "line": 1, "side": "RIGHT", "body": "x", "key": "a.py::f::1"},
                  {"path": "a.py", "line": 5, "side": "RIGHT", "body": "y", "key": "a.py::g::2"}]
            self.assertEqual(prcomments.post(cs, "o/r", 7, "abc", "t"), 1)
            self.assertEqual(prcomments.post(cs[:1], "o/r", 7, "abc", "t"), 0)
        finally:
            prcomments._api = real
        review = [c for c in calls if c[0] == "POST"][0]
        self.assertTrue(review[1].endswith("/repos/o/r/pulls/7/reviews"))
        self.assertEqual([c["line"] for c in review[2]["comments"]], [5])
        self.assertIn("<!-- witness:a.py::g::2 -->", review[2]["comments"][0]["body"])


class ProofsTest(unittest.TestCase):
    """Proof-carrying review: an AI proposes, Witness checks and runs a test on base and head."""

    BASE = {
        "app/__init__.py": "",
        "app/pricing.py": "def discount(total, code):\n    if code == 'SAVE10':\n        return total * 0.9\n"
                          "    return total\n",
        "app/cart.py": "from app.pricing import discount\n\ndef checkout(total, code):\n"
                       "    return round(discount(total, code), 2)\n",
        "tests/__init__.py": "",
        "tests/test_pricing.py": "from app.pricing import discount\n\ndef test_no_code():\n"
                                 "    assert discount(50, '') == 50\n",
    }
    HEAD = "def discount(total, code):\n    if code.upper() == 'SAVE10':\n        return total * 0.1\n    return total\n"
    TEST = ("from app.pricing import discount\n\ndef test_save10():\n    assert discount(100, 'SAVE10') == 90\n")

    def setUp(self):
        self.d = AgentCheckTest.repo(self, self.BASE)
        AgentCheckTest.edit(self, self.d, "app/pricing.py", self.HEAD)
        os.environ["WITNESS_TEST_CMD"] = "%s -m pytest -q -x -p no:cacheprovider {file}" % sys.executable

    def tearDown(self):
        os.environ.pop("WITNESS_TEST_CMD", None)

    def fake(self, claims, test):
        def ask(root, prompt, system=None, model=None, **kw):
            from witness_review import proofs
            if system == proofs.PLAIN_SYSTEM:  # the plain first pass sees nothing; the second pass finds it
                return {"text": json.dumps({"bugs": []}), "cost": 0.01}
            if system in (proofs.REVIEW_SYSTEM, proofs.SECOND_SYSTEM):
                return {"text": json.dumps({"bugs": [dict(c, file=c.get("file", "app/pricing.py"))
                                                     for c in claims]}), "cost": 0.01}
            return {"text": json.dumps(claims if system == proofs.PROPOSE_SYSTEM else test), "cost": 0.01}
        return ask

    def ctx(self):
        from witness_review import prcomments
        ctx = {}
        prcomments.comments(self.d, "HEAD", ctx=ctx)
        return ctx

    def test_a_regression_is_proven_on_base_and_head(self):
        from witness_review import proofs, prcomments
        claim = {"function": 1, "line": 3, "trigger": "discount(100, 'SAVE10')", "consequence": "returns 10 instead of 90",
                 "expect": "90", "symbols": ["discount", "total"], "reached_from": "app/cart.py:4"}
        ctx = self.ctx()
        r = proofs.run_all(ctx, ask=self.fake([claim], {"path": "tests/test_save10.py", "content": self.TEST}))
        self.assertEqual([c["proof"]["verdict"] for c in r["proven"]], ["regression"])
        self.assertFalse(os.path.exists(os.path.join(self.d, "tests/test_save10.py")))  # the checkout is left as it was
        inline, summary = prcomments.plan([], ctx, r)
        self.assertIn("Proven bug", inline[0]["body"])
        self.assertIn("passes on the base branch and fails", inline[0]["body"])
        self.assertIn("1 bug shown by running", summary)
        self.assertIn("Reached from:** `app/cart.py:4`", inline[0]["body"])

    def test_ai_findings_not_proven_are_posted_and_cleared_ones_dropped(self):
        """The evaluator's case: the AI found a swapped isinstance exactly, no experiment confirmed it, and Witness
        kept it out of the review. A finding goes only when the evidence shows the new result is right."""
        from witness_review import prcomments
        ctx = self.ctx()
        f = ctx["facts"][0]
        ctx["leads"] = [{"function": f["name"], "path": f["path"], "id": f["id"], "line": 3,
                         "issue": "isinstance arguments are swapped"}]
        ctx["loose_leads"] = [{"path": ".github/scripts/release.py", "line": 4, "issue": "reads the wrong env var"}]
        inline, summary = prcomments.plan([], ctx, None, 3, [])
        bodies = [c["body"] for c in inline]
        self.assertTrue(any("isinstance arguments are swapped" in b and "not proven" in b for b in bodies), bodies)
        self.assertTrue(any("reads the wrong env var" in b for b in bodies), bodies)
        self.assertIn("2 possible bugs it couldn't confirm", summary)
        ctx["lead_verdicts"] = {f["id"]: ("intended", "the new result is the right one")}
        inline, _ = prcomments.plan([], ctx, None, 3, [])
        self.assertFalse(any("isinstance" in c["body"] for c in inline))
        self.assertTrue(any("wrong env var" in c["body"] for c in inline))

    def test_a_proof_for_an_input_nothing_passes_is_only_summarised(self):
        from witness_review import proofs, prcomments
        claim = {"line": 3, "trigger": "discount(100, None)", "consequence": "crashes on None",
                 "symbols": ["discount"], "reached_from": "none"}
        test = ("from app.pricing import discount\n\ndef test_none():\n    assert discount(100, None) == 100\n")
        ctx = self.ctx()
        r = proofs.run_all(ctx, ask=self.fake([claim], {"path": "tests/test_none.py", "content": test}))
        self.assertEqual((len(r["proven"]), len(r["edges"])), (0, 1))
        inline, summary = prcomments.plan([], ctx, r)
        self.assertFalse(any("Proven bug" in c["body"] for c in inline))
        self.assertIn("inputs nothing is known to pass", summary)

    def test_a_cited_call_site_must_really_call_the_function(self):
        from witness_review import proofs
        ctx = self.ctx()
        f = proofs.triage(ctx)[0]
        self.assertEqual(proofs.reach(ctx, {"fn": f, "reached_from": "app/cart.py:4"}), "call app/cart.py:4")
        self.assertEqual(proofs.reach(ctx, {"fn": f, "reached_from": "app/cart.py:3"}), "edge")  # the def line
        self.assertEqual(proofs.reach(ctx, {"fn": f, "reached_from": "entry"}), "edge")  # it has a caller
        self.assertEqual(proofs.reach(ctx, {"fn": f, "reached_from": "none", "trigger": "discount(100, 'SAVE10')"}),
                         "named 'SAVE10'")  # the code itself handles 'SAVE10'
        self.assertEqual(proofs.reach(ctx, {"fn": f, "reached_from": "none", "trigger": "discount(100, None)"}), "edge")

    def test_claims_that_are_not_grounded_are_dropped(self):
        from witness_review import proofs
        ctx = self.ctx()
        f = proofs.triage(ctx)[0]
        far = {"line": 99, "trigger": "x", "consequence": "y", "symbols": [], "fn": f}
        ghost = {"line": 3, "trigger": "x", "consequence": "y", "symbols": ["apply_coupon"], "fn": f}
        self.assertFalse(proofs.check(ctx, far)[0])
        self.assertIn("apply_coupon", proofs.check(ctx, ghost)[1])

    def test_a_test_that_passes_proves_nothing(self):
        from witness_review import proofs
        claim = {"line": 3, "trigger": "discount(50, '')", "consequence": "wrong", "symbols": ["discount"]}
        ok = "from app.pricing import discount\n\ndef test_plain():\n    assert discount(50, '') == 50\n"
        r = proofs.run_all(self.ctx(), ask=self.fake([claim], {"path": "tests/test_plain.py", "content": ok}))
        self.assertEqual(r["proven"], [])
        self.assertEqual(r["unproven"][0]["proof"]["why"], "the test passes on this change")


class DiffExecTest(unittest.TestCase):
    """Differential execution: old and new versions run on inputs taken from the code, no AI."""
    BASE, HEAD = ProofsTest.BASE, ProofsTest.HEAD
    setUp, tearDown, ctx = ProofsTest.setUp, ProofsTest.tearDown, ProofsTest.ctx

    def test_finds_the_changed_answer_with_no_ai(self):
        from witness_review import diffexec
        found, _ = diffexec.check(self.ctx(), python=sys.executable)
        self.assertEqual([(d["call"], d["before"], d["after"]) for d in found],
                         [("discount(50, 'SAVE10')", ["ok", "45.0"], ["ok", "5.0"])])

    def test_quiet_on_a_correct_change(self):
        from witness_review import diffexec
        AgentCheckTest.edit(self, self.d, "app/pricing.py", "def discount(total, code):\n"
                            "    if code.strip().upper() == 'SAVE10':\n        return total * 0.9\n    return total\n")
        self.assertEqual(diffexec.check(self.ctx(), python=sys.executable)[0], [])

    def test_code_that_does_io_is_not_run(self):
        from witness_review import diffexec
        AgentCheckTest.edit(self, self.d, "app/pricing.py", "def discount(total, code):\n"
                            "    open('log.txt', 'a').write(code)\n    return total * 0.1\n")
        found, notes = diffexec.check(self.ctx(), python=sys.executable)
        self.assertEqual(found, [])
        self.assertIn("discount: does I/O, not run", notes)
        self.assertFalse(os.path.exists(os.path.join(self.d, "log.txt")))


class PlainPassTest(unittest.TestCase):
    """Witness never finds less than the model alone: every bug from the plain first pass is kept."""
    BASE, HEAD, TEST = ProofsTest.BASE, ProofsTest.HEAD, ProofsTest.TEST
    setUp, tearDown, ctx = ProofsTest.setUp, ProofsTest.tearDown, ProofsTest.ctx

    def test_the_plain_reviews_bugs_are_all_kept(self):
        from witness_review import proofs
        def ask(root, prompt, system=None, model=None, **kw):
            if system == proofs.PLAIN_SYSTEM:
                return {"text": json.dumps({"bugs": [{"file": "app/pricing.py", "line": 3,
                                                      "issue": "SAVE10 now charges 10% instead of 90%"}]}), "cost": 0.01}
            if system == proofs.SECOND_SYSTEM:
                self.assertIn("SAVE10 now charges 10%", prompt)  # pass 2 is told what pass 1 found
                return {"text": json.dumps({"bugs": []}), "cost": 0.01}
            return {"text": json.dumps({"path": "tests/test_x.py", "content": self.TEST}), "cost": 0.01}
        r = proofs.run_all(self.ctx(), ask=ask)
        kept = [c for k in ("proven", "edges", "unproven", "dropped") for c in r[k]]
        self.assertEqual([c["pass"] for c in kept], [1])
        self.assertEqual(kept[0]["fn"]["name"], "discount")


class WordingTest(unittest.TestCase):
    """Labelled output (2026-12-19): 'catches ValueError and and carries on', and two long behaviour results cut at
    the same place so old and new looked identical."""

    def test_no_double_and(self):
        from .detectors import _and
        self.assertEqual(_and("and carries on"), "carries on")
        self.assertEqual(_and("logs it, and carries on"), "logs it, and carries on")

    def test_long_results_show_where_they_differ(self):
        from .diffexec import say_pair
        common = "[{'id': 'deepseek', 'label': 'DeepSeek', 'env': ['DEEPSEEK_API_KEY'], " * 3
        a, b = say_pair(("returns", common + "'ok': True}]"), ("returns", common + "'ok': False}]"))
        self.assertNotEqual(a, b)
        self.assertIn("True", a)
        self.assertIn("False", b)
        self.assertLessEqual(len(a), 84)
        self.assertEqual(say_pair(("returns", "1"), ("raises", "ValueError")), ("returns `1`", "raises `ValueError`"))


class LabelledNoiseTest(unittest.TestCase):
    """Second labelling pass (2026-12-19): claims mostly true but noise. A test the pull request rewrote failing in
    its old form, 'no old test called it' for code the pull request's own tests call, bare function names in the
    summary."""

    def fact(self, **kw):
        f = {"name": "f", "path": "app/a.py", "line": 3, "status": "M", "sigChanged": False, "outside": [],
             "tests": [], "routeTests": []}
        f.update(kw)
        return f

    def test_rewritten_test_goes_to_guidance(self):
        from witness_review import prcomments as PC
        g = PC.guidance({"facts": [], "rewritten": [{"test": "tests/t.py::test_x", "edited": "edited"}]})
        self.assertTrue(any("`tests/t.py::test_x`" in x and "edited that test" in x for x in g), g)

    def test_not_called_skips_code_new_tests_reach(self):
        from witness_review import prcomments as PC
        ledger = [{"path": "app/a.py", "name": "f", "outcome": "not reached"}]
        g = PC.guidance({"facts": [self.fact(tests=["tests/test_new.py"])], "ledger": ledger})
        self.assertFalse(any("none of them called" in x for x in g), g)
        g = PC.guidance({"facts": [self.fact()], "ledger": ledger})
        self.assertTrue(any("tests from before this change" in x for x in g), g)

    def test_bare_name_not_in_summary(self):
        from witness_review import prcomments as PC
        rest = {"path": "app/a.py", "line": 3, "body": "**`f`**\n\n- called by x", "risk": 30, "claim": False, "fn": ["f"]}
        _, summary = PC.plan([rest], {"facts": []})
        self.assertNotIn("Also worth a look", summary)


class SandboxReachTest(unittest.TestCase):
    """Round 8: reviewed code read a file outside the repository and home and Witness printed it in a finding; on
    Linux, without a process namespace, a CI job's environment (its tokens) was readable through /proc."""

    def test_linux_allowlist_and_own_processes(self):
        from witness_review import sandbox as SB
        cmd = SB._wrap_as("bwrap", ["python3", "-c", "pass"], ["/srv/work/repo"])
        self.assertIn("--unshare-pid", cmd)
        pairs = list(zip(cmd, cmd[1:], cmd[2:]))
        self.assertNotIn(("--ro-bind", "/", "/"), pairs)  # not the whole filesystem
        self.assertIn(("--ro-bind", "/srv/work/repo", "/srv/work/repo"), pairs)
        self.assertNotIn("/opt", [b for a, b, c in pairs if a == "--ro-bind"])

    def test_values_redacted_visibly(self):
        from witness_review import diffexec as D
        tok = "ghp_" + "a1B2" * 9
        said = D._say(("returns", "MYTOKEN=%s|PATH=/usr/bin" % tok))
        self.assertNotIn(tok, said)
        self.assertIn(D.REDACTED, said)
        self.assertEqual(D._say(("returns", "[3, 4, 5]")), "returns `[3, 4, 5]`")

    def test_values_hidden_when_posting_without_os_sandbox(self):
        from witness_review import diffexec as D
        D.HIDE_VALUES = True
        try:
            self.assertNotIn("secret-value", D._say(("returns", "'secret-value'")))
        finally:
            D.HIDE_VALUES = False


class ProbeGuardTest(unittest.TestCase):
    """New processes stay blocked in probes, except the library lookup ctypes does on import (ldconfig, gcc):
    blocking it made every import of a module that loads a shared library fail, and the AI retried for rounds."""

    def test_library_lookup_runs_and_other_processes_stay_blocked(self):
        from witness_review import explore as E
        code = textwrap.dedent('''
            def PROBE():
                import subprocess
                ns = {"subprocess": subprocess}
                src = "def look():\\n    p = subprocess.Popen(['true']); p.wait(); return p.returncode\\n"
                exec(compile(src, "/usr/lib/python3/ctypes/util.py", "exec"), ns)
                out = {"lookup": ns["look"]()}
                try:
                    subprocess.Popen(["true"])
                    out["other"] = "ran"
                except BaseException as e:
                    out["other"] = str(e)
                return out
            CASES = [("probe", PROBE)]
        ''')
        r = E._run(tempfile.mkdtemp(), code, sys.executable, probe=True)["probe"][1]
        self.assertIn("'lookup': 0", r)
        self.assertIn("side effect blocked", r)


class SmokingGunOnlyTest(unittest.TestCase):
    """2026-12-20: a line comment needs proof. A question from a static check (a removed check, an error handler)
    goes under 'Also worth a look'; a verifiable fact with real harm (a committed secret) stays on its line."""

    pr = PRCommentTruthTest.pr

    def test_removed_check_is_a_summary_question_not_a_line_comment(self):
        base = {"app/acct.py": "def withdraw(bal, amt):\n    if amt > bal:\n        raise ValueError('too much')\n"
                               "    return bal - amt\n",
                "tests/test_acct.py": "from app.acct import withdraw\n\n\ndef test_w():\n    assert withdraw(5, 1) == 4\n"}
        head = {"app/acct.py": "def withdraw(bal, amt):\n    return bal - amt\n"}
        out = self.pr(base, head)
        self.assertFalse(any("Check removed" in c["body"] for c in out["inline"]), out["inline"])
        self.assertIn("withdraw", out["summary"])

    def test_committed_secret_stays_on_its_line(self):
        key = "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc"
        base = {"app/cfg.py": "NAME = 'x'\n"}
        head = {"app/cfg.py": "NAME = 'x'\nSTRIPE_KEY = '%s'\n" % key}
        out = self.pr(base, head)
        self.assertTrue(any("app/cfg.py" == c["path"] for c in out["inline"]), out)
