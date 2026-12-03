package dev.witness.claims;

import dev.witness.change.ChangeEngine;
import dev.witness.model.Facts;
import java.util.*;
import java.util.function.Function;
import java.util.stream.Collectors;

/**
 * Turns the semantic change set into typed claims (PRD §5, FR-10). Every claim is a
 * difference between base facts and head facts of one method, phrased with a fixed
 * template so the same inputs always produce the same statements.
 */
public final class ClaimBuilder {

    private static final Set<String> EFFECT_CATEGORIES = Set.of(
            "db_write", "db_read", "network", "messaging", "logging", "filesystem", "entity_mutation");

    private final Map<String, Facts.Method> headMethods;
    private final List<Claim> claims = new ArrayList<>();

    private ClaimBuilder(Map<String, Facts.Method> headMethods) {
        this.headMethods = headMethods;
    }

    public static List<Claim> build(ChangeEngine.ChangeSet cs, Map<String, Facts.Method> headMethods) {
        ClaimBuilder b = new ClaimBuilder(headMethods);
        for (Facts.Method m : cs.added()) b.added(m);
        for (Facts.Method m : cs.removed()) b.removed(m);
        Set<ChangeEngine.Pair> sig = new HashSet<>(cs.signatureChanges());
        for (ChangeEngine.Pair p : cs.modified()) b.modified(p.base(), p.head(), sig.contains(p));
        return b.claims;
    }

    // ------------------------------------------------------------------------------------

    private void added(Facts.Method h) {
        if (h.isConstructor) {
            if (h.beanClass && !h.signature.contains("()")) {
                Claim c = claim("api_contract", h, "New constructor " + h.display + " (dependency wiring for bean " + h.simpleClass + ")",
                        "introduced", Claim.L1);
                structural(c, h.span, "constructor declaration");
            }
        } else if (h.isPublic) {
            Claim c = claim("api_contract", h, "New public method " + h.display, "introduced", Claim.L1);
            structural(c, h.span, "method declaration");
        }
        if (h.endpoint != null) {
            Claim c = claim("api_contract", h, "New HTTP endpoint " + h.endpoint + " handled by " + h.display, "introduced", Claim.L1);
            structural(c, h.span, "mapping annotation " + String.join(" ", h.annotations));
        }
        diffFacts(empty(h), h);
    }

    private void removed(Facts.Method b) {
        if (b.isPublic || b.isConstructor) {
            Claim c = claim("api_contract", b, "Removed " + (b.isConstructor ? "constructor " : "method ") + b.display, "removed", Claim.L1);
            c.risk = true;
            structural(c, b.span, "declaration present in base, absent in head");
            c.baseMethod = b;
        }
        if (b.endpoint != null) {
            Claim c = claim("api_contract", b, "Removed HTTP endpoint " + b.endpoint, "removed", Claim.L1);
            c.risk = true;
            structural(c, b.span, "mapping annotation in base");
        }
    }

    private void modified(Facts.Method b, Facts.Method h, boolean signatureChanged) {
        int before = claims.size();
        if (signatureChanged || !b.signature.equals(h.signature)) {
            String what = h.isConstructor && h.beanClass
                    ? "Constructor dependencies changed: " + b.display + " -> " + h.display
                    : "Signature changed: " + b.signature + " -> " + h.signature;
            Claim c = claim("api_contract", h, what, "modified", Claim.L1);
            structural(c, h.span, "declaration");
            c.baseMethod = b;
        }
        annotations(b, h);
        diffFacts(b, h);
        if (claims.size() == before) {
            Claim c = claim("control_flow", h,
                    "Body changed, but no tracked behaviour fact changed (values, arithmetic or condition details); inspect the slice",
                    "modified", Claim.U);
            c.baseMethod = b;
            c.slice.addAll(changedStatements(b, h));
            c.evidence.add(ev("ast_fact", "semantic-diff", "normalised bodies differ", h.span));
        }
    }

