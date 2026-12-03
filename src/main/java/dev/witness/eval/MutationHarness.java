package dev.witness.eval;

import com.sun.source.tree.*;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.Trees;
import dev.witness.Json;
import dev.witness.Vbe;
import dev.witness.change.ChangeEngine;
import dev.witness.evidence.DifferentialExecutor;
import dev.witness.frontend.FrontEnd;
import dev.witness.render.Renderer;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.stream.Stream;
import javax.lang.model.element.Element;
import javax.lang.model.element.ExecutableElement;
import javax.tools.*;

/**
 * Mutation sensitivity (PRD §13.2): seed behaviour-changing mutants into the methods a
 * correct change touched, then ask whether the VBE for base -> mutant differs visibly
 * from the VBE for base -> correct head. A mutant the VBE does not reflect is a silent
 * omission: the explanation would have let that defect through unnoticed.
 */
public final class MutationHarness {

    public record Mutant(String id, String operator, String file, int start, int end, String replacement,
                         String description, String method) { }

    private MutationHarness() { }

    public static void run(Path base, Path head, List<Path> extra, String junitCp, Path out, Path work, int limit) throws Exception {
        long t0 = System.nanoTime();
        DifferentialExecutor dx = new DifferentialExecutor(extra, junitCp, work.resolve("tests"));
        FrontEnd.Result b = FrontEnd.analyse(base, extra);
        FrontEnd.Result h = FrontEnd.analyse(head, extra);
        DifferentialExecutor.TestSuite suite = dx.suite(base, head);
        Map<String, DifferentialExecutor.Outcome> baseOutcomes = dx.runVersion("base", base, suite);
        Map<String, DifferentialExecutor.Outcome> headOutcomes = dx.runVersion("head", head, suite);
        DifferentialExecutor.Result tr = new DifferentialExecutor.Result(baseOutcomes, headOutcomes, suite.sources);

        Vbe.Options staticOpts = new Vbe.Options(base, head, extra, false, junitCp, null, work);
        Vbe.Options fullOpts = new Vbe.Options(base, head, extra, true, junitCp, null, work);
        Vbe refStatic = Vbe.assemble(staticOpts, b, h, null);
        Vbe refFull = Vbe.assemble(fullOpts, b, h, tr);

        // Determinism check (NFR-2): a fresh analysis of the same inputs must reproduce the VBE id.
        Vbe again = Vbe.assemble(fullOpts, FrontEnd.analyse(base, extra), FrontEnd.analyse(head, extra), tr);
        boolean deterministic = again.vbeId.equals(refFull.vbeId);

        Files.createDirectories(out.resolve("reference"));
        Files.writeString(out.resolve("reference/vbe.json"), Json.write(refFull.toJson()));
        Files.writeString(out.resolve("reference/vbe.md"), Renderer.markdown(refFull));
        Files.writeString(out.resolve("reference/vbe.html"), Renderer.html(refFull));

        ChangeEngine.ChangeSet cs = ChangeEngine.diff(b.methods(), h.methods());
        List<Mutant> mutants = generate(head, extra, new HashSet<>(cs.changedHeadKeys()));
        if (mutants.size() > limit) mutants = mutants.subList(0, limit);
        System.out.println("reference VBE: " + refFull.claims.size() + " claims; " + mutants.size() + " candidate mutants");

        Path mdir = work.resolve("mutant");
        List<Map<String, Object>> rows = new ArrayList<>();
        int n = 0;
        for (Mutant m : mutants) {
            n++;
            DifferentialExecutor.deleteRecursively(mdir);
            copyTree(head.resolve("src"), mdir.resolve("src"));
            Path file = mdir.resolve(m.file());
            String src = Files.readString(file, StandardCharsets.UTF_8);
            Files.writeString(file, src.substring(0, m.start()) + m.replacement() + src.substring(m.end()), StandardCharsets.UTF_8);

            Map<String, Object> row = new LinkedHashMap<>();
            row.put("id", m.id());
            row.put("operator", m.operator());
            row.put("method", m.method());
            row.put("description", m.description());
            row.put("location", m.file() + "@" + m.start());

            List<Path> mainSrc = new ArrayList<>(FrontEnd.javaFiles(mdir.resolve("src/main/java")));
            for (Path e : extra) mainSrc.addAll(FrontEnd.javaFiles(e));
            Path tmpOut = work.resolve("compile-check");
            DifferentialExecutor.deleteRecursively(tmpOut);
            Files.createDirectories(tmpOut);
            if (DifferentialExecutor.javac(tmpOut, junitCp, mainSrc) != null) {
                row.put("result", "stillborn");
                rows.add(row);
                continue;
            }

            FrontEnd.Result hm = FrontEnd.analyse(mdir, extra);
            Vbe vStatic = Vbe.assemble(staticOpts, b, hm, null);
            boolean staticExposed = !vStatic.fingerprints().equals(refStatic.fingerprints());

            Map<String, DifferentialExecutor.Outcome> mo = dx.runVersion("mutant", mdir, suite);
            List<String> flipped = new ArrayList<>();
            for (String id : new TreeSet<>(headOutcomes.keySet())) {
                String a = headOutcomes.get(id).status();
                String c = mo.containsKey(id) ? mo.get(id).status() : "absent";
                if (!a.equals(c)) flipped.add(id + " " + a + "->" + c);
            }
            Vbe vFull = Vbe.assemble(fullOpts, b, hm, new DifferentialExecutor.Result(baseOutcomes, mo, suite.sources));
            boolean visible = !vFull.fingerprints().equals(refFull.fingerprints());

            SortedSet<String> diff = new TreeSet<>(vStatic.fingerprints());
            diff.removeAll(refStatic.fingerprints());
            row.put("result", visible ? "exposed" : "silent");
            row.put("exposed_by_static_claims", staticExposed);
            row.put("exposed_by_tests", !flipped.isEmpty());
            row.put("new_or_changed_static_claims", diff.stream().map(s -> s.substring(s.lastIndexOf('|') + 1)).limit(3).toList());
            row.put("test_flips", flipped);
            rows.add(row);
            System.out.printf("[%d/%d] %-22s %-8s %s%n", n, mutants.size(), m.operator(), row.get("result"), m.description());
        }

        Map<String, Object> summary = summarise(rows);
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("reference_vbe_id", refFull.vbeId);
        result.put("deterministic_rerun_identical", deterministic);
        result.put("reference_claims", refFull.claims.size());
        result.put("runtime_seconds", (System.nanoTime() - t0) / 1_000_000_000L);
        result.put("summary", summary);
        result.put("mutants", rows);
        Files.writeString(out.resolve("mutation-results.json"), Json.write(result));
        Files.writeString(out.resolve("mutation-results.md"), markdown(result, rows));
        System.out.println(Json.write(summary));
    }

