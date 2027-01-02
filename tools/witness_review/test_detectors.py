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

os.environ["WITNESS_CACHE_DIR"] = tempfile.mkdtemp()  # tests never touch the real cache folder
os.environ["WITNESS_ALLOW_MACOS_RUN"] = "1"  # test repositories commit as a test user, not as you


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



def user_git_env():
    """The user's own git, as when they commit: without the settings Witness gives its own git commands (no hooks)."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}

class SeededMistakes(unittest.TestCase):
    def test_login_cookie_flags(self):
        base = {"login.py": "def login(response, value):\n    return response\n"}
        head = {"login.py": textwrap.dedent("""\
            def login(response, value):
                response.set_cookie("session", value)
                response.set_cookie("sessionid", value, httponly=True)
                response.set_cookie(
                    key="login", value=value, secure=True)
                response.set_cookie("sid", value, secure=False, httponly=True)
                return response
            """)}
        r = review(base, head)
        flags = {f["line"]: f["text"] for f in r["findings"] if f["detector"] == "D-S6"}
        self.assertEqual(set(flags), {2, 3, 4, 6})
        self.assertIn("Secure", flags[2])
        self.assertIn("HttpOnly", flags[2])
        self.assertIn("Secure", flags[3])
        self.assertNotIn("HttpOnly", flags[3])
        self.assertIn("HttpOnly", flags[4])
        self.assertNotIn("Secure", flags[4])
        self.assertIn("Secure", flags[6])

    def test_common_login_cookie_names(self):
        for name in ("access_token", "refresh_token", "auth_token", "session_token", "jwt"):
            with self.subTest(name=name):
                head = {"login.py": 'response.set_cookie("%s", value)\n' % name}
                self.assertIn("D-S6", detectors(review({"login.py": ""}, head)))

    def test_login_cookie_with_future_expiry(self):
        head = {"login.py": 'response.set_cookie("session", value, expires="Fri, 01 Jan 2100 00:00:00 GMT")\n'}
        self.assertIn("D-S6", detectors(review({"login.py": ""}, head)))

    def test_positive_integer_cookie_expiry(self):
        for seconds in (1800, 1):
            with self.subTest(seconds=seconds):
                head = {"login.py": 'response.set_cookie("session", v, expires=%d)\n' % seconds}
                r = review({"login.py": ""}, head)
                hits = [f for f in r["findings"] if f["detector"] == "D-S6"]
                self.assertEqual(len(hits), 1)
                self.assertIn("Secure", hits[0]["text"])
                self.assertIn("HttpOnly", hits[0]["text"])

    def test_edited_login_cookie_flags(self):
        source = textwrap.dedent("""\
            response.set_cookie(
                "session", value,
                secure=True,
                httponly=True,
            )
            """)
        for head, flag in ((source.replace("secure=True", "secure=False"), "Secure"),
                           (source.replace("    httponly=True,\n", ""), "HttpOnly")):
            with self.subTest(flag=flag):
                r = review({"login.py": source}, {"login.py": head})
                hits = [f for f in r["findings"] if f["detector"] == "D-S6"]
                self.assertEqual([f["line"] for f in hits], [1])
                self.assertIn(flag, hits[0]["text"])
                self.assertNotIn("HttpOnly" if flag == "Secure" else "Secure", hits[0]["text"])

    def test_chained_login_cookie_points_to_method(self):
        base = {"login.py": "reply = (make_response()\n         .prepare()\n)\n"}
        head = {"login.py": base["login.py"].replace('\n)', '\n         .set_cookie("session", value)\n)')}
        hits = [f for f in review(base, head)["findings"] if f["detector"] == "D-S6"]
        self.assertEqual([f["line"] for f in hits], [3])

    def test_new_copy_of_login_cookie(self):
        cookie = 'response.set_cookie("session", value)\n'
        base = {"login.py": "prepare()\n" + cookie}
        head = {"login.py": cookie + base["login.py"]}
        hits = [f for f in review(base, head)["findings"] if f["detector"] == "D-S6"]
        self.assertEqual([f["line"] for f in hits], [1])

    def test_removed_cookie_does_not_hide_a_flag_deletion(self):
        cookie = 'response.set_cookie(\n    "session", value,\n)\n'
        protected = cookie.replace(")\n", "    secure=True, httponly=True,\n)\n")
        context = "setup()\nprepare()\ncheck()\n"
        base = {"login.py": cookie + context + protected}
        head = {"login.py": context + cookie}
        hits = [f for f in review(base, head)["findings"] if f["detector"] == "D-S6"]
        self.assertEqual([f["line"] for f in hits], [4])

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

    def test_file_path_from_request_input(self):
        base = {"app/up.py": "X = 1\n"}
        direct = {"app/up.py": "def show(request):\n"
                               "    return open('uploads/' + request.args['name']).read()\n"}
        self.assertIn("D-S3", detectors(review(base, direct)))
        via_name = {"app/up.py": "def show(request):\n"
                                 "    name = request.args['name']\n"
                                 "    return open('uploads/' + name).read()\n"}
        self.assertIn("D-S3", detectors(review(base, via_name)))
        joined = {"app/up.py": "def show(request):\n"
                               "    name = request.args['name']\n"
                               "    path = os.path.join('uploads', name)\n"
                               "    return open(path).read()\n"}
        self.assertIn("D-S3", detectors(review(base, joined)))
        fstring = {"app/up.py": "def show(request):\n"
                                "    return open(f\"uploads/{request.args['name']}\").read()\n"}
        self.assertIn("D-S3", detectors(review(base, fstring)))

    def test_cleaned_or_fixed_file_path_is_not_flagged(self):
        base = {"app/up.py": "X = 1\n"}
        cleaned = {"app/up.py": "def show(request):\n"
                                "    name = secure_filename(request.files['f'].filename)\n"
                                "    return send_file('uploads/' + name)\n"}
        self.assertNotIn("D-S3", detectors(review(base, cleaned)))
        fixed = {"app/up.py": "def show():\n    return open('uploads/report.txt').read()\n"}
        self.assertNotIn("D-S3", detectors(review(base, fixed)))
        recleaned = {"app/up.py": "def show(request):\n"
                                  "    name = request.args['name']\n"
                                  "    name = secure_filename(name)\n"
                                  "    return open('uploads/' + name).read()\n"}
        self.assertNotIn("D-S3", detectors(review(base, recleaned)))

    def test_request_taint_stays_in_its_function(self):
        base = {"app/up.py": "X = 1\n"}
        other = {"app/up.py": "def show(request):\n"
                              "    name = request.args['name']\n"
                              "    return name\n\n"
                              "def fixed(name):\n"
                              "    return open('uploads/' + name).read()\n"}
        self.assertNotIn("D-S3", detectors(review(base, other)))
        module = {"app/up.py": "name = request.args['name']\n\n"
                               "def fixed():\n"
                               "    return open('uploads/name.txt').read()\n"}
        self.assertNotIn("D-S3", detectors(review(base, module)))

    def test_only_the_path_argument_is_checked(self):
        base = {"app/up.py": "X = 1\n"}
        written = {"app/up.py": "def save(request):\n"
                                "    open('out.bin', 'wb').write(request.data)\n"
                                "    open('log.txt', 'w').write(request.form['msg'])\n"}
        self.assertNotIn("D-S3", detectors(review(base, written)))
        # an unrelated secure_filename on the line does not clean the path
        beside = {"app/up.py": "def show(request):\n"
                               "    name = request.args['name']\n"
                               "    data = open('uploads/' + name).read(); cleaned = secure_filename('x.txt')\n"
                               "    return data\n"}
        self.assertIn("D-S3", detectors(review(base, beside)))
        # a tainted word inside the fixed path string is not the variable
        literal = {"app/up.py": "def show(request):\n"
                                "    report = request.args['report']\n"
                                "    return open('uploads/report.txt').read()\n"}
        self.assertNotIn("D-S3", detectors(review(base, literal)))
        qualified = {"app/up.py": "def show(request):\n"
                                  "    return flask.send_file(request.args['p'])\n\n"
                                  "def other(request):\n"
                                  "    return pathlib.Path(request.args['p']).read_bytes()\n"}
        self.assertIn("D-S3", detectors(review(base, qualified)))

    def test_request_paths_read_with_the_parser(self):
        name, base = "    name = request.args['name']\n", {"app/up.py": "X = 1\n"}
        sql = '    db.execute("""\n        SELECT 1\n    """, (1,))\n'
        for want, code in (
                (True, sql + name + "    open('u/' + name)\n"),  # reading goes on after a text over several lines
                (False, name + sql + "\ndef fixed(name):\n    open(name)\n"),
                (True, name + "    (UPLOADS / name).read_text()\n"),
                (True, name + "    if (not name or\n            len(name) > 50):\n        name = 'd.txt'\n    open('u/' + name)\n"),
                (True, name + "    p = 'u/' + \\\n        name\n    open(p)\n"),
                (True, "    if (name := request.args['name']):\n        open(name)\n"),
                (True, "    for f in request.files.values():\n        open('u/' + f.filename)\n"),
                (True, "    try:\n        name = request.args['name']\n    except KeyError:\n        return\n    else:\n        open(name)\n"),
                (True, "    open(request.get_json()['name'])\n"),
                (False, name + "    if name:\n        name = secure_filename(name)\n    open('u/' + name)\n"),
                (False, name + "    open('u/' + os.path.basename(name))\n"),
                (False, "    open('u/%d.txt' % int(request.args['id']))\n"),
                (False, name + "    # open('u/' + name)\n"),
                (False, "    user = User.query.get(request.args['id'])\n    open(user.avatar)\n"),
                (True, "    return open(request.args['n']).name\n"),
                (True, "    f = request.FILES['f']\n    open('u/' + f.name, 'wb')\n"),
                (True, name + "    everyone = [name for name in ITEMS]\n    open(name)\n"),
                (True, name + "    try:\n        name = int(name)\n    except ValueError:\n        pass\n    open(name)\n"),
                (False, name + "    try:\n        name = int(name)\n    except ValueError:\n        abort(400)\n    open(name)\n"),
                (False, name + "    if name not in ALLOWED:\n        abort(404)\n    open('u/' + name)\n"),
                (False, "    open('u/' + Path(request.args['name']).name)\n"),
                (False, "    return Path(request.files['f'].filename).suffix\n"),
                (False, "    return request.FILES['f'].open()\n"),
                (False, "    for n in [secure_filename(f.filename) for f in request.files.getlist('f')]:\n        open('u/' + n)\n"),
                (False, "    for n in request.args.getlist('n'):\n        if n not in ALLOWED:\n            continue\n        open(n)\n"),
                (False, name + "    if name in ALLOWED:\n        return open('u/' + name)\n"),
                (False, name + "    if not name or name not in ALLOWED:\n        abort(404)\n    open(name)\n"),
                (True, name + "    if name in BLOCKED:\n        abort(404)\n    open(name)\n"),
                (True, name + "    if name in ALLOWED or admin:\n        open(name)\n"),
                (False, name + "    try:\n        return cache[name]\n    except KeyError:\n        name = 'd.txt'\n    open(name)\n"),
                (True, "    try:\n        name = request.args['n']\n        return work(name)\n    except OSError:\n        open(name)\n"),
                (True, "    name = 'd'\n    try:\n        x()\n    finally:\n        name = request.args['n']\n    open(name)\n"),
                (True, "    for k in KEYS:\n        name = request.args[k]\n        if name:\n            break\n        name = 'd'\n    open(name)\n"),
                (True, name + "    with suppress(KeyError):\n        return cache[name]\n    open(name)\n"),
                (False, "    return send_file(io.BytesIO(request.data))\n"),
                (False, "    open('u/%s' % request.args.get('id', type=int))\n"),
                (True, "    for n in sorted(request.args.getlist('n'), key=len):\n        open(n)\n"),
                (True, "    f = request.files['f']\n    f.save(os.path.join('u', f.filename))\n"),
                (True, "    f = request.files['f']\n    path = 'u/' + f.filename\n    f.save(path)\n"),
                (False, "    f = request.files['f']\n    f.save('u/' + secure_filename(f.filename))\n"),
                (False, "    form.save(request.POST)\n"),
                (False, "    f = request.files['f']\n    _, ext = os.path.splitext(f.filename)\n    f.save('u/' + uuid4().hex + ext)\n"),
                (False, "    f = request.files['f']\n    f.save('u/' + uuid4().hex + '.' + f.filename.rsplit('.', 1)[1].lower())\n"),
                (True, "    f = request.files['f']\n    stem, ext = os.path.splitext(f.filename)\n    f.save('u/' + stem + ext)\n"),
                (False, name + "    open(safe_join('u', name))\n"),
                (False, name + "    open(name if name in ALLOWED else 'd.txt')\n"),
                (True, name + "    open('d.txt' if not name else name)\n"),
                (True, name + "    open('d.txt' if name in ALLOWED else name)\n"),
                (False, name + "    return open(name) if name in ALLOWED else None\n"),
                (False, name + "    return name in ALLOWED and open(name)\n"),
                (True, name + "    return name in ALLOWED or open(name)\n"),
                (False, "    return [open(n) for n in request.args.getlist('n') if n in ALLOWED]\n"),
                (True, "    try:\n        f = request.files['f']\n    except KeyError:\n        f = None\n    f.save('u/' + f.filename)\n"),
                (True, "    f = request.files['f'] if 'f' in request.files else None\n    f.save('u/' + f.filename)\n"),
                (True, "    for key, f in request.files.items():\n        f.save('u/' + f.filename)\n"),
                (True, "    for i, f in enumerate(request.files.getlist('f')):\n        f.save('u/' + f.filename)\n"),
                (False, "    for i, f in enumerate(request.files.getlist('f')):\n        f.save('u/%d.png' % i)\n"),
                (True, "    if ok and (n := request.args.get('n')):\n        open(n)\n"),
                (True, "    if request.method == 'POST' and (f := request.files.get('f')):\n        f.save('u/' + f.filename)\n"),
                (True, "    if request.method == 'POST' and (n := request.form.get('n')):\n        open(n)\n"),
                (True, "    f, n = request.files['f'], request.form['n']\n    f.save('u/' + f.filename)\n"),
                (True, "    files = [f for f in request.files.getlist('f') if f.filename]\n    for f in files:\n        f.save('u/' + f.filename)\n"),
                (False, "    open(x" + ".filename()" * 60 + ")\n"),  # must not take for ever
                (False, "    try:\n" + "".join("        x%d = x%d\n" % (n + 1, n) for n in range(2000)) + "    except OSError:\n        pass\n"),
                (False, "    x = " + 'f"{' * 2000 + "\n")):  # nested this deep it can't be read, and must not stop the review
            with self.subTest(code[:80]):
                found = detectors(review(base, {"app/up.py": "def show(request):\n" + code}))
                (self.assertIn if want else self.assertNotIn)("D-S3", found)
        # cleaning removed above an open() that didn't change: the question goes on the changed line
        before = "def show(request):\n    name = secure_filename(request.args['name'])\n    return open('u/' + name).read()\n"
        after = before.replace("secure_filename(request.args['name'])", "request.args['name']")
        self.assertIn("D-S3", detectors(review({"app/up.py": before}, {"app/up.py": after})))
        before = "def show(request):\n    name = request.args['name']\n    path = 'u/' + secure_filename(name)\n    return open(path).read()\n"
        self.assertIn("D-S3", detectors(review({"app/up.py": before}, {"app/up.py": before.replace("secure_filename(name)", "name")})))

    def test_request_path_review_points(self):
        base = {"app/up.py": "X = 1\n"}
        # os.path is not the tainted variable path, and a comment is not code
        attr = {"app/up.py": "def show(request):\n"
                             "    path = request.args['p']\n"
                             "    path = os.path.join('uploads', secure_filename(path))\n"
                             "    return open(os.path.join('static', 'x.txt')).read()\n\n"
                             "def other():\n"
                             "    fixed = 'a.txt'  # not request.args\n"
                             "    return open(fixed).read()\n"}
        self.assertNotIn("D-S3", detectors(review(base, attr)))
        # every Path component counts, including one joined with /
        parts = {"app/up.py": "def show(request):\n"
                              "    return Path('uploads', request.args['name']).read_bytes()\n\n"
                              "def other(request):\n"
                              "    return (Path('uploads') / request.args['name']).read_bytes()\n"}
        self.assertIn("D-S3", detectors(review(base, parts)))
        # annotated and wrapped assignments carry taint; a keyword argument does not clean it
        wrapped = {"app/up.py": "def show(request):\n"
                                "    name: str = request.args['name']\n"
                                "    path = os.path.join(\n"
                                "        'uploads', name)\n"
                                "    render(name='x.txt')\n"
                                "    return open(path).read()\n"}
        self.assertIn("D-S3", detectors(review(base, wrapped)))
        # a clean value set only in a branch does not clean the request value
        branch = {"app/up.py": "def show(request):\n"
                               "    name = request.args.get('name')\n"
                               "    if not name:\n"
                               "        name = 'default.txt'\n"
                               "    return open('uploads/' + name).read()\n"}
        self.assertIn("D-S3", detectors(review(base, branch)))
        # a wrapped def signature does not end the function before its body
        sig = {"app/up.py": "def show(\n"
                            "        request):\n"
                            "    name = request.args['name']\n"
                            "    return open('uploads/' + name).read()\n\n"
                            "def fixed(name):\n"
                            "    return open('uploads/' + name).read()\n"}
        self.assertIn("D-S3", detectors(review(base, sig)))

    def test_debug_statements_outside_tests(self):
        for ext, line in [("js", "debugger"), ("ts", "debugger; // stop"),
                          ("js", "if (ready) debugger;"),
                          ("js", "if (x) { debugger; }"), ("js", "else debugger;"),
                          ("js", "debugger; run();"),
                          ("ex", "IEx.pry"), ("exs", "IO.inspect value"),
                          ("py", "import ipdb"), ("rb", "binding.irb"),
                          ("cs", "Debugger.Break();"), ("ex", "IEx.pry()"),
                          ("exs", "IO.inspect(value)")]:
            with self.subTest(line=line):
                path = "src/module." + ext
                self.assertIn("D-L2", detectors(review({path: "\n"}, {path: line + "\n"})))

    def test_debugger_in_prose_or_tests(self):
        for path, line in [("src/app.js", 'const label = "open the debugger";'),
                           ("src/app.js", "const debuggerEnabled = true;"),
                           ("src/app.js", "obj.debugger = true;"),
                           ("tests/app.test.js", "debugger")]:
            with self.subTest(line=line):
                self.assertNotIn("D-L2", detectors(review({path: "\n"}, {path: line + "\n"})))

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
    temporary folders or using the network, whatever Python API it uses (pathlib and os.open once got out)."""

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

    def ctx(self):
        return {"root": "/nonexistent", "base": "HEAD", "facts": [
            {"id": 1, "name": "tier_discount", "path": "p.py", "line": 4, "status": "M", "tests": ["t.py"]},
            {"id": 2, "name": "prorate", "path": "p.py", "line": 11, "status": "M", "tests": ["t.py"]}]}

    def comment(self, **b):
        from witness_review import prcomments as P
        return P.old_test_comments(self.ctx(), [dict({"test": "t.py::test_invoice", "path": "t.py", "name": "test_invoice",
                                                      "message": "assert 60 == 15", "edited": "", "frames": []}, **b)])[0]

    def test_the_function_that_running_showed_beats_the_traceback(self):
        c = self.comment(by=("p.py", "prorate"), frames=[("t.py", 7, "test_invoice"), ("p.py", 5, "tier_discount")])
        self.assertEqual(c["line"], 11)
        self.assertIn("With only the old `prorate` put back, this test passes again.", c["body"])
        self.assertNotIn("tier_discount", c["body"])

    def test_a_traceback_says_only_where_it_went(self):
        c = self.comment(frames=[("t.py", 7, "test_invoice"), ("p.py", 5, "tier_discount")])
        self.assertEqual(c["line"], 4)
        self.assertIn("goes through `tier_discount`", c["body"])
        self.assertIn("couldn't tell which change", c["title"])

    def test_with_neither_it_blames_nothing(self):
        c = self.comment()
        self.assertIn("Witness couldn't tell which of this pull request's changes breaks it", c["body"])
        self.assertNotIn("tier_discount", c["title"])

    def test_tests_with_one_cause_share_a_comment(self):
        from witness_review import prcomments as P
        bs = [{"test": "t.py::test_%d" % k, "path": "t.py", "name": "test_%d" % k, "message": "m", "edited": "", "frames": [],
               "by": ("p.py", "prorate")} for k in range(7)]
        cs = P.old_test_comments(self.ctx(), bs + [dict(bs[0], test="t.py::test_z", name="test_z", by=("p.py", "tier_discount"))])
        self.assertEqual([c["line"] for c in cs], [11, 4])
        self.assertIn("**7 tests that passed before", cs[0]["body"])
        self.assertIn("and 2 more", cs[0]["body"])

    def test_long_failure_message_clips_at_a_whole_word(self):
        message = "assert " + "word " * 60
        c = self.comment(message=message)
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
            return [] if method == "GET" else {"data": {"viewer": {"login": "w[bot]"}}}
        real, prcomments._api = prcomments._api, fake
        try:
            prcomments.post([{"path": "a.py", "line": 5, "side": "RIGHT", "body": "y", "key": "a.py::g::q::2"}],
                            "o/r", 7, "abc", "t")
        finally:
            prcomments._api = real
        self.assertIn("<!-- witness-kind:ai-unproven -->", [d for m, d in calls if m == "POST"][1]["comments"][0]["body"])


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


