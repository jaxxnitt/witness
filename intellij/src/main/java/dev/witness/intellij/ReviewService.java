package dev.witness.intellij;

import com.google.gson.Gson;
import com.intellij.openapi.Disposable;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.components.Service;
import com.intellij.openapi.diagnostic.Logger;
import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.editor.EditorFactory;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.util.Disposer;
import com.intellij.openapi.vfs.VirtualFile;
import org.jetbrains.annotations.Nullable;

import java.io.IOException;
import java.io.Reader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;

/**
 * Holds the Witness review for one project. A review is loaded from {@code .witness/review.json}
 * in the project root automatically, or from any file via Tools | Load Witness Review.
 */
@Service(Service.Level.PROJECT)
public final class ReviewService implements Disposable {
    private static final Logger LOG = Logger.getInstance(ReviewService.class);

    private final Project project;
    private final List<Runnable> listeners = new CopyOnWriteArrayList<>();
    private volatile Review review;
    private volatile Path source;
    private boolean triedAutoLoad;

    public ReviewService(Project project) {
        this.project = project;
        EditorFactory.getInstance().getEventMulticaster().addEditorMouseListener(new BlockClickListener(), this);
    }

    public static ReviewService get(Project project) {
        return project.getService(ReviewService.class);
    }

    public Project project() {
        return project;
    }

    public @Nullable Review review() {
        ensureAutoLoaded();
        return review;
    }

    public @Nullable Path source() {
        return source;
    }

    public synchronized void ensureAutoLoaded() {
        if (triedAutoLoad || review != null) {
            return;
        }
        triedAutoLoad = true;
        String base = project.getBasePath();
        if (base == null) {
            return;
        }
        Path auto = Path.of(base, ".witness", "review.json");
        if (Files.isRegularFile(auto)) {
            try {
                load(auto);
            } catch (IOException | RuntimeException e) {
                LOG.warn("Could not read " + auto, e);
            }
        }
    }

    public void load(Path path) throws IOException {
        Review loaded;
        try (Reader reader = Files.newBufferedReader(path)) {
            loaded = new Gson().fromJson(reader, Review.class);
        }
        if (loaded == null || loaded.files == null) {
            throw new IOException(path + " is not a Witness review.json");
        }
        review = loaded;
        source = path;
        listeners.forEach(Runnable::run);
        ApplicationManager.getApplication().invokeLater(() -> {
            if (project.isDisposed()) {
                return;
            }
            for (Editor editor : EditorFactory.getInstance().getAllEditors()) {
                if (project.equals(editor.getProject())) {
                    EditorDecorator.decorate(editor, this);
                }
            }
        });
    }

    /** The part of the review about this file, matched by its path relative to the analysed project. */
    public @Nullable Review.FileReview fileFor(@Nullable VirtualFile file) {
        Review r = review;
        if (r == null || file == null) {
            return null;
        }
        String path = file.getPath();
        for (Review.FileReview f : r.files) {
            if (path.endsWith("/" + f.path) || path.equals(f.path)) {
                return f;
            }
        }
        return null;
    }

    public void addListener(Runnable listener, Disposable parent) {
        listeners.add(listener);
        Disposer.register(parent, () -> listeners.remove(listener));
    }

    @Override
    public void dispose() {
        listeners.clear();
    }
}
