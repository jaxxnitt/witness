"""Language table: file extension -> tree-sitter grammar, plus the node types the block view needs.

Node-type sets are shared across grammars (most tree-sitter grammars use the same names for the same
constructs), so a language only needs its own entry when it differs.
"""
import os
import sys
import re

EXT = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".scala": "scala",
    ".go": "go", ".rs": "rust", ".cs": "csharp", ".php": "php", ".rb": "ruby",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".swift": "swift", ".dart": "dart", ".ex": "elixir", ".exs": "elixir", ".lua": "lua",
    ".sh": "bash", ".bash": "bash", ".zsh": "bash",
}

DISPLAY = {
    "python": "Python", "javascript": "JavaScript", "typescript": "TypeScript", "tsx": "TypeScript (TSX)",
    "java": "Java", "kotlin": "Kotlin", "scala": "Scala", "go": "Go", "rust": "Rust", "csharp": "C#",
    "php": "PHP", "ruby": "Ruby", "c": "C", "cpp": "C++", "swift": "Swift", "dart": "Dart",
    "elixir": "Elixir", "lua": "Lua", "bash": "Shell",
}

_parsers = {}


def language_of(path):
    return EXT.get(os.path.splitext(path)[1].lower())


GRAMMARS_EXPECTED = {"python", "javascript", "typescript", "tsx", "java", "kotlin", "go", "rust", "csharp"}


def parser_for(lang):
    """A tree-sitter parser, or None if the grammar is unavailable (the file then gets layer-T checks only)."""
    if lang in _parsers:
        return _parsers[lang]
    p, err = None, None
    try:
        import tree_sitter_language_pack as pack
        for name in (lang, {"csharp": "c_sharp"}.get(lang, lang)):
            try:
                p = pack.get_parser(name)
                break
            except Exception as e:  # noqa: BLE001 - parser loading differs by tree-sitter version; the first error is kept and raised later
                err = err or e
    except ImportError:
        p = None
        if not _parsers.get("_warned"):  # without the parser package every file gets line-level checks only
            _parsers["_warned"] = True
            print("witness: tree-sitter-language-pack is not installed in this Python (%s), so no file is parsed: "
                  "no functions, callers or behaviour diff. Install Witness's requirements or run the Python it is "
                  "installed in." % sys.executable, file=sys.stderr)
    if p is None and err is not None and lang in GRAMMARS_EXPECTED:
        # a grammar that should be there and isn't: say so, or the file quietly gets weaker checks
        print("witness: no %s parser (%s); %s files get line-level checks only" % (lang, err, lang), file=sys.stderr)
    _parsers[lang] = p
    return p


# ---- node types ---------------------------------------------------------------------------

FUNCTIONS = {
    "function_definition", "function_declaration", "function_item", "method_definition", "method_declaration",
    "constructor_declaration", "generator_function_declaration", "method", "singleton_method",
    "local_function_statement", "function_signature_item", "func_literal", "secondary_constructor",
    "init_declaration", "deinit_declaration", "compact_constructor_declaration",
}
# arrow functions / function expressions count when they are bound to a name
ANON_FUNCTIONS = {"arrow_function", "function_expression", "function", "lambda", "closure_expression"}

CLASSES = {
    "class_definition", "class_declaration", "interface_declaration", "enum_declaration", "record_declaration",
    "struct_item", "enum_item", "trait_item", "impl_item", "mod_item", "type_declaration", "object_declaration",
    "class", "module", "struct_declaration", "protocol_declaration", "extension_declaration", "trait_declaration",
    "abstract_class_declaration", "annotation_type_declaration", "class_specifier", "struct_specifier",
    "namespace_definition", "type_alias_declaration",
}

IFS = {"if_statement", "if_expression", "if", "unless", "elif_clause", "if_let_expression", "guard_statement"}
LOOPS = {
    "for_statement", "for_in_statement", "for_of_statement", "enhanced_for_statement", "while_statement",
    "do_statement", "for_expression", "while_expression", "loop_expression", "foreach_statement",
    "for_range_loop", "while", "until", "for", "repeat_while_statement", "range_based_for_statement",
}
TRIES = {"try_statement", "try_expression", "begin", "try_with_resources_statement", "do_statement_swift"}
CATCHES = {"catch_clause", "except_clause", "rescue", "catch_block", "except_group_clause"}
FINALLY = {"finally_clause", "ensure", "finally_block"}
RETURNS = {"return_statement", "return_expression", "return"}
THROWS = {"throw_statement", "raise_statement", "throw_expression", "panic"}
SWITCHES = {
    "switch_statement", "switch_expression", "match_expression", "match_statement", "when_expression",
    "expression_switch_statement", "type_switch_statement", "case", "select_statement",
}
WITH = {"with_statement", "using_statement", "synchronized_statement", "defer_statement", "lock_statement"}

COMPOUND = IFS | LOOPS | TRIES | SWITCHES | WITH
CALLS = {
    "call_expression", "call", "method_invocation", "invocation_expression", "function_call_expression",
    "member_call_expression", "scoped_call_expression", "macro_invocation", "object_creation_expression",
    "new_expression", "method_call_expression",
}
IMPORTS = {
    "import_statement", "import_from_statement", "import_declaration", "use_declaration", "using_directive",
    "namespace_use_declaration", "import_header", "preproc_include",
}
COMMENTS = {"comment", "line_comment", "block_comment", "doc_comment"}
STRINGS = {
    "string", "string_literal", "interpreted_string_literal", "raw_string_literal", "template_string",
    "string_content", "character_literal", "encapsed_string",
}
NUMBERS = {"integer", "float", "number", "integer_literal", "decimal_integer_literal", "float_literal",
           "int_literal", "real_literal", "decimal_floating_point_literal", "number_literal"}

