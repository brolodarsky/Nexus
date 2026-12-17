/**
 * test_markdown_user_code.js — Node.js regression suite for user-message unfenced code detection,
 * `rehype-highlight` syntax coloring, and `ChatInputBar.tsx` code-fence insertion helpers.
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");
const { pathToFileURL } = require("url");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
const ts = require(path.join(guiDir, "node_modules", "typescript"));

function compileTsx(relPath) {
  const source = fs.readFileSync(path.join(guiDir, relPath), "utf8");
  return ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
    },
  }).outputText;
}

const origLoad = Module._load;
let markdownModuleExports = null;

Module._load = function (request, parent, isMain) {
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
      "@/lib/api",
      "./ModelSelectorDropdown",
    ].includes(request)
  ) {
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
      useState: (init) => [init, () => {}],
      useRef: (init) => ({ current: init }),
      useCallback: (fn) => fn,
      createContext: () => ({}),
      useContext: () => undefined,
      copyTextToClipboard: async () => true,
      rehypeSourceLines: () => () => {},
      uploadImage: async () => ({ url: "" }),
      resolveImageUrl: (u) => u,
    };
  }
  if (request === "@/components/MarkdownMessage" && markdownModuleExports) {
    return markdownModuleExports;
  }
  return origLoad.apply(this, arguments);
};

const mdMod = new Module("MarkdownMessage.js");
mdMod._compile(compileTsx("src/components/MarkdownMessage.tsx"), "MarkdownMessage.js");
markdownModuleExports = mdMod.exports;
const { preprocessObsidianMarkdown, autoFenceUnfencedCode, inferCodeLanguage, remarkSoftBreaks } = markdownModuleExports;

const inputBarMod = new Module("ChatInputBar.js");
inputBarMod._compile(compileTsx("src/components/chat/ChatInputBar.tsx"), "ChatInputBar.js");
const { insertCodeFenceAtSelection } = inputBarMod.exports;

(async () => {
  const { unified } = await import(pathToFileURL(path.join(guiDir, "node_modules", "unified", "index.js")).href);
  const { default: remarkParse } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-parse", "index.js")).href);
  const { default: remarkGfm } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-gfm", "index.js")).href);
  const { default: remarkMath } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-math", "index.js")).href);
  const { default: remarkRehype } = await import(pathToFileURL(path.join(guiDir, "node_modules", "remark-rehype", "index.js")).href);
  const { default: rehypeKatex } = await import(pathToFileURL(path.join(guiDir, "node_modules", "rehype-katex", "index.js")).href);
  const { default: rehypeHighlight } = await import(
    pathToFileURL(path.join(guiDir, "node_modules", "rehype-highlight", "index.js")).href
  );

  const userProcessor = unified()
    .use(remarkParse)
    .use(remarkGfm)
    .use(remarkMath)
    .use(remarkSoftBreaks)
    .use(remarkRehype)
    .use(rehypeKatex, { strict: false, throwOnError: false })
    .use(rehypeHighlight, { detect: false, plainText: ["text", "txt", "plain"] });

  async function renderUserAst(raw) {
    const pre = preprocessObsidianMarkdown(raw, { autoDetectCodeBlocks: true });
    const tree = await userProcessor.run(userProcessor.parse(pre));
    return { pre, tree, json: JSON.stringify(tree) };
  }

  // 1. Exact verbatim message ID 9206 from conversation bbfb6e5c-9e39-42a0-a830-c26e4c62e7bf
  const msg9206 = [
    "Alright thanks for basically giving me the entire answer. How we looking:",
    "",
    "---",
    "",
    "# Definition for a binary tree node.",
    "# class TreeNode:",
    "#     def __init__(self, val=0, left=None, right=None):",
    "#         self.val = val",
    "#         self.left = left",
    "#         self.right = right",
    "class Solution:",
    "    def levelOrder(self, root: TreeNode | None) -> list[list[int]]:",
    "        q = deque([root]) # Initialize queue with level 0",
    "        level_size = len(q) # Snapshot for each level size",
    "        level = [] # List for each level",
    "        result = [] # List of level lists",
    "",
    "        for i in range(level_size): # Iterate over each instane of queue",
    "            node = q.popleft() # Grab (left to right) node",
    "            level.append(node.val) # Add node to current level list",
    "            if node.left: # if current node has a left node, add to queue",
    "                q.append(node.left)",
    "            if node.right: # if current node has a right node, add to queue",
    "                q.append(node.right)",
    "            result.append(level) # Done with level, add to list of lists",
    "        ",
    "        return result",
    "",
    "---",
  ].join("\n");

  const res9206 = await renderUserAst(msg9206);
  const fenceMatches9206 = res9206.pre.match(/^```python$/gm) || [];
  assert.strictEqual(fenceMatches9206.length, 1, "Expected exactly 1 python fence in 9206:\n" + res9206.pre);
  assert(!res9206.json.includes('"tagName":"h1"'), "LeetCode # comments in 9206 must NOT render as <h1>");
  assert(!res9206.json.includes('"tagName":"strong"'), "__init__ in 9206 must NOT render as <strong>init</strong>");
  assert(res9206.json.includes('"tagName":"hr"'), "Markdown --- dividers in 9206 must remain outside the code fence");
  assert(res9206.json.includes("language-python"), "Expected language-python class on <code>");
  assert(res9206.json.includes("hljs-keyword"), "Expected rehype-highlight hljs-keyword span");
  assert(res9206.json.includes("hljs-comment"), "Expected rehype-highlight hljs-comment span");
  assert(res9206.pre.includes("        return result\n```"), "Whitespace-only blank line must be bridged inside 9206 block");

  // 2. Message 9194: code + `else if` + trailing prose `Also, wtf is return not stack`
  const msg9194 = [
    "class Solution:",
    "    def isValid(self, s: str) -> bool:",
    "        if len(s) % 2 != 0:",
    "            return False",
    "",
    '        open_to_close_dict = {"(": ")", "[": "]", "{": "}"}',
    "",
    "        stack = []",
    "",
    "        for c in s:",
    "            if c in open_to_close_dict:",
    "                stack.push(c)",
    "            else if (stack is empty) or (open_to_close_dict[stack.pop()] != c):",
    "                return False",
    "        ",
    "        return not stack",
    "",
    "Also, wtf is return not stack",
  ].join("\n");

  const pre9194 = preprocessObsidianMarkdown(msg9194, { autoDetectCodeBlocks: true });
  assert.strictEqual((pre9194.match(/^```python$/gm) || []).length, 1, "Expected 1 python block in 9194:\n" + pre9194);
  assert(pre9194.endsWith("```\n\nAlso, wtf is return not stack"), `Trailing prose must stay outside fence:\n${pre9194}`);

  // 3. Messages 9188 & 9190: prose followed immediately by 8-space indented Python snippet (must dedent!)
  const msg9188 = [
    "So this is wrong:",
    '        acceptable_opening_chars = ("(", "[", "{")',
    "        if ((len(s) % 2) != 0) or (s[0] not in acceptable_opening_chars):",
    "            return False",
  ].join("\n");
  const pre9188 = preprocessObsidianMarkdown(msg9188, { autoDetectCodeBlocks: true });
  assert(
    pre9188.includes('So this is wrong:\n\n```python\nacceptable_opening_chars = ("(", "[", "{")\nif ((len(s) % 2) != 0) or (s[0] not in acceptable_opening_chars):\n    return False\n```'),
    `Expected clean dedented python block for 9188:\n${pre9188}`
  );

  // 4. Message 8681: numbered list + `from collections import deque` + `class Solution:`
  const msg8681 = [
    "1. Is that bad practice to import inside a method? I thought that was a principle of code locality or some shit...",
    "2. I passed!:",
    "",
    "from collections import deque",
    "class Solution:",
    "    def numIslands(self, grid: List[List[str]]) -> int:",
    "        num_rows = len(grid)",
    "        return num_rows",
  ].join("\n");
  const res8681 = await renderUserAst(msg8681);
  assert(res8681.json.includes('"tagName":"ol"'), "Numbered list in 8681 must stay <ol>");
  assert.strictEqual((res8681.pre.match(/^```python$/gm) || []).length, 1, "Expected 1 python block in 8681:\n" + res8681.pre);

  // 5. Message 8655: multi-line `if` condition + indented `#` comments inside function
  const msg8655 = [
    "Holy shit I did it:",
    "",
    "class Solution:",
    "    def numIslands(self, grid: List[List[str]]) -> int:",
    "        # Recursive DFS func to check neighbors",
    "        def node_checker(r, c):",
    "            # Check if the current step is out of bounds",
    "            if (r < 0 or r >= num_rows or",
    "            c < 0 or c >= num_cols):",
    "                return",
  ].join("\n");
  const pre8655 = preprocessObsidianMarkdown(msg8655, { autoDetectCodeBlocks: true });
  assert.strictEqual((pre8655.match(/^```python$/gm) || []).length, 1, "Expected 1 python block in 8655:\n" + pre8655);

  // 6. Python nested list literal `[[root.val]]` inside unfenced code must NOT turn into a #wikilink: pill
  const nestedListCode = [
    "class Solution:",
    "    def levelOrder(self, root):",
    "        return [[root.val]]",
  ].join("\n");
  const preNestedList = preprocessObsidianMarkdown(nestedListCode, { autoDetectCodeBlocks: true });
  assert(!preNestedList.includes("#wikilink:"), `Python [[root.val]] must not become a wikilink:\n${preNestedList}`);
  assert(preNestedList.includes("return [[root.val]]"), "Literal [[root.val]] must be preserved inside fenced code");

  // 7. Standalone commented-out LeetCode snippet should fence cleanly
  const commentedOnly = [
    "# class TreeNode:",
    "#     def __init__(self, val=0, left=None, right=None):",
    "#         self.val = val",
  ].join("\n");
  const preCommented = preprocessObsidianMarkdown(commentedOnly, { autoDetectCodeBlocks: true });
  assert(preCommented.startsWith("```python\n# class TreeNode:"), `Commented-out code should fence as python:\n${preCommented}`);

  // 8. Negative / zero-false-positive guards
  const msg8893Excerpt = [
    "Reddit·r/Piracy",
    "Are there automatic torrents? : r/Piracy",
    "# Comments Section * mrinal_sahay • 3y ago if you want to download on android phone then beetv is the way.",
    "Show all",
    "any way to do this all for free",
  ].join("\n");
  assert.strictEqual(autoFenceUnfencedCode(msg8893Excerpt), msg8893Excerpt, "Reddit copy-paste 8893 must NOT be fenced");

  const normalProse = [
    "10 min for LeetCode 20!? I haven't done one like this in years...",
    "If you are in trouble: just breathe and ask for a hint.",
    "Also, wtf is return not stack",
  ].join("\n");
  assert.strictEqual(autoFenceUnfencedCode(normalProse), normalProse, "Conversational prose must NOT be fenced");

  const multiLineList = "1. Line A\n   Line B\n2. Second item";
  assert.strictEqual(autoFenceUnfencedCode(multiLineList), multiLineList, "Multi-line list must NOT be fenced");

  // Explicit Markdown `# Heading` separated by a blank line from code must stay an <h1>!
  const explicitHeadingThenCode = [
    "# My Solution",
    "",
    "class Solution:",
    "    def f(self):",
    "        return 1",
  ].join("\n");
  const resExplicitHeading = await renderUserAst(explicitHeadingThenCode);
  assert(resExplicitHeading.json.includes('"tagName":"h1"'), "Blank-separated # Heading before code must remain <h1>");

  // Already-fenced blocks remain untouched
  const alreadyFenced = "Here:\n\n```js\nconst x = 1;\nconsole.log(x);\n```\n\nThanks!";
  assert.strictEqual(
    preprocessObsidianMarkdown(alreadyFenced, { autoDetectCodeBlocks: true }),
    alreadyFenced,
    "Already fenced code blocks must not be double-fenced"
  );

  // Default preprocessObsidianMarkdown (assistant/Vault) must NOT auto-fence raw text
  assert.strictEqual(
    preprocessObsidianMarkdown(msg9206),
    msg9206,
    "Default preprocessObsidianMarkdown without autoDetectCodeBlocks must stay untouched"
  );

  // 9. ChatMessageItem wiring check
  const chatMsgItemSrc = fs.readFileSync(
    path.join(guiDir, "src", "components", "chat", "ChatMessageItem.tsx"),
    "utf8"
  );
  const autoDetectMatches = chatMsgItemSrc.match(/autoDetectCodeBlocks=\{true\}/g) || [];
  assert.strictEqual(
    autoDetectMatches.length,
    1,
    "ChatMessageItem.tsx must enable autoDetectCodeBlocks={true} ONLY on user MarkdownMessage"
  );

  // 10. Composer `insertCodeFenceAtSelection` unit tests
  const emptyInsert = insertCodeFenceAtSelection("", 0, 0);
  assert.strictEqual(emptyInsert.nextValue, "```\n\n```");
  assert.strictEqual(emptyInsert.nextCursor, 4);

  const midProseInsert = insertCodeFenceAtSelection("Check this out:", 15, 15);
  assert.strictEqual(midProseInsert.nextValue, "Check this out:\n\n```\n\n```");
  assert.strictEqual(midProseInsert.nextCursor, "Check this out:\n\n```\n".length);

  const pythonSelection = "def foo(x):\n    return x + 1";
  const detected = inferCodeLanguage(pythonSelection.split("\n"));
  assert.strictEqual(detected, "python");
  const wrapped = insertCodeFenceAtSelection(`Here:\n${pythonSelection}`, 6, 6 + pythonSelection.length, detected);
  assert.strictEqual(wrapped.nextValue, "Here:\n\n```python\ndef foo(x):\n    return x + 1\n```");
  assert.strictEqual(wrapped.nextCursor, wrapped.nextValue.length);

  const backtickText = "```js\nconst x = 1;\n```";
  const wrappedNested = insertCodeFenceAtSelection(backtickText, 0, backtickText.length, "markdown");
  assert(wrappedNested.nextValue.startsWith("````markdown\n"), "Selection containing ``` must use 4-backtick fence");
  assert(wrappedNested.nextValue.endsWith("\n````"), "Selection containing ``` must close with 4-backtick fence");

  console.log("test_markdown_user_code.js: all assertions passed.");
})();
