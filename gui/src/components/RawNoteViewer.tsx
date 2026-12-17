"use client";

/**
 * RawNoteViewer.tsx — Raw Markdown source code reader with optional 1-based line-number gutter.
 *
 * When `showLineNumbers` is enabled, renders each source line in a two-column CSS grid row where the
 * gutter column uses `aria-hidden="true"` and `select-none` so drag-selecting and copying raw text
 * never captures gutter line numbers.
 */

import React, { useMemo } from "react";

// RawNoteViewerProps: Input props controlling raw source text and gutter visibility
export interface RawNoteViewerProps {
  content: string;
  showLineNumbers: boolean;
}

/**
 * RawNoteViewer — Displays cleaned Markdown source with optional aligned line numbers.
 *
 * @param props.content - Normalized UTF-8 note text (`cleanContent`, BOM/tool-banners stripped).
 * @param props.showLineNumbers - Whether to render the 1-based line-number gutter column.
 */
export default function RawNoteViewer({ content, showLineNumbers }: RawNoteViewerProps) {
  // Split lines once whenever `content` changes (`\r?\n` handles both LF and CRLF notes cleanly)
  const lines = useMemo(() => (content ? content.split(/\r?\n/) : [""]), [content]);
  // Compute minimum character width (`ch`) from total line digits so gutter alignment never shifts past line 99/999
  const gutterDigits = Math.max(2, String(lines.length).length);

  return (
    <div className="max-w-4xl mx-auto">
      <div className="rounded-2xl border border-border-subtle bg-[#05070e] p-4 md:p-6 shadow-2xl overflow-x-auto">
        {!showLineNumbers ? (
          <pre className="font-mono text-xs text-zinc-300 leading-relaxed whitespace-pre-wrap break-words">
            {content}
          </pre>
        ) : (
          <div className="font-mono text-xs leading-relaxed" role="region" aria-label="Raw note source with line numbers">
            {lines.map((line, idx) => (
              <div
                key={idx}
                className="grid grid-cols-[auto_minmax(0,1fr)] hover:bg-white/[0.03] rounded-xs"
              >
                <span
                  aria-hidden="true"
                  style={{ minWidth: `${gutterDigits}ch` }}
                  className="select-none text-right font-mono text-[0.7rem] leading-relaxed text-text-muted/65 tabular-nums pr-3 mr-3 border-r border-border-subtle/50"
                >
                  {idx + 1}
                </span>
                <span className="font-mono text-xs text-zinc-300 leading-relaxed whitespace-pre-wrap break-words min-w-0">
                  {/* Preserve visual height on empty lines via zero-width space without altering copied linebreaks */}
                  {line || "\u200B"}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
