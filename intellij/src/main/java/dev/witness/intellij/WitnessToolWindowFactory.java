package dev.witness.intellij;

import com.intellij.icons.AllIcons;
import com.intellij.openapi.Disposable;
import com.intellij.openapi.actionSystem.ActionManager;
import com.intellij.openapi.actionSystem.ActionPlaces;
import com.intellij.openapi.actionSystem.AnAction;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.fileEditor.OpenFileDescriptor;
import com.intellij.openapi.project.DumbAware;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.vfs.LocalFileSystem;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.openapi.wm.ToolWindow;
import com.intellij.openapi.wm.ToolWindowFactory;
import com.intellij.ui.components.JBLabel;
import com.intellij.ui.components.JBList;
import com.intellij.ui.components.JBScrollPane;
import com.intellij.ui.content.Content;
import com.intellij.ui.content.ContentFactory;
import com.intellij.util.ui.JBUI;
import com.intellij.util.ui.UIUtil;
import org.jetbrains.annotations.NotNull;
import org.jetbrains.annotations.Nullable;

import javax.swing.*;
import java.awt.*;
import java.awt.event.KeyAdapter;
import java.awt.event.KeyEvent;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/** The "Witness" tool window: every question a reviewer should answer, most serious first. */
public final class WitnessToolWindowFactory implements ToolWindowFactory, DumbAware {
    @Override
    public void createToolWindowContent(@NotNull Project project, @NotNull ToolWindow toolWindow) {
        Panel panel = new Panel(project);
        Content content = ContentFactory.getInstance().createContent(panel, "", false);
        content.setDisposer(panel);
        toolWindow.getContentManager().addContent(content);
    }

    /** One row in the list. */
    private record Item(int severity, String text, @Nullable String file, int line, String where) {
    }

    private static final class Panel extends JPanel implements Disposable {
        private final Project project;
        private final JBLabel header = new JBLabel();
        private final DefaultListModel<Item> model = new DefaultListModel<>();
        private final JBList<Item> list = new JBList<>(model);

        Panel(Project project) {
            super(new BorderLayout());
            this.project = project;
            header.setBorder(JBUI.Borders.empty(8, 10));
            header.setVerticalAlignment(SwingConstants.TOP);

            JButton load = new JButton("Load review…");
            load.addActionListener(e -> {
                AnAction action = ActionManager.getInstance().getAction("Witness.LoadReview");
                if (action != null) {
                    ActionManager.getInstance().tryToExecute(action, null, this, ActionPlaces.TOOLWINDOW_CONTENT, true);
                }
            });
            JPanel top = new JPanel(new BorderLayout());
            top.add(header, BorderLayout.CENTER);
            JPanel buttons = new JPanel(new FlowLayout(FlowLayout.RIGHT));
            buttons.add(load);
            top.add(buttons, BorderLayout.EAST);
            add(top, BorderLayout.NORTH);

            list.setCellRenderer(new Renderer());
            list.addMouseListener(new MouseAdapter() {
                @Override
                public void mouseClicked(MouseEvent e) {
                    if (e.getClickCount() >= 1) {
                        navigate(list.getSelectedValue());
                    }
                }
            });
            list.addKeyListener(new KeyAdapter() {
                @Override
                public void keyPressed(KeyEvent e) {
                    if (e.getKeyCode() == KeyEvent.VK_ENTER) {
                        navigate(list.getSelectedValue());
                    }
                }
            });
            add(new JBScrollPane(list), BorderLayout.CENTER);

            ReviewService service = ReviewService.get(project);
            service.addListener(() -> ApplicationManager.getApplication().invokeLater(this::refresh), this);
            refresh();
        }

        private void refresh() {
            Review review = ReviewService.get(project).review();
            model.clear();
            if (review == null) {
                header.setText("<html><b>No Witness review loaded.</b><br>Put one at <code>.witness/review.json</code> "
                        + "in the project, or click Load review.</html>");
                return;
            }
            List<Item> items = new ArrayList<>();
            for (Review.AgentQuestion q : review.agentQuestions) {
                items.add(new Item(q.severity, q.text, q.file, 1, "agent session"));
            }
            for (Review.FileReview f : review.files) {
                for (Review.Block b : f.blocks) {
                    for (Review.Question q : b.questions) {
                        items.add(new Item(q.severity, q.text, f.path, b.startLine,
                                f.className + " · " + b.kind + " " + b.name));
                    }
                }
            }
            items.sort(Comparator.comparingInt(Item::severity));
            items.forEach(model::addElement);
            Review.Summary s = review.summary;
            header.setText("<html><b>Before you approve: " + items.size() + (items.size() == 1 ? " question" : " questions")
                    + "</b><br><span style='color:gray'>" + (s == null ? "" : s.files + " files changed · " + s.claims
                    + " facts checked · " + s.flagged + " flagged · " + s.unknowns + " unknown") + "</span></html>");
        }

        private void navigate(@Nullable Item item) {
            if (item == null || item.file() == null || project.getBasePath() == null) {
                return;
            }
            VirtualFile vf = LocalFileSystem.getInstance().findFileByPath(project.getBasePath() + "/" + item.file());
            if (vf != null) {
                new OpenFileDescriptor(project, vf, Math.max(item.line() - 1, 0), 0).navigate(true);
            }
        }

        @Override
        public void dispose() {
        }
    }

    private static final class Renderer extends JPanel implements ListCellRenderer<Item> {
        private final JBLabel icon = new JBLabel();
        private final JBLabel text = new JBLabel();

        Renderer() {
            super(new BorderLayout(JBUI.scale(8), 0));
            setBorder(JBUI.Borders.empty(6, 10));
            icon.setVerticalAlignment(SwingConstants.TOP);
            text.setVerticalAlignment(SwingConstants.TOP);
            add(icon, BorderLayout.WEST);
            add(text, BorderLayout.CENTER);
        }

        @Override
        public Component getListCellRendererComponent(JList<? extends Item> list, Item item, int index,
                                                      boolean selected, boolean focused) {
            icon.setIcon(switch (item.severity()) {
                case 0 -> AllIcons.General.Error;
                case 1 -> AllIcons.General.Warning;
                default -> AllIcons.General.Information;
            });
            int width = Math.max(list.getWidth() - JBUI.scale(60), JBUI.scale(200));
            text.setText("<html><div style='width:" + width + "px'>" + Html.esc(item.text())
                    + "<br><span style='color:gray'>" + Html.esc(item.where()) + "</span></div></html>");
            setBackground(selected ? UIUtil.getListSelectionBackground(focused) : UIUtil.getListBackground());
            text.setForeground(selected ? UIUtil.getListSelectionForeground(focused) : UIUtil.getListForeground());
            return this;
        }
    }
}
