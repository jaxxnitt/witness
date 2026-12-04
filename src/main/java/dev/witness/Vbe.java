package dev.witness;

import dev.witness.audit.Auditor;
import dev.witness.change.ChangeEngine;
import dev.witness.claims.Claim;
import dev.witness.claims.ClaimBuilder;
import dev.witness.evidence.DifferentialExecutor;
import dev.witness.frontend.FrontEnd;
import dev.witness.model.Facts;
import dev.witness.trace.AgentTrace;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.*;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/**
 * Verified Behavioural Explanation: the pipeline that builds one, and the
 * resulting artefact. Pinned to (base hash, head hash, analyser version, config hash)
 * and content-addressed, so the same inputs always reproduce the same VBE.
 */
public final class Vbe {

    public record Options(Path base, Path head, List<Path> extraRoots, boolean runTests, String junitCp,
                          Path trace, Path work) { }

    public String vbeId;
    public final Map<String, Object> pin = new LinkedHashMap<>();
    public String verdict;
    public final List<Claim> claims = new ArrayList<>();
    public final List<Map<String, Object>> projectUnknowns = new ArrayList<>();
    public final Map<String, Object> coverage = new LinkedHashMap<>();
    public final List<Map<String, Object>> downstream = new ArrayList<>();
    public final List<String> refactorOnly = new ArrayList<>();
    public final Map<String, Object> tests = new LinkedHashMap<>();
    public Map<String, Object> agentContext;
    public final List<Auditor.Note> audit = new ArrayList<>();
    public Map<String, List<String>> headSources = Map.of();
    public Map<String, List<String>> baseSources = Map.of();
    public DifferentialExecutor.Result testResult;

    private static final List<String> KIND_ORDER = Claim.KINDS;

    public static Vbe build(Options o) throws Exception {
        FrontEnd.Result b = FrontEnd.analyse(o.base(), o.extraRoots());
        FrontEnd.Result h = FrontEnd.analyse(o.head(), o.extraRoots());
        DifferentialExecutor.Result tr = null;
        if (o.runTests()) {
            tr = new DifferentialExecutor(o.extraRoots(), o.junitCp(), o.work()).run(o.base(), o.head());
        }
        return assemble(o, b, h, tr);
    }

    public static Vbe assemble(Options o, FrontEnd.Result b, FrontEnd.Result h, DifferentialExecutor.Result tr) throws Exception {
        Vbe v = new Vbe();
        v.headSources = h.sourceLines();
        v.baseSources = b.sourceLines();
        v.testResult = tr;
        ChangeEngine.ChangeSet cs = ChangeEngine.diff(b.methods(), h.methods());
        v.refactorOnly.addAll(cs.refactorOnly());
        List<Claim> claims = new ArrayList<>(ClaimBuilder.build(cs, h.methods()));

        Set<String> changedKeys = new TreeSet<>(cs.changedHeadKeys());
        if (tr != null) claims.addAll(testClaims(v, tr, claims, h.methods(), changedKeys));

        Map<String, List<String>> ops = operations(h.methods());
        for (Claim c : claims) {
            List<String> eps = ops.getOrDefault(c.subjectKey, List.of());
            c.operation = eps.isEmpty() ? "internal (no HTTP entry point reaches it)" : String.join(", ", eps);
        }

        claims.sort(Comparator.comparing((Claim c) -> c.subjectKey)
                .thenComparing(c -> KIND_ORDER.indexOf(c.kind))
                .thenComparing(c -> c.changeStatus)
                .thenComparing(c -> c.statement));
        int ci = 1;
        int ei = 1;
        for (Claim c : claims) {
            c.id = String.format("C-%04d", ci++);
            for (Claim.Evidence e : c.evidence) e.id = String.format("E-%04d", ei++);
        }
        v.audit.addAll(Auditor.audit(claims, h.methods()));
        v.claims.addAll(claims);

        for (Facts.Unknown u : h.projectUnknowns()) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("reason", u.reason());
            m.put("detail", u.detail());
            m.put("location", u.span().label());
            v.projectUnknowns.add(m);
        }

        v.downstream.addAll(downstream(h.methods(), changedKeys));
        v.coverage.putAll(coverage(v, cs, h.methods(), tr));