# ---- tests ---------------------------------------------------------------------------------

TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec|specs|testing)/|(^|/)test_[^/]+\.py$|_test\.(py|go|rb|exs?|dart|c|cc|cpp|cxx)$|_unittest\.(c|cc|cpp|cxx)$|"
    r"\.(test|spec)\.[cm]?[jt]sx?$|(Test|Tests|IT|Spec)\.(java|kt|scala|cs|swift|php)$|_spec\.rb$|Tests?\.cs$"
)


def is_test_path(path):
    return bool(TEST_PATH.search(path.replace(os.sep, "/")))


ASSERT_CALL = re.compile(
    r"^(assert\w*|self\.assert\w+|\w+\.assert\w+|expect(Status|Body|Header|Cookie|Next|Error|Complete)?|expect\.\w+|should\w*|t\.(Error|Errorf|Fatal|Fatalf|Fail|FailNow)|"
    r"require\.\w+|assert\.\w+|XCTAssert\w*|assert_eq|assert_ne|assert|debug_assert\w*|verify|then|"
    r"Assert\.\w+|Assertions\.\w+|assertThat|pytest\.raises|self\.fail)$"
)
# loose assertions: they pass for almost any value
LOOSE_ASSERT = re.compile(
    r"\b(assertNotNull|assertIsNotNone|toBeTruthy|toBeDefined|not\.toBeNull|assert\s+True\b|assertTrue\(\s*true\s*\)|"
    r"expect\(\s*true\s*\)|toBeGreaterThanOrEqual\(\s*0\s*\)|assert\s+[\w.\[\]()'\"]+\s+is\s+not\s+None\s*$|assert_ok|isNotNull\(\)|"
    r"assert\s+[\w.\[\]()'\"]+\s*>=\s*0\s*$|assert\s+len\(.+\)\s*(>\s*0|>=\s*1|!=\s*0)\s*$|assert\s+isinstance\()"
)

JS_TEST_FN = {"it", "test", "specify"}
SKIP_MARKER = re.compile(
    r"(@Ignore\b|@Disabled\b|@pytest\.mark\.(skip|xfail)|@unittest\.skip|\b(it|test|describe|context)\.(skip|todo)\s*\(|"
    r"\bx(it|describe|test|context)\s*\(|\bt\.Skip(Now|f)?\s*\(|#\[ignore\]|"
    r'(?:^|\n)\s*pending\s*\(\s*(?:[\'"`][^\'"`\n]*[\'"`])?\s*\)\s*;?\s*(?=\n|$)|'
    r"\bskip\s*\(\s*['\"]|"
    r"\[Ignore\]|\[Fact\s*\(\s*Skip\s*=|@Tag\(\"slow\"\)|markTestSkipped|self\.skipTest|pytest\.skip\s*\()"
)

TEST_CONFIG = re.compile(
    r"(^|/)(jest|vitest|karma|playwright|cypress|mocha|ava|babel)\.config\.[\w.]+$|(^|/)\.mocharc|(^|/)pytest\.ini$|"
    r"(^|/)tox\.ini$|(^|/)setup\.cfg$|(^|/)\.coveragerc$|(^|/)codecov\.ya?ml$|(^|/)phpunit\.xml(\.dist)?$|"
    r"(^|/)\.github/workflows/[^/]+\.ya?ml$|(^|/)\.gitlab-ci\.yml$|(^|/)Jenkinsfile$|(^|/)\.circleci/|"
    r"(^|/)(build\.gradle(\.kts)?|pom\.xml)$|(^|/)Makefile$|(^|/)test\.sh$|(^|/)run[-_]tests?\.sh$|(^|/)conftest\.py$"
)
TEST_RUNNER_CONFIG = re.compile(
    r"(^|/)(jest|vitest|karma|playwright|cypress|mocha|ava)\.config\.[\w.]+$|(^|/)\.mocharc|(^|/)pytest\.ini$|(^|/)tox\.ini$|"
    r"(^|/)\.coveragerc$|(^|/)codecov\.ya?ml$|(^|/)phpunit\.xml(\.dist)?$|(^|/)test\.sh$|(^|/)run[-_]tests?\.sh$")
WEAKEN_TESTS = re.compile(
    r"(--passWithNoTests|continue-on-error:\s*true|\|\|\s*true\b|testPathIgnorePatterns|coveragePathIgnorePatterns|"
    r"--ignore[= ]|-k\s+['\"]?not\b|skipTests|maven\.test\.skip|-DskipTests|-x\s+test\b|fail_under|"
    r"coverageThreshold|--deselect|exclude\s*[:=]|testIgnore|allow_failure:\s*true|--no-verify|bail\s*:\s*false|"
    r"SKIP_TESTS|--forceExit|\.outcome\s*=\s*['\"]passed|\bitems\[:\]\s*=|def pytest_ignore_collect|os\._exit\(|passWithNoTests\s*:\s*true|--testTimeout|\bcollect_ignore(_glob)?\s*[+=]|pytest\.skip\(.*allow_module_level)"
)
