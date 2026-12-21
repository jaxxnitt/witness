"""The AI stages with a fake model: what they send, and what they do with good, malformed and failed answers.
No network, no cost."""
import os
import subprocess
import tempfile
import unittest

from witness_review import diffexec as D, judge as J


class G:
    def __init__(self, nodes):
        self.nodes = nodes


def repo(base, head):
    d = tempfile.mkdtemp()
    subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    for name, text in base.items():
        with open(os.path.join(d, name), "w") as fh:
            fh.write(text)
    subprocess.run(["git", "add", "-A"], cwd=d, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"], cwd=d, check=True)
    for name, text in head.items():
        with open(os.path.join(d, name), "w") as fh:
            fh.write(text)
    return d


class JudgeAllTest(unittest.TestCase):
    def setUp(self):
        self.root = repo({"m.py": "def f(x):\n    return x + 1\n"}, {"m.py": "def f(x):\n    return x + 2\n"})
        self.ctx = {"g": G({0: {"qual": "f"}}), "root": self.root, "base": "HEAD", "intent": "make f add two"}
        self.sent = []

    def diffs(self):
        return [{"fn": {"id": 0, "name": "f", "path": "m.py"}, "call": "f(1)", "before": ["returns", "2"],
                 "after": ["returns", "3"], "how": "called like this at test_m.py:3"}]

    def ask(self, answer):
        def fake(root, prompt, system=None, model=None, **kw):
            self.sent.append(prompt)
            return answer
        return fake

    def test_prompt_carries_both_versions_the_results_and_the_intent(self):
        d = self.diffs()
        J.judge_all(self.ctx, d, ask=self.ask({"text": '[{"change": 1, "verdict": "intended", "why": "asked for"}]'}))
        p = self.sent[0]
        for part in ("return x + 1", "return x + 2", "CALL: f(1)", "OLD VERSION: returns `2`", "make f add two"):
            self.assertIn(part, p)
        self.assertEqual(d[0]["judge"], {"verdict": "intended", "why": "asked for"})

    def test_answer_wrapped_in_prose_is_read(self):
        d = self.diffs()
        J.judge_all(self.ctx, d, ask=self.ask({"text": 'Sure.\n[{"change": 1, "verdict": "bug", "why": "off by one"}]\nDone',
                                               "cost": 0.02}))
        self.assertEqual(d[0]["judge"]["verdict"], "bug")

    def test_malformed_or_failed_answers_are_unsure_never_bug(self):
        for answer in ({"text": "I think it is a bug"}, {"text": '[{"change": 1, "verdict": "definitely"}]'},
                       {"error": "rate limited"}):
            d = self.diffs()
            J.judge_all(self.ctx, d, ask=self.ask(answer))
            self.assertEqual(d[0]["judge"]["verdict"], "unsure", answer)
        self.assertIn("rate limited", d[0]["judge"]["why"])


class BehaviourCommentTest(unittest.TestCase):
    def d(self, verdict=None):
        d = {"fn": {"name": "f", "path": "m.py", "line": 1}, "call": "f(1)", "before": ["returns", "2"],
             "after": ["returns", "3"], "how": "taken from the code", "tried": 4}
        if verdict:
            d["judge"] = {"verdict": verdict, "why": "the docstring says either"}
        return d

    def test_unsure_is_a_yellow_fact_with_the_reason(self):
        c = D.comment_for({}, self.d("unsure"))
        self.assertTrue(c["body"].startswith("\U0001f7e1"))
        self.assertIn("couldn't tell whether this is intended: the docstring says either", c["body"])

    def test_unjudged_is_orange_and_a_confirmed_ai_bug_is_red(self):
        self.assertTrue(D.comment_for({}, self.d(None))["body"].startswith("\U0001f7e0"))
        body = D.comment_for({}, self.d("bug"))["body"]
        self.assertTrue(body.startswith("\U0001f534 **Bug (AI review, shown by running code)**"), body)
        self.assertNotIn("no AI", body)


if __name__ == "__main__":
    unittest.main()


class SplitRunTest(unittest.TestCase):
    """The split run: a sandbox with no model access queues its questions, another machine answers them as text,
    and the next run in the sandbox reads the answers from the cache."""

    def setUp(self):
        from witness_review import explain as X
        self.X = X
        self.cache = tempfile.mkdtemp()
        self.env = {k: os.environ.get(k) for k in ("WITNESS_EXPLAIN", "WITNESS_EXPLAIN_CACHE")}
        os.environ["WITNESS_EXPLAIN_CACHE"] = self.cache

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_same_question_each_run(self):
        """A probe's error names the temporary folder it ran in and memory addresses: both change every run. Without
        removing them, each split-run round asked a new question and never reused an answer."""
        X = self.X
        os.environ["WITNESS_EXPLAIN"] = "queue"
        q = 'PROBE RESULT: File "%s/lib/m.py", line 4: bad <Row object at %s> in %s/lib/n.py'
        X.ask("/work/repo", q % ("/tmp/witness-explore-base-ab12cd34", "0x7f9a1c2b3d40", "/work/repo"), system="s")
        X.ask("/work/repo", q % ("/var/folders/x/T/witness-explore-base-zz99yy88", "0x10fe2c4b8a90", "/work/repo"),
              system="s")
        queued = os.listdir(os.path.join(self.cache, "queue"))
        self.assertEqual(len(queued), 1)
        import json
        sent = json.load(open(os.path.join(self.cache, "queue", queued[0])))["prompt"]
        self.assertNotIn("/work/repo", sent)
        self.assertIn("<witness-explore-base-tmp>/lib/m.py", sent)

    def test_queue_answer_and_reuse(self):
        X = self.X
        os.environ["WITNESS_EXPLAIN"] = "queue"
        r = X.ask("/nonexistent", "is fee(0) == 0 a bug?", system="judge", model="claude-opus-5-5")
        self.assertIn("queued", r["error"])
        self.assertEqual(len(os.listdir(os.path.join(self.cache, "queue"))), 1)
        sent = []
        real = (X.backend, X._ask_claude)
        X.backend = lambda: "claude"
        X._ask_claude = lambda p, s, m, e: (sent.append((p, s, m, e)) or "intended", 0.01, m)
        try:
            n, cost = X.answer_queue(self.cache, log=lambda m: None)
        finally:
            X.backend, X._ask_claude = real
        self.assertEqual((n, cost), (1, 0.01))
        self.assertEqual(sent, [("is fee(0) == 0 a bug?", "judge", "claude-opus-5-5", "low")])
        self.assertEqual(os.listdir(os.path.join(self.cache, "queue")), [])
        r = X.ask("/nonexistent", "is fee(0) == 0 a bug?", system="judge", model="claude-opus-5-5")
        self.assertEqual((r["text"], r["cached"]), ("intended", True))

    def test_a_question_filed_under_another_key_is_dropped(self):
        import json
        X = self.X
        q = os.path.join(self.cache, "queue")
        os.makedirs(q)
        with open(os.path.join(q, "0" * 32 + ".json"), "w") as fh:
            json.dump({"prompt": "anything", "system": None, "model": None, "effort": "low"}, fh)
        real = (X.backend, X._ask_claude)
        X.backend = lambda: "claude"
        X._ask_claude = lambda *a: self.fail("must not be sent")
        try:
            self.assertEqual(X.answer_queue(self.cache, log=lambda m: None), (0, 0.0))
        finally:
            X.backend, X._ask_claude = real
        self.assertFalse(os.path.exists(os.path.join(self.cache, "0" * 32 + ".json")))


class ProsecuteTest(unittest.TestCase):
    """A reviewer's concern becomes "shown by running code" only when Witness traced the probe into the changed
    function in both versions: a probe that reads the source, or a file Witness can't run, proves nothing."""

    def run_with(self, probe, path="m.py"):
        from witness_review import proofs as P
        root = repo({path: "def f(x):\n    return x + 1\n"}, {path: "def f(x):\n    return x + 2\n"})
        ctx = {"g": G({0: {"qual": "f", "line": 1, "end": 2}}), "root": root, "base": "HEAD",
               "facts": [{"id": 0, "name": "f", "path": path, "line": 1}]}

        def ask(root_, prompt, system=None, model=None, **kw):
            if system == P.PLAIN_SYSTEM:
                return {"text": '{"bugs": [{"file": "%s", "line": 2, "issue": "adds two now"}]}' % path}
            if "YOUR PROBE" not in prompt:
                return {"text": "```probe\n%s\n```" % probe}
            return {"text": '{"verdict": "bug", "why": "adds two", "call": "f(1)", "shown": 1}'}
        diffs = []
        J.prosecute(ctx, diffs, ask=ask)
        return diffs

    def test_a_probe_that_calls_the_function_is_shown(self):
        d = self.run_with("from m import f\nPROBE = lambda: f(1)")
        self.assertEqual(len(d), 1)
        self.assertEqual((d[0]["before"][1], d[0]["after"][1]), ("2", "3"))
        self.assertEqual(d[0]["call"], "f(x=1)")  # Witness's record of the call, not the AI's description

    def test_a_probe_that_reads_the_source_proves_nothing(self):
        self.assertEqual(self.run_with("PROBE = lambda: open('m.py').read()"), [])

    def same(self, probe):
        from witness_review import proofs as P
        old, new = "class R:\n    pass\n\n\ndef f(x):\n    return R()\n", "class R:\n    pass\n\n\ndef f(x):\n    # tidy\n    return R()\n"
        root = repo({"m.py": old}, {"m.py": new})
        ctx = {"g": G({0: {"qual": "f", "line": 5, "end": 7}}), "root": root, "base": "HEAD",
               "facts": [{"id": 0, "name": "f", "path": "m.py", "line": 5}]}

        def ask(root_, prompt, system=None, model=None, **kw):
            if system == P.PLAIN_SYSTEM:
                return {"text": '{"bugs": [{"file": "m.py", "line": 6, "issue": "x"}]}'}
            if "YOUR PROBE" not in prompt:
                return {"text": "```probe\n%s\n```" % probe}
            return {"text": '{"verdict": "bug", "why": "w", "lead": 1, "shown": 1}'}
        d = []
        J.prosecute(ctx, d, ask=ask)
        return d

    def test_a_probe_cannot_manufacture_a_difference(self):
        # behaviour unchanged (a comment added): an address, the source text or the clock in what the probe
        # returns must not count; only the changed function's own recorded calls do
        self.assertEqual(self.same("from m import f\nPROBE = lambda: f(1)"), [])
        self.assertEqual(self.same("import inspect\nfrom m import f\nPROBE = lambda: (f(1), inspect.getsource(f))"), [])
        self.assertEqual(self.same("import time\nfrom m import f\nPROBE = lambda: (f(1), time.time())"), [])

    def test_the_verdict_settles_only_the_lead_it_names(self):
        from witness_review import proofs as P, prcomments as PC
        root = repo({"m.py": "def f(x):\n    return x + 1\n" + "\n" * 8}, {"m.py": "def f(x):\n    return x + 2\n" + "\n" * 8})
        ctx = {"g": G({0: {"qual": "f", "line": 1, "end": 10}}), "root": root, "base": "HEAD",
               "facts": [{"id": 0, "name": "f", "path": "m.py", "line": 1}]}

        def ask(root_, prompt, system=None, model=None, **kw):
            if system == P.PLAIN_SYSTEM:
                return {"text": '{"bugs": [{"file": "m.py", "line": 2, "issue": "first"}, '
                                '{"file": "m.py", "line": 5, "issue": "second: adds two"}, '
                                '{"file": "m.py", "line": 8, "issue": "third"}]}'}
            if "YOUR PROBE" not in prompt:
                return {"text": "```probe\nfrom m import f\nPROBE = lambda: f(1)\n```"}
            return {"text": '{"verdict": "bug", "why": "adds two", "lead": 2, "shown": 1}'}
        d = []
        J.prosecute(ctx, d, ask=ask)
        self.assertEqual(d[0]["judge"]["prosecuted"], "second: adds two")
        self.assertEqual(d[0]["call"], "f(x=1)")
        body = PC.open_leads(ctx, d, None)[0]["body"]
        self.assertIn("first", body)
        self.assertIn("third", body)
        self.assertNotIn("second", body)

    def test_a_new_function_gets_no_probes(self):
        from witness_review import proofs as P
        root = repo({"m.py": "x = 1\n"}, {"m.py": "x = 1\n\n\ndef f(x):\n    return x + 2\n"})
        ctx = {"g": G({0: {"qual": "f", "line": 4, "end": 5}}), "root": root, "base": "HEAD",
               "facts": [{"id": 0, "name": "f", "path": "m.py", "line": 4}]}
        asked = []

        def ask(root_, prompt, system=None, model=None, **kw):
            asked.append(system)
            if system == P.PLAIN_SYSTEM:
                return {"text": '{"bugs": [{"file": "m.py", "line": 5, "issue": "x"}]}'}
            return {"text": "```probe\nPROBE = lambda: 1\n```"}
        J.prosecute(ctx, [], ask=ask)
        self.assertTrue(all(s == P.PLAIN_SYSTEM for s in asked))
        self.assertEqual(ctx["lead_verdicts"][0][0], "new")

    def test_code_witness_cannot_run_is_never_shown(self):
        self.assertEqual(self.run_with("PROBE = lambda: open('m.ts').read()", path="m.ts"), [])


class RefuteTest(unittest.TestCase):
    """A bug verdict survives only if the second look still says bug; withdrawn or unsure moves it off red, and a
    failed or unreadable answer leaves the verdict as it was, marked unchecked."""

    def run_with(self, answer):
        root = repo({"m.py": "def f(x):\n    return x + 1\n"}, {"m.py": "def f(x):\n    return x + 2\n"})
        ctx = {"g": G({0: {"qual": "f", "line": 1, "end": 2}}), "root": root, "base": "HEAD"}
        d = [{"fn": {"id": 0, "name": "f", "path": "m.py"}, "call": "f(1)", "before": ["returns", "2"],
              "after": ["returns", "3"], "how": "x", "judge": {"verdict": "bug", "why": "adds two"}}]
        J.refute(ctx, d, ask=lambda *a, **k: answer)
        return d[0]["judge"]

    def test_confirmed(self):
        j = self.run_with({"text": '{"verdict": "bug", "why": "callers expect plus one"}'})
        self.assertEqual((j["verdict"], j.get("checked")), ("bug", True))

    def test_withdrawn(self):
        j = self.run_with({"text": '{"verdict": "intended", "why": "the docstring says plus two"}'})
        self.assertEqual(j["verdict"], "intended")
        self.assertEqual(j["refuted"], "adds two")

    def test_failed_answer_is_not_a_confirmation(self):
        j = self.run_with({"error": "timeout"})
        self.assertEqual(j["verdict"], "bug")
        self.assertFalse(j.get("checked"))


class ProbeSandboxTest(unittest.TestCase):
    def test_a_probe_cannot_read_the_jobs_tokens(self):
        # AI-written probes run the pull request's code: same sandbox and filtered environment as every other run
        import sys
        from witness_review import explore as E
        d = tempfile.mkdtemp()
        old = os.environ.get("GITHUB_TOKEN")
        os.environ["GITHUB_TOKEN"] = "ghs_" + "not-a-real-token"
        try:
            out = E._run(d, "import os\nPROBE = lambda: os.environ.get('GITHUB_TOKEN')\nCASES = [('probe', PROBE)]\n",
                         sys.executable, probe=True)
        finally:
            if old is None:
                os.environ.pop("GITHUB_TOKEN", None)
            else:
                os.environ["GITHUB_TOKEN"] = old
        self.assertEqual(out["probe"], ["returns", "None"])

    def test_a_probe_cannot_write_outside_its_folder(self):
        import sys
        from witness_review import explore as E, sandbox as SB
        if SB.kind() == "guard":
            self.skipTest("no OS sandbox here")
        target = os.path.join(os.path.realpath(os.path.expanduser("~")), ".witness-probe-marker-%d" % os.getpid())
        d = tempfile.mkdtemp()
        try:
            out = E._run(d, "PROBE = lambda: open(%r, 'w').write('x')\nCASES = [('probe', PROBE)]\n" % target,
                         sys.executable, probe=True)
            self.assertEqual(out["probe"][0], "raises")
            self.assertFalse(os.path.exists(target))
        finally:
            if os.path.exists(target):
                os.remove(target)


class CallRecordTest(unittest.TestCase):
    """What Witness records of the changed function's calls must be true: it is what a red comment shows."""

    def record(self, src, probe, name="f"):
        import sys
        from witness_review import explore as E
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "m.py"), "w") as fh:
            fh.write(src)
        lines = src.splitlines()
        lo = next(k + 1 for k, t in enumerate(lines) if t.startswith("def %s" % name))
        out = E._run(d, probe + "\nCASES = [('probe', PROBE)]\n", sys.executable, (lo, len(lines), []), "m.py",
                     probe=True, name=name)
        return [(c["args"], tuple(c["out"])) for c in out.get("__calls__", [])], d

    def test_a_raise_through_finally_is_a_raise(self):
        calls, _ = self.record("def f(x):\n    try:\n        raise ValueError('bad')\n    finally:\n        y = 1\n",
                               "from m import f\nPROBE = lambda: f(1)")
        self.assertEqual(calls, [("x=1", ("raises", "ValueError: bad"))])

    def test_a_caught_exception_then_return_is_a_return(self):
        calls, _ = self.record("def f(x):\n    try:\n        raise ValueError('bad')\n    except ValueError:\n"
                               "        return 5\n", "from m import f\nPROBE = lambda: f(1)")
        self.assertEqual(calls, [("x=1", ("returns", "5"))])

    def test_varargs_recorded_and_nested_code_not(self):
        calls, _ = self.record("def f(*a, **k):\n    g = lambda v: v + 1\n    return [g(x) for x in a]\n",
                               "from m import f\nPROBE = lambda: f(1, 2, z=3)")
        self.assertEqual(calls, [("a=(1, 2), k={'z': 3}", ("returns", "[2, 3]"))])

    def test_the_checkout_path_is_not_behaviour(self):
        calls, d = self.record("import os\n\n\ndef f(x):\n    return os.path.abspath(x)\n",
                               "from m import f\nPROBE = lambda: f('a')")
        self.assertEqual(calls, [("x='a'", ("returns", "'<repo>/a'"))])


