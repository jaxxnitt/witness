package dev.witness.change;

import dev.witness.model.Facts;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.TreeSet;

/**
 * Semantic change set between two versions (PRD §9.2, FR-3). Methods are matched by
 * their resolved signature. Bodies are compared after alpha-renaming locals and
 * parameters and dropping comments and layout, so renames and reformatting are
 * reported as refactor-only noise instead of behaviour changes.
 */
public final class ChangeEngine {

    public record Pair(Facts.Method base, Facts.Method head) { }

    public record ChangeSet(
            List<Pair> modified,          // base and head both present (includes signature changes paired by name)
            List<Facts.Method> added,
            List<Facts.Method> removed,
            List<Pair> signatureChanges,  // subset of modified whose keys differ
            List<String> refactorOnly) {

        public List<String> changedHeadKeys() {
            List<String> out = new ArrayList<>();
            modified.forEach(p -> out.add(p.head().key));
            added.forEach(m -> out.add(m.key));
            return out;
        }

        public int size() {
            return modified.size() + added.size() + removed.size();
        }
    }

    private ChangeEngine() { }

    public static ChangeSet diff(Map<String, Facts.Method> base, Map<String, Facts.Method> head) {
        List<Pair> modified = new ArrayList<>();
        List<Facts.Method> added = new ArrayList<>();
        List<Facts.Method> removed = new ArrayList<>();
        List<Pair> signature = new ArrayList<>();
        List<String> refactorOnly = new ArrayList<>();

        TreeSet<String> keys = new TreeSet<>(base.keySet());
        keys.addAll(head.keySet());
        for (String k : keys) {
            Facts.Method b = base.get(k);
            Facts.Method h = head.get(k);
            if (b == null) {
                added.add(h);
            } else if (h == null) {
                removed.add(b);
            } else if (semanticallyDifferent(b, h)) {
                modified.add(new Pair(b, h));
            } else if (!b.rawBody.equals(h.rawBody)) {
                refactorOnly.add(h.display);
            }
        }

        // Pair removed/added methods with the same owner and name as signature changes.
        for (Facts.Method r : new ArrayList<>(removed)) {
            Facts.Method match = null;
            for (Facts.Method a : added) {
                if (a.className.equals(r.className) && a.name.equals(r.name)) {
                    if (match != null) { match = null; break; } // ambiguous overloads: leave as add/remove
                    match = a;
                }
            }
            if (match != null) {
                removed.remove(r);
                added.remove(match);
                Pair p = new Pair(r, match);
                modified.add(p);
                signature.add(p);
            }
        }
        modified.sort((x, y) -> x.head().key.compareTo(y.head().key));
        return new ChangeSet(modified, added, removed, signature, refactorOnly);
    }

    static boolean semanticallyDifferent(Facts.Method b, Facts.Method h) {
        return !b.normalizedBody.equals(h.normalizedBody)
                || !Objects.equals(b.signature, h.signature)
                || !b.annotations.equals(h.annotations)
                || !b.classAnnotations.equals(h.classAnnotations);
    }
}