        long unknowns = claims.stream().filter(Claim::isUnknown).count() + v.projectUnknowns.size();
        int gaps = ((List<?>) v.coverage.get("gaps")).size();
        v.verdict = unknowns + gaps > 0
                ? "Needs targeted inspection: " + unknowns + " unknown" + (unknowns == 1 ? "" : "s") + ", " + gaps + " coverage gap" + (gaps == 1 ? "" : "s")
                : "No unknowns or gaps. Explanation-only approval stays disabled: no change class has passed the human study";

        if (o.trace() != null) {
            Set<String> files = new TreeSet<>();
            for (Claim c : claims) if (c.headMethod != null) files.add(c.headMethod.span.file());
            for (Facts.Method m : cs.removed()) files.add(m.span.file());
            v.agentContext = AgentTrace.assess(AgentTrace.read(o.trace()), files);
        }

        String config = "tests=" + o.runTests() + ";extraRoots=" + o.extraRoots().size() + ";downstreamHops=1";
        v.pin.put("base_content_sha256", b.contentHash());
        v.pin.put("head_content_sha256", h.contentHash());
        v.pin.put("analyzer", FrontEnd.ANALYZER_VERSION.replaceAll(" \\(javac .*\\)", "") + " (javac " + Runtime.version().feature() + ")");
        v.pin.put("config_sha256", sha256(config));
        v.vbeId = sha256(Json.write(v.contentForHash()));
        return v;
    }

    // ------------------------------------------------------------------------------------

    private static List<Claim> testClaims(Vbe v, DifferentialExecutor.Result tr, List<Claim> staticClaims,
                                          Map<String, Facts.Method> head, Set<String> changedKeys) {
        List<Claim> out = new ArrayList<>();
        int same = 0;
        List<String> sameIds = new ArrayList<>();
        for (String id : tr.testIds()) {
            DifferentialExecutor.Outcome ob = tr.base().getOrDefault(id, new DifferentialExecutor.Outcome("absent", ""));
            DifferentialExecutor.Outcome oh = tr.head().getOrDefault(id, new DifferentialExecutor.Outcome("absent", ""));
            String testClass = id.substring(0, id.indexOf('#'));
            String testMethod = id.substring(id.indexOf('#') + 1);
            String body = methodBody(tr.testSources().get(testClass), testMethod);
            List<Facts.Method> exercised = exercised(body, tr.testSources().getOrDefault(testClass, ""), head, changedKeys);
            // Prefer the method the test is named after (refundOfRefundedOrder... -> refund).
            exercised.sort(Comparator.comparing((Facts.Method m) -> !testMethod.toLowerCase(Locale.ROOT)
                    .contains(m.name.toLowerCase(Locale.ROOT))).thenComparing(m -> m.key));
            if (ob.status().equals(oh.status()) && ob.status().equals("pass")) {
                same++;
                sameIds.add(id);
                continue;
            }
            String st;
            boolean risk = false;
            switch (ob.status() + ">" + oh.status()) {
                case "pass>fail", "pass>timeout", "pass>error" -> { st = "Regression observed: test " + id + " passes on base and " + oh.status() + "s on head"; risk = true; }
                case "fail>pass" -> st = "Behaviour change observed: test " + id + " fails on base and passes on head";
                case "not_compilable>pass" -> st = "New behaviour exercised: test " + id + " passes on head (does not compile against base)";
                default -> { st = "Test " + id + " is " + oh.status() + " on head (base: " + ob.status() + ")"; risk = !oh.status().equals("pass"); }
            }
            Facts.Method subject = exercised.isEmpty() ? null : exercised.get(0);
            Claim c = new Claim("inputs_outputs", subject != null ? subject.key : "test:" + id,
                    subject != null ? subject.display : testClass, st, "modified", Claim.L3);
            c.headMethod = subject;
            c.risk = risk;
            Claim.Evidence e = new Claim.Evidence("test_diff", id, "base: " + ob.status() + (ob.message().isEmpty() ? "" : " (" + trim(stable(ob.message())) + ")")
                    + "; head: " + oh.status() + (oh.message().isEmpty() ? "" : " (" + trim(stable(oh.message())) + ")"));
            e.locations.add("test " + id);
            c.evidence.add(e);
            c.limitations.add("Observed only for the inputs in this test");
            if (exercised.size() > 1) c.limitations.add("Test also exercises " + exercised.subList(1, exercised.size()).stream().map(m -> m.display).collect(Collectors.joining(", ")));
            out.add(c);
            for (Claim s : staticClaims) {
                if (subject != null && subject.key.equals(s.subjectKey)) {
                    s.supportingTests.add(id + " (base: " + ob.status() + ", head: " + oh.status() + ")");
                }
            }
        }
        v.tests.put("executed", tr.testIds().size());
        v.tests.put("unchanged_passing", same);
        v.tests.put("unchanged_passing_ids", sameIds);
        v.tests.put("with_outcome_change", tr.testIds().size() - same);
        v.tests.put("generated_tests", "not implemented in this prototype");
        return out;
    }

    private static List<Facts.Method> exercised(String body, String fullSource, Map<String, Facts.Method> head, Set<String> changedKeys) {
        List<Facts.Method> out = new ArrayList<>();
        if (body == null) return out;
        for (String k : changedKeys) {
            Facts.Method m = head.get(k);
            if (m == null || m.isConstructor) continue;
            if (fullSource.contains(m.simpleClass) && body.matches("(?s).*\\." + Pattern.quote(m.name) + "\\(.*")) out.add(m);
        }
        return out;
    }

    static String methodBody(String src, String method) {
        if (src == null) return null;
        Matcher m = Pattern.compile("void\\s+" + Pattern.quote(method) + "\\s*\\(").matcher(src);
        if (!m.find()) return null;
        int open = src.indexOf('{', m.end());
        int depth = 0;
        for (int i = open; i < src.length(); i++) {
            if (src.charAt(i) == '{') depth++;
            if (src.charAt(i) == '}' && --depth == 0) return src.substring(open, i + 1);
        }
        return src.substring(open);
    }

    /** Operation = HTTP entry point(s) that transitively reach a method. */
    static Map<String, List<String>> operations(Map<String, Facts.Method> head) {
        Map<String, List<String>> out = new TreeMap<>();
        for (Facts.Method ep : head.values()) {
            if (ep.endpoint == null) continue;
            Deque<String> todo = new ArrayDeque<>(List.of(ep.key));
            Set<String> seen = new HashSet<>();
            while (!todo.isEmpty()) {
                String k = todo.pop();
                if (!seen.add(k)) continue;
                out.computeIfAbsent(k, x -> new ArrayList<>()).add(ep.endpoint);
                Facts.Method m = head.get(k);
                if (m != null) m.calls.forEach(c -> todo.push(c.targetKey()));
            }
        }
        out.values().forEach(l -> { Collections.sort(l); });
        return out;
    }

    static List<Map<String, Object>> downstream(Map<String, Facts.Method> head, Set<String> changed) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (String k : changed) {
            Facts.Method target = head.get(k);
            if (target == null) continue;
            List<String> callers = new ArrayList<>();
            for (Facts.Method m : head.values()) {
                if (m.calls.stream().anyMatch(c -> c.targetKey().equals(k))) {
                    callers.add(m.display + (changed.contains(m.key) ? " [changed, analysed]" : " [unchanged, listed only]"));
                }
            }
            if (callers.isEmpty()) continue;
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("changed_method", target.display);
            row.put("callers_1_hop", callers);
            out.add(row);
        }
        return out;
    }

    static Map<String, Object> coverage(Vbe v, ChangeEngine.ChangeSet cs, Map<String, Facts.Method> head,
                                        DifferentialExecutor.Result tr) {
        Map<String, Object> cov = new LinkedHashMap<>();
        List<Map<String, Object>> methods = new ArrayList<>();
        List<String> gaps = new ArrayList<>();
        List<String> keys = new ArrayList<>(cs.changedHeadKeys());
        Collections.sort(keys);
        for (String k : keys) {
            Facts.Method m = head.get(k);
            List<Claim> cl = v.claims.stream().filter(c -> c.subjectKey.equals(k)).toList();
            boolean onlyUncharacterised = !cl.isEmpty() && cl.stream().allMatch(c -> c.statement.startsWith("Body changed"));
            boolean onlyTests = !cl.isEmpty() && cl.stream().allMatch(c -> Claim.L3.equals(c.level));
            String status = cl.isEmpty() ? "no_claims" : onlyUncharacterised ? "uncharacterised" : "claimed";
            if (cl.isEmpty() && (m.isConstructor || !m.isPublic)) status = "trivial (non-public / wiring only)";
            if (status.equals("no_claims") || status.equals("uncharacterised")) gaps.add(m.display + ": " + status);
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("method", m.display);
            row.put("claims", cl.size());
            row.put("status", onlyTests ? "observed_only" : status);
            methods.add(row);
        }
        for (Facts.Method r : cs.removed()) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("method", r.display + " (removed)");
            row.put("claims", v.claims.stream().filter(c -> c.subjectKey.equals(r.key)).count());
            row.put("status", "claimed");
            methods.add(row);
        }
        cov.put("changed_methods", methods);

        List<String> excluded = new ArrayList<>();
        Set<String> ifaces = new TreeSet<>();
        for (String k : keys) {
            Facts.Method m = head.get(k);
            for (Facts.Unknown u : m.unknowns) excluded.add(u.reason() + ": " + u.detail() + " in " + m.display + " (" + u.span().label() + ")");
            for (Facts.Call c : m.calls) if (c.viaInterface()) ifaces.add(c.display().substring(0, c.display().indexOf('.')));
        }
        for (String i : ifaces) excluded.add("interface dispatch: implementations of " + i + " are chosen at runtime (DI) and were not analysed");
        cov.put("excluded_from_analysis", excluded);

        long unchangedCallers = v.downstream.stream().flatMap(d -> ((List<?>) d.get("callers_1_hop")).stream())
                .filter(s -> s.toString().contains("unchanged")).count();
        cov.put("downstream_callers_listed_not_reanalysed", unchangedCallers);
        cov.put("differential_execution", tr == null ? "not run" : "run on base and head");
        if (tr == null) gaps.add("No differential execution: no claim is backed by observed behaviour");
        cov.put("gaps", gaps);
        return cov;
    }

    // ------------------------------------------------------------------------------------

    Map<String, Object> contentForHash() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("pin", pin);
        m.put("claims", claims.stream().map(Claim::toJson).toList());
        m.put("evidence", claims.stream().flatMap(c -> c.evidence.stream()).map(Claim.Evidence::toJson).toList());
        m.put("coverage", coverage);
        m.put("project_unknowns", projectUnknowns);
        return m;
    }

    public Map<String, Object> toJson() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("vbe_id", vbeId);
        m.put("pin", pin);
        m.put("verdict", verdict);
        m.put("unknowns", claims.stream().filter(Claim::isUnknown).map(c -> c.id).toList());
        m.put("project_unknowns", projectUnknowns);
        m.put("coverage", coverage);
        m.put("claims", claims.stream().map(Claim::toJson).toList());
        m.put("evidence", claims.stream().flatMap(c -> c.evidence.stream()).map(Claim.Evidence::toJson).toList());
        m.put("downstream", downstream);
        m.put("tests", tests);
        m.put("refactor_only_changes_excluded", refactorOnly);
        m.put("audit", audit.stream().map(n -> {
            Map<String, Object> x = new LinkedHashMap<>();
            x.put("claim", n.claimRef());
            x.put("check", n.check());
            x.put("result", n.result());
            return x;
        }).toList());
        if (agentContext != null) m.put("agent_context", agentContext);
        return m;
    }

    /** Fingerprint set used by the mutation harness: what a reviewer would see change. */
    public SortedSet<String> fingerprints() {
        SortedSet<String> s = new TreeSet<>();
        for (Claim c : claims) s.add(c.fingerprint());
        for (Map<String, Object> u : projectUnknowns) s.add("project_unknown|" + u.get("reason") + "|" + u.get("detail"));
        return s;
    }

    /**
     * Replaces run-specific tokens in test failure messages (random UUIDs, identity hash codes,
     * timestamps, durations) with placeholders, so that the same inputs always hash to the same VBE id.
     */
    static String stable(String s) {
        // JUnit's ComparisonFailure brackets the differing part of each string ("3[e06c...]b"),
        // which splits tokens apart; drop the brackets first so the patterns below can match.
        return s.replace("[", "").replace("]", "")
                .replaceAll("(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<uuid>")
                .replaceAll("@[0-9a-f]{4,}\\b", "@<id>")
                .replaceAll("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d+)?Z?", "<timestamp>")
                .replaceAll("\\b\\d+(\\.\\d+)?\\s?(ms|s|sec|seconds)\\b", "<duration>");
    }

    static String trim(String s) {
        return s.length() > 160 ? s.substring(0, 157) + "..." : s;
    }

    public static String sha256(String s) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
