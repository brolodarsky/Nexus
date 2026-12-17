"use client";

/**
 * RenderedMarkdownDiff.tsx — Zero-duplication single-window rendered Markdown diff viewer
 * with a live Monaco-style scrollbar Diff Overview Ruler.
 *
 * Combines full Obsidian/GFM rendering (`<MarkdownMessage />` + `<NoteFrontmatter />`) with
 * zero-duplication inline & block diffing:
 * - **Modified blocks (`~`):** When a bullet, paragraph, heading, callout, or table is edited in-place,
 *   it renders **ONCE** through `<MarkdownMessage />` using `rehypeInlineDiff` so only the exact deleted
 *   words (`<del>`) and inserted words (`<ins>`) are highlighted inside the rendered typography—never
 *   repeating 95% identical text twice!
 * - **Purely Added (`+`) / Purely Removed (`−`) blocks:** Render inside emerald and rose cards.
 * - **YAML Frontmatter Lists (`instructions:`, `tags:`, `aliases:`):** Diffed **item-by-item**, collapsing
 *   untouched rules behind a one-click toggle and highlighting only the added, removed, or inline-edited rule.
 * - **Context Folding:** Distant untouched stretches fold behind expandable dividers (`⇕ Expand N unchanged blocks`).
 * - **Scrollbar Diff Overview Ruler:** Measures live rendered `[data-diff-marker]` DOM coordinates via
 *   `ResizeObserver` + `MutationObserver` and paints emerald (`+`), rose (`−`), and dual-lane rose/emerald (`~`)
 *   markers + a zero-re-render `requestAnimationFrame` viewport slider right along the scrollbar edge.
 */

import React, {
  memo,
  forwardRef,
  useImperativeHandle,
  useMemo,
  useState,
  useCallback,
  useRef,
  useEffect,
} from "react";
import type { PluggableList } from "unified";
import MarkdownMessage from "@/components/MarkdownMessage";
import NoteFrontmatter from "@/components/NoteFrontmatter";
import {
  buildOverviewRulerMarkers,
  classifyInlineDiffMarkerKind,
  classifyWordDiffTokensKind,
  computeMarkdownDocumentDiff,
  diffGfmTables,
  foldUnchangedDiffChunks,
  foldUnchangedTableRows,
  hasFoldableDiffContext,
  type GfmTableAlignment,
  type MarkdownBlock,
  type MarkdownDocumentDiff,
  type FrontmatterFieldDiff,
  type OverviewRulerMarker,
  type RawDiffMarkerBox,
  type TableCellDiff,
  type WordDiffToken,
} from "@/lib/markdownDiff";
import { rehypeInlineDiff } from "@/lib/rehypeInlineDiff";

// RenderedMarkdownDiffHandle: Imperative navigation methods exposed via `ref` to `/hitl`
// so toolbar buttons (`↑ / ↓`) and keyboard shortcuts (`n` / `p`) can jump smoothly across hunks.
export interface RenderedMarkdownDiffHandle {
  jumpToHunk: (direction: 1 | -1) => void;      // Advances (+1) or retreats (-1) across `[data-diff-hunk]` targets with wrap-around
  jumpToHunkIndex: (index: number) => void;     // Scrolls directly to a 0-based hunk index
}

// RenderedMarkdownDiffProps: Configuration passed by `/hitl` (for both primary Diff and 3-Way Conflict views)
export interface RenderedMarkdownDiffProps {
  originalContent: string;                      // Baseline Markdown string ("before")
  proposedContent: string;                      // Modified Markdown string ("after")
  actionType?: string | null;                   // Optional HITL action type ("create", "modify", "move", "delete")
  destinationFile?: string | null;              // Optional move target path banner
  removedLabel?: string;                        // Optional semantic legend for red blocks (defaults to "Removed")
  addedLabel?: string;                          // Optional semantic legend for green blocks (defaults to "Added")
  onSwitchToRawDiff?: () => void;               // Optional callback to jump to raw Monaco unified diff
  precomputedDiff?: MarkdownDocumentDiff;       // Optional pre-computed diff model shared with parent unified toolbar
  hideToolbar?: boolean;                        // Hides internal scorecard card when parent renders a unified sticky toolbar
  hideUnchangedFrontmatter?: boolean;           // Hides unmodified YAML frontmatter card in diff mode (defaults to true)
  splitBeforeAfter?: boolean;                   // Optional controlled override for stacked before/after blocks vs merged inline diff
  onToggleSplitBeforeAfter?: () => void;        // Controlled callback when toggling `Stack −/+`
  expandAllContext?: boolean;                   // Optional controlled override for expanding all folded unchanged blocks
  onToggleExpandAllContext?: () => void;        // Controlled callback when toggling `Full note context`
  defaultContextBlocks?: number;                // Unchanged blocks kept immediately around each hunk when folded (defaults to 1)
  onHunkStateChange?: (activeHunk: number, totalHunks: number) => void; // Reports 1-based active hunk index & total navigable hunks
}

// formatLineRange: Formats 1-indexed block line numbers into compact `L12` or `L12–18` gutter badges
function formatLineRange(startLine: number, endLine: number): string {
  return startLine === endLine ? `L${startLine}` : `L${startLine}–${endLine}`;
}

// joinBlocksRaw: Joins contiguous `MarkdownBlock` items back into a single Markdown string
function joinBlocksRaw(blocks: readonly MarkdownBlock[]): string {
  return blocks.map((b) => b.raw).join("\n\n");
}

// detectTaskCheckboxChange: Detects whether a GFM task bullet flipped `[ ]` <-> `[x]` when text leaves are identical
function detectTaskCheckboxChange(beforeRaw: string, afterRaw: string): "checked" | "unchecked" | null {
  const beforeMatch = beforeRaw.match(/^[ \t]*(?:[-*+]|\d+[.)])\s+\[([ xX])\]/);
  const afterMatch = afterRaw.match(/^[ \t]*(?:[-*+]|\d+[.)])\s+\[([ xX])\]/);
  if (!beforeMatch || !afterMatch) return null;
  const wasChecked = beforeMatch[1].toLowerCase() === "x";
  const isChecked = afterMatch[1].toLowerCase() === "x";
  if (wasChecked === isChecked) return null;
  return isChecked ? "checked" : "unchecked";
}

// ── Scrollbar Diff Overview Ruler ────────────────────────────────────────────

/**
 * DiffOverviewRuler — Monaco-style colored diff overview track pinned along the right scrollbar edge.
 *
 * Architecture & Performance:
 * 1. Visual ticks (`emerald` for additions, `rose` for deletions, dual `rose + emerald` lanes for mixed replacements)
 *    span the full `14px` right rail (`pointer-events-none`) so color shines right across the transparent `6px`
 *    native scrollbar track while keeping native browser scrollbar thumb dragging 100% unobstructed.
 * 2. A companion `pointer-events-auto` scrub lane (`right: 6px`) lets reviewers click any colored tick to jump
 *    directly to that hunk or drag vertically to scrub through the document.
 * 3. Scrolling updates `thumbRef.current.style` directly inside `requestAnimationFrame` (`{ passive: true }`),
 *    causing **zero React re-renders** during wheel or thumb scrolling.
 */
