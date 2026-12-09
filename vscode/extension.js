// Witness for VS Code, Cursor, Windsurf and other VS Code-based editors.
// Reads .witness/review.json (written by tools/witness-review) and shows:
//   - a CodeLens label above every new or changed block, and above each step inside it
//   - each finding as a diagnostic on the line it concerns (Problems panel and squiggles)
//   - edited lines highlighted
//   - a "Before you approve" list in the Explorer
// Lines are found again by their text ("anchor") after edits, so labels stay on the right code.
"use strict";
const vscode = require("vscode");
const fs = require("fs");
const path = require("path");
const cp = require("child_process");
const lines = require("./lines");

const SEVERITY = [
  vscode.DiagnosticSeverity.Error,
  vscode.DiagnosticSeverity.Warning,
  vscode.DiagnosticSeverity.Information,
  vscode.DiagnosticSeverity.Hint,
];
const RANK = { critical: 0, high: 1, medium: 2, low: 3 };

let review = null;
let root = null;
let showLabels = true;
const edited = new Set();
let diagnostics, addedDecoration, lensEmitter, tree, status;

function activate(context) {
  diagnostics = vscode.languages.createDiagnosticCollection("witness");
  addedDecoration = vscode.window.createTextEditorDecorationType({
    isWholeLine: true,
    backgroundColor: new vscode.ThemeColor("diffEditor.insertedLineBackground"),
    overviewRulerColor: new vscode.ThemeColor("editorOverviewRuler.addedForeground"),
    overviewRulerLane: vscode.OverviewRulerLane.Left,
  });
  lensEmitter = new vscode.EventEmitter();
  tree = new QuestionTree();
  status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  status.command = "witness.questions.focus";
  showLabels = vscode.workspace.getConfiguration("witness").get("showStepLabels", true);

  context.subscriptions.push(
    diagnostics,
    addedDecoration,
    status,
    vscode.window.registerTreeDataProvider("witness.questions", tree),
    vscode.languages.registerCodeLensProvider({ scheme: "file" }, { onDidChangeCodeLenses: lensEmitter.event, provideCodeLenses }),
    vscode.commands.registerCommand("witness.review", runReview),
    vscode.commands.registerCommand("witness.reload", () => load(true)),
    vscode.commands.registerCommand("witness.toggleLabels", () => {
      showLabels = !showLabels;
      lensEmitter.fire();
    }),
    vscode.commands.registerCommand("witness.showBlock", showBlock),
    vscode.commands.registerCommand("witness.open", openAt),
    vscode.window.onDidChangeVisibleTextEditors(() => decorateAll()),
    vscode.workspace.onDidChangeTextDocument((e) => {
      const f = fileFor(e.document);
      if (f && e.contentChanges.length) {
        if (!edited.has(f.path)) {
          edited.add(f.path);
          tree.refresh();
          updateStatus();
        }
        refreshDocument(e.document);
      }
    }),
    vscode.workspace.onDidOpenTextDocument((d) => refreshDocument(d))
  );

  const folder = vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders[0];
  if (folder) {
    root = folder.uri.fsPath;
    const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(folder, ".witness/review.json"));
    watcher.onDidChange(() => load(false));
    watcher.onDidCreate(() => load(false));
    context.subscriptions.push(watcher);
    load(false);
  }
}

function load(verbose) {
  if (!root) return;
  const file = path.join(root, ".witness", "review.json");
  if (!fs.existsSync(file)) {
    review = null;
    if (verbose) vscode.window.showInformationMessage("No Witness review yet. Run “Witness: Review This Change”.");
    refreshAll();
    return;
  }
  try {
    review = JSON.parse(fs.readFileSync(file, "utf8"));
    edited.clear();
  } catch (err) {
    vscode.window.showErrorMessage("Could not read .witness/review.json: " + err.message);
    return;
  }
  refreshAll();
}

function refreshAll() {
  diagnostics.clear();
  for (const doc of vscode.workspace.textDocuments) refreshDocument(doc);
  lensEmitter.fire();
  tree.refresh();
  updateStatus();
}

function fileFor(doc) {
  if (!review || !root || doc.uri.scheme !== "file") return null;
  const rel = path.relative(root, doc.uri.fsPath).split(path.sep).join("/");
  return (review.files || []).find((f) => f.path === rel) || null;
}

function docLines(doc) {
  return { count: doc.lineCount, text: (n) => doc.lineAt(n - 1).text };
}

// All questions and findings of a file, with their current line.
function itemsFor(doc, f) {
  const L = docLines(doc);
  const out = [];
  for (const b of f.blocks || []) {
    const start = lines.resolve(L, b.startLine, b.anchor);
    const shift = start > 0 ? start - b.startLine : 0;
    for (const q of b.questions || []) {
      const stored = q.line > 0 ? q.line : b.startLine;
      const line = lines.resolve(L, stored + shift, q.line > 0 ? q.anchor : b.anchor);
      if (line > 0) out.push({ severity: q.severity, text: q.text, line, detector: q.detector || (q.claims || [])[0] || "" });
    }
  }
  for (const x of f.findings || []) {
    const line = lines.resolve(L, Math.max(1, x.line), x.anchor);
    out.push({ severity: RANK[x.severity] ?? 3, text: x.text, line: line > 0 ? line : 1, detector: x.detector });
  }
  return out.sort((a, b) => a.severity - b.severity);
}