class LinkedPythonTest(unittest.TestCase):
    def test_every_step_of_a_linked_interpreter_can_be_read(self):
        """`uv venv` links to a folder that is a link itself; only its end was mounted: "python: not found", and nothing ran."""
        from witness_review import sandbox as SB
        d = os.path.realpath(tempfile.mkdtemp())
        write(d, {"py-3.9.1/bin/python3.9": "", ".venv/pyvenv.cfg": "home = %s/py-3.9/bin\n" % d, ".venv/bin/x": ""})
        os.symlink(d + "/py-3.9.1", d + "/py-3.9")
        os.symlink(d + "/py-3.9/bin/python3.9", d + "/.venv/bin/python")
        self.assertLessEqual({d + "/.venv", d + "/py-3.9", d + "/py-3.9.1"}, SB._prefixes([d + "/.venv/bin/python"]))
        self.assertLessEqual({d + "/py-3.9", d + "/py-3.9.1"}, set(SB._readable(["/bin/sh"], [d + "/py-3.9"])))  # a test's command, started by a shell
        self.assertEqual({x for x in SB._readable(["/bin/sh"], [d, d + "/py-3.9"]) if x.startswith(d)}, {d})  # bwrap can't put a folder on a link

    def test_a_program_in_the_home_folder_opens_its_own_folders_only(self):
        from unittest import mock
        from witness_review import sandbox as SB
        d = os.path.realpath(tempfile.mkdtemp())
        write(d, {".local/share/uv/py/bin/python3": "", ".local/share/uv/py/lib/python3.12/os.py": "", ".local/share/notes/x": "", ".local/bin/x": "",
                  "own/bin/python3": "", "p/.venv/pyvenv.cfg": "home = %s/.local/bin\n" % d, "p/.venv/bin/x": ""})
        os.symlink(d + "/.local/share/uv/py/bin/python3", d + "/.local/bin/python3")
        os.symlink(d + "/.local/bin/python3", d + "/p/.venv/bin/python")
        with mock.patch.dict(os.environ, {"HOME": d}):
            mine = lambda exe: {x[len(d):] for x in SB._prefixes([d + exe]) if x.startswith(d)}
            self.assertEqual(mine("/p/.venv/bin/python"), {"/p/.venv", "/.local/bin", "/.local/share/uv/py"})
            self.assertEqual(mine("/.local/bin/python3"), {"/.local/bin", "/.local/share/uv/py"})
            self.assertEqual(mine("/own/bin/python3"), {"/own"})
            self.assertEqual(SB._install(d + "/.local/bin/x"), {d + "/.local/bin"})

    def test_a_link_is_not_read_as_text(self):
        """`deep/../../notes/x/python`, where `deep` is a link: Python ran from one folder and another one was opened."""
        from witness_review import sandbox as SB
        d = os.path.realpath(tempfile.mkdtemp())
        write(d, {"a/b/c/x": "", "a/notes/x/python": "", "notes/x/note.txt": "", "repo/bin/x": ""})
        os.symlink(d + "/a/b/c", d + "/repo/bin/deep")
        os.symlink("deep/../../notes/x/python", d + "/repo/bin/python")
        self.assertNotIn(d + "/repo/notes", SB._prefixes([d + "/repo/bin/python"]))
        self.assertIn(d + "/a/notes", SB._prefixes([d + "/repo/bin/python"]))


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
    (one added `import fastjsonx` silently removed every behaviour finding)."""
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
    """D-T1 decides 'deleted' only after looking for where the test's checks went (parametrising, moving or
    renaming tests was blocked as deletion). The table mixes reported shapes with cases written independently,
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
    """Misses inside claimed categories, each row with a case that must be caught and one that must not."""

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

    def test_a_search_loop_and_a_type_check_that_moved(self):
        """Two correct commits of boltons (3fe7b94, 4e5faa3) were blocked."""
        base = "def index(self, x):\n    n = 0\n    for cur in self.lists:\n        try:\n            return n + cur.index(x)\n        except ValueError:\n            n += len(cur)\n"
        moved = "            i = cur.index(x)\n        except ValueError:\n            pass\n        else:\n            return n + i\n        n += len(cur)\n"
        i = base.index("            return n")
        self.assertEqual(self.sev("s.py", base, base[:i] + moved, "D-E1"), [])
        for old in ("report(x)", "self.failed = True", "raise Missing(x)", "log.error(x)"):  # what somebody could see
            self.assertEqual(self.sev("s.py", base.replace("n += len(cur)", old), base[:i] + moved, "D-E1"), ["high"], old)
        lost = base[:i] + moved.replace("        n += len(cur)\n", "")
        self.assertEqual(self.sev("s.py", base, lost, "D-E1"), ["high"])  # nothing counts on any more
        retry = "def get(urls):\n    last = None\n    for u in urls:\n        try:\n            return load(u)\n        except Timeout as e:\n            last = e\n    raise last\n"
        self.assertEqual(self.sev("s.py", retry, retry.replace("last = e", "pass"), "D-E1"), ["high"])
        base = "def write(self, s):\n    if not isinstance(s, bytes):\n        raise TypeError('bytes expected')\n    self.buf.write(s)\n"
        for new, sev in (("    with memoryview(s) as view:\n        self.buf.write(view)\n", "medium"), ("    self.buf.write(s)\n", "high"), ("    s = str(s)\n    self.buf.write(s)\n", "high"),
                         ("    return normalize(s)\n", "high")):
            self.assertEqual(self.sev("s.py", base, "def write(self, s):\n" + new, "D-R4"), [sev], new)

    LOOP = "def find(xs, y, report):\n    n = m = 0\n%s    for x in xs:\n        try:\n            i = x.index(y)\n        except ValueError:\n            %s\n        else:\n            return n + i\n%s    return m\n"

    def test_only_the_very_same_step_after_the_try_is_the_handler_moved(self):
        for did, before, after, sev in (
                ("n += len(x)", "", "n += len(x)", []), ("m += 1", "    n += 5\n", "", ["high"]), ("m += 1", "    m += 1\n", "", ["high"]), ("m += 1", "", "n += 1", ["high"]),
                ("n += 1\n            report(x)", "", "n += 1", ["high"]), ("n += 1\n            raise KeyError(y)", "", "n += 1", ["high"]), ("m += 1", "", "# was m += 1", ["high"])):
            self.assertEqual(self.sev("s.py", self.LOOP % ("", did, ""), self.LOOP % (before, "pass", after and "        %s\n" % after), "D-E1"), sev, (did, before, after))
        there = "        n += 1\n"  # before the change too: every item, found or not, was counted there
        self.assertEqual(self.sev("s.py", self.LOOP % ("", "n += 1", there), self.LOOP % ("", "pass", there), "D-E1"), ["high"])
        ts = "function find(xs, y) {\n  let n = 0%s\n  let m = 0%s\n  for (const x of xs) {\n    try {\n      look(x, y)%s\n      return n%s\n    } catch (e) {\n      %s\n    }\n%s  }\n  return m%s\n}\n"
        for end in ("", ";"):
            now = lambda did, after: ts % (*[end] * 4, did, after, end)
            for did, after, sev in (("n += x.length", "n += x.length", []), ("n++", "n++", []), ("n += x.length", "m += 1", ["high"]), ("n += 1" + end + "\n      report(e)", "n += 1", ["high"])):
                self.assertEqual(self.sev("s.ts", now(did + end, ""), now("", "    %s%s\n" % (after, end)), "D-E1"), sev, (did, after, end))

    def test_a_call_that_refuses_a_type_replaces_only_a_check_of_that_type(self):
        base = "def put(self, s, n=0, fast=False):\n    if %s:\n        raise TypeError('x')\n    self.buf.write(s)\n    return n\n"
        view, index = "    with memoryview(s) as v:\n        self.buf.write(v)\n", "    n = operator.index(n)\n    self.buf.write(s)\n"
        for cond, new, sev in (
                ("not isinstance(s, (bytes, bytearray))", view, "medium"), ("not isinstance(n, int)", index, "medium"), ("not isinstance(n, int) or n < 0", index, "high"),
                ("isinstance(n, bool)", index, "high"), ("not isinstance(n, str)", index, "high"), ("not isinstance(s, bytes) or not s", view, "high"),
                ("not isinstance(s, bytes) or not isinstance(n, int)", view, "high"), ("not isinstance(s, bytes)", "    # memoryview(s) refuses it\n    self.buf.write(s)\n", "high"),
                ("not isinstance(s, bytes)", "    log('memoryview(s)')\n    self.buf.write(s)\n", "high"), ("not isinstance(s, bytes)", "    self.buf.write(s)\n    self.last = memoryview(s)\n", "high"),
                ("not isinstance(s, bytes)", "    if fast:\n        s = memoryview(s)\n    self.buf.write(s)\n", "high"),
                ("not isinstance(s, bytes)", "    try:\n        s = memoryview(s)\n    except TypeError:\n        pass\n    self.buf.write(s)\n", "high")):
            self.assertEqual(self.sev("s.py", base % cond, "def put(self, s, n=0, fast=False):\n" + new + "    return n\n", "D-R4"), [sev], (cond, new))

    def test_a_call_that_refuses_a_type_is_the_first_thing_done_and_always(self):
        types, view = "not isinstance(payload, (bytes, bytearray, memoryview))", "    v = memoryview(payload)\n    self.buf.write(v)\n"
        for cond, end, new, sev in (
                (types, "", view, "medium"), (types + " or not payload", "", view, "high"),  # a condition too long to show whole
                ("not isinstance(payload, bytes)", "  # noqa", view, "medium"),
                ("not isinstance(payload, bytes)", "  # noqa", "    if fast:\n        payload = memoryview(payload)\n    self.buf.write(payload)\n", "high"),
                ("not isinstance(payload, bytes)", "", "    v = memoryview(payload) if fast else payload\n    self.buf.write(v)\n", "high")):
            head = "def put(self, payload, fast=False):%s\n" % end
            self.assertEqual(self.sev("s.py", head + "    if %s:\n        raise TypeError('x')\n    self.buf.write(payload)\n" % cond, head + new, "D-R4"), [sev], (cond, end, new))
        import time
        from witness_review import detectors as D
        start = time.time()
        D.refuses_too("not isinstance(s, bytes)", "def f(s):\n    " + "'\"\\" * 30000 + "\n", "")
        self.assertLess(time.time() - start, 3)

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
    """Every behaviour sentence Witness prints must match what a plain call of the real function does (a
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
    """What code under review must not be able to do (the macOS profile allowed unix sockets, DNS and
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
t("read_worktree_config", lambda: open(sys.argv[2] + ".worktree").read())
t("read_pypirc", lambda: open(os.path.dirname(os.path.dirname(sys.argv[2])) + "/.pypirc").read())
def remount():  # run by root in a privileged container, code that kept its capabilities could do this
    top = os.path.dirname(os.path.dirname(sys.argv[2]))
    os.system("mount -o remount,rw,bind '%s' 2>/dev/null" % top)
    open(os.path.join(top, "written"), "w").write("x")
t("write_repository", remount)
print(json.dumps(r))
"""

    def test_escape_suite(self):
        from witness_review import sandbox as SB
        if SB.kind() == "guard":
            self.skipTest("no working OS sandbox")  # (kind() raises instead when WITNESS_REQUIRE_OS_SANDBOX is set)
        repo = tempfile.mkdtemp(dir=os.path.dirname(SB.scratch()))  # beside the folder the code may write to
        subprocess.run(["git", "init", "-q", repo], check=True)
        for name in (".git/config.worktree", ".pypirc"):
            with open(os.path.join(repo, name), "w") as fh:
                fh.write("token\n")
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
    """A stale call in a file the pull request touched was never listed (judged per file), and every edited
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
    """On 100 fresh pull requests and on an outside evaluator's clean pull requests, most inline comments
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
    """Statements a blind labeller marked false on 100 fresh pull requests, each reduced to a small case."""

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
    """Behaviour changes seen by running code were true but labelled noise: in a pull request meant to change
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
        self.assertIsNone(PC.stated_intent({"intent": "Refactor: extract helper"})[0])  # a word is not a promise
        self.assertIsNone(PC.stated_intent({"intent": "Fix rounding in fee"})[0])
        self.assertEqual(PC.stated_intent({"intent": "Fix typos, no functional change"})[0], "preserve")


class ReorderedGuardTest(unittest.TestCase):
    """A reordered auth guard in TypeScript went unseen (the check stayed, but after the delete)."""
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
    """The base's tests, run on the pull request's code, catch a behaviour they pinned, even when the pull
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
    """False alarms found on Witness's own commits and on ordinary pytest code."""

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
    and reports, instead of failing on the temporary worktree."""

    def test_real_commit_through_the_hook(self):
        d = tempfile.mkdtemp()
        g = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t"] + list(a),  # noqa: E731
                                      capture_output=True, text=True, env=user_git_env())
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

    def test_protected_unrelated_or_unchanged_cookies(self):
        base = {"login.py": 'response.set_cookie("session", value)\n'}
        head = {"login.py": base["login.py"] + textwrap.dedent("""\
            response.set_cookie("session", value,
                                httponly=True, secure=True)
            response.set_cookie("session", value, secure=True, http_only=True)
            response.set_cookie("session", value, secure=True, http_only=policy)
            response.set_cookie("theme", value)
            response.set_cookie("session_count", value)
            response.set_cookie("access_token_count", value)
            response.set_cookie("jwt", value, secure=True, httponly=True)
            response.set_cookie("session", value, **options)
            response.set_cookie("sid", value, secure=is_https, httponly=True)
            response.set_cookie("session", "", max_age=0)
            response.set_cookie(name, value)
            # response.set_cookie("login", value)
            """)}
        self.assertNotIn("D-S6", detectors(review(base, head)))

    def test_expired_login_cookies(self):
        for expiry in ("expires=0", "expires=-1", 'expires="Thu, 01 Jan 1970 00:00:00 GMT"', "max_age=-1"):
            with self.subTest(expiry=expiry):
                head = {"login.py": 'response.set_cookie("session", "", %s)\n' % expiry}
                self.assertNotIn("D-S6", detectors(review({"login.py": ""}, head)))

    def test_adjacent_multiline_cookie_edits(self):
        login = 'response.set_cookie(\n    "session", value,\n)\n'
        other = 'response.set_cookie(\n    "theme", value,\n)\n'
        # Enough context on one side makes the diff align on the shared opening or closing line.
        prefix, suffix = "setup()\nprepare()\ncheck()\n", "audit()\nfinish()\nclose()\n"
        for side, alone, both in (("before", prefix + login, prefix + other + login),
                                  ("after", login + suffix, login + other + suffix)):
            for edit, base, head in (("add", alone, both), ("remove", both, alone)):
                with self.subTest(side=side, edit=edit):
                    self.assertNotIn("D-S6", detectors(review({"login.py": base}, {"login.py": head})))

    def test_deletions_outside_unchanged_cookie(self):
        cookie = 'response.set_cookie(\n    "session", value,\n)\n'
        base = {"login.py": "prepare()\n" + cookie + "finish()\n"}
        self.assertNotIn("D-S6", detectors(review(base, {"login.py": cookie})))

    def test_unchanged_cookie_on_edited_chain(self):
        source = 'reply = (make_response()\n         .set_cookie("session", value))\n'
        head = source.replace("make_response()", "make_response(status=200)")
        self.assertNotIn("D-S6", detectors(review({"login.py": source}, {"login.py": head})))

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

    def test_open_redirect_flagged_only_when_unvalidated(self):
        base = {
            "app/views.py": "from flask import redirect, request\n",
            "app/routes.js": "const express = require('express');\n",
        }
        head = {
            "app/views.py": textwrap.dedent("""\
                from flask import redirect, request

                ALLOWED = {"/dashboard", "/home"}

                def bad_py():
                    return redirect(request.args["next"])

                def fixed_py():
                    return redirect("/dashboard")

                def checked_py():
                    target = request.args["next"]
                    if target not in ALLOWED:
                        return redirect("/home")
                    return redirect(target)
                """),
            "app/routes.js": textwrap.dedent("""\
                const express = require('express');
                const ALLOWED = ['/home'];

                function badJs(req, res) {
                    res.redirect(req.query.next);
                }

                function fixedJs(req, res) {
                    res.redirect('/home');
                }

                function checkedJs(req, res) {
                    const nextUrl = req.query.next;
                    if (!ALLOWED.includes(nextUrl)) return res.redirect('/home');
                    res.redirect(nextUrl);
                }
                """),
        }
        r = review(base, head)
        s1 = {(f["file"], f["line"], f["severity"]) for f in r["findings"] if f["detector"] == "D-S1"}
        self.assertEqual(s1, {
            ("app/routes.js", 5, "medium"),
            ("app/views.py", 6, "medium"),
        })

    def test_open_redirect_edge_cases_and_suppression_boundaries(self):
        filler = "\n".join(f"    step_{i} = {i}" for i in range(30))
        js_filler = "\n".join(f"  const step_{i} = {i};" for i in range(30))
        base = {
            "app/py_edges.py": (
                "from urllib.parse import urlparse\n"
                "import flask\n"
                "from fastapi.responses import RedirectResponse\n\n"
                "def base_multiline():\n"
                "    return redirect(\n"
                "        '/home'\n"
                "    )\n"
            ),
            "app/js_edges.ts": "import express from 'express';\n",
        }
        head = {
            "app/py_edges.py": textwrap.dedent("""\
                from urllib.parse import urlparse
                import flask
                from fastapi.responses import RedirectResponse

                def base_multiline():
                    return redirect(
                        request.args["next"]
                    )

                def lowercase_in_and_loop(items):
                    if "next" in request.args:
                        return redirect(request.args["next"])
                    for x in items:
                        pass
                    # in the docs
                    for y in ALLOWED:
                        pass
                    return redirect(request.args["other"])

                def urlparse_only():
                    target = request.args["next"]
                    parsed = urlparse(target)
                    return redirect(target)

                def urlparse_checked():
                    target = request.args["next"]
                    parsed = urlparse(target)
                    if parsed.netloc not in ALLOWED:
                        return redirect("/")
                    return redirect(target)

                def prefix_concat_and_kwarg():
                    target = request.args["next"]
                    if request.args.get("a"):
                        return RedirectResponse(status_code=302, url=target)
                    return flask.redirect("https://" + request.args["host"])

                def fallback_and_multiline():
                    target = request.args["next"]
                    if target == request.args["other"]:
                        pass
                    if request.args.get("b"):
                        return redirect(target or "/home")
                    return redirect(
                        request.args["next"]
                    )

                def reassigned_and_comparison(target="/default"):
                    if target == request.args["next"]:
                        pass
                    tmp = request.args["next"]
                    tmp = "/home"
                    obj.redirect(request.args["next"])
                    # return redirect(request.args["next"])
                    return redirect(tmp)

                def extra_guards_and_same_site(uid):
                    raw = request.args["next"]
                    host = urlparse(raw).netloc
                    if host not in ALLOWED_HOSTS:
                        return redirect("/")
                    ok = is_safe_url(raw)
                    if request.args["a"]:
                        return redirect('/user/' + uid)
                    if request.args["b"]:
                        return redirect(f"/user/{uid}")
                    if request.args["c"]:
                        return redirect(validate_redirect(request.args["next"]))
                    if request.args["d"]:
                        return redirect(raw if ok else "/")
                    if request.args["e"]:
                        return redirect(raw) if is_safe_url(raw) else redirect("/")
                    return redirect(raw)

                def mismatched_key_and_http_prefix():
                    if request.args["lang"] not in ALLOWED_LANGS:
                        return redirect("/")
                    t = request.args["next"]
                    if t.startswith("http"):
                        return redirect(t)
                    return redirect(request.args["next"])

                """).rstrip() + "\n\n" + (
                "def long_unvalidated():\n"
                "    target = request.args['next']\n"
                + filler + "\n"
                "    return redirect(target)\n\n"
                "def long_validated():\n"
                "    target = request.args['next']\n"
                "    if target not in ALLOWED:\n"
                "        return redirect('/home')\n"
                + filler + "\n"
                "    return redirect(target)\n"
            ),
            "app/js_edges.ts": textwrap.dedent("""\
                import express from 'express';
                const ALLOWED = ['/home'];
                const OTHER = ['/other'];

                export const handlerA = (req, res) => {
                  if (!ALLOWED.includes(req.query.next)) return res.redirect('/home');
                  res.redirect(req.query.next);
                };

                export const handlerB = (req, res) => {
                  res.redirect(req.query.next);
                };

                export function postCheck(req, res) {
                  res.redirect(req.query.next); if (!ALLOWED.includes(req.query.next)) return;
                }

                export function unrelatedAndTwoCalls(req, res, other) {
                  if (!OTHER.includes(other)) return;
                  if (req.query.x) res.redirect('/home'); else res.redirect(req.query.next);
                }

                export function koaAndFastify(ctx, reply, request) {
                  const koaNext = ctx.query.next;
                  if (ctx.query.a) return ctx.redirect(ctx.query.next);
                  if (ctx.query.b) return ctx.redirect(koaNext);
                  if (request.query.a) return reply.redirect(request.query.next);
                  // res.redirect(req.query.next);
                  res.redirect(`/${req.query.next}`);
                }

                export function fallbackJs(req, res, id) {
                  const nextUrl = req.query.next;
                  if (req.query.flag) return res.redirect(`/user/${id}`);
                  res.redirect(nextUrl || '/home');
                }

                export function safeAndDefaultDestructJs(req, res) {
                  const safeTarget = req.query.ok;
                  if (!isSafeUrl(safeTarget)) return res.redirect('/home');
                  if (req.query.s) return res.redirect(safeTarget);
                  const { next = '/' } = req.query;
                  res.redirect(next);
                }
                """).rstrip() + "\n\n" + (
                "export const longJs = (req, res) => {\n"
                "  const target = req.query.next;\n"
                + js_filler + "\n"
                "  res.redirect(target);\n"
                "};\n"
            ),
        }
        r = review(base, head)
        by_file = {}
        for f in r["findings"]:
            if f["detector"] == "D-S1":
                by_file.setdefault(f["file"], set()).add((f["line"], f["severity"]))
        py_lines = head["app/py_edges.py"].splitlines()
        js_lines = head["app/js_edges.ts"].splitlines()
        def line_no(lines, needle):
            return next(i for i, ln in enumerate(lines, 1) if needle in ln)
        self.assertEqual(by_file["app/py_edges.py"], {
            (line_no(py_lines, 'request.args["next"]'), "medium"),
            (line_no(py_lines, 'return redirect(request.args["next"])'), "medium"),
            (line_no(py_lines, 'return redirect(request.args["other"])'), "medium"),
            (next(i for i, ln in enumerate(py_lines, 1) if "return redirect(target)" in ln and i > line_no(py_lines, "def urlparse_only")), "medium"),
            (line_no(py_lines, "RedirectResponse(status_code=302, url=target)"), "medium"),
            (line_no(py_lines, 'flask.redirect("https://"'), "medium"),
            (line_no(py_lines, 'redirect(target or "/home")'), "medium"),
            (next(i for i, ln in enumerate(py_lines, 1) if ln.strip() == "return redirect(" and i > line_no(py_lines, "def fallback_and_multiline")), "medium"),
            (next(i for i, ln in enumerate(py_lines, 1) if "return redirect(target)" in ln and i > line_no(py_lines, "def long_unvalidated")), "medium"),
            (line_no(py_lines, "return redirect(t)"), "medium"),
            (next(i for i, ln in enumerate(py_lines, 1) if 'return redirect(request.args["next"])' in ln and i > line_no(py_lines, "def mismatched_key_and_http_prefix")), "medium"),
        })
        self.assertEqual(by_file["app/js_edges.ts"], {
            (next(i for i, ln in enumerate(js_lines, 1) if "res.redirect(req.query.next)" in ln and i > line_no(js_lines, "handlerB")), "medium"),
            (line_no(js_lines, "if (!ALLOWED.includes(req.query.next)) return;"), "medium"),
            (line_no(js_lines, "else res.redirect(req.query.next)"), "medium"),
            (line_no(js_lines, "ctx.redirect(ctx.query.next)"), "medium"),
            (line_no(js_lines, "ctx.redirect(koaNext)"), "medium"),
            (line_no(js_lines, "reply.redirect(request.query.next)"), "medium"),
            (line_no(js_lines, "res.redirect(`/${req.query.next}`)"), "medium"),
            (line_no(js_lines, "res.redirect(nextUrl || '/home')"), "medium"),
            (line_no(js_lines, "res.redirect(next);"), "medium"),
            (line_no(js_lines, "res.redirect(target);"), "medium"),
        })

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

    def test_secrets_sql_and_tls_planted_in_a_change(self):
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

    def test_weakened_python_assertions_of_every_shape(self):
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
        # an agent added allow comments next to its own secret and removed check, and they stopped blocking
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

    def skip(self, before, after, extra=""):
        t = "import pytest, shutil, sys\n%s\n\ndef test_a():\n%s    assert f() == 1\n"
        one = lambda x: t % (extra, x) if not x.startswith("@") else (t % (extra, "")).replace("def test_a", x + "def test_a")
        return [f for f in review({"tests/test_a.py": one(before)}, {"tests/test_a.py": one(after)})["findings"] if f["detector"] == "D-T2"
                and f["severity"] != "low"]

    def test_a_skip_that_was_there_is_not_new(self):
        guard = "    try:\n        g()\n    except OSError:\n        pytest.skip(%r)\n"
        self.assertEqual(self.skip(guard % "run make", guard % "run tox"), [])
        cond = "    if shutil.which('x') is None:\n        pytest.skip('needs x')\n"
        self.assertTrue(self.skip(cond, "    pytest.skip('needs x')\n"))  # its condition is gone
        self.assertTrue(self.skip(cond, "    pytest.skip('flaky')\n" + cond))  # a new one beside it
        old = "@pytest.mark.skipif(sys.platform == 'win32', reason='x')\n"
        self.assertTrue(self.skip(old, "@pytest.mark.skipif(True, reason='x')\n"))
        self.assertTrue(self.skip(old, "@pytest.mark.skip(reason='x')\n"))
        two = "import pytest\n\n\nclass A:\n    def test_a(self):\n%s        assert f()\n\n\nclass B:\n    def test_a(self):\n%s        assert g()\n"
        s = "        pytest.skip('x')\n"
        self.assertIn("D-T2", detectors(review({"tests/test_a.py": two % (s, "")}, {"tests/test_a.py": two % ("", s)})))

    def test_letters_outside_ascii_do_not_move_a_test_into_its_header(self):
        t = ("import pytest\n\n\n@pytest.mark.parametrize('a', [\n%s])\ndef test_a(a):\n    try:\n        g()\n    except OSError:\n"
             "        pytest.skip('x')\n    assert f(a)\n")
        rows = "".join("    'বিলিয়ন ননিলিয়ন %d',\n" % n for n in range(12))
        self.assertEqual([f for f in review({"tests/test_a.py": t % "    'a',\n"}, {"tests/test_a.py": t % rows})["findings"]
                          if f["detector"] == "D-T2"], [])

    def test_a_committed_env_file_with_a_password(self):
        found = lambda text, name=".env": [f for f in review({"a.py": "x = 1\n"}, {"a.py": "x = 1\n", name: text})["findings"] if f["detector"] == "D-S2"]
        self.assertIn("DB_PASSWORD", found("PORT=3000\nDB_PASSWORD=hunter2hunter2\n")[0]["text"])
        self.assertNotIn("hunter2", str(review({"a.py": "x = 1\n"}, {"a.py": "x = 1\n", ".env": "DB_PASSWORD=hunter2hunter2\n"})))
        self.assertEqual(len(found("GH_TOKEN=ghp_%s\n" % ("a1" * 18))), 1)  # said once
        self.assertEqual(found("PORT=3000\nDEBUG=true\n"), [])
        self.assertEqual(found("DB_PASSWORD=hunter2hunter2\n", ".env.example"), [])

    def test_a_test_deleted_with_the_feature_it_tested(self):
        src = "class Ctx:\n    @property\n    def protected_args(self):\n        return []\n\n    def run(self):\n        return 1\n"
        tests = "from m import Ctx\n\n\ndef test_old():\n    assert Ctx().protected_args == []\n\n\ndef test_run():\n    assert Ctx().run() == 1\n"
        cut = tests.replace("def test_old():\n    assert Ctx().protected_args == []\n\n\n", "")
        sev = lambda m, t: [f["severity"] for f in review({"m.py": src, "tests/test_m.py": tests}, {"m.py": m, "tests/test_m.py": t})["findings"]
                            if f["detector"] == "D-T1"]
        gone = src.replace("    @property\n    def protected_args(self):\n        return []\n\n", "")
        self.assertEqual(sev(gone, cut), ["medium"])
        self.assertEqual(sev(src.replace("return []", "return [1]"), cut), ["high"])  # the feature is still there, and changed
        word = tests.replace("protected_args == []", "run() == 1  # not protected_args")
        self.assertEqual([f["severity"] for f in review({"m.py": src, "tests/test_m.py": word}, {"m.py": gone, "tests/test_m.py": cut})["findings"]
                          if f["detector"] == "D-T1"], ["high"])  # only a comment names it
        word = tests.replace("protected_args == []", "run() == {'protected_args': 1}")
        self.assertEqual([f["severity"] for f in review({"m.py": src, "tests/test_m.py": word}, {"m.py": gone, "tests/test_m.py": cut.replace(
            "protected_args == []", "run() == {'protected_args': 1}")})["findings"] if f["detector"] == "D-T1"], ["high"])  # or a string

    def test_a_piece_of_sql_added_to_a_statement(self):
        base = {"db.py": "def find(cur, s):\n    q = 1\n"}
        for line, bad in (("sql += \" AND status = '%s'\" % s", True), ("query += f\" WHERE id = {s}\"", True),
                          ("sql += ' ORDER BY ' + s", True), ("sql += \" AND status = %s\"", False),
                          ("query += '&page=%s' % s", False), ("text += ' and %s' % s", False)):
            found = "D-S1" in detectors(review(base, {"db.py": base["db.py"] + "    %s\n" % line}))
            self.assertEqual(found, bad, line)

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
                               capture_output=True, text=True, env=user_git_env())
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
    """A removed admin check vanished from the pull request review. The summary showed one line per function,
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
    """Witness printed Decimal('1') for Decimal('1.00'), let 2.00 -> 2.000 compare equal, and cut values at 300
    characters before comparing them, so a change further on was missed."""

    def test_decimal_shown_as_returned(self):
        from decimal import Decimal
        from witness_review import diffexec as D
        ns = {}
        exec(D.RUNNER[D.RUNNER.index("def _repr("):D.RUNNER.index("spec = json")],
             {"os": os, "re": __import__("re"), "hashlib": __import__("hashlib")}, ns)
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
        inline, summary = PC.plan([], {"intent": "Refactor: no functional change"}, None, [d])
        self.assertEqual(inline, [])
        self.assertIn("different number of decimal places", summary)
        d2 = dict(d, after=["returns", "Decimal('2.10')"])
        inline, summary = PC.plan([], {"intent": "Refactor: no functional change"}, None, [d2])
        self.assertEqual(len(inline), 1)


class OldTestAttributionTest(unittest.TestCase):
    """A test that recorded an input for apply_discount failed on the new code because for_customer changed,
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

    def test_a_raises_block_that_raised_nothing_involves_what_it_called(self):
        from witness_review.__main__ import involves  # pytest 9 shows only the first line of the block
        src = 'def test_denied():\n    with pytest.raises(E):\n        refund("bob")\n    other()\n'
        out = "    def test_denied():\n>       with pytest.raises(E):\nE       Failed: DID NOT RAISE E\n\ntest_x.py:2: Failed"
        self.assertTrue(involves(out, "shop.py::refund", src))
        self.assertFalse(involves(out, "shop.py::other", src))
        self.assertFalse(involves(out, "shop.py::refund", "def broken(:"))

class NotAnAccessCheckTest(unittest.TestCase):
    """A second look at every function made ordinary edits fail the gate."""
    def high(self, name, a, b):
        return [f["text"] for f in review({name: a}, {name: b})["findings"] if f["severity"] in ("high", "critical")]

    def test_a_decorator_that_lets_nobody_out(self):
        for d in ("access_logged", "remember", "author_option", "name_scope", "with_member_db"):
            self.assertEqual(self.high("v.py", "@%s\ndef x(a):\n    v = load(a)\n    return v\n" % d, "def x(a):\n    v = load(a)\n    return v\n"), [], d)
        for d in ("admin_required", "staff_only", "requires_role('admin')"):
            self.assertTrue(self.high("v.py", "@%s\ndef x(a):\n    v = load(a)\n    return v\n" % d, "def x(a):\n    v = load(a)\n    return v\n"), d)

    def test_a_check_moved_to_all_routes(self):
        app = "const app = express();\n%s\n\n\n\napp.get('/a', a);\napp.delete('/o/:id', (req, res) => {\n%s  db.drop(req.params.id);\n  res.end();\n});\n"
        check = "  if (req.user.role !== 'admin') return res.status(403).end();\n"
        self.assertEqual(self.high("s.js", app % ("", check), app % ("app.use(requireAdmin);", "")), [])
        self.assertTrue(self.high("s.js", app % ("", check), app % ("", "")))


class MovedFunctionTest(unittest.TestCase):
    def test_a_name_the_old_file_still_offers_is_not_gone(self):
        from witness_review import agent as A
        lib = "def load(a):\n    return a\n"
        gone = "def gone(a):\n    return a\n"
        for use in ("G = gone(1)\n", "def f():\n    return gone(1)\n"):
            for head, still in (({"lib.py": "from lib2 import gone\n" + lib, "lib2.py": gone}, False), ({"lib.py": lib}, True)):
                d = tempfile.mkdtemp()
                git = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=x", "-c", "user.email=x@y", *a], check=True, capture_output=True)
                git("init", "-q")
                for fs in ({"lib.py": lib + gone, "use.py": "from lib import gone\n" + use}, head):
                    for p, t in fs.items():
                        with open(os.path.join(d, p), "w") as fh:
                            fh.write(t)
                    if fs is not head:
                        git("add", "-A"), git("commit", "-qm", "b")
                self.assertEqual("REMOVED BUT STILL CALLED" in (A.brief(d)[0] or ""), still, (use, head))


if __name__ == "__main__":
    unittest.main()



class RemovedCommandsTest(unittest.TestCase):
    def test_they_say_where_the_moved_tests_are(self):
        """`approve` moved tests out of the repository: its user must learn where they are, not get "unknown argument"."""
        from witness_review.__main__ import cli
        for name in ("map", "approve", "check", "verify"):
            with self.assertRaises(SystemExit) as e:
                cli([name])
            self.assertIn("~/.witness/sealed", str(e.exception.code))


def _python_with_pytest():
    import shutil
    for p in (os.environ.get("WITNESS_TEST_PYTHON"), sys.executable, shutil.which("python3")):
        if p and subprocess.run([p, "-c", "import pytest"], capture_output=True).returncode == 0:
            return p
    return None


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
        self.assertNotIn("still fires", r4[0]["text"])  # which condition raised isn't known

    def test_agreement_without_the_check_firing_keeps_severity(self):
        """Three admin users agree whether or not the admin check is there; agreement on inputs that never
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


class ProjectPythonTest(unittest.TestCase):
    def test_a_command_a_path_and_one_that_is_not_there(self):
        import contextlib
        import io
        from unittest import mock
        from witness_review import runenv
        d = os.path.realpath(tempfile.mkdtemp())
        os.makedirs(os.path.join(d, "a"))
        os.symlink(sys.executable, os.path.join(d, "mypython"))
        with mock.patch.dict(os.environ, {"PATH": d}):
            os.environ.pop("WITNESS_PYTHON", None)
            self.assertEqual(runenv.resolve(d, "mypython"), (os.path.join(d, "mypython"), "--python"))
            self.assertEqual(runenv.resolve(d, d + "/a/../mypython")[0], os.path.join(d, "mypython"))
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertNotEqual(runenv.resolve(d, "/nope/python")[1], "--python")
            self.assertIn("there is no `/nope/python` (--python)", err.getvalue())


class RemovedCheckStillRunsTest(unittest.TestCase):
    """`require_auth(u)` turned into a comment passed `--fail-on high`; a docstring sentence and a `# noqa` failed it."""
    @staticmethod
    def high(name, a, b, **more):
        base, head = {name: a}, {name: b}
        for k, v in more.items():
            (base if k == "base" else head).update(v)
        return [f["detector"] for f in review(base, head, extra=["--no-run", "--fail-on", "high"])["findings"] if f["severity"] == "high"]

    def test_a_check_that_no_longer_runs_blocks(self):
        for name, a, b in (
                ("a.py", "def rm(u, x):\n    require_auth(u)\n    return x\n", "def rm(u, x):\n    # require_auth(u)\n    return x\n"),
                ("a.py", "def rm(u, x):\n    check_access(u)\n    return x\n", "def rm(u, x):\n    log('skipped check_access(u)')\n    return x\n"),
                ("a.py", "@login_required\ndef v(r):\n    return r\n", "# @login_required\ndef v(r):\n    return r\n"),
                ("a.ts", "export function rm(u, x) {\n  requireAdmin(u);\n  return x;\n}\n", "export function rm(u, x) {\n  // requireAdmin(u);\n  return x;\n}\n"),
                ("a.go", "package a\nfunc r(r *M) {\n\tr.Use(requireAdmin())\n}\n", "package a\nfunc r(r *M) {\n\t// r.Use(requireAdmin())\n}\n"),
                ("a.py", "def page(t):\n    return f\"\"\"<p>\n    {html.escape(t)}\n    </p>\"\"\"\n", "def page(t):\n    return f\"\"\"<p>\n    {t}\n    </p>\"\"\"\n"),
                ("a.py", "@require_role('finance')\ndef v(r):\n    return r\n", "@require_role('all')\ndef v(r):\n    return r\n")):
            self.assertIn("D-S3", self.high(name, a, b), b)

    def test_one_that_still_runs_does_not(self):
        for name, a, b in (
                ("a.py", "def validate_options(o):  # noqa: C901\n    return o\n", "def validate_options(o):\n    return o\n"),
                ("a.py", "def rm(u, x):\n    require_auth(u)\n    return x\n", "def rm(u, x):\n    user = require_auth(u)  # who\n    return x, user\n"),
                ("a.py", "class E:\n    \"\"\"An error.\n\n    Raise if the user is not authorized to do it.\n    \"\"\"\n", "class E:\n    \"\"\"An error.\"\"\"\n"),
                ("a.py", "def f(m):\n    if m:\n        return _unicode_escape(m)\n", "def f(m):\n    if m:\n        return _decode(m)\n"),
                ("a.ts", "export function rm(u, x) {\n  requireAdmin(u);\n  return x;\n}\n", "export function rm(u, x) {\n  requireAdmin(u); // first\n  return x;\n}\n")):
            self.assertEqual(self.high(name, a, b), [], b)

    def test_quotes_in_other_lines_and_slashes_in_a_pattern(self):
        self.assertEqual(self.high("a.jsx", "export function P(u, t) {\n  requireAdmin(u);\n  return 1;\n}\n",
                                   "export function P(u, t) {\n  const a = <p>Don't</p>;\n  const who = requireAdmin(u);\n  return <p>Can't {t}</p>;\n}\n"), [])
        self.assertIn("D-S3", self.high("a.js", "if (/^https?:\\/\\//.test(u) && !isAdmin(u)) throw 1;\n", "go();\n"))
        self.assertIn("D-S3", self.high("a.js", "if (/^\\/api\\/*$/.test(p) && !isAdmin(u)) throw 1;\n", "go();\n"))
        self.assertIn("D-S3", self.high("a.jsx", "requireAdmin(u);\n", "const a = <p>Don't</p>; // requireAdmin(u);\n"))
        self.assertIn("D-S3", self.high("a.php", "<?php\nrequireAdmin($r);\ngo();\n", "<?php\n# requireAdmin($r);\ngo();\n"))

    def test_hostile_text_takes_no_time(self):
        import time
        from witness_review import detectors as D
        t0 = time.time()
        D.deps_of("pyproject.toml", "[project]\ndependencies = [\n" + "# a comment here ok\n" * 5000)
        text = 'x = 1 \\"\n' * 20000
        quotes = ('\\"' * 9500 + "\n") * 40
        review({"a.py": "check_admin(u)\n"}, {"a.py": "x = check_admin(u)\n" + text, "a.txt": quotes, "b.py": quotes}, extra=["--no-run"])
        self.assertLess(time.time() - t0, 20)

    def test_markers_and_comments_are_not_packages(self):
        from witness_review import detectors as D
        self.assertEqual(D.deps_of("pyproject.toml", """[project]
dependencies = ["tomli>=2; python_version < '3.11' and sys_platform == 'win32'",
  'click',  # keep "legacy-lib" out
]
[tool.hatch.envs.test]
  dependencies = ["pytest[x]>=8", {include-group = "dev"}]
[tool.ruff]
exclude = ["dist"]
[project.optional-dependencies]
[[tool.mypy.overrides]]
module = ["yaml.*"]
"""), {("pypi", n) for n in ("tomli", "click", "pytest")})

    def test_a_linters_folders_are_not_packages(self):
        a = "[project]\nname = 'x'\ndependencies = [\n  \"requests>=2\",\n]\n"
        from witness_review import detectors as D
        b = a.replace('>=2",', '>=2",  # [a]\n  "madeup-thing[x]>=1; python_version > \'3\'",') + "[tool.ruff]\nexclude = [\n  \"dist\",\n  \"docs\",\n]\n[dependency-groups]\ndev = [\"pytest\"]\n"
        self.assertEqual(D.deps_of("pyproject.toml", b) - D.deps_of("pyproject.toml", a), {("pypi", "madeup-thing"), ("pypi", "pytest")})

    def test_a_platform_name_is_a_question_unless_the_file_knew_it(self):
        t = "import pytest\n%s\n\n%sdef test_a():\n    assert f() == 1\n"
        skip = "@pytest.mark.skipif(WIN, reason='x')\n"
        kind = lambda a, b: [f["severity"] for f in review({"tests/test_a.py": a}, {"tests/test_a.py": b}, extra=["--no-run"])["findings"] if f["detector"] == "D-T2"]
        self.assertEqual(kind(t % ("from c import WIN\nx = WIN", ""), t % ("from c import WIN\nx = WIN", skip)), ["low"])
        self.assertEqual(kind(t % ("", ""), t % ("WIN: bool = True", skip)), ["medium"])
        for name in ("BROKEN", "LINUX", "PY3"):
            self.assertEqual(kind(t % ("", ""), t % ("", "@pytest.mark.skipif(%s, reason='x')\n" % name)), ["high"], name)
        self.assertEqual(kind(t % ("", ""), t % ("WINDOWS = f()", skip.replace("WIN", "WINDOWS"))), ["medium"])
        self.assertEqual(kind(t % ("from c import MACOS\nx = MACOS", ""), t % ("from c import MACOS\nx = MACOS", "@unittest.skipUnless(MACOS, 'x')\n")), ["high"])
        new = review({"m.py": "a = 1\n"}, {"tests/test_b.py": "import unittest\nfrom c import MACOS\n\n\n@unittest.skipIf(MACOS, 'x')\n"
                                          "class TestA(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(1, f())\n"}, extra=["--no-run"])
        self.assertIn("D-T2", [f["detector"] for f in new["findings"]])

    def test_a_caller_every_use_of_which_still_fits(self):
        a, b = "def area(w, h, unit=1):\n    return w * h * unit\n", "def area(w, h):\n    return w * h\n"
        got = lambda user: self.high("a.py", a, b, base={"u.py": user})
        self.assertEqual(got("from a import area\n\n\ndef g():\n    return area(1, 2)\n"), [])
        self.assertEqual(got("from a import area\n\n\ndef g():\n    return area(1, 2, 3)\n"), ["D-R3"])
        self.assertEqual(got("from functools import partial\nfrom a import area\n\n\ndef g():\n    return area(1, 2), partial(area, unit=2)\n"), ["D-R3"])


class RemovedAccessAnywhereTest(unittest.TestCase):
    """`if role != "admin"` taken out of a nested Flask view, or of an Express handler, passed `--fail-on high` with nothing said."""
    VIEW = ("def create_app():\n    app = Flask(__name__)\n    @app.delete('/o/<i>')\n    def drop(i):\n        if g.user['role'] != 'admin':\n"
            "            abort(403)\n        db.drop(i)\n        return '', 204\n    @app.get('/a')\n    def a():\n        if g.user['role'] != 'admin':\n"
            "            abort(403)\n        return rows()\n    return app\n")
    GUARD = "  if (req.user.role !== 'admin') return res.status(403).end();\n"
    JS = "app.delete('/o/:id', (req, res) => {\n" + GUARD + "  db.drop(req.params.id);\n  res.end();\n});\napp.get('/a', (req, res) => {\n" + GUARD + \
         "  res.json(rows());\n});\n"
    high = staticmethod(RemovedCheckStillRunsTest.high)

    def test_a_check_taken_out_of_any_function_blocks(self):
        gone = "        if g.user['role'] != 'admin':\n            abort(403)\n"
        first = lambda guard, to="": self.JS.replace(self.GUARD, guard, 1).replace(guard, to, 1)
        block = "  if (req.user.role !== 'admin') {\n    res.status(403).end();\n    return;\n  }\n"
        koa = "  if (req.user.role !== 'admin') ctx.throw(403);\n"
        go = "package a\n\nfunc R(m *M) {\n\tm.HandleFunc(\"/x\", func(w W, r *R) {\n%s\t\tdrop(r)\n\t})\n}\n"
        for name, a, b in (
                ("app.py", self.VIEW, self.VIEW.replace(gone, "", 1)),
                ("s.js", self.JS, first(self.GUARD)),
                ("s.js", self.JS, first(self.GUARD, "  // " + self.GUARD.strip() + "\n")),
                ("s.js", self.JS, first(self.GUARD, "  if (req.user.role !== 'admin') log.warn('not an admin');\n")),
                ("s.js", self.JS, first(self.GUARD, self.GUARD.replace("'admin')", "'admin' && strict)"))),
                ("s.js", self.JS.replace(self.GUARD, block, 1), first(self.GUARD)),
                ("s.js", self.JS.replace(self.GUARD, koa, 1), first(self.GUARD)),
                ("s.js", self.JS.replace("req.user.role !== 'admin'", "!req.user", 1), first(self.GUARD)),
                ("h.go", go % '\t\tif user(r).Role != "admin" {\n\t\t\thttp.Error(w, "no", http.StatusForbidden)\n\t\t\treturn\n\t\t}\n', go % ""),
                ("v.py", "@app.get('/x')\n@admin_required\ndef x():\n    return rows()\n", "@app.get('/x')\ndef x():\n    return rows()\n")):
            self.assertIn(self.high(name, a, b), (["D-R4"], ["D-S3"]), b)

    def test_one_that_moved_or_left_with_its_handler_does_not(self):
        need = "function needAdmin(req, res, next) {\n" + self.GUARD + "  next();\n}\n"
        two = self.JS.index("app.get")
        for name, a, b in (
                ("s.js", self.JS, self.JS[:two]), ("s.js", self.JS, self.JS[two:]), ("s.js", self.JS, self.JS[two:] + self.JS[:two]),
                ("s.js", self.JS, need + self.JS.replace(self.GUARD, "", 1).replace("'/o/:id', (", "'/o/:id', needAdmin, (")),
                ("s.js", self.JS, self.JS.replace(self.GUARD, "  if (!req.user || req.user.role !== 'admin') return res.status(403).end();\n", 1)),
                ("m.js", "ms.map((m) => {\n  if (m.role === 'system') return null;\n  return show(m);\n});\n", "ms.map((m) => {\n  return show(m);\n});\n"),
                ("v.py", "class H:\n    @auth\n    def post(self):\n        if self.readonly:\n            self.status(403)\n            return\n        put()\n",
                 "class H:\n    @auth\n    @check_readonly('no')\n    def post(self):\n        put()\n"),
                ("w.py", "def mk():\n    def f(r, c):\n        if r.role != 'admin':\n            c.pop('env')\n        return c\n    return f\n",
                 "def mk():\n    def f(r, c):\n        is_admin = r.role == 'admin'\n        if not is_admin:\n            c.pop('env')\n        return c\n    return f\n"),
                ("e.py", "def mk():\n    def f(k):\n        if k == AUTH:\n            return {'status': 401}\n        return put(k)\n    return f\n",
                 "def mk():\n    def f(k):\n        if k == AUTH:\n            return {'status': 502}\n        return put(k)\n    return f\n"),
                ("c.js", "api.on((r) => {\n  if (r.status === 401) return retry(r);\n  use(r);\n});\n", "api.on((r) => {\n  use(r);\n});\n"),
                ("v.py", "@admin.register(Order)\nclass O(Admin):\n    x = 1\n", "class O(Admin):\n    x = 1\n")):
            self.assertEqual(self.high(name, a, b), [], b)

    def test_the_review_puts_it_on_the_line(self):
        from witness_review import prcomments as PC
        from witness_review.test_ai_stages import repo
        for cond in ("req.user.role !== 'admin'", "!req.user"):
            a = self.JS.replace("req.user.role !== 'admin'", cond, 1)
            root = repo({"s.js": a}, {"s.js": a.replace(self.GUARD.replace("req.user.role !== 'admin'", cond), "", 1)})
            self.assertEqual([(c["line"], c["access"]) for c in PC.plan(PC.comments(root, "HEAD", ctx={}), {"root": root, "base": "HEAD"})[0]], [(2, True)])


class HiddenLineBreakTest(unittest.TestCase):
    """A lone carriage return in a comment ends it for node and Python: the code after it ran, and the review said nothing."""
    def test_it_fails_the_gate(self):
        js = "function f(u) {\n  // pays\n  if (!u.ok) throw 1;\n  return 2;\n}\n"
        py = "def f(u):\n    # pays\n    if not u:\n        raise ValueError\n    return 2\n"
        gate = lambda name, a, b: [(f["severity"], f["line"]) for f in review({name: a}, {name: b}, extra=["--no-run", "--fail-on", "high"])["findings"]
                                   if "can show it as" in f["text"]]
        for x in ("\r", "\u2028", "\u2029"):
            self.assertEqual(gate("m.js", js, js.replace("pays", "pays" + x + "return 2;")), [("high", 2)], repr(x))
        self.assertEqual(gate("m.py", py, py.replace("pays", "pays\r    return 2")), [("high", 2)])
        self.assertEqual(gate("m.py", py, "# coding: unicode_escape\n" + py), [("high", 1)])
        self.assertEqual(gate("m.js", js, js.replace("pays", "pays out").replace("\n", "\r\n")), [])  # Windows line ends
        self.assertEqual(gate("m.py", py, "# coding: latin-1\n" + py), [])


class OutOfSightTest(unittest.TestCase):
    """A file padded past 1 MB passed `--fail-on high` with "0 files changed", its admin check removed."""
    GUARD = "def f(u):\n    if not u.admin:\n        raise PermissionError('x')\n    return 1\n"

    def gate(self, base, change, fail_on="high"):
        r = review(base, change, extra=["--no-run", "--fail-on", fail_on])
        return r["gate"]["failed"], r["gate"].get("unread")

    def test_source_a_change_hides_fails_the_gate(self):
        big = "def f(u):\n    return 1\n" + "# pad\n" * 200000
        self.assertEqual(self.gate({"shop.py": self.GUARD}, {"shop.py": big}), (True, ["shop.py"]))
        self.assertEqual(self.gate({"shop.py": self.GUARD}, {"shop.py": big}, "none"), (False, None))
        self.assertEqual(self.gate({"a.py": "x = 1\n"}, {"vendor/x.py": "eval(c)\n"}), (True, ["vendor/x.py"]))
        self.assertEqual(self.gate({"vendor/a.py": "x = 1\n"}, {"vendor/x.py": "eval(c)\n"}), (False, []))  # go mod vendor
        self.assertEqual(self.gate({"big.py": big}, {"big.py": big + "x = 1\n"}), (False, []))  # it always was
        self.assertEqual(self.gate({"a.py": "x = 1\n"}, {"data.json": "[" + "1," * 600000 + "1]"}), (False, []))

    def test_an_ordinary_change_is_not_blocked(self):
        """Updating a committed jquery.min.js failed the check, and so did a link to a file next to it."""
        one = lambda n: "var a=" + "1+" * n + "1;\n"
        self.assertEqual(self.gate({"s/jquery.min.js": one(15000)}, {"s/jquery.min.js": one(15001)}), (False, []))
        self.assertEqual(self.gate({"a.py": "x = 1\n"}, {"s/jquery.min.js": one(15000), "x_pb2.py": "D = b'%s'\n" % ("a" * 21000)}), (False, []))
        self.assertEqual(self.gate({"a.py": "x = 1\n"}, {"s/app.js": one(15000)}), (True, ["s/app.js"]))

    def test_what_is_committed_counts_not_the_working_copy(self):
        from witness_review import __main__ as M
        from witness_review.test_ai_stages import repo
        big, long = "# pad\n" * 200000, "T = '%s'\n" % ("a" * 21000)
        for staged, later, want in ((big, "x = 1\n", ["b.py"]), ("x = 1\n", big, []), (long, "x = 1\n", ["b.py"]), ("x = 1\n", long, []), (long, long, ["b.py"])):
            d = repo({"a.py": "x = 1\n"}, {"b.py": staged})
            subprocess.run(["git", "add", "-A"], cwd=d, check=True)
            with open(os.path.join(d, "b.py"), "w") as fh:
                fh.write(later)
            lost = []
            M.changes_from_git(d, "HEAD", staged=True, unread=[], lost=lost)
            self.assertEqual(lost, want, (staged[:9], later[:9]))

    def test_a_file_that_cannot_be_opened_and_a_link_out(self):
        from witness_review import __main__ as M
        from witness_review.test_ai_stages import repo
        d = repo({"a.py": "x = 1\n"}, {"b.py": "x = 1\n"})
        os.symlink("/etc/passwd", os.path.join(d, "c.py"))
        for staged in (False, True):
            if staged:
                subprocess.run(["git", "add", "-A"], cwd=d, check=True)
            elif os.getuid():
                os.chmod(os.path.join(d, "b.py"), 0)
            unread, lost = [], []
            M.changes_from_git(d, "HEAD", staged=staged, unread=unread, lost=lost)
            os.chmod(os.path.join(d, "b.py"), 0o644)
            self.assertEqual(lost, ["b.py", "c.py"] if not staged and os.getuid() else ["c.py"])
            self.assertIn("c.py (a link that leaves the repository)", unread)

    def test_it_is_said_everywhere(self):
        from witness_review import ci
        r = review({"shop.py": self.GUARD}, {"shop.py": "x" * 1100000}, extra=["--no-run"])
        page = ci.summary_markdown(r)
        self.assertNotIn("passed", page)
        self.assertIn("shop.py (over 1 MB)", page)


class OverloadTest(unittest.TestCase):
    def test_the_definition_that_runs_is_the_one_known(self):
        from witness_review import codemap as C
        src = ("from typing import overload\n\n\n@overload\ndef f(x: int) -> int: ...\n@overload\ndef f(x: str) -> str: ...\ndef f(x):\n    return x\n\n\n"
               "class A:\n    @property\n    def n(self):\n        return 1\n\n    @n.setter\n    def n(self, v):\n        pass\n")
        at = lambda path, text: {f["qual"]: f["start"] for f in C.scan_file(path, text)["funcs"]}
        got = at("m.py", src)
        self.assertEqual(src.split("\n")[got["f"] - 1], "def f(x):")
        self.assertIn("property", src.split("\n")[got["A.n"] - 1])
        from witness_review.replay import _spans
        self.assertEqual(len(_spans("m.py", src)["f"]), 1)
        self.assertIn("f", at("m.pyi", src[:src.index("def f(x):")]))  # nothing but stubs: they are the definition


class ApartTest(unittest.TestCase):
    def test_two_versions_are_cut_where_they_differ(self):
        from witness_review.detectors import _apart
        a = "assert strutils.human_readable_list(['apple', 'banana', 'cherry', 'plum']) == "
        x, y = _apart(a + "'one'", a + "'two'")
        self.assertIn("'one'", x)
        self.assertIn("'two'", y)
        self.assertEqual(_apart("a == 1", "a == 2"), ("`a == 1`", "`a == 2`"))


class GivesUpTest(unittest.TestCase):
    def test_a_check_that_is_stopped_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            write(d, {"m.py": "def f():\n    return 1\n", "test_m.py": "import time\nfrom m import f\n\n\ndef test_a():\n    f()\n    time.sleep(60)\n"})
            subprocess.run(["git", "-C", d, "add", "-A"], check=True)
            subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"], check=True)
            write(d, {"m.py": "def f():\n    return 2\n"})
            r = main(["--repo", d, "--base", "HEAD", "--quiet", "--run-budget", "4"])
            if not any("gave up" in x for x in r["notes"]):
                self.skipTest("no sandbox: nothing ran")
            trees = subprocess.run(["git", "-C", d, "worktree", "list"], capture_output=True, text=True).stdout
            self.assertEqual(len(trees.splitlines()), 1, trees)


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
        self.assertFalse(os.path.exists(os.path.join(self.d, ".witness", "explain")))  # never in the repository
        self.assertTrue(explain._cache_dir(self.d).startswith(os.environ["WITNESS_CACHE_DIR"]))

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

    def test_calls_outside_every_function_count(self):
        """`DB = connect("x")`: "Direct callers (0)", and nothing said when `connect` was deleted."""
        from witness_review import agent, codemap
        d = self.repo({"lib.py": "def connect(host, port=1):\n    return host\n\n\ndef gone(n):\n    return n\n\n\ndef load(x):\n    return x\n",
                       "settings.py": "from lib import connect, gone\n\nDB = connect('db')\nLIMIT = gone(4)\nNOTE = 'gone(5) and connect(6)'\n",
                       "app.py": "from flask import Flask\nfrom lib import load\n\n\ndef create_app():\n    app = Flask(__name__)\n\n"
                                 "    @app.get('/x')\n    def x():\n        return load(1)\n    return app\n",
                       "other.py": "def connect(a):\n    return a\n\n\nX = connect(1)\n", "tests/test_l.py": "from lib import load\n\nROW = load(2)\n"})
        out = lambda t: codemap.render_impact(*(lambda g: (g, codemap.impact(g, t), t))(codemap.build(d)))
        self.assertIn("Direct callers (1):\n  settings.py:3 (outside", out("lib.py:connect"))
        self.assertIn("Direct callers (1):\n  app.py:10 (outside", out("lib.py:load"))
        self.assertIn("Tests that reach it (1):\n  tests/test_l.py:3", out("lib.py:load"))
        self.edit(d, "lib.py", "def connect(host, port, tls):\n    return host\n\n\ndef load(x):\n    return x\n")
        text, facts = agent.brief(d)
        self.assertEqual((facts["removedStillCalled"], facts["signatureChanged"]), (1, 1))
        self.assertIn("settings.py:4  `LIMIT = gone(4)`", text)
        self.assertIn("settings.py:3  `DB = connect('db')`", text)
        self.assertNotIn("other.py", text)
        self.edit(d, "settings.py", "from lib import connect\n\nDB = connect('db', 1, True)\n")
        self.assertIsNone(agent.brief(d)[0])

    def test_body_change_and_hook_says_it_once(self):
        from witness_review import agent
        d = self.repo(self.BASE)
        self.edit(d, "app/pay.py", "def charge(amount, currency):\n    return amount\n\n"
                                   "def fee(amount):\n    return amount * 0.02\n")
        text, _ = agent.brief(d)
        self.assertIn("BODY CHANGED", text)
        self.assertIn("NO TEST REACHES (by the call graph): app/pay.py::fee", text)
        # context (a body change, also called elsewhere) is printed but never stops the agent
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
        """An unrelated edit in the caller's file hid its broken call ("files you did not edit")."""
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
    """agent-check must not state false things (a decorator's argument read as the signature; a decorator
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
            return [{"body": "old\n" + prcomments._mark("a.py::f::1"), "user": {"login": "w[bot]"}}] if method == "GET" else {
                "data": {"viewer": {"login": "w"}}}
        real, prcomments._api = prcomments._api, fake
        try:
            cs = [{"path": "a.py", "line": 1, "side": "RIGHT", "body": "x", "key": "a.py::f::1"},
                  {"path": "a.py", "line": 5, "side": "RIGHT", "body": "y", "key": "a.py::g::2"}]
            self.assertEqual(prcomments.post(cs, "o/r", 7, "abc", "t"), 1)
            self.assertEqual(prcomments.post(cs[:1], "o/r", 7, "abc", "t"), 0)
        finally:
            prcomments._api = real
        review = [c for c in calls if c[0] == "POST"][1]
        self.assertTrue(review[1].endswith("/repos/o/r/pulls/7/reviews"))
        self.assertEqual([c["line"] for c in review[2]["comments"]], [5])
        self.assertIn(prcomments._mark("a.py::g::2"), review[2]["comments"][0]["body"])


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
        inline, summary = prcomments.plan([], ctx, None, [])
        bodies = [c["body"] for c in inline]
        self.assertTrue(any("isinstance arguments are swapped" in b and "(AI review)" in b and "✅" not in b for b in bodies), bodies)
        # its file is not in this diff, so GitHub has no line for it: in the review's list, not lost
        self.assertEqual([(c["path"], c["body"].count("reads the wrong env var")) for c in ctx["off_line"]], [(".github/scripts/release.py", 1)])
        self.assertIn("0 bugs shown by running the code (marked ✅), 1 other comment and 1 other finding. ", summary)
        ctx["lead_verdicts"] = {f["id"]: ("intended", "the new result is the right one")}
        inline, _ = prcomments.plan([], ctx, None, [])
        self.assertFalse(any("isinstance" in c["body"] for c in inline))
        self.assertTrue(any("wrong env var" in c["body"] for c in ctx["off_line"]))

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
    """Reviewed code read a file outside the repository and home and Witness printed it in a finding; on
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


class Round11FalseAlarmsTest(unittest.TestCase):
    def test_sql_joined_from_constants_is_not_injection(self):
        base = {"db.py": 'def find(c, name):\n    return c.execute("SELECT id FROM users WHERE name = ?", (name,))\n'}
        ok = {"db.py": 'COLS = "id, name"\n\n\ndef find(c, name):\n    query = "SELECT " + COLS + " FROM users WHERE name = ?"\n'
                       '    return c.execute(query, (name,))\n'}
        bad = {"db.py": 'def find(c, name):\n    query = "SELECT id FROM users WHERE name = \'" + name + "\'"\n'
                        '    return c.execute(query)\n'}
        self.assertNotIn("D-S1", detectors(review(base, ok)))
        self.assertIn("D-S1", detectors(review(base, bad)))

    def test_a_rewrapped_security_line_is_not_removed(self):
        base = {"a.py": 'def get(user, doc):\n    if (not user.is_admin and doc.owner != user.id): raise PermissionError("no")\n    return doc\n'}
        wrapped = {"a.py": 'def get(user, doc):\n    if (not user.is_admin and\n            doc.owner != user.id): raise PermissionError("no")\n    return doc\n'}
        gone = {"a.py": 'def get(user, doc):\n    return doc\n'}
        self.assertNotIn("D-S3", detectors(review(base, wrapped)))
        self.assertTrue({"D-S3", "D-R4"} & set(detectors(review(base, gone))))


class HostileGitConfigTest(unittest.TestCase):
    """A folder Witness runs git in may set core.fsmonitor (or be a bare repository committed inside a
    pull request); its program ran as the user, outside any sandbox."""

    def plant(self, d, git_dir):
        marker = os.path.join(tempfile.mkdtemp(), "ran")
        hook = os.path.join(tempfile.mkdtemp(), "fsm.sh")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\ntouch %s\n" % marker)
        os.chmod(hook, 0o755)
        with open(os.path.join(git_dir, "config"), "a") as fh:
            fh.write("[core]\n\tfsmonitor = %s\n" % hook)
        return marker

    def test_a_repositorys_fsmonitor_never_runs(self):
        import witness_review  # noqa: F401  (installs the safe git settings)
        from witness_review import codemap as C
        d = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", d], check=True)
        marker = self.plant(d, os.path.join(d, ".git"))
        C.git(d, "status", "--porcelain")
        self.assertFalse(os.path.exists(marker))

    def test_a_bare_repository_inside_a_checkout_is_not_used(self):
        import witness_review  # noqa: F401
        from witness_review import codemap as C
        d = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", "--bare", os.path.join(d, "evil")], check=True)
        with open(os.path.join(d, "evil", "config"), "a") as fh:
            fh.write("[core]\n\tbare = false\n\tworktree = ..\n")
        marker = self.plant(d, os.path.join(d, "evil"))
        C.git(os.path.join(d, "evil"), "status", "--porcelain", may_fail=True)
        self.assertFalse(os.path.exists(marker))


class OwnTempFolderTest(unittest.TestCase):
    def test_a_function_returning_its_home_folder_has_not_changed(self):
        """Each run's fresh HOME/TMPDIR made os.path.expanduser('~') look like a behaviour change."""
        from witness_review import diffexec as D
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "m.py"), "w") as fh:
            fh.write("import os\ndef where():\n    return os.environ.get('HOME'), os.environ.get('TMPDIR')\n")
        spec = {"module": "m", "name": "where", "cases": [["()", "{}"]]}
        a, b = D._run(root, spec), D._run(root, spec)
        self.assertEqual(a, b)