const DiffOverviewRuler = memo(function DiffOverviewRuler({
  scrollContainerRef,
  contentRef,
  layoutSignature,
}: {
  scrollContainerRef: React.RefObject<HTMLDivElement | null>;
  contentRef: React.RefObject<HTMLDivElement | null>;
  layoutSignature: string;
}) {
  const rulerRef = useRef<HTMLDivElement | null>(null);
  const thumbRef = useRef<HTMLDivElement | null>(null);
  const isScrubbingRef = useRef(false);
  const [markers, setMarkers] = useState<OverviewRulerMarker[]>([]);

  // Directly updates the translucent viewport window indicator DOM style without triggering React state updates
  const syncViewportThumb = useCallback(() => {
    const container = scrollContainerRef.current;
    const thumb = thumbRef.current;
    if (!container || !thumb) return;

    const { scrollTop, scrollHeight, clientHeight } = container;
    if (scrollHeight <= clientHeight + 2 || scrollHeight <= 0) {
      thumb.style.opacity = "0";
      return;
    }

    const heightPct = Math.max(4, (clientHeight / scrollHeight) * 100);
    const maxTopPct = Math.max(0, 100 - heightPct);
    const maxScroll = Math.max(1, scrollHeight - clientHeight);
    const topPct = Math.min(maxTopPct, (scrollTop / maxScroll) * maxTopPct);

    thumb.style.opacity = "1";
    thumb.style.top = `${topPct}%`;
    thumb.style.height = `${heightPct}%`;
  }, [scrollContainerRef]);

  useEffect(() => {
    const container = scrollContainerRef.current;
    const content = contentRef.current;
    if (!container) return;

    let measureRafId: number | null = null;
    let scrollRafId: number | null = null;

    const measureMarkers = () => {
      measureRafId = null;
      const activeContainer = scrollContainerRef.current;
      const ruler = rulerRef.current;
      if (!activeContainer || !ruler) return;

      syncViewportThumb();

      const scrollHeight = activeContainer.scrollHeight;
      const trackHeight = ruler.clientHeight || activeContainer.clientHeight;
      if (scrollHeight <= 0 || trackHeight <= 0) {
        setMarkers([]);
        return;
      }

      const containerRect = activeContainer.getBoundingClientRect();
      const currentScrollTop = activeContainer.scrollTop;
      const markerEls = activeContainer.querySelectorAll<HTMLElement>("[data-diff-marker]");
      const boxes: RawDiffMarkerBox[] = [];

      markerEls.forEach((el) => {
        const kind = el.dataset.diffMarker;
        if (kind !== "added" && kind !== "removed" && kind !== "modified") return;
        const rect = el.getBoundingClientRect();
        // Ignore zero-height elements inside hidden/collapsed containers
        if (rect.height <= 0 && rect.width <= 0) return;
        boxes.push({
          topPx: rect.top - containerRect.top + currentScrollTop,
          heightPx: rect.height,
          kind,
        });
      });

      setMarkers(buildOverviewRulerMarkers(boxes, scrollHeight, trackHeight, 4));
    };

    const scheduleMeasure = () => {
      if (measureRafId !== null) return;
      measureRafId = window.requestAnimationFrame(measureMarkers);
    };

    const handleScroll = () => {
      if (scrollRafId !== null) return;
      scrollRafId = window.requestAnimationFrame(() => {
        scrollRafId = null;
        syncViewportThumb();
      });
    };

    // Initial measurement after layout paint for the current `layoutSignature`
    scheduleMeasure();

    container.addEventListener("scroll", handleScroll, { passive: true });

    // Recompute marker bands whenever viewport or rendered Markdown height changes (window resize, context fold, KaTeX load)
    const resizeObserver =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(scheduleMeasure) : null;
    resizeObserver?.observe(container);
    if (content) {
      resizeObserver?.observe(content);
    }

    // Also observe subtree DOM mutations (e.g. expanding frontmatter properties or unchanged YAML list items)
    const mutationObserver =
      typeof MutationObserver !== "undefined" && content
        ? new MutationObserver(scheduleMeasure)
        : null;
    if (mutationObserver && content) {
      mutationObserver.observe(content, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["data-diff-marker"],
      });
    }

    return () => {
      if (measureRafId !== null) window.cancelAnimationFrame(measureRafId);
      if (scrollRafId !== null) window.cancelAnimationFrame(scrollRafId);
      container.removeEventListener("scroll", handleScroll);
      resizeObserver?.disconnect();
      mutationObserver?.disconnect();
    };
  }, [scrollContainerRef, contentRef, layoutSignature, syncViewportThumb]);

  // Jumps or scrubs `scrollContainer.scrollTop` when the user clicks or drags on the overview ruler lane
  const scrollToPointerY = useCallback(
    (clientY: number, snapToNearestMarker: boolean) => {
      const container = scrollContainerRef.current;
      const ruler = rulerRef.current;
      if (!container || !ruler) return;

      const rect = ruler.getBoundingClientRect();
      if (rect.height <= 0) return;
      const relY = Math.max(0, Math.min(rect.height, clientY - rect.top));
      const clickPct = (relY / rect.height) * 100;

      // On initial click, snap directly to a marker if the pointer landed on or within ~6px of that tick
      if (snapToNearestMarker && markers.length > 0) {
        const tolerancePct = (6 / rect.height) * 100;
        let bestMarker: OverviewRulerMarker | null = null;
        let bestDist = Infinity;

        for (const m of markers) {
          const start = m.topPct - tolerancePct;
          const end = m.topPct + m.heightPct + tolerancePct;
          if (clickPct >= start && clickPct <= end) {
            const centerPct = m.topPct + m.heightPct / 2;
            const dist = Math.abs(clickPct - centerPct);
            if (dist < bestDist) {
              bestDist = dist;
              bestMarker = m;
            }
          }
        }

        if (bestMarker) {
          container.scrollTop = Math.max(
            0,
            bestMarker.centerDocPx - container.clientHeight * 0.35
          );
          return;
        }
      }

      const ratio = relY / rect.height;
      container.scrollTop = Math.max(
        0,
        ratio * container.scrollHeight - container.clientHeight / 2
      );
    },
    [scrollContainerRef, markers]
  );

  return (
    <>
      {/* Visual Overview Ruler Track (spans full right rail including behind/over transparent 6px scrollbar) */}
      <div
        ref={rulerRef}
        aria-hidden="true"
        className="pointer-events-none z-20 absolute inset-y-0 right-0 w-3 sm:w-3.5 border-l border-white/[0.07] bg-[#06080f]/55 select-none"
      >
        {/* Colored Diff Ticks */}
        {markers.map((marker, idx) => {
          if (marker.kind === "added") {
            return (
              <div
                key={`m-add-${idx}`}
                style={{
                  top: `${marker.topPct}%`,
                  height: `${marker.heightPct}%`,
                  minHeight: "4px",
                }}
                className="absolute inset-x-[1px] rounded-[1.5px] bg-accent-emerald/90 shadow-[0_0_6px_rgba(52,211,153,0.45)]"
              />
            );
          }

          if (marker.kind === "removed") {
            return (
              <div
                key={`m-rem-${idx}`}
                style={{
                  top: `${marker.topPct}%`,
                  height: `${marker.heightPct}%`,
                  minHeight: "4px",
                }}
                className="absolute inset-x-[1px] rounded-[1.5px] bg-accent-rose/90 shadow-[0_0_6px_rgba(251,113,133,0.45)]"
              />
            );
          }

          // `modified` (both deletions & insertions): Monaco-style 2-lane split tick (left rose, right emerald)
          return (
            <div
              key={`m-mod-${idx}`}
              style={{
                top: `${marker.topPct}%`,
                height: `${marker.heightPct}%`,
                minHeight: "4px",
              }}
              className="absolute inset-x-[1px] rounded-[1.5px] overflow-hidden flex shadow-[0_0_6px_rgba(251,191,36,0.3)]"
            >
              <span className="w-1/2 h-full bg-accent-rose/90" />
              <span className="w-1/2 h-full bg-accent-emerald/90" />
            </div>
          );
        })}

        {/* Live Viewport Slider Box (updated directly via thumbRef in rAF; 0 React renders on scroll) */}
        <div
          ref={thumbRef}
          style={{ opacity: 0, top: "0%", height: "0%" }}
          className="absolute inset-x-0 rounded-[2px] bg-slate-300/[0.14] border-y border-white/25"
        />
      </div>

      {/* Interactive Click-to-Jump & Scrub Lane (stops at `right-[6px]` so native 6px scrollbar thumb drags natively) */}
      {markers.length > 0 && (
        <div
          role="presentation"
          title="Click or drag overview ruler to jump across changes"
          onPointerDown={(e) => {
            if (e.button !== 0) return;
            isScrubbingRef.current = true;
            e.currentTarget.setPointerCapture(e.pointerId);
            scrollToPointerY(e.clientY, true);
          }}
          onPointerMove={(e) => {
            if (!isScrubbingRef.current) return;
            scrollToPointerY(e.clientY, false);
          }}
          onPointerUp={(e) => {
            if (!isScrubbingRef.current) return;
            isScrubbingRef.current = false;
            if (e.currentTarget.hasPointerCapture(e.pointerId)) {
              e.currentTarget.releasePointerCapture(e.pointerId);
            }
          }}
          onPointerCancel={(e) => {
            isScrubbingRef.current = false;
            if (e.currentTarget.hasPointerCapture(e.pointerId)) {
              e.currentTarget.releasePointerCapture(e.pointerId);
            }
          }}
          className="z-30 absolute inset-y-0 right-[6px] w-2 sm:w-2.5 cursor-pointer"
        />
      )}
    </>
  );
});

// ── Inline & Frontmatter Subcomponents ───────────────────────────────────────

// InlineWordTokensView: Renders `WordDiffToken[]` inline with rose strikethroughs and emerald underlines
// (used inside modified YAML frontmatter list items and scalar properties so frontmatter never repeats text either).
const InlineWordTokensView = memo(function InlineWordTokensView({
  tokens,
}: {
  tokens: readonly WordDiffToken[];
}) {
  return (
    <span>
      {tokens.map((tok, idx) => {
        if (tok.type === "delete") {
          return (
            <del
              key={idx}
              className="bg-accent-rose/25 text-rose-200 border-b border-accent-rose/60 decoration-accent-rose/85 line-through rounded-xs px-0.5 mx-[0.5px]"
            >
              {tok.value}
            </del>
          );
        }
        if (tok.type === "insert") {
          return (
            <ins
              key={idx}
              className="bg-accent-emerald/25 text-emerald-100 border-b border-accent-emerald/75 no-underline rounded-xs px-0.5 mx-[0.5px] font-medium"
            >
              {tok.value}
            </ins>
          );
        }
        return <span key={idx}>{tok.value}</span>;
      })}
    </span>
  );
});

