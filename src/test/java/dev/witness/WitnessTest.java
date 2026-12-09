package dev.witness;

import static org.junit.Assert.*;

import dev.witness.claims.Claim;
import dev.witness.trace.AgentTrace;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import org.junit.Test;

/** Behavioural tests for the analysis pipeline on small, hand-written changes. */
public class WitnessTest {

    private static Path project(Path root, String name, String javaSource) throws Exception {
        Path dir = root.resolve(name);
        Path file = dir.resolve("src/main/java/p/Svc.java");
        Files.createDirectories(file.getParent());
        Files.writeString(file, "package p;\n" + javaSource);
        return dir;
    }

    private static Vbe vbe(String base, String head) throws Exception {
        Path root = Files.createTempDirectory("witness-test");
        Path b = project(root, "base", base);
        Path h = project(root, "head", head);
        return Vbe.build(new Vbe.Options(b, h, List.of(), false, "", null, root.resolve("work")));
    }

    private static final String REPO = "interface Repo { void save(String s); }\n";

    private static boolean has(Vbe v, String fragment) {
        return v.claims.stream().anyMatch(c -> c.statement.contains(fragment));
    }

    @Test
    public void renamingLocalsIsRefactorOnly() throws Exception {
        Vbe v = vbe(REPO + "class Svc { Repo r; void put(String x) { String y = x.trim(); r.save(y); } }",
                    REPO + "class Svc { Repo r; void put(String input) { String trimmed = input.trim(); r.save(trimmed); } }");
        assertTrue(v.claims.isEmpty());
        assertEquals(List.of("Svc.put(String)"), v.refactorOnly);
    }

    @Test
    public void swallowedExceptionIsFlaggedAsRisk() throws Exception {
        Vbe v = vbe(REPO + "class Svc { Repo r; void put(String x) { r.save(x); } }",
                    REPO + "class Svc { Repo r; void put(String x) { try { r.save(x); } catch (RuntimeException e) { } } }");
        Claim c = v.claims.stream().filter(x -> x.statement.contains("swallows")).findFirst().orElseThrow();
        assertTrue(c.risk);
        assertEquals(Claim.L2, c.level);
    }

    @Test
    public void removedGuardIsReported() throws Exception {
        Vbe v = vbe(REPO + "class Svc { Repo r; void put(String x) { if (x == null) { throw new IllegalArgumentException(); } r.save(x); } }",
                    REPO + "class Svc { Repo r; void put(String x) { r.save(x); } }");
        assertTrue(has(v, "Check removed: if `x == null` -> throw IllegalArgumentException"));
    }

    @Test
    public void retryWithExponentialBackoffIsRecognised() throws Exception {
        String head = REPO + "class Svc { Repo r; void put(String x) throws Exception { long d = 10;"
                + " for (int i = 0; i < 3; i++) { try { r.save(x); return; } catch (IllegalStateException e) { Thread.sleep(d); d *= 2; } } } }";
        Vbe v = vbe(REPO + "class Svc { Repo r; void put(String x) throws Exception { r.save(x); } }", head);
        assertTrue(has(v, "On IllegalStateException, retries Repo.save(..) while `i < 3`; backoff: exponential (d *= 2)"));
    }

    @Test
    public void auditorNarrowsEveryPathClaimWithCounterWitness() throws Exception {
        String base = REPO + "class Svc { Repo r; void put(String x) { if (x.isEmpty()) { return; } } }";
        String head = REPO + "class Svc { Repo r; void put(String x) { if (x.isEmpty()) { return; } r.save(x); } }";
        Claim c = vbe(base, head).claims.stream().filter(x -> x.statement.contains("Repo.save")).findFirst().orElseThrow();
        assertTrue(c.statement, c.statement.contains("on every path except early exits (`x.isEmpty()`)"));
        assertFalse(c.auditNotes.isEmpty());
    }

    @Test
    public void reflectionBecomesAnUnknown() throws Exception {
        Vbe v = vbe("class Svc { Object make(String n) throws Exception { return null; } }",
                    "class Svc { Object make(String n) throws Exception { return Class.forName(n).getDeclaredConstructor().newInstance(); } }");
        assertTrue(v.claims.stream().anyMatch(c -> c.isUnknown() && c.statement.startsWith("Uses reflection")));
        assertTrue(v.verdict.startsWith("Needs targeted inspection"));
    }

    @Test
    public void sameInputsGiveIdenticalVbe() throws Exception {
        String base = REPO + "class Svc { Repo r; void put(String x) { r.save(x); } }";
        String head = REPO + "class Svc { Repo r; int n; void put(String x) { n++; if (x != null) r.save(x); } }";
        Vbe a = vbe(base, head);
        Vbe b = vbe(base, head);
        assertEquals(a.vbeId, b.vbeId);
        assertEquals(Json.write(a.toJson()), Json.write(b.toJson()));
    }

    @Test
    public void traceSeparatesAttemptedFromVerified() throws Exception {
        Path t = Files.createTempFile("trace", ".jsonl");
        Files.writeString(t, String.join("\n",
                "{\"seq\":1,\"type\":\"file_edit\",\"path\":\"A.java\",\"status\":\"completed\"}",
                "{\"seq\":2,\"type\":\"test_run\",\"status\":\"completed\",\"outcome\":\"pass\"}",
                "{\"seq\":3,\"type\":\"file_edit\",\"path\":\"B.java\",\"status\":\"completed\"}",
                "{\"seq\":4,\"type\":\"test_run\",\"status\":\"attempted\",\"outcome\":\"unknown\"}"));
        Map<String, Object> r = AgentTrace.assess(AgentTrace.read(t), List.of("A.java", "B.java"));
        assertEquals("1 of 2", r.get("changed_files_verified_after_last_edit"));
        assertEquals(3, r.get("actions_completed"));
    }
}
