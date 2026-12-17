/**
 * markdownDiff.ts — Pure, zero-dependency Markdown block & YAML frontmatter diff engine.
 *
 * Why block + AST-level diffing?
 * 1. Separates YAML frontmatter from the Markdown body (`splitNoteFrontmatter`) and diffs
 *    structured frontmatter properties key-by-key — including **item-by-item list diffing**
 *    for multi-rule arrays like `instructions:`, `tags:`, and `aliases:` (so adding or editing
 *    1 rule in an 8-rule `instructions:` list never repeats the 7 untouched rules!).
 * 2. Segments the Markdown body into atomic, self-contained Markdown blocks (headings, fenced code/math,
 *    tables, blockquotes/callouts, individual list items with nested continuations, horizontal rules,
 *    and paragraphs) that each parse cleanly in isolation through `<MarkdownMessage />`.
 * 3. Runs Myers O((N+M)D) shortest-edit-script diffing over block fingerprints to produce a unified
 *    stream of `unchanged` and `change` hunks, then **pairs similar removed/added blocks** inside each
 *    change hunk (`pairChangeHunkItems`) so slightly edited bullets/paragraphs render **once** as a
 *    single inline-diffed block rather than repeating 95% identical text twice.
 */

import { splitNoteFrontmatter, parseYamlFrontmatter } from "@/components/NoteFrontmatter";

// MarkdownBlockKind: Structural classification of a standalone Markdown block.
export type MarkdownBlockKind =
  | "heading"
  | "code"
  | "math"
  | "blockquote"
  | "table"
  | "list_item"
  | "hr"
  | "paragraph";

// MarkdownBlock: A single renderable Markdown unit with 1-indexed source line coordinates.
// - raw: exact Markdown substring passed to `<MarkdownMessage content={block.raw} />`
// - normalized: whitespace-trimmed fingerprint used for equality comparison during Myers diffing
// - startLine / endLine: 1-indexed line span within the full file (accounting for YAML frontmatter lines)
export interface MarkdownBlock {
  kind: MarkdownBlockKind;
  raw: string;
  normalized: string;
  startLine: number;
  endLine: number;
}

// DiffOp: Raw edit operation emitted by the generic Myers shortest-edit-script algorithm.
// `<T>` is a generic type parameter representing the sequence item being compared (e.g. `MarkdownBlock` or `string` token).
export interface DiffOp<T> {
  type: "equal" | "delete" | "insert";
  item: T;
}

// ChangeHunkItem: Fine-grained row inside a `change` hunk after similarity pairing.
// - "modified": a `removed` block and an `added` block that share high token overlap (e.g. appending 3 words to a bullet);
//   rendered ONCE in-place with inline `<del>` / `<ins>` highlights instead of repeating the whole paragraph twice.
// - "removed": a purely deleted block (`−`)
// - "added": a purely inserted block (`+`)
export type ChangeHunkItem =
  | {
      type: "modified";
      before: MarkdownBlock;
      after: MarkdownBlock;
      similarity: number;
    }
  | {
      type: "removed";
      block: MarkdownBlock;
    }
  | {
      type: "added";
      block: MarkdownBlock;
    };

// MarkdownDiffChunk: Contiguous unified-diff segment grouping adjacent deletions and insertions into a single hunk.
// - "unchanged": contiguous run of identical blocks (candidates for context folding when long)
// - "change": contiguous modification hunk containing both raw `removed`/`added` arrays and paired `items`
export type MarkdownDiffChunk =
  | {
      id: string;
      type: "unchanged";
      blocks: MarkdownBlock[];
    }
  | {
      id: string;
      type: "change";
      removed: MarkdownBlock[];
      added: MarkdownBlock[];
      items: ChangeHunkItem[];
    };

// DisplayDiffSegment: Visual segment after folding long unchanged runs into expandable context dividers.
export type DisplayDiffSegment =
  | {
      id: string;
      type: "unchanged";
      blocks: MarkdownBlock[];
    }
  | {
      id: string;
      type: "collapsed";
      chunkId: string;
      blocks: MarkdownBlock[];
      hiddenCount: number;
      startLine: number;
      endLine: number;
    }
  | {
      id: string;
      type: "change";
      removed: MarkdownBlock[];
      added: MarkdownBlock[];
      items: ChangeHunkItem[];
    };

// FrontmatterListItemDiff: Item-level comparison entry inside YAML array fields (`instructions:`, `tags:`, `aliases:`).
// Eliminates repeating all unchanged array elements when a single list entry is added, removed, or tweaked.
export type FrontmatterListItemDiff =
  | {
      status: "unchanged";
      value: string;
    }
  | {
      status: "added";
      value: string;
    }
  | {
      status: "removed";
      value: string;
    }
  | {
      status: "modified";
      beforeValue: string;
      afterValue: string;
      tokens: WordDiffToken[];
    };

// FrontmatterFieldDiff: Key-level comparison entry for Obsidian YAML frontmatter (`--- ... ---`).
// - `listDiffs`: populated when the YAML property is an array (e.g. `instructions:`), enabling surgical per-item rendering
// - `scalarTokens`: populated when a scalar string property is modified, enabling inline word-level `<del>`/`<ins>`
export interface FrontmatterFieldDiff {
  key: string;
  status: "unchanged" | "added" | "removed" | "modified";
  beforeText: string | null;
  afterText: string | null;
  listDiffs?: FrontmatterListItemDiff[];
  scalarTokens?: WordDiffToken[];
}

// WordDiffToken: Word/whitespace token used for inline character/word change highlighting.
export interface WordDiffToken {
  type: "equal" | "delete" | "insert";
  value: string;
}

// MarkdownDocumentDiff: Complete diff model returned by `computeMarkdownDocumentDiff()`.
export interface MarkdownDocumentDiff {
  frontmatterChanged: boolean;
  hasAnyFrontmatter: boolean;
  originalFrontmatterRaw: string | null;
  proposedFrontmatterRaw: string | null;
  frontmatterDiffs: FrontmatterFieldDiff[];
  chunks: MarkdownDiffChunk[];
  stats: {
    addedBlocks: number;
    removedBlocks: number;
    modifiedBlocks: number;
    unchangedBlocks: number;
    addedLines: number;
    removedLines: number;
    changeHunks: number;
  };
  identical: boolean;
}

// ── GFM Table Row & Cell Diff Types ──────────────────────────────────────────

// GfmTableAlignment: Column text-alignment parsed from GFM delimiter rows (`:---`, `:---:`, `---:`).
export type GfmTableAlignment = "left" | "center" | "right" | null;

// ParsedGfmTableRow: Single body row inside a GFM table with 1-indexed file line coordinate.
export interface ParsedGfmTableRow {
  raw: string;                   // Exact raw Markdown line for this table row
  cells: string[];               // Trimmed cell Markdown strings with `\|` unescaped to `|`
  normalized: string;            // `\u241f`-joined whitespace-collapsed fingerprint for row equality checks
  lineNumber: number;            // 1-indexed source line number within the full note
}

// ParsedGfmTable: Structured representation of a GFM table block (header, delimiter alignments, and body rows).
export interface ParsedGfmTable {
  headerRaw: string;             // Raw Markdown header line
  headerCells: string[];         // Parsed header cell strings
  headerLine: number;            // 1-indexed source line of the header row
  delimiterRaw: string;          // Raw Markdown `| --- |` separator line
  alignments: GfmTableAlignment[]; // Per-column alignment metadata
  rows: ParsedGfmTableRow[];     // Ordered body rows following the delimiter line
}

// TableCellDiff: Column-scoped comparison between the before/after Markdown strings of a single cell.
export interface TableCellDiff {
  columnIndex: number;           // 0-based column index
  status: "unchanged" | "added" | "removed" | "modified";
  beforeMarkdown: string;        // Baseline cell Markdown (empty string if column added)
  afterMarkdown: string;         // Proposed cell Markdown (empty string if column removed)
}

// TableRowDiff: Discriminated union describing row-level diff status inside a modified GFM table.
export type TableRowDiff =
  | {
      status: "unchanged";
      row: ParsedGfmTableRow;
    }
  | {
      status: "removed";
      row: ParsedGfmTableRow;
    }
  | {
      status: "added";
      row: ParsedGfmTableRow;
    }
  | {
      status: "modified";
      before: ParsedGfmTableRow;
      after: ParsedGfmTableRow;
      similarity: number;
      cells: TableCellDiff[];
      markerKind: DiffMarkerKind;
    };

// TableDiffDisplaySegment: Row stream after folding long runs of untouched rows in large tracker tables.
export type TableDiffDisplaySegment =
  | {
      id: string;
      type: "row";
      rowDiff: TableRowDiff;
    }
  | {
      id: string;
      type: "collapsed_rows";
      segmentIndex: number;
      rows: ParsedGfmTableRow[];
      hiddenCount: number;
      startLine: number;
      endLine: number;
    };