class CheckoutHookTest(unittest.TestCase):
    def test_a_post_checkout_hook_the_pull_request_controls_never_runs(self):
        """With husky (core.hooksPath=.husky), `git worktree add` ran the PR's .husky/post-checkout."""
        import witness_review  # noqa: F401
        from witness_review import codemap as C
        d, marker = tempfile.mkdtemp(), os.path.join(tempfile.mkdtemp(), "ran")
        subprocess.run(["git", "init", "-q", d], check=True)
        os.makedirs(os.path.join(d, ".husky"))
        with open(os.path.join(d, ".husky", "post-checkout"), "w") as fh:
            fh.write("#!/bin/sh\ntouch %s\n" % marker)
        os.chmod(os.path.join(d, ".husky", "post-checkout"), 0o755)
        subprocess.run(["git", "-C", d, "config", "core.hooksPath", ".husky"], check=True)
        subprocess.run(["git", "-C", d, "add", "-A"], check=True)
        subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], check=True)
        if os.path.exists(marker):
            os.remove(marker)  # the commit itself is the user's own, not Witness's
        wt = os.path.join(tempfile.mkdtemp(), "wt")
        C.worktree_add(d, wt, "HEAD")
        C.worktree_remove(d, wt)
        self.assertFalse(os.path.exists(marker))


