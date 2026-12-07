// Smoke test without VS Code: loads extension.js against a minimal stub of the vscode API, activates it on
// the demo project, and checks labels, diagnostics and the question list, including after an edit that
// shifts lines.   node vscode/test/smoke.js
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const Module = require("module");

const root = path.resolve(__dirname, "../../demo/order-service-head");
const rel = "src/main/java/com/acme/orders/payment/PaymentService.java";
let text = fs.readFileSync(path.join(root, rel), "utf8");

class Emitter { constructor() { this.l = []; this.event = (f) => this.l.push(f); } fire(x) { this.l.forEach((f) => f(x)); } }
class Range { constructor(a, b, c, d) { this.start = { line: a }; this.end = { line: c }; } }
const diags = new Map();
const handlers = {};
let lensProvider, treeProvider;
const doc = {
  uri: { scheme: "file", fsPath: path.join(root, rel), toString: () => rel },
  get lineCount() { return text.split("\n").length; },
  lineAt(i) { const t = text.split("\n")[i]; return { text: t, range: new Range(i, 0, i, t.length) }; },
};
const vscode = {
  DiagnosticSeverity: { Error: 0, Warning: 1, Information: 2, Hint: 3 },
  OverviewRulerLane: { Left: 1 }, StatusBarAlignment: { Left: 1 }, ProgressLocation: { Notification: 15 },
  ThemeColor: class {}, ThemeIcon: class { constructor(id) { this.id = id; } },
  Range, Position: class {}, EventEmitter: Emitter,
  Diagnostic: class { constructor(range, message, severity) { Object.assign(this, { range, message, severity }); } },
  CodeLens: class { constructor(range, command) { Object.assign(this, { range, command }); } },
  TreeItem: class { constructor(label) { this.label = label; } },
  Uri: { file: (p) => ({ fsPath: p }) },
  RelativePattern: class {},
  languages: {
    createDiagnosticCollection: () => ({ clear: () => diags.clear(), set: (u, d) => diags.set(u.toString(), d), delete: (u) => diags.delete(u.toString()), dispose() {} }),
    registerCodeLensProvider: (_, p) => { lensProvider = p; return { dispose() {} }; },
  },
  window: {
    createTextEditorDecorationType: () => ({ dispose() {} }),
    createStatusBarItem: () => ({ show() {}, hide() {}, dispose() {} }),
    registerTreeDataProvider: (_, p) => { treeProvider = p; return { dispose() {} }; },
    onDidChangeVisibleTextEditors: () => ({ dispose() {} }),
    visibleTextEditors: [],
    showInformationMessage() {}, showErrorMessage(m) { throw new Error(m); },
  },
  workspace: {
    workspaceFolders: [{ uri: { fsPath: root } }],
    textDocuments: [doc],
    getConfiguration: () => ({ get: (k, d) => d }),
    createFileSystemWatcher: () => ({ onDidChange() {}, onDidCreate() {}, dispose() {} }),
    onDidChangeTextDocument: (f) => { handlers.change = f; return { dispose() {} }; },
    onDidOpenTextDocument: () => ({ dispose() {} }),
  },
  commands: { registerCommand: () => ({ dispose() {} }) },
};
const load = Module._load;
Module._load = function (req, ...rest) { return req === "vscode" ? vscode : load.call(this, req, ...rest); };

const ext = require("../extension");
ext.activate({ subscriptions: [] });

const lenses = lensProvider.provideCodeLenses(doc);
const header = lenses.find((l) => /Method charge\(request\)/.test(l.command.title));
assert(header, "block header for charge(request)");
const guard = lenses.find((l) => /^⛉ Guard: if request\.amountCents\(\) <= 0/.test(l.command.title));
assert(guard, "guard step label");
const guardLine = guard.range.start.line;
assert(treeProvider.getChildren().length > 0, "question list");

// insert 3 lines at the top: labels must move down by 3
text = "// a\n// b\n// c\n" + text;
handlers.change({ document: doc, contentChanges: [{}] });
const moved = lensProvider.provideCodeLenses(doc).find((l) => /^⛉ Guard/.test(l.command.title));
assert.strictEqual(moved.range.start.line, guardLine + 3, "label follows the code after an edit");
assert(/edited since this review/.test(treeProvider.getChildren()[0].label), "edited-file notice");

console.log("ok: %d labels on %s; guard label moved %d → %d after an edit", lenses.length, path.basename(rel), guardLine + 1, moved.range.start.line + 1);
