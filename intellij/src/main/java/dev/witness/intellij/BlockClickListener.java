package dev.witness.intellij;

import com.intellij.openapi.editor.Inlay;
import com.intellij.openapi.editor.event.EditorMouseEvent;
import com.intellij.openapi.editor.event.EditorMouseListener;
import com.intellij.openapi.ui.popup.JBPopupFactory;
import com.intellij.ui.awt.RelativePoint;
import com.intellij.ui.components.JBScrollPane;
import com.intellij.util.ui.JBUI;
import org.jetbrains.annotations.NotNull;

import javax.swing.*;

/** Clicking a block header shows its questions, flags, tests and evidence in a popup. */
final class BlockClickListener implements EditorMouseListener {
    @Override
    public void mouseClicked(@NotNull EditorMouseEvent event) {
        Inlay<?> inlay = event.getInlay();
        if (inlay == null || !(inlay.getRenderer() instanceof BlockRenderer renderer) || renderer.block == null) {
            return;
        }
        event.consume();
        JEditorPane pane = new JEditorPane("text/html", Html.blockDetails(renderer.block));
        pane.setEditable(false);
        pane.setCaretPosition(0);
        JBScrollPane scroll = new JBScrollPane(pane);
        scroll.setPreferredSize(JBUI.size(560, 360));
        JBPopupFactory.getInstance()
                .createComponentPopupBuilder(scroll, pane)
                .setTitle("Witness")
                .setResizable(true)
                .setMovable(true)
                .setRequestFocus(true)
                .createPopup()
                .show(new RelativePoint(event.getMouseEvent()));
    }
}