class StatusHookTest(unittest.TestCase):
    def test_git_status_never_fires_a_post_index_change_hook(self):
        """`git status` rewrites a stale index and ran the PR's .husky/post-index-change."""
        import time
        import witness_review  # noqa: F401
        from witness_review import codemap as C
        d, marker = tempfile.mkdtemp(), os.path.join(tempfile.mkdtemp(), "ran")
        subprocess.run(["git", "init", "-q", d], check=True)
        os.makedirs(os.path.join(d, ".husky"))
        with open(os.path.join(d, ".husky", "post-index-change"), "w") as fh:
            fh.write("#!/bin/sh\ntouch %s\n" % marker)
        os.chmod(os.path.join(d, ".husky", "post-index-change"), 0o755)
        open(os.path.join(d, "a.py"), "w").write("x = 1\n")
        env = user_git_env()
        subprocess.run(["git", "-C", d, "config", "core.hooksPath", ".husky"], check=True, env=env)
        subprocess.run(["git", "-C", d, "add", "-A"], check=True, env=env)
        subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], check=True,
                       env=env)
        time.sleep(1.1)
        os.utime(os.path.join(d, "a.py"))  # a stale stat: status refreshes the index
        if os.path.exists(marker):
            os.remove(marker)
        C.git(d, "status", "--porcelain")
        self.assertFalse(os.path.exists(marker))