function refreshDocument(doc) {
  const f = fileFor(doc);
  if (!f) {
    diagnostics.delete(doc.uri);
    return;
  }
  const max = vscode.workspace.getConfiguration("witness").get("maxFindingsPerFile", 7);
  const diags = itemsFor(doc, f)
    .slice(0, max)
    .map((it) => {
      const range = doc.lineAt(Math.min(it.line, doc.lineCount) - 1).range;
      const d = new vscode.Diagnostic(range, it.text, SEVERITY[it.severity] ?? vscode.DiagnosticSeverity.Hint);
      d.source = "Witness";
      if (it.detector) d.code = it.detector;
      return d;
    });
  diagnostics.set(doc.uri, diags);
  for (const ed of vscode.window.visibleTextEditors) if (ed.document === doc) decorate(ed);
  lensEmitter.fire();
}

function decorateAll() {
  for (const ed of vscode.window.visibleTextEditors) decorate(ed);
}

function decorate(editor) {
  const f = fileFor(editor.document);
  if (!f) {
    editor.setDecorations(addedDecoration, []);
    return;
  }
  const L = docLines(editor.document);
  const ranges = [];
  for (const b of f.blocks || []) {
    const start = lines.resolve(L, b.startLine, b.anchor);
    if (start < 1) continue;
    const shift = start - b.startLine;
    for (const n of b.addedLines || []) {
      const line = n + shift;
      if (line >= start && line <= start + (b.endLine - b.startLine) && line <= L.count) {
        ranges.push(new vscode.Range(line - 1, 0, line - 1, 0));
      }
    }
  }
  editor.setDecorations(addedDecoration, ranges);
}

function provideCodeLenses(doc) {
  const f = fileFor(doc);
  if (!f) return [];
  const L = docLines(doc);
  const lenses = [];
  for (const b of f.blocks || []) {
    const start = lines.resolve(L, b.startLine, b.anchor);
    if (start < 1) continue;
    const shift = start - b.startLine;
    const range = new vscode.Range(start - 1, 0, start - 1, 0);
    const bits = [];
    if ((b.questions || []).length) bits.push(`${b.questions.length} question${b.questions.length === 1 ? "" : "s"}`);
    if ((b.testsPassing || []).length) bits.push(`✓ ${b.testsPassing.length} test${b.testsPassing.length === 1 ? "" : "s"}`);
    if ((b.testsFailing || []).length) bits.push(`✗ ${b.testsFailing.length} failing`);
    if ((b.unknowns || []).length) bits.push(`? ${b.unknowns.length} unknown`);
    const pill = b.status === "new" ? "NEW" : b.status === "changed" ? "CHANGED" : "";
    lenses.push(
      new vscode.CodeLens(range, {
        title: `${pill ? pill + "  " : ""}${b.kind} ${b.name}${bits.length ? "   ·   " + bits.join("  ·  ") : ""}`,
        command: "witness.showBlock",
        arguments: [f.path, b.startLine],
      })
    );
    if (!showLabels) continue;
    for (const s of b.steps || []) {
      if (s.kind === "sig") continue;
      const line = lines.resolve(L, s.line + shift, s.anchor);
      if (line < 1 || line === start) continue;
      const mark = { guard: "⛉", loop: "↻", try: "⚠", branch: "◇", return: "↩", throw: "⤴" }[s.kind] || "•";
      lenses.push(
        new vscode.CodeLens(new vscode.Range(line - 1, 0, line - 1, 0), {
          title: `${mark} ${s.title}`,
          command: "",
        })
      );
    }
  }
  return lenses;
}

function showBlock(filePath, startLine) {
  const f = (review.files || []).find((x) => x.path === filePath);
  const b = f && (f.blocks || []).find((x) => x.startLine === startLine);
  if (!b) return;
  const items = [];
  for (const q of b.questions || []) items.push({ label: ["$(error)", "$(warning)", "$(info)", "$(circle-small)"][q.severity] + " " + q.text, line: q.line || b.startLine });
  for (const t of b.testsPassing || []) items.push({ label: "$(pass) " + t });
  for (const t of b.testsFailing || []) items.push({ label: "$(error) failing: " + t });
  for (const u of b.unknowns || []) items.push({ label: "$(question) " + u });
  for (const e of b.evidence || []) items.push({ label: `$(note) ${e.level}: ${e.statement}` });
  if (!items.length) items.push({ label: "Nothing for a reviewer to resolve in this block." });
  vscode.window
    .showQuickPick(items, { title: `${b.kind} ${b.name}`, placeHolder: "Before you approve" })
    .then((pick) => pick && pick.line && openAt(filePath, pick.line));
}

