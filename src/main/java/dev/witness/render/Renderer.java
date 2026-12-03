package dev.witness.render;

import dev.witness.Vbe;
import dev.witness.audit.Auditor;
import dev.witness.claims.Claim;
import dev.witness.model.Facts;
import java.util.*;

/**
 * Deterministic renderer (PRD §9.5, FR-20/22/23). Every sentence shown to the reviewer is
 * a claim statement produced by a template; there is no free-form prose in this
 * prototype, so there is nothing for a claim-alignment checker to drop.
 */
public final class Renderer {

    private static final Set<String> FAILURE = Set.of("failure_behaviour", "concurrency");
    private static final Set<String> STATE = Set.of("state_mutation", "side_effect");

    private Renderer() { }

    // ------------------------------------------------------------------ Markdown

    public static String markdown(Vbe v) {
        StringBuilder sb = new StringBuilder();
        sb.append("# Verified Behavioural Explanation\n\n");
        sb.append("`vbe ").append(v.vbeId, 0, 16).append("` · base `").append(str(v.pin.get("base_content_sha256")), 0, 12)
                .append("` · head `").append(str(v.pin.get("head_content_sha256")), 0, 12).append("` · ").append(v.pin.get("analyzer")).append("\n\n");
        sb.append("> **").append(v.verdict).append("**\n\n");

        sb.append("## Unknowns and gaps\n\n");
        List<Claim> unknowns = v.claims.stream().filter(Claim::isUnknown).toList();
        if (unknowns.isEmpty() && v.projectUnknowns.isEmpty() && gaps(v).isEmpty()) sb.append("None.\n");
        for (Claim c : unknowns) sb.append("- **").append(c.id).append("** `").append(c.subject).append("` ").append(c.statement).append(slices(c)).append('\n');
        for (Map<String, Object> u : v.projectUnknowns) sb.append("- project: ").append(u.get("reason")).append(" ").append(u.get("detail")).append(" (").append(u.get("location")).append(")\n");
        for (String g : gaps(v)) sb.append("- coverage gap: ").append(g).append('\n');
        sb.append('\n');

        section(sb, "Behaviour changes by operation", v, c -> !c.isUnknown() && !FAILURE.contains(c.kind) && !STATE.contains(c.kind));
        section(sb, "Failure and concurrency behaviour", v, c -> !c.isUnknown() && FAILURE.contains(c.kind));
        section(sb, "State and side effects", v, c -> !c.isUnknown() && STATE.contains(c.kind));

        sb.append("## Downstream impact (1 hop)\n\n");
        if (v.downstream.isEmpty()) sb.append("No callers of changed methods.\n");
        for (Map<String, Object> d : v.downstream) {
            sb.append("- `").append(d.get("changed_method")).append("` called by ").append(String.join("; ", strList(d.get("callers_1_hop")))).append('\n');
        }
        sb.append('\n');

        if (!v.tests.isEmpty()) {
            sb.append("## Differential execution\n\n");
            sb.append("- tests executed on base and head: ").append(v.tests.get("executed")).append('\n');
            sb.append("- unchanged and passing: ").append(v.tests.get("unchanged_passing")).append('\n');
            sb.append("- outcome changed: ").append(v.tests.get("with_outcome_change")).append(" (see L3 claims)\n\n");
        }

        if (v.agentContext != null) {
            sb.append("## Agent context (Flight Recorder, context only)\n\n");
            sb.append("- actions attempted / completed: ").append(v.agentContext.get("actions_attempted")).append(" / ")
                    .append(v.agentContext.get("actions_completed")).append('\n');
            sb.append("- changed files verified after the agent's last edit: ").append(v.agentContext.get("changed_files_verified_after_last_edit")).append('\n');
            for (String f : strList(v.agentContext.get("findings"))) sb.append("- ⚠ ").append(f).append('\n');
            sb.append('\n');
        }

        if (!v.refactorOnly.isEmpty()) {
            sb.append("## Excluded as refactor-only\n\n");
            for (String r : v.refactorOnly) sb.append("- `").append(r).append("` (renames/layout only; normalised bodies identical)\n");
            sb.append('\n');
        }

        sb.append("## Audit\n\n");
        for (Auditor.Note n : v.audit) sb.append("- ").append(n.claimRef()).append(" · ").append(n.check()).append(": ").append(n.result()).append('\n');
        return sb.toString();
    }

