"""How a codebase is built, read from its code: no AI.

High level: the main parts of the code and how they depend on each other (in layers), where it starts
(routes, main functions, command lines), how a request travels through the parts, the data it works with,
what it talks to outside itself (database, network, files, messages, config) and what it is built on.

Low level, for each file: what it is for, its public parts, its classes and what they extend, what it talks
to, shared state, how often it changes and how much of it tests reach.

Reading notes: the parts of a language that are easy to misread, found where they appear in each file.

Every fact comes from patterns in the code, so each one points at lines you can check.
"""
import json
import os
import re
import subprocess
from collections import defaultdict, deque

from . import codemap as C

# ---- what a line talks to ----------------------------------------------------------------------

IO = [
    ("database", re.compile(
        r"cursor\.execute|\bsession\.(query|add|commit|execute)\b|\.objects\.(filter|get|all|create|exclude)\b|"
        r"\b(SELECT\s+[\w*]|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b|\bdb\.(Query|Exec|QueryRow|Begin)\b|"
        r"sql\.Open\(|EntityManager|JdbcTemplate|\.findBy\w*\(|\.findAll\(|\.saveAndFlush\(|mongoose\.|"
        r"\.aggregate\(\[|\bDbContext\b|SaveChanges(Async)?\(|\bredis\.|\bprisma\.|\.collection\(['\"]|"
        r"sqlalchemy|psycopg|pymongo|\bgorm\.|\.Preload\(")),
    ("network", re.compile(
        r"\brequests\.(get|post|put|delete|patch|request|Session)\b|\bhttpx\.|urllib\.request|\bfetch\(|\baxios\b|"
        r"http\.(Get|Post|NewRequest|DefaultClient)\b|\bHttpClient\b|RestTemplate|WebClient|grpc\.(Dial|NewClient)|"
        r"\.newCall\(|OkHttpClient|\baiohttp\.|FeignClient|\bsuperagent\b|got\(|http\.request\(")),
    ("files", re.compile(
        r"(?<![\w.])open\([^)]*['\"][rwab+]{1,3}['\"]|\bfs\.(read|write|append|mkdir|unlink|createReadStream|"
        r"createWriteStream)\w*|os\.(Open|Create|ReadFile|WriteFile|Remove|MkdirAll)\b|Files\.(read|write|newBuffered|"
        r"copy|delete|lines)\w*|File(Input|Output)Stream|File\.(Read|Write|Open|Delete)\w*|ioutil\.|shutil\.|"
        r"Path\([^)]*\)\.(read|write)_")),
    ("messages", re.compile(
        r"\bkafka|\bKafka|\brabbit|\bRabbit|\bamqp|\bsqs\b|\bSQS\b|\bpubsub\b|PubSub|\bnats\.|convertAndSend|"
        r"basic_publish|\bIEventBus\b|\bPublishAsync\(|@\w*Listener\b|\bcelery\b|\.delay\(")),
    ("processes", re.compile(
        r"\bsubprocess\.|exec\.Command|child_process|Runtime\.getRuntime\(\)\.exec|Process\.Start|ProcessBuilder|"
        r"os\.system\(")),
]
ENV = re.compile(
    r"os\.environ(?:\.get)?\(?\[?\s*['\"]([A-Z][A-Z0-9_]+)|os\.getenv\(\s*['\"]([A-Z][A-Z0-9_]+)|"
    r"process\.env\.([A-Z][A-Z0-9_]+)|process\.env\[['\"]([A-Z][A-Z0-9_]+)|os\.(?:Getenv|LookupEnv)\(\"([A-Z][A-Z0-9_]+)|"
    r"System\.getenv\(\"([A-Z][A-Z0-9_]+)|GetEnvironmentVariable\(\"([A-Z][A-Z0-9_]+)|@Value\(\"\$\{([\w.\-]+)|"
    r"env::var\(\"([A-Z][A-Z0-9_]+)")
SPRING_REPO = re.compile(r"extends\s+(Jpa|Crud|PagingAndSorting|Mongo|Reactive\w*|ListCrud)?Repository\s*<|@Repository\b")
COMMENT = ("//", "#", "*", "/*", "--", "<!--")

# ---- where a program starts --------------------------------------------------------------------

MAINS = [
    ({"python"}, re.compile(r"^if\s+__name__\s*==\s*['\"]__main__['\"]", re.M), "runs as a script"),
    ({"python"}, re.compile(r"@click\.(command|group)|argparse\.ArgumentParser\(|typer\.Typer\(", re.M), "command line"),
    ({"go"}, re.compile(r"^func main\(\)", re.M), "program start"),
    ({"java", "kotlin", "scala"}, re.compile(r"public\s+static\s+void\s+main\s*\(|^fun main\(", re.M), "program start"),
    ({"java", "kotlin"}, re.compile(r"@SpringBootApplication", re.M), "Spring Boot application"),
    ({"java", "kotlin"}, re.compile(r"@Scheduled\(", re.M), "runs on a schedule"),
    ({"csharp"}, re.compile(r"static\s+(?:async\s+)?\w+\s+Main\s*\(|WebApplication\.CreateBuilder", re.M), "program start"),
    ({"rust"}, re.compile(r"^(?:async\s+)?fn main\(\)", re.M), "program start"),
    ({"javascript", "typescript", "tsx"}, re.compile(r"\.listen\(\s*[\w.]*(?:port|PORT|\d)", re.M), "starts a web server"),
    ({"javascript", "typescript"}, re.compile(r"NestFactory\.create\(", re.M), "Nest application"),
]

# ---- names that say what a folder is for -------------------------------------------------------

ROLE_WORDS = [
    ({"api", "web", "http", "controller", "controllers", "routes", "router", "routers", "handlers", "handler", "views",
      "endpoints", "rest", "server", "grpc", "resources"}, "takes requests from outside"),
    ({"service", "services", "core", "domain", "usecase", "usecases", "logic", "business", "app", "engine"},
     "the main logic"),
    ({"model", "models", "entity", "entities", "schema", "schemas", "dto", "dtos", "types", "domain_models"},
     "the shapes of the data"),
    ({"repo", "repos", "repository", "repositories", "dao", "db", "database", "store", "stores", "storage",
      "persistence", "migrations", "data"}, "stores and loads data"),
    ({"ui", "components", "pages", "frontend", "client", "static", "public", "templates", "views", "screens",
      "widgets", "web-ui", "webapp"}, "what the user sees"),
    ({"util", "utils", "common", "shared", "lib", "libs", "helpers", "pkg", "internal", "support", "tools"},
     "helpers used by other parts"),
    ({"config", "configs", "settings", "system", "conf", "setup", "infra", "infrastructure", "bootstrap"},
     "setup and configuration"),
    ({"cli", "cmd", "bin", "scripts", "commands", "management"}, "command line and scripts"),
    ({"test", "tests", "testing", "spec", "specs", "e2e", "integration"}, "tests"),
    ({"docs", "doc", "examples", "example", "samples", "demo"}, "examples and docs"),
    ({"_vendor", "vendor", "vendored", "third_party", "thirdparty", "external", "extern", "deps"},
     "outside code copied in"),
]

# ---- reading notes: language features that are easy to misread ---------------------------------
# (languages, key, pattern, title, explanation, is it a common trap, another pattern the file must also have)