// InlineModifiedMarkdownBlock: Renders an in-place edited Markdown block ONCE via `<MarkdownMessage />`
// with `rehypeInlineDiff` injecting word-level `<del>` and `<ins>` highlights directly into the rendered AST.
const InlineModifiedMarkdownBlock = memo(function InlineModifiedMarkdownBlock({
  before,
  after,
  splitMode,
  removedLabel,
  addedLabel,
}: {
  before: MarkdownBlock;
  after: MarkdownBlock;
  splitMode: boolean;
  removedLabel: string;
  addedLabel: string;
}) {
  const inlineDiffPlugins = useMemo<PluggableList>(
    () => [[rehypeInlineDiff, { beforeRaw: before.raw }]],
    [before.raw]
  );

  const checkboxFlip = useMemo(
    () => detectTaskCheckboxChange(before.raw, after.raw),
    [before.raw, after.raw]
  );

  // Determine exact scrollbar ruler color ("added" if pure word append, "removed" if pure word deletion, "modified" if both)
  const markerKind = useMemo(
    () => classifyInlineDiffMarkerKind(before.raw, after.raw),
    [before.raw, after.raw]
  );

  // Optional fallback if user explicitly toggles "Before / After" split stacking instead of merged inline diff
  if (splitMode) {
    return (
      <div className="divide-y divide-border-subtle/60">
        <div
          data-diff-marker="removed"
          className="border-l-4 border-accent-rose bg-gradient-to-r from-accent-rose/14 via-accent-rose/8 to-accent-rose/4 px-3 sm:px-3.5 py-2.5 flex items-start gap-2.5 sm:gap-3"
        >
          <div className="flex flex-col items-center gap-1 pt-0.5 shrink-0 select-none">
            <span
              className="w-5 h-5 rounded-md bg-accent-rose/20 border border-accent-rose/45 text-accent-rose font-mono text-xs font-bold flex items-center justify-center"
              title={removedLabel}
            >
              −
            </span>
            <span className="text-[10px] font-mono text-accent-rose/75">
              {formatLineRange(before.startLine, before.endLine)}
            </span>
          </div>
          <div className="min-w-0 flex-1 opacity-90">
            <MarkdownMessage content={before.raw} />
          </div>
        </div>
        <div
          data-diff-marker="added"
          className="border-l-4 border-accent-emerald bg-gradient-to-r from-accent-emerald/14 via-accent-emerald/8 to-accent-emerald/4 px-3 sm:px-3.5 py-2.5 flex items-start gap-2.5 sm:gap-3"
        >
          <div className="flex flex-col items-center gap-1 pt-0.5 shrink-0 select-none">
            <span
              className="w-5 h-5 rounded-md bg-accent-emerald/20 border border-accent-emerald/45 text-accent-emerald font-mono text-xs font-bold flex items-center justify-center"
              title={addedLabel}
            >
              +
            </span>
            <span className="text-[10px] font-mono text-accent-emerald/80">
              {formatLineRange(after.startLine, after.endLine)}
            </span>
          </div>
          <div className="min-w-0 flex-1">
            <MarkdownMessage content={after.raw} />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      data-diff-marker={markerKind}
      className="border-l-4 border-accent-amber/85 bg-gradient-to-r from-accent-amber/10 via-bg-secondary/40 to-transparent px-3 sm:px-3.5 py-2.5 flex items-start gap-2.5 sm:gap-3"
    >
      <div className="flex flex-col items-center gap-1 pt-0.5 shrink-0 select-none">
        <span
          className="w-5 h-5 rounded-md bg-accent-amber/20 border border-accent-amber/45 text-accent-amber font-mono text-xs font-bold flex items-center justify-center"
          title="Modified in-place (red = removed words, green = added words)"
        >
          ~
        </span>
        <span className="text-[10px] font-mono text-accent-amber/80">
          {formatLineRange(after.startLine, after.endLine)}
        </span>
      </div>
      <div className="min-w-0 flex-1 space-y-1.5">
        {checkboxFlip && (
          <span
            className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono border ${
              checkboxFlip === "checked"
                ? "bg-accent-emerald/15 border-accent-emerald/35 text-accent-emerald"
                : "bg-accent-rose/15 border-accent-rose/35 text-accent-rose"
            }`}
          >
            {checkboxFlip === "checked" ? "☑ Marked [x] complete" : "☐ Reopened [ ]"}
          </span>
        )}
        <MarkdownMessage
          content={after.raw}
          extraRehypePlugins={inlineDiffPlugins}
        />
      </div>
    </div>
  );
});

// tableAlignmentClass: Maps parsed GFM column alignment metadata to Tailwind text-align utility classes.
function tableAlignmentClass(alignment: GfmTableAlignment): string {
  if (alignment === "center") return "text-center";
  if (alignment === "right") return "text-right";
  return "text-left";
}

// TableCellMarkdown: Renders a single GFM table cell via `<MarkdownMessage />`, optionally attaching
// cell-scoped `rehypeInlineDiff` when `beforeMarkdown` is provided (preventing cross-cell/cross-row bleed).
const TableCellMarkdown = memo(function TableCellMarkdown({
  markdown,
  beforeMarkdown,
}: {
  markdown: string;
  beforeMarkdown?: string;
}) {
  const inlineDiffPlugins = useMemo<PluggableList | undefined>(
    () => (beforeMarkdown !== undefined ? [[rehypeInlineDiff, { beforeRaw: beforeMarkdown }]] : undefined),
    [beforeMarkdown]
  );

  if (!markdown.trim()) {
    return <span className="text-text-muted/60 select-none">—</span>;
  }

  return (
    <MarkdownMessage
      content={markdown}
      extraRehypePlugins={inlineDiffPlugins}
      className="text-xs leading-snug space-y-1 [&>p]:m-0 [&>p]:text-xs [&>p]:leading-snug"
    />
  );
});

// renderTableCellDiffContent: Renders a single `TableCellDiff` cell with status-appropriate styling and scoped inline diff.
function renderTableCellDiffContent(cell: TableCellDiff, alignment: GfmTableAlignment) {
  const alignCls = tableAlignmentClass(alignment);

  if (cell.status === "unchanged") {
    return (
      <td key={cell.columnIndex} className={`px-3 py-2 align-top ${alignCls}`}>
        <TableCellMarkdown markdown={cell.afterMarkdown} />
      </td>
    );
  }

  if (cell.status === "added") {
    return (
      <td
        key={cell.columnIndex}
        className={`px-3 py-2 align-top bg-accent-emerald/15 text-emerald-100 ${alignCls}`}
      >
        <TableCellMarkdown markdown={cell.afterMarkdown} />
      </td>
    );
  }

  if (cell.status === "removed") {
    return (
      <td
        key={cell.columnIndex}
        className={`px-3 py-2 align-top bg-accent-rose/15 text-rose-200/90 line-through decoration-accent-rose/65 ${alignCls}`}
      >
        <TableCellMarkdown markdown={cell.beforeMarkdown} />
      </td>
    );
  }

  return (
    <td key={cell.columnIndex} className={`px-3 py-2 align-top bg-accent-amber/12 ${alignCls}`}>
      <TableCellMarkdown markdown={cell.afterMarkdown} beforeMarkdown={cell.beforeMarkdown} />
    </td>
  );
}

// InlineModifiedTableBlock: Renders a modified GFM table structurally row-by-row and cell-by-cell
// using `diffGfmTables` + `foldUnchangedTableRows`, isolating deleted/added rows and confining inline
// word highlights strictly within individual edited cells.
const InlineModifiedTableBlock = memo(function InlineModifiedTableBlock({
  before,
  after,
  splitMode,
  expandAllContext,
  removedLabel,
  addedLabel,
}: {
  before: MarkdownBlock;
  after: MarkdownBlock;
  splitMode: boolean;
  expandAllContext: boolean;
  removedLabel: string;
  addedLabel: string;
}) {
  // Scope local row-expansion state by `expandAllContext` so toggling global context resets cleanly without `useEffect` setState.
  const [rowExpansionState, setRowExpansionState] = useState<{
    forGlobalExpand: boolean;
    showAllRows: boolean;
    expandedIndices: Set<number>;
  }>(() => ({
    forGlobalExpand: expandAllContext,
    showAllRows: false,
    expandedIndices: new Set<number>(),
  }));

  const tableDiff = useMemo(
    () => diffGfmTables(before.raw, after.raw, before.startLine, after.startLine),
    [before.raw, after.raw, before.startLine, after.startLine]
  );

  // Stacked fallback (or malformed table fallback): render separate Before (−) and After (+) tables cleanly
  if (splitMode || !tableDiff) {
    return (
      <div className="divide-y divide-border-subtle/60">
        <div
          data-diff-marker="removed"
          className="border-l-4 border-accent-rose bg-gradient-to-r from-accent-rose/14 via-accent-rose/8 to-accent-rose/4 px-3 sm:px-3.5 py-2.5 flex items-start gap-2.5 sm:gap-3"
        >
          <div className="flex flex-col items-center gap-1 pt-0.5 shrink-0 select-none">
            <span
              className="w-5 h-5 rounded-md bg-accent-rose/20 border border-accent-rose/45 text-accent-rose font-mono text-xs font-bold flex items-center justify-center"
              title={removedLabel}
            >
              −
            </span>
            <span className="text-[10px] font-mono text-accent-rose/75">
              {formatLineRange(before.startLine, before.endLine)}
            </span>
          </div>
          <div className="min-w-0 flex-1 opacity-90">
            <MarkdownMessage content={before.raw} />
          </div>
        </div>
        <div
          data-diff-marker="added"
          className="border-l-4 border-accent-emerald bg-gradient-to-r from-accent-emerald/14 via-accent-emerald/8 to-accent-emerald/4 px-3 sm:px-3.5 py-2.5 flex items-start gap-2.5 sm:gap-3"
        >
          <div className="flex flex-col items-center gap-1 pt-0.5 shrink-0 select-none">
            <span
              className="w-5 h-5 rounded-md bg-accent-emerald/20 border border-accent-emerald/45 text-accent-emerald font-mono text-xs font-bold flex items-center justify-center"
              title={addedLabel}
            >
              +
            </span>
            <span className="text-[10px] font-mono text-accent-emerald/80">
              {formatLineRange(after.startLine, after.endLine)}
            </span>
          </div>
          <div className="min-w-0 flex-1">
            <MarkdownMessage content={after.raw} />
          </div>
        </div>
      </div>
    );
  }

  const isCurrentScope = rowExpansionState.forGlobalExpand === expandAllContext;
  const localShowAllRows = isCurrentScope && rowExpansionState.showAllRows;
  const effectiveExpandAll = expandAllContext || localShowAllRows;
  const activeExpandedIndices = isCurrentScope ? rowExpansionState.expandedIndices : undefined;

  const hasFoldableRows = foldUnchangedTableRows(tableDiff.rows, {
    contextRows: 2,
    minFoldRows: 3,
    expandAll: false,
  }).some((seg) => seg.type === "collapsed_rows");

  const displayRows = foldUnchangedTableRows(tableDiff.rows, {
    contextRows: 2,
    minFoldRows: 3,
    expandAll: effectiveExpandAll,
    expandedSegmentIndices: activeExpandedIndices,
  });

  const handleExpandRowSegment = (segmentIndex: number) => {
    setRowExpansionState((prev) => {
      const baseExpanded =
        prev.forGlobalExpand === expandAllContext ? prev.expandedIndices : new Set<number>();
      const nextExpanded = new Set(baseExpanded);
      nextExpanded.add(segmentIndex);
      return {
        forGlobalExpand: expandAllContext,
        showAllRows: prev.forGlobalExpand === expandAllContext ? prev.showAllRows : false,
        expandedIndices: nextExpanded,
      };
    });
  };

  const handleToggleShowAllRows = () => {
    setRowExpansionState((prev) => {
      const prevShowAll = prev.forGlobalExpand === expandAllContext ? prev.showAllRows : false;
      return {
        forGlobalExpand: expandAllContext,
        showAllRows: !prevShowAll,
        expandedIndices: prevShowAll ? new Set<number>() : prev.expandedIndices,
      };
    });
  };

  const { stats } = tableDiff;
  const isPureRowRemoval =
    !tableDiff.headerChanged &&
    stats.removedRows > 0 &&
    stats.addedRows === 0 &&
    stats.modifiedRows === 0;
  const isPureRowAddition =
    !tableDiff.headerChanged &&
    stats.addedRows > 0 &&
    stats.removedRows === 0 &&
    stats.modifiedRows === 0;

  const gutterBadge = isPureRowRemoval ? "−" : isPureRowAddition ? "+" : "~";
  const borderAccentClass = isPureRowRemoval
    ? "border-l-4 border-accent-rose bg-gradient-to-r from-accent-rose/8 via-bg-secondary/40 to-transparent"
    : isPureRowAddition
      ? "border-l-4 border-accent-emerald bg-gradient-to-r from-accent-emerald/8 via-bg-secondary/40 to-transparent"
      : "border-l-4 border-accent-amber/85 bg-gradient-to-r from-accent-amber/8 via-bg-secondary/40 to-transparent";
  const badgeColorClass = isPureRowRemoval
    ? "bg-accent-rose/20 border-accent-rose/45 text-accent-rose"
    : isPureRowAddition
      ? "bg-accent-emerald/20 border-accent-emerald/45 text-accent-emerald"
      : "bg-accent-amber/20 border-accent-amber/45 text-accent-amber";
  const lineColorClass = isPureRowRemoval
    ? "text-accent-rose/75"
    : isPureRowAddition
      ? "text-accent-emerald/80"
      : "text-accent-amber/80";

  return (
    <div className={`${borderAccentClass} px-3 sm:px-3.5 py-2.5 space-y-2`}>
      {/* Compact Table Diff Header Bar */}
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2 flex-wrap">
          <span
            className={`w-5 h-5 rounded-md border font-mono text-xs font-bold flex items-center justify-center shrink-0 select-none ${badgeColorClass}`}
            title="Row-aware table diff"
          >
            {gutterBadge}
          </span>
          <span className={`text-[10px] font-mono ${lineColorClass}`}>
            {formatLineRange(after.startLine, after.endLine)}
          </span>
          <span className="text-[11px] font-mono font-semibold text-text-secondary uppercase tracking-wider">
            Table Diff
          </span>
          {stats.addedRows > 0 && (
            <span className="px-1.5 py-0.5 rounded bg-accent-emerald/15 border border-accent-emerald/35 text-accent-emerald font-mono text-[10px] font-semibold">
              +{stats.addedRows} {stats.addedRows === 1 ? "row" : "rows"}
            </span>
          )}
          {stats.removedRows > 0 && (
            <span className="px-1.5 py-0.5 rounded bg-accent-rose/15 border border-accent-rose/35 text-accent-rose font-mono text-[10px] font-semibold">
              −{stats.removedRows} {stats.removedRows === 1 ? "row" : "rows"}
            </span>
          )}
          {stats.modifiedRows > 0 && (
            <span className="px-1.5 py-0.5 rounded bg-accent-amber/15 border border-accent-amber/35 text-accent-amber font-mono text-[10px] font-semibold">
              ~{stats.modifiedRows} edited
            </span>
          )}
          {stats.unchangedRows > 0 && (
            <span className="text-[10px] font-mono text-text-muted">
              {stats.unchangedRows} unchanged
            </span>
          )}
        </div>

        {hasFoldableRows && !expandAllContext && (
          <button
            type="button"
            onClick={handleToggleShowAllRows}
            className="px-2 py-0.5 rounded-md border border-border-subtle bg-bg-surface/60 hover:border-accent-cyan/40 text-[11px] font-mono text-text-secondary hover:text-accent-cyan transition-colors cursor-pointer"
          >
            {localShowAllRows ? "↕ Fold unchanged" : "⇕ Show all rows"}
          </button>
        )}
      </div>

      {/* Row-Aware & Cell-Scoped GFM Table Surface */}
      <div className="overflow-x-auto rounded-xl border border-border-subtle shadow-md bg-bg-primary/35">
        <table className="w-full text-left border-collapse text-xs">
          <thead className="bg-bg-secondary/90 text-text-secondary border-b border-border-subtle font-semibold">
            <tr data-diff-marker={tableDiff.headerChanged ? "modified" : undefined}>
              <th className="w-16 px-2.5 py-2 font-mono text-[10px] text-text-muted select-none whitespace-nowrap">
                L{tableDiff.afterTable.headerLine}
              </th>
              {tableDiff.headerCells.map((cell) => {
                const alignCls = tableAlignmentClass(tableDiff.alignments[cell.columnIndex] ?? null);
                const cellTint =
                  cell.status === "added"
                    ? "bg-accent-emerald/15 text-emerald-100"
                    : cell.status === "removed"
                      ? "bg-accent-rose/15 text-rose-200/90 line-through"
                      : cell.status === "modified"
                        ? "bg-accent-amber/12"
                        : "";
                return (
                  <th
                    key={`th-${cell.columnIndex}`}
                    className={`px-3 py-2 font-semibold text-text-primary align-top ${alignCls} ${cellTint}`}
                  >
                    {cell.status === "modified" ? (
                      <TableCellMarkdown
                        markdown={cell.afterMarkdown}
                        beforeMarkdown={cell.beforeMarkdown}
                      />
                    ) : cell.status === "removed" ? (
                      <TableCellMarkdown markdown={cell.beforeMarkdown} />
                    ) : (
                      <TableCellMarkdown markdown={cell.afterMarkdown} />
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>

          <tbody>
            {displayRows.map((segment) => {
              if (segment.type === "collapsed_rows") {
                return (
                  <tr key={segment.id} className="border-t border-border-subtle/50 bg-bg-secondary/35">
                    <td colSpan={tableDiff.columnCount + 1} className="p-1.5">
                      <button
                        type="button"
                        onClick={() => handleExpandRowSegment(segment.segmentIndex)}
                        className="w-full py-1 px-2.5 rounded-lg border border-dashed border-border-subtle hover:border-accent-cyan/40 bg-bg-surface/35 hover:bg-bg-surface/70 text-[11px] font-mono text-text-muted hover:text-accent-cyan transition-all flex items-center justify-between gap-2 cursor-pointer"
                        title="Click to expand hidden unchanged table rows"
                      >
                        <span className="flex items-center gap-2">
                          <span className="px-1.5 py-0.5 rounded bg-bg-secondary text-[10px]">
                            ⇕ Expand
                          </span>
                          <span>
                            {segment.hiddenCount} unchanged{" "}
                            {segment.hiddenCount === 1 ? "row" : "rows"}
                          </span>
                        </span>
                        <span className="opacity-75">
                          {formatLineRange(segment.startLine, segment.endLine)}
                        </span>
                      </button>
                    </td>
                  </tr>
                );
              }

              const { rowDiff } = segment;

              if (rowDiff.status === "unchanged") {
                return (
                  <tr
                    key={segment.id}
                    className="border-t border-border-subtle/40 opacity-80 hover:opacity-100 transition-opacity"
                  >
                    <td className="px-2.5 py-2 font-mono text-[10px] text-text-muted select-none whitespace-nowrap align-top">
                      L{rowDiff.row.lineNumber}
                    </td>
                    {Array.from({ length: tableDiff.columnCount }, (_, colIdx) => (
                      <td
                        key={`u-${colIdx}`}
                        className={`px-3 py-2 align-top ${tableAlignmentClass(
                          tableDiff.alignments[colIdx] ?? null
                        )}`}
                      >
                        <TableCellMarkdown markdown={rowDiff.row.cells[colIdx] ?? ""} />
                      </td>
                    ))}
                  </tr>
                );
              }

              if (rowDiff.status === "removed") {
                return (
                  <tr
                    key={segment.id}
                    data-diff-marker="removed"
                    className="border-t border-accent-rose/30 bg-accent-rose/12 text-rose-200/90"
                  >
                    <td
                      className="px-2.5 py-2 font-mono text-[10px] text-accent-rose font-semibold select-none whitespace-nowrap align-top border-l-3 border-accent-rose"
                      title={removedLabel}
                    >
                      − L{rowDiff.row.lineNumber}
                    </td>
                    {Array.from({ length: tableDiff.columnCount }, (_, colIdx) => (
                      <td
                        key={`r-${colIdx}`}
                        className={`px-3 py-2 align-top line-through decoration-accent-rose/65 ${tableAlignmentClass(
                          tableDiff.alignments[colIdx] ?? null
                        )}`}
                      >
                        <TableCellMarkdown markdown={rowDiff.row.cells[colIdx] ?? ""} />
                      </td>
                    ))}
                  </tr>
                );
              }

              if (rowDiff.status === "added") {
                return (
                  <tr
                    key={segment.id}
                    data-diff-marker="added"
                    className="border-t border-accent-emerald/30 bg-accent-emerald/12 text-emerald-100"
                  >
                    <td
                      className="px-2.5 py-2 font-mono text-[10px] text-accent-emerald font-semibold select-none whitespace-nowrap align-top border-l-3 border-accent-emerald"
                      title={addedLabel}
                    >
                      + L{rowDiff.row.lineNumber}
                    </td>
                    {Array.from({ length: tableDiff.columnCount }, (_, colIdx) => (
                      <td
                        key={`a-${colIdx}`}
                        className={`px-3 py-2 align-top ${tableAlignmentClass(
                          tableDiff.alignments[colIdx] ?? null
                        )}`}
                      >
                        <TableCellMarkdown markdown={rowDiff.row.cells[colIdx] ?? ""} />
                      </td>
                    ))}
                  </tr>
                );
              }

              // `modified` row: amber left gutter + per-cell diff status with cell-scoped `rehypeInlineDiff`
              return (
                <tr
                  key={segment.id}
                  data-diff-marker={rowDiff.markerKind}
                  className="border-t border-accent-amber/30 bg-accent-amber/[0.06]"
                >
                  <td
                    className="px-2.5 py-2 font-mono text-[10px] text-accent-amber font-semibold select-none whitespace-nowrap align-top border-l-3 border-accent-amber"
                    title="Modified row (inline highlights scoped per cell)"
                  >
                    ~ L{rowDiff.after.lineNumber}
                  </td>
                  {rowDiff.cells.map((cell) =>
                    renderTableCellDiffContent(cell, tableDiff.alignments[cell.columnIndex] ?? null)
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
});

// FrontmatterListFieldDiffView: Renders an array YAML property (like `instructions:`, `tags:`, `aliases:`)
// showing ONLY the added, removed, or inline-modified items by default and folding untouched items behind a click!
const FrontmatterListFieldDiffView = memo(function FrontmatterListFieldDiffView({
  field,
}: {
  field: FrontmatterFieldDiff;
}) {
  const [showUnchangedItems, setShowUnchangedItems] = useState(false);
  const items = field.listDiffs ?? [];
  const unchangedCount = items.filter((i) => i.status === "unchanged").length;
  const visibleItems = showUnchangedItems
    ? items
    : items.filter((i) => i.status !== "unchanged");

  return (
    <div className="space-y-1.5 min-w-0">
      <ul className="space-y-1.5">
        {visibleItems.map((item, idx) => {
          if (item.status === "unchanged") {
            return (
              <li
                key={`u-${idx}`}
                className="px-2.5 py-1 rounded-md bg-bg-surface/25 border border-border-subtle/50 text-text-muted flex items-start gap-2 leading-relaxed"
              >
                <span className="font-mono text-text-muted select-none shrink-0">•</span>
                <span className="break-words">{item.value}</span>
              </li>
            );
          }
          if (item.status === "added") {
            return (
              <li
                key={`a-${idx}`}
                data-diff-marker="added"
                className="px-2.5 py-1.5 rounded-md bg-accent-emerald/12 border border-accent-emerald/30 text-emerald-100 flex items-start gap-2 leading-relaxed"
              >
                <span className="font-mono text-accent-emerald font-bold select-none shrink-0">+</span>
                <span className="break-words">{item.value}</span>
              </li>
            );
          }
          if (item.status === "removed") {
            return (
              <li
                key={`r-${idx}`}
                data-diff-marker="removed"
                className="px-2.5 py-1.5 rounded-md bg-accent-rose/12 border border-accent-rose/30 text-rose-200/90 flex items-start gap-2 leading-relaxed"
              >
                <span className="font-mono text-accent-rose font-bold select-none shrink-0">−</span>
                <span className="line-through decoration-accent-rose/70 break-words">{item.value}</span>
              </li>
            );
          }
          // `modified` array item: render ONCE with inline word-level `<del>` / `<ins>` tokens
          return (
            <li
              key={`m-${idx}`}
              data-diff-marker={classifyWordDiffTokensKind(item.tokens)}
              className="px-2.5 py-1.5 rounded-md bg-accent-amber/8 border border-accent-amber/30 text-text-primary flex items-start gap-2 leading-relaxed"
            >
              <span className="font-mono text-accent-amber font-bold select-none shrink-0">~</span>
              <div className="break-words min-w-0">
                <InlineWordTokensView tokens={item.tokens} />
              </div>
            </li>
          );
        })}
      </ul>

      {unchangedCount > 0 && (
        <button
          type="button"
          onClick={() => setShowUnchangedItems((prev) => !prev)}
          className="text-[11px] font-mono text-text-muted hover:text-accent-cyan transition-colors cursor-pointer inline-flex items-center gap-1 pt-0.5"
        >
          <span>{showUnchangedItems ? "▴" : "▾"}</span>
          <span>
            {showUnchangedItems
              ? `Hide ${unchangedCount} unchanged ${unchangedCount === 1 ? "item" : "items"}`
              : `${unchangedCount} unchanged ${unchangedCount === 1 ? "item" : "items"} hidden — click to show`}
          </span>
        </button>
      )}
    </div>
  );
});

// FrontmatterDiffCard: Renders YAML frontmatter changes without repeating untouched rules or scalar paragraphs
const FrontmatterDiffCard = memo(function FrontmatterDiffCard({
  changed,
  proposedRaw,
  originalRaw,
  fields,
}: {
  changed: boolean;
  proposedRaw: string | null;
  originalRaw: string | null;
  fields: readonly FrontmatterFieldDiff[];
}) {
  const [showUnchangedFields, setShowUnchangedFields] = useState(false);

  // If frontmatter did not change at all, reuse the sleek auto-collapsed NoteFrontmatter metadata bar
  if (!changed && proposedRaw) {
    return <NoteFrontmatter rawYaml={proposedRaw} />;
  }

  const changedFields = fields.filter((f) => f.status !== "unchanged");
  const unchangedCount = fields.length - changedFields.length;
  const visibleFields = showUnchangedFields ? fields : changedFields;
  const rawOnlyChange = changed && changedFields.length === 0;

  return (
    <div className="rounded-xl border border-accent-amber/30 bg-bg-secondary/50 overflow-hidden shadow-md">
      <div className="px-4 py-2.5 border-b border-border-subtle/70 flex items-center justify-between gap-2 flex-wrap bg-accent-amber/5">
        <div className="flex items-center gap-2">
          <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md text-[0.7rem] font-semibold tracking-wider uppercase bg-accent-amber/15 border border-accent-amber/35 text-accent-amber">
            <span>🏷️</span>
            <span>Frontmatter Diff</span>
          </span>
          <span className="text-xs font-mono text-text-muted">
            {rawOnlyChange
              ? "YAML formatting modified"
              : `${changedFields.length} ${changedFields.length === 1 ? "property" : "properties"} changed`}
          </span>
        </div>

        {unchangedCount > 0 && (
          <button
            type="button"
            onClick={() => setShowUnchangedFields((prev) => !prev)}
            className="text-[11px] font-mono text-text-muted hover:text-accent-cyan transition-colors cursor-pointer"
          >
            {showUnchangedFields
              ? "Hide unchanged fields"
              : `Show ${unchangedCount} unchanged ${unchangedCount === 1 ? "field" : "fields"}`}
          </button>
        )}
      </div>

      {rawOnlyChange ? (
        <div className="p-3.5 space-y-2 font-mono text-xs">
          {originalRaw && (
            <pre
              data-diff-marker="removed"
              className="p-2.5 rounded-lg bg-accent-rose/10 border border-accent-rose/30 text-rose-200 whitespace-pre-wrap break-words"
            >
              {originalRaw}
            </pre>
          )}
          {proposedRaw && (
            <pre
              data-diff-marker="added"
              className="p-2.5 rounded-lg bg-accent-emerald/10 border border-accent-emerald/30 text-emerald-200 whitespace-pre-wrap break-words"
            >
              {proposedRaw}
            </pre>
          )}
        </div>
      ) : (
        <div className="divide-y divide-border-subtle/50 text-xs">
          {visibleFields.map((field) => {
            if (field.status === "unchanged") {
              return (
                <div
                  key={field.key}
                  className="px-4 py-2 grid grid-cols-1 sm:grid-cols-[140px_1fr] gap-1 sm:gap-3 text-text-muted"
                >
                  <span className="font-mono">{field.key}:</span>
                  <span className="break-words">{field.afterText}</span>
                </div>
              );
            }

            if (field.status === "added") {
              return (
                <div
                  key={field.key}
                  data-diff-marker={field.listDiffs ? undefined : "added"}
                  className="px-4 py-2.5 grid grid-cols-1 sm:grid-cols-[140px_1fr] gap-1.5 sm:gap-3 bg-accent-emerald/10 border-l-3 border-accent-emerald"
                >
                  <span className="font-mono font-semibold text-accent-emerald">
                    + {field.key}:
                  </span>
                  {field.listDiffs ? (
                    <FrontmatterListFieldDiffView field={field} />
                  ) : (
                    <span className="text-emerald-100 break-words">{field.afterText}</span>
                  )}
                </div>
              );
            }

            if (field.status === "removed") {
              return (
                <div
                  key={field.key}
                  data-diff-marker={field.listDiffs ? undefined : "removed"}
                  className="px-4 py-2.5 grid grid-cols-1 sm:grid-cols-[140px_1fr] gap-1.5 sm:gap-3 bg-accent-rose/10 border-l-3 border-accent-rose"
                >
                  <span className="font-mono font-semibold text-accent-rose">
                    − {field.key}:
                  </span>
                  {field.listDiffs ? (
                    <FrontmatterListFieldDiffView field={field} />
                  ) : (
                    <span className="text-rose-200/90 line-through break-words">
                      {field.beforeText}
                    </span>
                  )}
                </div>
              );
            }

            // Modified field: list fields tag individual changed list items; scalar fields tag this row directly
            const scalarMarker = field.scalarTokens
              ? classifyWordDiffTokensKind(field.scalarTokens)
              : "modified";

            return (
              <div
                key={field.key}
                data-diff-marker={field.listDiffs ? undefined : scalarMarker}
                className="px-4 py-2.5 grid grid-cols-1 sm:grid-cols-[140px_1fr] gap-1.5 sm:gap-3 bg-bg-surface/30 border-l-3 border-accent-amber"
              >
                <span className="font-mono font-semibold text-accent-amber pt-0.5">
                  ~ {field.key}:
                </span>
                {field.listDiffs ? (
                  <FrontmatterListFieldDiffView field={field} />
                ) : field.scalarTokens ? (
                  <div className="px-2.5 py-1.5 rounded-md bg-accent-amber/8 border border-accent-amber/25 text-text-primary break-words leading-relaxed">
                    <InlineWordTokensView tokens={field.scalarTokens} />
                  </div>
                ) : (
                  <div className="space-y-1 min-w-0">
                    <div className="px-2 py-1 rounded bg-accent-rose/12 border border-accent-rose/25 text-rose-200/90 break-words">
                      − {field.beforeText}
                    </div>
                    <div className="px-2 py-1 rounded bg-accent-emerald/12 border border-accent-emerald/25 text-emerald-100 break-words">
                      + {field.afterText}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
});

const RenderedMarkdownDiff = memo(
  forwardRef<RenderedMarkdownDiffHandle, RenderedMarkdownDiffProps>(function RenderedMarkdownDiff(
    {
      originalContent,
      proposedContent,
      actionType,
      destinationFile,
      removedLabel = "Removed",
      addedLabel = "Added",
      onSwitchToRawDiff,
      precomputedDiff,
      hideToolbar = false,
      hideUnchangedFrontmatter = true,
      splitBeforeAfter: controlledSplitBeforeAfter,
      onToggleSplitBeforeAfter,
      expandAllContext: controlledExpandAllContext,
      onToggleExpandAllContext,
      defaultContextBlocks = 1,
      onHunkStateChange,
    },
    ref
  ) {
    const scrollContainerRef = useRef<HTMLDivElement | null>(null);
    const contentRef = useRef<HTMLDivElement | null>(null);
    // focusedHunkTimerRef: Clears transient amber pulse ring after jumping to a hunk via toolbar/keyboard
    const focusedHunkTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    // lastReportedHunkStateRef: Deduplicates scroll-driven hunk notifications so parent toolbar only re-renders on hunk index boundaries
    const lastReportedHunkStateRef = useRef<{ active: number; total: number }>({ active: 0, total: 0 });
    const activeHunkIndexRef = useRef<number>(0);

    // Uncontrolled internal fallbacks when parent does not manage `expandAllContext` or `splitBeforeAfter`
    const [internalExpandAllContext, setInternalExpandAllContext] = useState(false);
    // expandedChunkIds: Tracks individual folded dividers that the reviewer clicked to expand
    const [expandedChunkIds, setExpandedChunkIds] = useState<Set<string>>(() => new Set());
    // splitBeforeAfter: Defaults to `false` (merged inline word diff on modified blocks so text is never repeated).
    // Reviewers can optionally toggle `Stack −/+` if they ever want to see the full before/after blocks stacked separately.
    const [internalSplitBeforeAfter, setInternalSplitBeforeAfter] = useState(false);
    // highlightedHunkIndex: 0-based index of the hunk most recently jumped to via `↑ / ↓` or `n / p`
    const [highlightedHunkIndex, setHighlightedHunkIndex] = useState<number | null>(null);

    const expandAllContext =
      controlledExpandAllContext !== undefined ? controlledExpandAllContext : internalExpandAllContext;
    const splitBeforeAfter =
      controlledSplitBeforeAfter !== undefined ? controlledSplitBeforeAfter : internalSplitBeforeAfter;

    // Reuse parent's precomputed diff model when supplied; otherwise compute locally (e.g. inside 3-way conflict view)
    const docDiff = useMemo(
      () => precomputedDiff ?? computeMarkdownDocumentDiff(originalContent, proposedContent),
      [precomputedDiff, originalContent, proposedContent]
    );

    const minFoldBlocks = Math.max(2, defaultContextBlocks + 1);

    const displaySegments = useMemo(
      () =>
        foldUnchangedDiffChunks(docDiff.chunks, {
          contextBlocks: defaultContextBlocks,
          minFoldBlocks,
          expandAll: expandAllContext,
          expandedChunkIds,
        }),
      [docDiff.chunks, defaultContextBlocks, minFoldBlocks, expandAllContext, expandedChunkIds]
    );

    const handleExpandChunk = useCallback((chunkId: string) => {
      setExpandedChunkIds((prev) => {
        const next = new Set(prev);
        next.add(chunkId);
        return next;
      });
    }, []);

    const handleToggleExpandAll = useCallback(() => {
      if (onToggleExpandAllContext) {
        if (expandAllContext) {
          setExpandedChunkIds(new Set());
        }
        onToggleExpandAllContext();
        return;
      }
      setInternalExpandAllContext((prev) => {
        const next = !prev;
        if (!next) {
          setExpandedChunkIds(new Set());
        }
        return next;
      });
    }, [onToggleExpandAllContext, expandAllContext]);

    const handleToggleSplitMode = useCallback(() => {
      if (onToggleSplitBeforeAfter) {
        onToggleSplitBeforeAfter();
        return;
      }
      setInternalSplitBeforeAfter((prev) => !prev);
    }, [onToggleSplitBeforeAfter]);

    const normAction = (actionType || "").toLowerCase().replace(/_file$/, "").trim();
    const isPureCreation =
      (normAction === "create" || normAction === "write" || !originalContent.trim()) &&
      Boolean(proposedContent.trim());
    const isDeletion = normAction === "delete";

    const hasFoldableContext = useMemo(
      () =>
        hasFoldableDiffContext(docDiff.chunks, {
          contextBlocks: defaultContextBlocks,
          minFoldBlocks,
          tableContextRows: 2,
          tableMinFoldRows: 3,
        }),
      [docDiff.chunks, defaultContextBlocks, minFoldBlocks]
    );

    // Total navigable `[data-diff-hunk]` targets: 1 frontmatter diff card (if changed) + all body change segments
    const totalNavigableHunks = useMemo(() => {
      const fmHunks = docDiff.hasAnyFrontmatter && docDiff.frontmatterChanged ? 1 : 0;
      const bodyHunks = displaySegments.filter((s) => s.type === "change").length;
      return fmHunks + bodyHunks;
    }, [docDiff.hasAnyFrontmatter, docDiff.frontmatterChanged, displaySegments]);

    // Helper notifying parent unified toolbar only when `(active, total)` changes
    const reportHunkState = useCallback(
      (active1Based: number, total: number) => {
        const prev = lastReportedHunkStateRef.current;
        if (prev.active === active1Based && prev.total === total) return;
        lastReportedHunkStateRef.current = { active: active1Based, total };
        onHunkStateChange?.(active1Based, total);
      },
      [onHunkStateChange]
    );

    // Smooth-scrolls a 0-based `[data-diff-hunk]` element into the upper reading zone and flashes an amber focus ring
    const jumpToHunkIndex = useCallback(
      (targetIdx: number) => {
        const container = scrollContainerRef.current;
        if (!container || totalNavigableHunks <= 0) return;
        const hunkEls = container.querySelectorAll<HTMLElement>("[data-diff-hunk]");
        if (hunkEls.length === 0) return;

        const clamped = ((targetIdx % hunkEls.length) + hunkEls.length) % hunkEls.length;
        const targetEl = hunkEls[clamped];
        if (!targetEl) return;

        const containerRect = container.getBoundingClientRect();
        const elRect = targetEl.getBoundingClientRect();
        const targetDocTop = elRect.top - containerRect.top + container.scrollTop;
        const desiredScrollTop = Math.max(0, targetDocTop - Math.min(48, container.clientHeight * 0.14));

        activeHunkIndexRef.current = clamped;
        reportHunkState(clamped + 1, hunkEls.length);
        setHighlightedHunkIndex(clamped);

        if (focusedHunkTimerRef.current) {
          clearTimeout(focusedHunkTimerRef.current);
        }
        focusedHunkTimerRef.current = setTimeout(() => {
          setHighlightedHunkIndex(null);
          focusedHunkTimerRef.current = null;
        }, 1200);

        container.scrollTo({ top: desiredScrollTop, behavior: "smooth" });
      },
      [totalNavigableHunks, reportHunkState]
    );

    const jumpToHunk = useCallback(
      (direction: 1 | -1) => {
        if (totalNavigableHunks <= 0) return;
        const nextIdx = activeHunkIndexRef.current + direction;
        jumpToHunkIndex(nextIdx);
      },
      [totalNavigableHunks, jumpToHunkIndex]
    );

    useImperativeHandle(
      ref,
      () => ({
        jumpToHunk,
        jumpToHunkIndex,
      }),
      [jumpToHunk, jumpToHunkIndex]
    );

    // Track which hunk is currently nearest the top reading line during manual wheel/thumb scrolling
    useEffect(() => {
      const container = scrollContainerRef.current;
      if (!container) return;

      if (totalNavigableHunks === 0) {
        activeHunkIndexRef.current = 0;
        reportHunkState(0, 0);
        return;
      }

      let rafId: number | null = null;
      const syncActiveHunkFromScroll = () => {
        rafId = null;
        const activeContainer = scrollContainerRef.current;
        if (!activeContainer) return;
        const hunkEls = activeContainer.querySelectorAll<HTMLElement>("[data-diff-hunk]");
        if (hunkEls.length === 0) {
          reportHunkState(0, 0);
          return;
        }
        const readingAnchorY = activeContainer.getBoundingClientRect().top + activeContainer.clientHeight * 0.28;
        let bestIdx = 0;
        for (let i = 0; i < hunkEls.length; i++) {
          const rect = hunkEls[i].getBoundingClientRect();
          if (rect.top <= readingAnchorY) {
            bestIdx = i;
          } else {
            break;
          }
        }
        activeHunkIndexRef.current = bestIdx;
        reportHunkState(bestIdx + 1, hunkEls.length);
      };

      syncActiveHunkFromScroll();

      const onScroll = () => {
        if (rafId !== null) return;
        rafId = window.requestAnimationFrame(syncActiveHunkFromScroll);
      };

      container.addEventListener("scroll", onScroll, { passive: true });
      return () => {
        if (rafId !== null) window.cancelAnimationFrame(rafId);
        container.removeEventListener("scroll", onScroll);
      };
    }, [totalNavigableHunks, displaySegments.length, reportHunkState]);

    useEffect(() => {
      return () => {
        if (focusedHunkTimerRef.current) {
          clearTimeout(focusedHunkTimerRef.current);
        }
      };
    }, []);

    // Show YAML frontmatter inside the diff canvas ONLY when frontmatter actually changed or caller explicitly unhid unchanged metadata
    const shouldRenderFrontmatter =
      docDiff.hasAnyFrontmatter && (docDiff.frontmatterChanged || !hideUnchangedFrontmatter);

    // Fingerprint of view states that affect rendered DOM block positions for the scrollbar overview ruler
    const layoutSignature = `${originalContent.length}:${proposedContent.length}:${displaySegments.length}:${expandedChunkIds.size}:${expandAllContext ? 1 : 0}:${splitBeforeAfter ? 1 : 0}:${shouldRenderFrontmatter ? 1 : 0}`;

    // Running counter assigning monotonic 0-based `data-diff-hunk` indices across frontmatter + body change segments
    let nextHunkCounter = 0;
    const fmHunkIndex =
      docDiff.hasAnyFrontmatter && docDiff.frontmatterChanged ? nextHunkCounter++ : null;

    return (
      <div className="relative flex-1 min-h-0 flex overflow-hidden">
        {/* Scrollable Document Viewport (`pr-5 sm:pr-7` leaves breathing room beside the right overview ruler) */}
        <div
          ref={scrollContainerRef}
          className="flex-1 min-h-0 overflow-y-auto px-3 py-2.5 pr-5 sm:px-4 sm:py-3 sm:pr-6 md:px-5 md:py-3.5 md:pr-7 bg-bg-primary/40"
        >
          <div ref={contentRef} className="max-w-5xl mx-auto space-y-2.5">
            {/* ── Relocation Banner (for `move_file`) ─────────────────────── */}
            {destinationFile && (
              <div className="px-3 py-2 rounded-lg border border-accent-violet/35 bg-accent-violet/10 text-accent-violet text-xs font-mono flex items-center gap-2">
                <span>📦</span>
                <span className="break-all">Relocating to: {destinationFile}</span>
              </div>
            )}

            {/* ── Scheduled Deletion Banner ────────────────────────────────── */}
            {isDeletion && (
              <div className="px-3.5 py-2.5 rounded-xl border border-accent-rose/40 bg-accent-rose/10 text-accent-rose flex items-start gap-2.5">
                <span className="text-base leading-none pt-0.5">🗑️</span>
                <div className="text-xs leading-relaxed">
                  <p className="font-semibold">Scheduled for Deletion</p>
                  <p className="opacity-90">
                    Approving this ticket removes the note from disk (recoverable via the Undo ledger). Every block being removed is shown below.
                  </p>
                </div>
              </div>
            )}

            {/* ── Standalone Summary Scorecard & View Controls Toolbar (hidden when `/hitl` renders Unified Sticky Toolbar) ── */}
            {!hideToolbar && (
              <div className="px-3.5 py-2 rounded-xl border border-border-subtle bg-bg-secondary/70 backdrop-blur-md flex items-center justify-between gap-2.5 flex-wrap shadow-sm">
                {/* Left: Diff Stats */}
                <div className="flex items-center gap-2 flex-wrap text-xs font-mono">
                  {isPureCreation ? (
                    <span className="px-2 py-0.5 rounded-md bg-accent-emerald/15 border border-accent-emerald/35 text-accent-emerald font-semibold">
                      ✨ New Note (+{docDiff.stats.addedLines} lines)
                    </span>
                  ) : (
                    <>
                      <span
                        className="px-2 py-0.5 rounded-md bg-accent-emerald/15 border border-accent-emerald/35 text-accent-emerald font-semibold"
                        title={`${addedLabel}: ${docDiff.stats.addedLines} lines`}
                      >
                        +{docDiff.stats.addedLines}
                      </span>
                      <span
                        className="px-2 py-0.5 rounded-md bg-accent-rose/15 border border-accent-rose/35 text-accent-rose font-semibold"
                        title={`${removedLabel}: ${docDiff.stats.removedLines} lines`}
                      >
                        −{docDiff.stats.removedLines}
                      </span>
                      <span className="text-text-muted text-[11px]">
                        {docDiff.stats.changeHunks}{" "}
                        {docDiff.stats.changeHunks === 1 ? "hunk" : "hunks"}
                        {docDiff.frontmatterChanged ? " · frontmatter edited" : ""}
                      </span>
                    </>
                  )}
                </div>

                {/* Right: Hunk Jumper, Inline vs Stacked Toggle & Full Context Toggle */}
                <div className="flex items-center gap-1.5 flex-wrap">
                  {totalNavigableHunks > 1 && (
                    <div className="inline-flex items-center rounded-lg border border-border-subtle bg-bg-surface/60 text-xs font-mono overflow-hidden">
                      <button
                        type="button"
                        onClick={() => jumpToHunk(-1)}
                        className="px-2 py-1 text-text-secondary hover:text-accent-amber hover:bg-bg-surface transition-colors cursor-pointer"
                        title="Previous change hunk"
                        aria-label="Previous change hunk"
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        onClick={() => jumpToHunk(1)}
                        className="px-2 py-1 border-l border-border-subtle text-text-secondary hover:text-accent-amber hover:bg-bg-surface transition-colors cursor-pointer"
                        title="Next change hunk"
                        aria-label="Next change hunk"
                      >
                        ↓
                      </button>
                    </div>
                  )}

                  {docDiff.stats.modifiedBlocks > 0 && (
                    <button
                      type="button"
                      onClick={handleToggleSplitMode}
                      className={`px-2.5 py-1 rounded-lg text-xs font-medium border transition-colors cursor-pointer flex items-center gap-1.5 ${
                        splitBeforeAfter
                          ? "bg-accent-amber/15 border-accent-amber/40 text-accent-amber"
                          : "bg-bg-surface/60 border-border-subtle text-text-secondary hover:text-text-primary"
                      }`}
                      title={
                        splitBeforeAfter
                          ? "Merge modified paragraphs into a single inline word-diff block"
                          : "Show separate full Before (−) and After (+) blocks instead of merged inline word diffs"
                      }
                    >
                      <span>{splitBeforeAfter ? "⇄" : "✦"}</span>
                      <span>{splitBeforeAfter ? "Merged inline" : "Stack −/+"}</span>
                    </button>
                  )}

                  {hasFoldableContext && (
                    <button
                      type="button"
                      onClick={handleToggleExpandAll}
                      className={`px-2.5 py-1 rounded-lg text-xs font-medium border transition-colors cursor-pointer flex items-center gap-1.5 ${
                        expandAllContext
                          ? "bg-accent-violet/15 border-accent-violet/40 text-accent-violet"
                          : "bg-bg-surface/60 border-border-subtle text-text-secondary hover:text-text-primary"
                      }`}
                      title={
                        expandAllContext
                          ? "Collapse distant unchanged sections around edits"
                          : "Expand full note context around edits"
                      }
                    >
                      <span>{expandAllContext ? "↕" : "⇕"}</span>
                      <span>{expandAllContext ? "Fold unchanged" : "Full note context"}</span>
                    </button>
                  )}
                </div>
              </div>
            )}

            {/* ── Unified Document Surface ────────────────────────────────── */}
            <article className="w-full rounded-xl border border-border-subtle/80 bg-bg-card/85 backdrop-blur-md shadow-xl overflow-hidden">
              {/* YAML Frontmatter Section (omitted by default when unchanged so edits sit right at the top of the viewport) */}
              {shouldRenderFrontmatter && (
                <div
                  data-diff-hunk={fmHunkIndex !== null ? fmHunkIndex : undefined}
                  className={`p-3 sm:p-4 pb-1 sm:pb-2 transition-shadow duration-300 ${
                    fmHunkIndex !== null && highlightedHunkIndex === fmHunkIndex
                      ? "ring-2 ring-inset ring-accent-amber/70"
                      : ""
                  }`}
                >
                  <FrontmatterDiffCard
                    changed={docDiff.frontmatterChanged}
                    originalRaw={docDiff.originalFrontmatterRaw}
                    proposedRaw={docDiff.proposedFrontmatterRaw}
                    fields={docDiff.frontmatterDiffs}
                  />
                </div>
              )}

              {/* Whitespace-only or zero-block-change notice */}
              {docDiff.identical && (
                <div className="p-6 text-center text-sm text-text-secondary space-y-2">
                  <p className="font-medium text-text-primary">
                    No visible Markdown block differences detected.
                  </p>
                  {(originalContent || "") !== (proposedContent || "") && (
                    <p className="text-xs text-text-muted">
                      Only trailing whitespace or line endings changed.{" "}
                      {onSwitchToRawDiff && (
                        <button
                          type="button"
                          onClick={onSwitchToRawDiff}
                          className="text-accent-cyan underline hover:opacity-90 cursor-pointer"
                        >
                          Inspect in Raw Unified Diff →
                        </button>
                      )}
                    </p>
                  )}
                </div>
              )}

              {/* Unified Stream of Unchanged Context, Folded Dividers, and Inline/Block Change Hunks */}
              {!docDiff.identical && (
                <div className="p-3 sm:p-4 md:p-5 space-y-2.5">
                  {displaySegments.map((segment) => {
                    // 1. Folded Unchanged Context Divider
                    if (segment.type === "collapsed") {
                      const firstHeading = segment.blocks.find((b) => b.kind === "heading");
                      const headingHint = firstHeading
                        ? firstHeading.raw.replace(/^#{1,6}\s+/, "").trim()
                        : null;

                      return (
                        <button
                          key={segment.id}
                          type="button"
                          onClick={() => handleExpandChunk(segment.chunkId)}
                          className="w-full py-1.5 px-3 rounded-lg border border-dashed border-border-subtle hover:border-accent-cyan/40 bg-bg-secondary/40 hover:bg-bg-surface/60 text-xs font-mono text-text-muted hover:text-accent-cyan transition-all flex items-center justify-between gap-3 cursor-pointer group"
                          title="Click to expand hidden unchanged blocks"
                        >
                          <span className="flex items-center gap-2 truncate">
                            <span className="px-1.5 py-0.5 rounded bg-bg-surface text-[10px] group-hover:text-accent-cyan">
                              ⇕ Expand
                            </span>
                            <span className="truncate">
                              {segment.hiddenCount} unchanged{" "}
                              {segment.hiddenCount === 1 ? "block" : "blocks"}
                              {headingHint ? ` · "${headingHint}"` : ""}
                            </span>
                          </span>
                          <span className="text-[11px] opacity-75 shrink-0">
                            {formatLineRange(segment.startLine, segment.endLine)}
                          </span>
                        </button>
                      );
                    }

                    // 2. Unchanged Context Blocks
                    if (segment.type === "unchanged") {
                      const combinedRaw = joinBlocksRaw(segment.blocks);
                      return (
                        <div
                          key={segment.id}
                          className="px-2.5 sm:px-3.5 py-0.5 opacity-85 hover:opacity-100 transition-opacity"
                        >
                          <MarkdownMessage content={combinedRaw} />
                        </div>
                      );
                    }

                    // 3. Change Hunk: Render ordered `modified` (single inline block!), `removed` (`−`), and `added` (`+`) items
                    const hunkIndex = nextHunkCounter++;
                    const isFocusedHunk = highlightedHunkIndex === hunkIndex;

                    return (
                      <div
                        key={segment.id}
                        data-diff-hunk={hunkIndex}
                        className={`rounded-xl border overflow-hidden shadow-lg bg-bg-secondary/35 divide-y divide-border-subtle/60 transition-all duration-300 ${
                          isFocusedHunk
                            ? "border-accent-amber/80 ring-2 ring-accent-amber/55 shadow-[0_0_22px_rgba(251,191,36,0.2)]"
                            : "border-border-subtle/90"
                        }`}
                      >
                        {segment.items.map((item, itemIdx) => {
                          if (item.type === "modified") {
                            if (item.before.kind === "table" && item.after.kind === "table") {
                              return (
                                <InlineModifiedTableBlock
                                  key={`tbl-${itemIdx}-${item.after.startLine}`}
                                  before={item.before}
                                  after={item.after}
                                  splitMode={splitBeforeAfter}
                                  expandAllContext={expandAllContext}
                                  removedLabel={removedLabel}
                                  addedLabel={addedLabel}
                                />
                              );
                            }
                            return (
                              <InlineModifiedMarkdownBlock
                                key={`mod-${itemIdx}-${item.after.startLine}`}
                                before={item.before}
                                after={item.after}
                                splitMode={splitBeforeAfter}
                                removedLabel={removedLabel}
                                addedLabel={addedLabel}
                              />
                            );
                          }

                          if (item.type === "removed") {
                            return (
                              <div
                                key={`rem-${itemIdx}-${item.block.startLine}`}
                                data-diff-marker="removed"
                                className="border-l-4 border-accent-rose bg-gradient-to-r from-accent-rose/14 via-accent-rose/8 to-accent-rose/4 px-3 sm:px-3.5 py-2.5 flex items-start gap-2.5 sm:gap-3"
                              >
                                <div className="flex flex-col items-center gap-1 pt-0.5 shrink-0 select-none">
                                  <span
                                    className="w-5 h-5 rounded-md bg-accent-rose/20 border border-accent-rose/45 text-accent-rose font-mono text-xs font-bold flex items-center justify-center"
                                    title={removedLabel}
                                  >
                                    −
                                  </span>
                                  <span className="text-[10px] font-mono text-accent-rose/75">
                                    {formatLineRange(item.block.startLine, item.block.endLine)}
                                  </span>
                                </div>
                                <div className="min-w-0 flex-1 opacity-90">
                                  <MarkdownMessage content={item.block.raw} />
                                </div>
                              </div>
                            );
                          }

                          // `added`
                          return (
                            <div
                              key={`add-${itemIdx}-${item.block.startLine}`}
                              data-diff-marker="added"
                              className="border-l-4 border-accent-emerald bg-gradient-to-r from-accent-emerald/14 via-accent-emerald/8 to-accent-emerald/4 px-3 sm:px-3.5 py-2.5 flex items-start gap-2.5 sm:gap-3"
                            >
                              <div className="flex flex-col items-center gap-1 pt-0.5 shrink-0 select-none">
                                <span
                                  className="w-5 h-5 rounded-md bg-accent-emerald/20 border border-accent-emerald/45 text-accent-emerald font-mono text-xs font-bold flex items-center justify-center"
                                  title={addedLabel}
                                >
                                  +
                                </span>
                                <span className="text-[10px] font-mono text-accent-emerald/80">
                                  {formatLineRange(item.block.startLine, item.block.endLine)}
                                </span>
                              </div>
                              <div className="min-w-0 flex-1">
                                <MarkdownMessage content={item.block.raw} />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    );
                  })}
                </div>
              )}
            </article>
          </div>
        </div>

        {/* Right-Edge Monaco-Style Scrollbar Diff Overview Ruler */}
        <DiffOverviewRuler
          scrollContainerRef={scrollContainerRef}
          contentRef={contentRef}
          layoutSignature={layoutSignature}
        />
      </div>
    );
  })
);

export default RenderedMarkdownDiff;