    // ------------------------------------------------------------------------------------

    @SuppressWarnings("unchecked")
    static Map<String, Object> summarise(List<Map<String, Object>> rows) {
        Map<String, int[]> byOp = new TreeMap<>();   // live, visible, static, tests
        int[] total = new int[5];                    // live, visible, static, tests, stillborn
        for (Map<String, Object> r : rows) {
            int[] a = byOp.computeIfAbsent((String) r.get("operator"), k -> new int[5]);
            if (r.get("result").equals("stillborn")) { a[4]++; total[4]++; continue; }
            a[0]++; total[0]++;
            if (r.get("result").equals("exposed")) { a[1]++; total[1]++; }
            if (Boolean.TRUE.equals(r.get("exposed_by_static_claims"))) { a[2]++; total[2]++; }
            if (Boolean.TRUE.equals(r.get("exposed_by_tests"))) { a[3]++; total[3]++; }
        }
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("live_mutants", total[0]);
        s.put("stillborn_mutants", total[4]);
        s.put("visible_in_vbe", total[1]);
        s.put("visible_in_vbe_pct", pct(total[1], total[0]));
        s.put("static_claims_only_pct", pct(total[2], total[0]));
        s.put("tests_only_pct", pct(total[3], total[0]));
        Map<String, Object> ops = new LinkedHashMap<>();
        for (Map.Entry<String, int[]> e : byOp.entrySet()) {
            int[] a = e.getValue();
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("live", a[0]);
            o.put("visible", a[1]);
            o.put("static", a[2]);
            o.put("tests", a[3]);
            o.put("stillborn", a[4]);
            ops.put(e.getKey(), o);
        }
        s.put("by_operator", ops);
        return s;
    }