class ProsecuteEvidenceTest(unittest.TestCase):
    def test_an_intended_difference_cannot_convict_a_different_concern(self):
        # x+1 -> x+2 is intended; the lead is about None, which crashes in both. The model may call it a bug, but
        # it can't cite a recorded difference for its concern: no conviction, and the lead is still posted
        from witness_review import proofs as P, prcomments as PC
        root = repo({"m.py": "def f(x):\n    return x + 1\n"}, {"m.py": "def f(x):\n    return x + 2\n"})
        ctx = {"g": G({0: {"qual": "f", "line": 1, "end": 2}}), "root": root, "base": "HEAD",
               "facts": [{"id": 0, "name": "f", "path": "m.py", "line": 1}]}

        def ask(root_, prompt, system=None, model=None, **kw):
            if system == P.PLAIN_SYSTEM:
                return {"text": '{"bugs": [{"file": "m.py", "line": 2, "issue": "f(None) crashes"}]}'}
            if "YOUR PROBE" not in prompt:
                return {"text": "```probe\nfrom m import f\nPROBE = lambda: (f(1), f(None))\n```"}
            return {"text": '{"verdict": "bug", "why": "f(None) raises TypeError", "lead": 1, "shown": 0}'}
        d = []
        J.prosecute(ctx, d, ask=ask)
        self.assertEqual(d, [])
        posted = PC.open_leads(ctx, d, None)
        self.assertEqual(len(posted), 1)
        self.assertIn("f(None) crashes", posted[0]["body"])
        self.assertIn("no experiment showed", posted[0]["body"])


