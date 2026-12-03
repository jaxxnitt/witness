package dev.witness.claims;

import dev.witness.model.Facts;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** A typed, machine-readable statement about behaviour (PRD §5.1). */
public final class Claim {
    public static final String L1 = "L1_structural";
    public static final String L2 = "L2_statically_analysed";
    public static final String L3 = "L3_dynamically_observed";
    public static final String L4 = "L4_proven";
    public static final String U = "U_unknown";

    public static final List<String> KINDS = List.of(
            "api_contract", "inputs_outputs", "control_flow", "data_flow", "state_mutation", "side_effect",
            "failure_behaviour", "concurrency", "config_dependence", "security_flow", "performance_shape");

    public String id = "";
    public String kind;
    public String subject;        // display, e.g. OrderService.refund(String)
    public String subjectKey;     // method key
    public String statement;
    public String changeStatus;   // introduced | removed | modified
    public String level;
    public boolean risk;          // highlighted for reviewer attention (swallowed exception, removed check, ...)
    public String operation = ""; // entry point(s) that reach the subject
    public final List<Evidence> evidence = new ArrayList<>();
    public final List<String> assumptions = new ArrayList<>();
    public final List<String> limitations = new ArrayList<>();
    public final List<String> auditNotes = new ArrayList<>();
    public final List<Facts.Span> slice = new ArrayList<>();
    public final List<String> supportingTests = new ArrayList<>();

    // Internal links used by the auditor; not serialised.
    public transient Facts.Call call;
    public transient Facts.Method headMethod;
    public transient Facts.Method baseMethod;
    public transient String fact = "";

    public Claim(String kind, String subjectKey, String subject, String statement, String changeStatus, String level) {
        this.kind = kind;
        this.subjectKey = subjectKey;
        this.subject = subject;
        this.statement = statement;
        this.changeStatus = changeStatus;
        this.level = level;
    }

    /** Identity used to compare two VBEs: what a reviewer would read, without ids or line numbers. */
    public String fingerprint() {
        return kind + "|" + subjectKey + "|" + changeStatus + "|" + level + "|" + statement;
    }

    public boolean isUnknown() {
        return U.equals(level);
    }

    public Map<String, Object> toJson() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", id);
        m.put("kind", kind);
        m.put("subject", subject);
        m.put("subject_key", subjectKey);
        m.put("operation", operation);
        m.put("statement", statement);
        m.put("change_status", changeStatus);
        m.put("level", level);
        m.put("risk", risk);
        m.put("evidence", evidence.stream().map(e -> e.id).toList());
        m.put("supporting_tests", supportingTests);
        m.put("assumptions", assumptions);
        m.put("limitations", limitations);
        m.put("audit", auditNotes);
        m.put("slice", slice.stream().map(Facts.Span::label).toList());
        return m;
    }

    /** One inspectable evidence artefact. */
    public static final class Evidence {
        public String id = "";
        public final String type;      // ast_fact | analysis | test_diff | agent_trace
        public final String source;    // analysis name / test id
        public final String detail;
        public final List<String> locations = new ArrayList<>();

        public Evidence(String type, String source, String detail) {
            this.type = type;
            this.source = source;
            this.detail = detail;
        }

        public Map<String, Object> toJson() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", id);
            m.put("type", type);
            m.put("source", source);
            m.put("detail", detail);
            m.put("locations", locations);
            return m;
        }
    }
}
