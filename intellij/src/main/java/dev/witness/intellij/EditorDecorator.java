package dev.witness.intellij;

import com.intellij.icons.AllIcons;
import com.intellij.openapi.editor.Document;
import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.editor.Inlay;
import com.intellij.openapi.editor.markup.GutterIconRenderer;
import com.intellij.openapi.editor.markup.HighlighterLayer;
import com.intellij.openapi.editor.markup.MarkupModel;
import com.intellij.openapi.editor.markup.RangeHighlighter;
import com.intellij.openapi.editor.markup.TextAttributes;
import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.util.Key;
import com.intellij.openapi.util.text.StringUtil;
import com.intellij.ui.JBColor;
import org.jetbrains.annotations.NotNull;
import org.jetbrains.annotations.Nullable;

import javax.swing.*;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;

/** Adds Witness block headers, step labels, edited-line highlights and gutter badges to an editor. */
final class EditorDecorator {
    private static final Key<List<Runnable>> DECORATIONS = Key.create("witness.decorations");
    private static final JBColor ADDED_BG = new JBColor(0xE9F6EC, 0x173322);

    private EditorDecorator() {
    }

    static void decorate(@NotNull Editor editor, @NotNull ReviewService service) {
        clear(editor);
        Review.FileReview file = service.fileFor(FileDocumentManager.getInstance().getFile(editor.getDocument()));
        if (file == null) {
            return;
        }
        Document doc = editor.getDocument();
        int lineCount = doc.getLineCount();
        if (lineCount == 0) {
            return;
        }
        MarkupModel markup = editor.getMarkupModel();
        List<Runnable> undo = new ArrayList<>();

        for (Review.Block block : file.blocks) {
            if ("same".equals(block.status) && block.questions.isEmpty()) {
                continue;
            }
            // Inlays and highlighters are attached to offsets, so IntelliJ moves them as the user types.
            // When the file was edited before this editor opened, find each line again by its text.
            int start = Lines.resolve(doc, block.startLine, block.anchor);
            if (start < 1) {
                continue;
            }
            int shift = start - block.startLine;
            Inlay<?> header = editor.getInlayModel().addBlockElement(
                    doc.getLineStartOffset(start - 1), false, true, 1,
                    BlockRenderer.header(block, indent(doc, start)));
            if (header != null) {
                undo.add(header::dispose);
            }
            if (!block.setup) {
                for (Review.Step step : block.steps) {
                    int line = Lines.resolve(doc, step.line + shift, step.anchor);
                    if ("sig".equals(step.kind) || line < 1) {
                        continue;
                    }
                    Inlay<?> label = editor.getInlayModel().addBlockElement(
                            doc.getLineStartOffset(line - 1), false, true, 0,
                            BlockRenderer.step(block, step, indent(doc, line)));
                    if (label != null) {
                        undo.add(label::dispose);
                    }
                }
            }
            TextAttributes added = new TextAttributes();
            added.setBackgroundColor(ADDED_BG);
            for (int stored : block.addedLines) {
                int line = stored + shift;
                if (line >= 1 && line <= lineCount && (block.anchor == null || line - start <= block.endLine - block.startLine)) {
                    RangeHighlighter h = markup.addLineHighlighter(line - 1, HighlighterLayer.CARET_ROW - 1, added);
                    undo.add(() -> markup.removeHighlighter(h));
                }
            }
            Badge badge = Badge.of(block);
            if (badge != null) {
                RangeHighlighter h = markup.addLineHighlighter(start - 1, HighlighterLayer.ADDITIONAL_SYNTAX, null);
                h.setGutterIconRenderer(badge);
                undo.add(() -> markup.removeHighlighter(h));
            }
            // a gutter icon on the exact line each question is about
            for (Review.Question q : block.questions) {
                if (q.line <= 0 || q.line == block.startLine) {
                    continue;
                }
                int line = Lines.resolve(doc, q.line + shift, q.anchor);
                if (line >= 1) {
                    RangeHighlighter h = markup.addLineHighlighter(line - 1, HighlighterLayer.ADDITIONAL_SYNTAX, null);
                    h.setGutterIconRenderer(Badge.question(q.severity, q.text));
                    undo.add(() -> markup.removeHighlighter(h));
                }
            }
        }
        // findings outside any block: config files, deleted tests, dependencies, …
        for (Review.Finding f : file.findings) {
            int line = Lines.resolve(doc, Math.max(f.line, 1), f.anchor);
            if (line < 1) {
                line = 1;
            }
            if (line <= lineCount) {
                RangeHighlighter h = markup.addLineHighlighter(line - 1, HighlighterLayer.ADDITIONAL_SYNTAX, null);
                h.setGutterIconRenderer(Badge.question(f.severityRank(), f.text));
                undo.add(() -> markup.removeHighlighter(h));
            }
        }
        editor.putUserData(DECORATIONS, undo);
    }

