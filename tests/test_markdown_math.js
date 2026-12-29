/**
 * test_markdown_math.js — Node.js regression suite for `MarkdownMessage.tsx` math & currency parsing.
 *
 * Verifies:
 * 1. Digit-prefixed inline LaTeX math (e.g. `$2^{\Omega(n)}$`, `$2n + 1$`, `$0.4$`, `$3$-SAT`) is not escaped as currency.
 * 2. Prose currency amounts (`$41.20`, `$150k`, `$50–$100`, `$1,200.50`, mixed `$50 and $x = 2$`) are escaped cleanly.
 * 3. Inline code spans and display math (`$$...$$`) remain untouched.
 * 4. Installed `katex` version matches `rehype-katex` (`0.16.x`) with no nested version drift (ensuring `\neq` `.rlap > .inner` CSS matches).
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");
const { pathToFileURL } = require("url");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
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
Module._load = function (request, parent, isMain) {
  if (
    ["react", "next/link", "react-markdown", "remark-gfm", "remark-math", "rehype-katex", "rehype-highlight", "unified", "@/lib/clipboard", "@/lib/rehypeSourceLines"].includes(
      request
    )
  ) {
    const noop = () => null;
    const createElement = (type, props, ...children) => ({
      type,
      props: { ...(props || {}), children: children.length <= 1 ? children[0] : children },
    });
    return {
      __esModule: true,
      default: {
        createElement,
        Children: { toArray: (c) => (Array.isArray(c) ? c : c ? [c] : []) },
        isValidElement: () => false,
      },
      memo: (component) => component,
      useMemo: (factory) => factory(),
      useEffect: () => {},
      useState: (init) => [init, noop],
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
const { preprocessObsidianMarkdown, MARKDOWN_COMPONENTS, remarkSoftBreaks, remarkHtmlBreaks } = mod.exports;

(async () => {
  // Verify KaTeX CSS/JS alignment (must both resolve to 0.16.x with no nested rehype-katex override)
  const topKatexPkg = JSON.parse(fs.readFileSync(path.join(guiDir, "node_modules", "katex", "package.json"), "utf8"));
  assert(topKatexPkg.version.startsWith("0.16."), `Expected top-level katex 0.16.x, got ${topKatexPkg.version}`);
  assert(
    !fs.existsSync(path.join(guiDir, "node_modules", "rehype-katex", "node_modules", "katex", "package.json")),
    "Unexpected nested katex inside rehype-katex; CSS/DOM class mismatch risk"
  );

  const { unified } = await import(pathToFileURL(path.join(guiDir, "node_modules", "unified", "index.js")).href);
  const { default: remarkParse } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-parse", "index.js")).href);
  const { default: remarkGfm } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-gfm", "index.js")).href);
  const { default: remarkMath } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-math", "index.js")).href);
  const { default: remarkRehype } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-rehype", "index.js")).href);
  const { default: rehypeKatex } = await import(pathToFileURL(path.join(guiDir, "node_modules", "rehype-katex", "index.js")).href);

  const processor = unified()
    .use(remarkParse)
    .use(remarkGfm)
    .use(remarkMath)
    .use(remarkHtmlBreaks)
    .use(remarkRehype, { allowDangerousHtml: true })
    .use(rehypeKatex, { strict: false, throwOnError: false });

  async function renderAst(md) {
    const pre = preprocessObsidianMarkdown(md);
    const tree = await processor.run(processor.parse(pre));
    return { pre, json: JSON.stringify(tree) };
  }

  // 1. Exact ETH / P != NP line from production chat failure
  const ethLine =
    "* While $P \\neq NP$ merely says NP-complete problems (like **3-SAT**) cannot be solved in *polynomial* time ($O(n^k)$), **ETH asserts they cannot even be solved in *subexponential* time**—they strictly require $2^{\\Omega(n)}$ (exponential time, $c^n$ where $c > 1$).";
  const ethRes = await renderAst(ethLine);
  assert(!ethRes.pre.includes("\\$2"), "Digit-prefixed math $2^{\\Omega(n)}$ must not be escaped");
  assert(ethRes.json.includes(`"value":${JSON.stringify("P \\neq NP")}`), "Expected P \\neq NP KaTeX node");
  assert(ethRes.json.includes(`"value":${JSON.stringify("2^{\\Omega(n)}")}`), "Expected 2^{\\Omega(n)} KaTeX node");
  assert(ethRes.json.includes(`"value":${JSON.stringify("c^n")}`), "Expected c^n KaTeX node");
  assert(ethRes.json.includes(`"value":${JSON.stringify("c > 1")}`), "Expected c > 1 KaTeX node");
  assert(ethRes.json.includes('"className":["inner"]'), "Expected KaTeX 0.16 .inner class matching CSS");
  assert(!ethRes.json.includes("katex-inner"), "Unexpected KaTeX 0.19 .katex-inner class");

  // 2. Digit-prefixed inline math variants
  for (const [input, expectedTex] of [
    ["$0.4$", "0.4"],
    ["$100$", "100"],
    ["$3$-SAT", "3"],
    ["$2n + 1$", "2n + 1"],
    ["$2 \\times 3 = 6$", "2 \\times 3 = 6"],
    ["$100 \\text{ ms}$", "100 \\text{ ms}"],
    ["$2_i$", "2_i"],
    ["$2(x + 1)$", "2(x + 1)"],
    ["$100\\%$", "100\\%"],
  ]) {
    const res = await renderAst(input);
    assert(res.json.includes(`"value":${JSON.stringify(expectedTex)}`), `Failed math case: ${input} -> ${res.pre}`);
  }

  // 3. Conversational currency figures (must escape and avoid false math pairing)
  for (const input of [
    "Costs $41.20 today.",
    "Salary is $150k.",
    "Range is $50–$100.",
    "Range is $50 to $100.",
    "Budget $1,200.50 and $2,500.",
    "Costs $50, and $x = 2$.",
    "$50 + $100 = $150",
    "$50-$100",
    "It costs $50 and $2x$.",
  ]) {
    const res = await renderAst(input);
    if (input.includes("$x = 2$")) {
      assert(res.pre.startsWith("Costs \\$50") && res.json.includes('"value":"x = 2"'), `Mixed currency+math failed: ${res.pre}`);
    } else if (input.includes("$2x$")) {
      assert(res.pre.includes("\\$50") && res.json.includes('"value":"2x"'), `Mixed currency+2x failed: ${res.pre}`);
    } else {
      assert(!res.json.includes('"katex"'), `Currency falsely parsed as math: ${input} -> ${res.pre}`);
    }
  }

  // 4. Inline code and display math preservation
  const protectedText = preprocessObsidianMarkdown("Use `$50` in bash and $$2^{\\Omega(n)}$$ in display math.");
  assert(protectedText.includes("`$50`"), `Inline code span was mutated: ${protectedText}`);
  assert(protectedText.includes("$$2^{\\Omega(n)}$$"), `Display math was mutated: ${protectedText}`);

  // 5. Escaped currency `\$` inside inline math (screenshot 1 & real Vault notes)
  const seniorFilterLine = "the **strict $\\ge\\$160\\text{k}$ base-floor senior filter**";
  const seniorFilterRes = await renderAst(seniorFilterLine);
  assert(
    seniorFilterRes.pre.includes("$\\ge{\\char36}160\\text{k}$"),
    `Expected \\$ inside inline math to rewrite to {\\char36}, got: ${seniorFilterRes.pre}`
  );
  assert(seniorFilterRes.json.includes('"katex"'), "Expected KaTeX output for $\\ge\\$160\\text{k}$");
  assert(!seniorFilterRes.json.includes("katex-error"), `Unexpected KaTeX error node: ${seniorFilterRes.json}`);
  assert(!seniorFilterRes.json.includes("#cc0000"), `Unexpected KaTeX error color: ${seniorFilterRes.json}`);
  assert(
    !seniorFilterRes.json.includes('"value":"160\\\\text{k}$'),
    `Trailing math fragment leaked into prose: ${seniorFilterRes.json}`
  );

  for (const input of [
    "**Rate:** \\$60.00/hr on W2 ($\\approx \\$124,800$/year base). Matches the $100K–$130K market target band.",
    "| **Total** | **$\\approx \\mathbf{\\$30,000 – \\$50,000+/year}$** | **$\\approx \\mathbf{\\$30,000 – \\$35,000/year}$** |",
    "$180 \\text{ input tokens} \\times \\$0.075/\\text{M} + 6 \\text{ output tokens} \\times \\$0.30/\\text{M} \\approx \\mathbf{\\$0.0000153}$",
    "$\\text{cost: \\$160k}$",
    "\\(\\ge \\$160\\text{k}\\)",
    "\\( \\ge \\$160\\text{k} \\)",
    "$\\$$",
  ]) {
    const res = await renderAst(input);
    assert(res.json.includes('"katex"'), `Expected KaTeX output for: ${input} (pre=${res.pre})`);
    assert(!res.json.includes("katex-error"), `Unexpected KaTeX error for: ${input} (pre=${res.pre})`);
    assert(!res.json.includes("#cc0000"), `Unexpected KaTeX error color for: ${input} (pre=${res.pre})`);
  }

  // 6. Inline code protection for LaTeX examples vs backticked Obsidian note links
  const codeAndLinks = preprocessObsidianMarkdown(
    "Use `$\\ge \\$160\\text{k}$` and `\\rightarrow` verbatim; see `Gameplan.md`, `[[Tasks|My Tasks]]`, and [[Daily Schedule]]."
  );
  assert(codeAndLinks.includes("`$\\ge \\$160\\text{k}$`"), `Inline code math example was mutated: ${codeAndLinks}`);
  assert(codeAndLinks.includes("`\\rightarrow`"), `Inline code arrow example was mutated: ${codeAndLinks}`);
  assert(codeAndLinks.includes("[Gameplan](#wikilink:Gameplan.md)"), `Backticked .md note link failed: ${codeAndLinks}`);
  assert(codeAndLinks.includes("[My Tasks](#wikilink:Tasks)"), `Backticked wikilink failed: ${codeAndLinks}`);
  assert(codeAndLinks.includes("[Daily Schedule](#wikilink:Daily%20Schedule)"), `Bare wikilink failed: ${codeAndLinks}`);

  // 7. Task-list layout regression guard (screenshots 2 & 3): `li.task-list-item` must NOT use `flex`
  const taskLiEl = MARKDOWN_COMPONENTS.li({ className: "task-list-item", children: "item" });
  const taskLiTokens = String(taskLiEl.props.className || "").split(/\s+/).filter(Boolean);
  assert(taskLiTokens.includes("list-none"), `Expected list-none on task-list-item: ${taskLiEl.props.className}`);
  assert(taskLiTokens.includes("relative"), `Expected relative on task-list-item: ${taskLiEl.props.className}`);
  assert(!taskLiTokens.includes("flex"), `task-list-item must not use flex (splits inline spans into columns): ${taskLiEl.props.className}`);

  const checkboxEl = MARKDOWN_COMPONENTS.input({ type: "checkbox", checked: true });
  const checkboxTokens = String(checkboxEl.props.className || "").split(/\s+/).filter(Boolean);
  assert(checkboxTokens.includes("absolute"), `Expected absolute gutter positioning on task checkbox: ${checkboxEl.props.className}`);

  // 8. Soft-break AST plugin + list typography polish + user-bubble whitespace regression guard
  const softBreakProcessor = unified()
    .use(remarkParse)
    .use(remarkGfm)
    .use(remarkMath)
    .use(remarkHtmlBreaks)
    .use(remarkSoftBreaks)
    .use(remarkRehype, { allowDangerousHtml: true })
    .use(rehypeKatex, { strict: false, throwOnError: false });

  async function renderSoftBreakAst(md) {
    const pre = preprocessObsidianMarkdown(md);
    const tree = await softBreakProcessor.run(softBreakProcessor.parse(pre));
    return JSON.stringify(tree);
  }

  const proseSoftJson = await renderSoftBreakAst("Line 1\nLine 2");
  assert(proseSoftJson.includes('"tagName":"br"'), `Expected <br> for prose soft break: ${proseSoftJson}`);

  const tightListSoftJson = await renderSoftBreakAst("1. Line A\n   Line B\n2. Second");
  assert(
    tightListSoftJson.includes('"tagName":"br"'),
    `Expected <br> inside multi-line tight list item: ${tightListSoftJson}`
  );

  const looseListJson = await renderSoftBreakAst("1. First\n\n2. Second\n\n3. Third");
  assert(
    !looseListJson.includes('"tagName":"br"'),
    `Loose ordered list should not inject <br> nodes: ${looseListJson}`
  );
  assert(
    looseListJson.includes('"tagName":"ol"') && looseListJson.includes('"tagName":"p"'),
    `Expected clean <ol><li><p> structure for loose list: ${looseListJson}`
  );

  const codeSoftJson = await renderSoftBreakAst("Inline `a\nb` and fence:\n\n```\ncode line 1\ncode line 2\n```");
  assert(
    !codeSoftJson.includes('"tagName":"br"'),
    `Code spans/blocks must not receive <br> nodes from remarkSoftBreaks: ${codeSoftJson}`
  );

  const olEl = MARKDOWN_COMPONENTS.ol({ start: 3, children: "x" });
  assert.strictEqual(olEl.props.start, 3, `Expected <ol> to forward start=3, got ${olEl.props.start}`);
  const olTokens = String(olEl.props.className || "").split(/\s+/).filter(Boolean);
  assert(olTokens.includes("font-normal"), `Expected font-normal on <ol>: ${olEl.props.className}`);
  assert(olTokens.includes("marker:font-semibold"), `Expected marker:font-semibold on <ol>: ${olEl.props.className}`);
  assert(olTokens.includes("whitespace-normal"), `Expected whitespace-normal on <ol>: ${olEl.props.className}`);
  assert(olTokens.includes("first:mt-0"), `Expected first:mt-0 on <ol>: ${olEl.props.className}`);
  assert(olTokens.includes("last:mb-0"), `Expected last:mb-0 on <ol>: ${olEl.props.className}`);
  assert(!olTokens.includes("font-medium"), `<ol> must not apply font-medium to item body text: ${olEl.props.className}`);

  const ulEl = MARKDOWN_COMPONENTS.ul({ children: "x" });
  const ulTokens = String(ulEl.props.className || "").split(/\s+/).filter(Boolean);
  assert(ulTokens.includes("whitespace-normal"), `Expected whitespace-normal on <ul>: ${ulEl.props.className}`);
  assert(ulTokens.includes("first:mt-0"), `Expected first:mt-0 on <ul>: ${ulEl.props.className}`);
  assert(ulTokens.includes("last:mb-0"), `Expected last:mb-0 on <ul>: ${ulEl.props.className}`);
  assert(ulTokens.includes("[&_ul]:list-[circle]"), `Expected nested circle bullets on <ul>: ${ulEl.props.className}`);

  const liEl = MARKDOWN_COMPONENTS.li({ children: "x" });
  const liTokens = String(liEl.props.className || "").split(/\s+/).filter(Boolean);
  assert(liTokens.includes("whitespace-normal"), `Expected whitespace-normal on <li>: ${liEl.props.className}`);
  assert(liTokens.includes("[&>p+p]:mt-2"), `Expected [&>p+p]:mt-2 paragraph spacing on <li>: ${liEl.props.className}`);

  const chatMsgItemSrc = fs.readFileSync(
    path.join(guiDir, "src", "components", "chat", "ChatMessageItem.tsx"),
    "utf8"
  );
  assert(
    chatMsgItemSrc.includes("preserveLineBreaks={true}"),
    "ChatMessageItem.tsx must pass preserveLineBreaks={true} to user MarkdownMessage"
  );
  assert(
    !chatMsgItemSrc.includes('className="whitespace-pre-wrap"'),
    "ChatMessageItem.tsx must not pass whitespace-pre-wrap to user MarkdownMessage"
  );

  // 9. Attribute-free HTML `<br>` rendering (`remarkHtmlBreaks`) & raw-HTML safety guards
  const countBrElements = (json) => (json.match(/"tagName":"br"/g) || []).length;

  assert(
    /REMARK_PLUGINS[^=]*=\s*\[[^\]]*\bremarkHtmlBreaks\b[^\]]*\]/.test(mdSource),
    "MarkdownMessage.tsx must include remarkHtmlBreaks in REMARK_PLUGINS"
  );
  assert(
    /REMARK_PLUGINS_WITH_BREAKS[^=]*=\s*\[[^\]]*\bremarkHtmlBreaks\b[^\]]*\]/.test(mdSource),
    "MarkdownMessage.tsx must include remarkHtmlBreaks in REMARK_PLUGINS_WITH_BREAKS"
  );

  // Exact multi-bullet GFM table cell pattern from screenshot report
  const screenshotCell = [
    "| Pillar | Details |",
    "| --- | --- |",
    "| AI Bio | • **Biomolecular Structure & Co-Folding:** Static 3D protein/ligand structure lookup is routine infrastructure.<br>• **De Novo Binder Design:** Designing functional nanobodies/binders that validate in wet-lab SPR assays in weeks.<br>• **Citation-Grounded Scientific &** |",
  ].join("\n");
  const screenshotRes = await renderAst(screenshotCell);
  assert.strictEqual(
    countBrElements(screenshotRes.json),
    2,
    `Expected 2 <br> elements in screenshot table cell, got: ${screenshotRes.json}`
  );
  assert(!screenshotRes.json.includes('"<br>"'), `Literal <br> leaked into table cell: ${screenshotRes.json}`);
  assert(!screenshotRes.json.includes('"type":"raw"'), `Unexpected raw HTML node in table cell: ${screenshotRes.json}`);

  // Inline variants, standalone block `<br>`, and container contexts
  for (const [label, md, expectedBrs] of [
    ["single <br>", "A<br>B", 1],
    ["self-closing <br/>", "A<br/>B", 1],
    ["spaced <br />", "A<br />B", 1],
    ["uppercase <BR>", "A<BR>B", 1],
    ["consecutive <br><br>", "A<br><br>B", 2],
    ["standalone block <br>", "Para 1\n\n<br>\n\nPara 2", 1],
    ["standalone multi <br>\\n<br/>", "Para 1\n\n<br>\n<br/>\n\nPara 2", 2],
    ["list item <br>", "- First<br>Second", 1],
    ["blockquote <br>", "> First<br>Second", 1],
    ["heading <br>", "## Title<br>Subtitle", 1],
    ["strong <br>", "**Bold<br>Still Bold**", 1],
  ]) {
    const res = await renderAst(md);
    assert.strictEqual(
      countBrElements(res.json),
      expectedBrs,
      `Expected ${expectedBrs} <br> element(s) for ${label}, got: ${res.json}`
    );
    assert(!res.json.includes('"type":"raw"'), `Unexpected raw HTML node for ${label}: ${res.json}`);
  }

  // Code spans, fenced blocks, and backslash-escaped `\<br>` must remain untouched literal text/code
  for (const [label, md] of [
    ["inline code `<br>`", "Use `<br>` in markdown."],
    ["fenced html block", "```html\n<br>\n```"],
    ["escaped \\<br>", "Literal \\<br> text."],
  ]) {
    const res = await renderAst(md);
    assert.strictEqual(
      countBrElements(res.json),
      0,
      `${label} must not emit <br> elements: ${res.json}`
    );
  }

  // Security guards: attribute-bearing `<br ...>` and all other HTML tags must never become DOM elements
  for (const [label, md, forbiddenTag] of [
    ['attribute <br onclick=...>', 'A<br onclick="alert(1)">B', '"tagName":"br"'],
    ['attribute <br class=...>', 'A<br class="x">B', '"tagName":"br"'],
    ["<span> tag", "Keep <span>literal</span> safe", '"tagName":"span"'],
    ["<script> tag", "<script>alert(1)</script>", '"tagName":"script"'],
  ]) {
    const res = await renderAst(md);
    assert(
      !res.json.includes(forbiddenTag),
      `Security violation: ${label} rendered as HTML element ${forbiddenTag}: ${res.json}`
    );
  }

  // Verify `rehypeKatexQuiet` suppresses KaTeX `No character metrics for ...` spam while forwarding genuine warnings
  const { default: realRehypeKatex } = await import(
    pathToFileURL(path.join(guiDir, "node_modules", "rehype-katex", "index.js")).href
  );
  const { rehypeKatexQuiet } = mod.exports;
  assert.strictEqual(typeof rehypeKatexQuiet, "function", "rehypeKatexQuiet must be exported from MarkdownMessage.tsx");

  const capturedWarnings = [];
  const savedWarn = console.warn;
  console.warn = (...args) => capturedWarnings.push(args.map(String).join(" "));
  try {
    const emojiProc = unified()
      .use(remarkParse)
      .use(remarkMath)
      .use(remarkRehype)
      .use(rehypeKatexQuiet, { strict: false, throwOnError: false }, realRehypeKatex);
    await emojiProc.run(emojiProc.parse("$\\text{✏️ Edit ✨}$"));

    // Verify genuine warnings from non-KaTeX plugins still propagate untouched
    const warnProc = unified()
      .use(remarkParse)
      .use(remarkRehype)
      .use(rehypeKatexQuiet, { strict: false, throwOnError: false }, () => () => {
        console.warn("genuine warning");
      });
    await warnProc.run(warnProc.parse("hello"));
  } finally {
    console.warn = savedWarn;
  }
  assert.strictEqual(
    capturedWarnings.filter((w) => w.startsWith("No character metrics for ")).length,
    0,
    `Expected zero KaTeX metric warnings, got: ${capturedWarnings.join(" | ")}`
  );
  assert(
    capturedWarnings.includes("genuine warning"),
    `Expected non-KaTeX warning to pass through, got: ${capturedWarnings.join(" | ")}`
  );

  console.log("test_markdown_math.js: all assertions passed.");
})();
