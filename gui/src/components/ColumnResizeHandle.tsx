"use client";

/**
 * ColumnResizeHandle.tsx — Shared pointer-draggable column width hook & accessible resize separator.
 *
 * Centralizes resizable side-panel mechanics across the Nexus Control Panel (Global `Sidebar`,
 * `/hitl` Review Queue, `/chat` `ChatSidebar`, `/vault` Brain Explorer, `/audit` Run Ledger,
 * `/tools` Portfolio Explorer, and Home `PinnedNotesReader`):
 * 1. Measures `e.currentTarget.parentElement.getBoundingClientRect().left` dynamically so nested columns
 *    (e.g. `/hitl` queue sitting immediately right of the resizable global `Sidebar`) always
 *    compute exact pixel widths regardless of parent rail state—without passing `RefObject` containers during render.
 * 2. Uses `setPointerCapture` so dragging across `<iframe />` PDF previews or Monaco canvases
 *    never drops pointer events mid-drag.
 * 3. Exposes `--panel-width` as a CSS custom property (`md:w-[var(--panel-width)]` / `lg:w-[var(--panel-width)]`)
 *    so mobile stacked viewports (`w-full`) keep 100% responsive width without inline `width` overrides.
 * 4. Persists user-chosen pixel widths to `localStorage` (`storageKey`), supports double-click reset
 *    to `defaultWidth`, and handles `ArrowLeft` / `ArrowRight` / `Home` / `End` keyboard resizing.
 */

import React, { useState, useEffect, useCallback, useMemo } from "react";

// UseResizableColumnOptions: Configuration parameters for `useResizableColumn`
export interface UseResizableColumnOptions {
  storageKey: string;                 // Browser `localStorage` key where pixel width is cached across sessions
  defaultWidth: number;               // Initial fallback width in pixels before user customization or on double-click reset
  minWidth: number;                   // Minimum allowed column width in pixels
  maxWidth: number;                   // Maximum allowed column width in pixels
  minRemainingViewport?: number;      // Minimum pixels reserved to the right of this column so main content is never crushed (defaults to 280)
}

// UseResizableColumnResult: Pure state, styles, and event handlers returned by `useResizableColumn`
// (Kept free of `RefObject` properties so passing `resize` as a JSX prop satisfies React 19 `react-hooks/refs` compiler rules)
export interface UseResizableColumnResult {
  width: number;                                 // Current column width in pixels
  isResizing: boolean;                           // True while pointer drag is active (used to disable CSS width transitions)
  panelStyle: React.CSSProperties;               // Injects `--panel-width: <N>px` CSS variable for `md:w-[var(--panel-width)]`
  handlePointerDown: (e: React.PointerEvent<HTMLDivElement>) => void; // Starts pointer-captured drag session relative to parent `<aside>`
  handleKeyDown: (e: React.KeyboardEvent<HTMLDivElement>) => void;    // Supports keyboard arrow / Home / End / Enter resizing
  resetWidth: () => void;                        // Resets width to `defaultWidth` and persists to `localStorage`
}

// Safely writes an integer pixel width into `localStorage` without throwing in private/quota-restricted browsers
function persistColumnWidth(storageKey: string, widthPx: number): void {
  try {
    localStorage.setItem(storageKey, String(Math.round(widthPx)));
  } catch {
    // Gracefully ignore storage quota or sandboxed access errors
  }
}

/**
 * useResizableColumn — Manages drag-to-resize state and `localStorage` browser cache persistence for a side column.
 */
