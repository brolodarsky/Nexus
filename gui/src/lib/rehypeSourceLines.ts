/**
 * rehypeSourceLines.ts — Rehype AST plugin that annotates top-level and nested Markdown block
 * elements with their original 1-based source line numbers (`data-source-line`).
 *
 * Why this runs in Rehype (after remark-parse -> remark-rehype):
 * `remark-rehype` preserves `node.position.start.line` on generated HAST elements (`h1`–`h6`, `p`,
 * `li`, `blockquote`, `pre`, `table`). Annotating at the HAST level lets `<MarkdownMessage />`
 * display a subtle source-line gutter in Preview mode that matches the exact line numbers shown
 * in Raw mode (once `lineOffset` accounts for collapsed YAML frontmatter lines).
 */

// HastPosition: Positional metadata attached by `remark-parse` and forwarded by `remark-rehype`
interface HastPosition {
  start?: {
    line?: number;
    column?: number;
  };
}

// HastElement: Structural subset of a HAST element node needed for DFS annotation
interface HastElement {
  type: "element";
  tagName: string;
  properties?: Record<string, unknown>;
  position?: HastPosition;
  children?: HastNode[];
}

// HastNode: Union representing either a typed HAST element or a generic container/leaf node (root, text, etc.)
type HastNode = HastElement | { type: string; children?: HastNode[]; position?: HastPosition };

// RehypeSourceLinesOptions: Configuration accepted by `rehypeSourceLines`
// - lineOffset: number of lines stripped before the Markdown body (e.g. `bodyStartLine - 1` for YAML frontmatter)
export interface RehypeSourceLinesOptions {
  lineOffset?: number;
}

// ANNOTATED_BLOCK_TAGS: Block-level HAST tags that receive a `data-source-line` gutter badge.
// Intentionally excludes `hr` (void element without ::before support across browsers) and `tr`
// (nested inside `overflow-x-auto` table wrappers where negative-left gutter badges clip).
const ANNOTATED_BLOCK_TAGS = new Set([
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
  "p",
  "li",
  "blockquote",
  "pre",
  "table",
]);

/**
 * rehypeSourceLines — Unified/Rehype plugin factory that walks the HAST tree in pre-order DFS
 * and sets `data-source-line` on each block element using `node.position.start.line + lineOffset`.
 *
 * Deduplication rule (`seenLines`):
 * Container elements like `<li>` or `<blockquote>` often share the exact same `start.line` as their
 * first child `<p>`. Tracking `seenLines` during pre-order traversal ensures only one line badge
 * renders for that line while still annotating subsequent paragraphs on later lines inside the same block.
 *
 * @param options - Optional `{ lineOffset }` (defaults to `0`).
 * @returns Unified transformer function `(tree: unknown) => void` that mutates `tree` in-place.
 */
export function rehypeSourceLines(options?: RehypeSourceLinesOptions) {
  // Default `lineOffset` to 0 when the caller renders standalone Markdown without frontmatter
  const lineOffset = options?.lineOffset ?? 0;

  return (tree: unknown): void => {
    if (!tree || typeof tree !== "object") return;

    // Track 1-based adjusted source lines already claimed so nested blocks don't emit overlapping badges
    const seenLines = new Set<number>();

    const walk = (node: HastNode): void => {
      if (node.type === "element") {
        const el = node as HastElement;
        const startLine = el.position?.start?.line;

        if (ANNOTATED_BLOCK_TAGS.has(el.tagName) && typeof startLine === "number" && startLine > 0) {
          const adjustedLine = startLine + lineOffset;
          if (!seenLines.has(adjustedLine)) {
            seenLines.add(adjustedLine);
            if (!el.properties) {
              el.properties = {};
            }
            el.properties["data-source-line"] = String(adjustedLine);
          }
        }
      }

      if (Array.isArray(node.children)) {
        for (const child of node.children) {
          walk(child);
        }
      }
    };

    walk(tree as HastNode);
  };
}
