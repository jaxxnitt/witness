"""The AI services other than Anthropic, against a pretend one on this machine."""
import contextlib
import http.client
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from witness_review import explain as X  # noqa: E402
from witness_review import local as L  # noqa: E402
from witness_review import services as V  # noqa: E402

KEY = "sk-test-0123456789abcdef"


class Pretend(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        s = self.server
        s.asked.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        code, body, head = s.answers.pop(0) if len(s.answers) > 1 else s.answers[0]
        self.send_response(code)
        for k, v in head.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    do_GET = do_POST

    def log_message(self, *a):
        pass


def said(text="fine", **usage):
    return 200, {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                 "usage": dict({"prompt_tokens": 1000, "completion_tokens": 100}, **usage)}, {}


class Services(unittest.TestCase):
    def setUp(self):
        self.s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pretend)
        self.s.asked, self.s.answers = [], [said()]
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
        self.addCleanup(self.s.server_close)
        self.addCleanup(self.s.shutdown)
        self.url = "http://127.0.0.1:%d/v1" % self.s.server_port
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        keep = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC", "WITNESS")) and k not in V.KEYS}
        for p in (mock.patch.dict(os.environ, dict(keep, WITNESS_EXPLAIN_CACHE=cache.name, HOME=cache.name, WITNESS_KEY_PASSED="1"), clear=True),
                  mock.patch.object(X, "SPENT", [0.0]), mock.patch.object(X, "STOPPED", [False]),
                  mock.patch.object(X.shutil, "which", lambda _: None), mock.patch.object(V.time, "sleep", lambda _: None),
                  mock.patch.object(V, "SERVICES", {k: (n, self.url, m) for k, (n, _, m) in V.SERVICES.items()})):
            p.start()
            self.addCleanup(p.stop)

    def ask(self, prompt="Is this right?", **kw):
        return X.ask(os.getcwd(), prompt, **kw)

    def test_each_key_gets_its_own_models_and_price(self):
        for var, (name, _, models) in V.SERVICES.items():
            for claude, (model, pin, pout) in zip(("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"), models):
                with self.subTest(var, model=claude), mock.patch.dict(os.environ, {var: KEY}):
                    self.assertEqual(X.backend(), "key")
                    self.assertEqual(X.reviewer("key", claude), (name, model))
                    d = self.ask(var + claude, model=claude, effort="xhigh")
                    path, head, body = self.s.asked[-1]
                    self.assertEqual((d["text"], d["model"], body["model"], path), ("fine", model, model, "/v1/chat/completions"))
                    self.assertEqual((head["Authorization"], body["reasoning_effort"]), ("Bearer " + KEY, "high"))
                    self.assertAlmostEqual(d["cost"], (1000 * pin + 100 * pout) / 1e6, places=4)

    def test_a_claude_login_or_key_comes_first(self):
        with mock.patch.dict(os.environ, OPENAI_API_KEY=KEY), mock.patch.object(X.shutil, "which", lambda _: "/bin/claude"):
            self.assertEqual(X.backend(), "claude")
            with mock.patch.dict(os.environ, WITNESS_EXPLAIN="key"):
                self.assertEqual(X.backend(), "key")
            with mock.patch.dict(os.environ, WITNESS_API_URL=self.url, WITNESS_LEAD_MODEL="m"):  # set for Witness alone
                self.assertEqual(X.backend(), "key")
            with mock.patch.dict(os.environ, ANTHROPIC_API_KEY=KEY), mock.patch.dict(sys.modules, anthropic=mock.Mock()):
                self.assertEqual(X.backend(), "api")
            with mock.patch.dict(os.environ, WITNESS_EXPLAIN="off"):
                self.assertIsNone(X.backend())
        self.assertIsNone(X.backend())

    def test_any_other_address(self):
        with mock.patch.dict(os.environ, WITNESS_API_URL=self.url + "/", WITNESS_LEAD_MODEL="my-model"):
            for claude in ("claude-sonnet-5-6", "my-model"):
                self.assertEqual(self.ask(claude, model=claude)["model"], "my-model")
            self.assertNotIn("Authorization", self.s.asked[-1][1])  # a model of one's own needs no key
            self.assertAlmostEqual(self.ask("cost")["cost"], 0.012)  # price not known: counted as a dear one
        with mock.patch.dict(os.environ, WITNESS_API_URL="http://example.com/v1"), self.assertRaisesRegex(V.Wrong, "https://"):
            V.service()
        with mock.patch.dict(os.environ, WITNESS_API_URL=self.url), self.assertRaisesRegex(V.Wrong, "WITNESS_LEAD_MODEL"):
            V.model("claude-opus-5-6")

    def test_what_goes_wrong_is_said_without_the_key(self):
        with mock.patch.dict(os.environ, OPENAI_API_KEY=KEY):
            self.s.answers = [(401, {"error": "Incorrect API key provided: " + KEY}, {})]
            e = self.ask("a")["error"]
            self.assertIn("OpenAI did not accept the key", e)
            self.assertNotIn("sk-test", e)
            self.assertEqual(len(self.s.asked), 1)
            self.s.answers = [(429, {"error": {"code": "insufficient_quota"}}, {})]
            self.assertIn("insufficient_quota", self.ask("b")["error"])
            self.assertEqual(len(self.s.asked), 2)  # no use asking again
            self.s.answers = [(429, {}, {}), (503, {}, {}), said("third time")]
            self.assertEqual(self.ask("c")["text"], "third time")
            self.s.answers = [(500, {}, {})]
            self.assertIn("error 500", self.ask("d")["error"])
            self.s.answers = [said("", completion_tokens=9000)]
            self.assertIn("no answer", self.ask("e")["error"])
            self.assertGreater(X.SPENT[0], 0.36)  # paid for all the same
        self.s.shutdown()
        self.s.server_close()

    def test_the_time_limit_holds_for_the_whole_answer(self):
        def drip(req):
            req.send_response(200)
            req.end_headers()
            with contextlib.suppress(OSError):
                for _ in range(60):
                    req.wfile.write(b" ")
                    req.wfile.flush()
                    stop.wait(0.2)
        stop = threading.Event()
        self.addCleanup(stop.set)
        with mock.patch.dict(os.environ, OPENAI_API_KEY=KEY), mock.patch.object(Pretend, "do_POST", drip), mock.patch.object(V, "left", lambda s: min(s, 1)):
            t = time.time()
            self.assertIn("took too long", self.ask("slow")["error"])
            self.assertLess(time.time() - t, 6)  # three tries of a second each, not of twelve

    def test_no_error_repeats_a_key(self):
        long = "x " * 90 + KEY  # the end of the key falls behind the cut: nothing of it may stay in front
        with mock.patch.dict(os.environ, OPENAI_API_KEY=KEY):
            for code, said_ in ((400, "bad key " + KEY), (500, long)):
                self.s.answers = [(code, {"error": said_}, {})]
                e = self.ask(str(code))["error"]
                self.assertIn("error %d" % code, e)
                self.assertNotIn("sk-", e)
        answer = mock.Mock(stdout=json.dumps({"is_error": True, "result": "bad key " + KEY}), stderr="")
        with mock.patch.dict(os.environ, ANTHROPIC_API_KEY=KEY, WITNESS_EXPLAIN="claude"), mock.patch.object(X.shutil, "which", lambda _: "/bin/claude"), \
                mock.patch.object(X, "_alone", lambda: []), mock.patch.object(X.subprocess, "run", lambda *a, **k: answer):
            self.assertIn("bad key (the key)", self.ask("claude")["error"])
        with mock.patch.dict(os.environ, ANTHROPIC_API_KEY=KEY, WITNESS_EXPLAIN="api"), mock.patch.dict(sys.modules, anthropic=mock.Mock()), \
                mock.patch.object(X, "_ask_api", side_effect=RuntimeError("bad key " + KEY)):
            self.assertIn("bad key (the key)", self.ask("api")["error"])

    def test_a_key_or_an_address_that_cannot_be_right_is_refused_unsaid(self):
        for env in ({"OPENAI_API_KEY": "sk-proj-Ab3dEf6hIj9k\nLmN0pQrStUvWxYz12345"}, {"WITNESS_API_URL": "https://bob:hunter2secret@localhost/v1"}, {"WITNESS_API_KEY": KEY, "WITNESS_EXPLAIN": "key"},
                    *({"WITNESS_API_URL": u} for u in ("https://bob:hun/ter2secret@host/v1", "https://bob:hun#ter2@host/v1", "https://localhost:hunter2secret/v1", "https://bob:hunter2\u2100@host/v1"))):
            with mock.patch.dict(os.environ, env), self.assertRaises(V.Wrong) as e:
                V.service()
            self.assertNotRegex(str(e.exception), "Ab3d|LmN0|hun|bob|0123456789")
            with mock.patch.dict(os.environ, env):
                self.assertIsNone(X.backend())  # the exact checks go on, and the reason is said
                self.assertIn(str(e.exception), L.how_to_log_in())
            with mock.patch.dict(os.environ, env):
                self.assertNotRegex(V.keyless("Invalid header value b'Bearer sk-proj-Ab3dEf6hIj9k\\nLmN0pQrStUvWxYz12345'") if "OPENAI_API_KEY" in env else "", "Ab3d|LmN0")

    def test_no_short_piece_of_a_broken_key_is_shown(self):
        with mock.patch.dict(os.environ, ANTHROPIC_API_KEY="sk-ant-abcdefgh\nXy12Zq7"):
            self.assertNotRegex(V.keyless("Illegal header value b'sk-ant-abcdefgh\\nXy12Zq7'"), "abcd|Xy12")
        with mock.patch.dict(os.environ, ANTHROPIC_API_KEY="test sk-test-9f8e7d6c5b4a"):
            self.assertEqual(V.keyless("invalid key sk-test-9f8e7d6c5b4a"), "invalid key (the key)")  # the longest piece first

    def test_a_blank_address_is_no_address(self):
        del os.environ["WITNESS_KEY_PASSED"]
        with mock.patch.dict(os.environ, {"WITNESS_API_URL": " ", "OPENAI_API_KEY": KEY}):
            self.assertIsNone(X.backend())

    def test_odd_answers_are_tried_again_or_repeated_in_words(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": KEY}):
            self.s.answers = [(200, {"error": {"message": "Provider returned error", "code": 502}}, {}), said("fine after all")]
            self.assertEqual(self.ask("one")["text"], "fine after all")
            self.s.answers = [(200, {"error": {"message": "Provider returned error", "code": 502}}, {})]
            self.assertIn("Provider returned error", self.ask("two")["error"])
            self.s.answers = [said([{"type": "text", "text": "in "}, {"type": "text", "text": "parts"}])]
            self.assertEqual(self.ask("three")["text"], "in parts")
            self.s.answers = [(400, {"error": {"message": "Incorrect API key provided: sk***ef"}}, {})]
            got = self.ask("four")["error"]
            self.assertIn("did not accept the key", got)
            self.assertNotIn("sk***ef", got)
            n = len(self.s.asked)
            self.s.answers = [(200, {"error": {"message": "Incorrect API key provided: sk***ef", "code": "invalid_api_key"}}, {})]
            got = self.ask("key under a 200")["error"]
            self.assertIn("did not accept the key", got)
            self.assertEqual(("sk***ef" in got, len(self.s.asked) - n), (False, 1))
            self.s.answers = [(200, {"error": {"message": "Provider returned error", "code": 408}}, {}), said("later")]
            self.assertEqual(self.ask("it passes")["text"], "later")
            self.s.answers = [(200, {"error": {"message": "Input was flagged by moderation", "code": 403}}, {})]
            self.assertIn("flagged by moderation", self.ask("content")["error"])
            self.s.answers = [(400, {"error": "reasoning_effort is not supported. See https://x.example/api-keys"}, {}), said("without it")]
            self.assertEqual(self.ask("effort", effort="high")["text"], "without it")
            with mock.patch.object(V, "_post", side_effect=[http.client.IncompleteRead(b"x"), (200, json.dumps(said("whole")[1]).encode())]):
                self.assertEqual(self.ask("in chunks")["text"], "whole")
            with mock.patch.object(V, "_post", side_effect=[(200, b'{"choices": [{"mess'), (200, json.dumps(said("whole")[1]).encode())]):
                self.assertEqual(self.ask("five")["text"], "whole")

    def test_a_key_found_by_chance_sends_nothing(self):
        os.environ.pop("WITNESS_KEY_PASSED")  # as on somebody's own machine
        for var in V.SERVICES:
            with self.subTest(var), mock.patch.dict(os.environ, {var: KEY}):
                self.assertIsNone(X.backend())
                self.assertIn("error", self.ask())
                self.assertIn("Found %s, and sent nothing: `WITNESS_EXPLAIN=key witness-review`" % var, L.how_to_log_in())
                with mock.patch.dict(os.environ, WITNESS_EXPLAIN="key"):
                    self.assertEqual(X.backend(), "key")
        self.assertEqual(self.s.asked, [])
        self.assertNotIn("Found", L.how_to_log_in())
        with mock.patch.dict(os.environ, WITNESS_API_URL=self.url, WITNESS_LEAD_MODEL="m"):
            self.assertEqual(X.backend(), "key")

    def test_the_command_names_who_gets_the_code(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        for cmd in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"]):
            subprocess.run(["git", "-C", root] + cmd, check=True)
        open(os.path.join(root, "a.py"), "w").close()
        out = io.StringIO()
        with mock.patch.dict(os.environ, OPENAI_API_KEY=KEY, WITNESS_EXPLAIN="key"), mock.patch("witness_review.prcomments.main", lambda _: 0), \
                contextlib.redirect_stdout(out):
            L.main(root, "HEAD")
        self.assertIn("go to OpenAI (%s, with your API key)" % V.SERVICES["OPENAI_API_KEY"][2][0][0], out.getvalue())
        self.assertNotIn("Anthropic", out.getvalue())

    def test_the_action_and_the_example_name_the_keys(self):
        top = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
        with open(os.path.join(top, "action.yml")) as a, open(os.path.join(top, "examples", "github", "witness.yml")) as b:
            action, example = a.read(), b.read()
        self.assertIn('WITNESS_KEY_PASSED: "1"', action)
        for name in V.KEYS + ("WITNESS_API_URL", "WITNESS_LEAD_MODEL"):
            self.assertIn(name, example)

    def test_the_key_does_not_follow_a_redirect(self):
        with mock.patch.dict(os.environ, OPENAI_API_KEY=KEY):
            self.s.answers = [(302, {}, {"Location": self.url + "/elsewhere"})]
            self.assertIn("error 302", self.ask()["error"])
        self.assertEqual([p for p, _, _ in self.s.asked], ["/v1/chat/completions"])

    def test_a_model_without_effort_and_a_service_that_names_its_cost(self):
        with mock.patch.dict(os.environ, OPENROUTER_API_KEY=KEY):
            self.s.answers = [(400, {"error": "Unknown parameter: reasoning_effort"}, {}), said(cost=0.5)]
            self.assertEqual(self.ask()["cost"], 0.5)
            self.assertNotIn("reasoning_effort", self.s.asked[-1][2])

    def test_the_cost_limit_holds_and_answers_are_not_shared(self):
        with mock.patch.dict(os.environ, OPENAI_API_KEY=KEY, WITNESS_MAX_COST="0.021"):
            self.assertIn("text", self.ask())
            self.assertTrue(self.ask()["cached"])
            self.assertIn("budget", self.ask("another")["error"])
        with mock.patch.dict(os.environ, GEMINI_API_KEY=KEY):
            self.assertFalse(self.ask()["cached"])  # another service's answer is asked for anew


if __name__ == "__main__":
    unittest.main()