export function useResizableColumn({
  storageKey,
  defaultWidth,
  minWidth,
  maxWidth,
  minRemainingViewport = 280,
}: UseResizableColumnOptions): UseResizableColumnResult {
  const [width, setWidth] = useState<number>(defaultWidth);
  const [isResizing, setIsResizing] = useState<boolean>(false);

  // Clamp helper enforcing `[minWidth, min(maxWidth, viewportAvailable)]`
  const clampWidth = useCallback(
    (candidatePx: number, panelLeftPx = 0): number => {
      const viewportCap =
        typeof window !== "undefined"
          ? Math.max(minWidth, window.innerWidth - panelLeftPx - minRemainingViewport)
          : maxWidth;
      const effectiveMax = Math.max(minWidth, Math.min(maxWidth, viewportCap));
      return Math.round(Math.max(minWidth, Math.min(effectiveMax, candidatePx)));
    },
    [minWidth, maxWidth, minRemainingViewport]
  );

  // Hydrate saved width from browser `localStorage` inside `queueMicrotask` to avoid SSR hydration mismatches
  // and satisfy React 19 `react-hooks/set-state-in-effect` lint invariants.
  useEffect(() => {
    queueMicrotask(() => {
      try {
        const saved = localStorage.getItem(storageKey);
        if (saved !== null) {
          const parsed = Number.parseInt(saved, 10);
          if (Number.isFinite(parsed) && parsed >= minWidth && parsed <= maxWidth) {
            setWidth(parsed);
          }
        }
      } catch {
        // Fall back to `defaultWidth` if `localStorage` is unavailable
      }
    });
  }, [storageKey, minWidth, maxWidth]);

  // Lock body text selection and maintain `col-resize` cursor globally while dragging
  useEffect(() => {
    if (!isResizing) return;
    const prevUserSelect = document.body.style.userSelect;
    const prevCursor = document.body.style.cursor;
    document.body.style.userSelect = "none";
    document.body.style.cursor = "col-resize";
    return () => {
      document.body.style.userSelect = prevUserSelect;
      document.body.style.cursor = prevCursor;
    };
  }, [isResizing]);

  // Starts a pointer-captured drag session so cursor movement over iframes or editors never drops tracking
  const handlePointerDown = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();

      const handleEl = e.currentTarget;
      const panelEl = handleEl.parentElement;
      const pointerId = e.pointerId;
      try {
        handleEl.setPointerCapture(pointerId);
      } catch {
        // Synthetic pointer events in headless tests may not support pointer capture
      }

      setIsResizing(true);
      let latestWidth = width;

      const updateFromClientX = (clientX: number): number => {
        const left = panelEl?.getBoundingClientRect().left ?? 0;
        const next = clampWidth(clientX - left, left);
        latestWidth = next;
        setWidth(next);
        return next;
      };

      const onPointerMove = (moveEvent: PointerEvent) => {
        updateFromClientX(moveEvent.clientX);
      };

      const finishDrag = (endEvent: PointerEvent) => {
        const finalWidth = updateFromClientX(endEvent.clientX);
        setIsResizing(false);
        persistColumnWidth(storageKey, finalWidth || latestWidth);
        try {
          if (handleEl.hasPointerCapture(pointerId)) {
            handleEl.releasePointerCapture(pointerId);
          }
        } catch {
          // Ignore release errors
        }
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", finishDrag);
        window.removeEventListener("pointercancel", finishDrag);
      };

      window.addEventListener("pointermove", onPointerMove);
      window.addEventListener("pointerup", finishDrag);
      window.addEventListener("pointercancel", finishDrag);
    },
    [width, clampWidth, storageKey]
  );

  // Double-click (or Enter key) restores default column width and updates `localStorage`
  const resetWidth = useCallback(() => {
    setWidth(defaultWidth);
    persistColumnWidth(storageKey, defaultWidth);
  }, [defaultWidth, storageKey]);

  // Accessible keyboard resizing (`ArrowLeft` / `ArrowRight`, `Shift` for 32px steps, `Home` / `End`, `Enter` to reset)
  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      const step = e.shiftKey ? 32 : 16;
      const left = e.currentTarget.parentElement?.getBoundingClientRect().left ?? 0;
      let next: number | null = null;

      if (e.key === "ArrowLeft") {
        next = clampWidth(width - step, left);
      } else if (e.key === "ArrowRight") {
        next = clampWidth(width + step, left);
      } else if (e.key === "Home") {
        next = minWidth;
      } else if (e.key === "End") {
        next = clampWidth(maxWidth, left);
      } else if (e.key === "Enter") {
        e.preventDefault();
        resetWidth();
        return;
      }

      if (next !== null) {
        e.preventDefault();
        setWidth(next);
        persistColumnWidth(storageKey, next);
      }
    },
    [width, minWidth, maxWidth, clampWidth, storageKey, resetWidth]
  );

  // CSS variable object consumed by Tailwind arbitrary width classes (`md:w-[var(--panel-width)]` / `lg:w-[var(--panel-width)]`)
  const panelStyle = useMemo(
    () => ({ "--panel-width": `${width}px` } as React.CSSProperties),
    [width]
  );

  return {
    width,
    isResizing,
    panelStyle,
    handlePointerDown,
    handleKeyDown,
    resetWidth,
  };
}