PY = {"python"}
JS = {"javascript", "typescript", "tsx"}
TS = {"typescript", "tsx"}
JV = {"java"}
KT = {"kotlin"}
GO = {"go"}
CS = {"csharp"}
RS = {"rust"}
NOTES = [
    # Python
    (PY, "py-deco", r"^\s*@(?!property\b|staticmethod\b|classmethod\b|dataclass\b|abstractmethod\b|override\b)[\w.]+",
     "Decorators", "`@something` above a function wraps it in another function. Calling it runs the wrapper, which can "
     "add behaviour you won't see in the body: routing, caching, retries, permission checks.", False, None),
    (PY, "py-prop", r"^\s*@property\b", "Properties", "`obj.x` with no brackets can still run code: the method below "
     "`@property` runs every time the attribute is read.", False, None),
    (PY, "py-dataclass", r"^\s*@dataclass", "Data classes", "`@dataclass` writes `__init__`, `__eq__` and `__repr__` "
     "from the annotated fields. They exist, but you won't see them in the file.", False, None),
    (PY, "py-yield", r"\byield\b", "Generators", "A function that contains `yield` doesn't run when called. It returns a "
     "generator, and its body runs bit by bit as the result is looped over, or never if nobody loops.", True, None),
    (PY, "py-async", r"\basync\s+def\b|\bawait\b", "async / await", "`async def` returns a coroutine: nothing runs "
     "until it is awaited. A call without `await` gives a coroutine object instead of the result.", True, None),
    (PY, "py-mutdef", r"def\s+\w+\([^)]*=\s*(\[\]|\{\}|set\(\)|dict\(\)|list\(\))", "Shared default values",
     "A default like `=[]` or `={}` is created once and shared by every call, so changes to it carry over "
     "between calls.", True, None),
    (PY, "py-with", r"^\s*(async\s+)?with\s", "with blocks", "`with x:` runs x's cleanup (close a file, release a lock, "
     "commit or roll back) when the block ends, even if an error is raised.", False, None),
    (PY, "py-comp", r"\[[^\]\n]*\bfor\b[^\]\n]*\bin\b[^\]\n]*\]|\{[^}\n]*\bfor\b[^}\n]*\bin\b[^}\n]*\}",
     "Comprehensions", "`[f(x) for x in xs if c]` is a loop written in one line: it builds a list (or dict, or set) "
     "from another.", False, None),
    (PY, "py-star", r"def\s+\w+\([^)]*\*\*?\w+", "*args and **kwargs", "`*args` collects extra positional arguments "
     "and `**kwargs` extra named ones, so the full list of arguments isn't written in the signature. Look at what "
     "the function passes them on to.", False, None),
    (PY, "py-dunder", r"def\s+__(?!init__)\w+__\(", "Special methods", "Methods like `__eq__`, `__len__` or `__enter__` "
     "are run by Python for `==`, `len()` or `with`. The code that calls them never writes their name.", False, None),
    (PY, "py-global", r"^\s+(global|nonlocal)\s+\w", "global / nonlocal", "Changes a variable outside the function, so "
     "other code sees the change.", True, None),
    (PY, "py-is", r"\bis\s+(not\s+)?(-?\d|['\"])", "`is` with a value", "`is` checks that two things are the same "
     "object, not that they are equal. With numbers or strings the result depends on caching. Use `==`.", True, None),
    (PY, "py-hints", r"def\s+\w+\(.*\)\s*->|^\s*\w+\s*:\s*[A-Z][\w\[\], |]*\s*=", "Type hints are not checked",
     "`x: int` and `-> str` describe intent, but Python doesn't check them when the code runs. A wrong type only "
     "fails later, where it's used.", False, None),
    (PY, "py-broad", r"^\s*except\s*(Exception\b[^:]*)?:", "Catch-all except", "`except:` or `except Exception:` "
     "catches every error, including bugs nobody expected, so a failure can be hidden here.", True, None),
    (PY, "py-rel", r"^\s*from\s+\.+[\w.]*\s+import", "Relative imports", "`from .x import y` means x in this package; "
     "each extra dot goes up one package.", False, None),
    # JavaScript and TypeScript
    (JS, "js-this", r"\bthis\.", "`this` depends on the call", "Inside a `function`, `this` is set by how the function "
     "is called, not where it's written. Passed as a callback it can be undefined. Arrow functions `=>` keep the "
     "`this` of the code around them.", True, r"\bfunction\b"),
    (JS, "js-eq", r"[^=!<>]==[^=]|!=[^=]", "Loose equality", "`==` converts types before comparing, so `0 == ''` and "
     "`null == undefined` are true. `===` compares without converting.", True, None),
    (JS, "js-async", r"\bawait\b|\.then\(", "Promises and await", "An `async` function returns a Promise at once. Code "
     "after a call without `await` runs before the call has finished, and an error in a Promise nobody awaits is "
     "easy to lose.", True, None),
    (JS, "js-opt", r"\?\.|\?\?", "?. and ??", "`a?.b` gives undefined instead of failing when `a` is null or undefined. "
     "`x ?? y` uses y only when x is null or undefined.", False, None),
    (JS, "js-or", r"=\s*[\w.\[\]'\"]+\s*\|\|\s*[^|]", "`||` for defaults", "`x || other` replaces every falsy value, "
     "including 0, '' and false, not only missing ones. `??` replaces only null and undefined.", True, None),
    (JS, "js-destr", r"(const|let|var)\s*[\[{][^=]*[\]}]\s*=", "Destructuring", "`const {a, b} = obj` takes fields "
     "out of an object by name; `const [x, y] = list` takes items by position.", False, None),
    (JS, "js-spread", r"\.\.\.[\w(\[{]", "Spread", "`...x` copies the items of an array or the fields of an object into "
     "a new one. The copy is shallow: nested objects are still shared.", False, None),
    (JS, "js-cjs", r"\brequire\(|module\.exports|\bexports\.\w+\s*=", "CommonJS modules", "`require()` loads another "
     "file when this line runs, and `module.exports` is what this file gives to files that require it.", False, None),
    (JS, "js-default", r"^\s*export\s+default\b", "Default export", "A default export has no fixed name: each file that "
     "imports it picks its own, so searching for the name may not find every use.", False, None),
    (JS, "js-errback", r"function\s*\(\s*(err|error)\s*[,)]|\(\s*(err|error)\s*,\s*\w+\s*\)\s*=>", "Error-first callbacks",
     "In Node-style callbacks the first argument is the error. The surrounding function returns before the callback "
     "runs.", False, None),
    (JS, "js-var", r"(^|[;{(\s])var\s+\w", "`var`", "`var` belongs to the whole function, not the block it's written in, "
     "so one `var` in a loop is shared by every pass of the loop.", True, None),
    (JS, "js-on", r"\.on\(\s*['\"]\w", "Event handlers", "`x.on('event', fn)` doesn't run fn here; it runs later, each "
     "time the event happens.", False, None),
    (TS, "ts-trust", r"\w!\.|\w!\)|\bas\s+(?!const\b)[A-Z]\w*|:\s*any\b|<any>", "Type escapes", "`x!`, `as Type` and "
     "`any` tell TypeScript to trust you. Nothing checks them when the code runs.", True, None),
    (TS, "ts-generic", r"(function|class|interface|type)\s+\w+\s*<\s*[A-Z]", "Generics", "`<T>` is a type that the code "
     "using this fills in, like a parameter for types.", False, None),
    (JS, "js-deco", r"^\s*@[A-Z]\w*\(", "Decorators", "`@Something(...)` registers this class or method with a framework "
     "(routes, injection, validation). The framework calls it, so you won't find a direct call in the code.", False,
     None),
    (JS, "js-jsx", r"return\s*\(?\s*<[A-Za-z]", "JSX", "The HTML-like tags build UI elements; anything inside `{...}` is "
     "ordinary JavaScript.", False, None),
    (JS, "js-hooks", r"\buse(State|Effect|Memo|Callback|Ref|Reducer|Context)\(", "React hooks", "`useEffect` runs after "
     "the screen updates, and again when a value in its dependency list changes. A missing dependency means it "
     "keeps using an old value.", True, None),
    # Java
    (JV | KT, "jv-di", r"@(Autowired|Service|Component|Repository|Controller|RestController|Configuration|Bean|Inject)\b",
     "Spring creates these objects", "Spring builds these classes and passes them into constructors (dependency "
     "injection). You won't find `new` for them. To see which class you get, look for the one that implements "
     "the type.", False, None),
    (JV | KT, "jv-web", r"@(Get|Post|Put|Delete|Patch|Request)Mapping\b", "Web handlers", "Spring runs these methods when "
     "an HTTP request matches the path. It fills parameters from the URL (`@PathVariable`), the query "
     "(`@RequestParam`), form fields (`@ModelAttribute`) or the body (`@RequestBody`). A returned String is usually "
     "the name of a page template, not text.", False, None),
    (JV | KT, "jv-modelattr", r"^\s*@ModelAttribute\b(\([^)]*\))?\s*$", "@ModelAttribute methods run first",
     "A method marked `@ModelAttribute` runs before every request handler in this controller, and what it returns "
     "is handed to the page and to the handler. One that loads data runs a query on every request.", True, None),
    (JV | KT, "jv-initbinder", r"^\s*@InitBinder\b", "@InitBinder",
     "Runs before form fields are copied into objects. `setAllowedFields` limits which fields a request may set, so "
     "a field missing from that list is silently ignored.", True, None),
    (JV | KT, "jv-body", r"@ResponseBody\b|@RestController\b", "Returns data, not a page",
     "With `@ResponseBody` (or in a `@RestController`) the returned object is sent back as data, usually JSON, "
     "instead of being the name of a page template.", False, None),
    (JV | KT, "jv-cache", r"@Cacheable\b|@CacheEvict\b|@CachePut\b", "Cached results",
     "`@Cacheable` keeps what the method returns: later calls with the same arguments get the saved value and the "
     "method (and its query) doesn't run. Changes in the database won't show until the cache is cleared.", True,
     None),
    (JV | KT, "jv-tx", r"@Transactional\b", "@Transactional", "Runs the method inside a database transaction that is "
     "rolled back on an unchecked exception. It works through a proxy, so calling the method from inside the same "
     "class skips the transaction.", True, None),
    (JV | KT, "jv-jpa", r"@(Entity|OneToMany|ManyToOne|ManyToMany|OneToOne|Table)\b", "JPA entities", "This class is a "
     "database table. Linked objects may be loaded lazily, on first use, which can run extra queries or fail once "
     "the session has closed.", True, None),
    (JV | KT, "jv-repo", r"extends\s+(Jpa|Crud|PagingAndSorting|ListCrud)?Repository\s*<", "Spring Data repositories",
     "An interface with no code: Spring writes the queries from the method names (`findByLastName` becomes "
     "`WHERE last_name = ?`) or from `@Query`.", False, None),
    (JV, "jv-lombok", r"@(Data|Getter|Setter|Builder|RequiredArgsConstructor|AllArgsConstructor|NoArgsConstructor|"
     r"Value|ToString|EqualsAndHashCode)\b(?!\()", "Lombok", "Lombok writes getters, setters, constructors or builders "
     "when the code compiles. Other files use them, but they aren't written here.", False, r"import\s+lombok"),
    (JV, "jv-stream", r"\.stream\(\)", "Streams", "A chain like `.filter().map().collect()` runs only when the last "
     "step (`collect`, `toList`, `forEach`) is called.", False, None),
    (JV, "jv-opt", r"\bOptional<|Optional\.(of|empty|ofNullable)", "Optional", "`Optional` holds a value or nothing. "
     "`.get()` on an empty one throws; look for `orElse` or `orElseThrow`.", False, None),
    (JV, "jv-streq", r"\w\s*[!=]=\s*\"|\"\s*[!=]=\s*\w", "`==` on strings", "`==` checks that two objects are the same "
     "object. Strings need `.equals()`.", True, None),
    (JV, "jv-throws", r"\)\s*throws\s+\w", "Checked exceptions", "`throws X` means callers must catch X or declare it "
     "too, so errors travel up through the signatures.", False, None),
    (JV, "jv-valid", r"@(Valid|NotNull|NotEmpty|NotBlank|Size|Min|Max|Pattern|Email)\b", "Validation", "These rules are "
     "checked by the framework when a request is bound to the object (`@Valid`), not when the object is created.",
     False, None),
    (JV, "jv-twr", r"try\s*\(", "try-with-resources", "Everything opened in `try (...)` is closed automatically when "
     "the block ends.", False, None),
    (JV, "jv-record", r"\brecord\s+\w+\s*\(", "Records", "A record is an immutable data class. Its constructor, "
     "accessors (`name()`, not `getName()`), equals and hashCode are generated.", False, None),
    (JV | KT, "jv-conc", r"\bsynchronized\b|\bvolatile\b|ExecutorService|CompletableFuture|@Async\b", "Threads",
     "This code runs on more than one thread. Shared fields need locking, and the order things happen in can "
     "change from run to run.", True, None),
    # Kotlin
    (KT, "kt-null", r"!!", "`!!`", "`x!!` throws if x is null. It tells the compiler not to worry.", True, None),
    (KT, "kt-safe", r"\?\.|\?:", "Null-safe calls", "`a?.b` is null when a is null; `x ?: y` uses y when x is null.",
     False, None),
    (KT, "kt-data", r"\bdata\s+class\b", "Data classes", "`equals`, `hashCode`, `toString` and `copy` are generated from "
     "the constructor's properties.", False, None),
    (KT, "kt-suspend", r"\bsuspend\s+fun\b", "Coroutines", "A `suspend fun` can pause and resume without blocking a "
     "thread. It can only be called from another suspend function or a coroutine.", False, None),
    (KT, "kt-lateinit", r"\blateinit\b|by\s+lazy\b", "Late values", "`lateinit` is set after construction, and reading "
     "it before then throws. `by lazy` is worked out the first time it is read.", True, None),
    (KT, "kt-companion", r"\bcompanion\s+object\b", "Companion objects", "Kotlin has no `static`; members of the "
     "companion object play that role.", False, None),
    # Go
    (GO, "go-err", r"if\s+err\s*!=\s*nil", "Errors are values", "Go functions return `(result, err)` and each caller "
     "checks `if err != nil`. Nothing is thrown, so an `err` that isn't checked is ignored.", False, None),
    (GO, "go-defer", r"^\s*defer\s", "defer", "`defer f()` runs f when the surrounding function returns, the last "
     "deferred call first. In a loop, every deferred call waits until the whole function ends.", True, None),
    (GO, "go-go", r"(^|\s)go\s+(func\b|[\w.]+\()", "Goroutines", "`go f()` starts f running alongside and doesn't wait "
     "for it. Variables both sides use need a mutex or a channel.", True, None),
    (GO, "go-chan", r"<-\s*\w|\w\s*<-|\bchan\b", "Channels", "`ch <- v` sends and `<-ch` receives; each waits until the "
     "other side is ready, unless the channel has a buffer.", False, None),
    (GO, "go-select", r"^\s*select\s*\{", "select", "Waits on several channels at once and runs whichever is ready "
     "first.", False, None),
    (GO, "go-recv", r"^func\s*\(\s*\w+\s+\*\w+", "Pointer receivers", "Methods on `*T` can change the value they are "
     "called on; methods on `T` work on a copy.", False, None),
    (GO, "go-export", r"^(func|type|var|const)\s+(\([^)]*\)\s*)?[A-Z]", "Capital letters mean public", "Names that start "
     "with a capital letter can be used by other packages. Lowercase names are private to this package.", False, None),
    (GO, "go-iface", r"^type\s+\w+\s+interface\s*\{", "Interfaces are implicit", "A type satisfies an interface just by "
     "having its methods; there is no `implements`. Search for the method names to find the implementations.",
     False, None),
    (GO, "go-shadow", r"^\s+(if|for)\b.*\b\w+(,\s*\w+)*\s*:=", "`:=` makes new variables", "`:=` inside an `if` or `for` "
     "declares new variables for that block. An `err :=` there hides the outer err instead of setting it.", True,
     None),
    (GO, "go-ctx", r"context\.Context", "Context", "`ctx` carries a deadline and a cancel signal. When it is cancelled, "
     "calls that were given it should stop.", False, None),
    (GO, "go-tags", r"`(json|yaml|db|gorm|bson|xml):\"", "Struct tags", "The text in backticks sets the field's name when "
     "it is turned into JSON or saved; `omitempty` leaves empty values out.", False, None),
    (GO, "go-init", r"^func init\(\)", "init()", "`init()` runs by itself when the package loads, before `main`.", False,
     None),
    (GO, "go-panic", r"\bpanic\(|\brecover\(\)", "panic", "`panic` stops the program unless a deferred `recover()` "
     "catches it. It is for bugs, not normal errors.", True, None),
    # C#
    (CS, "cs-async", r"\basync\s+Task\b|\bawait\b", "async / await", "An `async` method returns a Task at once. Without "
     "`await` the caller carries on before it finishes; `.Result` or `.Wait()` can freeze the program.", True, None),
    (CS, "cs-linq", r"\.(Where|Select|OrderBy|FirstOrDefault|Any|GroupBy|Include)\(", "LINQ", "LINQ queries run only when "
     "they are looped over or turned into a list. On a database (EF Core) they become SQL at that moment.", False,
     None),
    (CS, "cs-using", r"\busing\s*\(|\busing\s+var\b|\bawait\s+using\b", "using", "The object is disposed (closed, "
     "released) when the block or method ends.", False, None),
    (CS, "cs-prop", r"\{\s*get\s*;", "Properties", "`{ get; set; }` looks like a field but is a pair of methods, and a "
     "getter can run code.", False, None),
    (CS, "cs-null", r"\?\?|\?\.|\w!\.", "Null handling", "`a?.b` is null when a is null, `x ?? y` uses y when x is null, "
     "and `x!` tells the compiler x is not null without checking.", False, None),
    (CS, "cs-attr", r"^\s*\[(Http\w+|Route|Authorize|ApiController|FromBody|FromRoute|FromQuery|Required)\b",
     "Attributes", "Attributes like `[HttpGet]` and `[Authorize]` tell the framework when to run this code and who "
     "may call it.", False, None),
    (CS, "cs-di", r"\bbuilder\.Services\.Add\w+|services\.Add(Scoped|Singleton|Transient)", "Registered services",
     "Classes registered here are created by the framework and passed into constructors. Singleton lives for the "
     "whole app, Scoped for one request, Transient each time.", False, None),
    (CS, "cs-ext", r"static\s+[\w<>\[\],? ]+\s+\w+\s*\(\s*this\s+", "Extension methods", "`this T x` adds a method that "
     "is called as `x.Method()`, though it lives in this class, not in T.", False, None),
    (CS, "cs-ef", r"\bDbSet<|\bDbContext\b", "EF Core", "`DbSet<T>` is a table. Changes are written to the database only "
     "when `SaveChanges` runs.", False, None),
    (CS, "cs-yield", r"\byield\s+return\b", "yield return", "The method produces items one at a time as they are looped "
     "over; its body doesn't run until then.", True, None),
    (CS, "cs-record", r"\brecord\s+(class\s+|struct\s+)?\w+", "Records", "A record compares by value, and `with` makes a "
     "changed copy.", False, None),
    # Rust
    (RS, "rs-q", r"\?\s*[;.)]", "The ? operator", "`x?` returns early with the error if x is an Err (or None), and "
     "otherwise unwraps the value.", False, None),
    (RS, "rs-unwrap", r"\.unwrap\(\)|\.expect\(", "unwrap", "`.unwrap()` and `.expect()` crash the program if the value "
     "is an error or None.", True, None),
    (RS, "rs-borrow", r"&mut\s|&'\w|<'\w", "Borrowing", "`&x` lends x for reading and `&mut x` for changing; `'a` marks "
     "how long a borrowed value must stay alive.", False, None),
    (RS, "rs-impl", r"^\s*impl(<[^>]*>)?\s+\w+(<[^>]*>)?\s+for\s+\w", "Traits", "`impl Trait for Type` gives Type the "
     "trait's methods; calls to those methods can land here from anywhere the trait is used.", False, None),
    (RS, "rs-match", r"\bmatch\s+[\w&*.()]+\s*\{", "match", "`match` must handle every case; `_` is the catch-all.",
     False, None),
    (RS, "rs-macro", r"\b\w+!\s*[\(\[{]", "Macros", "Names ending in `!` are macros: they write code when the program "
     "compiles, so they can do more than a function call.", False, None),
    (RS, "rs-shared", r"Arc<|Mutex<|RwLock<|Rc<|RefCell<", "Shared ownership", "`Rc`/`Arc` let several owners share a "
     "value and `Mutex`/`RefCell` let them change it; `RefCell` panics on a conflicting borrow at run time.", True,
     None),
    (RS, "rs-unsafe", r"\bunsafe\s*\{|\bunsafe\s+fn\b", "unsafe", "The compiler's memory checks are off inside `unsafe`; "
     "the code relies on the author's own reasoning.", True, None),
]
NOTES = [(langs, key, re.compile(pat, re.M), title, text, warn, re.compile(also, re.M) if also else None)
         for langs, key, pat, title, text, warn, also in NOTES]
