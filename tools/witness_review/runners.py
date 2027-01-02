"""Tests in the languages that need a build or their own runner: one short entry per language, one way to run them.

Each side (old and new code) is copied and compiled once. Every run then gets a copy of its own, mounted at that side's path, because build
tools remember full paths: nothing a run writes reaches the next one or the other side. Nothing is downloaded: the job installs the packages."""
import functools
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import xml.etree.ElementTree as ET
from typing import NamedTuple

from . import codemap as C
from . import sandbox as SB
from . import tree as T

HOME = os.path.expanduser("~")
FAILED, END, BROKE, CANT = "WITNESS FAILED ", "WITNESS END", "[build failed]", "WITNESS: the code around the test does not compile"
HANGS = FAILED + "Timeout\nthe test did not end in %d s\n" + END


class Plan(NamedTuple):
    cmd: str            # the command for the one test; {tmp} is the run's own folder
    report: str         # where its results are, below {tmp} or the project; "" = in what it prints
    broke: str          # the line of a test that doesn't compile; its group is the file
    frame: str          # file and line in a failure's text
    warm: str = ""      # what compiles the project once for each side
    reads: tuple = ()   # folders of the program and the installed packages, read only
    env: dict = {}
    empty: tuple = ()   # folders it writes to whatever HOME and TMPDIR say: each run gets empty ones in their place
    bring: tuple = ()   # installed folders of the checkout that git ignores and both sides need