    private static void section(StringBuilder sb, String title, Vbe v, java.util.function.Predicate<Claim> p) {
        List<Claim> cl = v.claims.stream().filter(p).toList();
        sb.append("## ").append(title).append("\n\n");
        if (cl.isEmpty()) { sb.append("None.\n\n"); return; }
        Map<String, List<Claim>> byOp = new TreeMap<>();
        for (Claim c : cl) byOp.computeIfAbsent(c.operation, k -> new ArrayList<>()).add(c);
        for (Map.Entry<String, List<Claim>> e : byOp.entrySet()) {
            sb.append("**").append(e.getKey()).append("**\n\n");
            for (Claim c : e.getValue()) {
                sb.append("- ").append(c.risk ? "⚠ " : "").append("**").append(c.id).append("** `").append(c.subject).append("` · ")
                        .append(c.kind).append(" · ").append(shortLevel(c.level)).append(" · ").append(c.changeStatus).append(" — ")
                        .append(c.statement).append('\n');
                for (String a : c.assumptions) sb.append("  - assumes: ").append(a).append('\n');
                for (String l : c.limitations) sb.append("  - limitation: ").append(l).append('\n');
                for (String t : c.supportingTests) sb.append("  - observed in: ").append(t).append('\n');
                for (String n : c.auditNotes) sb.append("  - audit: ").append(n).append('\n');
            }
            sb.append('\n');
        }
    }

    private static String slices(Claim c) {
        if (c.slice.isEmpty()) return "";
        return " (" + String.join(", ", c.slice.stream().map(Facts.Span::label).distinct().toList()) + ")";
    }

    // ------------------------------------------------------------------ HTML