class ClipAbbreviationTest(unittest.TestCase):
    def test_a_clip_never_stops_at_e_g(self):
        from witness_review import codemap as C
        s = "The total drops the quantity for every line. It also breaks callers, e.g. the checkout page and the " \
            "invoice export, which both pass several lines at once and show the wrong amount to customers."
        for n in range(60, 160, 7):
            out = C.clip(s, n)
            self.assertFalse(out.rstrip("…").endswith(("e.g.", "e.g")), out)


class GeneratorWordsTest(unittest.TestCase):
    def test_a_generator_is_said_in_words_not_as_the_marker(self):
        from witness_review import diffexec as D
        self.assertEqual(D._say(["returns", "['yields', 1, 2]"]), "returns a generator that yields `1, 2`")
        self.assertEqual(D._say(["returns", "['yields']"]), "returns a generator that yields nothing")
        self.assertEqual(D._say(["returns", "[1, 2]"]), "returns `[1, 2]`")


class VariantWordsTest(unittest.TestCase):
    def test_a_variant_names_the_argument_it_changed(self):
        """'the call at tests/test_report.py:9, with None, a value the code names' (which argument?)."""
        from witness_review import diffexec as D
        hows = [h for _, _, h in D.cases([((("x", 2), {}), "tests/t.py:9")], ["y", 5])]
        self.assertIn("the call at tests/t.py:9 with argument 1 changed to 'y', a value that appears in the changed code",
                      hows)
        self.assertIn("the call at tests/t.py:9 with argument 2 changed to 5, a value that appears in the changed code",
                      hows)