NOTE_LANGS = {"python": "Python", "javascript": "JavaScript", "typescript": "TypeScript", "tsx": "TypeScript",
              "java": "Java", "kotlin": "Kotlin", "go": "Go", "csharp": "C#", "rust": "Rust"}


def note_langs(langs):
    """'Java / Kotlin' for a note shared by languages, in a fixed order."""
    names = []
    for code, name in NOTE_LANGS.items():
        if code in langs and name not in names:
            names.append(name)
    return " / ".join(names)


def _code_lines(text):
    """(line number, line) for lines that aren't comments."""
    out, in_block = [], False
    for i, ln in enumerate(text.splitlines(), 1):
        s = ln.strip()
        if in_block:
            if "*/" in s:
                in_block = False
            continue
        if s.startswith("/*") and "*/" not in s:
            in_block = True
            continue
        if not s or s.startswith(COMMENT):
            continue
        out.append((i, ln))
    return out


def reading_notes(lang, text):
    """[[key, [line, ...], count]] for the notes that apply to this file."""
    lines = None
    out = []
    for langs, key, rx, _t, _x, _w, also in NOTES:
        if lang not in langs or (also and not also.search(text)):
            continue
        if lines is None:
            lines = _code_lines(text)
        hits = [i for i, ln in lines if rx.search(ln)]
        if hits:
            out.append([key, hits[:8], len(hits)])
    return out