    private void annotations(Facts.Method b, Facts.Method h) {
        Set<String> added = new TreeSet<>(h.annotations);
        added.removeAll(b.annotations);
        Set<String> gone = new TreeSet<>(b.annotations);
        gone.removeAll(h.annotations);
        for (String a : added) {
            if (a.startsWith("@Transactional")) {
                Claim c = claim("concurrency", h, "Now runs inside a transaction (" + a + ")", "introduced", Claim.L1);
                c.assumptions.add("Spring applies @Transactional through a proxy: only calls that enter the bean from outside are transactional");
                List<String> writes = h.calls.stream().filter(x -> x.category().equals("db_write")).map(Facts.Call::display).distinct().toList();
                if (!writes.isEmpty()) c.limitations.add("Atomicity also depends on " + String.join(", ", writes) + " joining the same transaction manager");
                structural(c, h.span, "annotation " + a);
            } else if (!a.contains("Mapping")) {
                Claim c = claim("api_contract", h, "Annotation added: " + a, "introduced", Claim.L1);
                structural(c, h.span, "annotation " + a);
            }
        }
        for (String a : gone) {
            if (a.startsWith("@Transactional")) {
                Claim c = claim("concurrency", h, "No longer runs inside a transaction (" + a + " removed)", "removed", Claim.L1);
                c.risk = true;
                List<String> writes = h.calls.stream().filter(x -> x.category().equals("db_write")).map(Facts.Call::display).distinct().toList();
                if (!writes.isEmpty()) c.limitations.add("Writes " + String.join(", ", writes) + " are no longer guaranteed to be atomic");
                structural(c, b.span, "annotation " + a + " present in base");
            } else if (!a.contains("Mapping")) {
                Claim c = claim("api_contract", h, "Annotation removed: " + a, "removed", Claim.L1);
                structural(c, b.span, "annotation " + a + " present in base");
            }
        }
        if (!Objects.equals(b.endpoint, h.endpoint)) {
            String st = b.endpoint == null ? "Now exposed as HTTP endpoint " + h.endpoint
                    : h.endpoint == null ? "No longer exposed as HTTP endpoint " + b.endpoint
                    : "HTTP mapping changed: " + b.endpoint + " -> " + h.endpoint;
            Claim c = claim("api_contract", h, st, "modified", Claim.L1);
            c.risk = b.endpoint != null;
            structural(c, h.span, "mapping annotations");
        }
    }

    // ------------------------------------------------------------------------------------

    private void diffFacts(Facts.Method b, Facts.Method h) {
        calls(b, h);
        throwsDiff(b, h);
        catches(b, h);
        retries(b, h);
        guards(b, h);
        fieldWrites(b, h);
        config(b, h);
        unknowns(b, h);
    }

    private void calls(Facts.Method b, Facts.Method h) {
        Function<Facts.Call, String> id = c -> c.targetKey() + "|" + c.category() + "|" + where(c);
        Map<String, List<Facts.Call>> bm = group(b.calls, id);
        Map<String, List<Facts.Call>> hm = group(h.calls, id);
        List<Facts.Call> introduced = new ArrayList<>();
        List<Facts.Call> removed = new ArrayList<>();
        for (String k : union(bm.keySet(), hm.keySet())) {
            List<Facts.Call> bl = bm.getOrDefault(k, List.of());
            List<Facts.Call> hl = hm.getOrDefault(k, List.of());
            for (int i = bl.size(); i < hl.size(); i++) introduced.add(hl.get(i));
            for (int i = hl.size(); i < bl.size(); i++) removed.add(bl.get(i));
        }
        // A call to the same target that disappears from one place and appears in another is a move.
        Set<Facts.Call> pairedR = new HashSet<>();
        for (Facts.Call in : introduced) {
            Facts.Call match = removed.stream().filter(r -> !pairedR.contains(r) && r.targetKey().equals(in.targetKey()))
                    .findFirst().orElse(null);
            if (match != null) {
                pairedR.add(match);
                Claim c = claim(kindFor(in.category()), h, verb(in) + ": was " + where(match) + ", now " + where(in),
                        "modified", Claim.L1);
                c.call = in;
                c.fact = "call";
                callEvidence(c, in, match);
                continue;
            }
            Claim c = claim(kindFor(in.category()), h, verb(in) + " " + where(in), "introduced", Claim.L1);
            c.call = in;
            c.fact = "call";
            callEvidence(c, in, null);
        }
        for (Facts.Call r : removed) {
            if (pairedR.contains(r)) continue;
            Claim c = claim(kindFor(r.category()), h, verb(r) + " " + where(r) + " — no longer happens", "removed", Claim.L1);
            c.risk = EFFECT_CATEGORIES.contains(r.category());
            callEvidence(c, null, r);
        }
    }