@functools.lru_cache(None)
def _ask(*cmd):
    """What a program of this machine says about itself, asked outside any project."""
    try:
        return subprocess.run([shutil.which(cmd[0]) or "/-", *cmd[1:]], capture_output=True, text=True, cwd="/", env=C.git_env(), timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _cargo(root, top, path):
    cargo = _ask("rustup", "which", "cargo") or shutil.which("cargo") or ""  # rustup's own program could fetch another version
    if not cargo:
        return "cargo is not installed"
    home, lib = os.environ.get("CARGO_HOME") or HOME + "/.cargo", os.path.isfile(os.path.join(root, top, "src/lib.rs"))
    code, text = os.path.relpath(path, top or ".")[:-len("_witness.rs")], lambda x: C.read_text(os.path.join(root, top, x)) or ""
    part = r"(?m)^\s*(pub\S*\s+)?mod %s\b" % re.escape(code.split("/")[1] if "/" in code else code)
    own = code == "src/main" or code.startswith(("src/bin/", "witness/")) or re.search(part, text("src/main.rs")) and not re.search(part, text("src/lib.rs"))  # a program beside the library
    kind = "--lib" if not own and (lib or re.search(r"(?m)^\[lib\]", text("Cargo.toml"))) else "--bins"
    go = "cargo test --offline --manifest-path ./%s/Cargo.toml %s" % (top or ".", kind)
    return Plan(go + " " + _mod(path) + "::", "", r"(?m)^error(?:\[E\d+\])?:.*\n\s*--> (\S+?):\d+:\d+", "", go + " --no-run",
                (os.path.dirname(os.path.dirname(cargo)), home + "/registry", home + "/git"),
                {"CARGO_HOME": home, "PATH": os.path.dirname(cargo) + ":" + SB.env()["PATH"], "CARGO_TERM_COLOR": "never", "RUST_BACKTRACE": "1"}, ("Cargo.lock",))


def _phpunit(root, top, path):
    run = next((x for x in ("vendor/bin/pest", "vendor/bin/phpunit") if os.path.exists(os.path.join(root, top, x))), "")
    if not shutil.which("php") or not run:
        return "PHPUnit is not installed in vendor/bin"
    if C.names(root, "ls-files", "--", os.path.join(top, run), may_fail=True):  # a change could bring its own: it decides what passes
        return "this repository holds its own copy of PHPUnit"
    return Plan("cd ./%s && php %s --do-not-cache-result --no-coverage --log-junit {tmp}/r.xml %s" % (top or ".", run, os.path.relpath(path, top or ".")),
                "r.xml", "(?!)", r"(?m)(/\S+\.php):(\d+)", bring=("vendor", "composer.lock"))


def _rspec(root, top, path):
    count = lambda *names: len(C.names(root, "ls-files", "--", *(os.path.join(top, "*" + n) for n in names), may_fail=True))
    if "RSpec" not in (C.read_text(os.path.join(root, top, "spec/spec_helper.rb")) or "RSpec") or count("_test.rb", "test_*.rb") > count("_spec.rb"):
        return "the project's specs are minitest's"  # tried the other way, see proofs.test_command
    if not _ask("bundle", "-v"):
        return "Bundler is not installed"
    at, *reads = _ask("ruby", "-e", "puts RbConfig::CONFIG['bindir'], RbConfig::CONFIG['prefix'], Gem.path").split("\n")
    own = os.path.join(root, top, "vendor/bundle")
    env = {"BUNDLE_FROZEN": "true", "PATH": at + ":" + SB.env()["PATH"], **({"BUNDLE_PATH": own} if os.path.isdir(own) else {})}
    return Plan("cd ./%s && bundle exec rspec --no-color --format json --out {tmp}/r.json %s" % (top or ".", os.path.relpath(path, top or ".")),
                "r.json", r"An error occurred while loading (\S+?)\.?(?:\s|$)", r"(\S+\.rb):(\d+)", reads=(*reads, own), env=env, bring=("Gemfile.lock",))


def _jvm():
    """The Java this machine uses, or "". Its own program knows best: `java` can be a link or a script."""
    return next(iter(re.findall(r"(?m)^\s*java\.home = (.+)$", subprocess.run(
        [shutil.which("java") or "/-", "-XshowSettings:properties", "-version"], capture_output=True, text=True, cwd="/").stderr)), "") if shutil.which("java") else ""


JVM_FRAME = r"at (?:app//)?(?!app//|org\.(?:junit|opentest4j|assertj|hamcrest|mockito|testng)\.|com\.google\.common\.truth\.|java\.|java\.base/|jdk\.|sun\.|kotlin\.)[^\s(]+\((\w+\.(?:java|kt)):(\d+)\)"
JVM_BROKE = r"(?m)^(?:\[ERROR\] |e: )?(?:file://)?(/\S+?\.(?:java|kt)):\[?\d+(?:[,:]\d+|: error)"

CS_BROKE = r"(?m)^\s*(/[^\n(]+?\.cs)\(\d+,\d+\): error"
CS_FRAME = r" in (/(?!_/)[^\n:]+\.cs):line (\d+)"  # /_/: a package's own code


def _maven(root, top, path):
    java, mvn = _jvm(), os.path.realpath(shutil.which("mvn") or "/-")
    if not java or not re.match(r"Apache Maven (3\.9|[4-9])", re.sub(r"\x1b\[[0-9;]*m", "", _ask("mvn", "-v"))):
        return "Maven 3.9 or newer and Java are not installed"
    parts = top.split("/") if top else []
    start = next(x for x in ["/".join(parts[:k]) for k in range(len(parts) + 1)] if os.path.isfile(os.path.join(root, x, "pom.xml")))  # the topmost: it knows the others
    # with settings of our own: Maven's can hold passwords, and are hidden
    go = "cd ./%s && mkdir -p .witness && echo '<settings/>' > .witness/s.xml && %s -gs .witness/s.xml -s .witness/s.xml -o -B -ntp -Dstyle.color=never -Dmaven.repo.local=\"$PWD/.witness/m2\" -Dmaven.repo.local.tail=%s/.m2/repository %s" % (
        start or ".", mvn, HOME, "-pl ./%s -am " % os.path.relpath(top, start or ".") if top != start else "")
    return Plan(go + "test -Dtest=%s -Dsurefire.failIfNoSpecifiedTests=false" % _stem(path), "%s/target/surefire-reports/TEST-*%s.xml" % (top or ".", _stem(path)), JVM_BROKE,
                JVM_FRAME, go + "test-compile", (java, os.path.dirname(os.path.dirname(mvn)), HOME + "/.m2/repository"),
                {"JAVA_HOME": java, "JAVA_TOOL_OPTIONS": "-Duser.home={tmp}/home -Djava.io.tmpdir={tmp} -Xmx1500m"})


def _dotnet(root, top, path):
    import pwd  # not on Windows
    exe, packages = os.path.realpath(shutil.which("dotnet") or "/-"), os.environ.get("NUGET_PACKAGES") or HOME + "/.nuget/packages"
    if not _ask("dotnet", "--version"):
        return "the .NET SDK is not installed"
    projects = glob.glob(os.path.join(glob.escape(os.path.join(root, top)), "*.csproj"))
    if len(projects) > 1:
        return "the test's folder has more than one project"
    own, locks = shlex.quote("./" + os.path.relpath(projects[0], root)), pwd.getpwuid(os.getuid()).pw_dir + "/.dotnet/corefx"
    several = re.search(r"<TargetFrameworks>(.*?)</", C.read_text(projects[0]) or "")
    here = set(re.findall(r"Microsoft\.NETCore\.App (\d+\.\d+)\.", _ask("dotnet", "--list-runtimes")))
    fits = max((x for x in re.findall(r"\bnet(\d+\.\d+)(?=;|$)", several.group(1)) if x in here), key=float, default="") if several else ""
    if several and not fits:
        return "no .NET version this project's tests are for is installed"
    # the last setting below: .NET keeps the code it compiles in a file larger than the sandbox lets a run write
    go = "%s%s -p:TreatWarningsAsErrors=false -p:RunAnalyzers=false -p:NuGetAudit=false -clp:ErrorsOnly --disable-build-servers" % (own, " -f net" + fits if fits else "")
    return Plan("dotnet test %s --no-restore --filter 'FullyQualifiedName~%s.' --logger 'trx;LogFileName=r.trx' --results-directory {tmp}" % (go, _stem(path)), "r.trx",
                CS_BROKE, CS_FRAME, "find . -name '*.csproj' -printf '%h/obj\\0' | xargs -0 rm -rf -- && dotnet build " + go,  # nothing is taken from an obj that came with the change
                (os.path.dirname(exe), packages),
                {"NUGET_PACKAGES": packages, "DOTNET_ROOT": os.path.dirname(exe), "PATH": os.path.dirname(exe) + ":" + SB.env()["PATH"], "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1", "MSBUILDDISABLENODEREUSE": "1",
                 "DOTNET_EnableWriteXorExecute": "0"},
                ("/tmp", locks) if os.path.isdir(locks) or not exe.startswith(os.path.dirname(locks) + "/") else ("/tmp",))  # certificates with their keys stand there too


# by the code's file ending: the file that marks the project's folder, its entry, how a test's file is named beside its example ("%s": the
# code's own name; a folder of its own when it stands beside the code), and what the test's writer is told
LANGS = {
    ".rs": (("Cargo.toml",), _cargo, "%s_witness.rs", "Write a Rust file with `use super::*;` first and one `#[test]` function. It is compiled as a private module of the file it "
            "tests, so it sees what is private there, also that file's own `use` lines. The check that decides is an assert! or assert_eq!, with its own line."),
    ".php": (("composer.json",), _phpunit, "WitnessTest.php", "Write one test in the style of the example, for the runner it uses. A class must be called WitnessTest."),
    ".java": (("pom.xml",), _maven, "WitnessTest.java", "Write one JUnit test, in the package and with the imports of the example. The class is called WitnessTest."),
    ".cs": (("*.csproj",), _dotnet, "WitnessTest.cs", "Write one test in a class of its own, called WitnessTest, in the namespace and with the test framework and the `using` lines of the example."),
    ".rb": ((".rspec", "spec/spec_helper.rb"), _rspec, "witness_spec.rb", "Write one rspec example in the style of the example file.")}


def _stem(path):
    return os.path.basename(path).rpartition(".")[0]


def _mod(path):
    return re.sub(r"\W", "_", _stem(path))


@functools.lru_cache(None)
def plan(root, path):
    """(Plan, the project's folder) for a test at path, or (why there is none, None)."""
    marks, make, _, _ = LANGS.get(os.path.splitext(path)[1]) or ((), None, None, None)
    top = os.path.dirname(path)
    while marks and not any(glob.glob(os.path.join(glob.escape(os.path.join(root, top)), m)) for m in marks):
        if not top:
            marks = ()
        top = os.path.dirname(top)
    if not marks:
        return "", None
    if SB.kind() != "bwrap":  # each run needs its copy at the side's own path
        return "tests in this language need bubblewrap on Linux, and do not run in a container of your own", None
    p = make(root, top, path)
    return (p, None) if isinstance(p, str) else (p, top)


def test_path(code, example):
    """Where the new test for this code file stands."""
    name = LANGS[os.path.splitext(code)[1]][2]
    beside = re.sub(r"(^|/)src/bin/(?=[^/]+$)", r"\1witness/", code)  # each file in src/bin is a program to cargo, a test's too
    return os.path.join(os.path.dirname(beside), name % _stem(code)) if "%s" in name else os.path.join(os.path.dirname(example or ""), name)


SIDES = {}
LOCKS = {}


def _side(side, root, p, top, test):
    """A copy of this side's code, compiled once. (its folder, what the compiler said if it failed)"""
    key = side, top, p.warm
    with LOCKS.setdefault(key, threading.Lock()):  # a test waits until the build that began while the reviewer read is done
        return SIDES.get(key) or _built(key, side, root, p, top, test)


def _built(key, side, root, p, top, test):
    if key not in SIDES:
        here = tempfile.mkdtemp(prefix="witness-built-", dir=SB.scratch())
        own = T.copy(side, os.path.join(here, "w"), leave=[test])
        for x in p.bring:
            at, to = os.path.join(root, top, x), os.path.join(own, top, x)
            if os.path.isfile(at) and not os.path.lexists(to) and os.path.isdir(os.path.dirname(to)):
                T.put(own, os.path.join(top, x), C.read_text(at) or "")
        SIDES[key] = own, ""
        if p.warm:
            code, out = _box(side, root, p, top, own, p.warm, 420)[:2]
            SIDES[key] = own, "" if code == 0 else out[-3000:] or "it did not end in time"
    return SIDES[key]


def _box(side, root, p, top, own, cmd, seconds, report=""):
    """One command with `own` standing, writable, where the side's folder is: (exit code, what it printed, its report)."""
    with SB.Box() as b:
        fill = lambda s: s.replace("{tmp}", b.out)
        over = [*((tempfile.mkdtemp(dir=b.top), x, True) for x in p.empty), (own, side, True)]  # in this order: the side can stand in /tmp
        for x in p.bring:
            at = os.path.join(root, top, x)
            if os.path.isdir(at) and not os.path.islink(at) and SB.safe_reads([at]) and not C.names(root, "ls-files", "--", os.path.join(top, x) + "/", may_fail=True):
                os.makedirs(os.path.join(own, top, x), exist_ok=True)
                over.append((at, os.path.join(side, top, x), False))  # mounted, not linked: a link leads back to the new code
        code, out, err = b.run(["/bin/sh", "-c", fill(cmd)], side, seconds, sorted(SB.safe_reads(d for d in p.reads if d and os.path.isdir(d))),
                               {k: fill(v) for k, v in p.env.items()}, True, over)
        text = None
        if report:
            text = b.took(report) if "/" not in report else next((T.take(os.path.dirname(f), os.path.basename(f)) for f in glob.glob(os.path.join(glob.escape(own), report))), None)
        return code, out + err, text


def run(side, root, path, seconds=120):
    """'pass', 'fail' or 'error' for the test at path in this side's folder, and its output in one form for all languages: see `failures`."""
    p, top = plan(root, path)
    own, broken = _side(side, root, p, top, path)
    if broken:
        return "error", "%s\n%s" % (CANT, broken)
    here = tempfile.mkdtemp(prefix="witness-run-", dir=SB.scratch())
    try:
        mine = os.path.join(here, "w")
        subprocess.run(["cp", "-a", "--reflink=auto", own, mine], check=True)
        T.put(mine, path, T.take(os.path.join(side, os.path.dirname(path)), os.path.basename(path)) or "")
        if path.endswith("_witness.rs"):  # a module of the file it tests
            code = re.sub(r"(^|/)witness/(?=[^/]+$)", r"\1src/bin/", path[:-len("_witness.rs")]) + ".rs"
            was = T.take(os.path.join(mine, os.path.dirname(code)), os.path.basename(code))
            if was is None:
                return "error", BROKE
            T.put(mine, code, was + "\n#[cfg(test)]\n#[path = \"%s\"]\nmod %s;\n" % (os.path.relpath(path, os.path.dirname(code)), _mod(path)))
        code, out, report = _box(side, root, p, top, mine, p.cmd, seconds, p.report)
    finally:
        shutil.rmtree(here, ignore_errors=True)
    out = re.sub(r"\x1b\[[0-9;]*m", "", out)
    if code is None:
        return "fail", HANGS % seconds
    ran, bad = _read(p, report, out)
    if bad:
        short = lambda x: x if len(x) < 2600 else x[:1700] + "\n...\n" + x[-800:]
        return "fail", "\n".join("%s%s\n%s\n%s" % (FAILED, exc, short(text), END) for exc, text in bad)
    if ran and (p.report or code == 0):  # a report is written when the runner is through: a coverage goal missed, a warning say nothing about the test
        return "pass", "%d passed" % ran
    files = re.findall(p.broke, out)
    why = re.search(r"(?m)^(?:\[ERROR\]|\w*[Ee]rror:|> (?=Could not)|PHP Fatal error:)\s*(.+)", out)
    return "error", "%s\n%s" % (BROKE if any(f.endswith(path) or path.endswith(f) for f in files) else CANT if files else
                               "no test ran" + (": " + C.clip(why.group(1), 200) if why else ""), out[-6000:])


def _cs_error(said):
    """The exception's name, or AssertionError: xUnit, NUnit and MSTest name an exception's class only when it isn't their own check's."""
    name = re.match(r"(?:Test method \S+ threw exception:\s*)?(?:[\w`+]+\.)*(\w+Exception) ?:", said.strip())
    return name.group(1) if name and not re.match(r"Xunit|Assert|ShouldAssert", name.group(1)) else "AssertionError"


def _read(p, report, out):
    """(how many tests ran, [(the error's name, its text)] of those that failed)."""
    if not p.report:  # Rust's own runner has no other form that is stable
        parts = re.split(r"(?m)^---- (?=\S+ stdout ----$)", out.partition("\nfailures:\n")[2])[1:]
        name = lambda t: "AssertionError" if re.search(r"panicked at ([^\n]*_witness\.rs:[^\n]*\n(?!\s*called `)|[^\n]*\n\s*(assertion|.*left.*right))", t) else "panic"
        return sum(map(int, re.findall(r"(?m)^test result: .*?(\d+) passed", out))) + len(parts), [(name(t), t.split("\nfailures:\n")[0].strip()) for t in parts]
    if not report or "<!DOCTYPE" in report or "<!ENTITY" in report:
        return 0, []
    try:
        if p.report.endswith(".json"):
            j = json.loads(report)
            last = lambda e: str(e.get("class")).split("::")[-1]
            return sum(x["status"] in ("passed", "failed") for x in j["examples"]) if not j["summary"].get("errors_outside_of_examples_count") else 0, [("AssertionError" if last(x["exception"]).startswith(("ExpectationNotMet", "MultipleExpectations")) else last(x["exception"]), "%s: %s\n%s" % (
                last(x["exception"]), x["exception"]["message"], "\n".join(x["exception"].get("backtrace") or []))) for x in j["examples"] if x["status"] == "failed"]
        if p.report.endswith(".trx"):  # it tells no failed check from a crash: a crash's text begins with the exception's name
            ns = "{http://microsoft.com/schemas/VisualStudio/TeamTest/2010}"
            ends = [(x.get("outcome"), x.findtext(".//%sMessage" % ns) or "", x.findtext(".//%sStackTrace" % ns) or "") for x in ET.fromstring(report).iter(ns + "UnitTestResult")]
            return sum(e in ("Passed", "Failed") for e, _, _ in ends), [(_cs_error(said), said + "\n" + at) for e, said, at in ends if e == "Failed"]
        cases = list(ET.fromstring(report).iter("testcase"))
        said = [(kind, x) for c in cases for kind in ("failure", "error") for x in c.findall(kind)]
        check = lambda kind, x: "AssertionError" if kind == "failure" else str(x.get("type")).split(".")[-1].split("\\")[-1]
        return sum(c.find("skipped") is None for c in cases), [(check(k, x), ((x.get("message") or "") + "\n" + (x.text or "")).strip()) for k, x in said]
    except (ET.ParseError, ValueError, KeyError, TypeError, AttributeError):
        return 0, []


def failures(out, path):
    """proofs._failures for these languages: [(frames innermost first, the error's name, text)]."""
    frame = {".rs": r"(?m)(?:panicked at|^\s+at) (\S{1,400}?):(\d+):\d+", ".php": r"(?<![^\s(])(\S{1,400}?\.php):(\d+)", ".rb": r"(?<![^\s\[])(\S{1,400}?\.rb):(\d+)", ".cs": CS_FRAME}.get(os.path.splitext(path)[1], JVM_FRAME)
    own = lambda f: not re.search(r"/vendor/|/ruby/[\d.]+/gems/|^/rustc/|/registry/src/|/rustlib/", f)
    return [([(re.sub(r"^\./", "", f), int(n)) for f, n in (list(filter(None, x))[:2] for x in re.findall(frame, text)) if own(f)], exc, text)
            for exc, text in re.findall(r"(?ms)^%s(\S*)\n(.*?)\n%s$" % (FAILED, END), out)]


# a call the old code can't take, in languages that find out only when it runs
MISSING = re.compile(r"Call to undefined (method|function)|Class \"[^\"]+\" not found|Unknown named parameter|ArgumentCountError|"
                     r"(NoMethodError|NameError): .*(undefined (local variable or )?method|uninitialized constant)|ArgumentError: .*(wrong number of arguments|unknown keyword)")


def saw(out, path):
    """What the failing check saw, in one line, for the comment."""
    text = next((t for _, _, t in failures(out, path)), "")
    if re.search(r"attempt to .* with overflow", text):
        return next(x.strip() for x in text.splitlines() if "with overflow" in x) + " (in a debug build, which tests are; a release build wraps the number)"
    fell = re.search(r"panicked at [^\n]*\n(?!\s*assertion|[^\n]*\n?\s*left:)\s*([^\n]+)", text)  # Rust says why on the next line
    if fell:
        return "panicked: " + fell.group(1)
    sides = re.search(r"(?m)^\s*left: (.+)\n\s*right: (.+)", text)  # Rust: in the order the test wrote them
    if sides:
        return "left: %s, right: %s" % sides.groups()
    got = re.search(r"(?m)^-(?!-)(.*)\n\+(?!\+)(.*)", text) or re.search(r"(?mi)^\s*expected:? *(.+)\n\s*(?:got|but was|actual):? *(.+)", text)
    lines = [re.sub(r"^.*?(?=Failed asserting)", "", x.strip()) for x in text.splitlines() if x.strip() and not re.match(r"\s*[\w\\]+(::\w+)+\s*$", x)]  # not the test's name
    return "expected: %s, got: %s" % got.groups() if got else next((x for x in lines if re.search(r"expected|assert|Error|Exception|panicked", x, re.I)), lines[0] if lines else "")