def io_lines(text, lang):
    """{kind: [line, ...]} for lines that talk to something outside the program."""
    out = defaultdict(list)
    for i, ln in _code_lines(text):
        for kind, rx in IO:
            if rx.search(ln):
                out[kind].append(i)
    if lang in ("java", "kotlin") and SPRING_REPO.search(text):
        m = SPRING_REPO.search(text)
        out["database"].insert(0, text.count("\n", 0, m.start()) + 1)
    return dict(out)


# ---- what each file is for ---------------------------------------------------------------------

VENDOR = re.compile(r"(^|/)(_?vendor(ed)?|third_?party|node_modules|extern(al)?)/", re.I)
LICENSE = re.compile(r"copyright|licen[cs]e|spdx|all rights reserved|apache\.org|warranty", re.I)


def _sentence(t):
    t = re.sub(r"\{@\w+\s+([^}]*)\}", r"\1", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not t or LICENSE.search(t):
        return None
    m = re.match(r"(.+?[.!?])(\s|$)", t)
    s = (m.group(1) if m else t)
    return s if len(s) <= 220 else s[:217] + "..."


def _clean_comment(block):
    lines = []
    for ln in block.splitlines():
        ln = re.sub(r"^\s*(/\*\*?|\*/|\*|//+|#+)\s?", "", ln).rstrip("*/ ").strip()
        if ln.startswith("@") or ln.lower().startswith(("author", "package ", "created by")):
            continue
        lines.append(ln)
    return " ".join(lines)


def purpose(lang, text):
    """The first sentence of the file's own description, if it has one."""
    head = text[:6000]
    if lang == "python":
        m = re.match(r"\s*(?:#[^\n]*\n|\s*\n)*[rRuU]?(\"\"\"|''')(.*?)\1", head, re.S)
        if m:
            return _sentence(m.group(2))
    if lang == "go":
        m = re.search(r"((?://[^\n]*\n)+)package\s", head)
        if m:
            return _sentence(_clean_comment(m.group(1)))
    # a doc comment right before the first class / interface / type
    m = re.search(r"/\*\*(.*?)\*/\s*(?:@[\w.]+(?:\([^)]*\))?\s*)*(?:export\s+)?(?:public\s+|internal\s+)?(?:abstract\s+|"
                  r"final\s+|sealed\s+|static\s+|partial\s+|default\s+)*(?:class|interface|enum|record|object|struct|"
                  r"function|const|type)\b", head, re.S)
    if m:
        s = _sentence(_clean_comment(m.group(1)))
        if s:
            return s
    m = re.search(r"((?:^[ \t]*///?[^\n]*\n)+)[ \t]*(?:\[[^\]]*\]\s*)*(?:public\s+|internal\s+|pub\s+)?"
                  r"(?:static\s+|sealed\s+|abstract\s+|partial\s+)*(?:class|interface|struct|record|fn|enum|trait)\b",
                  head, re.M)
    if m:
        s = _sentence(_clean_comment(m.group(1)))
        if s:
            return s
    # the comment at the very top, when it isn't a licence
    m = re.match(r"\s*((?:(?://|#)[^\n]*\n)+|/\*.*?\*/)", head, re.S)
    if m and not m.group(1).startswith("#!"):
        return _sentence(_clean_comment(m.group(1)))
    return None


CLASS_HEAD = re.compile(r"\b(class|interface|struct|record|object|enum|trait)\s+(\w+)([^{:\n]*(?::[^{\n]*)?)")


def class_info(lang, text, classes):
    lines = text.splitlines()
    out = []
    for c in classes:
        if "." in c["qual"] and c["qual"].count(".") > 1:
            continue
        head = " ".join(lines[c["start"] - 1:c["start"] + 2]) if c["start"] <= len(lines) else ""
        bases = []
        if lang == "python":
            m = re.search(r"class\s+%s\s*\(([^)]*)\)" % re.escape(c["name"]), head)
            if m:
                bases = [b.strip() for b in m.group(1).split(",") if b.strip() and "=" not in b]
        else:
            m = re.search(r"\b(?:class|interface|struct|record|object|enum|trait)\s+%s\b(.*?)(\{|$|\bwhere\b)"
                          % re.escape(c["name"]), head)
            rest = m.group(1) if m else ""
            for kw in ("extends", "implements"):
                mm = re.search(r"\b%s\s+([\w.<>, ?]+?)(?=\s+(?:implements|extends|permits)\b|\s*\{|$)" % kw, rest)
                if mm:
                    bases += [b.strip() for b in re.split(r",(?![^<]*>)", mm.group(1)) if b.strip()]
            if lang in ("csharp", "kotlin", "swift", "typescript", "tsx") and not bases:
                mm = re.search(r"^[^:]*?\)?\s*:\s*([\w.<>, ()?]+)", rest)
                if mm:
                    bases = [re.sub(r"\(.*\)", "", b).strip() for b in re.split(r",(?![^<]*>)", mm.group(1)) if b.strip()]
        out.append({"name": c["name"], "line": c["start"], "bases": [b[:60] for b in bases[:5]]})
    return out[:40]


def is_public(lang, name, line_text):
    if lang == "python":
        return not name.startswith("_") or (name.startswith("__") and name.endswith("__"))
    if lang == "go":
        return name[:1].isupper()
    if lang in ("java", "csharp"):
        return bool(re.search(r"\bpublic\b", line_text))
    if lang in ("javascript", "typescript", "tsx"):
        return bool(re.search(r"\bexport\b", line_text))
    if lang == "rust":
        return bool(re.search(r"\bpub\b", line_text))
    if lang == "kotlin":
        return not re.search(r"\b(private|internal|protected)\b", line_text)
    return True


STATE = {
    "python": re.compile(r"^([a-z_][a-z0-9_]*)\s*(?::[^=\n]+)?=\s*(\[|\{|dict\(|list\(|set\(|defaultdict\()", re.M),
    "javascript": re.compile(r"^(?:let|var)\s+(\w+)", re.M),
    "typescript": re.compile(r"^(?:let|var)\s+(\w+)", re.M),
    "go": re.compile(r"^var\s+(\w+)\s", re.M),
    "java": re.compile(r"^\s+(?:private\s+|protected\s+|public\s+)?static\s+(?!final\b)(?!class\b)[\w<>\[\], ?]+?\s+(\w+)\s*[;=]",
                       re.M),
    "csharp": re.compile(r"^\s+(?:private\s+|protected\s+|public\s+|internal\s+)?static\s+(?!readonly\b)(?!class\b)"
                         r"[\w<>\[\], ?]+?\s+(\w+)\s*[;=]", re.M),
    "rust": re.compile(r"^static\s+mut\s+(\w+)", re.M),
}
RAISE = re.compile(r"\braise\b|\bthrow\b|\bpanic\(|errors\.New\(|fmt\.Errorf\(|\bErr\(")
CATCH = re.compile(r"\bexcept\b|\bcatch\b|\brecover\(\)|\.catch\(")


# ---- data shapes ------------------------------------------------------------------------------

MODEL_DIRS = re.compile(r"(^|/)(models?|entit(y|ies)|schemas?|dtos?|domain|types)(/|$)", re.I)
FIELD = {
    "java": re.compile(r"^\s+(?:@[\w.]+(?:\([^)]*\))?\s+)*(?:private|protected|public)?\s*(?:final\s+)?[\w<>\[\],.? ]+?\s+(\w+)\s*(?:=[^;]*)?;\s*$"),
    "kotlin": re.compile(r"^\s+(?:val|var)\s+(\w+)\s*:"),
    "python": re.compile(r"^\s{4}(\w+)\s*(?::\s*[^=\n]+)?=(?!=)|^\s{4}(\w+)\s*:\s*\S"),
    "go": re.compile(r"^\s+([A-Za-z]\w*)\s+[\w.*\[\]]+"),
    "typescript": re.compile(r"^\s+(?:readonly\s+)?(\w+)\??\s*:"),
    "tsx": re.compile(r"^\s+(?:readonly\s+)?(\w+)\??\s*:"),
    "csharp": re.compile(r"^\s+public\s+[\w<>?\[\], ]+\s+(\w+)\s*\{\s*get"),
}


def _block_end(lines, start):
    depth, seen = 0, False
    for i in range(start - 1, min(len(lines), start + 400)):
        depth += lines[i].count("{") - lines[i].count("}")
        seen = seen or "{" in lines[i]
        if seen and depth <= 0:
            return i + 1
    return min(len(lines), start + 60)


def models(path, lang, text, classes):
    """Classes and structs that describe data: [{name, line, kind, fields}]."""
    lines = text.splitlines()
    found = []

    def fields(start, end):
        rx = FIELD.get(lang)
        names = []
        if rx is None:
            return names
        braces = lang != "python"
        depth = sum(x.count("{") - x.count("}") for x in lines[start - 1:start]) if braces else 1
        for ln in lines[start:end]:
            here, depth = depth, depth + (ln.count("{") - ln.count("}") if braces else 0)
            if braces and here != 1:  # only the class's own body, not code inside its methods
                continue
            if not braces and re.match(r"\s{5,}\S", ln):
                continue
            m = rx.match(ln)
            if m and not re.search(r"\b(def|func|return|class|static\s+\w+\s*\()", ln):
                nm = next(g for g in m.groups() if g)
                if nm not in names and nm not in ("return", "self", "pass"):
                    names.append(nm)
        return names

    span = {c["name"]: c for c in classes}
    if lang in ("java", "kotlin"):
        for m in re.finditer(r"@(Entity|Document|Embeddable|MappedSuperclass|Table)\b[\s\S]{0,400}?\b(?:class|record)\s+(\w+)", text):
            c = span.get(m.group(2))
            ln = text.count("\n", 0, m.start(2)) + 1
            found.append((m.group(2), ln, "database table" if m.group(1) != "Embeddable" else "stored inside a table",
                          fields(ln, c["end"] if c else _block_end(lines, ln))))
        for m in re.finditer(r"\b(?:record\s+(\w+)\s*\(|data\s+class\s+(\w+))", text):
            nm = m.group(1) or m.group(2)
            ln = text.count("\n", 0, m.start()) + 1
            found.append((nm, ln, "data record", re.findall(r"(\w+)\s*[:,)]", text[m.end():m.end() + 400].split(")")[0] + ")")[:12]
                          if m.group(1) else re.findall(r"va[lr]\s+(\w+)", text[m.end():m.end() + 600].split(")")[0])))
    elif lang == "python":
        for m in re.finditer(r"^(@dataclass[^\n]*\n)?class\s+(\w+)\s*(?:\(([^)]*)\))?:", text, re.M):
            bases = m.group(3) or ""
            if m.group(1) or re.search(r"\b(models\.Model|BaseModel|db\.Model|SQLModel|Schema|TypedDict|NamedTuple|"
                                       r"DeclarativeBase|Base)\b", bases):
                ln = text.count("\n", 0, m.start(2)) + 1
                c = span.get(m.group(2))
                kind = "database table" if re.search(r"models\.Model|db\.Model|SQLModel|DeclarativeBase|\bBase\b", bases) \
                    else "data record"
                found.append((m.group(2), ln, kind, fields(ln, c["end"] if c else ln + 40)))
    elif lang == "go":
        for m in re.finditer(r"^type\s+(\w+)\s+struct\s*\{", text, re.M):
            ln = text.count("\n", 0, m.start()) + 1
            end = _block_end(lines, ln)
            body = "\n".join(lines[ln:end])
            if re.search(r"`(json|db|gorm|bson|yaml):", body) or MODEL_DIRS.search(path):
                found.append((m.group(1), ln, "database table" if re.search(r"`(db|gorm|bson):", body) else "data record",
                              fields(ln, end)))
    elif lang in ("typescript", "tsx", "javascript"):
        for m in re.finditer(r"^export\s+(?:interface|type|class)\s+(\w+)", text, re.M):
            if MODEL_DIRS.search(path) or re.search(r"(model|entity|schema|dto|types?)\.[jt]sx?$", path, re.I):
                ln = text.count("\n", 0, m.start()) + 1
                found.append((m.group(1), ln, "data record", fields(ln, _block_end(lines, ln))))
        for m in re.finditer(r"(\w+)\s*=\s*new\s+(?:mongoose\.)?Schema\(", text):
            ln = text.count("\n", 0, m.start()) + 1
            found.append((m.group(1), ln, "database table", re.findall(r"^\s+(\w+)\s*:", "\n".join(lines[ln:_block_end(lines, ln)]), re.M)))
        for m in re.finditer(r"@Entity\([^)]*\)\s*(?:export\s+)?class\s+(\w+)", text):
            ln = text.count("\n", 0, m.start(1)) + 1
            found.append((m.group(1), ln, "database table", fields(ln, _block_end(lines, ln))))
    elif lang == "csharp":
        for m in re.finditer(r"^\s*public\s+(?:sealed\s+|abstract\s+|partial\s+)*(class|record)\s+(\w+)", text, re.M):
            ln = text.count("\n", 0, m.start(2)) + 1
            if MODEL_DIRS.search(path) or m.group(1) == "record":
                c = span.get(m.group(2))
                f = fields(ln, c["end"] if c else _block_end(lines, ln))
                if f or m.group(1) == "record":
                    found.append((m.group(2), ln, "data record", f))
    out, seen = [], set()
    for nm, ln, kind, f in found:
        if nm in seen:
            continue
        seen.add(nm)
        out.append({"name": nm, "line": ln, "kind": kind, "fields": f[:12], "nFields": len(f)})
    return out


# ---- what the code is built on ------------------------------------------------------------------

def packages(root, dirs):
    out = []
    for d in dirs:
        base = os.path.join(root, d)
        try:
            names = set(os.listdir(base))
        except OSError:
            continue
        got = []
        if "package.json" in names:
            try:
                pj = json.load(open(os.path.join(base, "package.json")))
                got += list((pj.get("dependencies") or {}).keys())
            except (OSError, ValueError):
                pass
        if "requirements.txt" in names:
            t = C.read_text(os.path.join(base, "requirements.txt")) or ""
            got += [re.split(r"[<>=!~\[; ]", ln.strip())[0] for ln in t.splitlines()
                    if ln.strip() and not ln.strip().startswith(("#", "-"))]
        if "pyproject.toml" in names:
            t = C.read_text(os.path.join(base, "pyproject.toml")) or ""
            m = re.search(r"^dependencies\s*=\s*\[(.*?)\]", t, re.S | re.M)
            if m:
                got += [re.split(r"[<>=!~\[; ]", x)[0] for x in re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))]
        if "go.mod" in names:
            t = C.read_text(os.path.join(base, "go.mod")) or ""
            got += [m.split("/")[-1] if m.count("/") < 3 else "/".join(m.split("/")[1:3])
                    for m in re.findall(r"^\s*(?:require\s+)?([\w.\-]+\.[\w]+/[\w./\-]+)\s+v[\d.]+(?!.*// indirect)",
                                        t, re.M)]
        if "pom.xml" in names:
            t = C.read_text(os.path.join(base, "pom.xml")) or ""
            body = re.sub(r"<dependencyManagement>.*?</dependencyManagement>|<plugins>.*?</plugins>", "", t, flags=re.S)
            got += re.findall(r"<dependency>\s*<groupId>[^<]*</groupId>\s*<artifactId>([^<]+)</artifactId>", body)
        for f in names:
            if f.endswith(".csproj"):
                t = C.read_text(os.path.join(base, f)) or ""
                got += re.findall(r"<PackageReference\s+Include=\"([^\"]+)\"", t)
        if "Cargo.toml" in names:
            t = C.read_text(os.path.join(base, "Cargo.toml")) or ""
            m = re.search(r"^\[dependencies\](.*?)(^\[|\Z)", t, re.S | re.M)
            if m:
                got += re.findall(r"^([\w\-]+)\s*=", m.group(1), re.M)
        got = [g for g in dict.fromkeys(got) if g]
        if got:
            out.append({"dir": d or ".", "packages": got[:40], "count": len(got)})
    return out