    static String pct(int a, int b) {
        return b == 0 ? "n/a" : String.format(Locale.ROOT, "%.1f", 100.0 * a / b);
    }

    @SuppressWarnings("unchecked")
    static String markdown(Map<String, Object> result, List<Map<String, Object>> rows) {
        Map<String, Object> s = (Map<String, Object>) result.get("summary");
        StringBuilder sb = new StringBuilder("# Mutation sensitivity results\n\n");
        sb.append("- live mutants: ").append(s.get("live_mutants")).append(" (stillborn, i.e. not compiling: ").append(s.get("stillborn_mutants")).append(")\n");
        sb.append("- visible in the VBE (static claims or test evidence): **").append(s.get("visible_in_vbe")).append(" (").append(s.get("visible_in_vbe_pct")).append("%)**\n");
        sb.append("- visible through static claims alone: ").append(s.get("static_claims_only_pct")).append("%\n");
        sb.append("- visible through the existing tests alone: ").append(s.get("tests_only_pct")).append("%\n");
        sb.append("- deterministic re-run produced an identical VBE id: ").append(result.get("deterministic_rerun_identical")).append("\n\n");
        sb.append("| Operator | Live | Visible | Static | Tests |\n|---|---:|---:|---:|---:|\n");
        for (Map.Entry<String, Object> e : ((Map<String, Object>) s.get("by_operator")).entrySet()) {
            Map<String, Object> o = (Map<String, Object>) e.getValue();
            sb.append("| ").append(e.getKey()).append(" | ").append(o.get("live")).append(" | ").append(o.get("visible")).append(" | ")
                    .append(o.get("static")).append(" | ").append(o.get("tests")).append(" |\n");
        }
        sb.append("\n## Silent mutants (missed by the VBE)\n\n");
        boolean any = false;
        for (Map<String, Object> r : rows) {
            if (!"silent".equals(r.get("result"))) continue;
            any = true;
            sb.append("- `").append(r.get("id")).append("` ").append(r.get("operator")).append(" in `").append(r.get("method")).append("`: ").append(r.get("description")).append('\n');
        }
        if (!any) sb.append("None.\n");
        return sb.toString();
    }

    // ------------------------------------------------------------------------------------ generation