    private void callEvidence(Claim c, Facts.Call head, Facts.Call base) {
        Claim.Evidence e = new Claim.Evidence("ast_fact", "call-graph (javac-resolved)",
                (head != null ? head : base).targetKey());
        if (head != null) { e.locations.add("head " + head.span().label()); c.slice.add(head.span()); }
        if (base != null) e.locations.add("base " + base.span().label());
        c.evidence.add(e);
        Facts.Call any = head != null ? head : base;
        if (any.viaInterface()) {
            c.assumptions.add("Dispatches through interface " + any.display().substring(0, any.display().indexOf('.'))
                    + "; the implementation wired at runtime (DI) was not analysed");
        }
        if (head != null) {
            Facts.Method callee = headMethods.get(head.targetKey());
            if (callee != null && !callee.unknowns.isEmpty()) {
                c.assumptions.add("Callee " + callee.display + " contains unanalysable code ("
                        + callee.unknowns.stream().map(Facts.Unknown::detail).distinct().collect(Collectors.joining(", ")) + ")");
            }
        }
    }

    private void throwsDiff(Facts.Method b, Facts.Method h) {
        Function<Facts.Throw, String> id = t -> t.type() + "|" + (t.unconditional() ? "end" : t.context());
        List<Facts.Throw> bl = b.throwsList.stream().filter(t -> !inGuard(b, t.span())).toList();
        List<Facts.Throw> hl = h.throwsList.stream().filter(t -> !inGuard(h, t.span())).toList();
        Map<String, List<Facts.Throw>> bm = group(bl, id);
        Map<String, List<Facts.Throw>> hm = group(hl, id);
        for (String k : union(bm.keySet(), hm.keySet())) {
            int nb = bm.getOrDefault(k, List.of()).size();
            int nh = hm.getOrDefault(k, List.of()).size();
            if (nh > nb) {
                Facts.Throw t = hm.get(k).get(0);
                String where = t.unconditional() ? "if no earlier statement returns" : t.context();
                Claim c = claim("failure_behaviour", h, "Throws " + t.type() + " " + where, "introduced", Claim.L1);
                c.evidence.add(ev("ast_fact", "exception-flow", "throw statement", t.span()));
                c.slice.add(t.span());
            } else if (nb > nh) {
                Facts.Throw t = bm.get(k).get(0);
                String where = t.unconditional() ? "if no earlier statement returns" : t.context();
                Claim c = claim("failure_behaviour", h, "Throws " + t.type() + " " + where + " — no longer happens", "removed", Claim.L1);
                c.risk = true;
                c.evidence.add(ev("ast_fact", "exception-flow", "throw statement in base", t.span()));
            }
        }
    }

    private static boolean inGuard(Facts.Method m, Facts.Span s) {
        return m.guards.stream().anyMatch(g -> g.action().startsWith("throw")
                && g.span().startLine() <= s.startLine() && s.endLine() <= g.span().endLine());
    }

