package dev.witness.intellij;

import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.editor.EditorCustomElementRenderer;
import com.intellij.openapi.editor.Inlay;
import com.intellij.openapi.editor.colors.EditorFontType;
import com.intellij.openapi.editor.markup.TextAttributes;
import com.intellij.ui.JBColor;
import com.intellij.util.ui.JBUI;
import org.jetbrains.annotations.NotNull;
import org.jetbrains.annotations.Nullable;

import java.awt.*;

/**
 * Draws a label above a line: either a block header ("Method charge(request) → ChargeResult · 2 questions")
 * or a step label inside a block ("Guard: if amount <= 0 → throw IllegalArgumentException").
 */
final class BlockRenderer implements EditorCustomElementRenderer {
    enum Style { HEADER, STEP }

    static final JBColor TEXT = new JBColor(0x1D1D1B, 0xDCDCD6);
    static final JBColor MUTED = new JBColor(0x6B6B66, 0x9B9A94);
    static final JBColor NEW_BG = new JBColor(0xE3F3E8, 0x1D3626);
    static final JBColor NEW_FG = new JBColor(0x1F8A4C, 0x5FD08D);
    static final JBColor CHANGED_BG = new JBColor(0xFFF0D9, 0x3A2C15);
    static final JBColor CHANGED_FG = new JBColor(0xA05F00, 0xF0A43A);
    static final JBColor STEP_BG = new JBColor(0xEEF2FB, 0x232A39);
    static final JBColor STEP_FG = new JBColor(0x29457A, 0xA9C1F0);
    static final JBColor GUARD_BG = new JBColor(0xFFF4E5, 0x3A2614);
    static final JBColor GUARD_FG = new JBColor(0xB54708, 0xF5A25D);
    static final JBColor QUESTION_FG = new JBColor(0xB54708, 0xF5A25D);

    final Style style;
    final String label;      // HEADER: kind word; STEP: full text
    final String detail;     // HEADER: name; STEP: unused
    final String extras;     // HEADER: "2 questions · ✓ 9 tests"
    final int indentColumns;
    final @Nullable Review.Block block;
    final @Nullable String stepKind;

    private BlockRenderer(Style style, String label, String detail, String extras, int indentColumns,
                          @Nullable Review.Block block, @Nullable String stepKind) {
        this.style = style;
        this.label = label;
        this.detail = detail;
        this.extras = extras;
        this.indentColumns = indentColumns;
        this.block = block;
        this.stepKind = stepKind;
    }

    static BlockRenderer header(Review.Block block, int indentColumns) {
        String status = "new".equals(block.status) ? "NEW" : "CHANGED";
        StringBuilder extras = new StringBuilder();
        if (!block.questions.isEmpty()) {
            extras.append(block.questions.size()).append(block.questions.size() == 1 ? " question" : " questions");
        }
        append(extras, block.testsPassing.isEmpty() ? null : "✓ " + block.testsPassing.size()
                + (block.testsPassing.size() == 1 ? " test" : " tests"));
        append(extras, block.testsFailing.isEmpty() ? null : "✗ " + block.testsFailing.size() + " failing");
        append(extras, block.flagged.isEmpty() ? null : "⚠ look here");
        append(extras, block.unknowns.isEmpty() ? null : "? " + block.unknowns.size() + " unknown");
        append(extras, block.noEvidence ? "no evidence" : null);
        return new BlockRenderer(Style.HEADER, status + "  " + block.kind, block.name, extras.toString(),
                indentColumns, block, null);
    }

    static BlockRenderer step(Review.Block block, Review.Step step, int indentColumns) {
        return new BlockRenderer(Style.STEP, step.title, "", "", indentColumns, block, step.kind);
    }

    private static void append(StringBuilder sb, @Nullable String part) {
        if (part == null) {
            return;
        }
        if (!sb.isEmpty()) {
            sb.append("  ·  ");
        }
        sb.append(part);
    }

