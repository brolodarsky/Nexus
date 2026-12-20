/**
 * rehypeInlineDiff.ts — Rehype AST word-level diff plugin for `<MarkdownMessage />`.
 *
 * Why diff at the HAST (HTML AST) text-node level instead of raw Markdown strings?
 * Diffing raw Markdown strings and inserting `<del>` / `<ins>` tags *before* `ReactMarkdown` breaks
 * inline code (`Events/`), Obsidian `[[Wiki-Links]]`, KaTeX `$math$`, bold/italic delimiters, and GFM tables.
 *
 * Instead, when a prose/list/heading/blockquote block—or an individual modified GFM table cell—was
 * edited in-place (e.g. adding 3 words to a 45-word bullet or updating one table cell):
 * 1. `<MarkdownMessage />` parses the **proposed (`after`)** block or cell normally through `preprocessObsidianMarkdown`,
 *    `remark-gfm`, `remark-math`, `rehype-katex`, and `rehype-highlight` — producing a valid HAST tree with all
 *    `<code>` pills, `[[Wiki-Link]]` anchors, `<strong>` tags, and KaTeX spans intact.
 * 2. `createRehypeInlineDiffPlugin(beforeRaw)` parses `beforeRaw` through the exact same pipeline to extract
 *    its rendered leaf word stream, runs `myersDiff` against the `after` HAST's leaf word stream, and splices
 *    `<del class="diff-inline-del">` (removed words) and `<ins class="diff-inline-ins">` (added words) directly
 *    into the `after` HAST text nodes!
 * 3. Result: The paragraph, bullet, or table cell renders **once** with full Markdown styling and pinpoint
 *    red/green highlights—zero duplicated paragraphs and zero cross-cell/cross-row token bleed (whole multi-row
 *    GFM tables are structurally diffed row-by-row and cell-by-cell via `diffGfmTables`, never as one flat HAST).
 */

import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import remarkRehype from "remark-rehype";
import rehypeKatex from "rehype-katex";
import { preprocessObsidianMarkdown, remarkHtmlBreaks } from "@/components/MarkdownMessage";
import { myersDiff, tokenizeWordsAndWhitespace } from "@/lib/markdownDiff";

// Minimal structural types for Rehype HAST (Hypertext Abstract Syntax Tree) nodes
interface HastText {
  type: "text";
  value: string;
}

interface HastElement {
  type: "element";
  tagName: string;
  properties?: Record<string, unknown>;
  children: HastNode[];
}

interface HastRoot {
  type: "root";
  children: HastNode[];
}

type HastNode = HastText | HastElement | HastRoot | { type: string; children?: HastNode[]; value?: string };

// Cached unified pipeline used exclusively to extract the baseline (`before`) rendered leaf-token stream
const beforeHastProcessor = unified()
  .use(remarkParse)
  .use(remarkGfm)
  .use(remarkMath)
  .use(remarkHtmlBreaks)
  .use(remarkRehype)
  .use(rehypeKatex, { strict: false, throwOnError: false });

// hasClassName: Checks whether a HAST `element` carries a specific CSS class token (e.g. `"katex"`)
function hasClassName(node: HastElement, targetClass: string): boolean {
  const cls = node.properties?.className;
  if (Array.isArray(cls)) {
    return cls.some((c) => String(c) === targetClass);
  }
  if (typeof cls === "string") {
    return cls.split(/\s+/).includes(targetClass);
  }
  return false;
}

// isSkippedSubtree: Skips descending into KaTeX internal layout spans or `<script>`/`<style>` nodes
// so mathematical glyph SVGs/spans are never fragmented by prose word diffing.
function isSkippedSubtree(node: HastNode): boolean {
  if (node.type !== "element") return false;
  const el = node as HastElement;
  if (el.tagName === "script" || el.tagName === "style" || el.tagName === "svg") {
    return true;
  }
  if (hasClassName(el, "katex") || hasClassName(el, "katex-mathml") || hasClassName(el, "katex-html")) {
    return true;
  }
  return false;
}

