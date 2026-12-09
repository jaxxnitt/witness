package dev.witness.intellij;

import com.intellij.openapi.editor.Document;
import org.jetbrains.annotations.Nullable;

/**
 * Finds a review line in the current document. The review was made from the file as it was then; if the
 * file has been edited since, the stored line number may point at different code. Each block, step and
 * question carries the text of its line ("anchor"), so look for that text near the stored line.
 */
final class Lines {
    private static final int SEARCH = 400;

    private Lines() {
    }

    /** 1-based line in doc, or -1 when the anchored code is gone. Without an anchor, trusts the number. */
    static int resolve(Document doc, int line, @Nullable String anchor) {
        int count = doc.getLineCount();
        if (line < 1) {
            return -1;
        }
        if (anchor == null || anchor.isBlank()) {
            return line <= count ? line : -1;
        }
        if (line <= count && anchor.equals(text(doc, line))) {
            return line;
        }
        for (int d = 1; d <= SEARCH; d++) {
            if (line - d >= 1 && line - d <= count && anchor.equals(text(doc, line - d))) {
                return line - d;
            }
            if (line + d <= count && anchor.equals(text(doc, line + d))) {
                return line + d;
            }
        }
        return -1;
    }

    static String text(Document doc, int line) {
        return doc.getCharsSequence().subSequence(doc.getLineStartOffset(line - 1), doc.getLineEndOffset(line - 1))
                .toString().strip();
    }
}