    private void catches(Facts.Method b, Facts.Method h) {
        Function<Facts.Catch, String> id = x -> x.types() + "|" + x.mode() + "|" + x.guardedCalls();
        Map<String, List<Facts.Catch>> bm = group(b.catches, id);
        Map<String, List<Facts.Catch>> hm = group(h.catches, id);
        for (String k : union(bm.keySet(), hm.keySet())) {
            int nb = bm.getOrDefault(k, List.of()).size();
            int nh = hm.getOrDefault(k, List.of()).size();
            if (nh == nb) continue;
            boolean intro = nh > nb;
            Facts.Catch x = (intro ? hm : bm).get(k).get(0);
            if (x.mode().equals("retried")) continue; // described by the retry claim
            String around = x.guardedCalls().isEmpty() ? "" : " around " + String.join(", ", x.guardedCalls());
            String what = switch (x.mode()) {
                case "swallowed" -> "and swallows it (no rethrow, no fallback value)";
                case "rethrown" -> "and rethrows";
                case "fallback" -> "and returns a fallback value";
                default -> "and handles it locally";
            };
            Claim c = claim("failure_behaviour", h, "Catches " + x.types() + around + " " + what + (intro ? "" : " — no longer happens"),
                    intro ? "introduced" : "removed", Claim.L2);
            c.risk = intro && x.mode().equals("swallowed") || !intro && x.mode().equals("rethrown");
            Claim.Evidence e = ev("analysis", "catch-mode classifier", "catch block classified as " + x.mode(), x.span());
            c.evidence.add(e);
            if (intro) c.slice.add(x.span());
            if (intro && x.mode().equals("swallowed") && !x.guardedCalls().isEmpty()) {
                c.limitations.add("Callers can no longer observe failures of " + String.join(", ", x.guardedCalls()));
            }
            c.limitations.add("Classifier is syntactic: logging-only blocks count as swallowing");
        }
    }

    private void retries(Facts.Method b, Facts.Method h) {
        Function<Facts.Retry, String> id = r -> r.exception() + "|" + r.targets() + "|" + r.bound() + "|" + r.backoff();
        Map<String, List<Facts.Retry>> bm = group(b.retries, id);
        Map<String, List<Facts.Retry>> hm = group(h.retries, id);
        for (String k : union(bm.keySet(), hm.keySet())) {
            boolean intro = hm.containsKey(k) && !bm.containsKey(k);
            boolean gone = bm.containsKey(k) && !hm.containsKey(k);
            if (!intro && !gone) continue;
            Facts.Retry r = (intro ? hm : bm).get(k).get(0);
            String primary = r.targets().stream().filter(t -> !t.contains("Logger")).findFirst()
                    .orElse(r.targets().isEmpty() ? "the guarded block" : r.targets().get(0));
            String st = "On " + r.exception() + ", retries " + primary + " while `" + r.bound() + "`; backoff: " + r.backoff();
            Claim c = claim("failure_behaviour", h, gone ? st + " — no longer happens" : st, intro ? "introduced" : "removed", Claim.L2);
            c.risk = gone;
            c.evidence.add(ev("analysis", "retry-pattern analysis", "catch inside loop without unconditional rethrow", r.span()));
            if (intro) {
                c.slice.add(r.span());
                for (Facts.ConfigRead cr : h.configReads) {
                    String field = cr.field().substring(cr.field().indexOf('.') + 1);
                    if (r.bound().matches(".*\\b" + field + "\\b.*")) {
                        c.assumptions.add("Retry bound comes from configuration " + cr.key() + " (field " + cr.field() + ")");
                    }
                }
                if (!r.bound().matches(".*\\d.*")) {
                    c.limitations.add("Retry count is not a compile-time constant");
                }
                if (primary.contains("Gateway") || primary.contains("Client")) {
                    c.assumptions.add("Retrying " + primary + " is safe only if the provider handles repeated submissions idempotently (not analysed)");
                }
                c.limitations.add("Not exercised with concurrent requests");
            }
        }
    }