    static List<Mutant> generate(Path head, List<Path> extra, Set<String> changedKeys) throws IOException {
        Path srcRoot = head.resolve("src/main/java").toAbsolutePath().normalize();
        List<Path> files = new ArrayList<>(FrontEnd.javaFiles(srcRoot));
        for (Path e : extra) files.addAll(FrontEnd.javaFiles(e));
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        StandardJavaFileManager fm = compiler.getStandardFileManager(null, Locale.ROOT, StandardCharsets.UTF_8);
        JavacTask task = (JavacTask) compiler.getTask(null, fm, d -> { }, List.of("-proc:none", "--release", "17"), null,
                fm.getJavaFileObjectsFromPaths(files));
        List<CompilationUnitTree> units = new ArrayList<>();
        task.parse().forEach(units::add);
        task.analyze();
        Trees trees = Trees.instance(task);
        List<Mutant> out = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        for (CompilationUnitTree cu : units) {
            Path p = Path.of(cu.getSourceFile().toUri()).toAbsolutePath().normalize();
            if (!p.startsWith(srcRoot)) continue;
            String rel = head.toAbsolutePath().normalize().relativize(p).toString();
            String content = Files.readString(p, StandardCharsets.UTF_8);
            new TreePathScanner<Void, Void>() {
                @Override
                public Void visitMethod(MethodTree mt, Void v) {
                    Element e = trees.getElement(getCurrentPath());
                    if (e instanceof ExecutableElement el && mt.getBody() != null) {
                        String key = FrontEnd.methodKey(el, task.getTypes());
                        if (changedKeys.contains(key)) {
                            String owner = key.substring(0, key.indexOf('#'));
                            String disp = owner.substring(owner.lastIndexOf('.') + 1) + "." + el.getSimpleName();
                            new Gen(cu, trees.getSourcePositions(), content, rel, disp, out, seen).scan(getCurrentPath(), null);
                        }
                    }
                    return null;
                }
            }.scan(cu, null);
        }
        fm.close();
        out.sort(Comparator.comparing(Mutant::file).thenComparingInt(Mutant::start).thenComparing(Mutant::operator));
        List<Mutant> numbered = new ArrayList<>();
        int i = 1;
        for (Mutant m : out) {
            numbered.add(new Mutant(String.format("M-%03d", i++), m.operator(), m.file(), m.start(), m.end(), m.replacement(),
                    m.description(), m.method()));
        }
        return numbered;
    }

    private static final class Gen extends TreePathScanner<Void, Void> {
        final CompilationUnitTree cu;
        final SourcePositions pos;
        final String content;
        final String file;
        final String method;
        final List<Mutant> out;
        final Set<String> seen;
        int annotationDepth;

        Gen(CompilationUnitTree cu, SourcePositions pos, String content, String file, String method, List<Mutant> out, Set<String> seen) {
            this.cu = cu;
            this.pos = pos;
            this.content = content;
            this.file = file;
            this.method = method;
            this.out = out;
            this.seen = seen;
        }

        int s(Tree t) { return (int) pos.getStartPosition(cu, t); }
        int e(Tree t) { return (int) pos.getEndPosition(cu, t); }
        boolean positioned(Tree t) { return s(t) >= 0 && e(t) > s(t); }
        String text(Tree t) { return positioned(t) ? content.substring(s(t), e(t)) : ""; }
        int line(Tree t) { return (int) cu.getLineMap().getLineNumber(s(t)); }

        void add(String op, Tree t, String replacement, String desc) {
            if (!positioned(t)) return; // compiler-synthesised (e.g. implicit super())
            add(op, s(t), e(t), replacement, desc, line(t));
        }

        void add(String op, int start, int end, String replacement, String desc, int line) {
            if (start < 0 || end <= start) return;
            if (!seen.add(file + ":" + start + ":" + end + ":" + replacement)) return;
            out.add(new Mutant("", op, file, start, end, replacement, desc + " (line " + line + ")", method));
        }

        static String clip(String s) {
            String one = s.replaceAll("\\s+", " ").trim();
            return one.length() > 70 ? one.substring(0, 67) + "..." : one;
        }

        @Override
        public Void visitAnnotation(AnnotationTree node, Void v) {
            String name = node.getAnnotationType().toString();
            if (getCurrentPath().getParentPath().getParentPath().getLeaf() instanceof MethodTree
                    && (name.endsWith("Transactional") || name.endsWith("Mapping"))) {
                add("DROP_ANNOTATION", node, "", "remove " + clip(text(node)));
            }
            annotationDepth++;
            super.visitAnnotation(node, v);
            annotationDepth--;
            return null;
        }

