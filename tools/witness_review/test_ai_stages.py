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
