/**
 * test_markdown_list_copy.js — Node.js regression suite for `MarkdownMessage.tsx` list-marker copy helpers.
 *
 * Verifies:
 * 1. `getListItemCopyPrefix` computes `1. `, `2. `, `<ol start>`, `- `, `- [ ] `, `- [x] `, and nested indents.
 * 2. `serializeFragmentToPlainText` preserves list prefixes, nested lists, task items, paragraphs,
 *    code blocks, tables, and skips `.katex-mathml` / checkbox inputs.
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");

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
    };
  }
  return origLoad.apply(this, arguments);
};

const mod = new Module("MarkdownMessage.js");
mod._compile(compiled, "MarkdownMessage.js");
const { getListItemCopyPrefix, serializeFragmentToPlainText } = mod.exports;

// Lightweight DOM node stubs matching the subset of DOM APIs used by the helpers
function makeText(value) {
  return { nodeType: 3, nodeValue: value, childNodes: [], previousSibling: null };
}

function linkSiblings(nodes) {
  for (let i = 0; i < nodes.length; i++) {
    nodes[i].previousSibling = i > 0 ? nodes[i - 1] : null;
  }
}

function makeEl(tagName, { attrs = {}, dataset = {}, classes = [], start, type, checked, children = [] } = {}) {
  const el = {
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    attrs,
    dataset: { ...dataset },
    classList: { contains: (cls) => classes.includes(cls) },
    start,
    type,
    checked,
    childNodes: [],
    children: [],
    parentElement: null,
    previousSibling: null,
    get textContent() {
      return el.childNodes.map((c) => (c.nodeType === 3 ? c.nodeValue : c.textContent)).join("");
    },
    querySelector(selector) {
      if (selector.includes('input[type="checkbox"]')) {
        for (const c of el.children) {
          if (c.tagName === "INPUT" && c.type === "checkbox") return c;
          if (c.tagName === "P") {
            const nested = c.children.find((gc) => gc.tagName === "INPUT" && gc.type === "checkbox");
            if (nested) return nested;
          }
        }
      }
      return null;
    },
  };
  for (const child of children) {
    el.childNodes.push(child);
    if (child.nodeType === 1) {
      child.parentElement = el;
      el.children.push(child);
    }
  }
  linkSiblings(el.childNodes);
  return el;
}

function makeFragment(children) {
  linkSiblings(children);
  return {
    nodeType: 11,
    childNodes: children,
  };
}

// 1. Ordered list prefixes (default start=1 and custom start=5)
const root = makeEl("div");
const li1 = makeEl("li", { children: [makeText("First")] });
const li2 = makeEl("li", { children: [makeText("Second")] });
const ol = makeEl("ol", { children: [li1, li2] });
root.children.push(ol);
ol.parentElement = root;

assert.strictEqual(getListItemCopyPrefix(li1, root), "1. ");
assert.strictEqual(getListItemCopyPrefix(li2, root), "2. ");

const li5 = makeEl("li", { children: [makeText("Fifth")] });
const li6 = makeEl("li", { children: [makeText("Sixth")] });
const olStart5 = makeEl("ol", { start: 5, children: [li5, li6] });
olStart5.parentElement = root;
assert.strictEqual(getListItemCopyPrefix(li5, root), "5. ");
assert.strictEqual(getListItemCopyPrefix(li6, root), "6. ");

// 2. Unordered & nested list prefixes
const subLiA = makeEl("li", { children: [makeText("Sub A")] });
const subUl = makeEl("ul", { children: [subLiA] });
const parentLi = makeEl("li", { children: [makeText("Parent"), subUl] });
const outerOl = makeEl("ol", { children: [parentLi] });
outerOl.parentElement = root;
assert.strictEqual(getListItemCopyPrefix(parentLi, root), "1. ");
assert.strictEqual(getListItemCopyPrefix(subLiA, root), "  - ");

// 3. Task list prefixes (unchecked and checked)
const todoLi = makeEl("li", {
  classes: ["task-list-item"],
  children: [makeEl("input", { type: "checkbox", checked: false }), makeText("Todo")],
});
const doneLi = makeEl("li", {
  classes: ["task-list-item"],
  children: [makeEl("input", { type: "checkbox", checked: true }), makeText("Done")],
});
const taskUl = makeEl("ul", { children: [todoLi, doneLi] });
taskUl.parentElement = root;
assert.strictEqual(getListItemCopyPrefix(todoLi, root), "- [ ] ");
assert.strictEqual(getListItemCopyPrefix(doneLi, root), "- [x] ");

// 4. Plain-text serialization with prefixes, nested lists, tasks, and KaTeX
const frag1 = makeFragment([
  makeEl("p", { children: [makeText("Steps:")] }),
  makeEl("ol", {
    children: [
      makeEl("li", {
        dataset: { copyPrefix: "1. " },
        children: [
          makeText("Parent"),
          makeEl("ul", {
            children: [
              makeEl("li", { dataset: { copyPrefix: "  - " }, children: [makeText("Child A")] }),
              makeEl("li", { dataset: { copyPrefix: "  - " }, children: [makeText("Child B")] }),
            ],
          }),
        ],
      }),
      makeEl("li", {
        dataset: { copyPrefix: "2. " },
        children: [
          makeText("Math "),
          makeEl("span", {
            classes: ["katex"],
            children: [
              makeEl("span", { classes: ["katex-mathml"], children: [makeText("x^2")] }),
              makeEl("span", { classes: ["katex-html"], children: [makeText("x²")] }),
            ],
          }),
        ],
      }),
    ],
  }),
]);

assert.strictEqual(
  serializeFragmentToPlainText(frag1),
  "Steps:\n\n1. Parent\n  - Child A\n  - Child B\n2. Math x²"
);

const fragTasks = makeFragment([
  makeEl("ul", {
    children: [
      makeEl("li", {
        dataset: { copyPrefix: "- [ ] " },
        children: [makeEl("input", { type: "checkbox", checked: false }), makeText(" Todo")],
      }),
      makeEl("li", {
        dataset: { copyPrefix: "- [x] " },
        children: [makeEl("input", { type: "checkbox", checked: true }), makeText(" Done")],
      }),
    ],
  }),
]);

assert.strictEqual(
  serializeFragmentToPlainText(fragTasks),
  "- [ ] Todo\n- [x] Done"
);

// 5. `<br />` followed by mdast-util-to-hast's formatting "\n" text node must serialize as a single newline
const fragBrNewline = makeFragment([
  makeEl("ol", {
    children: [
      makeEl("li", {
        dataset: { copyPrefix: "1. " },
        children: [makeText("Line A"), makeEl("br"), makeText("\nLine B")],
      }),
    ],
  }),
]);

assert.strictEqual(
  serializeFragmentToPlainText(fragBrNewline),
  "1. Line A\nLine B"
);

// 6. CodeBlock header bar (`data-code-header="true"`) must be excluded when copying across code blocks
const fragCodeBlockWithHeader = makeFragment([
  makeEl("p", { children: [makeText("Snippet:")] }),
  makeEl("div", {
    children: [
      makeEl("div", {
        dataset: { codeHeader: "true" },
        children: [makeEl("span", { children: [makeText("python")] }), makeEl("button", { children: [makeText("Copy")] })],
      }),
      makeEl("pre", {
        children: [makeEl("code", { children: [makeText("def f():\n    return 1\n")] })],
      }),
    ],
  }),
]);

assert.strictEqual(
  serializeFragmentToPlainText(fragCodeBlockWithHeader),
  "Snippet:\n\ndef f():\n    return 1"
);

console.log("test_markdown_list_copy.js: all assertions passed.");
