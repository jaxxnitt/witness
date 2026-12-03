package dev.witness.evidence;

import dev.witness.frontend.FrontEnd;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.tools.JavaCompiler;
import javax.tools.ToolProvider;

/**
 * Differential execution (PRD §9.3, FR-11): compiles the head test suite against the base
 * and the head implementation and runs it on both. A test whose outcome differs is
 * direct, observed evidence that behaviour changed for that test's inputs.
 */
public final class DifferentialExecutor {

    public record Outcome(String status, String message) { }   // pass | fail | timeout | not_compilable | error

    public record Result(Map<String, Outcome> base, Map<String, Outcome> head, Map<String, String> testSources) {
        public SortedSet<String> testIds() {
            SortedSet<String> s = new TreeSet<>(base.keySet());
            s.addAll(head.keySet());
            return s;
        }
    }

    private static final Pattern TEST_METHOD = Pattern.compile("@Test\\b[^\\n]*\\n\\s*public\\s+void\\s+(\\w+)\\s*\\(");

    private final List<Path> extraRoots;
    private final String junitCp;
    private final Path work;

    public DifferentialExecutor(List<Path> extraRoots, String junitCp, Path work) {
        this.extraRoots = extraRoots;
        this.junitCp = junitCp;
        this.work = work;
    }

    public Result run(Path base, Path head) throws IOException, InterruptedException {
        TestSuite suite = suite(base, head);
        Map<String, Outcome> b = runVersion("base", base, suite);
        Map<String, Outcome> h = runVersion("head", head, suite);
        return new Result(b, h, suite.sources);
    }

    /** Test files come from head (the change's own tests) plus tests that exist only in base. */
    public TestSuite suite(Path base, Path head) throws IOException {
        TestSuite s = new TestSuite();
        Map<String, Path> byName = new TreeMap<>();
        for (Path p : FrontEnd.javaFiles(base.resolve("src/test/java"))) byName.put(base.resolve("src/test/java").relativize(p).toString(), p);
        for (Path p : FrontEnd.javaFiles(head.resolve("src/test/java"))) byName.put(head.resolve("src/test/java").relativize(p).toString(), p);
        for (Path p : byName.values()) {
            String src = Files.readString(p, StandardCharsets.UTF_8);
            String simple = p.getFileName().toString().replace(".java", "");
            if (simple.endsWith("Test")) {
                s.tests.add(p);
                s.sources.put(simple, src);
            } else {
                s.helpers.add(p);
            }
        }
        return s;
    }

    public static final class TestSuite {
        public final List<Path> tests = new ArrayList<>();
        public final List<Path> helpers = new ArrayList<>();
        public final Map<String, String> sources = new TreeMap<>();
    }

