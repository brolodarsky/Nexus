"use client";

/**
 * InfoHelpTip.tsx — Viewport-clamped, portal-rendered `?` documentation popover for `/audit`.
 *
 * Uses `createPortal(..., document.body)` so hover/focus documentation cards never get clipped
 * by scrollable sidebars, sticky headers, or `overflow-hidden` cards. Supports hover, click,
 * keyboard focus, and `Escape` / outside-click dismissal.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

export interface InfoHelpTipProps {
  title: string;
  summary: string;
  bullets?: string[];
  className?: string;
}

const POPOVER_WIDTH = 280;
const EDGE_MARGIN = 12;

export default function InfoHelpTip({
  title,
  summary,
  bullets,
  className = "",
}: InfoHelpTipProps) {
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const closeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [coords, setCoords] = useState<{ top: number; left: number; placeAbove: boolean }>({
    top: 0,
    left: 0,
    placeAbove: false,
  });

  const cancelCloseTimer = useCallback(() => {
    if (closeTimerRef.current) {
      clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  }, []);

  // Measure the trigger button inside event handlers (never reading `.current` during render)
  const updatePosition = useCallback(() => {
    const el = triggerRef.current;
    if (!el || typeof window === "undefined") return;
    const rect = el.getBoundingClientRect();
    const estHeight = 140 + (bullets?.length ?? 0) * 24;
    const spaceBelow = window.innerHeight - rect.bottom;
    const placeAbove = spaceBelow < estHeight && rect.top > estHeight;

    let left = rect.left + rect.width / 2 - POPOVER_WIDTH / 2;
    left = Math.max(EDGE_MARGIN, Math.min(window.innerWidth - POPOVER_WIDTH - EDGE_MARGIN, left));

    const top = placeAbove ? Math.max(EDGE_MARGIN, rect.top - 8) : Math.min(window.innerHeight - EDGE_MARGIN, rect.bottom + 8);
    setCoords({ top, left, placeAbove });
  }, [bullets?.length]);

  const showPopover = useCallback(() => {
    cancelCloseTimer();
    updatePosition();
    setOpen(true);
  }, [cancelCloseTimer, updatePosition]);

  const scheduleHide = useCallback(() => {
    if (pinned) return;
    cancelCloseTimer();
    // Short grace period lets users move their pointer onto the tooltip card without flickering
    closeTimerRef.current = setTimeout(() => {
      setOpen(false);
      closeTimerRef.current = null;
    }, 120);
  }, [cancelCloseTimer, pinned]);

  useEffect(() => {
    return () => cancelCloseTimer();
  }, [cancelCloseTimer]);

  // Dismiss on Escape, outside click, or scroll while open so stale floating cards never linger
  useEffect(() => {
    if (!open) return;
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPinned(false);
        setOpen(false);
      }
    };
    const handleClickOutside = (e: MouseEvent) => {
      const target = e.target as Node;
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) return;
      setPinned(false);
      setOpen(false);
    };
    const handleScroll = () => {
      updatePosition();
    };
    document.addEventListener("keydown", handleKey);
    document.addEventListener("mousedown", handleClickOutside);
    window.addEventListener("scroll", handleScroll, true);
    window.addEventListener("resize", handleScroll);
    return () => {
      document.removeEventListener("keydown", handleKey);
      document.removeEventListener("mousedown", handleClickOutside);
      window.removeEventListener("scroll", handleScroll, true);
      window.removeEventListener("resize", handleScroll);
    };
  }, [open, updatePosition]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        aria-label={`Help: ${title}`}
        aria-expanded={open}
        onMouseEnter={showPopover}
        onMouseLeave={scheduleHide}
        onFocus={showPopover}
        onBlur={() => {
          if (!pinned) setOpen(false);
        }}
        onClick={(e) => {
          e.stopPropagation();
          if (pinned && open) {
            setPinned(false);
            setOpen(false);
          } else {
            updatePosition();
            setPinned(true);
            setOpen(true);
          }
        }}
        className={`inline-flex items-center justify-center w-4 h-4 rounded-full border border-border-subtle bg-bg-primary/70 text-[0.6rem] font-mono font-bold text-text-muted hover:text-accent-cyan hover:border-accent-cyan/50 transition-colors shrink-0 cursor-help leading-none ${className}`}
      >
        ?
      </button>

      {open &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            ref={popoverRef}
            role="tooltip"
            onMouseEnter={cancelCloseTimer}
            onMouseLeave={scheduleHide}
            onClick={(e) => e.stopPropagation()}
            style={{
              position: "fixed",
              top: coords.top,
              left: coords.left,
              width: POPOVER_WIDTH,
              transform: coords.placeAbove ? "translateY(-100%)" : "none",
              zIndex: 80,
            }}
            className="rounded-xl border border-border-subtle bg-bg-secondary/95 backdrop-blur-md shadow-2xl p-3 text-left space-y-1.5 pointer-events-auto"
          >
            <div className="text-[0.72rem] font-semibold text-text-primary flex items-center justify-between gap-2">
              <span>{title}</span>
              {pinned && (
                <button
                  type="button"
                  onClick={() => {
                    setPinned(false);
                    setOpen(false);
                  }}
                  className="text-[0.62rem] text-text-muted hover:text-text-primary cursor-pointer"
                  aria-label="Close help"
                >
                  ✕
                </button>
              )}
            </div>
            <p className="text-[0.68rem] leading-relaxed text-text-secondary">{summary}</p>
            {bullets && bullets.length > 0 && (
              <ul className="pt-1 border-t border-border-subtle/50 space-y-1 text-[0.66rem] leading-snug text-text-muted">
                {bullets.map((b, i) => (
                  <li key={i} className="flex items-start gap-1.5">
                    <span className="text-accent-cyan shrink-0">•</span>
                    <span>{b}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>,
          document.body
        )}
    </>
  );
}