// GfmTableDiff: Complete row-by-row and cell-by-cell diff model for two paired GFM table blocks.
export interface GfmTableDiff {
  beforeTable: ParsedGfmTable;
  afterTable: ParsedGfmTable;
  columnCount: number;
  headerChanged: boolean;
  headerCells: TableCellDiff[];
  alignments: GfmTableAlignment[];
  rows: TableRowDiff[];
  stats: {
    addedRows: number;
    removedRows: number;
    modifiedRows: number;
    unchangedRows: number;
  };
}

// ── Pattern Matchers for Block Segmentation ──────────────────────────────────

// Matches opening fenced code block (` ```lang ` or ` ~~~lang `) with optional up-to-3 leading spaces
const FENCE_OPEN_RE = /^[ ]{0,3}(`{3,}|~{3,})/;
// Matches multi-line display math fence (`$$`) on its own line (or opening a multi-line `$$` block)
const MATH_BLOCK_OPEN_RE = /^[ ]{0,3}\$\$\s*$/;
// Matches ATX headings (`# H1` through `###### H6`)
const HEADING_RE = /^[ ]{0,3}#{1,6}(?:\s+|$)/;
// Matches thematic horizontal rules (`---`, `***`, `___`) when not acting as Setext underlines
const HR_RE = /^[ ]{0,3}(?:-\s*){3,}$|^[ ]{0,3}(?:\*\s*){3,}$|^[ ]{0,3}(?:_\s*){3,}$/;
// Matches blockquote or Obsidian callout lines (`> ...` or `> [!NOTE]`)
const BLOCKQUOTE_RE = /^[ ]{0,3}>/;
// Matches unordered (`- `, `* `, `+ `) or ordered (`1. `, `1) `) list markers, capturing leading indentation
const LIST_ITEM_RE = /^([ \t]*)(?:[-*+]|\d+[.)])\s+/;
// Matches GFM table separator rows (`| --- | :---: | --- |` or `--- | ---`)
const TABLE_DELIMITER_RE =
  /^[ ]{0,3}\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/;

// countBodyStartLine: Counts how many newline-delimited lines precede `markdownBody` in `cleanContent`
// so block `startLine` / `endLine` numbers align with actual file line numbers in Monaco/Obsidian.
function countBodyStartLine(cleanContent: string, markdownBody: string): number {
  if (!cleanContent || !markdownBody) return 1;
  const prefixLen = cleanContent.length - markdownBody.length;
  if (prefixLen <= 0) return 1;
  const prefix = cleanContent.slice(0, prefixLen);
  let lines = 1;
  for (let i = 0; i < prefix.length; i++) {
    if (prefix[i] === "\n") lines++;
  }
  return lines;
}

// isTableStart: True when `lines[idx]` is a GFM table header row immediately followed by a `| --- |` delimiter row.
function isTableStart(lines: string[], idx: number): boolean {
  if (idx + 1 >= lines.length) return false;
  const header = lines[idx];
  const delimiter = lines[idx + 1];
  return header.includes("|") && TABLE_DELIMITER_RE.test(delimiter);
}

// normalizeBlockText: Produces a canonical string fingerprint for comparing two MarkdownBlocks.
function normalizeBlockText(raw: string): string {
  return raw
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((line) => line.replace(/[ \t]+$/, ""))
    .join("\n")
    .trim();
}

// indentWidth: Counts visual indentation columns (treating `\t` as 2 spaces) to detect nested list continuations.
function indentWidth(whitespace: string): number {
  let cols = 0;
  for (let i = 0; i < whitespace.length; i++) {
    cols += whitespace[i] === "\t" ? 2 : 1;
  }
  return cols;
}

/**
 * splitMarkdownIntoBlocks — Segments a Markdown body into atomic, self-contained blocks.
 *
 * Design invariant: Every returned `block.raw` must render identically in `<MarkdownMessage />`
 * without losing syntax context (closing code fences stay attached to opening fences; entire GFM
 * tables stay intact so column headers align; individual top-level list bullets stay separate so
 * editing 1 bullet in a 30-item task list highlights ONLY that bullet while keeping its indented
 * sub-bullets attached).
 */