    public Map<String, Outcome> runVersion(String label, Path root, TestSuite suite) throws IOException, InterruptedException {
        Path dir = work.resolve(label);
        deleteRecursively(dir);
        Path mainOut = dir.resolve("main");
        Path helperOut = dir.resolve("helpers");
        Path testOut = dir.resolve("tests");
        Files.createDirectories(mainOut);
        Files.createDirectories(helperOut);
        Files.createDirectories(testOut);
        Map<String, Outcome> out = new TreeMap<>();

        List<Path> mainSrc = new ArrayList<>(FrontEnd.javaFiles(root.resolve("src/main/java")));
        for (Path extra : extraRoots) mainSrc.addAll(FrontEnd.javaFiles(extra));
        String err = javac(mainOut, junitCp, mainSrc);
        if (err != null) {
            for (Path t : suite.tests) markAll(out, t, "not_compilable", "main sources do not compile: " + firstLine(err));
            return out;
        }
        String cp = mainOut + File.pathSeparator + junitCp;
        if (!suite.helpers.isEmpty() && javac(helperOut, cp, suite.helpers) != null) {
            // fall back to this version's own helpers
            javac(helperOut, cp, FrontEnd.javaFiles(root.resolve("src/test/java")).stream()
                    .filter(p -> !p.getFileName().toString().endsWith("Test.java")).toList());
        }
        cp = cp + File.pathSeparator + helperOut;
        List<String> runnable = new ArrayList<>();
        for (Path t : suite.tests) {
            String e = javac(testOut, cp, List.of(t));
            if (e != null) {
                markAll(out, t, "not_compilable", firstLine(e));
            } else {
                runnable.add(fqcn(t));
            }
        }
        if (runnable.isEmpty()) return out;

        String probeCp = cp + File.pathSeparator + testOut + File.pathSeparator + selfLocation();
        List<String> cmd = new ArrayList<>(List.of(javaBin(), "-cp", probeCp, TestProbe.class.getName()));
        cmd.addAll(runnable);
        Process p = new ProcessBuilder(cmd).redirectErrorStream(true).start();
        byte[] bytes;
        boolean done = p.waitFor(120, TimeUnit.SECONDS);
        if (!done) p.destroyForcibly();
        bytes = p.getInputStream().readAllBytes();
        for (String line : new String(bytes, StandardCharsets.UTF_8).split("\n")) {
            if (!line.startsWith("RESULT\t")) continue;
            String[] f = line.split("\t", 4);
            out.put(f[1], new Outcome(f[2], f.length > 3 ? f[3].trim() : ""));
        }
        for (String cls : runnable) {
            String simple = cls.substring(cls.lastIndexOf('.') + 1);
            for (String m : testMethods(suite.sources.get(simple))) {
                out.putIfAbsent(simple + "#" + m, new Outcome("error", "no result reported"));
            }
        }
        return out;
    }

    private void markAll(Map<String, Outcome> out, Path testFile, String status, String msg) throws IOException {
        String simple = testFile.getFileName().toString().replace(".java", "");
        for (String m : testMethods(Files.readString(testFile, StandardCharsets.UTF_8))) {
            out.put(simple + "#" + m, new Outcome(status, msg));
        }
    }

    public static List<String> testMethods(String src) {
        List<String> out = new ArrayList<>();
        if (src == null) return out;
        Matcher m = TEST_METHOD.matcher(src);
        while (m.find()) out.add(m.group(1));
        return out;
    }

    static String fqcn(Path testFile) throws IOException {
        String src = Files.readString(testFile, StandardCharsets.UTF_8);
        Matcher m = Pattern.compile("^\\s*package\\s+([\\w.]+)\\s*;", Pattern.MULTILINE).matcher(src);
        String simple = testFile.getFileName().toString().replace(".java", "");
        return m.find() ? m.group(1) + "." + simple : simple;
    }

    /** Compiles in-process; returns null on success or the compiler output on failure. */
    public static String javac(Path out, String classpath, List<Path> files) {
        if (files.isEmpty()) return null;
        JavaCompiler c = ToolProvider.getSystemJavaCompiler();
        List<String> args = new ArrayList<>(List.of("-proc:none", "-nowarn", "-Xlint:none", "--release", "17",
                "-d", out.toString(), "-cp", classpath));
        files.forEach(f -> args.add(f.toString()));
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        int rc = c.run(null, new PrintStream(buf), new PrintStream(buf), args.toArray(String[]::new));
        return rc == 0 ? null : buf.toString(StandardCharsets.UTF_8);
    }

    static String firstLine(String s) {
        return s.lines().filter(l -> l.contains("error")).findFirst().orElse(s.lines().findFirst().orElse("")).trim();
    }

    static String javaBin() {
        return Path.of(System.getProperty("java.home"), "bin", "java").toString();
    }

    static String selfLocation() {
        try {
            return Path.of(TestProbe.class.getProtectionDomain().getCodeSource().getLocation().toURI()).toString();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    public static void deleteRecursively(Path p) throws IOException {
        if (!Files.exists(p)) return;
        try (var s = Files.walk(p)) {
            for (Path x : s.sorted(Comparator.reverseOrder()).toList()) Files.delete(x);
        }
    }
}