// ColumnResizeHandleProps: Visual and accessibility configuration for `<ColumnResizeHandle />`
export interface ColumnResizeHandleProps {
  resize: UseResizableColumnResult;   // Controller object returned by `useResizableColumn()`
  minWidth: number;                   // ARIA minimum width value
  maxWidth: number;                   // ARIA maximum width value
  ariaLabel: string;                  // Screen-reader label (e.g. "Resize Review Queue column")
  breakpoint?: "md" | "lg";           // Viewport breakpoint at which horizontal split mode activates (defaults to "md")
  accent?: "cyan" | "amber";          // Hover/active highlight accent matching panel theme (defaults to "cyan")
  offsetClass?: string;               // Horizontal positioning utility (defaults to "-right-[5px]" centered over right border)
}

/**
 * ColumnResizeHandle — Interactive vertical splitter bar placed along the right edge of a resizable `<aside>`.
 * Features a forgiving 10px pointer hit zone (`w-2.5`) with a subtle 2px glowing rail and grip pill on hover/drag.
 */
export default function ColumnResizeHandle({
  resize,
  minWidth,
  maxWidth,
  ariaLabel,
  breakpoint = "md",
  accent = "cyan",
  offsetClass = "-right-[5px]",
}: ColumnResizeHandleProps) {
  const visibilityClass = breakpoint === "lg" ? "hidden lg:flex" : "hidden md:flex";
  const lineColorClass =
    accent === "amber"
      ? resize.isResizing
        ? "bg-accent-amber shadow-[0_0_10px_rgba(251,191,36,0.55)]"
        : "bg-transparent group-hover/resize:bg-accent-amber/65"
      : resize.isResizing
      ? "bg-accent-cyan shadow-[0_0_10px_rgba(56,189,248,0.55)]"
      : "bg-transparent group-hover/resize:bg-accent-cyan/65";

  const pillColorClass =
    accent === "amber"
      ? resize.isResizing
        ? "opacity-100 bg-accent-amber border-accent-amber"
        : "opacity-0 group-hover/resize:opacity-100 bg-bg-secondary border-accent-amber/60"
      : resize.isResizing
      ? "opacity-100 bg-accent-cyan border-accent-cyan"
      : "opacity-0 group-hover/resize:opacity-100 bg-bg-secondary border-accent-cyan/60";

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={ariaLabel}
      aria-valuemin={minWidth}
      aria-valuemax={maxWidth}
      aria-valuenow={resize.width}
      tabIndex={0}
      onPointerDown={resize.handlePointerDown}
      onDoubleClick={resize.resetWidth}
      onKeyDown={resize.handleKeyDown}
      title={`${ariaLabel} — Drag to resize, double-click to reset`}
      className={`${visibilityClass} group/resize absolute inset-y-0 ${offsetClass} w-2.5 cursor-col-resize z-30 items-center justify-center select-none touch-none focus:outline-none`}
    >
      {/* Slim 2px Visual Indicator Line */}
      <div className={`w-[2px] h-full transition-colors duration-150 ${lineColorClass}`} />
      {/* Centered Grip Pill Affordance */}
      <div
        className={`pointer-events-none absolute w-1 h-7 rounded-full border transition-opacity duration-150 ${pillColorClass}`}
      />
    </div>
  );
}
