// Finds a review line in the current document by its text, near the line number the review stored.
// Shared logic with the IntelliJ plugin's Lines.java. `doc` is { count, text(n) } with 1-based lines.
"use strict";
const SEARCH = 400;

function resolve(doc, line, anchor) {
  if (!line || line < 1) return -1;
  if (!anchor) return line <= doc.count ? line : -1;
  const at = (n) => n >= 1 && n <= doc.count && doc.text(n).trim() === anchor;
  if (at(line)) return line;
  for (let d = 1; d <= SEARCH; d++) {
    if (at(line - d)) return line - d;
    if (at(line + d)) return line + d;
  }
  return -1;
}

module.exports = { resolve };