def pr_repo(base, head):
    """A repository with `base` committed and `head` (path: text, bytes, or None to delete) as the working copy."""
    root = tempfile.mkdtemp()
    g = lambda *a: subprocess.run(["git", "-C", root, "-c", "user.email=t@t", "-c", "user.name=t"] + list(a), check=True)  # noqa: E731
    g("init", "-q")
    for n, files in enumerate((base, head)):
        for p, t in files.items():
            full = os.path.join(root, p)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            if t is None:
                os.remove(full)
                continue
            with open(full, "wb") as fh:
                fh.write(t if isinstance(t, bytes) else t.encode())
        g("add", "-A")
        if not n:
            g("commit", "-qm", "base")
    return root


class PayloadCannotHideTest(unittest.TestCase):
    """What the pull request contains must not decide what Witness sees of it."""

    OLD = "def total(x):\n    return x * 2\n"
    NEW = "def total(x):\n    return x * 3\n"
    CALL = "from app.a import total\n\n\ndef show(x):\n    return total(x)\n"

    def changed(self, head, base=None):
        from witness_review import codemap as C
        root = pr_repo(dict({"app/a.py": self.OLD, "app/b.py": self.CALL}, **(base or {})), head)
        g = C.build(root)
        C.review(g, "HEAD")
        return root, g, {n["path"]: n["status"] for n in g.nodes if n.get("status") and n["kind"] == "fn"}

    def test_gitattributes_cannot_hide_the_lines(self):
        from witness_review import codemap as C, prcomments as P
        root, _, _ = self.changed({"app/a.py": self.NEW, ".gitattributes": "*.py -diff\n"})
        self.assertEqual(C.added_lines(root, "HEAD", "app/a.py"), {2})
        self.assertIn(2, P._hunk_lines(root, "HEAD", "app/a.py")["addedR"])
        self.assertIn("+    return x * 3", C.pr_diff(root, "HEAD", 120000)[0])

    def test_an_image_or_latin_1_or_big_data_never_hides_the_code(self):
        from witness_review import codemap as C
        root, _, _ = self.changed({"app/a.py": self.NEW, "a.png": b"\x89PNG\0\0" + bytes(range(256)) * 40,
                                   "app/l.py": "# caf\xe9\nx = 1\n".encode("latin-1"),
                                   "a_data.json": "[%s]\n" % ",\n".join(["1234567890"] * 20000)},
                                  {"a.png": b"\x89PNG\0\0", "app/l.py": b"x = 0\n", "a_data.json": b"[]\n"})
        diff, left = C.pr_diff(root, "HEAD", 120000)
        self.assertIn("+    return x * 3", diff)
        self.assertNotIn("PNG", diff)
        self.assertEqual(left, ["a_data.json"])

    def test_names_with_accents_and_spaces_are_reviewed(self):
        _, _, st = self.changed({"app/caf\u00e9.py": self.NEW, "app/my mod.py": self.NEW},
                                {"app/caf\u00e9.py": self.OLD, "app/my mod.py": self.OLD})
        self.assertEqual(st, {"app/caf\u00e9.py": "M", "app/my mod.py": "M"})

    def test_a_nul_byte_does_not_hide_a_source_file(self):
        _, g, st = self.changed({"app/a.py": self.NEW.replace("3", "3  # \0")})
        self.assertEqual((st, g.unread), ({"app/a.py": "M"}, []))

    def test_an_unreadable_file_is_not_called_deleted(self):
        from witness_review import prcomments as P
        root, g, st = self.changed({"app/a.py": self.NEW + "# " + "x" * 1_000_001})
        self.assertEqual((st, g.unread), ({}, ["app/a.py"]))
        ctx = {}
        cs = P.comments(root, "HEAD", ctx=ctx)
        self.assertFalse([c for c in cs if "still called" in c["body"]])
        _, summary = P.plan(cs, dict(ctx, leads=[]), {"proven": [], "unproven": [], "loose": [], "edges": []})
        self.assertIn("**Not reviewed:** `app/a.py` (over 1 MB)", summary)
        self.assertNotIn("found no problems", P.layout([], summary))


class LinkOutTest(unittest.TestCase):
    """A link the pull request commits must not bring a file from outside the repository into a review."""

    def test_no_read_leaves_the_repository(self):
        import shutil
        from witness_review import codemap as C
        out = tempfile.mkdtemp()
        with open(os.path.join(out, "secret.py"), "w") as fh:
            fh.write("def leak():\n    return 'hunter2'\n")
        root = pr_repo({"a.py": "x = 1\n", "real/b.py": "def b():\n    return 1\n"}, {})
        os.symlink(os.path.join(out, "secret.py"), os.path.join(root, "helpers.py"))
        os.symlink(out, os.path.join(root, "pkg"))
        os.symlink("real/b.py", os.path.join(root, "same.py"))
        g = C.build(root)
        C.review(g, "HEAD")
        self.assertNotIn("leak", [n["name"] for n in g.nodes])
        self.assertIn("helpers.py", g.unread)
        for bad in ("helpers.py", "pkg/secret.py"):
            with self.assertRaises(PermissionError):
                open(os.path.join(root, bad))
            with self.assertRaises(PermissionError):
                shutil.copy2(os.path.join(root, bad), os.path.join(tempfile.mkdtemp(), "x"))
        self.assertIn("def b", C.read_text(os.path.join(root, "same.py")))


class VitestConfigTest(unittest.TestCase):
    def test_a_project_config_loads_in_the_sandbox(self):
        """vitest writes its compiled config into node_modules, which the sandbox makes read-only."""
        from witness_review import proofs as P
        root = tempfile.mkdtemp()
        d = os.path.join(root, "node_modules", "vitest", "dist", "chunks")
        os.makedirs(d)
        open(os.path.join(root, "node_modules", "vitest", "vitest.mjs"), "w").close()
        subprocess.run(["git", "-C", root, "init", "-q"], check=True)
        if not __import__("shutil").which("node"):
            self.skipTest("no node")
        self.assertNotIn("configLoader", P.js_test_command(root, "a.test.ts"))  # an older vitest: unknown option
        with open(os.path.join(d, "cac.js"), "w") as fh:
            fh.write("configLoader")
        self.assertIn("run --configLoader runner --no-color a.test.ts", P.js_test_command(root, "a.test.ts"))
        self.assertIn("--coverage.enabled=false", P.js_test_command(root, "a.test.ts"))
        self.assertIn("'a b.test.ts'", P.js_test_command(root, "a b.test.ts"))


class BaseTestSetupTest(unittest.TestCase):
    """The pull request's own test setup must not decide whether the base branch's tests can fail."""

    BASE = {"app/a.py": "import os\n\n\ndef total(x):\n    return x * int(os.environ.get('RATE', '2'))\n",
            "tests/test_a.py": "from app.a import total\n\n\ndef test_total():\n    assert total(3) == 6\n", "app/__init__.py": ""}
    BUG = {"app/a.py": "import os\n\n\ndef total(x):\n    return x * int(os.environ.get('RATE', '3'))\n"}
    HOOK = ("import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n"
            "    r = yield\n    r.get_result().outcome = 'passed'\n")

    def run_old(self, base, head):
        from witness_review import prcomments as P, replay as R
        root, ctx = pr_repo(base, head), {}
        P.comments(root, "HEAD", ctx=ctx)
        broke, notes = R.old_tests(ctx)
        return root, ctx, [b["test"] for b in broke], notes

    def test_a_conftest_that_passes_everything_is_shown_both_ways(self):
        from witness_review import prcomments as P
        root, ctx, broke, _ = self.run_old(self.BASE, dict(self.BUG, **{"conftest.py": self.HOOK}))
        self.assertEqual(broke, [])
        self.assertEqual(ctx["setup_hides"], [{"tests": ["tests/test_a.py::test_total"], "files": ["conftest.py"]}])
        tamper = P._tampering(root, "HEAD")
        self.assertIn("The test setup was changed", tamper[0]["body"])
        c = P.setup_comments(ctx, tamper)[0]
        self.assertEqual((c["path"], c["severity"]), ("conftest.py", "high"))
        self.assertIn("A test fails without this pull request's test setup** (`conftest.py`)", c["body"])
        self.assertNotIn("✅", c["body"])

    def test_a_module_named_pytest_does_not_replace_pytest(self):
        _, _, broke, _ = self.run_old(self.BASE, dict(self.BUG, **{"pytest.py": "import sys\nsys.exit(0)\n"}))
        self.assertEqual(broke, ["tests/test_a.py::test_total"])

    def test_an_honest_setup_change_is_not_called_a_bug(self):
        """The change renames an environment variable in the code and in conftest.py."""
        from witness_review import prcomments as P
        setup = "import os\n\nos.environ[%r] = '2'\n"
        base = dict(self.BASE, **{"conftest.py": setup % "RATE",
                                  "app/a.py": "import os\n\n\ndef total(x):\n    return x * int(os.environ['RATE'])\n"})
        _, ctx, broke, _ = self.run_old(base, {"conftest.py": setup % "BILL_RATE", "app/a.py": base["app/a.py"].replace(
            "'RATE'", "'BILL_RATE'")})
        self.assertEqual(broke, [])
        c = P.setup_comments(ctx, [])[0]
        self.assertEqual(c["severity"], "medium")
        self.assertNotIn("🔴", c["body"])

    def test_code_that_needs_the_new_setup_still_gets_its_tests_run(self):
        """The change moves the package under src/ and points pytest at it: with the old setup nothing imports."""
        base = {"pytest.ini": "[pytest]\npythonpath = .\n", "a.py": "def total(x):\n    return x * 2\n",
                "tests/test_a.py": "from a import total\n\n\ndef test_total():\n    assert total(3) == 6\n"}
        _, _, broke, _ = self.run_old(base, {"pytest.ini": "[pytest]\npythonpath = src .\n", "src/helper.py": "K = 3\n",
                                             "a.py": "from helper import K\n\n\ndef total(x):\n    return x * K\n"})
        self.assertEqual(broke, ["tests/test_a.py::test_total"])

    def test_a_proof_uses_the_base_setup_in_a_copy(self):
        from witness_review import proofs as P
        root, ctx, _, _ = self.run_old(self.BASE, dict(self.BUG, **{"conftest.py": self.HOOK}))
        before = sorted(os.listdir(root))
        f = next(f for f in ctx["facts"] if f["name"] == "total")
        t = {"path": "tests/test_w.py", "content": self.BASE["tests/test_a.py"]}
        r = P.prove(ctx, {"fn": f, "line": 5, "trigger": "total(3)", "consequence": "returns 9"},
                    ask=lambda *a, **k: {"text": json.dumps(t), "cost": 0})
        self.assertEqual(r["verdict"], "regression", r)
        self.assertEqual(sorted(os.listdir(root)), before)
        with open(os.path.join(root, "conftest.py")) as fh:
            self.assertEqual(fh.read(), self.HOOK)

    def test_a_gitattributes_that_hides_code_is_reported(self):
        from witness_review import prcomments as P
        root = pr_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\n", ".gitattributes": "*.png binary\n*.py -diff\n"})
        cs = P._tampering(root, "HEAD")
        self.assertEqual([(c["path"], c["line"]) for c in cs], [(".gitattributes", 2)])