        @Override
        public Void visitExpressionStatement(ExpressionStatementTree node, Void v) {
            ExpressionTree x = node.getExpression();
            if (x instanceof MethodInvocationTree) {
                add("DELETE_CALL", node, ";", "delete call `" + clip(text(node)) + "`");
            } else if (x instanceof UnaryTree || x instanceof CompoundAssignmentTree || x instanceof AssignmentTree) {
                add("DELETE_STATE_UPDATE", node, ";", "delete update `" + clip(text(node)) + "`");
            }
            return super.visitExpressionStatement(node, v);
        }

        @Override
        public Void visitCatch(CatchTree node, Void v) {
            if (!node.getBlock().getStatements().isEmpty()) {
                add("SWALLOW_EXCEPTION", node.getBlock(), "{ }", "empty the catch (" + node.getParameter().getType() + ") handler");
            }
            return super.visitCatch(node, v);
        }

        @Override
        public Void visitIf(IfTree node, Void v) {
            ExpressionTree c = node.getCondition();
            String inner = text(c);
            add("NEGATE_CONDITION", c, "(!" + inner + ")", "negate if " + clip(inner));
            StatementTree then = node.getThenStatement();
            StatementTree only = then instanceof BlockTree bt && bt.getStatements().size() == 1 ? bt.getStatements().get(0) : then;
            if (node.getElseStatement() == null && (only instanceof ReturnTree || only instanceof ThrowTree)) {
                add("REMOVE_GUARD", node, ";", "remove guard if " + clip(inner));
            }
            return super.visitIf(node, v);
        }

        @Override
        public Void visitBinary(BinaryTree node, Void v) {
            String op = switch (node.getKind()) {
                case LESS_THAN -> "<=";
                case LESS_THAN_EQUAL -> "<";
                case GREATER_THAN -> ">=";
                case GREATER_THAN_EQUAL -> ">";
                case EQUAL_TO -> "!=";
                case NOT_EQUAL_TO -> "==";
                default -> null;
            };
            if (op != null) {
                String repl = text(node.getLeftOperand()) + " " + op + " " + text(node.getRightOperand());
                add(op.contains("=") && (op.equals("==") || op.equals("!=")) ? "NEGATE_EQUALITY" : "BOUNDARY",
                        node, repl, "`" + clip(text(node)) + "` -> `" + clip(repl) + "`");
            }
            return super.visitBinary(node, v);
        }

        @Override
        public Void visitLiteral(LiteralTree node, Void v) {
            if (annotationDepth == 0 && (node.getKind() == Tree.Kind.INT_LITERAL || node.getKind() == Tree.Kind.LONG_LITERAL)) {
                long val = ((Number) node.getValue()).longValue();
                String repl = (val + 1) + (node.getKind() == Tree.Kind.LONG_LITERAL ? "L" : "");
                add("CHANGE_CONSTANT", node, repl, "literal " + text(node) + " -> " + repl);
            }
            return super.visitLiteral(node, v);
        }

        @Override
        public Void visitCompoundAssignment(CompoundAssignmentTree node, Void v) {
            if (node.getKind() == Tree.Kind.MULTIPLY_ASSIGNMENT) {
                String t = text(node);
                add("ARITHMETIC", node, t.replaceFirst("\\*=", "+="), "`" + clip(t) + "` -> `*=` becomes `+=`");
            }
            return super.visitCompoundAssignment(node, v);
        }

        @Override
        public Void visitUnary(UnaryTree node, Void v) {
            if (node.getKind() == Tree.Kind.POSTFIX_INCREMENT) {
                add("ARITHMETIC", node, text(node.getExpression()) + "--", "`" + text(node) + "` -> decrement");
            }
            return super.visitUnary(node, v);
        }
    }

    static void copyTree(Path from, Path to) throws IOException {
        try (Stream<Path> s = Files.walk(from)) {
            for (Path p : s.toList()) {
                Path target = to.resolve(from.relativize(p).toString());
                if (Files.isDirectory(p)) Files.createDirectories(target);
                else Files.copy(p, target);
            }
        }
    }
}
