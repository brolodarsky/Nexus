/**
 * test_note_line_numbers.js — Node.js regression suite for `gui/src/lib/rehypeSourceLines.ts`.
 *
 * Verifies:
 * 1. Block elements (`h1`–`h6`, `p`, `li`, `blockquote`, `pre`, `table`) receive `data-source-line`
 *    adjusted by `lineOffset`.
 * 2. Shared start lines (`li` + first `p`, `blockquote` + first `p`) are deduplicated so only the
 *    outer block receives the line badge, while subsequent paragraphs on later lines still get annotated.
 * 3. `hr` and `tr` elements are skipped.
 * 4. Running `rehypeSourceLines` at the end of the real unified pipeline (`remark-parse` -> `remark-gfm` ->
 *    `remark-math` -> `remark-rehype` -> `rehype-katex` -> `rehype-highlight`) preserves `node.position`
 *    and produces exact 1-based file line numbers when combined with `splitNoteFrontmatter().bodyStartLine`.
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");
const { pathToFileURL } = require("url");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
const ts = require(path.join(guiDir, "node_modules", "typescript"));

function compileTsModule(filePath, virtualName, mocks = {}) {
  const source = fs.readFileSync(filePath, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
    },
  }).outputText;

  const origLoad = Module._load;
  Module._load = function (request) {
    if (Object.prototype.hasOwnProperty.call(mocks, request)) {
      return mocks[request];
    }
    return origLoad.apply(this, arguments);
  };

  try {
    const mod = new Module(virtualName);
    mod._compile(compiled, virtualName);
    return mod.exports;
  } finally {
    Module._load = origLoad;
  }
}

const { rehypeSourceLines } = compileTsModule(
  path.join(guiDir, "src", "lib", "rehypeSourceLines.ts"),
  "rehypeSourceLines.js"
);

const { splitNoteFrontmatter } = compileTsModule(
  path.join(guiDir, "src", "components", "NoteFrontmatter.tsx"),
  "NoteFrontmatter.js",
  {
    react: {
      __esModule: true,
      default: { Fragment: "Fragment", createElement: () => null },
      useState: (v) => [v, () => {}],
      useMemo: (fn) => fn(),
      useCallback: (fn) => fn,
    },
  }
);

function findAllElements(node, tagName, out = []) {
  if (!node || typeof node !== "object") return out;
  if (node.type === "element" && node.tagName === tagName) {
    out.push(node);
  }
  if (Array.isArray(node.children)) {
    for (const child of node.children) {
      findAllElements(child, tagName, out);
    }
  }
  return out;
}

// 1. Direct HAST tree test: offset, shared-line deduplication, and `hr`/`tr` skipping
{
  const fakeHast = {
    type: "root",
    children: [
      { type: "element", tagName: "h1", position: { start: { line: 1 } }, children: [] },
      { type: "element", tagName: "p", position: { start: { line: 3 } }, children: [] },
      {
        type: "element",
        tagName: "ul",
        position: { start: { line: 5 } },
        children: [
          {
            type: "element",
            tagName: "li",
            position: { start: { line: 5 } },
            children: [
              { type: "element", tagName: "p", position: { start: { line: 5 } }, children: [] },
              { type: "element", tagName: "p", position: { start: { line: 6 } }, children: [] },
            ],
          },
        ],
      },
      {
        type: "element",
        tagName: "blockquote",
        position: { start: { line: 8 } },
        children: [
          { type: "element", tagName: "p", position: { start: { line: 8 } }, children: [] },
          { type: "element", tagName: "p", position: { start: { line: 9 } }, children: [] },
        ],
      },
      { type: "element", tagName: "hr", position: { start: { line: 11 } }, children: [] },
      { type: "element", tagName: "pre", position: { start: { line: 13 } }, children: [] },
      {
        type: "element",
        tagName: "table",
        position: { start: { line: 17 } },
        children: [
          {
            type: "element",
            tagName: "tbody",
            children: [
              { type: "element", tagName: "tr", position: { start: { line: 19 } }, children: [] },
            ],
          },
        ],
      },
    ],
  };

  rehypeSourceLines({ lineOffset: 4 })(fakeHast);

  const [h1] = findAllElements(fakeHast, "h1");
  const ps = findAllElements(fakeHast, "p");
  const [li] = findAllElements(fakeHast, "li");
  const [bq] = findAllElements(fakeHast, "blockquote");
  const [hr] = findAllElements(fakeHast, "hr");
  const [pre] = findAllElements(fakeHast, "pre");
  const [table] = findAllElements(fakeHast, "table");
  const [tr] = findAllElements(fakeHast, "tr");

  assert.strictEqual(h1.properties["data-source-line"], "5");
  assert.strictEqual(ps[0].properties["data-source-line"], "7");
  assert.strictEqual(li.properties["data-source-line"], "9");
  // First `<p>` inside `<li>` shared line 5 (adjusted 9) with `<li>` -> deduplicated
  assert.strictEqual(ps[1].properties?.["data-source-line"], undefined);
  // Second `<p>` inside `<li>` on line 6 (adjusted 10) -> annotated
  assert.strictEqual(ps[2].properties["data-source-line"], "10");
  assert.strictEqual(bq.properties["data-source-line"], "12");
  // First `<p>` inside `<blockquote>` shared line 8 (adjusted 12) -> deduplicated
  assert.strictEqual(ps[3].properties?.["data-source-line"], undefined);
  // Second `<p>` inside `<blockquote>` on line 9 (adjusted 13) -> annotated
  assert.strictEqual(ps[4].properties["data-source-line"], "13");
  assert.strictEqual(hr.properties?.["data-source-line"], undefined);
  assert.strictEqual(pre.properties["data-source-line"], "17");
  assert.strictEqual(table.properties["data-source-line"], "21");
  assert.strictEqual(tr.properties?.["data-source-line"], undefined);
}

// 2. Full unified pipeline test verifying `node.position` survives `remark-gfm`, `remark-math`,
//    `remark-rehype`, `rehype-katex`, and `rehype-highlight`
async function runPipelineTest() {
  const guiModules = path.join(guiDir, "node_modules");
  const importPkg = (pkg) => import(pathToFileURL(path.join(guiModules, pkg, "index.js")).href);

  const { unified } = await importPkg("unified");
  const { default: remarkParse } = await importPkg("remark-parse");
  const { default: remarkGfm } = await importPkg("remark-gfm");
  const { default: remarkMath } = await importPkg("remark-math");
  const { default: remarkRehype } = await importPkg("remark-rehype");
  const { default: rehypeKatex } = await importPkg("rehype-katex");
  const { default: rehypeHighlight } = await importPkg("rehype-highlight");

  const fullNote = [
    "---", // line 1
    "title: Test Note", // line 2
    "tags: [gui]", // line 3
    "---", // line 4
    "# Heading One", // line 5
    "", // line 6
    "Paragraph with $x^2$ math.", // line 7
    "", // line 8
    "- [x] Task line", // line 9
    "", // line 10
    "---", // line 11
    "", // line 12
    "```python", // line 13
    "print('hi')", // line 14
    "```", // line 15
    "", // line 16
    "| Col A | Col B |", // line 17
    "| --- | --- |", // line 18
    "| 1 | 2 |", // line 19
  ].join("\n");

  const { markdownBody, bodyStartLine } = splitNoteFrontmatter(fullNote);
  assert.strictEqual(bodyStartLine, 5);

  const processor = unified()
    .use(remarkParse)
    .use(remarkGfm)
    .use(remarkMath)
    .use(remarkRehype)
    .use(rehypeKatex, { strict: false, throwOnError: false })
    .use(rehypeHighlight, { detect: false, plainText: ["text", "txt", "plain"] })
    .use(rehypeSourceLines, { lineOffset: bodyStartLine - 1 });

  const mdast = processor.parse(markdownBody);
  const hast = await processor.run(mdast);

  const [h1] = findAllElements(hast, "h1");
  const [p] = findAllElements(hast, "p");
  const [li] = findAllElements(hast, "li");
  const [hr] = findAllElements(hast, "hr");
  const [pre] = findAllElements(hast, "pre");
  const [table] = findAllElements(hast, "table");
  const trs = findAllElements(hast, "tr");

  assert.strictEqual(h1.properties["data-source-line"], "5");
  assert.strictEqual(p.properties["data-source-line"], "7");
  assert.strictEqual(li.properties["data-source-line"], "9");
  assert.strictEqual(hr.properties?.["data-source-line"], undefined);
  assert.strictEqual(pre.properties["data-source-line"], "13");
  assert.strictEqual(table.properties["data-source-line"], "17");
  for (const tr of trs) {
    assert.strictEqual(tr.properties?.["data-source-line"], undefined);
  }

  console.log("test_note_line_numbers.js: all assertions passed.");
}

runPipelineTest().catch((err) => {
  console.error(err);
  process.exit(1);
});