export function splitMarkdownIntoBlocks(
  markdownBody: string,
  baseLineNumber = 1
): MarkdownBlock[] {
  if (!markdownBody || !markdownBody.trim()) return [];

  const normalizedBody = markdownBody.replace(/\r\n/g, "\n");
  const lines = normalizedBody.split("\n");
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  const pushBlock = (kind: MarkdownBlockKind, sliceStart: number, sliceEndExclusive: number) => {
    let s = sliceStart;
    let e = sliceEndExclusive;
    while (s < e && lines[s].trim() === "") s++;
    while (e > s && lines[e - 1].trim() === "") e--;
    if (s >= e) return;
    const raw = lines.slice(s, e).join("\n");
    blocks.push({
      kind,
      raw,
      normalized: normalizeBlockText(raw),
      startLine: baseLineNumber + s,
      endLine: baseLineNumber + e - 1,
    });
  };

  while (i < lines.length) {
    const line = lines[i];

    if (line.trim() === "") {
      i++;
      continue;
    }

    // 1. Fenced code block (` ``` ` or ` ~~~ `)
    const fenceMatch = line.match(FENCE_OPEN_RE);
    if (fenceMatch) {
      const marker = fenceMatch[1];
      const fenceChar = marker[0];
      const minLen = marker.length;
      const closeRe = new RegExp(`^[ ]{0,3}${fenceChar}{${minLen},}[ \\t]*$`);
      const start = i;
      i++;
      while (i < lines.length && !closeRe.test(lines[i])) {
        i++;
      }
      if (i < lines.length) i++;
      pushBlock("code", start, i);
      continue;
    }

    // 2. Multi-line display math block (`$$`)
    const trimmed = line.trim();
    if (
      MATH_BLOCK_OPEN_RE.test(line) ||
      (trimmed.startsWith("$$") && !(trimmed.length > 4 && trimmed.endsWith("$$")))
    ) {
      const start = i;
      i++;
      while (i < lines.length) {
        if (lines[i].trim().endsWith("$$")) {
          i++;
          break;
        }
        i++;
      }
      pushBlock("math", start, i);
      continue;
    }

    // 3. Single-line display math (`$$ E = mc^2 $$`)
    if (trimmed.startsWith("$$") && trimmed.endsWith("$$") && trimmed.length >= 4) {
      pushBlock("math", i, i + 1);
      i++;
      continue;
    }

    // 4. ATX Heading (`#` .. `######`)
    if (HEADING_RE.test(line)) {
      pushBlock("heading", i, i + 1);
      i++;
      continue;
    }

    // 5. GFM Table
    if (isTableStart(lines, i)) {
      const start = i;
      i += 2;
      while (i < lines.length && lines[i].trim() !== "" && lines[i].includes("|")) {
        i++;
      }
      pushBlock("table", start, i);
      continue;
    }

    // 6. Blockquote / Obsidian Callout
    if (BLOCKQUOTE_RE.test(line)) {
      const start = i;
      i++;
      while (i < lines.length && BLOCKQUOTE_RE.test(lines[i])) {
        i++;
      }
      pushBlock("blockquote", start, i);
      continue;
    }

    // 7. Thematic Horizontal Rule (`---`, `***`, `___`)
    if (HR_RE.test(line)) {
      pushBlock("hr", i, i + 1);
      i++;
      continue;
    }

    // 8. List Item (`- `, `* `, `1. `)
    const listMatch = line.match(LIST_ITEM_RE);
    if (listMatch) {
      const baseIndent = indentWidth(listMatch[1]);
      const start = i;
      i++;

      while (i < lines.length) {
        const nextLine = lines[i];

        if (nextLine.trim() === "") {
          if (i + 1 < lines.length && lines[i + 1].trim() !== "") {
            const lookaheadIndentMatch = lines[i + 1].match(/^([ \t]*)/);
            const lookaheadIndent = indentWidth(lookaheadIndentMatch?.[1] ?? "");
            if (lookaheadIndent > baseIndent) {
              i++;
              continue;
            }
          }
          break;
        }

        const siblingMatch = nextLine.match(LIST_ITEM_RE);
        if (siblingMatch && indentWidth(siblingMatch[1]) <= baseIndent) {
          break;
        }

        const nextIndent = indentWidth(nextLine.match(/^([ \t]*)/)?.[1] ?? "");
        if (
          nextIndent <= baseIndent &&
          (HEADING_RE.test(nextLine) ||
            HR_RE.test(nextLine) ||
            BLOCKQUOTE_RE.test(nextLine) ||
            FENCE_OPEN_RE.test(nextLine) ||
            isTableStart(lines, i))
        ) {
          break;
        }

        const nestedFence = nextLine.trimStart().match(/^(`{3,}|~{3,})/);
        if (nestedFence) {
          const marker = nestedFence[1];
          const closeNestedRe = new RegExp(`^[ \\t]*${marker[0]}{${marker.length},}[ \\t]*$`);
          i++;
          while (i < lines.length && !closeNestedRe.test(lines[i])) {
            i++;
          }
          if (i < lines.length) i++;
          continue;
        }

        i++;
      }

      pushBlock("list_item", start, i);
      continue;
    }

    // 9. Standard Paragraph (or Setext heading)
    const start = i;
    i++;
    while (i < lines.length) {
      const nextLine = lines[i];
      if (nextLine.trim() === "") break;

      if (i === start + 1 && /^[ ]{0,3}(?:=+|-+)[ \t]*$/.test(nextLine)) {
        i++;
        pushBlock("heading", start, i);
        break;
      }

      if (
        FENCE_OPEN_RE.test(nextLine) ||
        MATH_BLOCK_OPEN_RE.test(nextLine) ||
        HEADING_RE.test(nextLine) ||
        HR_RE.test(nextLine) ||
        BLOCKQUOTE_RE.test(nextLine) ||
        LIST_ITEM_RE.test(nextLine) ||
        isTableStart(lines, i)
      ) {
        break;
      }
      i++;
    }
    if (blocks.length === 0 || blocks[blocks.length - 1].startLine !== baseLineNumber + start) {
      pushBlock("paragraph", start, i);
    }
  }

  return blocks;
}

// ── Myers Shortest-Edit-Script Diff Algorithm ────────────────────────────────

/**
 * myersDiff — Generic Myers O((N+M)D) shortest-edit-script diff over arbitrary arrays.
 */
export function myersDiff<T>(
  a: readonly T[],
  b: readonly T[],
  equals: (left: T, right: T) => boolean = (l, r) => l === r,
  maxEditDistance = 2500
): DiffOp<T>[] {
  const n = a.length;
  const m = b.length;

  if (n === 0 && m === 0) return [];
  if (n === 0) return b.map((item) => ({ type: "insert", item }));
  if (m === 0) return a.map((item) => ({ type: "delete", item }));

  let prefix = 0;
  while (prefix < n && prefix < m && equals(a[prefix], b[prefix])) {
    prefix++;
  }

  let suffix = 0;
  while (
    suffix < n - prefix &&
    suffix < m - prefix &&
    equals(a[n - 1 - suffix], b[m - 1 - suffix])
  ) {
    suffix++;
  }

  const prefixOps: DiffOp<T>[] = [];
  for (let idx = 0; idx < prefix; idx++) {
    prefixOps.push({ type: "equal", item: b[idx] });
  }

  const suffixOps: DiffOp<T>[] = [];
  for (let idx = m - suffix; idx < m; idx++) {
    suffixOps.push({ type: "equal", item: b[idx] });
  }

  const aMid = a.slice(prefix, n - suffix);
  const bMid = b.slice(prefix, m - suffix);
  const nMid = aMid.length;
  const mMid = bMid.length;

  if (nMid === 0 && mMid === 0) {
    return [...prefixOps, ...suffixOps];
  }
  if (nMid === 0) {
    return [
      ...prefixOps,
      ...bMid.map((item): DiffOp<T> => ({ type: "insert", item })),
      ...suffixOps,
    ];
  }
  if (mMid === 0) {
    return [
      ...prefixOps,
      ...aMid.map((item): DiffOp<T> => ({ type: "delete", item })),
      ...suffixOps,
    ];
  }

  const max = nMid + mMid;
  if (max > maxEditDistance) {
    return [
      ...prefixOps,
      ...aMid.map((item): DiffOp<T> => ({ type: "delete", item })),
      ...bMid.map((item): DiffOp<T> => ({ type: "insert", item })),
      ...suffixOps,
    ];
  }

  const size = 2 * max + 1;
  const offset = max;
  let v = new Int32Array(size);
  v.fill(-1);
  v[offset + 1] = 0;
  const trace: Int32Array[] = [];

  let foundD = -1;
  for (let d = 0; d <= max; d++) {
    trace.push(v.slice());
    const nextV = v.slice();

    for (let k = -d; k <= d; k += 2) {
      const kIdx = offset + k;
      let x: number;
      if (k === -d || (k !== d && v[kIdx - 1] < v[kIdx + 1])) {
        x = v[kIdx + 1];
      } else {
        x = v[kIdx - 1] + 1;
      }

      let y = x - k;
      while (x < nMid && y < mMid && equals(aMid[x], bMid[y])) {
        x++;
        y++;
      }

      nextV[kIdx] = x;
      if (x >= nMid && y >= mMid) {
        foundD = d;
        break;
      }
    }

    v = nextV;
    if (foundD !== -1) break;
  }

  const midOpsReversed: DiffOp<T>[] = [];
  let x = nMid;
  let y = mMid;

  for (let d = foundD; d > 0; d--) {
    const prevV = trace[d];
    const k = x - y;
    const kIdx = offset + k;

    let prevK: number;
    if (k === -d || (k !== d && prevV[kIdx - 1] < prevV[kIdx + 1])) {
      prevK = k + 1;
    } else {
      prevK = k - 1;
    }

    const prevX = prevV[offset + prevK];
    const prevY = prevX - prevK;

    while (x > prevX && y > prevY) {
      midOpsReversed.push({ type: "equal", item: bMid[y - 1] });
      x--;
      y--;
    }

    if (d > 0) {
      if (x === prevX) {
        midOpsReversed.push({ type: "insert", item: bMid[y - 1] });
        y--;
      } else {
        midOpsReversed.push({ type: "delete", item: aMid[x - 1] });
        x--;
      }
    }
  }

  while (x > 0 && y > 0) {
    midOpsReversed.push({ type: "equal", item: bMid[y - 1] });
    x--;
    y--;
  }

  midOpsReversed.reverse();
  return [...prefixOps, ...midOpsReversed, ...suffixOps];
}

// ── Tokenization, Similarity Pairing & Inline Word Diffing ───────────────────

// tokenizeWordsAndWhitespace: Splits text into word tokens, punctuation tokens, and whitespace runs
// so inline `<del>` / `<ins>` spans preserve exact spacing without fusing adjacent words.
export function tokenizeWordsAndWhitespace(text: string): string[] {
  return text.replace(/\r\n/g, "\n").match(/\s+|[\p{L}\p{N}_-]+|[^\s\p{L}\p{N}_-]+/gu) ?? [];
}

// extractSignificantWords: Extracts lowercase alphanumeric words (ignoring punctuation & list bullets)
// to measure Dice similarity between candidate `removed` and `added` blocks.
function extractSignificantWords(text: string): string[] {
  return text.toLowerCase().match(/[\p{L}\p{N}_]{2,}/gu) ?? [];
}

/**
 * computeTextSimilarity — Computes multiset Dice coefficient (`2 * |intersection| / (|A| + |B|)`)
 * over word tokens in `[0, 1]`. Fast O(N+M) pass used to decide whether a removed block and an added
 * block are an in-place edit of the same sentence/bullet (`>= threshold`) vs. an unrelated replacement.
 */
export function computeTextSimilarity(beforeText: string, afterText: string): number {
  const wordsA = extractSignificantWords(beforeText);
  const wordsB = extractSignificantWords(afterText);
  if (wordsA.length === 0 && wordsB.length === 0) {
    return beforeText.trim() === afterText.trim() ? 1 : 0;
  }
  if (wordsA.length === 0 || wordsB.length === 0) return 0;

  const countsA = new Map<string, number>();
  for (const w of wordsA) {
    countsA.set(w, (countsA.get(w) ?? 0) + 1);
  }

  let shared = 0;
  for (const w of wordsB) {
    const avail = countsA.get(w) ?? 0;
    if (avail > 0) {
      shared++;
      countsA.set(w, avail - 1);
    }
  }

  return (2 * shared) / (wordsA.length + wordsB.length);
}

/**
 * computeWordDiff — Tokenizes two strings on word/punctuation/whitespace boundaries
 * and produces merged inline `equal` / `delete` / `insert` runs.
 */
export function computeWordDiff(beforeText: string, afterText: string): WordDiffToken[] {
  const ops = myersDiff(
    tokenizeWordsAndWhitespace(beforeText),
    tokenizeWordsAndWhitespace(afterText),
    (a, b) => a === b,
    3000
  );
  const merged: WordDiffToken[] = [];

  for (const op of ops) {
    const prev = merged[merged.length - 1];
    if (prev && prev.type === op.type) {
      prev.value += op.item;
    } else {
      merged.push({ type: op.type, value: op.item });
    }
  }

  return merged;
}

// InlineDiffEligibility: Block kinds eligible to pair via `pairChangeHunkItems` inside a change hunk.
// Prose/list/heading/blockquote blocks use whole-block `rehypeInlineDiff`; `"table"` blocks remain pairable
// here so edited tables stay unified (`modified`), then render via row/cell-aware `diffGfmTables` rather
// than flat whole-table `rehypeInlineDiff` (which would collide tokens across adjacent rows and columns).
const INLINE_AST_DIFFABLE_KINDS = new Set<MarkdownBlockKind>([
  "paragraph",
  "list_item",
  "heading",
  "blockquote",
  "table",
]);

// Minimum word-overlap Dice similarity to fuse a `-` block and `+` block into a single inline-diffed block.
const BLOCK_PAIR_SIMILARITY_THRESHOLD = 0.38;

/**
 * pairChangeHunkItems — Monotonically pairs modified blocks inside a `−M / +N` change hunk
 * using dynamic programming (order-preserving maximum similarity matching).
 *
 * Example (from user screenshot 1):
 * - Removed (`-1 block`): `L39: - Goal: Preserve strong semantic memory... (e.g. routine meals, commuting time).`
 * - Added (`+2 blocks`):
 *   - `L39: - Goal: Preserve strong semantic memory... (e.g. routine meals, commuting time, routine physical trivia).`
 *   - `L40: - **Execution Signal Over Binary Checkmarks:** For substantive work blocks...`
 *
 * Instead of repeating the entire `Goal:` paragraph twice (`-` then `+`), DP pairs `Removed[0]` with `Added[0]`
 * (`similarity = 0.94` -> single `modified` inline-diff item highlighting only `, routine physical trivia`)
 * and emits `Added[1]` as a clean standalone `+` block!
 */
export function pairChangeHunkItems(
  removed: readonly MarkdownBlock[],
  added: readonly MarkdownBlock[],
  similarityThreshold = BLOCK_PAIR_SIMILARITY_THRESHOLD
): ChangeHunkItem[] {
  const R = removed.length;
  const A = added.length;

  if (R === 0) {
    return added.map((block): ChangeHunkItem => ({ type: "added", block }));
  }
  if (A === 0) {
    return removed.map((block): ChangeHunkItem => ({ type: "removed", block }));
  }

  // Precompute pairwise compatibility & Dice similarity matrix `sim[i][j]`
  const sim: number[][] = Array.from({ length: R }, () => new Array<number>(A).fill(-1));
  for (let i = 0; i < R; i++) {
    const rem = removed[i];
    if (!INLINE_AST_DIFFABLE_KINDS.has(rem.kind)) continue;
    for (let j = 0; j < A; j++) {
      const add = added[j];
      // Require matching structural kind (e.g. list_item <-> list_item, paragraph <-> paragraph)
      if (rem.kind !== add.kind) continue;
      const score = computeTextSimilarity(rem.raw, add.raw);
      if (score >= similarityThreshold) {
        sim[i][j] = score;
      }
    }
  }

  // Order-preserving DP: `dp[i][j]` = max total similarity achievable using suffixes `removed[i..]` and `added[j..]`
  const dp: number[][] = Array.from({ length: R + 1 }, () => new Array<number>(A + 1).fill(0));
  for (let i = R - 1; i >= 0; i--) {
    for (let j = A - 1; j >= 0; j--) {
      let best = Math.max(dp[i + 1][j], dp[i][j + 1]);
      if (sim[i][j] >= similarityThreshold) {
        best = Math.max(best, sim[i][j] + dp[i + 1][j + 1]);
      }
      dp[i][j] = best;
    }
  }

  // Reconstruct ordered stream of `removed`, `modified`, and `added` hunk items
  const items: ChangeHunkItem[] = [];
  let i = 0;
  let j = 0;
  while (i < R && j < A) {
    if (
      sim[i][j] >= similarityThreshold &&
      Math.abs(dp[i][j] - (sim[i][j] + dp[i + 1][j + 1])) < 1e-9
    ) {
      items.push({
        type: "modified",
        before: removed[i],
        after: added[j],
        similarity: sim[i][j],
      });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      items.push({ type: "removed", block: removed[i] });
      i++;
    } else {
      items.push({ type: "added", block: added[j] });
      j++;
    }
  }

  while (i < R) {
    items.push({ type: "removed", block: removed[i++] });
  }
  while (j < A) {
    items.push({ type: "added", block: added[j++] });
  }

  return items;
}

// ── Frontmatter Key & List-Item Diffing ──────────────────────────────────────

// formatYamlValue: Converts a parsed frontmatter value into a readable string fallback.
function formatYamlValue(val: unknown): string {
  if (val === undefined) return "";
  if (Array.isArray(val)) {
    if (val.length === 0) return "[]";
    return val.map((item) => String(item)).join(", ");
  }
  if (typeof val === "object" && val !== null) {
    return JSON.stringify(val);
  }
  return String(val);
}

/**
 * diffFrontmatterArray — Runs item-by-item Myers diffing + similarity pairing over YAML list values
 * (such as `instructions:`, `tags:`, and `aliases:`).
 *
 * Example (from user screenshot 2):
 * If `instructions:` has 8 rules and the agent adds 1 new rule (or tweaks 4 words in rule #2),
 * the 7 untouched rules are tagged `"unchanged"` (and collapsed behind `"Show 7 unchanged items"`),
 * while ONLY the new or modified rule is displayed!
 */
export function diffFrontmatterArray(
  beforeItems: readonly string[],
  afterItems: readonly string[],
  similarityThreshold = 0.42
): FrontmatterListItemDiff[] {
  const ops = myersDiff(beforeItems, afterItems, (a, b) => a.trim() === b.trim());
  const results: FrontmatterListItemDiff[] = [];

  // Process contiguous runs of delete/insert operations so modified rules get paired in-place
  let idx = 0;
  while (idx < ops.length) {
    const op = ops[idx];
    if (op.type === "equal") {
      results.push({ status: "unchanged", value: op.item });
      idx++;
      continue;
    }

    const delRun: string[] = [];
    const insRun: string[] = [];
    while (idx < ops.length && ops[idx].type !== "equal") {
      if (ops[idx].type === "delete") delRun.push(ops[idx].item);
      else insRun.push(ops[idx].item);
      idx++;
    }

    // Pair similar deleted/inserted strings within this contiguous list hunk via order-preserving DP
    const R = delRun.length;
    const A = insRun.length;
    const sim: number[][] = Array.from({ length: R }, () => new Array<number>(A).fill(-1));
    for (let r = 0; r < R; r++) {
      for (let a = 0; a < A; a++) {
        const s = computeTextSimilarity(delRun[r], insRun[a]);
        if (s >= similarityThreshold) sim[r][a] = s;
      }
    }

    const dp: number[][] = Array.from({ length: R + 1 }, () => new Array<number>(A + 1).fill(0));
    for (let r = R - 1; r >= 0; r--) {
      for (let a = A - 1; a >= 0; a--) {
        let best = Math.max(dp[r + 1][a], dp[r][a + 1]);
        if (sim[r][a] >= similarityThreshold) {
          best = Math.max(best, sim[r][a] + dp[r + 1][a + 1]);
        }
        dp[r][a] = best;
      }
    }

    let r = 0;
    let a = 0;
    while (r < R && a < A) {
      if (
        sim[r][a] >= similarityThreshold &&
        Math.abs(dp[r][a] - (sim[r][a] + dp[r + 1][a + 1])) < 1e-9
      ) {
        results.push({
          status: "modified",
          beforeValue: delRun[r],
          afterValue: insRun[a],
          tokens: computeWordDiff(delRun[r], insRun[a]),
        });
        r++;
        a++;
      } else if (dp[r + 1][a] >= dp[r][a + 1]) {
        results.push({ status: "removed", value: delRun[r++] });
      } else {
        results.push({ status: "added", value: insRun[a++] });
      }
    }
    while (r < R) results.push({ status: "removed", value: delRun[r++] });
    while (a < A) results.push({ status: "added", value: insRun[a++] });
  }

  return results;
}

/**
 * diffFrontmatter — Compares original vs. proposed YAML frontmatter field-by-field,
 * populating `listDiffs` for array fields and `scalarTokens` for modified scalar strings.
 */
export function diffFrontmatter(
  originalRaw: string | null,
  proposedRaw: string | null
): { changed: boolean; fields: FrontmatterFieldDiff[] } {
  const normOrig = (originalRaw ?? "").replace(/\r\n/g, "\n").trim();
  const normProp = (proposedRaw ?? "").replace(/\r\n/g, "\n").trim();

  if (!normOrig && !normProp) {
    return { changed: false, fields: [] };
  }

  const origParsed = normOrig ? parseYamlFrontmatter(normOrig).data : {};
  const propParsed = normProp ? parseYamlFrontmatter(normProp).data : {};

  const orderedKeys: string[] = [];
  const seen = new Set<string>();
  for (const key of [...Object.keys(origParsed), ...Object.keys(propParsed)]) {
    if (!seen.has(key)) {
      seen.add(key);
      orderedKeys.push(key);
    }
  }

  const fields: FrontmatterFieldDiff[] = [];
  let anyFieldDiff = normOrig !== normProp;

  for (const key of orderedKeys) {
    const hasOrig = Object.prototype.hasOwnProperty.call(origParsed, key);
    const hasProp = Object.prototype.hasOwnProperty.call(propParsed, key);
    const origVal = origParsed[key];
    const propVal = propParsed[key];
    const beforeText = hasOrig ? formatYamlValue(origVal) : null;
    const afterText = hasProp ? formatYamlValue(propVal) : null;

    if (hasOrig && !hasProp) {
      const listDiffs = Array.isArray(origVal)
        ? origVal.map((v): FrontmatterListItemDiff => ({ status: "removed", value: String(v) }))
        : undefined;
      fields.push({ key, status: "removed", beforeText, afterText: null, listDiffs });
      anyFieldDiff = true;
    } else if (!hasOrig && hasProp) {
      const listDiffs = Array.isArray(propVal)
        ? propVal.map((v): FrontmatterListItemDiff => ({ status: "added", value: String(v) }))
        : undefined;
      fields.push({ key, status: "added", beforeText: null, afterText, listDiffs });
      anyFieldDiff = true;
    } else if (Array.isArray(origVal) && Array.isArray(propVal)) {
      const origStrings = origVal.map(String);
      const propStrings = propVal.map(String);
      const listDiffs = diffFrontmatterArray(origStrings, propStrings);
      const hasListChange = listDiffs.some((item) => item.status !== "unchanged");
      if (hasListChange) {
        fields.push({
          key,
          status: "modified",
          beforeText,
          afterText,
          listDiffs,
        });
        anyFieldDiff = true;
      } else {
        fields.push({ key, status: "unchanged", beforeText, afterText });
      }
    } else if (beforeText !== afterText) {
      const scalarTokens =
        beforeText !== null && afterText !== null
          ? computeWordDiff(beforeText, afterText)
          : undefined;
      fields.push({
        key,
        status: "modified",
        beforeText,
        afterText,
        scalarTokens,
      });
      anyFieldDiff = true;
    } else {
      fields.push({ key, status: "unchanged", beforeText, afterText });
    }
  }

  return { changed: anyFieldDiff, fields };
}

// computeLineStats: Computes exact `+addedLines` / `-removedLines` across the normalized full note strings.
function computeLineStats(
  originalClean: string,
  proposedClean: string
): { addedLines: number; removedLines: number } {
  if (originalClean === proposedClean) {
    return { addedLines: 0, removedLines: 0 };
  }
  const origLines = originalClean ? originalClean.replace(/\r\n/g, "\n").split("\n") : [];
  const propLines = proposedClean ? proposedClean.replace(/\r\n/g, "\n").split("\n") : [];
  const lineOps = myersDiff(origLines, propLines, (a, b) => a === b, 6000);
  let addedLines = 0;
  let removedLines = 0;
  for (const op of lineOps) {
    if (op.type === "insert") addedLines++;
    else if (op.type === "delete") removedLines++;
  }
  return { addedLines, removedLines };
}

// ── Document Diff Orchestrator & Context Folding ─────────────────────────────

/**
 * computeMarkdownDocumentDiff — Top-level entry point comparing `originalContent` and `proposedContent`.
 * Extracts frontmatter (with item-level YAML array diffing), diffs Markdown blocks into unified hunks,
 * pairs similar modified blocks for inline rendering, and computes summary statistics.
 */
export function computeMarkdownDocumentDiff(
  originalContent: string,
  proposedContent: string
): MarkdownDocumentDiff {
  const origSplit = splitNoteFrontmatter(originalContent || "");
  const propSplit = splitNoteFrontmatter(proposedContent || "");

  const origClean = origSplit.cleanContent.replace(/\r\n/g, "\n");
  const propClean = propSplit.cleanContent.replace(/\r\n/g, "\n");

  const fmDiff = diffFrontmatter(origSplit.frontmatterRaw, propSplit.frontmatterRaw);

  const origBaseLine = countBodyStartLine(origSplit.cleanContent, origSplit.markdownBody);
  const propBaseLine = countBodyStartLine(propSplit.cleanContent, propSplit.markdownBody);

  const origBlocks = splitMarkdownIntoBlocks(origSplit.markdownBody, origBaseLine);
  const propBlocks = splitMarkdownIntoBlocks(propSplit.markdownBody, propBaseLine);

  const ops = myersDiff(
    origBlocks,
    propBlocks,
    (left, right) => left.kind === right.kind && left.normalized === right.normalized
  );

  // Coalesce adjacent `delete` and `insert` operations into unified `change` hunks
  const rawChunks: Array<
    | { id: string; type: "unchanged"; blocks: MarkdownBlock[] }
    | { id: string; type: "change"; removed: MarkdownBlock[]; added: MarkdownBlock[] }
  > = [];

  let unchangedBlocks = 0;
  let changeHunks = 0;

  for (const op of ops) {
    const last = rawChunks[rawChunks.length - 1];
    if (op.type === "equal") {
      unchangedBlocks++;
      if (last && last.type === "unchanged") {
        last.blocks.push(op.item);
      } else {
        rawChunks.push({
          id: `unchanged-${rawChunks.length}`,
          type: "unchanged",
          blocks: [op.item],
        });
      }
    } else if (last && last.type === "change") {
      if (op.type === "delete") last.removed.push(op.item);
      else last.added.push(op.item);
    } else {
      changeHunks++;
      rawChunks.push({
        id: `change-${rawChunks.length}`,
        type: "change",
        removed: op.type === "delete" ? [op.item] : [],
        added: op.type === "insert" ? [op.item] : [],
      });
    }
  }

  // Pair similar modified blocks within each change hunk so in-place edits don't repeat text
  let addedBlocks = 0;
  let removedBlocks = 0;
  let modifiedBlocks = 0;

  const chunks: MarkdownDiffChunk[] = rawChunks.map((chunk) => {
    if (chunk.type === "unchanged") return chunk;
    const items = pairChangeHunkItems(chunk.removed, chunk.added);
    for (const item of items) {
      if (item.type === "modified") modifiedBlocks++;
      else if (item.type === "added") addedBlocks++;
      else removedBlocks++;
    }
    return {
      ...chunk,
      items,
    };
  });

  const { addedLines, removedLines } = computeLineStats(origClean, propClean);
  const identical =
    !fmDiff.changed && changeHunks === 0 && origClean.trim() === propClean.trim();

  return {
    frontmatterChanged: fmDiff.changed,
    hasAnyFrontmatter: Boolean(origSplit.frontmatterRaw || propSplit.frontmatterRaw),
    originalFrontmatterRaw: origSplit.frontmatterRaw,
    proposedFrontmatterRaw: propSplit.frontmatterRaw,
    frontmatterDiffs: fmDiff.fields,
    chunks,
    stats: {
      addedBlocks,
      removedBlocks,
      modifiedBlocks,
      unchangedBlocks,
      addedLines,
      removedLines,
      changeHunks,
    },
    identical,
  };
}

/**
 * foldUnchangedDiffChunks — Collapses long `unchanged` runs while keeping `contextBlocks`
 * of rendered Markdown above and below every change hunk.
 */
export function foldUnchangedDiffChunks(
  chunks: readonly MarkdownDiffChunk[],
  options: {
    contextBlocks?: number;
    minFoldBlocks?: number;
    expandAll?: boolean;
    expandedChunkIds?: ReadonlySet<string>;
  } = {}
): DisplayDiffSegment[] {
  const {
    contextBlocks = 2,
    minFoldBlocks = 3,
    expandAll = false,
    expandedChunkIds,
  } = options;

  const hasChanges = chunks.some((c) => c.type === "change");
  if (expandAll || !hasChanges) {
    return chunks.map((chunk) =>
      chunk.type === "unchanged"
        ? { id: chunk.id, type: "unchanged", blocks: chunk.blocks }
        : chunk
    );
  }

  const segments: DisplayDiffSegment[] = [];

  chunks.forEach((chunk, idx) => {
    if (chunk.type === "change") {
      segments.push(chunk);
      return;
    }

    const total = chunk.blocks.length;
    if (expandedChunkIds?.has(chunk.id)) {
      segments.push({ id: chunk.id, type: "unchanged", blocks: chunk.blocks });
      return;
    }

    const isFirst = idx === 0;
    const isLast = idx === chunks.length - 1;
    const keepHead = isFirst ? 0 : contextBlocks;
    const keepTail = isLast ? 0 : contextBlocks;
    const hiddenCount = total - keepHead - keepTail;

    if (hiddenCount < minFoldBlocks) {
      segments.push({ id: chunk.id, type: "unchanged", blocks: chunk.blocks });
      return;
    }

    const headBlocks = keepHead > 0 ? chunk.blocks.slice(0, keepHead) : [];
    const hiddenBlocks = chunk.blocks.slice(keepHead, total - keepTail);
    const tailBlocks = keepTail > 0 ? chunk.blocks.slice(total - keepTail) : [];

    if (headBlocks.length > 0) {
      segments.push({
        id: `${chunk.id}-head`,
        type: "unchanged",
        blocks: headBlocks,
      });
    }

    segments.push({
      id: `${chunk.id}-collapsed`,
      type: "collapsed",
      chunkId: chunk.id,
      blocks: hiddenBlocks,
      hiddenCount: hiddenBlocks.length,
      startLine: hiddenBlocks[0].startLine,
      endLine: hiddenBlocks[hiddenBlocks.length - 1].endLine,
    });

    if (tailBlocks.length > 0) {
      segments.push({
        id: `${chunk.id}-tail`,
        type: "unchanged",
        blocks: tailBlocks,
      });
    }
  });

  return segments;
}

// ── Scrollbar Diff Overview Ruler Geometry & Classification ──────────────────

// DiffMarkerKind: Color lane classification for scrollbar overview ruler ticks:
// - "added": pure insertion (full-width emerald bar)
// - "removed": pure deletion (full-width rose bar)
// - "modified": replacement containing both deletions and insertions (Monaco-style 2-lane rose + emerald bar)
export type DiffMarkerKind = "added" | "removed" | "modified";

// RawDiffMarkerBox: Unnormalized DOM vertical offset and pixel height of a single diff element inside the scroll container.
export interface RawDiffMarkerBox {
  topPx: number;
  heightPx: number;
  kind: DiffMarkerKind;
}

// OverviewRulerMarker: Normalized `[0, 100]` percentage coordinate and document scroll target for a coalesced scrollbar tick.
export interface OverviewRulerMarker {
  topPct: number;
  heightPct: number;
  centerDocPx: number;
  kind: DiffMarkerKind;
}

/**
 * classifyWordDiffTokensKind — Inspects `WordDiffToken[]` to determine whether an inline edit
 * purely inserted words (`"added"`), purely deleted words (`"removed"`), or replaced words (`"modified"`).
 */
export function classifyWordDiffTokensKind(tokens: readonly WordDiffToken[]): DiffMarkerKind {
  let hasDel = false;
  let hasIns = false;
  for (const tok of tokens) {
    if (tok.value.trim() === "") continue;
    if (tok.type === "delete") hasDel = true;
    else if (tok.type === "insert") hasIns = true;
    if (hasDel && hasIns) return "modified";
  }
  if (hasIns && !hasDel) return "added";
  if (hasDel && !hasIns) return "removed";
  return "modified";
}

/**
 * classifyInlineDiffMarkerKind — Classifies an in-place modified Markdown block (`~`) into
 * `"added"`, `"removed"`, or `"modified"` so pure word appends (like adding 3 words to a bullet)
 * show crisp emerald on the scrollbar while word replacements show dual rose + emerald.
 */
export function classifyInlineDiffMarkerKind(beforeRaw: string, afterRaw: string): DiffMarkerKind {
  // Strip leading GFM task-list checkbox tokens (`- [ ] ` / `- [x] `) before word-diffing prose
  // so checking off a task without deleting prose doesn't falsely register `[ ]` -> `[x]` as a word deletion
  const taskRe = /^([ \t]*(?:[-*+]|\d+[.)])\s+)\[([ xX])\]\s*/;
  const beforeTask = beforeRaw.match(taskRe);
  const afterTask = afterRaw.match(taskRe);

  if (beforeTask && afterTask) {
    const wasChecked = beforeTask[2].toLowerCase() === "x";
    const isChecked = afterTask[2].toLowerCase() === "x";
    const strippedBefore = beforeRaw.slice(beforeTask[0].length);
    const strippedAfter = afterRaw.slice(afterTask[0].length);
    if (strippedBefore.trim() === strippedAfter.trim() && wasChecked !== isChecked) {
      return isChecked ? "added" : "removed";
    }
    const proseKind = classifyWordDiffTokensKind(computeWordDiff(strippedBefore, strippedAfter));
    if (wasChecked === isChecked) return proseKind;
    // Checkbox flipped AND prose changed: combine checkbox direction with prose edit direction
    const checkKind: DiffMarkerKind = isChecked ? "added" : "removed";
    return proseKind === checkKind ? proseKind : "modified";
  }

  return classifyWordDiffTokensKind(computeWordDiff(beforeRaw, afterRaw));
}

/**
 * buildOverviewRulerMarkers — Converts measured DOM diff element boxes into normalized `[0, 100]%`
 * scrollbar overview ruler ticks, enforcing a minimum pixel height (`minMarkerPx`) for single-line
 * visibility in long notes, clamping bottom-edge overflow, and coalescing contiguous/overlapping ticks.
 */
export function buildOverviewRulerMarkers(
  boxes: readonly RawDiffMarkerBox[],
  scrollHeight: number,
  trackHeight: number,
  minMarkerPx = 4
): OverviewRulerMarker[] {
  if (scrollHeight <= 0 || trackHeight <= 0 || boxes.length === 0) {
    return [];
  }

  const minHeightPct = Math.min(100, (Math.max(2, minMarkerPx) / trackHeight) * 100);
  const sorted = [...boxes].sort((a, b) => a.topPx - b.topPx);
  const coalesced: OverviewRulerMarker[] = [];

  for (const box of sorted) {
    const safeTopPx = Math.max(0, box.topPx);
    const safeHeightPx = Math.max(1, box.heightPx);
    const rawTopPct = Math.min(100, (safeTopPx / scrollHeight) * 100);
    const heightPct = Math.min(100, Math.max(minHeightPct, (safeHeightPx / scrollHeight) * 100));
    // Clamp `topPct` so markers near EOF (`99.6%`) sit flush against `100%` instead of clipping past the bottom
    const topPct = Math.min(rawTopPct, Math.max(0, 100 - heightPct));
    const centerDocPx = safeTopPx + safeHeightPx / 2;

    const prev = coalesced[coalesced.length - 1];
    if (prev) {
      const prevEnd = prev.topPct + prev.heightPct;
      const nextEnd = topPct + heightPct;

      // Merge contiguous or overlapping ticks of the exact same kind (within 0.35% vertical gap)
      if (prev.kind === box.kind && topPct <= prevEnd + 0.35) {
        const mergedEnd = Math.max(prevEnd, nextEnd);
        prev.heightPct = mergedEnd - prev.topPct;
        prev.centerDocPx = (prev.centerDocPx + centerDocPx) / 2;
        continue;
      }

      // Merge heavily overlapping ticks of opposite kinds into a dual-lane `"modified"` tick
      if (prev.kind !== box.kind && topPct < prev.topPct + prev.heightPct * 0.65) {
        const mergedEnd = Math.max(prevEnd, nextEnd);
        prev.heightPct = mergedEnd - prev.topPct;
        prev.kind = "modified";
        prev.centerDocPx = (prev.centerDocPx + centerDocPx) / 2;
        continue;
      }
    }

    coalesced.push({
      topPct,
      heightPct,
      centerDocPx,
      kind: box.kind,
    });
  }

  return coalesced;
}

// ── Row-Aware & Cell-Scoped GFM Table Diffing ────────────────────────────────

// Minimum hybrid row similarity required to pair a removed row and an added row as an in-place edit.
const TABLE_ROW_PAIR_SIMILARITY_THRESHOLD = 0.52;
// Slightly relaxed threshold exclusively for 2-column key/value tables when column 0 matches verbatim.
const TWO_COL_KEY_MATCH_SIMILARITY_THRESHOLD = 0.48;

/**
 * splitGfmTableRow — Splits a single GFM table line into trimmed cell strings while respecting
 * escaped pipes (`\|`), inline backtick code spans (`` `a | b` ``), and Obsidian `[[Wiki-Links]]`.
 */
export function splitGfmTableRow(line: string): string[] {
  const trimmed = line.trim();
  if (!trimmed) return [];

  // Strip a single optional leading `|`
  let inner = trimmed.startsWith("|") ? trimmed.slice(1) : trimmed;

  // Strip a single optional trailing `|` ONLY when unescaped (even number of preceding backslashes)
  if (inner.endsWith("|")) {
    let slashCount = 0;
    for (let k = inner.length - 2; k >= 0 && inner[k] === "\\"; k--) {
      slashCount++;
    }
    if (slashCount % 2 === 0) {
      inner = inner.slice(0, -1);
    }
  }

  const cells: string[] = [];
  let cellStart = 0;
  let activeBacktickLen = 0;
  let inWikiLink = false;

  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i];

    // Inside a backtick code span: only a matching-length backtick run closes it
    if (activeBacktickLen > 0) {
      if (ch === "`") {
        let runLen = 1;
        while (i + runLen < inner.length && inner[i + runLen] === "`") {
          runLen++;
        }
        if (runLen === activeBacktickLen) {
          activeBacktickLen = 0;
        }
        i += runLen - 1;
      }
      continue;
    }

    // Skip backslash-escaped characters (`\|`, `\\`, `\[`, `` \` ``)
    if (ch === "\\" && i + 1 < inner.length) {
      i++;
      continue;
    }

    // Open an inline code span only if a matching closing backtick run exists on the same row
    if (ch === "`") {
      let runLen = 1;
      while (i + runLen < inner.length && inner[i + runLen] === "`") {
        runLen++;
      }
      const closeNeedle = "`".repeat(runLen);
      const searchFrom = i + runLen;
      let hasClose = false;
      let scanIdx = inner.indexOf(closeNeedle, searchFrom);
      while (scanIdx !== -1) {
        const beforeOk = scanIdx === 0 || inner[scanIdx - 1] !== "`";
        const afterIdx = scanIdx + runLen;
        const afterOk = afterIdx >= inner.length || inner[afterIdx] !== "`";
        if (beforeOk && afterOk) {
          hasClose = true;
          break;
        }
        scanIdx = inner.indexOf(closeNeedle, scanIdx + 1);
      }
      if (hasClose) {
        activeBacktickLen = runLen;
      }
      i += runLen - 1;
      continue;
    }

    // Track Obsidian `[[Target|Alias]]` spans so unescaped pipes inside wiki-links do not split cells
    if (!inWikiLink && ch === "[" && inner[i + 1] === "[") {
      inWikiLink = true;
      i++;
      continue;
    }
    if (inWikiLink && ch === "]" && inner[i + 1] === "]") {
      inWikiLink = false;
      i++;
      continue;
    }

    if (!inWikiLink && ch === "|") {
      cells.push(inner.slice(cellStart, i).trim().replace(/\\\|/g, "|"));
      cellStart = i + 1;
    }
  }

  cells.push(inner.slice(cellStart).trim().replace(/\\\|/g, "|"));
  return cells;
}

// parseDelimiterAlignment: Extracts GFM column alignment (`left`, `center`, `right`, or `null`) from a separator cell.
function parseDelimiterAlignment(delimiterCell: string): GfmTableAlignment {
  const t = delimiterCell.trim();
  const hasLeft = t.startsWith(":");
  const hasRight = t.endsWith(":");
  if (hasLeft && hasRight) return "center";
  if (hasLeft) return "left";
  if (hasRight) return "right";
  return null;
}

/**
 * parseGfmTable — Parses a raw GFM table block into structured header, alignment, and row models.
 * Returns `null` if the block lacks a valid header + delimiter separator line.
 */
export function parseGfmTable(raw: string, startLine = 1): ParsedGfmTable | null {
  if (!raw || !raw.trim()) return null;
  const lines = raw
    .replace(/\r\n/g, "\n")
    .split("\n")
    .filter((l) => l.trim() !== "");

  if (lines.length < 2 || !lines[0].includes("|") || !TABLE_DELIMITER_RE.test(lines[1])) {
    return null;
  }

  const headerRaw = lines[0];
  const delimiterRaw = lines[1];
  const headerCells = splitGfmTableRow(headerRaw);
  const alignments = splitGfmTableRow(delimiterRaw).map(parseDelimiterAlignment);

  const rows: ParsedGfmTableRow[] = lines.slice(2).map((rowLine, idx) => {
    const cells = splitGfmTableRow(rowLine);
    return {
      raw: rowLine,
      cells,
      normalized: cells.map((c) => c.replace(/\s+/g, " ").trim()).join("\u241f"),
      lineNumber: startLine + 2 + idx,
    };
  });

  return {
    headerRaw,
    headerCells,
    headerLine: startLine,
    delimiterRaw,
    alignments,
    rows,
  };
}

/**
 * computeTableRowSimilarity — Scores similarity between two GFM table rows in `[0, 1]`
 * by averaging column-aligned cell Dice overlap (`meanCellSim`) with whole-row token overlap (`fullRowSim`).
 */
export function computeTableRowSimilarity(
  beforeRow: ParsedGfmTableRow,
  afterRow: ParsedGfmTableRow
): number {
  const colCount = Math.max(beforeRow.cells.length, afterRow.cells.length);
  let nonEmptyPairs = 0;
  let cellSimSum = 0;

  for (let c = 0; c < colCount; c++) {
    const a = (beforeRow.cells[c] ?? "").trim();
    const b = (afterRow.cells[c] ?? "").trim();
    if (!a && !b) continue;
    nonEmptyPairs++;
    if (a === b) {
      cellSimSum += 1;
    } else {
      cellSimSum += computeTextSimilarity(a, b);
    }
  }

  const meanCellSim = nonEmptyPairs > 0 ? cellSimSum / nonEmptyPairs : 1;
  const fullRowSim = computeTextSimilarity(
    beforeRow.cells.join(" "),
    afterRow.cells.join(" ")
  );
  return 0.5 * meanCellSim + 0.5 * fullRowSim;
}

// isTableRowPairEligible: Guards against falsely pairing unrelated rows that merely share metadata columns (e.g. Date + Status).
function isTableRowPairEligible(
  beforeRow: ParsedGfmTableRow,
  afterRow: ParsedGfmTableRow,
  similarity: number
): boolean {
  if (similarity >= TABLE_ROW_PAIR_SIMILARITY_THRESHOLD) return true;
  const colCount = Math.max(beforeRow.cells.length, afterRow.cells.length);
  if (colCount === 2) {
    const a0 = (beforeRow.cells[0] ?? "").trim();
    const b0 = (afterRow.cells[0] ?? "").trim();
    if (a0 !== "" && a0 === b0 && similarity >= TWO_COL_KEY_MATCH_SIMILARITY_THRESHOLD) {
      return true;
    }
  }
  return false;
}

// buildRowCellsDiff: Compares aligned columns `[0..columnCount)` between two cell arrays.
function buildRowCellsDiff(
  beforeCells: readonly string[],
  afterCells: readonly string[],
  columnCount: number
): TableCellDiff[] {
  const diffs: TableCellDiff[] = [];
  for (let col = 0; col < columnCount; col++) {
    const beforeMarkdown = (beforeCells[col] ?? "").trim();
    const afterMarkdown = (afterCells[col] ?? "").trim();
    let status: TableCellDiff["status"];
    if (beforeMarkdown === afterMarkdown) {
      status = "unchanged";
    } else if (!beforeMarkdown && afterMarkdown) {
      status = "added";
    } else if (beforeMarkdown && !afterMarkdown) {
      status = "removed";
    } else {
      status = "modified";
    }
    diffs.push({
      columnIndex: col,
      status,
      beforeMarkdown,
      afterMarkdown,
    });
  }
  return diffs;
}

// classifyModifiedTableRowMarker: Derives scrollbar overview ruler kind (`added`, `removed`, or `modified`) from changed cells.
function classifyModifiedTableRowMarker(cells: readonly TableCellDiff[]): DiffMarkerKind {
  let hasAdded = false;
  let hasRemoved = false;

  for (const cell of cells) {
    if (cell.status === "unchanged") continue;
    if (cell.status === "added") {
      hasAdded = true;
    } else if (cell.status === "removed") {
      hasRemoved = true;
    } else {
      const kind = classifyWordDiffTokensKind(
        computeWordDiff(cell.beforeMarkdown, cell.afterMarkdown)
      );
      if (kind === "added") hasAdded = true;
      else if (kind === "removed") hasRemoved = true;
      else return "modified";
    }
    if (hasAdded && hasRemoved) return "modified";
  }

  if (hasAdded && !hasRemoved) return "added";
  if (hasRemoved && !hasAdded) return "removed";
  return "modified";
}

/**
 * diffGfmTables — Computes a structural row-by-row and cell-by-cell diff between two GFM tables.
 * Uses Myers diff on normalized row fingerprints plus order-preserving DP pairing inside change runs
 * so deleted/added rows stay isolated (zero cross-row token bleed) while edited rows diff per cell.
 */
export function diffGfmTables(
  beforeRaw: string,
  afterRaw: string,
  beforeStartLine = 1,
  afterStartLine = 1
): GfmTableDiff | null {
  const beforeTable = parseGfmTable(beforeRaw, beforeStartLine);
  const afterTable = parseGfmTable(afterRaw, afterStartLine);
  if (!beforeTable || !afterTable) return null;

  const columnCount = Math.max(
    beforeTable.headerCells.length,
    afterTable.headerCells.length,
    beforeTable.alignments.length,
    afterTable.alignments.length,
    ...beforeTable.rows.map((r) => r.cells.length),
    ...afterTable.rows.map((r) => r.cells.length)
  );

  const alignments: GfmTableAlignment[] = Array.from(
    { length: columnCount },
    (_, col) => afterTable.alignments[col] ?? beforeTable.alignments[col] ?? null
  );

  const headerCells = buildRowCellsDiff(
    beforeTable.headerCells,
    afterTable.headerCells,
    columnCount
  );
  const headerChanged = headerCells.some((c) => c.status !== "unchanged");

  const ops = myersDiff(
    beforeTable.rows,
    afterTable.rows,
    (left, right) => left.normalized === right.normalized
  );

  const rows: TableRowDiff[] = [];
  let addedRows = 0;
  let removedRows = 0;
  let modifiedRows = 0;
  let unchangedRows = 0;

  let idx = 0;
  while (idx < ops.length) {
    const op = ops[idx];
    if (op.type === "equal") {
      rows.push({ status: "unchanged", row: op.item });
      unchangedRows++;
      idx++;
      continue;
    }

    const delRun: ParsedGfmTableRow[] = [];
    const insRun: ParsedGfmTableRow[] = [];
    while (idx < ops.length && ops[idx].type !== "equal") {
      if (ops[idx].type === "delete") delRun.push(ops[idx].item);
      else insRun.push(ops[idx].item);
      idx++;
    }

    // Order-preserving DP pairing across contiguous removed/added rows inside this table hunk
    const R = delRun.length;
    const A = insRun.length;
    const sim: number[][] = Array.from({ length: R }, () => new Array<number>(A).fill(-1));
    for (let r = 0; r < R; r++) {
      for (let a = 0; a < A; a++) {
        const s = computeTableRowSimilarity(delRun[r], insRun[a]);
        if (isTableRowPairEligible(delRun[r], insRun[a], s)) {
          sim[r][a] = s;
        }
      }
    }

    const dp: number[][] = Array.from({ length: R + 1 }, () => new Array<number>(A + 1).fill(0));
    for (let r = R - 1; r >= 0; r--) {
      for (let a = A - 1; a >= 0; a--) {
        let best = Math.max(dp[r + 1][a], dp[r][a + 1]);
        if (sim[r][a] >= 0) {
          best = Math.max(best, sim[r][a] + dp[r + 1][a + 1]);
        }
        dp[r][a] = best;
      }
    }

    let r = 0;
    let a = 0;
    while (r < R && a < A) {
      if (sim[r][a] >= 0 && Math.abs(dp[r][a] - (sim[r][a] + dp[r + 1][a + 1])) < 1e-9) {
        const beforeRow = delRun[r];
        const afterRow = insRun[a];
        const cells = buildRowCellsDiff(beforeRow.cells, afterRow.cells, columnCount);
        rows.push({
          status: "modified",
          before: beforeRow,
          after: afterRow,
          similarity: sim[r][a],
          cells,
          markerKind: classifyModifiedTableRowMarker(cells),
        });
        modifiedRows++;
        r++;
        a++;
      } else if (dp[r + 1][a] >= dp[r][a + 1]) {
        rows.push({ status: "removed", row: delRun[r++] });
        removedRows++;
      } else {
        rows.push({ status: "added", row: insRun[a++] });
        addedRows++;
      }
    }
    while (r < R) {
      rows.push({ status: "removed", row: delRun[r++] });
      removedRows++;
    }
    while (a < A) {
      rows.push({ status: "added", row: insRun[a++] });
      addedRows++;
    }
  }

  return {
    beforeTable,
    afterTable,
    columnCount,
    headerChanged,
    headerCells,
    alignments,
    rows,
    stats: {
      addedRows,
      removedRows,
      modifiedRows,
      unchangedRows,
    },
  };
}

/**
 * foldUnchangedTableRows — Collapses long runs of unchanged rows in large GFM tables while keeping
 * `contextRows` rows of local context immediately above and below every changed row.
 */
export function foldUnchangedTableRows(
  rows: readonly TableRowDiff[],
  options: {
    contextRows?: number;
    minFoldRows?: number;
    expandAll?: boolean;
    expandedSegmentIndices?: ReadonlySet<number>;
  } = {}
): TableDiffDisplaySegment[] {
  const {
    contextRows = 2,
    minFoldRows = 3,
    expandAll = false,
    expandedSegmentIndices,
  } = options;

  const hasChangedRow = rows.some((r) => r.status !== "unchanged");
  if (expandAll || !hasChangedRow) {
    return rows.map((rowDiff, idx) => ({
      id: `trow-${idx}`,
      type: "row",
      rowDiff,
    }));
  }

  const segments: TableDiffDisplaySegment[] = [];
  let segmentIndex = 0;
  let i = 0;

  while (i < rows.length) {
    const current = rows[i];
    if (current.status !== "unchanged") {
      segments.push({ id: `trow-${i}`, type: "row", rowDiff: current });
      i++;
      continue;
    }

    const runStart = i;
    while (i < rows.length && rows[i].status === "unchanged") {
      i++;
    }
    const runEnd = i;
    const runLen = runEnd - runStart;

    const hasPrevChange = runStart > 0;
    const hasNextChange = runEnd < rows.length;
    const keepHead = hasPrevChange ? contextRows : 0;
    const keepTail = hasNextChange ? contextRows : 0;
    const hiddenCount = runLen - keepHead - keepTail;
    const currentSegIdx = segmentIndex++;

    if (hiddenCount < minFoldRows || expandedSegmentIndices?.has(currentSegIdx)) {
      for (let k = runStart; k < runEnd; k++) {
        segments.push({ id: `trow-${k}`, type: "row", rowDiff: rows[k] });
      }
      continue;
    }

    for (let k = runStart; k < runStart + keepHead; k++) {
      segments.push({ id: `trow-${k}`, type: "row", rowDiff: rows[k] });
    }

    const hiddenRows: ParsedGfmTableRow[] = [];
    for (let k = runStart + keepHead; k < runEnd - keepTail; k++) {
      const entry = rows[k];
      if (entry.status === "unchanged") {
        hiddenRows.push(entry.row);
      }
    }
    segments.push({
      id: `tfold-${currentSegIdx}`,
      type: "collapsed_rows",
      segmentIndex: currentSegIdx,
      rows: hiddenRows,
      hiddenCount: hiddenRows.length,
      startLine: hiddenRows[0].lineNumber,
      endLine: hiddenRows[hiddenRows.length - 1].lineNumber,
    });

    for (let k = runEnd - keepTail; k < runEnd; k++) {
      segments.push({ id: `trow-${k}`, type: "row", rowDiff: rows[k] });
    }
  }

  return segments;
}

/**
 * hasFoldableDiffContext — True when either document-level unchanged blocks OR row-folded GFM tables
 * contain collapsed context that the "Full context" toolbar toggle can expand.
 */
export function hasFoldableDiffContext(
  chunks: readonly MarkdownDiffChunk[],
  options: {
    contextBlocks?: number;
    minFoldBlocks?: number;
    tableContextRows?: number;
    tableMinFoldRows?: number;
  } = {}
): boolean {
  const {
    contextBlocks = 1,
    minFoldBlocks = 2,
    tableContextRows = 2,
    tableMinFoldRows = 3,
  } = options;

  const foldedBlocks = foldUnchangedDiffChunks(chunks, {
    contextBlocks,
    minFoldBlocks,
    expandAll: false,
  });
  if (foldedBlocks.some((seg) => seg.type === "collapsed")) {
    return true;
  }

  for (const chunk of chunks) {
    if (chunk.type !== "change") continue;
    for (const item of chunk.items) {
      if (
        item.type === "modified" &&
        item.before.kind === "table" &&
        item.after.kind === "table"
      ) {
        const tableDiff = diffGfmTables(
          item.before.raw,
          item.after.raw,
          item.before.startLine,
          item.after.startLine
        );
        if (!tableDiff) continue;
        const foldedRows = foldUnchangedTableRows(tableDiff.rows, {
          contextRows: tableContextRows,
          minFoldRows: tableMinFoldRows,
          expandAll: false,
        });
        if (foldedRows.some((seg) => seg.type === "collapsed_rows")) {
          return true;
        }
      }
    }
  }

  return false;
}
