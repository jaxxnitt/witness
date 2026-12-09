package dev.witness.intellij;

import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.editor.event.EditorFactoryEvent;
import com.intellij.openapi.editor.event.EditorFactoryListener;
import com.intellij.openapi.project.Project;
import org.jetbrains.annotations.NotNull;

/** Decorates every editor that opens a file covered by the project's Witness review. */
public final class WitnessEditorListener implements EditorFactoryListener {
    @Override
    public void editorCreated(@NotNull EditorFactoryEvent event) {
        Editor editor = event.getEditor();
        Project project = editor.getProject();
        if (project == null || project.isDisposed()) {
            return;
        }
        ReviewService service = ReviewService.get(project);
        service.ensureAutoLoaded();
        EditorDecorator.decorate(editor, service);
    }

    @Override
    public void editorReleased(@NotNull EditorFactoryEvent event) {
        EditorDecorator.clear(event.getEditor());
    }
}