    private void guards(Facts.Method b, Facts.Method h) {
        Function<Facts.Guard, String> id = g -> g.condition() + "|" + g.action() + "|" + g.context();
        Map<String, List<Facts.Guard>> bm = group(b.guards, id);
        Map<String, List<Facts.Guard>> hm = group(h.guards, id);
        for (String k : union(bm.keySet(), hm.keySet())) {
            int nb = bm.getOrDefault(k, List.of()).size();
            int nh = hm.getOrDefault(k, List.of()).size();
            if (nb == nh) continue;
            boolean intro = nh > nb;
            Facts.Guard g = (intro ? hm : bm).get(k).get(0);
            String cond = "if `" + g.condition() + "`" + (g.context().isEmpty() ? "" : " (" + g.context() + ")");
            String kind = g.action().startsWith("throw") ? "failure_behaviour" : "control_flow";
            if (intro) {
                List<String> skipped = h.calls.stream()
                        .filter(c -> c.stmtIndex() > g.stmtIndex() && EFFECT_CATEGORIES.contains(c.category()))
                        .map(Facts.Call::display).distinct().toList();
                String st = "New early exit: " + cond + " -> " + g.action()
                        + (skipped.isEmpty() ? "" : "; skips " + String.join(", ", skipped) + " on that path");
                Claim c = claim(kind, h, st, "introduced", Claim.L1);
                c.evidence.add(ev("ast_fact", "control-flow (guard)", "if without else whose branch exits", g.span()));
                c.slice.add(g.span());
            } else {
                Claim c = claim(kind, h, "Check removed: " + cond + " -> " + g.action() + " is no longer enforced", "removed", Claim.L1);
                c.risk = true;
                c.evidence.add(ev("ast_fact", "control-flow (guard)", "guard present in base", g.span()));
            }
        }
    }

    private void fieldWrites(Facts.Method b, Facts.Method h) {
        Set<String> bf = b.fieldWrites.stream().map(Facts.FieldWrite::field).collect(Collectors.toCollection(TreeSet::new));
        Map<String, Facts.FieldWrite> hf = new TreeMap<>();
        h.fieldWrites.forEach(f -> hf.putIfAbsent(f.field(), f));
        for (Facts.FieldWrite f : hf.values()) {
            if (bf.contains(f.field())) continue;
            Claim c = claim("state_mutation", h, "Mutates field " + f.field(), "introduced", Claim.L1);
            c.evidence.add(ev("ast_fact", "data-flow (field write)", "assignment to field", f.span()));
            c.slice.add(f.span());
            if (f.sharedSingleton() && !f.synchronizedCtx()) {
                Claim u = claim("concurrency", h, "Writes shared mutable field " + f.field()
                        + " of a singleton bean without synchronization; thread-safety not established", "introduced", Claim.U);
                u.evidence.add(ev("ast_fact", "data-flow (field write)", "non-final instance field of singleton bean", f.span()));
                u.slice.add(f.span());
                u.risk = true;
            }
        }
        Set<String> hset = hf.keySet();
        for (String f : bf) {
            if (hset.contains(f)) continue;
            Claim c = claim("state_mutation", h, "Mutates field " + f + " — no longer happens", "removed", Claim.L1);
            Facts.FieldWrite fw = b.fieldWrites.stream().filter(x -> x.field().equals(f)).findFirst().orElseThrow();
            c.evidence.add(ev("ast_fact", "data-flow (field write)", "assignment in base", fw.span()));
        }
    }

    private void config(Facts.Method b, Facts.Method h) {
        Set<String> bc = b.configReads.stream().map(Facts.ConfigRead::key).collect(Collectors.toSet());
        for (Facts.ConfigRead cr : h.configReads) {
            if (bc.contains(cr.key()) || h.isConstructor) continue;
            Claim c = claim("config_dependence", h, "Behaviour depends on configuration " + cr.key() + " (field " + cr.field() + ")",
                    "introduced", Claim.L1);
            c.evidence.add(ev("ast_fact", "config model (@Value)", "read of @Value field", cr.span()));
            c.slice.add(cr.span());
        }
    }