class ExploreEndToEndTest(unittest.TestCase):
    """explore.check through the real harness: its own records (__calls__) are never taken for test inputs.
    v0.7.0 crashed here (IndexError / unhashable dict) on any function whose calls were recorded."""

    def check(self, base, head, cases):
        from witness_review import explore as E
        root = repo({"m.py": base}, {"m.py": head})
        g = G({0: {"qual": "f", "name": "f", "kind": "fn", "path": "m.py", "line": 1, "end": 2}})
        g.edges = []
        ctx = {"g": g, "root": root, "base": "HEAD",
               "facts": [{"id": 0, "name": "f", "path": "m.py", "line": 1, "status": "M"}]}
        return E.check(ctx, ask=lambda *a, **k: {"text": "```python\n%s\n```" % cases, "cost": 0})

    def test_a_difference_is_found_and_is_a_real_pair(self):
        found, notes, _ = self.check("def f(x):\n    return x + 1\n", "def f(x):\n    return x + 2\n",
                                     "from m import f\nCASES = [('one', lambda: f(1)), ('two', lambda: f(2))]")
        self.assertEqual(len(found), 1, notes)
        self.assertEqual((found[0]["before"], found[0]["after"]), (["returns", "2"], ["returns", "3"]))
        for call, b, a, _, _ in found[0]["examples"]:
            self.assertNotIn("__", call)
            self.assertTrue(isinstance(b[0], str) and isinstance(a[0], str))

    def test_no_difference_and_no_crash_when_nothing_changes_or_no_call_is_recorded(self):
        for cases in ("from m import f\nCASES = [('one', lambda: f(1))]", "CASES = [('none', lambda: 1)]"):
            found, notes, _ = self.check("def f(x):\n    return x + 1\n", "def f(x):\n    y = x\n    return y + 1\n", cases)
            self.assertEqual(found, [], notes)


class StageGuardTest(unittest.TestCase):
    def test_a_failing_stage_is_reported_and_the_review_goes_on(self):
        from witness_review import prcomments as PC
        ctx = {}

        def boom():
            raise IndexError("list index out of range")
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(PC._stage(ctx, "explore", boom, ([], [], 0)), ([], [], 0))
        self.assertEqual(ctx["stage_errors"], ["explore"])
        self.assertIn("IndexError", err.getvalue())