# ---- the whole repository ------------------------------------------------------------------------

def _role(name, sig):
    low = name.lower()
    for words, role in ROLE_WORDS:
        if low in words:
            return role
    if sig.get("routes") and sig.get("database"):
        return "a feature: its web handlers and its data"
    if sig.get("routes"):
        return "takes requests from outside"
    if sig.get("ui"):
        return "what the user sees"
    if sig.get("database"):
        return "stores and loads data"
    if sig.get("models") and sig["models"] * 2 >= sig.get("files", 1):
        return "the shapes of the data"
    if sig.get("main"):
        return "where the program starts"
    return None


def _git_churn(root):
    try:
        out = subprocess.run(["git", "-C", root, "log", "-n", "3000", "--relative", "--format=--%ct", "--name-only"],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return {}, 0
    churn, ts, n = {}, 0, 0
    for ln in out.splitlines():
        if ln.startswith("--"):
            ts = int(ln[2:] or 0)
            n += 1
        elif ln.strip():
            c = churn.get(ln)
            if c:
                c[0] += 1
            else:
                churn[ln] = [1, ts]
    return churn, n


def _parts(code_files, loc):
    """Split the code into its main parts: go down through folders that hold nearly everything."""
    prefix, side = "", []
    while True:
        kids, direct = defaultdict(int), 0
        for p in code_files:
            if not p.startswith(prefix):
                continue
            rest = p[len(prefix):]
            if "/" in rest:
                kids[rest.split("/")[0]] += loc[p]
            else:
                direct += loc[p]
        total = sum(kids.values()) + direct
        if not kids or total == 0:
            break
        top, top_loc = max(kids.items(), key=lambda kv: kv[1])
        if top_loc >= 0.85 * total and direct <= 0.1 * total and len(prefix.split("/")) < 12:
            side += [prefix + k for k in kids if k != top]
            prefix += top + "/"
            continue
        break
    parts = {}
    for p in code_files:
        if p.startswith(prefix):
            rest = p[len(prefix):]
            key = prefix + rest.split("/")[0] if "/" in rest else (prefix.rstrip("/") or ".")
        else:
            key = next((s for s in side if p.startswith(s + "/")), p.split("/")[0] if "/" in p else ".")
        parts.setdefault(key, []).append(p)
    return prefix.rstrip("/"), parts


def analyze(g, contracts_manifest=None):
    root = g.root
    texts = {}
    loc = {p: i["loc"] for p, i in g.files.items()}
    code = [p for p, i in g.files.items() if i["lang"] and not i["test"]]
    tests = [p for p, i in g.files.items() if i["lang"] and i["test"]]
    nodes = g.nodes

    def text(p):
        if p not in texts:
            texts[p] = C.read_text(os.path.join(root, p)) or ""
        return texts[p]

    # routes and other ways in, from the contracts reader
    routes = []
    if contracts_manifest is None:
        try:
            from . import contracts as K
            contracts_manifest = K.extract(root, g)
        except Exception:  # noqa: BLE001 - contracts are optional facts for the design view
            contracts_manifest = {"provides": [], "consumes": []}
    for r in contracts_manifest.get("provides", []):
        label = ("%s %s" % (r.get("method") or "", r.get("raw") or r.get("path") or "")).strip() if r["kind"] == "http" \
            else "%s %s" % (r["kind"], r.get("key"))
        routes.append({"kind": r["kind"], "label": label, "path": r["file"], "line": r["line"], "fn": r.get("fn")})
    calls_out = [{"label": "%s %s%s" % (c.get("method") or c["kind"], c.get("host") or "", c.get("path") or c.get("key") or ""),
                  "path": c["file"], "line": c["line"]} for c in contracts_manifest.get("consumes", [])]

    def fn_at(path, line, qual=None):
        if qual and (path, qual) in g.fn_ids:
            return g.fn_ids[(path, qual)]
        best = None
        for f in g.files.get(path, {}).get("funcs", []):
            if f["start"] <= line <= f["end"] and (best is None or f["start"] >= best["start"]):
                best = f
        return g.fn_ids.get((path, best["qual"])) if best else None

    # per file
    files, fn_io = {}, {}
    churn, ncommits = _git_churn(root)
    route_files = defaultdict(int)
    for r in routes:
        route_files[r["path"]] += 1
    entries = []
    env_vars = defaultdict(list)
    all_models = []
    for p in sorted(g.files):
        info = g.files[p]
        lang = info["lang"]
        if not lang:
            continue
        t = text(p)
        io = io_lines(t, lang)
        rec = {"notes": reading_notes(lang, t)}
        if io:
            rec["io"] = {k: v[:12] for k, v in io.items()}
            rec["ioCount"] = {k: len(v) for k, v in io.items()}
        for kind, lines in io.items():
            for ln in lines:
                nid = fn_at(p, ln)
                if nid is not None:
                    fn_io.setdefault(nid, set()).add(kind)
        if lang in ("java", "kotlin") and SPRING_REPO.search(t):
            for f in info["funcs"]:
                nid = g.fn_ids.get((p, f["qual"]))
                if nid is not None:
                    fn_io.setdefault(nid, set()).add("database")
        for m in (ENV.finditer(t) if not info["test"] else ()):
            name = next(x for x in m.groups() if x)
            if len(env_vars[name]) < 5:
                env_vars[name].append([p, t.count("\n", 0, m.start()) + 1])
        if info["test"]:
            files[p] = rec
            continue
        s = purpose(lang, t)
        if s:
            rec["purpose"] = s
        lines = t.splitlines()
        pub = []
        for c in info["classes"]:
            if "." not in c["qual"] and is_public(lang, c["name"], lines[c["start"] - 1] if c["start"] <= len(lines) else ""):
                pub.append([c["name"], c["start"], "class"])
        for f in info["funcs"]:
            if f["qual"].count(".") > 1 or ("." in f["qual"] and f["qual"].split(".")[0] not in
                                             {c["qual"] for c in info["classes"]}):
                continue
            ltxt = lines[f["start"] - 1] if f["start"] <= len(lines) else ""
            if lang in ("java", "csharp") and not re.search(r"\bpublic\b", ltxt) and f["start"] >= 2:
                ltxt = lines[f["start"] - 2] + " " + ltxt  # annotations on the line before
            if is_public(lang, f["name"], ltxt) and not (lang == "python" and f["name"].startswith("_")
                                                         and f["name"] != "__init__"):
                pub.append([f["qual"], f["start"], "fn"])
        nfun = len(info["funcs"])
        rec["public"] = pub[:30]
        rec["nPublic"], rec["nFuncs"] = len(pub), nfun
        ci = class_info(lang, t, info["classes"])
        if ci:
            rec["classes"] = ci
        st = STATE.get(lang)
        if st:
            sv = [[m.group(1), t.count("\n", 0, m.start(1)) + 1] for m in st.finditer(t)
                  if not m.group(1).isupper() and m.group(1) not in ("__all__", "logger", "log", "_log", "LOG")]
            if sv:
                rec["state"] = sv[:10]
        rc, cc = len(RAISE.findall(t)), len(CATCH.findall(t))
        if rc or cc:
            rec["errors"] = [rc, cc]
        ch = churn.get(p)
        if ch:
            rec["churn"] = ch
        md = models(p, lang, t, info["classes"])
        if md:
            rec["models"] = md
            all_models += [dict(m, path=p) for m in md]
        if route_files.get(p):
            rec["routes"] = route_files[p]
        for langs, rx, label in MAINS:
            if lang in langs:
                for m in rx.finditer(t):
                    ln = t.count("\n", 0, m.start()) + 1
                    entries.append({"kind": "main", "label": label, "path": p, "line": ln, "fn": fn_at(p, ln)})
                    break
        files[p] = rec

    for nid, kinds in fn_io.items():
        nodes[nid]["io"] = sorted(kinds)

    # which functions a test reaches (one pass from every test at once)
    out_adj = defaultdict(list)
    for (a, b) in g.edges:
        if nodes[a]["kind"] == "fn" and nodes[b]["kind"] == "fn":
            out_adj[a].append(b)
    start = [nid for nid, nd in enumerate(nodes) if nd["kind"] == "fn" and nd.get("test")]
    reached = set(start)
    dq = deque(start)
    while dq:
        x = dq.popleft()
        for y in out_adj.get(x, ()):
            if y not in reached:
                reached.add(y)
                dq.append(y)
    tested_fns = 0
    total_fns = 0
    for nid, nd in enumerate(nodes):
        if nd["kind"] == "fn" and not nd.get("test"):
            total_fns += 1
            if nid in reached:
                nd["tested"] = True
                tested_fns += 1
                rec = files.get(nd["path"])
                if rec is not None:
                    rec["nTested"] = rec.get("nTested", 0) + 1

    # test files that name a file's classes (web tests reach handlers through HTTP, not direct calls)
    wanted = {}
    for p in code:
        if p in files:
            for nm in {os.path.splitext(os.path.basename(p))[0]} | {c["name"] for c in g.files[p]["classes"]
                                                                   if "." not in c["qual"]}:
                if len(nm) > 3 and nm not in ("index", "main", "init", "utils", "types", "__init__", "models", "views"):
                    wanted.setdefault(nm, set()).add(p)
    named_in = defaultdict(set)
    for tp in tests:
        for tok in set(re.findall(r"[A-Za-z_]\w{3,}", text(tp))) & wanted.keys():
            for p in wanted[tok]:
                named_in[p].add(tp)
    for p, tps in named_in.items():
        files[p]["testFiles"] = sorted(tps, key=lambda t: (not os.path.basename(t).lower().startswith(
            os.path.splitext(os.path.basename(p))[0].lower()), t))[:6]
        files[p]["nTestFiles"] = len(tps)

    # parts and how they depend on each other
    prefix, parts = _parts(code, loc)
    part_of = {p: k for k, ps in parts.items() for p in ps}
    sig = {k: defaultdict(int) for k in parts}
    for k, ps in parts.items():
        sig[k]["files"] = len(ps)
        for p in ps:
            r = files.get(p, {})
            if r.get("routes"):
                sig[k]["routes"] += r["routes"]
            if (r.get("ioCount") or {}).get("database"):
                sig[k]["database"] += 1
            if r.get("models"):
                sig[k]["models"] += 1
            if g.files[p]["lang"] in ("tsx",) or p.endswith((".jsx", ".vue", ".svelte")):
                sig[k]["ui"] += 1
    for e in entries:
        if e["path"] in part_of:
            sig[part_of[e["path"]]]["main"] += 1
    uses = defaultdict(lambda: defaultdict(int))
    for (a, b), w in g.edges.items():
        pa, pb = nodes[a].get("path"), nodes[b].get("path")
        ka, kb = part_of.get(pa), part_of.get(pb)
        if ka and kb and ka != kb:
            uses[ka][kb] += max(w, 1)
    names = sorted(parts, key=lambda k: -sum(loc[p] for p in parts[k]))
    # strongly connected groups, then layers: a part sits one layer above the highest part it uses
    reach = {k: set() for k in names}
    for k in names:
        stack = list(uses[k])
        while stack:
            x = stack.pop()
            if x not in reach[k] and x in reach:
                reach[k].add(x)
                stack += list(uses[x])
    comp = {}
    for k in names:
        if k in comp:
            continue
        grp = [k] + [x for x in names if x != k and x in reach[k] and k in reach[x]]
        for x in grp:
            comp[x] = k
    layer = {}

    def lay(k, seen=()):
        c = comp[k]
        if c in layer:
            return layer[c]
        members = [x for x in names if comp[x] == c]
        below = [y for x in members for y in uses[x] if y in comp and comp[y] != c]
        layer[c] = 1 + max((lay(y, seen + (c,)) for y in below if comp[y] not in seen), default=-1)
        return layer[c]

    for k in names:
        lay(k)
    cycles = []
    for c in set(comp.values()):
        members = [x for x in names if comp[x] == c]
        if len(members) > 1:
            cycles.append(members)
    part_list = []
    for k in names:
        ps = parts[k]
        nm = k.rsplit("/", 1)[-1] if k != "." else "(top folder)"
        if k == prefix and prefix:
            nm = nm + " (top-level files)"
        nid = g.by_key.get(("dir", k, "")) if ("dir", k, "") in g.by_key else (
            g.by_key.get(("file", ps[0], "")) if len(ps) == 1 else None)
        nt = sum(files.get(p, {}).get("nTested", 0) for p in ps)
        nf = sum(len(g.files[p]["funcs"]) for p in ps)
        role = _role(k.rsplit("/", 1)[-1], sig[k])
        io = defaultdict(int)
        for p in ps:
            for kind, n in (files.get(p, {}).get("ioCount") or {}).items():
                io[kind] += 1
        part_list.append({"key": k, "name": nm, "node": nid, "files": len(ps), "loc": sum(loc[p] for p in ps),
                          "role": role, "layer": layer[comp[k]],
                          "uses": sorted(([x, w] for x, w in uses[k].items()), key=lambda xw: -xw[1]),
                          "io": dict(io), "routes": sig[k].get("routes", 0), "funcs": nf, "tested": nt})
    for p, k in part_of.items():
        if p in files:
            files[p]["part"] = k

    # how a request travels: from a route (or main) to the first function that talks to the outside
    def flow(start):
        prev = {start: None}
        dq = deque([(start, 0)])
        goal, deepest = None, (start, 0)
        while dq:
            x, d = dq.popleft()
            if x != start and set(nodes[x].get("io") or ()) & {"database", "network", "messages", "files"}:
                goal = x
                break
            if d > deepest[1]:
                deepest = (x, d)
            if d >= 7 or len(prev) > 4000:
                continue
            for y in out_adj.get(x, ()):
                if y not in prev and not nodes[y].get("test"):
                    prev[y] = x
                    dq.append((y, d + 1))
        end = goal if goal is not None else deepest[0]
        chain = []
        while end is not None:
            chain.append(end)
            end = prev[end]
        return chain[::-1], goal is not None

    flows, seen_files = [], set()
    ways_in = [r for r in routes if r["kind"] == "http"] + [r for r in routes if r["kind"] != "http"] + entries
    ways_in = sorted(ways_in, key=lambda r: bool(VENDOR.search(r["path"])))
    for r in ways_in:
        if len(flows) >= 8:
            break
        nid = r.get("fn")
        if isinstance(nid, str) or nid is None:
            nid = fn_at(r["path"], r["line"], r.get("fn") if isinstance(r.get("fn"), str) else None)
        if nid is None or r["path"] in seen_files:
            continue
        chain, hit = flow(nid)
        if len(chain) < 2 and not nodes[nid].get("io"):
            continue
        seen_files.add(r["path"])
        flows.append({"from": r["label"], "steps": chain, "reaches": hit,
                      "parts": [part_of.get(nodes[x]["path"]) for x in chain]})
    for r in routes:
        if isinstance(r.get("fn"), str) or r.get("fn") is None:
            r["fn"] = fn_at(r["path"], r["line"], r.get("fn") if isinstance(r.get("fn"), str) else None)

    describe_functions(g, g.files, routes)

    outside = {}
    for kind, _ in IO:
        fl = sorted(((p, r["ioCount"][kind]) for p, r in files.items() if (r.get("ioCount") or {}).get(kind)
                     and not g.files[p]["test"]), key=lambda x: -x[1])
        if fl:
            outside[kind] = {"files": len(fl), "top": [p for p, _ in fl[:8]]}
    pkg_dirs = [""] + sorted({k for k in parts if "/" not in k and k != "."})[:20] + \
        ([prefix] if prefix and "/" not in prefix else [])
    pkg_dirs += sorted({os.path.dirname(p) for p in g.files if os.path.basename(p) in ("main.go",)} -
                       set(pkg_dirs))[:10]
    return {
        "prefix": prefix,
        "parts": part_list,
        "cycles": cycles,
        "entries": {"routes": routes[:400], "nRoutes": len(routes), "mains": entries[:60]},
        "callsOut": calls_out[:200],
        "flows": flows,
        "models": all_models[:300],
        "outside": outside,
        "env": sorted(([k, v] for k, v in env_vars.items()), key=lambda kv: kv[0])[:120],
        "packages": packages(root, list(dict.fromkeys(pkg_dirs))),
        "tests": {"files": len(tests), "funcsReached": tested_fns, "funcs": total_fns,
                  "namedOnly": sum(1 for p, r in files.items() if r.get("nTestFiles") and not r.get("nTested"))},
        "history": {"commits": ncommits},
        "files": files,
        "notes": {key: [title, text, warn, note_langs(langs)]
                  for langs, key, _rx, title, text, warn, _a in NOTES},
    }


# ---- what one function does, read from its code ------------------------------------------------

PARAM_SRC = [
    (re.compile(r"@PathVariable|\[FromRoute\]"), "from the URL path"),
    (re.compile(r"@RequestParam|\[FromQuery\]"), "from the query string"),
    (re.compile(r"@RequestBody|\[FromBody\]"), "from the request body"),
    (re.compile(r"@ModelAttribute|\[FromForm\]"), "from the submitted form"),
    (re.compile(r"@RequestHeader|\[FromHeader\]"), "from a request header"),
]
THROW = re.compile(r"\b(?:throw\s+new|raise|new)\s+([A-Z]\w*(?:Exception|Error))\s*\(\s*(?:f?[\"']([^\"'\n]{0,120}))?")
RETURN = re.compile(r"^\s*return\b\s*(.*?);?\s*$")
IF = re.compile(r"^\s*(?:\}\s*else\s+)?(?:if|elif)\s*\(?(.*?)\)?\s*[{:]?\s*$")


def _split_params(s):
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch in "(<[{":
            depth += 1
        elif ch in ")>]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return [p.strip() for p in out]


def _brief(lang, lines, start):
    """The first sentence of a function's doc comment, or the query on it."""
    above = "\n".join(lines[max(0, start - 12):start - 1])
    m = re.search(r"@Query\(\s*(?:value\s*=\s*)?\"([^\"]+)\"", above + "\n" + (lines[start - 1] if start <= len(lines) else ""))
    if m:
        return "runs the query " + m.group(1)
    m = re.search(r"/\*\*((?:(?!\*/).)*)\*/\s*(?:@[\w.]+(?:\([^)]*\))?\s*)*$", above, re.S)
    if m:
        return _sentence(_clean_comment(m.group(1)))
    m = re.search(r"((?:^[ \t]*///?[^\n]*\n?)+)\s*(?:\[[^\]]*\]\s*)*$", above, re.M)
    if m and lang in ("go", "rust", "csharp", "javascript", "typescript", "tsx"):
        return _sentence(_clean_comment(m.group(1)))
    if lang == "python" and start < len(lines):
        body = "\n".join(lines[start:start + 6])
        m = re.match(r"\s*[rRuU]?(\"\"\"|''')(.*?)(\1|$)", body, re.S)
        if m:
            return _sentence(m.group(2))
    return None


def function_facts(lang, lines, f, routes_here, class_methods):
    """{role, params, ret, throws, before} for one function."""
    start, end = f["start"], f["end"]
    head_from = start - 1
    while head_from > 0 and re.match(r"\s*(@|\[)", lines[head_from - 1]):  # annotations / attributes above
        head_from -= 1
    body = lines[start - 1:end]
    k = 0
    while k < len(body) - 1 and re.match(r"\s*(@[\w.]+(\(.*\))?\s*$|\[[^\]]*\]\s*$)", body[k]):
        k += 1  # the declaration starts with its own annotations
    deco = "\n".join(lines[head_from:start - 1 + k])
    sig = ""
    for ln in body[k:]:
        sig += " " + ln.strip()
        if re.search(r"\)\s*(\{|:|=>|->|throws\b|where\b)", sig) or (sig.count("(") and sig.count("(") == sig.count(")")):
            break
    out = {}
    m = re.search(r'@ModelAttribute(?:\(\s*(?:name\s*=\s*|value\s*=\s*)?"([^"]+)"[^)]*\))?\s*$', deco, re.M)
    if m:
        nm = m.group(1)
        out["role"] = "Spring runs this before every request handler in this class" + \
            (", and passes what it returns on as \"%s\"" % nm if nm else ", and passes what it returns on") + "."
    elif re.search(r"@InitBinder", deco):
        out["role"] = "Spring runs this before form fields are copied into objects, to set which fields may be set."
    elif routes_here:
        out["role"] = "Runs when a request arrives for " + ", ".join(routes_here[:4]) + "."
    elif re.search(r"@Scheduled", deco):
        out["role"] = "Runs on a schedule, by itself."
    elif re.search(r"@Bean\b", deco):
        out["role"] = "Spring calls this once at start-up and shares what it returns."
    elif re.search(r"@(pytest\.)?fixture", deco):
        out["role"] = "A test fixture: tests that name it as a parameter get what it returns."
    elif re.search(r"@property", deco):
        out["role"] = "Runs whenever the attribute is read."
    tags = []
    for rx, tag in ((r"@Cacheable\b", "cached: repeat calls skip it"), (r"@Transactional\b", "runs in a transaction"),
                    (r"@Async\b", "runs in the background"), (r"@ResponseBody\b", "returns data, not a page"),
                    (r"@Valid\b", "checks @Valid input first")):
        if re.search(rx, deco + "\n" + sig):
            tags.append(tag)
    if tags:
        out["tags"] = tags
    # inputs
    m = re.search(r"\((.*)\)", sig)
    params = []
    if m:
        for p in _split_params(m.group(1))[:10]:
            if not p or p in ("self", "cls") or p.startswith(("*", "this ")):
                continue
            bare = re.sub(r"@[\w.]+(\((?:[^()]|\([^()]*\))*\))?|\[[^\]]*\]", " ", p).strip()
            name = re.sub(r"[:=].*$", "", p).strip() if lang in ("python", "typescript", "tsx", "javascript", "kotlin",
                                                                  "rust", "swift") else \
                (bare.split()[0] if lang == "go" else re.sub(r"\s*=.*$", "", bare).split()[-1] if bare.split() else bare)
            name = name.strip("?&*[]")
            src = next((t for rx, t in PARAM_SRC if rx.search(p)), None)
            if re.search(r"required\s*=\s*false", p) or (lang in ("python", "typescript", "javascript") and "=" in bare) \
                    or re.search(r"\?\s*[:,=]|\?$", bare):
                src = (src + ", optional") if src else "optional"
            if re.match(r"^[A-Za-z_]\w*$", name):
                params.append([name, src])
    if params:
        out["params"] = params
    # what it gives back, and when
    rets, throws = [], []
    for i in range(1, len(body)):
        ln = body[i]
        r = RETURN.match(ln)
        if r and r.group(1):
            cond = None
            ind = len(ln) - len(ln.lstrip())
            for j in range(i - 1, max(0, i - 12) - 1, -1):
                prev = body[j]
                if prev.strip() in ("", "{"):
                    continue
                if len(prev) - len(prev.lstrip()) < ind:
                    mm = re.match(r"\s*(?:\}\s*else\s+)?(?:if|elif)\s*\((.*)\)\s*\{?\s*$", prev) or \
                        re.match(r"\s*(?:if|elif)\s+(.*?):\s*$", prev) or re.match(r"\s*if\s+(.*?)\s*\{\s*$", prev)
                    if mm:
                        cond = mm.group(1).strip()
                    break
            expr = r.group(1)
            if re.fullmatch(r"[A-Z][A-Z0-9_]+", expr):  # a constant: show its value
                mv = re.search(r"\b%s\s*=\s*(\"[^\"\n]*\"|'[^'\n]*'|-?\d+)" % expr, "\n".join(lines))
                if mv:
                    expr += " (= %s)" % mv.group(1)
            rets.append([start + i, expr[:90], cond[:80] if cond else None])

    joined = "\n".join(body)
    for t in THROW.finditer(joined):
        throws.append([start + joined.count("\n", 0, t.start()), t.group(1), (t.group(2) or "").strip()[:100]])
    if rets:
        out["ret"] = rets[:6]
    if throws:
        out["throws"] = throws[:4]
    if routes_here and class_methods and "Spring runs this before" not in out.get("role", ""):
        out["before"] = [i for k, i in class_methods if k == "model"]
        out["binders"] = [i for k, i in class_methods if k == "binder"]
    return out


def describe_functions(g, files_info, routes):
    """Attach `does` (what the function does) and `brief` (one line about it) to function nodes."""
    by_file = defaultdict(lambda: defaultdict(list))
    for r in routes:
        if r.get("fn") is not None:
            by_file[r["path"]][r["fn"]].append(r["label"])
    for path, info in g.files.items():
        if info["test"] or not info["lang"]:
            continue
        text = C.read_text(os.path.join(g.root, path)) or ""
        lines = text.splitlines()
        lang = info["lang"]
        # @ModelAttribute methods in each class (they run before its handlers)
        pre = defaultdict(list)
        for f in info["funcs"]:
            above = "\n".join(lines[max(0, f["start"] - 4):f["start"]])
            kind = "model" if re.search(r"@ModelAttribute(\([^)]*\))?\s*$", above, re.M) else \
                "binder" if re.search(r"@InitBinder", above) else None
            nid = g.fn_ids.get((path, f["qual"]))
            if kind and nid is not None:
                pre[f["qual"].rsplit(".", 1)[0]].append((kind, nid))
        mrepo = SPRING_REPO.search(text) if lang in ("java", "kotlin") else None
        repo_entity = None
        if mrepo:
            me = re.search(r"Repository\s*<\s*(\w+)", text)
            repo_entity = me.group(1) if me else ""
        overloads = defaultdict(int)
        for sp in info.get("spans") or info["funcs"]:
            overloads[sp["qual"]] += 1
        for f in info["funcs"]:
            nid = g.fn_ids.get((path, f["qual"]))
            if nid is None:
                continue
            try:
                d = function_facts(lang, lines, f, by_file[path].get(nid, []), pre.get(f["qual"].rsplit(".", 1)[0], []))
            except Exception:  # noqa: BLE001 - one function's facts failing must not drop the rest of the view
                d = {}
            if d:
                g.nodes[nid]["does"] = d
            b = None if overloads[f["qual"]] > 1 else _brief(lang, lines, f["start"])  # which overload is called isn't known
            if repo_entity is not None and not (b or "").startswith("runs the query"):
                head = " ".join(lines[f["start"] - 1:f["start"] + 2])
                sd = spring_data_query(f["name"], repo_entity, "Pageable" in head)
                if sd:
                    b = sd
            if b:
                g.nodes[nid]["brief"] = b


# ---- Spring Data: a repository method's name is its query -----------------------------------------

SD_OPS = [("IsStartingWith|StartingWith|StartsWith", "starts with"), ("IsEndingWith|EndingWith|EndsWith", "ends with"),
          ("IsContaining|Containing|Contains", "contains"), ("IsNotLike|NotLike", "does not match the pattern"),
          ("IsLike|Like", "matches the pattern"), ("IsBetween|Between", "is between"),
          ("IsLessThanEqual|LessThanEqual", "is at most"), ("IsLessThan|LessThan", "is less than"),
          ("IsGreaterThanEqual|GreaterThanEqual", "is at least"), ("IsGreaterThan|GreaterThan", "is more than"),
          ("IsBefore|Before", "is before"), ("IsAfter|After", "is after"), ("IsNotNull|NotNull", "is set"),
          ("IsNull|Null", "is empty (null)"), ("IsNotIn|NotIn", "is not one of"), ("IsIn|In", "is one of"),
          ("IsTrue|True", "is true"), ("IsFalse|False", "is false"), ("IsNot|Not", "is not"),
          ("Is|Equals", "equals")]
SD_NAME = re.compile(r"^(find|read|get|query|search|stream|count|exists|delete|remove)(Distinct)?(?:All)?"
                     r"(First|Top)?(\d*)(\w*?)By([A-Z]\w*)$")


def spring_data_query(name, entity, pageable):
    """Plain words for a derived query: findByLastNameStartingWith -> 'Finds Owner rows whose lastName starts
    with the given value.' None when the name isn't one."""
    m = SD_NAME.match(name)
    if not m:
        return None
    verb, distinct, first, num, _subject, rest = m.groups()
    order = None
    if "OrderBy" in rest:
        rest, order = rest.split("OrderBy", 1)
    conds = []
    joins = []
    for part in re.split(r"(?<=[a-z0-9])(And|Or)(?=[A-Z])", rest):
        if part in ("And", "Or"):
            joins.append(part.lower())
            continue
        if not part:
            continue
        ic = part.endswith("IgnoreCase") or part.endswith("IgnoringCase")
        part = re.sub(r"(AllIgnoreCase|IgnoreCase|IgnoringCase)$", "", part)
        op = "equals"
        for pat, words in SD_OPS:
            mm = re.match(r"^(\w+?)(%s)$" % pat, part)
            if mm and mm.group(1):
                part, op = mm.group(1), words
                break
        field = part[:1].lower() + part[1:]
        conds.append("%s %s%s" % (field, op, "" if op.startswith(("is set", "is empty", "is true", "is false"))
                                  else " the given value") + (" (ignoring case)" if ic else ""))
    if not conds:
        return None
    what = "%s rows" % entity if entity else "rows"
    if first:
        what = "the first %s %s" % (num, what) if num and num != "1" else "the first %s row" % (entity or "")
    if distinct:
        what = "distinct " + what
    if conds == ["id equals the given value"] and not first:
        return "Finds the %s row with the given id." % (entity or "") + \
            " Spring Data writes this query from the method's name."
    lead = {"count": "Counts", "exists": "Checks whether there are any", "delete": "Deletes",
            "remove": "Deletes"}.get(verb, "Finds")
    text = "%s %s whose %s" % (lead, what, conds[0])
    for j, c in zip(joins, conds[1:]):
        text += " %s whose %s" % (j, c)
    if order:
        o = re.sub(r"(Asc|Desc)$", "", order)
        text += ", sorted by %s%s" % (o[:1].lower() + o[1:], " (newest/largest first)" if order.endswith("Desc") else "")
    if pageable:
        text += ", one page at a time"
    return text + ". Spring Data writes this query from the method's name."
