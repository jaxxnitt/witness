package dev.witness.model;

import java.util.ArrayList;
import java.util.List;

/**
 * Behaviour facts extracted from javac-attributed trees. Facts never contain line
 * numbers in their identity strings, so the same behaviour at a different line is
 * the same fact; line numbers travel separately as evidence locations.
 */
public final class Facts {
    private Facts() { }

    /** A resolved method call. {@code category} drives the claim kind. */
    public record Call(
            String targetKey,       // owner#name(params), fully qualified
            String display,         // Owner.name(..)
            String category,        // db_write, db_read, network, messaging, logging, filesystem, timing, entity_mutation, call
            boolean unconditional,  // not under if/loop/catch/switch/ternary/lambda
            String context,         // e.g. "inside catch (ProviderTimeoutException)"; "" when unconditional
            boolean inTry,
            boolean viaInterface,   // dynamic dispatch through a project interface (implementation chosen by DI)
            int stmtIndex,          // index of the enclosing top-level statement in the method body
            Span span) { }

    public record Throw(String type, boolean unconditional, String context, int stmtIndex, Span span) { }

    /** mode: swallowed | rethrown | retried | handled */
    public record Catch(String types, String mode, List<String> guardedCalls, Span span) { }

    public record Retry(String exception, List<String> targets, String bound, String backoff, Span span) { }

    /** An if-statement without else whose branch only returns or throws. */
    public record Guard(String condition, String action, String context, int stmtIndex, boolean topLevel, Span span) { }

    public record FieldWrite(String field, boolean sharedSingleton, boolean synchronizedCtx, Span span) { }

    public record ConfigRead(String field, String key, Span span) { }

    /** Something the analysis could not establish. reason: reflection | unresolved_symbol | native | dynamic_proxy */
    public record Unknown(String reason, String detail, Span span) { }

    /** Source location of a fact: file relative to the project root, 1-based lines. */
    public record Span(String file, int startLine, int endLine) {
        public String label() {
            return startLine == endLine ? file + ":" + startLine : file + ":" + startLine + "-" + endLine;
        }
    }

    /** All facts for one method or constructor. */
    public static final class Method {
        public String key;            // com.acme.Foo#bar(java.lang.String)
        public String className;      // com.acme.Foo
        public String simpleClass;    // Foo
        public String name;           // bar or <init>
        public String display;        // Foo.bar(String)
        public String signature;      // modifiers + return type + params + throws (normalised)
        public boolean isPublic;
        public boolean isConstructor;
        public boolean beanClass;     // class is a Spring singleton bean
        public String endpoint;       // "GET /orders/{id}" or null
        public Span span;
        public String rawBody = "";
        public String normalizedBody = "";
        public final List<String> annotations = new ArrayList<>();      // method annotations, canonical text
        public final List<String> classAnnotations = new ArrayList<>(); // enclosing class annotations
        public final List<Call> calls = new ArrayList<>();
        public final List<Throw> throwsList = new ArrayList<>();
        public final List<Catch> catches = new ArrayList<>();
        public final List<Retry> retries = new ArrayList<>();
        public final List<Guard> guards = new ArrayList<>();
        public final List<FieldWrite> fieldWrites = new ArrayList<>();
        public final List<ConfigRead> configReads = new ArrayList<>();
        public final List<Unknown> unknowns = new ArrayList<>();
        public final List<Integer> earlyExitStmts = new ArrayList<>(); // top-level statement indices containing a return/throw before the last statement
        public final List<Span> topLevelStatements = new ArrayList<>();
        public boolean synchronizedMethod;
    }
}
