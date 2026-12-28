"use client";

/**
 * ExpandablePromptText.tsx — Accessible 2-line clamped prompt/goal text with overflow-aware toggle.
 *
 * Displays a compact preview when collapsed and reveals a scrollable, selectable full-text box
 * plus an optional Copy button when expanded. Stops click/key bubbling so nested interactive controls
 * inside clickable run-header banners never accidentally collapse the parent card.
 */

import { useEffect, useRef, useState } from "react";
import { copyTextToClipboard } from "@/lib/clipboard";

// Props describing the shape of text content, Tailwind styling, and button labels
export interface ExpandablePromptTextProps {
  text: string;
  clampClassName?: string;
  textClassName?: string;
  expandLabel?: string;
  collapseLabel?: string;
  copyLabel?: string;
  showCopyWhenExpanded?: boolean;
}

export default function ExpandablePromptText({
  text,
  clampClassName = "line-clamp-2",
  textClassName = "text-xs font-medium text-text-primary leading-snug",
  expandLabel = "Show full prompt",
  collapseLabel = "Show less",
  copyLabel = "Copy",
  showCopyWhenExpanded = true,
}: ExpandablePromptTextProps) {
  const [expanded, setExpanded] = useState<boolean>(false);
  const [isTruncated, setIsTruncated] = useState<boolean>(false);
  const [copied, setCopied] = useState<boolean>(false);

  // Ref holding the live <p> DOM node so we can compare scrollHeight vs clientHeight after layout
  const textRef = useRef<HTMLParagraphElement | null>(null);
  // ReturnType<typeof setTimeout> stays portable across browser number and Node Timeout handle types
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Clear any pending "Copied!" reset timer if the component unmounts early
  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    };
  }, []);

  // Detect real visual overflow via rAF + ResizeObserver (never useLayoutEffect to avoid SSR warnings)
  useEffect(() => {
    if (expanded) return;
    const el = textRef.current;
    if (!el) return;

    const checkOverflow = () => {
      const node = textRef.current;
      if (!node) return;
      // +1px tolerance absorbs sub-pixel line-height rounding across browsers/DPI scaling
      const overflowing =
        node.scrollHeight > node.clientHeight + 1 ||
        node.scrollWidth > node.clientWidth + 1;
      setIsTruncated(overflowing);
    };

    // Defer initial measurement to the next animation frame so React 19 lint rules stay clean and layout settles
    const rafId = requestAnimationFrame(checkOverflow);

    // Re-measure whenever the sidebar resize handle or viewport width changes container wrapping
    const observer =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(checkOverflow) : null;
    observer?.observe(el);

    return () => {
      cancelAnimationFrame(rafId);
      observer?.disconnect();
    };
  }, [text, expanded, clampClassName]);

  const handleToggle = (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    setExpanded((prev) => !prev);
  };

  // Prevent Enter/Space on the button from bubbling to a parent <div role="button">
  const handleButtonKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>) => {
    if (e.key === "Enter" || e.key === " ") {
      e.stopPropagation();
    }
  };

  const handleCopy = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    const ok = await copyTextToClipboard(text);
    if (!ok) return;
    setCopied(true);
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => {
      setCopied(false);
      copyTimerRef.current = null;
    }, 1500);
  };

  const showControls = isTruncated || expanded;

  return (
    <div className="space-y-1">
      {expanded ? (
        // Isolate clicks/selection inside the expanded prompt so reading or highlighting never collapses the run
        <div
          onClick={(e) => e.stopPropagation()}
          className="rounded-lg bg-bg-primary/65 border border-border-subtle/80 px-3 py-2 max-h-72 overflow-y-auto cursor-text select-text"
        >
          <p ref={textRef} className={`${textClassName} whitespace-pre-wrap break-words`}>
            {text}
          </p>
        </div>
      ) : (
        <p
          ref={textRef}
          className={`${textClassName} ${clampClassName} whitespace-pre-wrap break-words`}
        >
          {text}
        </p>
      )}

      {showControls && (
        <div className="flex items-center gap-3 flex-wrap">
          <button
            type="button"
            aria-expanded={expanded}
            onClick={handleToggle}
            onKeyDown={handleButtonKeyDown}
            className="inline-flex items-center gap-1 text-[0.68rem] font-mono text-accent-cyan/90 hover:text-accent-cyan hover:underline cursor-pointer"
          >
            <span>{expanded ? collapseLabel : expandLabel}</span>
            <span aria-hidden="true">{expanded ? "▴" : "▾"}</span>
          </button>

          {expanded && showCopyWhenExpanded && (
            <button
              type="button"
              onClick={(e) => void handleCopy(e)}
              onKeyDown={handleButtonKeyDown}
              className="text-[0.68rem] font-mono text-text-muted hover:text-text-primary hover:underline cursor-pointer"
            >
              {copied ? "Copied!" : copyLabel}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
