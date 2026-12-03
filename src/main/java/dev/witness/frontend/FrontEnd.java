package dev.witness.frontend;

import com.sun.source.tree.*;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreePath;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;
import dev.witness.model.Facts;
import dev.witness.model.Facts.Span;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.*;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import javax.lang.model.element.*;
import javax.lang.model.type.TypeKind;
import javax.lang.model.type.TypeMirror;
import javax.lang.model.util.Types;
import javax.tools.*;

/**
 * Semantic front end (PRD §9 step [1]-[4]). Uses the JDK's own compiler (javac
 * {@code com.sun.source} API) so every symbol is resolved the way the compiler resolves
 * it, then extracts behaviour facts per method.
 */
public final class FrontEnd {

    public static final String ANALYZER_VERSION = "witness-frontend/0.1.0 (javac " + System.getProperty("java.version") + ")";

    public record Result(
            Map<String, Facts.Method> methods,
            List<Facts.Unknown> projectUnknowns,
            Map<String, List<String>> sourceLines,
            String contentHash) { }

    private static final Set<String> BEAN_ANNOTATIONS = Set.of("Service", "Component", "RestController", "Controller", "Repository");
    private static final Pattern MAPPING = Pattern.compile("(Get|Post|Put|Delete|Patch|Request)Mapping");
    private static final Pattern FIRST_STRING = Pattern.compile("\"([^\"]*)\"");

    private FrontEnd() { }

    /** Analyses {@code projectRoot/src/main/java}; {@code extraRoots} are compiled for symbol resolution only. */
    public static Result analyse(Path projectRoot, List<Path> extraRoots) throws IOException {
        Path srcRoot = projectRoot.resolve("src/main/java").toAbsolutePath().normalize();
        List<Path> files = javaFiles(srcRoot);
        List<Path> all = new ArrayList<>(files);
        for (Path extra : extraRoots) all.addAll(javaFiles(extra.toAbsolutePath().normalize()));

        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        DiagnosticCollector<JavaFileObject> diags = new DiagnosticCollector<>();
        StandardJavaFileManager fm = compiler.getStandardFileManager(diags, Locale.ROOT, StandardCharsets.UTF_8);
        List<String> options = List.of("-proc:none", "-Xlint:none", "--release", "17");
        JavacTask task = (JavacTask) compiler.getTask(null, fm, diags, options, null,
                fm.getJavaFileObjectsFromPaths(all));
        List<CompilationUnitTree> units = new ArrayList<>();
        task.parse().forEach(units::add);
        task.analyze();

        Trees trees = Trees.instance(task);
        Types types = task.getTypes();

        Set<String> projectTypes = new HashSet<>();
        for (CompilationUnitTree cu : units) {
            if (!inRoot(cu, srcRoot)) continue;
            String pkg = cu.getPackageName() == null ? "" : cu.getPackageName().toString();
            for (Tree t : cu.getTypeDecls()) {
                if (t instanceof ClassTree ct) collectTypeNames(pkg, ct, projectTypes);
            }
        }

        Map<String, Facts.Method> methods = new TreeMap<>();
        Map<String, List<String>> sourceLines = new TreeMap<>();
        for (CompilationUnitTree cu : units) {
            if (!inRoot(cu, srcRoot)) continue;
            String rel = rel(projectRoot, cu);
            sourceLines.put(rel, Files.readAllLines(Path.of(cu.getSourceFile().toUri()), StandardCharsets.UTF_8));
            new UnitScanner(cu, rel, trees, types, projectTypes, methods).scan(cu, null);
        }

        List<Facts.Unknown> projectUnknowns = new ArrayList<>();
        for (Diagnostic<? extends JavaFileObject> d : diags.getDiagnostics()) {
            if (d.getKind() != Diagnostic.Kind.ERROR || d.getSource() == null) continue;
            Path p = Path.of(d.getSource().toUri()).toAbsolutePath().normalize();
            if (!p.startsWith(srcRoot)) continue;
            String rel = projectRoot.toAbsolutePath().normalize().relativize(p).toString();
            int line = (int) d.getLineNumber();
            projectUnknowns.add(new Facts.Unknown("compile_error", d.getMessage(Locale.ROOT).lines().findFirst().orElse(""),
                    new Span(rel, line, line)));
        }
        fm.close();
        return new Result(methods, projectUnknowns, sourceLines, hashTree(projectRoot.resolve("src")));
    }

