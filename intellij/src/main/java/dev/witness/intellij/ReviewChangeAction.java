package dev.witness.intellij;

import com.intellij.notification.NotificationGroupManager;
import com.intellij.notification.NotificationType;
import com.intellij.openapi.actionSystem.ActionUpdateThread;
import com.intellij.openapi.actionSystem.AnAction;
import com.intellij.openapi.actionSystem.AnActionEvent;
import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.progress.ProgressIndicator;
import com.intellij.openapi.progress.Task;
import com.intellij.openapi.project.Project;
import org.jetbrains.annotations.NotNull;
import org.jetbrains.annotations.Nullable;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

/**
 * Tools | Review This Change with Witness: runs the Witness engine on the working copy (against HEAD, or
 * the branch point when nothing is uncommitted), picks up the latest agent session, and shows the result.
 *
 * Until the engine ships inside the plugin (PRD v0.2 milestone M1) it calls the witness-review command,
 * found via -Dwitness.cli, the WITNESS_CLI environment variable, or witness-review on the PATH.
 */
public final class ReviewChangeAction extends AnAction {
    @Override
    public @NotNull ActionUpdateThread getActionUpdateThread() {
        return ActionUpdateThread.BGT;
    }

    @Override
    public void update(@NotNull AnActionEvent e) {
        e.getPresentation().setEnabled(e.getProject() != null && e.getProject().getBasePath() != null);
    }

    @Override
    public void actionPerformed(@NotNull AnActionEvent e) {
        Project project = e.getProject();
        if (project == null || project.getBasePath() == null) {
            return;
        }
        run(project);
    }

    static void run(Project project) {
        String cli = findCli();
        if (cli == null) {
            notify(project, "Witness engine not found. Set WITNESS_CLI to the path of tools/witness-review, "
                    + "or put witness-review on your PATH.", NotificationType.ERROR);
            return;
        }
        FileDocumentManager.getInstance().saveAllDocuments();
        String root = project.getBasePath();
        Path out = Path.of(root, ".witness", "review.json");
        new Task.Backgroundable(project, "Witness: reviewing this change", true) {
            @Override
            public void run(@NotNull ProgressIndicator indicator) {
                indicator.setIndeterminate(true);
                List<String> cmd = new ArrayList<>(List.of(cli, "--repo", root, "--out", out.toString()));
                try {
                    Process p = new ProcessBuilder(cmd).directory(new File(root)).redirectErrorStream(true).start();
                    String log;
                    try (var in = p.getInputStream()) {
                        log = new String(in.readAllBytes(), StandardCharsets.UTF_8);
                    }
                    if (!p.waitFor(5, TimeUnit.MINUTES)) {
                        p.destroyForcibly();
                        Witness.notify(project, "Witness timed out after 5 minutes.", NotificationType.ERROR);
                        return;
                    }
                    if (p.exitValue() != 0 || !Files.isRegularFile(out)) {
                        Witness.notify(project, "Witness failed:\n" + tail(log), NotificationType.ERROR);
                        return;
                    }
                    ReviewService.get(project).load(out);
                    String first = log.lines().findFirst().orElse("Review ready.");
                    Witness.notify(project, first.replaceFirst(" → .*", ""), NotificationType.INFORMATION);
                } catch (Exception ex) {
                    Witness.notify(project, "Could not run Witness: " + ex.getMessage(), NotificationType.ERROR);
                }
            }
        }.queue();
    }

    static @Nullable String findCli() {
        String prop = System.getProperty("witness.cli");
        if (prop != null && new File(prop).canExecute()) {
            return prop;
        }
        String env = System.getenv("WITNESS_CLI");
        if (env != null && new File(env).canExecute()) {
            return env;
        }
        String path = System.getenv("PATH");
        if (path != null) {
            for (String dir : path.split(File.pathSeparator)) {
                File f = new File(dir, "witness-review");
                if (f.canExecute()) {
                    return f.getAbsolutePath();
                }
            }
        }
        return null;
    }

    private static String tail(String log) {
        String[] lines = log.strip().split("\n");
        return String.join("\n", java.util.Arrays.copyOfRange(lines, Math.max(0, lines.length - 8), lines.length));
    }

    private static void notify(Project project, String text, NotificationType type) {
        Witness.notify(project, text, type);
    }

    /** Notifications in the "Witness" group. */
    static final class Witness {
        static void notify(Project project, String text, NotificationType type) {
            NotificationGroupManager.getInstance().getNotificationGroup("Witness")
                    .createNotification(text, type).notify(project);
        }
    }
}