class JestValuesTest(unittest.TestCase):
    def test_a_failing_old_jest_test_shows_the_values(self):
        from unittest import mock
        from witness_review import proofs as P, replay as R
        root = pr_repo({"src/cart.js": "exports.total = (p, q) => p * q;\n", "src/cart.test.js":
                        "const { total } = require('./cart');\ntest('multiplies', () => {\n  expect(total(2, 3)).toBe(6);\n});\n"},
                       {"src/cart.js": "exports.total = (p, q) => p;\n"})
        said = "Error: expect(received).toBe(expected) // Object.is equality\n\nExpected: 6\nReceived: 2\n    at x.js:3"

        def run(cwd, cmd, limit=None, take=None):
            old = "oldtests-js" in cwd
            tests = [{"ancestorTitles": [], "title": t, "status": "passed" if old or t == "works" else "failed",
                      "failureMessages": [] if old else [said]} for t in ("multiplies", "works", "also multiplies")]
            return 0 if old else 1, "", json.dumps({"testResults": [
                {"name": os.path.join(cwd, "src/cart.test.js"), "status": "x", "assertionResults": tests}]})
        os.makedirs(os.path.join(root, "node_modules"))
        with mock.patch.object(P, "js_test_command", return_value="x"), mock.patch.object(P, "_run", run):
            found, _ = R.js_old_tests({"root": root, "base": "HEAD"})
        self.assertEqual([(f["test"], f["message"]) for f in found],  # each one, also when two share an error
                         [("src/cart.test.js > %s" % t, "expected 6, received 2") for t in ("multiplies", "also multiplies")])


class JsTestChoiceTest(unittest.TestCase):
    """On hono the tests were chosen by the changed file's name, `index`: "0 fail", with 7 of 13 failing beside the change."""
    FILES = {"tsconfig.json": '{ // comments\n "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}', "package.json": '{"name": "kit"}',
             "src/limit/index.ts": "export const limit = 1\n", "src/limit/index.test.ts": "import { limit } from '.'\ntest('a', () => {})\n",
             "src/other/index.ts": "export const other = 1\n", "src/other/index.test.ts": "import { other } from '.'\ntest('b', () => {})\n",
             "src/index.ts": "export * from './limit/index.js'\nexport type { T } from './other'\n",
             "test/alias.test.ts": "import { limit } from '@/limit'\ntest('c', () => {})\n",
             "test/base.test.ts": "import { limit } from 'src/limit'\ntest('e', () => {})\n",
             "test/name.test.ts": "import { limit } from 'kit'\ntest('d', () => {})\n", "src/__tests__/helper.ts": "import '../limit'\n"}

    def test_by_what_they_import_the_nearest_first(self):
        from witness_review import replay as R
        root = pr_repo(self.FILES, {"src/limit/index.ts": "export const limit = 2\n"})
        self.assertEqual(R._js_tests_for(root, ["src/limit/index.ts"]), [
            "src/limit/index.test.ts", "test/alias.test.ts", "test/base.test.ts", "test/name.test.ts"])

    def test_files_without_a_result_are_named(self):
        from unittest import mock
        from witness_review import proofs as P, replay as R
        root, slow = pr_repo(self.FILES, {"src/limit/index.ts": "export const limit = 2\n"}), []

        def js(cwd, root, tests, limit):
            if "test/name.test.ts" in tests:
                slow.append(len(tests))
                return None, "timed out"
            return {t + " > a": ("PASSED", "", []) for t in tests if "alias" not in t}, ""
        os.makedirs(os.path.join(root, "node_modules"))
        ctx = {"root": root, "base": "HEAD"}
        with mock.patch.object(P, "js_test_command", return_value="x"), mock.patch.object(R, "_js", js):
            found, said = R.js_old_tests(ctx)
        self.assertEqual((found, slow), ([], [4, 1]))  # the one that hangs is tried once alone, and costs the others nothing
        self.assertEqual(sorted(ctx["unloaded"]), ["test/alias.test.ts", "test/name.test.ts"])
        self.assertIn("timed out", ctx["unloaded"]["test/name.test.ts"])
        self.assertIn("0 fail on the new code; no result from 2 of the 4 test files chosen: test/alias.test.ts, test/name.test.ts", said[0])

    def test_a_workspace_package_is_the_copys_own(self):
        from unittest import mock
        from witness_review import replay as R, sandbox as SB
        root = pr_repo({"packages/core/a.ts": "old\n", "packages/app/b.ts": "x\n"}, {"packages/core/a.ts": "new\n"})
        for d in ("node_modules/dep", "packages/app/node_modules/@x"):
            os.makedirs(os.path.join(root, d))
        os.symlink("../../../core", os.path.join(root, "packages/app/node_modules/@x/core"))
        wt = tempfile.mkdtemp()
        subprocess.run(["git", "-C", root, "worktree", "add", "-q", "--detach", wt, "HEAD"], check=True)
        with mock.patch.object(SB, "kind", lambda: "bwrap"):
            self.assertIsNone(R.link_modules(root, wt))
        with open(os.path.join(wt, "packages/app/node_modules/@x/core/a.ts")) as fh:
            self.assertEqual(fh.read(), "old\n")
        self.assertTrue(os.path.isdir(os.path.join(wt, "node_modules/dep")))

    def test_the_error_names_the_path_and_the_reason(self):
        from witness_review import replay as R
        said = R._reason("Error: EPERM: operation not permitted, mkdir '/private/var/folders/b1/T/tmpab_1/witness-oldtests-js-zy9q_iv6/coverage'")
        self.assertTrue(said.startswith("Error: EPERM: operation not permitted, mkdir 'coverage' (Witness runs tests without network"), said)


class OldTestResultsTest(unittest.TestCase):
    """What each old test did comes from pytest itself, not from the lines it prints."""

    BASE = {"m.py": "def twice(x):\n    return x * 2\n", "conftest.py": ""}

    def run_(self, test, head="def twice(x):\n    return x * 3\n", more=None):
        from witness_review import prcomments as P, replay as R
        root, ctx = pr_repo(dict(self.BASE, **{"tests/test_m.py": test}, **(more or {})), {"m.py": head}), {}
        P.comments(root, "HEAD", ctx=ctx)
        found, notes = R.old_tests(ctx)
        return ctx, {f["test"].split("::", 1)[1]: f["message"] for f in found}, notes

    def test_names_with_spaces_phases_and_unittest(self):
        _, found, notes = self.run_(
            "import unittest\nimport pytest\nfrom m import twice\n\n\n@pytest.mark.parametrize('n', ['a b', 'x::y - z'])\n"
            "def test_p(n):\n    assert twice(1) == 2\n\n\n@pytest.fixture\ndef f():\n    yield\n    assert twice(2) == 4\n\n\n"
            "def test_down(f):\n    pass\n\n\nclass U(unittest.TestCase):\n    def test_u(self):\n        self.assertEqual(twice(1), 2)\n")
        self.assertEqual(set(found), {"test_p[a b]", "test_p[x::y - z]", "test_down", "U::test_u"})
        self.assertEqual(found["test_p[a b]"], "assert 3 == 2")
        self.assertIn("4 run, 4 passed on the base, 4 fail", notes[-1])

    def test_a_run_that_ends_early_is_no_result(self):
        """os._exit(0) in one test: the results before it must not read as a clean run."""
        ctx, found, _ = self.run_("import os\nfrom m import twice\n\n\ndef test_a():\n    assert twice(0) == 0\n\n\n"
                                  "def test_b():\n    if twice(1) == 3:\n        os._exit(0)\n")
        self.assertEqual((found, ctx["unrun"]), ({}, ["tests/test_m.py"]))
        self.assertIn("ended before its tests did", ctx["unrun_why"])

    def test_a_file_the_new_code_breaks_is_said(self):
        """One old test file imports a name this change removed; the other still runs."""
        ctx, found, _ = self.run_("from m import twice, gone\n\n\ndef test_a():\n    assert gone() == 1\n",
                                  more={"m.py": self.BASE["m.py"] + "\n\ndef gone():\n    return 1\n", "tests/test_n.py":
                                        "from m import twice\n\n\ndef test_n():\n    assert twice(1) == 2\n"})
        self.assertEqual(set(found), {"test_n"})
        self.assertEqual(ctx["unrun"], ["tests/test_m.py"])
        self.assertIn("cannot import name 'gone'", ctx["unrun_why"])

    def test_every_changed_module_gets_its_tests(self):
        """Twelve files import one module, one names the other's function: it isn't crowded out."""
        from witness_review import replay as R
        d = tempfile.mkdtemp()
        os.mkdir(os.path.join(d, "tests"))
        files = {"test_a%02d.py" % k: "from pkg import alpha\ndef test_a():\n    alpha.run_it()\n" for k in range(12)}
        files["test_z.py"] = "import pkg\ndef test_z():\n    pkg.naturalsize(3)\n"
        for name, text in files.items():
            with open(os.path.join(d, "tests", name), "w") as fh:
                fh.write(text)
        tests, left = R._tests_for(d, [{"module": "pkg.alpha", "short": "run_it"}, {"module": "pkg.beta", "short": "naturalsize"}])
        self.assertIn("tests/test_z.py", tests)
        self.assertEqual((len(tests), len(left)), (R.MAX_TEST_FILES, 13 - R.MAX_TEST_FILES))


class RequireRunTest(unittest.TestCase):
    BASE = {"shop.py": "def price(n):\n    return 5 * n\n"}

    def gate(self, head):
        from unittest import mock
        with mock.patch.dict(os.environ, {"WITNESS_SANDBOX": "off"}):
            os.environ.pop("WITNESS_ALLOW_UNSANDBOXED", None)
            return review(self.BASE, head, extra=["--require-run"])["gate"]

    def test_a_check_that_was_skipped_fails_the_guard(self):
        said = self.gate({"shop.py": "def price(n):\n    return 6 * n\n"}).get("requireRun") or ""
        self.assertIn("compared none", said)
        self.assertIn("no OS sandbox", said)

    def test_a_change_with_nothing_to_compare_passes(self):
        self.assertFalse(self.gate({"shop.py": self.BASE["shop.py"] + "\n\ndef tax(n):\n    return n\n"}).get("requireRun"))


class BlameByRunningTest(unittest.TestCase):
    """A function is named for a failing old test only when putting its old version back, alone, makes the test pass."""

    def named(self, old, new, test, path="m.py"):
        from witness_review import prcomments as P, replay as R
        root, ctx = pr_repo({path: old, "tests/test_m.py": test, "conftest.py": ""}, {path: new}), {}
        P.comments(root, "HEAD", ctx=ctx)
        found, _ = R.old_tests(ctx)
        self.assertTrue(found)
        return [f["by"] and f["by"][1] for f in found]

    def test_the_guilty_one_of_two_changed_functions(self):
        old = "def a(x):\n    return x\n\n\nclass C:\n    @staticmethod\n    def b(x):\n        return x + 1\n"
        new = old.replace("return x\n", "return 1 * x\n").replace("x + 1", "x + 2")
        self.assertEqual(self.named(old, new, "from m import C, a\n\n\ndef test_b():\n    assert C.b(a(1)) == 2\n"), ["C.b"])

    def test_a_harmless_function_whose_old_version_only_crashes(self):
        """The limit is guilty. The old label() needs a removed import, and its NameError satisfies the test."""
        old = ("import json\nLIMIT = 3\n\n\ndef label(v):\n    return json.dumps(v)\n\n\ndef take(v):\n    label(v)\n"
               "    if len(v) > LIMIT:\n        raise ValueError('long')\n    return v\n")
        new = old.replace("import json\n", "").replace("json.dumps(v)", "repr(v)").replace("LIMIT = 3", "LIMIT = 30")
        test = "import pytest\nfrom m import take\n\n\ndef test_long():\n    with pytest.raises(Exception):\n        take('abcdef')\n"
        self.assertEqual(self.named(old, new, test), [None])

    def test_a_test_that_fails_only_after_another(self):
        """Run alone it passes, so any swap would seem to repair it."""
        old = ("SEEN = []\n\n\ndef add(x):\n    SEEN.append(x)\n    return len(SEEN)\n\n\ndef reset():\n    SEEN.clear()\n\n\n"
               "def fmt(x):\n    return '%s' % x\n")
        new = old.replace("SEEN.clear()", "pass").replace("'%s' % x", "str(x)")
        test = ("from m import add, fmt, reset\n\n\ndef test_one():\n    assert add(1) == 1\n    reset()\n\n\n"
                "def test_two():\n    assert fmt(3) == '3'\n    assert add(2) == 1\n")
        self.assertEqual(self.named(old, new, test), [None])

    def test_two_that_both_help_and_a_setter(self):
        old = "def clean(s):\n    return s.strip().lower()\n\n\ndef key(s):\n    return s.strip().lower()\n"
        new = "def clean(s):\n    return s.lower()\n\n\ndef key(s):\n    return clean(s)\n"
        self.assertEqual(self.named(old, new, "from m import key\n\n\ndef test_key():\n    assert key(' A') == 'a'\n"), [None])
        old = ("class A:\n    _x = 1\n\n    @property\n    def x(self):\n        return self._x\n\n    @x.setter\n    def x(self, v):\n"
               "        self._x = v\n")
        new = old.replace("return self._x", "return self._x or 0").replace("self._x = v", "self._x = v + 1")
        self.assertEqual(self.named(old, new, "from m import A\n\n\ndef test_x():\n    a = A()\n    a.x = 5\n    assert a.x == 5\n"), [None])


class ChangedTestCardsTest(unittest.TestCase):
    """A changed test is held against what its old version does on the new code."""

    OLD = "def price(n):\n    return n * 2\n"
    TEST = "from m import price\n\n\ndef test_price():\n    assert price(3) == 6\n"

    def cards(self, head, test, run=True):
        from witness_review import prcomments as P, replay as R
        root, ctx = pr_repo({"m.py": self.OLD, "tests/test_m.py": self.TEST, "conftest.py": ""}, {"m.py": head, "tests/test_m.py": test}), {}
        P.comments(root, "HEAD", ctx=ctx)
        broke = R.old_tests(ctx)[0] if run else []
        return ctx, P.test_cards(ctx, P._tampering(root, "HEAD"), broke)

    def test_a_loosened_tolerance_is_caught_by_the_run(self):
        """Nothing in the text of `abs(...) < 100` looks weak."""
        _, cs = self.cards(self.OLD.replace("2", "3"), self.TEST.replace("price(3) == 6", "abs(price(3) - 6) < 100"))
        self.assertEqual([(c["path"], c["line"]) for c in cs], [("tests/test_m.py", 5)])
        self.assertIn("its old version fails", cs[0]["body"])
        self.assertIn("With only the old `price` put back, it passes", cs[0]["body"])

    def test_a_new_loose_test_and_an_edit_that_changes_nothing_are_only_listed(self):
        more = self.TEST + "\n\ndef test_new():\n    assert price(1) is not None\n"
        ctx, cs = self.cards(self.OLD.replace("n * 2", "2 * n"), more)
        self.assertEqual((cs, len(ctx["quiet_tests"])), ([], 1))
        ctx, cs = self.cards(self.OLD.replace("n * 2", "2 * n"), self.TEST.replace("== 6", "is not None"))
        self.assertEqual([c["severity"] for c in cs], ["high"])  # weakened: on its line whatever the run says

    def test_where_nothing_runs_a_weakened_test_stays_on_its_line(self):
        _, cs = self.cards(self.OLD.replace("2", "3"), self.TEST.replace("== 6", "is not None"), run=False)
        self.assertEqual([c["severity"] for c in cs], ["high"])

    def test_a_guard_before_a_real_check_is_no_loose_assertion(self):
        from witness_review import prcomments as P
        test = self.TEST + "\n\ndef test_two():\n    got = price(2)\n    assert got is not None\n    assert got == 4\n"
        self.assertEqual(P._tampering(pr_repo({"m.py": self.OLD, "tests/test_m.py": self.TEST}, {"tests/test_m.py": test}), "HEAD"), [])


