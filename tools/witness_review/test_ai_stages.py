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

    def test_unjudged_and_bug_stay_orange(self):
        for v in (None, "bug"):
            self.assertTrue(D.comment_for({}, self.d(v))["body"].startswith("\U0001f7e0"), v)


if __name__ == "__main__":
    unittest.main()