async function openAt(filePath, line, anchor) {
  const uri = vscode.Uri.file(path.join(root, filePath));
  const doc = await vscode.workspace.openTextDocument(uri);
  const found = lines.resolve(docLines(doc), line, anchor);
  const n = Math.max(1, Math.min(found > 0 ? found : line, doc.lineCount));
  const pos = new vscode.Position(n - 1, 0);
  await vscode.window.showTextDocument(doc, { selection: new vscode.Range(pos, pos) });
}

function findCli() {
  const cfg = vscode.workspace.getConfiguration("witness").get("cliPath", "");
  const candidates = [cfg, process.env.WITNESS_CLI].filter(Boolean);
  for (const dir of (process.env.PATH || "").split(path.delimiter)) candidates.push(path.join(dir, "witness-review"));
  return candidates.find((c) => {
    try {
      fs.accessSync(c, fs.constants.X_OK);
      return true;
    } catch {
      return false;
    }
  });
}

async function runReview() {
  if (!root) {
    vscode.window.showWarningMessage("Open a folder first.");
    return;
  }
  const cli = findCli();
  if (!cli) {
    vscode.window.showErrorMessage("Witness engine not found. Set “witness.cliPath” to tools/witness-review, or put witness-review on your PATH.");
    return;
  }
  await vscode.workspace.saveAll(false);
  const cfg = vscode.workspace.getConfiguration("witness");
  const args = ["--repo", root, "--out", path.join(root, ".witness", "review.json")];
  if (cfg.get("base")) args.push("--base", cfg.get("base"));
  if (cfg.get("checkRegistry")) args.push("--registry");
  await vscode.window.withProgress(
    { location: vscode.ProgressLocation.Notification, title: "Witness: reviewing this change…" },
    () =>
      new Promise((resolve) => {
        cp.execFile(cli, args, { cwd: root, timeout: 300000, maxBuffer: 10 * 1024 * 1024 }, (err, stdout, stderr) => {
          const log = (stderr || "") + (stdout || "");
          if (err) vscode.window.showErrorMessage("Witness failed: " + log.split("\n").slice(-6).join("\n"));
          else {
            load(false);
            vscode.window.showInformationMessage(log.split("\n")[0].replace(/ → .*/, ""));
          }
          resolve();
        });
      })
  );
}

function updateStatus() {
  if (!review) {
    status.hide();
    return;
  }
  const n = allItems().length;
  status.text = n ? `$(eye) Witness: ${n} to check` : "$(eye) Witness: nothing to check";
  status.tooltip = edited.size ? `${edited.size} reviewed file(s) edited since the review` : "Before you approve";
  status.show();
}

function allItems() {
  if (!review) return [];
  const out = [];
  for (const q of review.agentQuestions || []) out.push({ severity: q.severity, text: q.text, file: q.file, line: 1, where: "agent session" });
  for (const f of review.files || []) {
    for (const b of f.blocks || []) {
      for (const q of b.questions || []) {
        const line = q.line > 0 ? q.line : b.startLine;
        out.push({ severity: q.severity, text: q.text, file: f.path, line, anchor: q.line > 0 ? q.anchor : b.anchor, where: `${f.className}:${line} · ${b.kind} ${b.name}` });
      }
    }
    for (const x of f.findings || []) out.push({ severity: RANK[x.severity] ?? 3, text: x.text, file: f.path, line: Math.max(1, x.line), anchor: x.anchor, where: `${f.className}:${x.line}` });
  }
  return out.sort((a, b) => a.severity - b.severity);
}

class QuestionTree {
  constructor() {
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }
  refresh() {
    this.emitter.fire();
  }
  getTreeItem(it) {
    return it;
  }
  getChildren() {
    if (!review) {
      const t = new vscode.TreeItem("No review yet: run Witness: Review This Change");
      t.command = { command: "witness.review", title: "Review" };
      return [t];
    }
    const items = allItems().map((q) => {
      const t = new vscode.TreeItem(q.text);
      t.description = q.where;
      t.tooltip = q.text;
      t.iconPath = new vscode.ThemeIcon(["error", "warning", "info", "circle-small"][q.severity] || "circle-small");
      if (q.file) t.command = { command: "witness.open", title: "Open", arguments: [q.file, q.line, q.anchor] };
      return t;
    });
    if (edited.size) {
      const t = new vscode.TreeItem(`${edited.size} file${edited.size === 1 ? " was" : "s were"} edited since this review: run it again`);
      t.iconPath = new vscode.ThemeIcon("history");
      t.command = { command: "witness.review", title: "Review" };
      items.unshift(t);
    }
    return items.length ? items : [new vscode.TreeItem("Nothing for a reviewer to resolve")];
  }
}

function deactivate() {}

module.exports = { activate, deactivate };