    public static String html(Vbe v) {
        StringBuilder sb = new StringBuilder();
        sb.append("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">")
                .append("<title>Witness VBE ").append(v.vbeId, 0, 12).append("</title><style>").append(CSS).append("</style></head><body><main>");
        sb.append("<header><p class=\"eyebrow\">Witness · Verified Behavioural Explanation</p>");
        sb.append("<p class=\"pin\">vbe <code>").append(v.vbeId, 0, 16).append("</code> · base <code>")
                .append(str(v.pin.get("base_content_sha256")), 0, 12).append("</code> · head <code>")
                .append(str(v.pin.get("head_content_sha256")), 0, 12).append("</code> · ").append(esc(str(v.pin.get("analyzer")))).append("</p></header>");
        boolean clean = v.verdict.startsWith("No unknowns");
        sb.append("<div class=\"verdict ").append(clean ? "ok" : "warn").append("\">").append(esc(v.verdict)).append("</div>");

        // Counts
        long risky = v.claims.stream().filter(c -> c.risk).count();
        sb.append("<div class=\"stats\">");
        stat(sb, v.claims.size(), "claims");
        stat(sb, v.claims.stream().filter(Claim::isUnknown).count() + v.projectUnknowns.size(), "unknowns");
        stat(sb, gaps(v).size(), "coverage gaps");
        stat(sb, risky, "flagged for attention");
        if (!v.tests.isEmpty()) stat(sb, ((Number) v.tests.get("with_outcome_change")).longValue(), "test outcomes changed");
        sb.append("</div>");

        sb.append("<section class=\"pinned\"><h2>Unknowns and gaps</h2>");
        List<Claim> unknowns = v.claims.stream().filter(Claim::isUnknown).toList();
        if (unknowns.isEmpty() && v.projectUnknowns.isEmpty() && gaps(v).isEmpty()) sb.append("<p class=\"muted\">None.</p>");
        for (Claim c : unknowns) claimHtml(sb, v, c, true);
        for (Map<String, Object> u : v.projectUnknowns) {
            sb.append("<div class=\"claim\"><span class=\"badge U\">U</span> project · ").append(esc(str(u.get("reason")))).append(": ")
                    .append(esc(str(u.get("detail")))).append(" <span class=\"muted\">").append(esc(str(u.get("location")))).append("</span></div>");
        }
        for (String g : gaps(v)) sb.append("<div class=\"claim gap\">Coverage gap: ").append(esc(g)).append("</div>");
        sb.append("</section>");

        htmlSection(sb, v, "Behaviour changes by operation", c -> !c.isUnknown() && !FAILURE.contains(c.kind) && !STATE.contains(c.kind));
        htmlSection(sb, v, "Failure and concurrency behaviour", c -> !c.isUnknown() && FAILURE.contains(c.kind));
        htmlSection(sb, v, "State and side effects", c -> !c.isUnknown() && STATE.contains(c.kind));

        sb.append("<section><h2>Downstream impact <span class=\"muted\">(1 hop)</span></h2>");
        if (v.downstream.isEmpty()) sb.append("<p class=\"muted\">No callers of changed methods.</p>");
        sb.append("<ul>");
        for (Map<String, Object> d : v.downstream) {
            sb.append("<li><code>").append(esc(str(d.get("changed_method")))).append("</code> ← ")
                    .append(esc(String.join("; ", strList(d.get("callers_1_hop"))))).append("</li>");
        }
        sb.append("</ul></section>");

        if (v.testResult != null) {
            sb.append("<section><h2>Differential execution</h2><table><thead><tr><th>Test</th><th>Base</th><th>Head</th></tr></thead><tbody>");
            for (String id : v.testResult.testIds()) {
                String b = v.testResult.base().containsKey(id) ? v.testResult.base().get(id).status() : "absent";
                String h = v.testResult.head().containsKey(id) ? v.testResult.head().get(id).status() : "absent";
                sb.append("<tr").append(b.equals(h) ? "" : " class=\"delta\"").append("><td><code>").append(esc(id)).append("</code></td><td>")
                        .append(esc(b)).append("</td><td>").append(esc(h)).append("</td></tr>");
            }
            sb.append("</tbody></table></section>");
        }

        if (v.agentContext != null) {
            sb.append("<section><h2>Agent context <span class=\"muted\">(Flight Recorder · context only)</span></h2>");
            sb.append("<p>Actions attempted ").append(v.agentContext.get("actions_attempted")).append(" · completed ")
                    .append(v.agentContext.get("actions_completed")).append(" · changed files verified after last edit ")
                    .append(esc(str(v.agentContext.get("changed_files_verified_after_last_edit")))).append("</p><table><thead><tr><th>File</th><th>Last agent edit</th><th>Status</th></tr></thead><tbody>");
            for (Object o : (List<?>) v.agentContext.get("files")) {
                Map<?, ?> f = (Map<?, ?>) o;
                String st = str(f.get("status"));
                sb.append("<tr").append(st.equals("verified") ? "" : " class=\"delta\"").append("><td><code>").append(esc(str(f.get("file"))))
                        .append("</code></td><td>").append(f.get("last_agent_edit_seq")).append("</td><td>").append(esc(st)).append("</td></tr>");
            }
            sb.append("</tbody></table>");
            for (String f : strList(v.agentContext.get("findings"))) sb.append("<p class=\"finding\">").append(esc(f)).append("</p>");
            sb.append("</section>");
        }

        if (!v.refactorOnly.isEmpty()) {
            sb.append("<section><h2>Excluded as refactor-only</h2><ul>");
            for (String r : v.refactorOnly) sb.append("<li><code>").append(esc(r)).append("</code> — renames or layout only; normalised bodies identical</li>");
            sb.append("</ul></section>");
        }

        sb.append("<section><h2>Coverage</h2><table><thead><tr><th>Changed method</th><th>Claims</th><th>Status</th></tr></thead><tbody>");
        for (Object o : (List<?>) v.coverage.get("changed_methods")) {
            Map<?, ?> r = (Map<?, ?>) o;
            sb.append("<tr><td><code>").append(esc(str(r.get("method")))).append("</code></td><td>").append(r.get("claims"))
                    .append("</td><td>").append(esc(str(r.get("status")))).append("</td></tr>");
        }
        sb.append("</tbody></table><h3>Excluded from analysis</h3><ul>");
        for (String e : strList(v.coverage.get("excluded_from_analysis"))) sb.append("<li>").append(esc(e)).append("</li>");
        sb.append("</ul></section>");

        sb.append("<section><h2>Audit log</h2><ul class=\"audit\">");
        for (Auditor.Note n : v.audit) sb.append("<li><code>").append(esc(n.claimRef())).append("</code> ").append(esc(n.check())).append(": ").append(esc(n.result())).append("</li>");
        sb.append("</ul></section>");
        sb.append("<footer>Generated deterministically from javac facts, test runs and templates. No language model wrote any sentence on this page.</footer>");
        sb.append("</main></body></html>\n");
        return sb.toString();
    }

    private static void htmlSection(StringBuilder sb, Vbe v, String title, java.util.function.Predicate<Claim> p) {
        List<Claim> cl = v.claims.stream().filter(p).toList();
        sb.append("<section><h2>").append(esc(title)).append("</h2>");
        if (cl.isEmpty()) { sb.append("<p class=\"muted\">None.</p></section>"); return; }
        Map<String, List<Claim>> byOp = new TreeMap<>();
        for (Claim c : cl) byOp.computeIfAbsent(c.operation, k -> new ArrayList<>()).add(c);
        for (Map.Entry<String, List<Claim>> e : byOp.entrySet()) {
            sb.append("<h3>").append(esc(e.getKey())).append("</h3>");
            for (Claim c : e.getValue()) claimHtml(sb, v, c, false);
        }
        sb.append("</section>");
    }

    private static void claimHtml(StringBuilder sb, Vbe v, Claim c, boolean open) {
        sb.append("<details class=\"claim").append(c.risk ? " risk" : "").append("\"").append(open ? " open" : "").append("><summary>");
        sb.append("<span class=\"badge ").append(shortLevel(c.level)).append("\">").append(shortLevel(c.level)).append("</span>");
        sb.append("<span class=\"id\">").append(c.id).append("</span>");
        sb.append("<span class=\"kind\">").append(c.kind).append(" · ").append(c.changeStatus).append("</span>");
        sb.append("<span class=\"stmt\">").append(code(esc(c.statement))).append("</span>");
        sb.append("<span class=\"subj\">").append(esc(c.subject)).append("</span></summary><div class=\"drawer\">");
        list(sb, "Evidence", c.evidence.stream().map(e -> e.id + " · " + e.type + " · " + e.source + " — " + e.detail
                + (e.locations.isEmpty() ? "" : " [" + String.join(", ", e.locations) + "]")).toList());
        list(sb, "Observed in tests", c.supportingTests);
        list(sb, "Assumptions", c.assumptions);
        list(sb, "Limitations", c.limitations);
        list(sb, "Audit", c.auditNotes);
        for (Facts.Span s : c.slice.stream().distinct().toList()) {
            List<String> lines = c.changeStatus.equals("removed") && !v.headSources.containsKey(s.file())
                    ? v.baseSources.get(s.file()) : v.headSources.getOrDefault(s.file(), v.baseSources.get(s.file()));
            if (lines == null) continue;
            sb.append("<div class=\"slice\"><div class=\"slice-h\">").append(esc(s.label())).append("</div><pre>");
            int end = Math.min(s.endLine(), s.startLine() + 15);
            for (int i = s.startLine(); i <= end && i <= lines.size(); i++) {
                sb.append("<span class=\"ln\">").append(i).append("</span>").append(esc(lines.get(i - 1))).append('\n');
            }
            if (end < s.endLine()) sb.append("<span class=\"ln\">…</span>\n");
            sb.append("</pre></div>");
        }
        sb.append("</div></details>");
    }

    private static void list(StringBuilder sb, String title, List<String> items) {
        if (items.isEmpty()) return;
        sb.append("<h4>").append(title).append("</h4><ul>");
        for (String i : items) sb.append("<li>").append(code(esc(i))).append("</li>");
        sb.append("</ul>");
    }

    private static void stat(StringBuilder sb, long n, String label) {
        sb.append("<div class=\"stat\"><b>").append(n).append("</b><span>").append(label).append("</span></div>");
    }

    static List<String> gaps(Vbe v) {
        return strList(v.coverage.get("gaps"));
    }

    static String shortLevel(String level) {
        return level.substring(0, level.indexOf('_'));
    }

    static List<String> strList(Object o) {
        List<String> out = new ArrayList<>();
        if (o instanceof List<?> l) for (Object x : l) out.add(String.valueOf(x));
        return out;
    }

    static String str(Object o) {
        return o == null ? "" : o.toString();
    }

    static String esc(String s) {
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\"", "&quot;");
    }

