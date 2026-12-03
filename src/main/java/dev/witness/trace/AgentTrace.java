package dev.witness.trace;

import dev.witness.Json;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

/**
 * Flight Recorder agent trace (PRD §9.3, "agent trace"): context only, never a primary
 * claim source. Separates what the agent attempted, what completed, and what was
 * verified: a file counts as verified only when a completed, passing test run happened
 * after the agent's last edit to that file.
 */
public final class AgentTrace {

    public record Event(long seq, String type, String path, String status, String outcome, String tests, String command, String text) { }

    private AgentTrace() { }

    public static List<Event> read(Path file) throws IOException {
        List<Event> out = new ArrayList<>();
        for (String line : Files.readAllLines(file, StandardCharsets.UTF_8)) {
            if (line.isBlank()) continue;
            Map<String, Object> m = Json.parseFlatObject(line);
            out.add(new Event(((Number) m.getOrDefault("seq", (long) out.size() + 1)).longValue(),
                    str(m, "type"), str(m, "path"), str(m, "status"), str(m, "outcome"), str(m, "tests"),
                    str(m, "command"), str(m, "text")));
        }
        out.sort(Comparator.comparingLong(Event::seq));
        return out;
    }

    private static String str(Map<String, Object> m, String k) {
        Object v = m.get(k);
        return v == null ? "" : v.toString();
    }

    /** @param changedFiles project-relative paths of files whose behaviour changed (from the VBE). */
    public static Map<String, Object> assess(List<Event> events, Collection<String> changedFiles) {
        int attempted = 0;
        int completed = 0;
        for (Event e : events) {
            if (e.type().equals("message")) continue;
            attempted++;
            if (e.status().equals("completed")) completed++;
        }

        List<Map<String, Object>> files = new ArrayList<>();
        List<String> findings = new ArrayList<>();
        int verified = 0;
        for (String f : new TreeSet<>(changedFiles)) {
            long lastEdit = events.stream().filter(e -> e.type().equals("file_edit") && e.path().equals(f)
                    && e.status().equals("completed")).mapToLong(Event::seq).max().orElse(-1);
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("file", f);
            row.put("last_agent_edit_seq", lastEdit);
            String status;
            if (lastEdit < 0) {
                status = "not_in_trace";
                findings.add(f + " changed, but the trace records no agent edit to it (change made outside the recorded session)");
            } else {
                List<Event> after = events.stream().filter(e -> e.type().equals("test_run") && e.seq() > lastEdit).toList();
                boolean pass = after.stream().anyMatch(e -> e.status().equals("completed") && e.outcome().equals("pass"));
                boolean fail = after.stream().anyMatch(e -> e.status().equals("completed") && e.outcome().equals("fail"));
                boolean onlyAttempted = !after.isEmpty() && after.stream().noneMatch(e -> e.status().equals("completed"));
                if (pass && !fail) {
                    status = "verified";
                    verified++;
                } else if (fail) {
                    status = "failed_after_last_edit";
                } else if (onlyAttempted) {
                    status = "verification_attempted_not_completed";
                    findings.add(f + ": the only test run after the last edit (seq "
                            + after.get(0).seq() + ") was attempted but never completed");
                } else {
                    status = "not_verified_after_last_edit";
                    findings.add(f + ": no test run after the agent's last edit (seq " + lastEdit + ")");
                }
            }
            row.put("status", status);
            files.add(row);
        }

        boolean allVerified = verified == changedFiles.size();
        for (Event e : events) {
            if (e.type().equals("message") && e.text().toLowerCase(Locale.ROOT).contains("pass") && !allVerified) {
                findings.add("Agent message at seq " + e.seq() + " reports passing tests, but " + (changedFiles.size() - verified)
                        + " of " + changedFiles.size() + " changed files have no completed passing run after their last edit");
            }
        }

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("role", "context only; never a primary claim source");
        out.put("actions_attempted", attempted);
        out.put("actions_completed", completed);
        out.put("changed_files_verified_after_last_edit", verified + " of " + changedFiles.size());
        out.put("files", files);
        out.put("findings", findings);
        return out;
    }
}
