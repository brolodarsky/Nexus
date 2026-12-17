/**
 * test_note_frontmatter.js — Node.js regression suite for `NoteFrontmatter.tsx` helpers.
 *
 * Verifies:
 * 1. `splitNoteFrontmatter` extracts YAML frontmatter when `description:` is present.
 * 2. Leading UTF-8 BOM (`\uFEFF`) is stripped cleanly before `---` fence detection.
 * 3. Legacy tool-wrapped strings (`--- File: ... ---` + `[Description: ...]` / `[Context: ...]`)
 *    have their wrapper stripped cleanly so frontmatter still parses.
 * 4. Plain notes without `--- File:` whose body starts with `[Description: ...]` are NOT stripped.
 * 5. Closing `---` at EOF with no trailing newline is handled properly.
 * 6. `parseYamlFrontmatter` parses both indented (`  - item`) and 0-indent (`- item`) YAML lists,
 *    inline flow arrays, and `description:`.
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
const ts = require(path.join(guiDir, "node_modules", "typescript"));

const fmSource = fs.readFileSync(path.join(guiDir, "src", "components", "NoteFrontmatter.tsx"), "utf8");
const compiled = ts.transpileModule(fmSource, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    jsx: ts.JsxEmit.React,
  },
}).outputText;

const origLoad = Module._load;
Module._load = function (request) {
  if (request === "react") {
    return {
      __esModule: true,
      default: { Fragment: "Fragment", createElement: () => null },
      useState: (v) => [v, () => {}],
      useMemo: (fn) => fn(),
      useCallback: (fn) => fn,
    };
  }
  return origLoad.apply(this, arguments);
};

const mod = new Module("NoteFrontmatter.js");
mod._compile(compiled, "NoteFrontmatter.js");
const { splitNoteFrontmatter, parseYamlFrontmatter } = mod.exports;

// 1. Raw note with `description:` in frontmatter splits cleanly
const rawWithDesc = [
  "---",
  "aliases:",
  "  - Job Hunt",
  "tags:",
  "  - career",
  "type: overview",
  "description: Macro strategic campaign hub.",
  "---",
  "**Back to:** [[Table of Contents]]",
].join("\n");

const res1 = splitNoteFrontmatter(rawWithDesc);
assert.strictEqual(res1.cleanContent, rawWithDesc);
assert(res1.frontmatterRaw && res1.frontmatterRaw.includes("description: Macro strategic campaign hub."));
assert.strictEqual(res1.markdownBody, "**Back to:** [[Table of Contents]]");
assert.strictEqual(res1.bodyStartLine, 9);

// 2. UTF-8 BOM before opening `---`
const bomNote = "\uFEFF---\ntitle: BOM Note\ntags: [one, two]\n---\n\n# Heading\n";
const res2 = splitNoteFrontmatter(bomNote);
assert(res2.cleanContent.startsWith("---\n"), "BOM must be stripped from cleanContent");
assert.strictEqual(res2.frontmatterRaw, "title: BOM Note\ntags: [one, two]");
assert.strictEqual(res2.markdownBody, "\n# Heading\n");
assert.strictEqual(res2.bodyStartLine, 5);

// 3. Legacy tool-wrapped note (`--- File: ... ---` + `[Description: ...]` / `[Context: ...]`)
const wrappedNote = [
  "--- File: 3. Operations/Campaign.md ---",
  "[Description: Macro strategic campaign hub.]",
  "[Context: Partial read]",
  "",
  "---",
  "aliases:",
  "  - A",
  "---",
  "Body text",
].join("\n");
const res3 = splitNoteFrontmatter(wrappedNote);
assert(res3.cleanContent.startsWith("---\n"), `Expected wrapper/banners stripped: ${res3.cleanContent}`);
assert.strictEqual(res3.frontmatterRaw, "aliases:\n  - A");
assert.strictEqual(res3.markdownBody, "Body text");
assert.strictEqual(res3.bodyStartLine, 5);

// 4. Plain note without `--- File:` whose body starts with `[Description: ...]` stays untouched
const literalDescBody = "[Description: Literal note text]\n\nParagraph 2";
const res4 = splitNoteFrontmatter(literalDescBody);
assert.strictEqual(res4.frontmatterRaw, null);
assert.strictEqual(res4.cleanContent, literalDescBody);
assert.strictEqual(res4.markdownBody, literalDescBody);
assert.strictEqual(res4.bodyStartLine, 1);

// 5. Closing `---` at EOF with no trailing newline
const eofClose = "---\ntype: stub\n---";
const res5 = splitNoteFrontmatter(eofClose);
assert.strictEqual(res5.frontmatterRaw, "type: stub");
assert.strictEqual(res5.markdownBody, "");
assert.strictEqual(res5.bodyStartLine, 3);

// 6. `parseYamlFrontmatter` supports both indented and 0-indent YAML lists + inline arrays + description
const parsedYaml = parseYamlFrontmatter(
  [
    "aliases:",
    "- Zero Indent A",
    "  - Indented B",
    "tags: [alpha, beta]",
    'description: "Quoted summary"',
    "type: overview",
  ].join("\n")
);
assert.deepStrictEqual(parsedYaml.aliases, ["Zero Indent A", "Indented B"]);
assert.deepStrictEqual(parsedYaml.tags, ["alpha", "beta"]);
assert.strictEqual(parsedYaml.description, "Quoted summary");
assert.strictEqual(parsedYaml.type, "overview");

console.log("test_note_frontmatter.js: all assertions passed.");