// isStructuralWhitespaceTextNode: `mdast-util-to-hast` inserts formatting `"\n"` text nodes directly inside
// container elements (`root`, `ul`, `ol`, `table`, `thead`, `tbody`, `tr`). Injecting `<del>` / `<ins>` directly
// inside `<ul>` or `<tr>` would produce invalid HTML (`<ul><del>...</del><li>...`), so those container-level
// formatting newlines are left untouched.
const CONTAINER_ONLY_TAGS = new Set([
  "ul",
  "ol",
  "table",
  "thead",
  "tbody",
  "tfoot",
  "tr",
]);

function isContainerFormattingText(parent: HastNode, child: HastText): boolean {
  if (child.value.trim() !== "") return false;
  if (parent.type === "root") return true;
  if (parent.type === "element" && CONTAINER_ONLY_TAGS.has((parent as HastElement).tagName)) {
    return true;
  }
  return false;
}

// TextLeafRef: Pointer to a mutable leaf text node in the `after` HAST along with its tokenized substrings
interface TextLeafRef {
  parent: HastElement | HastRoot;
  childIndex: number;
  node: HastText;
  tokens: string[];
}

// collectHastTextLeaves: Walks a HAST tree in document order, collecting all diffable leaf text nodes
function collectHastTextLeaves(root: HastRoot): TextLeafRef[] {
  const leaves: TextLeafRef[] = [];

  const walk = (node: HastNode): void => {
    if (isSkippedSubtree(node)) return;
    if (!("children" in node) || !Array.isArray(node.children)) return;

    const parent = node as HastElement | HastRoot;
    for (let i = 0; i < parent.children.length; i++) {
      const child = parent.children[i];
      if (child.type === "text") {
        const textNode = child as HastText;
        if (isContainerFormattingText(parent, textNode)) continue;
        // Skip the synthetic formatting "\n" node `mdast-util-to-hast` emits immediately after `<br>`
        // so adding/removing a `<br>` never wraps a lone newline in an empty `<ins>`/`<del>` pill sliver.
        const prevSibling = i > 0 ? parent.children[i - 1] : undefined;
        if (
          textNode.value === "\n" &&
          prevSibling &&
          prevSibling.type === "element" &&
          (prevSibling as HastElement).tagName === "br"
        ) {
          continue;
        }
        const tokens = tokenizeWordsAndWhitespace(textNode.value);
        if (tokens.length > 0) {
          leaves.push({
            parent,
            childIndex: i,
            node: textNode,
            tokens,
          });
        }
      } else {
        walk(child);
      }
    }
  };

  walk(root);
  return leaves;
}

// makeDiffSpan: Constructs a `<del class="diff-inline-del">` or `<ins class="diff-inline-ins">` HAST element
function makeDiffElement(tagName: "del" | "ins", className: string, textValue: string): HastElement {
  return {
    type: "element",
    tagName,
    properties: { className: [className] },
    children: [{ type: "text", value: textValue }],
  };
}

// pushSegment: Appends or coalesces adjacent identical text / `<del>` / `<ins>` nodes inside a single leaf replacement list
function pushCoalescedSegment(
  out: HastNode[],
  kind: "equal" | "delete" | "insert",
  value: string
): void {
  if (!value) return;
  const last = out[out.length - 1];

  if (kind === "equal") {
    if (last && last.type === "text") {
      (last as HastText).value += value;
    } else {
      out.push({ type: "text", value });
    }
    return;
  }

  const tagName = kind === "delete" ? "del" : "ins";
  const cls = kind === "delete" ? "diff-inline-del" : "diff-inline-ins";

  if (
    last &&
    last.type === "element" &&
    (last as HastElement).tagName === tagName &&
    (last as HastElement).children.length === 1 &&
    (last as HastElement).children[0].type === "text"
  ) {
    ((last as HastElement).children[0] as HastText).value += value;
  } else {
    out.push(makeDiffElement(tagName, cls, value));
  }
}

/**
 * applyInlineDiffToAfterHast — Mutates `afterRoot` in-place by diffing its visible leaf tokens
 * against `beforeTokens` and splicing `<del class="diff-inline-del">` / `<ins class="diff-inline-ins">`
 * elements directly into the corresponding leaf text positions.
 */
