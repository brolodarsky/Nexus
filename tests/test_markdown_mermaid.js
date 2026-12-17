/**
 * test_markdown_mermaid.js — Node.js regression suite for `MarkdownMessage.tsx` Mermaid diagram rendering.
 *
 * Verifies:
 * 1. `isMermaidFenceLanguage` matches `mermaid` and `mmd` (case-insensitive) and rejects non-diagram languages.
 * 2. `normalizeMermaidSource` converts literal `\n` label breaks (`Hero["Line 1\nLine 2"]`, `hitl.db\n(...)`, `Vault/\n.md`)
 *    into `<br/>` while preserving Windows paths (`C:\nexus\node`, `.venv\nexus`) and escaped backslashes (`\\n`).
 * 3. `healMermaidFlowchartQuotes` heals unquoted bracket/paren flowchart edge & rect labels without mutating
 *    valid subgraphs, cylinders `[(...)]`, subroutines `[[...]]`, trapezoids `[/.../]`, or non-flowchart diagrams.
 * 4. `extractMermaidSvgDimensions`, `prepareMermaidSvgMarkup`, and `computeMermaidStageWidthPx` enforce legible
 *    display widths across compact vertical flowcharts and wide multi-subgraph `flowchart LR` blueprints.
 * 5. `MARKDOWN_COMPONENTS.pre` routes `language-mermaid` fences to `MermaidBlock` (`data-mermaid-block="true"`,
 *    `data-mermaid-source`, and `data-source-line`) while keeping standard code blocks in `CodeBlock`.
 * 6. `serializeFragmentToPlainText` serializes rendered Mermaid cards back into clean fenced ```mermaid source
 *    instead of leaking internal `<svg><style>` rules or header toolbar text.
 * 7. Every ` ```mermaid ` diagram in `Vault/` (including `Concept - Vault Change Provenance & Diff Summarization.md`)
 *    parses cleanly under `mermaid@12.4.1` via `normalizeMermaidSource` (+ fallback `healMermaidFlowchartQuotes`).
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");
const { pathToFileURL } = require("url");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
const vaultDir = path.join(repoRoot, "Vault");
const ts = require(path.join(guiDir, "node_modules", "typescript"));

// Transpile MarkdownMessage.tsx in memory with lightweight stubs for React/Next UI imports
const mdSource = fs.readFileSync(path.join(guiDir, "src", "components", "MarkdownMessage.tsx"), "utf8");
const compiled = ts.transpileModule(mdSource, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    jsx: ts.JsxEmit.React,
  },
}).outputText;

const origLoad = Module._load;
Module._load = function (request) {
  if (
    [
      "react",
      "next/link",
      "react-markdown",
      "remark-gfm",
      "remark-math",
      "rehype-katex",
      "rehype-highlight",
      "unified",
      "@/lib/clipboard",
      "@/lib/rehypeSourceLines",
    ].includes(request)
  ) {
    const createElement = (type, props, ...children) => ({
      $$typeof: Symbol.for("react.test.element"),
      type,
      props: { ...(props || {}), children: children.length <= 1 ? children[0] : children },
    });
    return {
      __esModule: true,
      default: {
        createElement,
        Children: { toArray: (c) => (Array.isArray(c) ? c : c != null ? [c] : []) },
        isValidElement: (el) => Boolean(el && typeof el === "object" && el.$$typeof === Symbol.for("react.test.element")),
      },
      memo: (component) => component,
      useMemo: (factory) => factory(),
      useEffect: () => {},
      useState: (init) => [typeof init === "function" ? init() : init, () => {}],
      useRef: (init) => ({ current: init }),
      useCallback: (fn) => fn,
      createContext: () => ({}),
      useContext: () => undefined,
      copyTextToClipboard: async () => true,
      rehypeSourceLines: () => () => {},
    };
  }
  return origLoad.apply(this, arguments);
};

const mod = new Module("MarkdownMessage.js");
mod._compile(compiled, "MarkdownMessage.js");
const {
  isMermaidFenceLanguage,
  normalizeMermaidSource,
  healMermaidFlowchartQuotes,
  extractMermaidSvgDimensions,
  prepareMermaidSvgMarkup,
  computeMermaidStageWidthPx,
  preprocessObsidianMarkdown,
  serializeFragmentToPlainText,
  MARKDOWN_COMPONENTS,
} = mod.exports;

// 1. Language identifier matching
assert.strictEqual(isMermaidFenceLanguage("mermaid"), true);
assert.strictEqual(isMermaidFenceLanguage("MERMAID"), true);
assert.strictEqual(isMermaidFenceLanguage("mmd"), true);
assert.strictEqual(isMermaidFenceLanguage("python"), false);
assert.strictEqual(isMermaidFenceLanguage(""), false);

// 2. Literal `\n` label normalization vs Windows path & escaped-backslash protection
assert.strictEqual(
  normalizeMermaidSource('flowchart TD\n  A["Command Hero\\n(Live Stats)"] --> B[("Vault/\\n.md files\\nhitl.db\\n(Guard)")]'),
  'flowchart TD\n  A["Command Hero<br/>(Live Stats)"] --> B[("Vault/<br/>.md files<br/>hitl.db<br/>(Guard)")]'
);
assert.strictEqual(
  normalizeMermaidSource('flowchart LR\n  P["C:\\nexus\\node and .venv\\nexus and \\\\n literal"]'),
  'flowchart LR\n  P["C:\\nexus\\node and .venv\\nexus and \\\\n literal"]'
);

// 3. Conservative flowchart quote healer
const unquotedBroken = [
  "flowchart TD",
  "  subgraph Layer [UI Layer]",
  "    A[active_run.cancel_event.set()<br/>Flag token] -->|replace block X with [SPEC]| B[(\"hitl.db (SQLite)\")]",
  "    B --> C[[Subroutine ( keep )]]",
  "  end",
].join("\n");
const healed = healMermaidFlowchartQuotes(unquotedBroken);
assert(
  healed.includes('A["active_run.cancel_event.set()<br/>Flag token"]'),
  `Expected unquoted rect with () to be quoted, got:\n${healed}`
);
assert(
  healed.includes('-->|"replace block X with [SPEC]"|'),
  `Expected unquoted pipe label with [SPEC] to be quoted, got:\n${healed}`
);
assert(healed.includes("subgraph Layer [UI Layer]"), "Subgraph header must stay untouched");
assert(healed.includes('B[("hitl.db (SQLite)")]'), "Cylinder shape must stay untouched");
assert(healed.includes("C[[Subroutine ( keep )]]"), "Subroutine shape must stay untouched");

const seqDiagram = "sequenceDiagram\n  User->>API: call(x)\n  API-->>User: ok[1]";
assert.strictEqual(healMermaidFlowchartQuotes(seqDiagram), seqDiagram, "Non-flowchart diagrams must stay untouched");

// 4. SVG dimension parsing, inline style preparation & stage width scaling
const sampleSvg = '<svg id="nexus-mmd-1" width="100%" style="max-width: 1842.5px;" viewBox="0 0 1842.5 312.25"><g></g></svg>';
assert.deepStrictEqual(extractMermaidSvgDimensions(sampleSvg), { width: 1842.5, height: 312.25 });
const preparedSvg = prepareMermaidSvgMarkup(sampleSvg);
assert(!preparedSvg.includes("max-width: 1842.5px"), `Inline max-width must be stripped: ${preparedSvg}`);
assert(preparedSvg.includes('style="width:100%;height:auto;"'), `Expected responsive SVG style: ${preparedSvg}`);

// Compact chart (`420px`) stays `420px` at 100% zoom; wide chart (`1842.5px`) preserves a crisp readable width (`~1437px`)
assert.strictEqual(computeMermaidStageWidthPx(420, 1), 420);
assert.strictEqual(computeMermaidStageWidthPx(420, 1.5), 630);
const wideDefault = computeMermaidStageWidthPx(1842.5, 1);
assert(wideDefault >= 1400 && wideDefault <= 1843, `Wide chart should retain legible width floor, got ${wideDefault}`);

// 5. `preprocessObsidianMarkdown` leaves ```mermaid blocks completely untouched (no wikilink/currency/arrow mutation)
const mdWithMermaid = [
  "Intro referencing [[Gameplan]].",
  "",
  "```mermaid",
  "flowchart LR",
  '  A["Cost $150k & [[Raw]] \\rightarrow B"] <-->|"Bi-directional"| B["hitl.db"]',
  "```",
].join("\n");
const preprocessed = preprocessObsidianMarkdown(mdWithMermaid);
assert(preprocessed.includes("[Gameplan](#wikilink:Gameplan)"), "Prose wikilink outside Mermaid must convert");
assert(
  preprocessed.includes('A["Cost $150k & [[Raw]] \\rightarrow B"]'),
  `Mermaid block content must not be mutated by prose preprocessors:\n${preprocessed}`
);

// 6. Component routing (`MARKDOWN_COMPONENTS.pre` -> `MermaidBlock` vs `CodeBlock`)
const mermaidCodeEl = {
  $$typeof: Symbol.for("react.test.element"),
  type: "code",
  props: { className: "language-mermaid", children: "flowchart LR\n  A --> B\n" },
};
const preMermaidTree = MARKDOWN_COMPONENTS.pre({
  "data-source-line": "37",
  children: mermaidCodeEl,
});
// Unwrap function components (`pre` -> `CodeBlock` -> `MermaidBlock` -> `<div data-mermaid-block="true">`)
let renderedMermaidCard = preMermaidTree;
while (renderedMermaidCard && typeof renderedMermaidCard.type === "function") {
  renderedMermaidCard = renderedMermaidCard.type(renderedMermaidCard.props);
}
assert.strictEqual(renderedMermaidCard.props["data-mermaid-block"], "true");
assert.strictEqual(renderedMermaidCard.props["data-mermaid-source"], "flowchart LR\n  A --> B");
assert.strictEqual(renderedMermaidCard.props["data-source-line"], "37");

const pythonCodeEl = {
  $$typeof: Symbol.for("react.test.element"),
  type: "code",
  props: { className: "language-python", children: "print(1)\n" },
};
let prePythonCard = MARKDOWN_COMPONENTS.pre({
  "data-source-line": "12",
  children: pythonCodeEl,
});
while (prePythonCard && typeof prePythonCard.type === "function") {
  prePythonCard = prePythonCard.type(prePythonCard.props);
}
assert.strictEqual(prePythonCard.props["data-mermaid-block"], undefined);
assert.strictEqual(prePythonCard.props["data-source-line"], "12");

// 7. Plain-text drag-copy serialization restores fenced ```mermaid source without leaking SVG <style> rules
const fakeMermaidDom = {
  nodeType: 11,
  childNodes: [
    {
      nodeType: 1,
      tagName: "P",
      dataset: {},
      classList: { contains: () => false },
      childNodes: [{ nodeType: 3, nodeValue: "Architecture:", childNodes: [], previousSibling: null }],
      children: [],
      previousSibling: null,
    },
    {
      nodeType: 1,
      tagName: "DIV",
      dataset: { mermaidBlock: "true", mermaidSource: "flowchart LR\n  M --> IDX" },
      classList: { contains: () => false },
      childNodes: [
        {
          nodeType: 1,
          tagName: "STYLE",
          dataset: {},
          classList: { contains: () => false },
          childNodes: [{ nodeType: 3, nodeValue: "#mermaid-1 { fill: red; }", childNodes: [] }],
          children: [],
        },
      ],
      children: [],
      previousSibling: null,
    },
  ],
};
assert.strictEqual(
  serializeFragmentToPlainText(fakeMermaidDom),
  "Architecture:\n\n```mermaid\nflowchart LR\n  M --> IDX\n```"
);

// 8. Live `mermaid@12.4.1` grammar check across all Vault `.md` files (when Vault/ is present)
(async () => {
  const dpCandidates = [
    path.join(guiDir, "node_modules", "mermaid", "node_modules", "dompurify", "dist", "purify.es.mjs"),
    path.join(guiDir, "node_modules", "dompurify", "dist", "purify.es.mjs"),
  ];
  const dpFile = dpCandidates.find((p) => fs.existsSync(p));
  assert(dpFile, "Expected dompurify inside gui/node_modules");
  const dpMod = await import(pathToFileURL(dpFile).href);
  dpMod.default.sanitize = (x) => x;
  dpMod.default.addHook = () => {};
  dpMod.default.removeAllHooks = () => {};

  const { default: mermaid } = await import(
    pathToFileURL(path.join(guiDir, "node_modules", "mermaid", "dist", "mermaid.core.mjs")).href
  );
  mermaid.initialize({ startOnLoad: false, suppressErrorRendering: true });

  // Always verify the exact 3-subgraph diagram from `Concept - Vault Change Provenance & Diff Summarization.md`
  const provenanceChart = [
    "flowchart LR",
    '    subgraph P1["Phase 1: Hybrid Index + Bounded git_inspector"]',
    '        M["mtime Scan (vault_reader.py)"]',
    '        H["hitl.db Provenance (action, +ins/-del, reasoning)"]',
    '        G["Optional git_inspector (numstat, -U1, untracked)"]',
    '        M --> IDX["Unified Change Index"]',
    "        H --> IDX",
    "        G --> IDX",
    "    end",
    '    subgraph P2["Phase 2: Filtered ultralow Digest"]',
    '        IDX --> FLT["Deterministic Pre-Filter (-U1, CRLF strip, path/byte caps)"]',
    '        FLT -->|"10k-25k tok (<100k ceiling)"| SUB["ultralow Subagent (claude-haiku-5-5)"]',
    '        SUB -->|"~1k tok structured receipt"| ORC["Orchestrator (Warm KV Cache Preserved)"]',
    "    end",
    '    subgraph P3["Phase 3: Civilian SQLite CDC (Long-Term)"]',
    '        CDC["nexus.db (revisions, notes, events)"] <-->|"Bi-directional projector"| MD["Plaintext .md Files (Obsidian / IDE)"]',
    '        CDC -->|"Zero-Git provenance + non-HITL rollback"| IDX',
    "    end",
  ].join("\n");
  const parsedProvenance = await mermaid.parse(normalizeMermaidSource(provenanceChart));
  assert(parsedProvenance && parsedProvenance.diagramType, "Expected provenance flowchart LR to parse cleanly");

  if (fs.existsSync(vaultDir)) {
    const walk = (dir, out = []) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (entry.name === ".git" || entry.name === ".obsidian" || entry.name === ".trash") continue;
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) walk(full, out);
        else if (entry.name.endsWith(".md")) out.push(full);
      }
      return out;
    };

    const fenceRe = /(`{3,}|~{3,})mermaid[^\n]*\n([\s\S]*?)\n[ \t]*\1/gi;
    let checked = 0;
    const failures = [];

    for (const file of walk(vaultDir)) {
      const text = fs.readFileSync(file, "utf8").replace(/\r\n/g, "\n");
      let m;
      while ((m = fenceRe.exec(text)) !== null) {
        checked++;
        const norm = normalizeMermaidSource(m[2]);
        try {
          await mermaid.parse(norm);
        } catch {
          try {
            await mermaid.parse(healMermaidFlowchartQuotes(norm));
          } catch (err2) {
            failures.push(`${path.relative(vaultDir, file)}: ${String(err2.message || err2).slice(0, 160)}`);
          }
        }
      }
    }

    assert(checked > 0, "Expected to validate at least 1 Mermaid block in Vault/");
    assert.deepStrictEqual(failures, [], `Vault Mermaid parse failures:\n${failures.join("\n")}`);
  }

  console.log("test_markdown_mermaid.js: all assertions passed.");
})();