    private static void collectTypeNames(String prefix, ClassTree ct, Set<String> out) {
        String name = prefix.isEmpty() ? ct.getSimpleName().toString() : prefix + "." + ct.getSimpleName();
        out.add(name);
        for (Tree m : ct.getMembers()) if (m instanceof ClassTree inner) collectTypeNames(name, inner, out);
    }

    static boolean inRoot(CompilationUnitTree cu, Path root) {
        return Path.of(cu.getSourceFile().toUri()).toAbsolutePath().normalize().startsWith(root);
    }

    static String rel(Path projectRoot, CompilationUnitTree cu) {
        return projectRoot.toAbsolutePath().normalize()
                .relativize(Path.of(cu.getSourceFile().toUri()).toAbsolutePath().normalize()).toString();
    }

    public static List<Path> javaFiles(Path root) throws IOException {
        if (!Files.isDirectory(root)) return List.of();
        try (Stream<Path> s = Files.walk(root)) {
            return s.filter(p -> p.toString().endsWith(".java")).sorted().collect(Collectors.toList());
        }
    }

    /** SHA-256 over relative paths and contents of every file under {@code dir}, in sorted order. */
    public static String hashTree(Path dir) throws IOException {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            if (Files.isDirectory(dir)) {
                List<Path> files;
                try (Stream<Path> s = Files.walk(dir)) {
                    files = s.filter(Files::isRegularFile).sorted().collect(Collectors.toList());
                }
                for (Path f : files) {
                    md.update(dir.relativize(f).toString().getBytes(StandardCharsets.UTF_8));
                    md.update((byte) 0);
                    md.update(Files.readAllBytes(f));
                    md.update((byte) 0);
                }
            }
            return HexFormat.of().formatHex(md.digest());
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    // ------------------------------------------------------------------------------------

    private static final class UnitScanner extends TreePathScanner<Void, Void> {
        final CompilationUnitTree cu;
        final String rel;
        final Trees trees;
        final Types types;
        final SourcePositions pos;
        final Set<String> projectTypes;
        final Map<String, Facts.Method> out;

        UnitScanner(CompilationUnitTree cu, String rel, Trees trees, Types types, Set<String> projectTypes,
                    Map<String, Facts.Method> out) {
            this.cu = cu;
            this.rel = rel;
            this.trees = trees;
            this.types = types;
            this.pos = trees.getSourcePositions();
            this.projectTypes = projectTypes;
            this.out = out;
        }

        @Override
        public Void visitMethod(MethodTree mt, Void v) {
            Element e = trees.getElement(getCurrentPath());
            if (!(e instanceof ExecutableElement el)) return null;
            TypeElement owner = (TypeElement) el.getEnclosingElement();
            ClassTree ct = (ClassTree) getCurrentPath().getParentPath().getLeaf();
            if (mt.getBody() == null) return null;                                   // abstract / interface method
            if (isGeneratedRecordMember(mt)) return null;

            Facts.Method m = new Facts.Method();
            m.className = owner.getQualifiedName().toString();
            m.simpleClass = owner.getSimpleName().toString();
            m.isConstructor = el.getKind() == ElementKind.CONSTRUCTOR;
            m.name = m.isConstructor ? "<init>" : el.getSimpleName().toString();
            m.key = methodKey(el, types);
            m.display = displayName(el, types);
            m.isPublic = el.getModifiers().contains(Modifier.PUBLIC);
            m.synchronizedMethod = el.getModifiers().contains(Modifier.SYNCHRONIZED);
            m.span = span(mt);
            for (AnnotationTree a : ct.getModifiers().getAnnotations()) {
                m.classAnnotations.add(a.toString().trim());
                if (BEAN_ANNOTATIONS.contains(simpleAnnotationName(a))) m.beanClass = true;
            }
            for (AnnotationTree a : mt.getModifiers().getAnnotations()) {
                String text = a.toString().trim();
                m.annotations.add(text);
                Matcher mm = MAPPING.matcher(simpleAnnotationName(a));
                if (mm.matches()) {
                    Matcher path = FIRST_STRING.matcher(text);
                    String verb = mm.group(1).equals("Request") ? "ANY" : mm.group(1).toUpperCase(Locale.ROOT);
                    m.endpoint = verb + " " + (path.find() ? path.group(1) : "/");
                }
            }
            Collections.sort(m.annotations);
            m.signature = signature(el, mt);
            m.rawBody = mt.getBody().toString();

            MethodScanner ms = new MethodScanner(m, mt, el);
            ms.scan(new TreePath(getCurrentPath(), mt.getBody()), null);
            m.normalizedBody = ms.normalized();
            out.put(m.key, m);
            return null; // do not descend: lambdas/local classes are handled by MethodScanner
        }

        private boolean isGeneratedRecordMember(MethodTree mt) {
            // javac synthesises a compact constructor body for records; skip trees without a source position
            return pos.getStartPosition(cu, mt) < 0;
        }

        Span span(Tree t) {
            long s = pos.getStartPosition(cu, t);
            long e = pos.getEndPosition(cu, t);
            int sl = (int) cu.getLineMap().getLineNumber(Math.max(s, 0));
            int el = (int) cu.getLineMap().getLineNumber(Math.max(e - 1, s));
            return new Span(rel, sl, Math.max(sl, el));
        }

        String signature(ExecutableElement el, MethodTree mt) {
            StringBuilder sb = new StringBuilder();
            List<String> mods = el.getModifiers().stream().map(Object::toString).sorted().toList();
            sb.append(String.join(" ", mods)).append(' ');
            sb.append(types.erasure(el.getReturnType())).append(' ');
            sb.append(el.getSimpleName()).append('(');
            List<String> ps = new ArrayList<>();
            for (VariableTree p : mt.getParameters()) {
                String anns = p.getModifiers().getAnnotations().stream().map(a -> a.toString().trim())
                        .collect(Collectors.joining(" "));
                ps.add((anns.isEmpty() ? "" : anns + " ") + p.getType());
            }
            sb.append(String.join(", ", ps)).append(')');
            if (!el.getThrownTypes().isEmpty()) {
                sb.append(" throws ").append(el.getThrownTypes().stream().map(Object::toString).sorted()
                        .collect(Collectors.joining(", ")));
            }
            return sb.toString().trim();
        }

        boolean projectOwned(String qualified) {
            return projectTypes.contains(qualified);
        }

        // ---------------------------------------------------------------------------------

        private final class MethodScanner extends TreePathScanner<Void, Void> {
            final Facts.Method m;
            final MethodTree mt;
            final ExecutableElement el;
            final Deque<String> ctx = new ArrayDeque<>();
            final Deque<Tree> loops = new ArrayDeque<>();
            final LinkedHashSet<String> localNames = new LinkedHashSet<>();
            final Set<String> seenConfig = new HashSet<>();
            final Set<String> seenUnknown = new HashSet<>();
            int lambdaDepth;
            int syncDepth;

            MethodScanner(Facts.Method m, MethodTree mt, ExecutableElement el) {
                this.m = m;
                this.mt = mt;
                this.el = el;
                for (VariableTree p : mt.getParameters()) localNames.add(p.getName().toString());
                for (StatementTree st : mt.getBody().getStatements()) m.topLevelStatements.add(span(st));
            }

            String normalized() {
                String body = mt.getBody().toString();
                int i = 0;
                for (String name : localNames) {
                    body = body.replaceAll("\\b" + Pattern.quote(name) + "\\b", "\\$v" + i++);
                }
                return body.replaceAll("\\s+", " ").trim();
            }

            boolean conditional() {
                return !ctx.isEmpty();
            }

            String context() {
                return ctx.isEmpty() ? "" : ctx.peek();
            }

            int topIndex() {
                TreePath p = getCurrentPath();
                Tree prev = null;
                while (p != null) {
                    if (p.getLeaf() == mt.getBody() && prev != null) {
                        return mt.getBody().getStatements().indexOf(prev);
                    }
                    prev = p.getLeaf();
                    p = p.getParentPath();
                }
                return -1;
            }

            void scanWith(String c, Tree t) {
                if (t == null) return;
                ctx.push(c);
                scan(t, null);
                ctx.pop();
            }

            void scanPlain(Tree t) {
                if (t != null) scan(t, null);
            }

            static String strip(String cond) {
                String c = cond.trim();
                while (c.startsWith("(") && c.endsWith(")") && balanced(c.substring(1, c.length() - 1))) {
                    c = c.substring(1, c.length() - 1).trim();
                }
                return c;
            }

            static boolean balanced(String s) {
                int d = 0;
                for (char ch : s.toCharArray()) {
                    if (ch == '(') d++;
                    if (ch == ')' && --d < 0) return false;
                }
                return d == 0;
            }

            @Override
            public Void visitVariable(VariableTree node, Void v) {
                localNames.add(node.getName().toString());
                return super.visitVariable(node, v);
            }

            @Override
            public Void visitIf(IfTree node, Void v) {
                String cond = strip(node.getCondition().toString());
                scanPlain(node.getCondition());
                StatementTree then = node.getThenStatement();
                StatementTree only = then instanceof BlockTree b && b.getStatements().size() == 1 ? b.getStatements().get(0) : then;
                if (node.getElseStatement() == null && lambdaDepth == 0
                        && (only instanceof ReturnTree || only instanceof ThrowTree)) {
                    String action;
                    if (only instanceof ThrowTree tt) {
                        action = "throw " + simpleType(typeOf(tt.getExpression()));
                    } else {
                        ReturnTree rt = (ReturnTree) only;
                        action = rt.getExpression() == null ? "return" : "return " + rt.getExpression();
                    }
                    boolean topLevel = getCurrentPath().getParentPath().getLeaf() == mt.getBody();
                    m.guards.add(new Facts.Guard(cond, action, context(), topIndex(), topLevel, span(node)));
                }
                scanWith("inside if (" + cond + ")", then);
                scanWith("inside else of if (" + cond + ")", node.getElseStatement());
                return null;
            }

            private Void loop(Tree node, Tree init, Tree cond, Tree update, Tree body, String desc) {
                scanPlain(init);
                scanPlain(cond);
                loops.push(node);
                scanWith("inside loop (" + desc + ")", update);
                scanWith("inside loop (" + desc + ")", body);
                loops.pop();
                return null;
            }

            @Override
            public Void visitForLoop(ForLoopTree node, Void v) {
                for (StatementTree s : node.getInitializer()) scanPlain(s);
                String desc = node.getCondition() == null ? "forever" : strip(node.getCondition().toString());
                loops.push(node);
                scanWith("inside loop (" + desc + ")", node.getCondition());
                for (ExpressionStatementTree u : node.getUpdate()) scanWith("inside loop (" + desc + ")", u);
                scanWith("inside loop (" + desc + ")", node.getStatement());
                loops.pop();
                return null;
            }

            @Override
            public Void visitEnhancedForLoop(EnhancedForLoopTree node, Void v) {
                return loop(node, node.getVariable(), node.getExpression(), null, node.getStatement(),
                        "for " + node.getVariable().getName() + " : " + node.getExpression());
            }

            @Override
            public Void visitWhileLoop(WhileLoopTree node, Void v) {
                return loop(node, null, node.getCondition(), null, node.getStatement(), strip(node.getCondition().toString()));
            }

            @Override
            public Void visitDoWhileLoop(DoWhileLoopTree node, Void v) {
                return loop(node, null, node.getCondition(), null, node.getStatement(), strip(node.getCondition().toString()));
            }

            @Override
            public Void visitConditionalExpression(ConditionalExpressionTree node, Void v) {
                scanPlain(node.getCondition());
                String c = strip(node.getCondition().toString());
                scanWith("inside ternary (" + c + ")", node.getTrueExpression());
                scanWith("inside ternary (" + c + ")", node.getFalseExpression());
                return null;
            }

            @Override
            public Void visitSwitch(SwitchTree node, Void v) {
                scanPlain(node.getExpression());
                for (CaseTree c : node.getCases()) scanWith("inside switch case", c);
                return null;
            }

            @Override
            public Void visitSwitchExpression(SwitchExpressionTree node, Void v) {
                scanPlain(node.getExpression());
                for (CaseTree c : node.getCases()) scanWith("inside switch case", c);
                return null;
            }

            @Override
            public Void visitLambdaExpression(LambdaExpressionTree node, Void v) {
                lambdaDepth++;
                ctx.push("inside lambda");
                super.visitLambdaExpression(node, v);
                ctx.pop();
                lambdaDepth--;
                return null;
            }

            @Override
            public Void visitSynchronized(SynchronizedTree node, Void v) {
                scanPlain(node.getExpression());
                syncDepth++;
                scanPlain(node.getBlock());
                syncDepth--;
                return null;
            }

            @Override
            public Void visitTry(TryTree node, Void v) {
                for (Tree r : node.getResources()) scanPlain(r);
                int before = m.calls.size();
                scanPlain(node.getBlock());
                List<String> guarded = m.calls.subList(before, m.calls.size()).stream()
                        .map(Facts.Call::display).distinct().toList();
                // mark calls in the try block
                for (int i = before; i < m.calls.size(); i++) {
                    Facts.Call c = m.calls.get(i);
                    m.calls.set(i, new Facts.Call(c.targetKey(), c.display(), c.category(), c.unconditional(),
                            c.context(), true, c.viaInterface(), c.stmtIndex(), c.span()));
                }
                for (CatchTree ct : node.getCatches()) {
                    String exType = ct.getParameter().getType().toString();
                    String mode = catchMode(ct.getBlock());
                    boolean inLoop = !loops.isEmpty() && lambdaDepth == 0;
                    if (inLoop && !mode.equals("rethrown") && !mode.equals("fallback")) {
                        mode = "retried";
                        Tree loop = loops.peek();
                        m.retries.add(new Facts.Retry(simpleType(exType), guarded, loopBound(loop), backoff(loop), span(ct)));
                    }
                    m.catches.add(new Facts.Catch(simpleType(exType), mode, guarded, span(ct)));
                    scanWith("inside catch (" + simpleType(exType) + ")", ct);
                }
                scanPlain(node.getFinallyBlock());
                return null;
            }

            String catchMode(BlockTree block) {
                List<? extends StatementTree> st = block.getStatements();
                if (st.isEmpty()) return "swallowed";
                StatementTree last = st.get(st.size() - 1);
                if (last instanceof ThrowTree) return "rethrown";
                if (last instanceof ReturnTree) return "fallback";
                boolean onlyLogging = true;
                for (StatementTree s : st) {
                    if (!(s instanceof ExpressionStatementTree es && es.getExpression() instanceof MethodInvocationTree mi
                            && mi.getMethodSelect().toString().matches("(?i).*(log|logger|audit)\\w*\\.\\w+"))) {
                        onlyLogging = false;
                    }
                }
                return onlyLogging ? "swallowed" : "handled";
            }

            String loopBound(Tree loop) {
                if (loop instanceof ForLoopTree f && f.getCondition() != null) return strip(f.getCondition().toString());
                if (loop instanceof WhileLoopTree w) return strip(w.getCondition().toString());
                if (loop instanceof DoWhileLoopTree d) return strip(d.getCondition().toString());
                return "unbounded";
            }

            String backoff(Tree loop) {
                String[] found = {null};
                boolean[] sleeps = {false};
                new TreeScanner<Void, Void>() {
                    @Override
                    public Void visitCompoundAssignment(CompoundAssignmentTree n, Void v) {
                        if (n.getKind() == Tree.Kind.MULTIPLY_ASSIGNMENT || n.getKind() == Tree.Kind.LEFT_SHIFT_ASSIGNMENT) {
                            found[0] = n.toString();
                        }
                        return super.visitCompoundAssignment(n, v);
                    }

                    @Override
                    public Void visitMethodInvocation(MethodInvocationTree n, Void v) {
                        if (n.getMethodSelect().toString().endsWith("sleep")) sleeps[0] = true;
                        return super.visitMethodInvocation(n, v);
                    }
                }.scan(loop, null);
                if (found[0] != null && sleeps[0]) return "exponential (" + found[0] + ")";
                if (sleeps[0]) return "fixed delay";
                return "none";
            }

            @Override
            public Void visitMethodInvocation(MethodInvocationTree node, Void v) {
                Element e = trees.getElement(getCurrentPath());
                TypeMirror t = trees.getTypeMirror(getCurrentPath());
                if (!(e instanceof ExecutableElement target) || (t != null && t.getKind() == TypeKind.ERROR)) {
                    String d = node.getMethodSelect().toString();
                    if (seenUnknown.add("unresolved:" + d)) {
                        m.unknowns.add(new Facts.Unknown("unresolved_symbol", d, span(node)));
                    }
                    return super.visitMethodInvocation(node, v);
                }
                TypeElement owner = (TypeElement) target.getEnclosingElement();
                String category = category(target, owner);
                if (category != null) {
                    if (category.equals("reflection")) {
                        String d = owner.getSimpleName() + "." + target.getSimpleName();
                        if (seenUnknown.add("reflection:" + d)) {
                            m.unknowns.add(new Facts.Unknown("reflection", d, span(node)));
                        }
                    } else {
                        boolean viaInterface = owner.getKind() == ElementKind.INTERFACE
                                && projectOwned(owner.getQualifiedName().toString());
                        String disp = target.getKind() == ElementKind.CONSTRUCTOR ? owner.getSimpleName() + "(..)"
                                : owner.getSimpleName() + "." + target.getSimpleName() + "(..)";
                        m.calls.add(new Facts.Call(methodKey(target, types), disp,
                                category, !conditional(), context(), false, viaInterface, topIndex(), span(node)));
                    }
                }
                return super.visitMethodInvocation(node, v);
            }

            String category(ExecutableElement target, TypeElement owner) {
                if (target.getKind() == ElementKind.CONSTRUCTOR) {
                    // this(...) delegation matters (defaults are applied there); object creation is not a behaviour fact here
                    return m.isConstructor && projectOwned(q(owner)) ? "delegation" : null;
                }
                String q = owner.getQualifiedName().toString();
                String s = owner.getSimpleName().toString();
                String n = target.getSimpleName().toString();
                if (q.equals("java.lang.Class") && (n.equals("forName") || n.startsWith("getDeclared") || n.startsWith("getMethod")
                        || n.equals("newInstance"))) return "reflection";
                if (q.startsWith("java.lang.reflect.")) return "reflection";
                if (n.equals("sleep")) return "timing";
                if (s.endsWith("Repository") || s.endsWith("Dao")) {
                    return n.startsWith("find") || n.startsWith("get") || n.startsWith("exists") || n.startsWith("count")
                            ? "db_read" : "db_write";
                }
                if (s.endsWith("Gateway") || s.endsWith("Client") || q.contains("RestTemplate") || q.startsWith("java.net.http")) {
                    return "network";
                }
                if (s.contains("Kafka") || s.endsWith("Publisher") || s.endsWith("Producer")) return "messaging";
                if (s.endsWith("Logger") || s.equals("Log") || q.startsWith("org.slf4j")) return "logging";
                if (q.startsWith("java.nio.file") || q.equals("java.io.File")) return "filesystem";
                if (projectOwned(q)) {
                    boolean noArgs = target.getParameters().isEmpty();
                    if (n.startsWith("set") && target.getParameters().size() == 1) return "entity_mutation";
                    if (noArgs && (n.startsWith("get") || n.startsWith("is") || owner.getKind() == ElementKind.RECORD)) return null;
                    return "call";
                }
                return null;
            }

            @Override
            public Void visitThrow(ThrowTree node, Void v) {
                if (lambdaDepth == 0) {
                    m.throwsList.add(new Facts.Throw(simpleType(typeOf(node.getExpression())), !conditional(), context(),
                            topIndex(), span(node)));
                    recordEarlyExit();
                }
                return super.visitThrow(node, v);
            }

            @Override
            public Void visitReturn(ReturnTree node, Void v) {
                if (lambdaDepth == 0) recordEarlyExit();
                return super.visitReturn(node, v);
            }

            void recordEarlyExit() {
                int idx = topIndex();
                int last = mt.getBody().getStatements().size() - 1;
                if (idx >= 0 && idx < last && !m.earlyExitStmts.contains(idx)) m.earlyExitStmts.add(idx);
            }

            @Override
            public Void visitAssignment(AssignmentTree node, Void v) {
                fieldWrite(node.getVariable(), node);
                return super.visitAssignment(node, v);
            }

            @Override
            public Void visitCompoundAssignment(CompoundAssignmentTree node, Void v) {
                fieldWrite(node.getVariable(), node);
                return super.visitCompoundAssignment(node, v);
            }

            @Override
            public Void visitUnary(UnaryTree node, Void v) {
                switch (node.getKind()) {
                    case POSTFIX_INCREMENT, PREFIX_INCREMENT, POSTFIX_DECREMENT, PREFIX_DECREMENT ->
                            fieldWrite(node.getExpression(), node);
                    default -> { }
                }
                return super.visitUnary(node, v);
            }

            void fieldWrite(ExpressionTree target, Tree node) {
                if (m.isConstructor) return;
                Element fe = trees.getElement(new TreePath(getCurrentPath(), target));
                if (fe != null && fe.getKind() == ElementKind.FIELD) {
                    String name = fe.getEnclosingElement().getSimpleName() + "." + fe.getSimpleName();
                    boolean shared = m.beanClass && !fe.getModifiers().contains(Modifier.STATIC) || fe.getModifiers().contains(Modifier.STATIC);
                    m.fieldWrites.add(new Facts.FieldWrite(name, shared, syncDepth > 0 || m.synchronizedMethod, span(node)));
                }
            }

            @Override
            public Void visitIdentifier(IdentifierTree node, Void v) {
                configRead(node);
                return super.visitIdentifier(node, v);
            }

            @Override
            public Void visitMemberSelect(MemberSelectTree node, Void v) {
                configRead(node);
                return super.visitMemberSelect(node, v);
            }

            void configRead(Tree node) {
                Element fe = trees.getElement(getCurrentPath());
                if (fe == null || fe.getKind() != ElementKind.FIELD) return;
                for (AnnotationMirror am : fe.getAnnotationMirrors()) {
                    if (!am.getAnnotationType().asElement().getSimpleName().contentEquals("Value")) continue;
                    String key = am.getElementValues().values().stream().map(x -> String.valueOf(x.getValue()))
                            .findFirst().orElse("?");
                    String field = fe.getEnclosingElement().getSimpleName() + "." + fe.getSimpleName();
                    if (seenConfig.add(field)) m.configReads.add(new Facts.ConfigRead(field, key, span(node)));
                }
            }

            TypeMirror typeOf(ExpressionTree e) {
                return trees.getTypeMirror(new TreePath(getCurrentPath(), e));
            }
        }

        String simpleType(TypeMirror t) {
            if (t == null) return "?";
            return simpleType(types.erasure(t).toString());
        }

        static String simpleType(String qualified) {
            String q = qualified.trim();
            if (q.contains("|")) {
                return Arrays.stream(q.split("\\|")).map(x -> simpleType(x.trim())).collect(Collectors.joining(" | "));
            }
            int i = q.lastIndexOf('.');
            return i < 0 ? q : q.substring(i + 1);
        }

        static String simpleAnnotationName(AnnotationTree a) {
            String n = a.getAnnotationType().toString();
            int i = n.lastIndexOf('.');
            return i < 0 ? n : n.substring(i + 1);
        }
    }

    static String q(TypeElement t) {
        return t.getQualifiedName().toString();
    }

    public static String methodKey(ExecutableElement el, Types types) {
        TypeElement owner = (TypeElement) el.getEnclosingElement();
        String name = el.getKind() == ElementKind.CONSTRUCTOR ? "<init>" : el.getSimpleName().toString();
        String params = el.getParameters().stream().map(p -> types.erasure(p.asType()).toString())
                .collect(Collectors.joining(","));
        return owner.getQualifiedName() + "#" + name + "(" + params + ")";
    }

    static String displayName(ExecutableElement el, Types types) {
        TypeElement owner = (TypeElement) el.getEnclosingElement();
        String name = el.getKind() == ElementKind.CONSTRUCTOR ? owner.getSimpleName().toString() : el.getSimpleName().toString();
        String params = el.getParameters().stream().map(p -> {
            String s = types.erasure(p.asType()).toString();
            int i = s.lastIndexOf('.');
            return i < 0 ? s : s.substring(i + 1);
        }).collect(Collectors.joining(", "));
        return el.getKind() == ElementKind.CONSTRUCTOR
                ? owner.getSimpleName() + "(" + params + ")"
                : owner.getSimpleName() + "." + name + "(" + params + ")";
    }
}
