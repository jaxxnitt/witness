package dev.witness.intellij;

import com.intellij.openapi.util.text.StringUtil;

/** HTML for the block details popup. */
final class Html {
    private Html() {
    }

    static String esc(String s) {
        return StringUtil.escapeXmlEntities(s == null ? "" : s);
    }

    static String severityMark(int severity) {
        return switch (severity) {
            case 0 -> "<b style='color:#c0392b'>?</b>";
            case 1 -> "<b style='color:#b26a00'>!</b>";
            case 2 -> "<b style='color:#3c5a99'>•</b>";
            default -> "<b style='color:#888'>·</b>";
        };
    }

    static String blockDetails(Review.Block b) {
        StringBuilder sb = new StringBuilder("<html><body style='margin:8px'>");
        sb.append("<div style='color:gray'>").append(esc(b.kind)).append("</div>");
        sb.append("<div style='font-size:110%'><b>").append(esc(b.name)).append("</b></div>");
        if (!b.meta.isEmpty()) {
            sb.append("<div style='color:gray'>").append(esc(String.join(" · ", b.meta))).append("</div>");
        }
        if (!b.questions.isEmpty()) {
            sb.append("<h3 style='margin-bottom:2px'>Before you approve</h3><table cellpadding='2'>");
            for (Review.Question q : b.questions) {
                sb.append("<tr><td valign='top'>").append(severityMark(q.severity)).append("</td><td>")
                        .append(esc(q.text)).append("</td></tr>");
            }
            sb.append("</table>");
        }
        for (Review.Flag f : b.flagged) {
            sb.append("<p><b style='color:#b26a00'>⚠ Witness wants a human to check:</b> ").append(esc(f.statement));
            for (String l : f.limitations) {
                sb.append("<br><span style='color:gray'>").append(esc(l)).append("</span>");
            }
            sb.append("</p>");
        }
        if (!b.unknowns.isEmpty()) {
            sb.append("<p><b style='color:#c0392b'>Could not be established:</b><br>")
                    .append(esc(String.join("\n", b.unknowns)).replace("\n", "<br>")).append("</p>");
        }
        if (!b.testsPassing.isEmpty() || !b.testsFailing.isEmpty()) {
            sb.append("<h3 style='margin-bottom:2px'>Tests that exercise it</h3>");
            for (String t : b.testsPassing) {
                sb.append("<div>✓ ").append(esc(t)).append("</div>");
            }
            for (String t : b.testsFailing) {
                sb.append("<div style='color:#c0392b'>✗ ").append(esc(t)).append("</div>");
            }
        }
        if (!b.evidence.isEmpty()) {
            sb.append("<h3 style='margin-bottom:2px'>Evidence: ").append(b.evidence.size())
                    .append(" facts Witness checked</h3><table cellpadding='1'>");
            for (Review.Evidence e : b.evidence) {
                sb.append("<tr><td valign='top' style='color:gray'><code>").append(esc(e.level)).append("</code></td><td>")
                        .append(esc(e.statement)).append("</td></tr>");
            }
            sb.append("</table>");
        }
        return sb.append("</body></html>").toString();
    }
}