    static void clear(@NotNull Editor editor) {
        List<Runnable> undo = editor.getUserData(DECORATIONS);
        if (undo != null) {
            undo.forEach(Runnable::run);
            editor.putUserData(DECORATIONS, null);
        }
    }

    private static int indent(Document doc, int line) {
        int start = doc.getLineStartOffset(line - 1);
        int end = doc.getLineEndOffset(line - 1);
        CharSequence text = doc.getCharsSequence();
        int n = 0;
        for (int i = start; i < end && (text.charAt(i) == ' ' || text.charAt(i) == '\t'); i++) {
            n += text.charAt(i) == '\t' ? 4 : 1;
        }
        return n;
    }

    /** One gutter icon per block: the most important thing about it. */
    private static final class Badge extends GutterIconRenderer {
        private final Icon icon;
        private final String tooltip;

        private Badge(Icon icon, String tooltip) {
            this.icon = icon;
            this.tooltip = tooltip;
        }

        static Badge question(int severity, String text) {
            Icon icon = switch (severity) {
                case 0 -> AllIcons.General.Error;
                case 1 -> AllIcons.General.Warning;
                default -> AllIcons.General.Information;
            };
            return new Badge(icon, "Witness: " + text);
        }

        static @Nullable Badge of(Review.Block b) {
            if (!b.questions.isEmpty() && b.questions.get(0).severity <= 1
                    && (b.questions.get(0).line <= 0 || b.questions.get(0).line == b.startLine)) {
                return question(b.questions.get(0).severity, b.questions.get(0).text);
            }
            if (!b.unknowns.isEmpty()) {
                return new Badge(AllIcons.General.QuestionDialog, "Witness could not establish: " + String.join("; ", b.unknowns));
            }
            if (!b.flagged.isEmpty()) {
                return new Badge(AllIcons.General.Warning, "Witness wants a human to check: " + b.flagged.get(0).statement);
            }
            if (!b.testsFailing.isEmpty()) {
                return new Badge(AllIcons.RunConfigurations.TestFailed, "Failing: " + String.join(", ", b.testsFailing));
            }
            if (!b.testsPassing.isEmpty()) {
                return new Badge(AllIcons.RunConfigurations.TestPassed, "Passing tests exercise this: " + String.join(", ", b.testsPassing));
            }
            if (b.noEvidence) {
                return new Badge(AllIcons.General.Information, "Changed, but no test or analysis backs it");
            }
            return null;
        }

        @Override
        public @NotNull Icon getIcon() {
            return icon;
        }

        @Override
        public @Nullable String getTooltipText() {
            return StringUtil.shortenTextWithEllipsis(tooltip, 300, 0);
        }

        @Override
        public boolean equals(Object o) {
            return o instanceof Badge other && other.icon == icon && other.tooltip.equals(tooltip);
        }

        @Override
        public int hashCode() {
            return Objects.hash(icon, tooltip);
        }
    }
}