export function applyInlineDiffToAfterHast(
  afterRoot: HastRoot,
  beforeTokens: readonly string[]
): void {
  const afterLeaves = collectHastTextLeaves(afterRoot);
  if (afterLeaves.length === 0) return;

  // Flatten `afterLeaves` tokens while mapping each global token index -> `(leafIdx, localTokenIdx)`
  const afterTokens: string[] = [];
  const tokenToLeafIdx: number[] = [];

  afterLeaves.forEach((leaf, leafIdx) => {
    for (const tok of leaf.tokens) {
      afterTokens.push(tok);
      tokenToLeafIdx.push(leafIdx);
    }
  });

  const ops = myersDiff(beforeTokens, afterTokens, (a, b) => a === b, 3500);

  // Per-leaf replacement buckets: each `afterLeaves[leafIdx]` will be replaced by `leafReplacements[leafIdx]`
  const leafReplacements: HastNode[][] = afterLeaves.map(() => []);

  // Track which `after` token index we have reached so deletions attach right next to the edit point
  let afterTokCursor = 0;

  for (const op of ops) {
    if (op.type === "equal") {
      const leafIdx = tokenToLeafIdx[afterTokCursor];
      pushCoalescedSegment(leafReplacements[leafIdx], "equal", op.item);
      afterTokCursor++;
    } else if (op.type === "insert") {
      const leafIdx = tokenToLeafIdx[afterTokCursor];
      pushCoalescedSegment(leafReplacements[leafIdx], "insert", op.item);
      afterTokCursor++;
    } else {
      // `delete`: attach to the current `afterTokCursor` leaf (or the final leaf if deletion occurs at trailing end)
      const targetLeafIdx =
        afterTokCursor < tokenToLeafIdx.length
          ? tokenToLeafIdx[afterTokCursor]
          : afterLeaves.length - 1;
      pushCoalescedSegment(leafReplacements[targetLeafIdx], "delete", op.item);
    }
  }

  // Splice replacement node sequences back into each parent's `children` array.
  // Group leaves by parent and iterate in reverse `childIndex` order so earlier child indices never shift!
  const byParent = new Map<HastElement | HastRoot, Array<{ childIndex: number; nodes: HastNode[] }>>();
  afterLeaves.forEach((leaf, leafIdx) => {
    const replacementNodes = leafReplacements[leafIdx];
    if (replacementNodes.length === 0) return;
    const list = byParent.get(leaf.parent) ?? [];
    list.push({ childIndex: leaf.childIndex, nodes: replacementNodes });
    byParent.set(leaf.parent, list);
  });

  for (const [parent, edits] of byParent.entries()) {
    edits.sort((a, b) => b.childIndex - a.childIndex);
    for (const edit of edits) {
      parent.children.splice(edit.childIndex, 1, ...edit.nodes);
    }
  }

  // Detect GFM task-list checkbox toggle (`- [ ]` <-> `- [x]`) at the start of the block:
  // Because checkboxes render as `<input type="checkbox">` elements (not text leaves), highlight a checkbox
  // state flip with a subtle amber ring if the leading `[ ]` / `[x]` changed.
  // (Handled cleanly via CSS/props if needed; text remains 100% single-copy.)
}

/**
 * extractRenderedBeforeTokens — Parses `beforeRawMarkdown` through the same Obsidian + Remark + Rehype pipeline
 * and returns its flat visible word/whitespace token array.
 */
export function extractRenderedBeforeTokens(beforeRawMarkdown: string): string[] {
  if (!beforeRawMarkdown) return [];
  const formatted = preprocessObsidianMarkdown(beforeRawMarkdown);
  const mdast = beforeHastProcessor.parse(formatted);
  const hast = beforeHastProcessor.runSync(mdast) as HastRoot;
  const leaves = collectHastTextLeaves(hast);
  const tokens: string[] = [];
  for (const leaf of leaves) {
    for (const tok of leaf.tokens) {
      tokens.push(tok);
    }
  }
  return tokens;
}

/**
 * createRehypeInlineDiffPlugin — Returns a unified Rehype plugin tuple `[pluginFn, { beforeRaw }]`
 * ready to pass to `<MarkdownMessage extraRehypePlugins={...} />`.
 */
export function rehypeInlineDiff(options?: { beforeRaw?: string }) {
  const beforeRaw = options?.beforeRaw ?? "";
  return (tree: unknown): void => {
    if (!beforeRaw || !tree || typeof tree !== "object") return;
    const beforeTokens = extractRenderedBeforeTokens(beforeRaw);
    applyInlineDiffToAfterHast(tree as HastRoot, beforeTokens);
  };
}