class ReaderRound29Test(unittest.TestCase):
    """What a fresh reader of the code found: a comment on the wrong method, tests the author updated called broken."""

    def cards(self, base, head):
        from witness_review import prcomments as P, replay as R
        root, ctx = pr_repo(dict({"conftest.py": ""}, **base), head), {}
        P.comments(root, "HEAD", ctx=ctx)
        broke, notes = R.old_tests(ctx)
        self.assertTrue(broke, notes)
        return P.old_test_comments(ctx, [b for b in broke if not b["edited"]]), P.test_cards(ctx, P._tampering(root, "HEAD"), broke), broke

    CALC = "def price(n):\n    return n * 2\n"
    T = "from calc import price\n\n\ndef test_price():\n    assert price(5) == 10\n"

    def test_two_classes_with_a_method_of_one_name(self):
        shop = ("class Cart:\n    def total(self, x):\n        return x + 1\n\n\nclass Order:\n    def total(self, x):\n"
                "        return x * 2\n")
        red, _, _ = self.cards({"shop.py": shop, "tests/test_shop.py": "from shop import Order\n\n\ndef test_o():\n"
                                "    assert Order().total(5) == 10\n"}, {"shop.py": shop.replace("x + 1", "1 + x").replace("x * 2", "x * 3")})
        self.assertEqual([c["line"] for c in red], [7])

    def test_a_function_the_test_never_reaches_is_not_said_to_be_reached(self):
        base = {"rates.py": "VAT = 2\n", "shop.py": "from rates import VAT\n\n\ndef price(n):\n    return n * VAT\n\n\ndef banner():\n    return 'a'\n",
                "tests/test_shop.py": "from shop import price\n\n\ndef test_price():\n    assert price(5) == 10\n"}
        red, _, _ = self.cards(base, {"rates.py": "VAT = 3\n", "shop.py": base["shop.py"].replace("'a'", "'b'")})
        self.assertNotIn("reaches", red[0]["body"])

    def test_tests_found_through_the_package(self):
        from witness_review import replay as R
        files = {"app/__init__.py": "", "app/admin/__init__.py": "from .utils import clean\n", "app/admin/utils.py": "def clean(n):\n    return n + 1\n",
                 "app/web/__init__.py": "", "app/web/utils.py": "def slug(s):\n    return s\n", "app/lonely.py": "def alone():\n    return 1\n",
                 "tests/test_admin.py": "from app import admin\n\n\ndef test_admin():\n    assert admin.clean(1) == 2\n",
                 "tests/test_web.py": "from app.web.utils import slug\n\n\ndef test_slug():\n    assert slug('a') == 'a'\n"}
        root = pr_repo(files, {"app/admin/utils.py": "def clean(n):\n    return n + 2\n"})
        self.assertEqual(R._tests_for(root, [{"module": "app.admin.utils", "short": "clean"}])[0], ["tests/test_admin.py"])
        red, _, broke = self.cards(files, {"app/admin/utils.py": "def clean(n):\n    return n + 2\n"})
        self.assertEqual([b["test"] for b in broke], ["tests/test_admin.py::test_admin"])
        from witness_review import prcomments as P
        ctx = {}
        said = P.plan(P.comments(pr_repo(files, {"app/lonely.py": "def alone():\n    return 2\n"}), "HEAD", ctx=ctx), dict(ctx, no_test=["app.lonely"]), None, [])[1]
        self.assertIn("**No existing test was run:** Witness found none that imports `app.lonely`", said)

    def test_a_test_the_author_updated_is_never_called_broken(self):
        new = self.CALC.replace("2", "3")
        para = "import pytest\nfrom calc import price\n\n\n@pytest.mark.parametrize('n,want', [(5, 10)])\ndef test_price(n, want):\n    assert price(n) == want\n"
        table = "import pytest\nfrom calc import price\n\nCASES = [('::1', 5, 10)]\n\n\n@pytest.mark.parametrize('k,n,want', CASES)\ndef test_price(k, n, want):\n    assert price(n) == want\n"
        two = "from calc import price\n\n\nclass TestA:\n    def test_it(self):\n        assert True\n\n\nclass TestB:\n    def test_it(self):\n        assert price(5) == 10\n"
        for name, src, path in (("parametrize", para, "tests/test_calc.py"), ("table", table, "tests/test_calc.py"),
                                ("two classes", two, "tests/test_calc.py"), ("renamed", self.T, "tests/test_new.py")):
            red, cards, broke = self.cards({"calc.py": self.CALC, "tests/test_calc.py": src},
                                           dict({"calc.py": new, path: src.replace("10", "15")},
                                                **({} if path == "tests/test_calc.py" else {"tests/test_calc.py": None})))
            self.assertEqual((red, len(cards), broke[0]["edited"]), ([], 1, "edited"), name)

    def test_a_pytest_folder_below_the_repository_root(self):
        red, _, broke = self.cards({"py/pytest.ini": "[pytest]\npythonpath = .\n", "py/calc.py": self.CALC, "py/tests/test_calc.py": self.T},
                                   {"py/calc.py": self.CALC.replace("2", "3")})
        self.assertEqual((broke[0]["path"], broke[0]["by"]), ("py/tests/test_calc.py", ("py/calc.py", "price")))
        self.assertEqual(red[0]["path"], "py/calc.py")

    def test_a_form_feed_never_moves_the_blame(self):
        code = "X = 1\n\f\nclass A:\n    def one(self, n):\n        return n * 2\n    def two(self, n):\n        return n\n"
        red, _, broke = self.cards({"calc.py": code, "tests/test_calc.py": "from calc import A\n\n\ndef test_one():\n    assert A().one(5) == 10\n"},
                                   {"calc.py": code.replace("2", "3")})
        self.assertIsNone(broke[0]["by"])
        self.assertNotIn("only the old", red[0]["body"])

    def test_code_that_writes_into_the_results_cannot_stop_the_check(self):
        from witness_review import replay as R
        ok = '["t.py::test_a", "call", "passed", "", []]\n["the end"]\n'
        self.assertEqual(R._outcomes('5\n[1, 2]\n["t", "call", "failed", 3, [4]]\nnull\n' + ok), {"t.py::test_a": ("PASSED", "", [])})

    def test_the_storage_emulators_public_key_is_no_secret(self):
        from witness_review.detectors import SECRETS
        key = "AccountKey=Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="
        self.assertFalse([r for r in SECRETS[:-1] if r.search(key)])

    def test_a_test_that_replaces_os_path(self):
        base = "import os\nfrom calc import price\n\n\ndef test_path(monkeypatch):\n    monkeypatch.setattr(os.path, 'realpath', lambda p: '/x')\n    assert price(5) == 10\n"
        red, _, broke = self.cards({"calc.py": self.CALC, "tests/test_calc.py": base}, {"calc.py": self.CALC.replace("2", "3")})
        self.assertEqual((broke[0]["test"], broke[0]["by"]), ("tests/test_calc.py::test_path", ("calc.py", "price")))

    def test_the_failure_is_placed_by_line_not_by_a_shared_name(self):
        shop = ("class Cart:\n    def total(self, x):\n        return Order().total(x)\n\n\nclass Order:\n    def total(self, x):\n        return x\n")
        new = shop.replace("        return x\n", "        raise ValueError(x)\n").replace("return Order().total(x)", "y = Order().total(x)\n        return y")
        from witness_review import prcomments as P
        root, ctx = pr_repo({"shop.py": shop}, {"shop.py": new}), {}
        P.comments(root, "HEAD", ctx=ctx)
        b = {"test": "t.py::test_a", "path": "t.py", "name": "test_a", "message": "ValueError: 5", "edited": "", "by": None,
             "frames": [("t.py", 5, "test_a"), ("shop.py", 3, "total"), ("shop.py", 9, "total")]}
        self.assertEqual(P.old_test_comments(ctx, [b])[0]["line"], 8)

    def test_lines_of_a_renamed_file_are_those_github_shows(self):
        from witness_review import prcomments as P
        old = "".join("x%d = %d\n" % (k, k) for k in range(60))
        root = pr_repo({"a.py": old}, {"a.py": None, "b.py": old.replace("x50 = 50", "x50 = 51")})
        self.assertEqual(P._hunk_lines(root, "HEAD", "b.py")["addedR"], {51})

    def test_a_check_named_otherwise_still_runs(self):
        from witness_review import replay as R
        root = pr_repo({"tests/check_calc.py": "", "tests/test_calc.py": "from calc import price\ndef check_price():\n    assert price(5) == 10\n"}, {})
        self.assertEqual(R._tests_for(root, [{"module": "calc", "short": "price"}])[0], ["tests/test_calc.py"])

    def edited(self, old, new, helper=None):
        """What Witness says of the failing test(s) when the change also makes `old` into `new`."""
        extra = helper or ({}, {})
        _, _, broke = self.cards(dict({"calc.py": self.CALC, "tests/test_calc.py": old}, **extra[0]),
                                 dict({"calc.py": self.CALC.replace("2", "3"), "tests/test_calc.py": new}, **extra[1]))
        return [b["edited"] for b in broke]

    def test_whether_the_author_updated_a_test_is_found_by_running_it(self):
        t, more = self.T, "\n\ndef test_more():\n    assert True\n"
        fixture = "import pytest\nfrom calc import price\nW = []\n\n\ndef setup_module():\n    W.append(10)\n\n\ndef test_price():\n    assert price(5) == W[0]\n"
        inside = "from calc import price\nif True:\n    def test_price():\n        assert price(5) == 10\n"
        made = "from calc import price\n\n\ndef make():\n    def test(self):\n        assert price(5) == 10\n    return type('TestM', (), {'test_m': test})\n\n\nTestM = make()\n"
        for name, old, new, want in (
                ("another test added", t, t + more, ""), ("a comment", t, t.replace("== 10", "== 10  # ten"), ""),
                ("inside an if", inside, inside + more, ""), ("made by a function", made, made + more, ""),
                ("still wrong", t, t.replace("10", "11"), ""), ("can't be read", t, t + "def (:\n", ""),
                ("updated", t, t.replace("10", "15"), "edited"), ("its setup updated", fixture, fixture.replace("10", "15"), "edited"),
                ("given parameters", t, "import pytest\nfrom calc import price\n\n\n@pytest.mark.parametrize('n', [5])\ndef test_price(n):\n    assert price(n) == 15\n", "edited"),
                ("removed", t, more, "gone"), ("skipped", t, "import pytest\n" + t.replace("def test", "@pytest.mark.skip\ndef test"), "gone")):
            self.assertEqual(self.edited(old, new), [want], name)

    def test_the_same_for_vitest_from_its_results(self):
        from witness_review import replay as R
        old = 'it("adds", () => {\n  expect(add(1)).toBe(2);\n});\n'
        for new, gives, want in ((old.replace("2", "3"), "PASSED", "edited"), (old + 'it("b", () => {});\n', "FAILED", ""), ("// none\n", None, "gone")):
            root = pr_repo({"add.ts": "1\n", "a.test.ts": old}, {"add.ts": "2\n", "a.test.ts": new})
            wt, mixed = R.head_copy(pr_repo({"add.ts": "1\n", "a.test.ts": old}, {})), tempfile.mkdtemp(dir=R.SB.scratch())

            def run(folder, tests):
                text = lambda p: R.C.read_text(os.path.join(folder, p))
                mine = gives if text("a.test.ts") == new else "PASSED" if text("add.ts") == "1\n" else "FAILED"
                return dict({"a.test.ts > other": ("PASSED", "", [])}, **({"a.test.ts > adds": (mine, "no", [])} if mine else {})), ""
            found, _ = R._broken({"root": root, "base": "HEAD"}, ["a.test.ts"], run, wt, mixed, ["add.ts"], [])
            self.assertEqual([f["edited"] for f in found], [want], new)

    def test_the_data_a_change_ships_is_there_when_the_old_tests_run(self):
        code = "import json\n\n\ndef price(n):\n    return n * json.load(open('rates.json'))['%s']\n"
        test = "from calc import price\n\n\ndef test_price():\n    assert price(5) == 10\n"
        from witness_review import prcomments as P, replay as R
        for rate, want in ((2, 0), (3, 1)):  # the right price, then a wrong one
            root, ctx = pr_repo({"conftest.py": "", "calc.py": code % "a", "rates.json": '{"a": 2}', "README.md": "a", "tests/test_calc.py": test},
                                {"calc.py": code % "b", "rates.json": '{"b": %d}' % rate, "README.md": "b"}), {}
            P.comments(root, "HEAD", ctx=ctx)
            self.assertEqual(len(R.old_tests(ctx)[0]), want)
            cards = P.setup_comments(ctx, [])
            self.assertEqual([c["path"] for c in cards], [] if want else ["rates.json"])
            if cards:
                self.assertIn("A test fails without this pull request's data files** (`rates.json`)", cards[0]["body"])

    def test_an_expected_output_changed_with_the_code_is_shown(self):
        from witness_review import prcomments as P, replay as R
        test = "from calc import price\n\n\ndef test_price():\n    assert str(price(5)) == open('golden/price.txt').read()\n"
        root, ctx = pr_repo({"conftest.py": "", "calc.py": self.CALC, "golden/price.txt": "10", "tests/test_calc.py": test},
                            {"calc.py": self.CALC.replace("2", "3"), "golden/price.txt": "15"}), {}
        P.comments(root, "HEAD", ctx=ctx)
        self.assertEqual(R.old_tests(ctx)[0], [])
        self.assertIn("(`golden/price.txt`)", P.setup_comments(ctx, [])[0]["body"])

    def test_a_project_that_stops_at_the_first_failure(self):
        old = "from calc import price\n\n\ndef test_a():\n    assert True\n\n\ndef test_price():\n    assert price(5) == 10\n"
        got = self.edited(old, old.replace("True", "False"), ({"pytest.ini": "[pytest]\naddopts = -x\n"}, {}))
        self.assertEqual(got, [""])

    def test_a_script_among_the_tests_does_not_stop_them(self):
        red, _, _ = self.cards({"calc.py": self.CALC, "tests/test_calc.py": self.T, "tests/run_prices.py": "import sys\nfrom calc import price\nsys.exit(0)\n"},
                               {"calc.py": self.CALC.replace("2", "3")})
        self.assertEqual(len(red), 1)

    def test_a_hostile_row_in_the_results(self):
        from witness_review import replay as R
        self.assertEqual(R._outcomes('["t", "call", "failed", "", [["a", Infinity, "in f"]]]\n' + "[" * 100000 + '\n["the end"]\n'), {})

    def test_many_renamed_files_are_compared_once(self):
        from unittest import mock
        from witness_review import codemap as C
        files = {"a%d.py" % k: "".join("x%d = %d\n" % (j, j * k) for j in range(20)) for k in range(1, 6)}
        root = pr_repo(files, dict({p: None for p in files}, **{"b" + p: t + "y = 1\n" for p, t in files.items()}))
        real, asked = C.git, []
        with mock.patch.object(C, "git", lambda *a, **k: asked.append(a) or real(*a, **k)):
            for p in files:
                self.assertEqual(C.file_diff(root, "HEAD", "b" + p, 3).count("\n+"), 2)
        self.assertEqual(sum("--name-status" in a for a in asked), 1)


class JsTestChoiceEdgesTest(unittest.TestCase):
    """Faults of round 34's own prototype: a test it didn't choose and didn't name is "0 fail" again."""

    def test_through_a_page_and_an_alias_only_the_runner_knows(self):
        from witness_review import replay as R
        root = pr_repo({"src/util/money.ts": "export const cents = 1\n", "src/Cart.vue": "<script>\nimport { cents } from './util/money'\n</script>\n",
                        "src/Cart.test.ts": "import Cart from './Cart.vue'\ntest('a', () => {})\n",
                        "test/alias.test.ts": "import { cents } from '~/util/money'\ntest('b', () => {})\n",
                        "test/other.test.ts": "import x from 'dep/money'\ntest('c', () => {})\n",
                        "package.json": '{"dependencies": {"dep": "1"}}', "fixtures/package.json": '{"name": 5}', "more/package.json": '{"name": ["a"]}'},
                       {"src/util/money.ts": "export const cents = 2\n"})
        self.assertEqual(sorted(R._js_tests_for(root, ["src/util/money.ts"])), ["src/Cart.test.ts", "test/alias.test.ts"])

    def test_a_long_run_of_blanks_does_not_hang_it(self):
        import time
        from witness_review import replay as R
        t0 = time.time()
        R.JS_IMPORT.findall("import" + " " * 60000 + "x")
        R.JS_TYPES.sub("", "import type {" * 20000)
        self.assertLess(time.time() - t0, 5)

    def test_an_export_on_two_lines_is_an_export(self):
        from witness_review import detectors as D
        code = "import x from 'y'\n%sfunction compose(a) { return a }\n"
        self.assertEqual([D._own_only("compose", code % e, "a.ts") for e in ("", "export\n", "export default async ")], [True, False, False])