    private Font font(Editor editor, boolean bold) {
        Font base = editor.getColorsScheme().getFont(bold ? EditorFontType.BOLD : EditorFontType.PLAIN);
        Font ui = JBUI.Fonts.label();
        return ui.deriveFont(bold ? Font.BOLD : Font.PLAIN, (float) Math.max(base.getSize2D() - 1f, 10f));
    }

    private int indentPx(Editor editor) {
        FontMetrics fm = editor.getContentComponent().getFontMetrics(editor.getColorsScheme().getFont(EditorFontType.PLAIN));
        return fm.charWidth(' ') * indentColumns;
    }

    private String fullText() {
        if (style == Style.STEP) {
            return label;
        }
        return label + "  " + detail + (extras.isEmpty() ? "" : "    " + extras);
    }

    @Override
    public int calcWidthInPixels(@NotNull Inlay inlay) {
        Editor editor = inlay.getEditor();
        FontMetrics fm = editor.getContentComponent().getFontMetrics(font(editor, true));
        return indentPx(editor) + fm.stringWidth(fullText()) + JBUI.scale(24);
    }

    @Override
    public int calcHeightInPixels(@NotNull Inlay inlay) {
        return inlay.getEditor().getLineHeight() + JBUI.scale(style == Style.HEADER ? 6 : 2);
    }

    @Override
    public void paint(@NotNull Inlay inlay, @NotNull Graphics g, @NotNull Rectangle r, @NotNull TextAttributes attrs) {
        Editor editor = inlay.getEditor();
        Graphics2D g2 = (Graphics2D) g.create();
        try {
            g2.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
            g2.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON);
            int x = r.x + indentPx(editor);
            int pad = JBUI.scale(6);
            int top = r.y + JBUI.scale(style == Style.HEADER ? 3 : 1);
            int height = r.height - JBUI.scale(style == Style.HEADER ? 5 : 2);
            Font bold = font(editor, true);
            Font plain = font(editor, false);
            FontMetrics fmBold = g2.getFontMetrics(bold);
            FontMetrics fmPlain = g2.getFontMetrics(plain);
            int baseline = top + (height + fmBold.getAscent() - fmBold.getDescent()) / 2;

            if (style == Style.STEP) {
                boolean guard = "guard".equals(stepKind);
                g2.setFont(bold);
                int w = fmBold.stringWidth(label) + 2 * pad;
                g2.setColor(guard ? GUARD_BG : STEP_BG);
                g2.fillRoundRect(x, top, w, height, JBUI.scale(8), JBUI.scale(8));
                g2.setColor(guard ? GUARD_FG : STEP_FG);
                g2.drawString(label, x + pad, baseline);
                return;
            }

            boolean isNew = label.startsWith("NEW");
            String pill = isNew ? "NEW" : "CHANGED";
            String kind = label.substring(pill.length()).trim();
            int pillW = fmBold.stringWidth(pill) + 2 * pad;
            g2.setColor(isNew ? NEW_FG : CHANGED_FG);
            g2.fillRoundRect(x, top, pillW, height, JBUI.scale(6), JBUI.scale(6));
            g2.setColor(JBColor.WHITE);
            g2.setFont(bold);
            g2.drawString(pill, x + pad, baseline);
            int cx = x + pillW + pad;
            g2.setColor(MUTED);
            g2.setFont(plain);
            g2.drawString(kind, cx, baseline);
            cx += fmPlain.stringWidth(kind) + fmPlain.charWidth(' ');
            g2.setColor(TEXT);
            g2.setFont(bold);
            g2.drawString(detail, cx, baseline);
            cx += fmBold.stringWidth(detail);
            if (!extras.isEmpty()) {
                cx += pad * 3;
                g2.setFont(plain);
                g2.setColor(block != null && (!block.questions.isEmpty() || !block.flagged.isEmpty()) ? QUESTION_FG : MUTED);
                g2.drawString(extras + (block != null && !block.questions.isEmpty() ? "   (click for details)" : ""), cx, baseline);
            }
        } finally {
            g2.dispose();
        }
    }
}
