package dev.witness.intellij;

import java.util.List;

/**
 * The review.json written by tools/witness-review (schema "witness-review/2") or tools/blockview.py --json
 * (schema "witness-review/1"). Read with Gson; fields missing from older files keep their defaults.
 */
public final class Review {
    public String schema;
    public String vbeId;
    public String title;
    public Summary summary;
    public String base;
    public List<AgentQuestion> agentQuestions = List.of();
    public List<Finding> findings = List.of();
    public List<FileReview> files = List.of();

    public static final class Summary {
        public int files;
        public int claims;
        public int flagged;
        public int unknowns;
        public int findings;
    }

    /** One detector result (schema 2). Severity: critical, high, medium or low. */
    public static final class Finding {
        public String detector;
        public String severity;
        public String file;
        public int line;
        public String text;
        public String anchor;

        public int severityRank() {
            return switch (severity == null ? "" : severity) {
                case "critical" -> 0;
                case "high" -> 1;
                case "medium" -> 2;
                default -> 3;
            };
        }
    }

    public static final class AgentQuestion {
        public int severity;
        public String text;
        public String file;
    }

    public static final class FileReview {
        public String path;
        public String className;
        public String declaration;
        public String agentStatus;
        public boolean newFile;
        public List<String> removedMembers = List.of();
        public List<Block> blocks = List.of();
        public List<Finding> findings = List.of();   // findings outside any block (schema 2)
        public String language;
    }

    public static final class Block {
        public String kind;
        public String name;
        public String title;
        public String status;          // new | changed | same
        public int startLine;
        public int endLine;
        public String anchor;          // text of startLine when the review was made (schema 2)
        public List<String> meta = List.of();
        public boolean setup;          // fields, constants, nested types
        public boolean noEvidence;
        public List<String> testsPassing = List.of();
        public List<String> testsFailing = List.of();
        public List<String> unknowns = List.of();
        public List<Flag> flagged = List.of();
        public List<Question> questions = List.of();
        public List<Step> steps = List.of();
        public List<Integer> addedLines = List.of();
        public List<Evidence> evidence = List.of();
    }

    public static final class Flag {
        public String statement;
        public List<String> limitations = List.of();
        public List<List<Integer>> lines = List.of();
    }

    public static final class Question {
        public int severity;           // 0 unknown, 1 risk, 2 check, 3 note
        public String text;
        public List<String> claims = List.of();
        public int line;               // the line the question is about (schema 2); 0 = the block
        public String anchor;
        public String detector;
    }

    public static final class Step {
        public int line;
        public String title;
        public String kind;            // guard | loop | try | branch | return | throw | simple | sig
        public int depth;
        public String anchor;
    }

    public static final class Evidence {
        public String id;
        public String level;
        public String statement;
        public List<String> limitations = List.of();
    }
}