    private void unknowns(Facts.Method b, Facts.Method h) {
        Set<String> bu = b.unknowns.stream().map(u -> u.reason() + "|" + u.detail()).collect(Collectors.toSet());
        Map<String, List<Facts.Unknown>> byReason = new TreeMap<>();
        for (Facts.Unknown u : h.unknowns) {
            if (!bu.contains(u.reason() + "|" + u.detail())) byReason.computeIfAbsent(u.reason(), r -> new ArrayList<>()).add(u);
        }
        for (Map.Entry<String, List<Facts.Unknown>> e : byReason.entrySet()) {
            String details = e.getValue().stream().map(Facts.Unknown::detail).distinct().sorted().collect(Collectors.joining(", "));
            String st = switch (e.getKey()) {
                case "reflection" -> "Uses reflection (" + details + "): the type and behaviour invoked cannot be established statically";
                case "unresolved_symbol" -> "Calls that could not be resolved: " + details;
                default -> "Unanalysable construct (" + e.getKey() + "): " + details;
            };
            Claim c = claim("control_flow", h, st, "introduced", Claim.U);
            c.risk = true;
            for (Facts.Unknown u : e.getValue()) {
                c.evidence.add(ev("analysis", "unknown detector", u.reason() + ": " + u.detail(), u.span()));
                c.slice.add(u.span());
            }
        }
    }

    // ------------------------------------------------------------------------------------

    private Claim claim(String kind, Facts.Method m, String statement, String status, String level) {
        Claim c = new Claim(kind, m.key, m.display, statement, status, level);
        c.headMethod = headMethods.get(m.key);
        claims.add(c);
        return c;
    }

    private static void structural(Claim c, Facts.Span span, String detail) {
        c.evidence.add(ev("ast_fact", "declaration model (javac)", detail, span));
        c.slice.add(new Facts.Span(span.file(), span.startLine(), span.startLine()));
    }

    private static Claim.Evidence ev(String type, String source, String detail, Facts.Span span) {
        Claim.Evidence e = new Claim.Evidence(type, source, detail);
        if (span != null) e.locations.add(span.label());
        return e;
    }

    private static Facts.Method empty(Facts.Method h) {
        Facts.Method m = new Facts.Method();
        m.key = h.key;
        m.display = h.display;
        m.signature = h.signature;
        return m;
    }

    private static List<Facts.Span> changedStatements(Facts.Method b, Facts.Method h) {
        // Method-level slice: the tracked facts did not localise the change any further.
        return List.of(h.span);
    }

    static String where(Facts.Call c) {
        return c.unconditional() ? "on every path" : "only " + c.context();
    }

    static String verb(Facts.Call c) {
        String t = c.display();
        return switch (c.category()) {
            case "db_write" -> "Writes to the database via " + t;
            case "db_read" -> "Reads from the database via " + t;
            case "network" -> "Makes an external call via " + t;
            case "messaging" -> "Publishes a message via " + t;
            case "logging" -> "Records a log/audit entry via " + t;
            case "filesystem" -> "Accesses the filesystem via " + t;
            case "entity_mutation" -> "Mutates entity state via " + t;
            case "timing" -> "Pauses execution via " + t;
            case "delegation" -> "Delegates construction to " + t + " (defaults are supplied there)";
            default -> "Calls " + t;
        };
    }

    static String kindFor(String category) {
        return switch (category) {
            case "db_write", "entity_mutation" -> "state_mutation";
            case "db_read" -> "data_flow";
            case "network", "messaging", "logging", "filesystem" -> "side_effect";
            default -> "control_flow";
        };
    }

    private static <T> Map<String, List<T>> group(List<T> items, Function<T, String> id) {
        Map<String, List<T>> m = new TreeMap<>();
        for (T t : items) m.computeIfAbsent(id.apply(t), k -> new ArrayList<>()).add(t);
        return m;
    }

    private static Set<String> union(Set<String> a, Set<String> b) {
        Set<String> s = new TreeSet<>(a);
        s.addAll(b);
        return s;
    }
}
