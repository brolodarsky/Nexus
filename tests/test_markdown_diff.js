/**
 * test_markdown_diff.js — Node.js regression suite for `gui/src/lib/markdownDiff.ts`
 * and single-window unified diff invariants in `gui/src/app/hitl/page.tsx`.
 *
 * Verifies:
 * 1. `splitMarkdownIntoBlocks` keeps headings, fenced code blocks (with internal blank lines),
 *    GFM tables, blockquotes/callouts, display math, and top-level list items (with nested sub-bullets)
 *    as self-contained renderable Markdown units with accurate 1-indexed file line numbers.
 * 2. `computeMarkdownDocumentDiff` isolates single-bullet edits inside multi-item lists without
 *    marking unchanged sibling bullets dirty.
 * 3. `diffFrontmatter` detects added, removed, modified, and unchanged YAML frontmatter keys cleanly.
 * 4. `foldUnchangedDiffChunks` collapses distant unchanged blocks into expandable dividers while
 *    preserving local context above and below change hunks, and respects `expandAll` / `expandedChunkIds`.
 * 5. `computeWordDiff` produces exact inline `equal` / `delete` / `insert` token runs.
 * 6. `gui/src/app/hitl/page.tsx` enforces `renderSideBySide: false` unconditionally (zero `renderSideBySide: true`
 *    or `renderSideBySide: !isMobile` split-pane regressions).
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

const reactMock = {
  __esModule: true,
  default: { Fragment: "Fragment", createElement: () => null },
  useState: (v) => [typeof v === "function" ? v() : v, () => {}],
  useMemo: (fn) => fn(),
  useCallback: (fn) => fn,
  memo: (fn) => fn,
};

const noteFmExports = compileTsModule(
  path.join(guiDir, "src", "components", "NoteFrontmatter.tsx"),
  "NoteFrontmatter.js",
  { react: reactMock }
);

const diffExports = compileTsModule(
  path.join(guiDir, "src", "lib", "markdownDiff.ts"),
  "markdownDiff.js",
  { "@/components/NoteFrontmatter": noteFmExports }
);

const {
  splitMarkdownIntoBlocks,
  computeMarkdownDocumentDiff,
  foldUnchangedDiffChunks,
  computeWordDiff,
  splitGfmTableRow,
  parseGfmTable,
  diffGfmTables,
  foldUnchangedTableRows,
  hasFoldableDiffContext,
} = diffExports;

// 1. Block segmentation across diverse Obsidian/GFM constructs
{
  const body = [
    "# Section Title",
    "",
    "Intro paragraph with [[Wiki-Link]] and $x^2 + y^2 = z^2$.",
    "",
    "- [x] First task item",
    "  - Nested detail A",
    "  - Nested detail B",
    "- [ ] Second task item",
    "",
    "> [!NOTE] Callout Header",
    "> Callout body line",
    "",
    "| Metric | Value |",
    "| :--- | ---: |",
    "| Cache Hit | 94% |",
    "| Cost | $0.12 |",
    "",
    "```python",
    "def greet():",
    "",
    "    return 'hi'",
    "```",
    "",
    "$$",
    "\\nabla \\cdot \\mathbf{E} = \\frac{\\rho}{\\varepsilon_0}",
    "$$",
  ].join("\n");

  const blocks = splitMarkdownIntoBlocks(body, 6); // Simulate 5 lines of frontmatter above body
  assert.deepStrictEqual(
    blocks.map((b) => b.kind),
    ["heading", "paragraph", "list_item", "list_item", "blockquote", "table", "code", "math"]
  );
  assert.strictEqual(blocks[0].startLine, 6);
  // First list item includes its two nested sub-bullets, while second top-level bullet is separate
  assert(blocks[2].raw.includes("Nested detail B"));
  assert(!blocks[2].raw.includes("Second task item"));
  assert.strictEqual(blocks[3].raw, "- [ ] Second task item");
  // Code block keeps internal blank line intact inside a single fence unit
  assert(blocks[6].raw.startsWith("```python") && blocks[6].raw.endsWith("```"));
}

// 2. Surgical single-bullet modification + frontmatter diffing
{
  const original = [
    "---",
    "tags: [nexus, gui]",
    "type: overview",
    "updated: 2026-12-01",
    "---",
    "# Roadmap",
    "",
    "- [ ] Item Alpha",
    "- [ ] Item Beta (draft)",
    "- [ ] Item Gamma",
  ].join("\n");

  const proposed = [
    "---",
    "tags: [nexus, gui, hitl]",
    "type: overview",
    "updated: 2026-12-11",
    "status: active",
    "---",
    "# Roadmap",
    "",
    "- [ ] Item Alpha",
    "- [x] Item Beta (shipped in [[Project - Nexus GUI]])",
    "- [ ] Item Gamma",
  ].join("\n");

  const diff = computeMarkdownDocumentDiff(original, proposed);
  assert.strictEqual(diff.identical, false);
  assert.strictEqual(diff.frontmatterChanged, true);

  const fmByKey = Object.fromEntries(diff.frontmatterDiffs.map((f) => [f.key, f]));
  assert.strictEqual(fmByKey.tags.status, "modified");
  assert.strictEqual(fmByKey.type.status, "unchanged");
  assert.strictEqual(fmByKey.updated.status, "modified");
  assert.strictEqual(fmByKey.status.status, "added");

  // Body should have: unchanged (`# Roadmap`, `Item Alpha`), 1 change hunk (`Item Beta`), unchanged (`Item Gamma`)
  // Because `Item Beta` shares high token similarity (`Item Beta`), `pairChangeHunkItems` pairs it as 1 `modified` inline block!
  assert.strictEqual(diff.stats.changeHunks, 1);
  assert.strictEqual(diff.stats.modifiedBlocks, 1);
  assert.strictEqual(diff.stats.removedBlocks, 0);
  assert.strictEqual(diff.stats.addedBlocks, 0);
  assert.strictEqual(diff.stats.unchangedBlocks, 3);

  const changeChunk = diff.chunks.find((c) => c.type === "change");
  assert(changeChunk);
  assert.strictEqual(changeChunk.items.length, 1);
  assert.strictEqual(changeChunk.items[0].type, "modified");
  assert.strictEqual(changeChunk.items[0].before.raw, "- [ ] Item Beta (draft)");
  assert.strictEqual(
    changeChunk.items[0].after.raw,
    "- [x] Item Beta (shipped in [[Project - Nexus GUI]])"
  );
}

// 2b. Screenshot 1 regression: `-1 block -> +2 blocks` where bullet 1 gained 3 words and bullet 2 is brand new
{
  const beforeMd =
    "- Goal: Preserve strong semantic memory and deep episodic recall in `Events/` as granular, high-fidelity receipts capturing important actions, deliverables, events, insights, object state changes, and more. Exclude low-signal/mundane events from archival (e.g. routine meals, commuting time).";
  const afterMd = [
    "- Goal: Preserve strong semantic memory and deep episodic recall in `Events/` as granular, high-fidelity receipts capturing important actions, deliverables, events, insights, object state changes, and more. Exclude low-signal/mundane events from archival (e.g. routine meals, commuting time, routine physical trivia).",
    "- **Execution Signal Over Binary Checkmarks:** For substantive work blocks (coding reps, interviews, outreach, workouts, builds), record *how* it went—independence vs. scaffolding/hints, specific friction hit, and resulting next-day adjustments—rather than flattening outcomes to \"completed.\"",
  ].join("\n");

  const docDiff = computeMarkdownDocumentDiff(beforeMd, afterMd);
  assert.strictEqual(docDiff.chunks.length, 1);
  const hunk = docDiff.chunks[0];
  assert.strictEqual(hunk.type, "change");
  assert.strictEqual(hunk.items.length, 2, "Expected 1 merged inline modified bullet + 1 standalone added bullet");
  assert.strictEqual(hunk.items[0].type, "modified");
  assert.strictEqual(hunk.items[1].type, "added");
  assert(hunk.items[1].block.raw.includes("Execution Signal Over Binary Checkmarks"));
}

// 2c. Screenshot 2 regression: Multi-rule `instructions:` YAML array isolates single changed/added rule without repeating 6 untouched rules
{
  const origFmNote = [
    "---",
    "instructions:",
    "  - Synthesize contents from [[Goals]], [[Tasks]], [[Daily Schedule]], Google Calendar, email and any other sources you deem relevant.",
    '  - "Rollover & Archival: when rolling `# Today` forward archive prior day outcomes."',
    '  - "Actionable Items Only: Keep `# Today` strictly to controllable actions you can execute today."',
    "  - Avoid tracking routine meals/commutes/benign tasks.",
    "  - Checked off = completed. Unchecked = unsure if completed, verify first.",
    "  - Always ask if there's anything missing that needs recording.",
    "  - Avoid specific time block breakdowns.",
    "---",
    "# Today",
  ].join("\n");

  const propFmNote = [
    "---",
    "instructions:",
    "  - Synthesize contents from [[Goals]], [[Tasks]], [[Daily Schedule]], Google Calendar, email and any other sources you deem relevant.",
    '  - "Rollover & Archival: when rolling `# Today` forward archive prior day outcomes."',
    '  - "Actionable Items Only: Keep `# Today` strictly to controllable actions you can execute today."',
    "  - Avoid tracking routine meals/commutes/benign tasks or physical trivia.",
    "  - Checked off = completed. Unchecked = unsure if completed, verify first.",
    "  - Always ask if there's anything missing that needs recording.",
    "  - Avoid specific time block breakdowns.",
    "  - Record execution signal over binary checkmarks on substantive work blocks.",
    "---",
    "# Today",
  ].join("\n");

  const fmDocDiff = computeMarkdownDocumentDiff(origFmNote, propFmNote);
  assert.strictEqual(fmDocDiff.frontmatterChanged, true);
  const instField = fmDocDiff.frontmatterDiffs.find((f) => f.key === "instructions");
  assert(instField && instField.listDiffs, "Expected item-level listDiffs on instructions array");
  const unchangedRules = instField.listDiffs.filter((i) => i.status === "unchanged");
  const modifiedRules = instField.listDiffs.filter((i) => i.status === "modified");
  const addedRules = instField.listDiffs.filter((i) => i.status === "added");
  assert.strictEqual(unchangedRules.length, 6, "All 6 untouched rules should be marked unchanged & hidden by default");
  assert.strictEqual(modifiedRules.length, 1, "Tweaked rule should pair as 1 inline-modified item");
  assert.strictEqual(addedRules.length, 1, "New rule should appear as 1 added item");
}

// 2d. `applyInlineDiffToAfterHast` splices `<del>` / `<ins>` directly into HAST leaves while keeping `<code>` pills intact
{
  const { applyInlineDiffToAfterHast } = compileTsModule(
    path.join(guiDir, "src", "lib", "rehypeInlineDiff.ts"),
    "rehypeInlineDiff.js",
    {
      unified: {
        unified: () => ({
          use() {
            return this;
          },
          parse: () => ({}),
          runSync: () => ({ type: "root", children: [] }),
        }),
      },
      "remark-parse": {},
      "remark-gfm": {},
      "remark-math": {},
      "remark-rehype": {},
      "rehype-katex": {},
      "@/components/MarkdownMessage": { preprocessObsidianMarkdown: (s) => s },
      "@/lib/markdownDiff": diffExports,
    }
  );

  // Construct HAST matching: `<p>Preserve recall in <code>Events/</code> (e.g. meals, commuting, physical trivia).</p>`
  const afterTree = {
    type: "root",
    children: [
      {
        type: "element",
        tagName: "p",
        children: [
          { type: "text", value: "Preserve recall in " },
          {
            type: "element",
            tagName: "code",
            children: [{ type: "text", value: "Events/" }],
          },
          {
            type: "text",
            value: " (e.g. meals, commuting, physical trivia).",
          },
        ],
      },
    ],
  };

  const beforeTokens = diffExports.tokenizeWordsAndWhitespace(
    "Preserve recall in Events/ (e.g. meals, commuting)."
  );
  applyInlineDiffToAfterHast(afterTree, beforeTokens);

  const pChildren = afterTree.children[0].children;
  // `<code>Events/</code>` element stays completely intact!
  const codeNode = pChildren.find((n) => n.type === "element" && n.tagName === "code");
  assert(codeNode, "Inline <code> pill must remain intact");
  assert.strictEqual(codeNode.children[0].value, "Events/");

  // `<ins class="diff-inline-ins">, physical trivia</ins>` is spliced cleanly into the trailing text run
  const insNode = pChildren.find((n) => n.type === "element" && n.tagName === "ins");
  assert(insNode, "Inserted words must be wrapped in <ins>");
  assert.strictEqual(insNode.children[0].value, ", physical trivia");
}

// 3. Context folding collapses long unchanged stretches while keeping local context around edits
{
  const makeParagraphs = (prefix, count) =>
    Array.from({ length: count }, (_, idx) => `${prefix} paragraph ${idx + 1}.`).join("\n\n");

  const origLong = `${makeParagraphs("Intro", 8)}\n\nTarget line before.\n\n${makeParagraphs("Outro", 8)}`;
  const propLong = `${makeParagraphs("Intro", 8)}\n\nTarget line after.\n\n${makeParagraphs("Outro", 8)}`;

  const docDiff = computeMarkdownDocumentDiff(origLong, propLong);
  const folded = foldUnchangedDiffChunks(docDiff.chunks, {
    contextBlocks: 2,
    minFoldBlocks: 3,
    expandAll: false,
  });

  const collapsedSegs = folded.filter((s) => s.type === "collapsed");
  assert.strictEqual(collapsedSegs.length, 2, "Expected leading and trailing unchanged runs to fold");
  assert.strictEqual(collapsedSegs[0].hiddenCount, 6); // 8 leading blocks - 2 trailing context blocks = 6 hidden
  assert.strictEqual(collapsedSegs[1].hiddenCount, 6); // 8 trailing blocks - 2 leading context blocks = 6 hidden

  // Expanding a single collapsed chunk reveals all of its blocks while keeping the other folded
  const partiallyExpanded = foldUnchangedDiffChunks(docDiff.chunks, {
    contextBlocks: 2,
    minFoldBlocks: 3,
    expandAll: false,
    expandedChunkIds: new Set([collapsedSegs[0].chunkId]),
  });
  assert.strictEqual(
    partiallyExpanded.filter((s) => s.type === "collapsed").length,
    1
  );

  // `expandAll: true` yields zero collapsed segments
  const fullyExpanded = foldUnchangedDiffChunks(docDiff.chunks, { expandAll: true });
  assert.strictEqual(fullyExpanded.filter((s) => s.type === "collapsed").length, 0);
}

// 4. Inline word diff preserves exact deleted and inserted tokens
{
  const wordTokens = computeWordDiff(
    "Deploy `gemini-3.8-flash` on Monday.",
    "Deploy `gemini-4-hydrogen` on Friday."
  );
  const deleted = wordTokens.filter((t) => t.type === "delete").map((t) => t.value).join("|");
  const inserted = wordTokens.filter((t) => t.type === "insert").map((t) => t.value).join("|");
  assert(deleted.includes("gemini-3") && deleted.includes("Monday"));
  assert(inserted.includes("gemini-4-hydrogen") && inserted.includes("Friday"));
}

// 5. Single-window invariant check on `gui/src/app/hitl/page.tsx`
{
  const hitlPageSource = fs.readFileSync(
    path.join(guiDir, "src", "app", "hitl", "page.tsx"),
    "utf8"
  );
  assert(
    !hitlPageSource.includes("renderSideBySide: true"),
    "hitl/page.tsx must never enable side-by-side split diffing"
  );
  assert(
    !hitlPageSource.includes("renderSideBySide: !isMobile"),
    "hitl/page.tsx must never switch back to side-by-side split diffing on desktop"
  );
  assert(
    hitlPageSource.includes("renderSideBySide: false"),
    "hitl/page.tsx must explicitly lock Monaco DiffEditor to renderSideBySide: false"
  );
  assert(
    hitlPageSource.includes("diffEditorOverview.insertedForeground"),
    "hitl/page.tsx must define vibrant overview ruler colors for Monaco DiffEditor"
  );
  assert(
    !hitlPageSource.includes("background-light") && !hitlPageSource.includes("background-dark"),
    "hitl/page.tsx must not use undefined background-light/background-dark Tailwind color tokens"
  );
  assert(
    hitlPageSource.includes("md:h-screen") && !hitlPageSource.includes("md:h-[calc(100vh-4rem)]"),
    "hitl/page.tsx must fill full desktop viewport height (md:h-screen) without a 4rem dead bottom gap"
  );
  assert(
    hitlPageSource.includes("hideToolbar={true}") && hitlPageSource.includes("defaultContextBlocks={1}"),
    "hitl/page.tsx must pass hideToolbar={true} and defaultContextBlocks={1} for unified compact diff layout"
  );
  assert(
    hitlPageSource.includes("/vault?note=") &&
      hitlPageSource.includes("/chat?conv=") &&
      hitlPageSource.includes("/audit?run="),
    "hitl/page.tsx must wire deep-link provenance navigation to /vault, /chat, and /audit"
  );
  assert(
    hitlPageSource.includes("handleBatchApprove") &&
      hitlPageSource.includes('normalizeActionType(t.action_type) !== "delete"'),
    "hitl/page.tsx must support safe batch approval that excludes destructive delete transactions"
  );

  const sidebarSource = fs.readFileSync(
    path.join(guiDir, "src", "components", "Sidebar.tsx"),
    "utf8"
  );
  assert(
    sidebarSource.includes("HITL_QUEUE_UPDATED_EVENT") && sidebarSource.includes("pendingHitlCount"),
    "Sidebar.tsx must subscribe to live HITL pending count updates"
  );

  // Verify drag-resizable side columns + localStorage cache persistence across all multi-column GUI views
  const expectedResizablePanels = [
    { rel: ["src", "components", "Sidebar.tsx"], key: "nexus_sidebar_width" },
    { rel: ["src", "app", "hitl", "page.tsx"], key: "nexus_hitl_queue_width" },
    { rel: ["src", "components", "chat", "ChatSidebar.tsx"], key: "CHAT_SIDEBAR_WIDTH_KEY" },
    { rel: ["src", "app", "vault", "page.tsx"], key: "nexus_vault_sidebar_width" },
    { rel: ["src", "app", "audit", "page.tsx"], key: "nexus_audit_sidebar_width" },
    { rel: ["src", "app", "tools", "page.tsx"], key: "nexus_tools_sidebar_width" },
    { rel: ["src", "components", "home", "PinnedNotesReader.tsx"], key: "nexus_home_reader_width" },
  ];
  for (const panel of expectedResizablePanels) {
    const src = fs.readFileSync(path.join(guiDir, ...panel.rel), "utf8");
    assert(
      src.includes("useResizableColumn") &&
        src.includes("ColumnResizeHandle") &&
        src.includes(panel.key),
      `${panel.rel.join("/")} must wire useResizableColumn + ColumnResizeHandle with ${panel.key}`
    );
  }
}

// 6. Scrollbar Diff Overview Ruler marker classification & percentage geometry coalescing
{
  const { classifyInlineDiffMarkerKind, buildOverviewRulerMarkers } = diffExports;

  // Pure word append inside modified bullet -> emerald ("added")
  assert.strictEqual(
    classifyInlineDiffMarkerKind(
      "- Exclude mundane events (e.g. meals, commuting).",
      "- Exclude mundane events (e.g. meals, commuting, physical trivia)."
    ),
    "added"
  );
  // Pure word deletion inside modified bullet -> rose ("removed")
  assert.strictEqual(
    classifyInlineDiffMarkerKind(
      "- Exclude mundane events (e.g. meals, commuting, physical trivia).",
      "- Exclude mundane events (e.g. meals, commuting)."
    ),
    "removed"
  );
  // Word replacement -> dual-lane rose+emerald ("modified")
  assert.strictEqual(
    classifyInlineDiffMarkerKind("Deploy on Monday.", "Deploy on Friday."),
    "modified"
  );
  // Pure task checkbox check-off (`[ ]` -> `[x]`) -> emerald ("added")
  assert.strictEqual(
    classifyInlineDiffMarkerKind("- [ ] Ship diff viewer", "- [x] Ship diff viewer"),
    "added"
  );

  // Geometry coalescing, min-height enforcement, and bottom-edge clamping on a 4000px document / 400px track
  const markers = buildOverviewRulerMarkers(
    [
      { topPx: 200, heightPx: 2, kind: "added" },    // Tiny 2px height -> promoted to minMarkerPx (4px = 1% of 400px track)
      { topPx: 220, heightPx: 20, kind: "added" },   // Touches previous added tick -> coalesced into 1 emerald band
      { topPx: 1600, heightPx: 40, kind: "removed" },
      { topPx: 1610, heightPx: 40, kind: "added" },  // Overlaps removed tick -> upgraded to dual-lane "modified"
      { topPx: 3995, heightPx: 24, kind: "added" },  // Near EOF -> clamped so topPct + heightPct <= 100%
    ],
    4000,
    400,
    4
  );

  assert.strictEqual(markers.length, 3, "Expected contiguous & overlapping boxes to coalesce into 3 markers");
  assert.strictEqual(markers[0].kind, "added");
  assert(markers[0].heightPct >= 1.0);
  assert.strictEqual(markers[1].kind, "modified");
  assert.strictEqual(markers[2].kind, "added");
  assert(
    markers[2].topPct + markers[2].heightPct <= 100.0001,
    "Bottom-edge marker must never overflow 100% of ruler track"
  );
}

// 7. Row-aware & cell-scoped GFM table diffing (`splitGfmTableRow`, `parseGfmTable`, `diffGfmTables`, `foldUnchangedTableRows`)
{
  // 7a. `splitGfmTableRow` respects escaped pipes `\|`, inline backtick pipes, and `[[Wiki-Links|Alias]]`
  const complexRow =
    "| 2026-12-10 | `foo | bar` | [[2026-12-10 - Citi - Forward Deployed AI Engineer, Credit (Officer)\\|Job Desc]] | [[Note|Alias]] |";
  const parsedCells = splitGfmTableRow(complexRow);
  assert.deepStrictEqual(parsedCells, [
    "2026-12-10",
    "`foo | bar`",
    "[[2026-12-10 - Citi - Forward Deployed AI Engineer, Credit (Officer)|Job Desc]]",
    "[[Note|Alias]]",
  ]);

  const parsedTbl = parseGfmTable(
    [
      "| Left | Center | Right | Default |",
      "| :--- | :---: | ---: | --- |",
      "| A | B | C | D |",
    ].join("\n"),
    47
  );
  assert(parsedTbl);
  assert.strictEqual(parsedTbl.headerLine, 47);
  assert.deepStrictEqual(parsedTbl.alignments, ["left", "center", "right", null]);
  assert.strictEqual(parsedTbl.rows[0].lineNumber, 49);

  // 7b. Ticket #2223 regression: deleting Citi row between Fitch Group and Quest Diagnostics (identical Date + Applied cols)
  const beforeColdApps = [
    "| Date | Action Type | Target & Role | Notes / Context | Links |",
    "| :--- | :--- | :--- | :--- | :--- |",
    "| 2026-12-10 | Applied | **Fitch Group** — Software Engineer, Full Stack-AI (`Req 51013`) | NYC (Manhattan Hybrid); $110k–$130k | [[2026-12-10 - Fitch Group\\|Job Desc]] |",
    "| 2026-12-10 | Applied | **Citi** — Forward Deployed AI Engineer, Credit, Officer (`261013844`) | NYC (Hybrid); $95.8k–$133.6k | [[2026-12-10 - Citi - Forward Deployed AI Engineer, Credit (Officer)\\|Job Desc]] |",
    "| 2026-12-10 | Applied | **Quest Diagnostics** — LIMS/LIS Software Engineer (`76137`) | Secaucus, NJ (Hybrid); $107k–$137k | [[2026-12-10 - Quest Diagnostics\\|Job Desc]] |",
  ].join("\n");

  const afterColdApps = [
    "| Date | Action Type | Target & Role | Notes / Context | Links |",
    "| :--- | :--- | :--- | :--- | :--- |",
    "| 2026-12-10 | Applied | **Fitch Group** — Software Engineer, Full Stack-AI (`Req 51013`) | NYC (Manhattan Hybrid); $110k–$130k | [[2026-12-10 - Fitch Group\\|Job Desc]] |",
    "| 2026-12-10 | Applied | **Quest Diagnostics** — LIMS/LIS Software Engineer (`76137`) | Secaucus, NJ (Hybrid); $107k–$137k | [[2026-12-10 - Quest Diagnostics\\|Job Desc]] |",
  ].join("\n");

  const citiDiff = diffGfmTables(beforeColdApps, afterColdApps, 47, 47);
  assert(citiDiff);
  assert.deepStrictEqual(citiDiff.stats, {
    addedRows: 0,
    removedRows: 1,
    modifiedRows: 0,
    unchangedRows: 2,
  });
  assert.strictEqual(citiDiff.rows[0].status, "unchanged");
  assert.strictEqual(citiDiff.rows[1].status, "removed");
  assert.strictEqual(citiDiff.rows[1].row.lineNumber, 50);
  assert(citiDiff.rows[1].row.cells[2].includes("**Citi**"));
  assert.strictEqual(citiDiff.rows[2].status, "unchanged");
  assert(citiDiff.rows[2].row.cells[2].includes("**Quest Diagnostics**"));

  // 7c. Ticket #2223 Justin Rebollo regression: editing 2 of 6 cells pairs as 1 `modified` row with 4 unchanged cells
  const beforeAlumni = [
    "| Date | Name | Grad / YOE | Company & Role | Channels (LI / Email) | Status / Notes |",
    "| :--- | :--- | :--- | :--- | :--- | :--- |",
    "| 2026-12-10 | **Gabriella Lennon** | Fordham BS CS | **Persona** — Solutions Engineer | LI (blank) + Email | Batch 1 informational ask; check Dec 24 |",
    "| 2026-12-10 | **Justin Rebollo** | Fordham BS CS '18 | Autonomous Agents / FDE (AgentFLT, OpenKB MCP) | LI (blank) + Email (`jrebollo1@fordham.edu`) | Batch 1 informational ask; FF `mid=290242`; check Dec 24 |",
    "| 2026-12-10 | **Christopher Hayduk** | Fordham BS Math/CS '18 | **OpenAI** — Forward Deployed Engineer | Email + LI | Batch 1 informational ask; check Dec 24 |",
  ].join("\n");

  const afterAlumni = [
    "| Date | Name | Grad / YOE | Company & Role | Channels (LI / Email) | Status / Notes |",
    "| :--- | :--- | :--- | :--- | :--- | :--- |",
    "| 2026-12-10 | **Gabriella Lennon** | Fordham BS CS | **Persona** — Solutions Engineer | LI (blank) + Email | Batch 1 informational ask; check Dec 24 |",
    "| 2026-12-10 | **Justin Rebollo** | Fordham BS CS '18 | Autonomous Agents / FDE (AgentFLT, OpenKB MCP) | LI (accepted Dec 13) + Email (`jrebollo1@fordham.edu`) | Batch 1 informational ask; FF `mid=290242`; LI invite accepted Dec 13 (free DM ready); check Dec 24 |",
    "| 2026-12-10 | **Christopher Hayduk** | Fordham BS Math/CS '18 | **OpenAI** — Forward Deployed Engineer | Email + LI | Batch 1 informational ask; check Dec 24 |",
  ].join("\n");

  const alumniDiff = diffGfmTables(beforeAlumni, afterAlumni, 26, 26);
  assert(alumniDiff);
  assert.deepStrictEqual(alumniDiff.stats, {
    addedRows: 0,
    removedRows: 0,
    modifiedRows: 1,
    unchangedRows: 2,
  });
  const justinRow = alumniDiff.rows[1];
  assert.strictEqual(justinRow.status, "modified");
  assert.deepStrictEqual(
    justinRow.cells.map((c) => c.status),
    ["unchanged", "unchanged", "unchanged", "unchanged", "modified", "modified"]
  );

  // 7d. Same-date unrelated company replacement stays `removed` + `added`, while 2-col key/value edit pairs as `modified`
  const beforeReplace = [
    "| Date | Action Type | Target & Role | Notes / Context | Links |",
    "| :--- | :--- | :--- | :--- | :--- |",
    "| 2026-12-10 | Applied | **Citi** — Forward Deployed AI Engineer, Credit | NYC (Hybrid); $96k–$134k | [[Citi\\|Job Desc]] |",
  ].join("\n");
  const afterReplace = [
    "| Date | Action Type | Target & Role | Notes / Context | Links |",
    "| :--- | :--- | :--- | :--- | :--- |",
    "| 2026-12-10 | Applied | **Stripe** — Platform Infrastructure Backend | SF Remote; $170k–$210k | [[Stripe\\|Job Desc]] |",
  ].join("\n");
  const replaceDiff = diffGfmTables(beforeReplace, afterReplace);
  assert(replaceDiff);
  assert.strictEqual(replaceDiff.stats.modifiedRows, 0, "Unrelated same-date companies must not fuse");
  assert.strictEqual(replaceDiff.stats.removedRows, 1);
  assert.strictEqual(replaceDiff.stats.addedRows, 1);

  const twoColDiff = diffGfmTables(
    "| Metric | Value |\n| :--- | ---: |\n| Cost | $0.12 |",
    "| Metric | Value |\n| :--- | ---: |\n| Cost | $0.15 |"
  );
  assert(twoColDiff);
  assert.strictEqual(twoColDiff.stats.modifiedRows, 1);
  assert.strictEqual(twoColDiff.rows[0].status, "modified");
  assert.strictEqual(twoColDiff.rows[0].cells[0].status, "unchanged");
  assert.strictEqual(twoColDiff.rows[0].cells[1].status, "modified");

  // 7e. Large-table row folding & `hasFoldableDiffContext`
  const makeBigTable = (skipRowIdx) => {
    const header = ["| ID | Company | Status |", "| :--- | :--- | :--- |"];
    for (let i = 1; i <= 22; i++) {
      if (i === skipRowIdx) continue;
      header.push(`| ${i} | Company ${i} | Active |`);
    }
    return header.join("\n");
  };
  const bigBefore = makeBigTable(-1);
  const bigAfter = makeBigTable(11);
  const bigDocDiff = computeMarkdownDocumentDiff(bigBefore, bigAfter);
  assert.strictEqual(
    hasFoldableDiffContext(bigDocDiff.chunks, {
      contextBlocks: 1,
      minFoldBlocks: 2,
      tableContextRows: 2,
      tableMinFoldRows: 3,
    }),
    true
  );

  const bigTableDiff = diffGfmTables(bigBefore, bigAfter, 1, 1);
  assert(bigTableDiff);
  const foldedRows = foldUnchangedTableRows(bigTableDiff.rows, {
    contextRows: 2,
    minFoldRows: 3,
    expandAll: false,
  });
  const collapsedSegments = foldedRows.filter((s) => s.type === "collapsed_rows");
  assert.strictEqual(collapsedSegments.length, 2, "Expected leading and trailing runs in 22-row table to fold");
  assert.strictEqual(collapsedSegments[0].hiddenCount, 8); // rows 1..10 unchanged: keep 2 before deletion -> 8 hidden
  assert.strictEqual(collapsedSegments[1].hiddenCount, 9); // rows 12..22 unchanged: keep 2 after deletion -> 9 hidden

  const expandedAllRows = foldUnchangedTableRows(bigTableDiff.rows, { expandAll: true });
  assert.strictEqual(expandedAllRows.filter((s) => s.type === "collapsed_rows").length, 0);

  const singleExpandedRows = foldUnchangedTableRows(bigTableDiff.rows, {
    contextRows: 2,
    minFoldRows: 3,
    expandAll: false,
    expandedSegmentIndices: new Set([collapsedSegments[0].segmentIndex]),
  });
  assert.strictEqual(singleExpandedRows.filter((s) => s.type === "collapsed_rows").length, 1);

  // 7f. Header edits & column count changes
  const hdrColDiff = diffGfmTables(
    "| Name | Role |\n| :--- | :--- |\n| Alice | SWE |",
    "| Full Name | Role | Location |\n| :--- | :--- | :--- |\n| Alice | SWE | NYC |"
  );
  assert(hdrColDiff);
  assert.strictEqual(hdrColDiff.headerChanged, true);
  assert.strictEqual(hdrColDiff.columnCount, 3);
  assert.strictEqual(hdrColDiff.headerCells[0].status, "modified");
  assert.strictEqual(hdrColDiff.headerCells[2].status, "added");
  assert.strictEqual(hdrColDiff.rows[0].status, "modified");
  assert.strictEqual(hdrColDiff.rows[0].cells[2].status, "added");

  // 7g. Component wiring invariants (`RenderedMarkdownDiff.tsx` & `MarkdownMessage.tsx`)
  const renderedDiffSrc = fs.readFileSync(
    path.join(guiDir, "src", "components", "RenderedMarkdownDiff.tsx"),
    "utf8"
  );
  assert(
    renderedDiffSrc.includes("InlineModifiedTableBlock") && renderedDiffSrc.includes("diffGfmTables"),
    "RenderedMarkdownDiff.tsx must wire InlineModifiedTableBlock and diffGfmTables for table diffs"
  );
  const markdownMsgSrc = fs.readFileSync(
    path.join(guiDir, "src", "components", "MarkdownMessage.tsx"),
    "utf8"
  );
  assert(
    markdownMsgSrc.includes('.replace(/\\\\$/, "")'),
    "MarkdownMessage.tsx must strip trailing backslash from table-escaped [[Target\\|Alias]] wiki-links"
  );
}

// 8. `rehypeInlineDiff` parity with `remarkHtmlBreaks` (table-cell `<br>` editing & synthetic "\n" skipping)
(async () => {
  const inlineDiffSrc = fs.readFileSync(
    path.join(guiDir, "src", "lib", "rehypeInlineDiff.ts"),
    "utf8"
  );
  assert(
    inlineDiffSrc.includes("remarkHtmlBreaks") && inlineDiffSrc.includes(".use(remarkHtmlBreaks)"),
    "rehypeInlineDiff.ts must wire remarkHtmlBreaks into beforeHastProcessor"
  );

  const { unified } = await import(pathToFileURL(path.join(guiDir, "node_modules", "unified", "index.js")).href);
  const { default: remarkParse } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-parse", "index.js")).href);
  const { default: remarkGfm } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-gfm", "index.js")).href);
  const { default: remarkMath } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-math", "index.js")).href);
  const { default: remarkRehype } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-rehype", "index.js")).href);
  const { default: rehypeKatex } = await import(pathToFileURL(path.join(guiDir, "node_modules", "rehype-katex", "index.js")).href);

  const mdExports = compileTsModule(
    path.join(guiDir, "src", "components", "MarkdownMessage.tsx"),
    "MarkdownMessage.js",
    {
      react: {
        ...reactMock,
        default: {
          ...reactMock.default,
          Children: { toArray: (c) => (Array.isArray(c) ? c : c ? [c] : []) },
          isValidElement: () => false,
        },
        useEffect: () => {},
        useRef: (init) => ({ current: init }),
        createContext: () => ({}),
        useContext: () => undefined,
      },
      "next/link": { __esModule: true, default: () => null },
      "react-markdown": { __esModule: true, default: () => null },
      "remark-gfm": { __esModule: true, default: remarkGfm },
      "remark-math": { __esModule: true, default: remarkMath },
      "rehype-katex": { __esModule: true, default: rehypeKatex },
      "rehype-highlight": { __esModule: true, default: () => () => {} },
      unified: { unified },
      "@/lib/clipboard": { copyTextToClipboard: async () => true },
      "@/lib/rehypeSourceLines": { rehypeSourceLines: () => () => {} },
    }
  );

  const { rehypeInlineDiff } = compileTsModule(
    path.join(guiDir, "src", "lib", "rehypeInlineDiff.ts"),
    "rehypeInlineDiff.js",
    {
      unified: { unified },
      "remark-parse": { __esModule: true, default: remarkParse },
      "remark-gfm": { __esModule: true, default: remarkGfm },
      "remark-math": { __esModule: true, default: remarkMath },
      "remark-rehype": { __esModule: true, default: remarkRehype },
      "rehype-katex": { __esModule: true, default: rehypeKatex },
      "@/components/MarkdownMessage": mdExports,
      "@/lib/markdownDiff": diffExports,
    }
  );

  const collectTagNodes = (node, tagName, out = []) => {
    if (!node || typeof node !== "object") return out;
    if (node.type === "element" && node.tagName === tagName) {
      out.push(node);
    }
    if (Array.isArray(node.children)) {
      for (const child of node.children) {
        collectTagNodes(child, tagName, out);
      }
    }
    return out;
  };
  const nodeText = (node) =>
    node.type === "text"
      ? node.value || ""
      : Array.isArray(node.children)
      ? node.children.map(nodeText).join("")
      : "";

  const runInlineDiff = (beforeRaw, afterRaw) => {
    const proc = unified()
      .use(remarkParse)
      .use(remarkGfm)
      .use(remarkMath)
      .use(mdExports.remarkHtmlBreaks)
      .use(remarkRehype, { allowDangerousHtml: true })
      .use(rehypeKatex, { strict: false, throwOnError: false })
      .use(rehypeInlineDiff, { beforeRaw });
    const pre = mdExports.preprocessObsidianMarkdown(afterRaw);
    return proc.runSync(proc.parse(pre));
  };

  // 8a. Editing word before `<br>` preserves `<br>` and highlights only `Old` / `New`
  const editTree = runInlineDiff(
    "• **A:** Old.<br>• **B:** Keep.",
    "• **A:** New.<br>• **B:** Keep."
  );
  assert.strictEqual(collectTagNodes(editTree, "br").length, 1, "Expected 1 <br> after inline edit");
  assert.deepStrictEqual(
    collectTagNodes(editTree, "del").map(nodeText),
    ["Old"],
    "Expected only 'Old' inside <del>"
  );
  assert.deepStrictEqual(
    collectTagNodes(editTree, "ins").map(nodeText),
    ["New"],
    "Expected only 'New' inside <ins>"
  );

  // 8b. Appending a new `<br>• **C:** Added.` bullet must never wrap synthetic `\n` in `<ins>`/`<del>`
  const appendTree = runInlineDiff(
    "• **A:** First.<br>• **B:** Second.",
    "• **A:** First.<br>• **B:** Second.<br>• **C:** Added."
  );
  assert.strictEqual(collectTagNodes(appendTree, "br").length, 2, "Expected 2 <br> after appending bullet");
  assert.strictEqual(collectTagNodes(appendTree, "del").length, 0, "Expected zero <del> on pure append");
  const insTexts = collectTagNodes(appendTree, "ins").map(nodeText);
  assert(
    insTexts.length > 0 && insTexts.join("").includes("Added"),
    `Expected appended bullet text in <ins>, got: ${JSON.stringify(insTexts)}`
  );
  assert(
    insTexts.every((t) => t.trim().length > 0),
    `Synthetic newline/whitespace must not be wrapped in <ins>: ${JSON.stringify(insTexts)}`
  );

  console.log("test_markdown_diff.js: all assertions passed.");
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