    static String code(String escaped) {
        return escaped.replaceAll("`([^`]+)`", "<code>$1</code>");
    }

    private static final String CSS = """
            :root{--bg:#fbfaf7;--fg:#1d1d1b;--muted:#6b6a64;--line:#e4e1d8;--card:#fff;--warn:#9a5b00;--warnbg:#fff4e0;--ok:#1f6b3a;--okbg:#e9f6ee;--risk:#b3261e;
            --l1:#2b5aa8;--l2:#6b4fb0;--l3:#1f7a5a;--u:#b3261e}
            @media (prefers-color-scheme:dark){:root{--bg:#161614;--fg:#ecebe6;--muted:#a3a29a;--line:#33322e;--card:#1e1e1b;--warnbg:#3a2a10;--warn:#f0b35a;--okbg:#123222;--ok:#7fd39d;--risk:#f2867e}}
            *{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
            main{max-width:980px;margin:0 auto;padding:32px 20px 64px}h2{font-size:18px;margin:36px 0 10px;border-bottom:1px solid var(--line);padding-bottom:6px}
            h3{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:18px 0 8px}h4{font-size:12px;margin:10px 0 4px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
            code{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace;background:rgba(127,127,127,.12);padding:1px 4px;border-radius:4px}
            .eyebrow{margin:0;color:var(--muted);font-size:13px;letter-spacing:.04em}.pin{margin:4px 0 16px;color:var(--muted);font-size:13px}
            .verdict{padding:14px 16px;border-radius:10px;font-weight:600}.verdict.warn{background:var(--warnbg);color:var(--warn)}.verdict.ok{background:var(--okbg);color:var(--ok)}
            .stats{display:flex;gap:10px;flex-wrap:wrap;margin:14px 0}.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:120px}
            .stat b{display:block;font-size:22px}.stat span{color:var(--muted);font-size:12px}
            .claim{background:var(--card);border:1px solid var(--line);border-radius:10px;margin:8px 0;padding:0}
            .claim.gap{padding:10px 14px;color:var(--risk)}.claim.risk{border-left:4px solid var(--risk)}
            summary{list-style:none;cursor:pointer;padding:10px 14px;display:grid;grid-template-columns:auto auto 1fr;gap:4px 10px;align-items:baseline}
            summary::-webkit-details-marker{display:none}.stmt{grid-column:1/-1}.subj{grid-column:1/-1;color:var(--muted);font-size:12.5px}
            .id{font:12px ui-monospace,monospace;color:var(--muted)}.kind{font-size:12px;color:var(--muted)}
            .badge{font:600 11px ui-monospace,monospace;padding:2px 6px;border-radius:5px;color:#fff}.L1{background:var(--l1)}.L2{background:var(--l2)}.L3{background:var(--l3)}.U{background:var(--u)}
            .drawer{padding:0 14px 12px;border-top:1px dashed var(--line)}.drawer ul{margin:4px 0;padding-left:18px}
            .slice{margin:10px 0;border:1px solid var(--line);border-radius:8px;overflow:hidden}.slice-h{font:12px ui-monospace,monospace;padding:4px 10px;background:rgba(127,127,127,.08);color:var(--muted)}
            pre{margin:0;padding:8px 10px;overflow-x:auto;font:12.5px/1.5 ui-monospace,monospace}.ln{display:inline-block;width:34px;color:var(--muted);user-select:none}
            table{width:100%;border-collapse:collapse;font-size:13.5px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line)}tr.delta td{color:var(--warn);font-weight:600}
            .muted{color:var(--muted)}.finding{background:var(--warnbg);color:var(--warn);padding:8px 12px;border-radius:8px;margin:8px 0}
            .audit{font-size:13px}footer{margin-top:40px;color:var(--muted);font-size:12.5px}
            """;
}
