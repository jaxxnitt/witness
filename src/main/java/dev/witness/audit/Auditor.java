package dev.witness.audit;

import dev.witness.claims.Claim;
import dev.witness.model.Facts;
import java.util.*;
import java.util.regex.Pattern;

/**
 * Independent auditor (PRD §9.4, FR-16). Its job is to refute claims, not to confirm
 * them: it searches the program model for counter-witnesses and narrows or downgrades
 * any claim that does not survive.
 */
public final class Auditor {

    private static final Pattern UNIVERSAL = Pattern.compile("(?i)\\b(always|never|cannot|for all inputs|guaranteed)\\b");

    public record Note(String claimRef, String check, String result) { }

    private Auditor() { }

    public static List<Note> audit(List<Claim> claims, Map<String, Facts.Method> head) {
        List<Note> notes = new ArrayList<>();
        for (Claim c : claims) {
            everyPath(c, notes);
            transactionProxy(c, head, notes);
            universalLanguage(c, notes);
            evidencePresent(c, notes);
        }
        return notes;
    }

    /** "X happens on every path" is refuted by any early exit that precedes X. */
    private static void everyPath(Claim c, List<Note> notes) {
        if (c.call == null || !c.call.unconditional() || c.headMethod == null) return;
        if (!c.statement.contains("on every path")) return;
        List<String> exits = new ArrayList<>();
        List<String> lines = new ArrayList<>();
        for (int idx : c.headMethod.earlyExitStmts) {
            if (idx >= c.call.stmtIndex()) continue;
            Facts.Guard g = c.headMethod.guards.stream().filter(x -> x.stmtIndex() == idx).findFirst().orElse(null);
            exits.add(g != null ? "`" + g.condition() + "`" : "an exit in statement " + (idx + 1));
            Facts.Span s = idx < c.headMethod.topLevelStatements.size() ? c.headMethod.topLevelStatements.get(idx) : null;
            if (s != null) lines.add(s.label());
        }
        if (exits.isEmpty()) {
            notes.add(new Note(ref(c), "every-path", "survived: no early exit precedes the call"));
            return;
        }
        String before = c.statement;
        c.statement = c.statement.replace("on every path", "on every path except early exits (" + String.join(", ", exits) + ")");
        c.auditNotes.add("Universal form refuted: counter-witness path leaves the method at " + String.join(", ", lines)
                + " before reaching the call; statement narrowed");
        notes.add(new Note(ref(c), "every-path", "refuted and narrowed: '" + before + "'"));
    }

    /** Spring proxies do not intercept self-invocation, so a new @Transactional can be bypassed. */
    private static void transactionProxy(Claim c, Map<String, Facts.Method> head, List<Note> notes) {
        if (!c.kind.equals("concurrency") || !c.statement.startsWith("Now runs inside a transaction")) return;
        List<String> selfCallers = new ArrayList<>();
        for (Facts.Method m : head.values()) {
            if (c.headMethod == null || !m.className.equals(c.headMethod.className) || m.key.equals(c.subjectKey)) continue;
            if (m.calls.stream().anyMatch(x -> x.targetKey().equals(c.subjectKey))) selfCallers.add(m.display);
        }
        if (selfCallers.isEmpty()) {
            notes.add(new Note(ref(c), "transaction-proxy", "survived: no self-invocation found in " + c.headMethod.simpleClass));
        } else {
            c.limitations.add("Self-invocation from " + String.join(", ", selfCallers) + " bypasses the proxy: those paths are not transactional");
            c.risk = true;
            notes.add(new Note(ref(c), "transaction-proxy", "counter-witness: self-invocation from " + String.join(", ", selfCallers)));
        }
    }

    /** L3 evidence is a finite sample, so L3 statements may not use universal language (PRD §5.2 rule). */
    private static void universalLanguage(Claim c, List<Note> notes) {
        if (!Claim.L3.equals(c.level)) return;
        if (UNIVERSAL.matcher(c.statement).find()) {
            c.statement = UNIVERSAL.matcher(c.statement).replaceAll("in the observed runs");
            notes.add(new Note(ref(c), "universal-language", "violation rewritten"));
        }
    }

    /** No claim without evidence (principle 1): anything unsupported becomes an unknown. */
    private static void evidencePresent(Claim c, List<Note> notes) {
        if (c.evidence.isEmpty() && !Claim.U.equals(c.level)) {
            c.level = Claim.U;
            c.auditNotes.add("Downgraded to unknown: no evidence artefact attached");
            notes.add(new Note(ref(c), "evidence-present", "downgraded"));
        }
    }

    private static String ref(Claim c) {
        return c.id.isEmpty() ? c.subject : c.id + " " + c.subject;
    }
}
