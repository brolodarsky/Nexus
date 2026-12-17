"use client";

/**
 * NoteLineNumberToggle.tsx — Persistent line-number visibility hook and toggle pill
 * shared across Nexus note-viewing surfaces (`/vault` Brain Explorer and Home `PinnedNotesReader`).
 */

import React, { useState, useEffect, useCallback } from "react";

// LINE_NUMBERS_STORAGE_KEY: Browser `localStorage` key persisting the user's line-number preference across reloads
export const LINE_NUMBERS_STORAGE_KEY = "nexus_note_show_line_numbers";

// UseNoteLineNumbersResult: Return shape of `useNoteLineNumbers` providing boolean state and stable setters
export interface UseNoteLineNumbersResult {
  showLineNumbers: boolean;
  toggleLineNumbers: () => void;
  setShowLineNumbers: React.Dispatch<React.SetStateAction<boolean>>;
}

/**
 * useNoteLineNumbers — Manages persistent boolean state for note line-number visibility.
 *
 * Hydration safety:
 * Initializes to `false` on both server and initial client render so Next.js SSR HTML never mismatches
 * client state, then reads `localStorage` inside `useEffect` via `queueMicrotask` (satisfying React 19's
 * `react-hooks/set-state-in-effect` ESLint rule while keeping preferences synced across page reloads).
 */
export function useNoteLineNumbers(): UseNoteLineNumbersResult {
  const [showLineNumbers, setShowLineNumbers] = useState(false);

  // Hydrate saved preference after mount to prevent SSR/CSR hydration mismatch
  useEffect(() => {
    queueMicrotask(() => {
      try {
        const saved = localStorage.getItem(LINE_NUMBERS_STORAGE_KEY);
        if (saved === "true") {
          setShowLineNumbers(true);
        }
      } catch {
        // Ignore localStorage access restrictions in sandboxed browser contexts
      }
    });
  }, []);

  // Toggle preference and persist synchronously to `localStorage`
  const toggleLineNumbers = useCallback(() => {
    setShowLineNumbers((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(LINE_NUMBERS_STORAGE_KEY, next ? "true" : "false");
      } catch {
        // Ignore storage quota or privacy-mode write errors
      }
      return next;
    });
  }, []);

  return { showLineNumbers, toggleLineNumbers, setShowLineNumbers };
}

// NoteLineNumberToggleProps: Configuration props for the pill toggle button
export interface NoteLineNumberToggleProps {
  showLineNumbers: boolean;
  onToggle: () => void;
  compact?: boolean;
}

/**
 * NoteLineNumberToggle — Pill button toggling source-line gutters in Preview and Raw note views.
 * Uses `aria-pressed` for accessible toggle semantics and cyan accent styling when active.
 */
export function NoteLineNumberToggle({
  showLineNumbers,
  onToggle,
  compact = false,
}: NoteLineNumberToggleProps) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-pressed={showLineNumbers}
      title={showLineNumbers ? "Hide line numbers" : "Show line numbers"}
      className={`${
        compact ? "px-2.5 py-1.5 rounded-lg" : "px-3 py-1.5 rounded-xl"
      } border text-xs font-medium transition-all flex items-center gap-1.5 cursor-pointer ${
        showLineNumbers
          ? "bg-accent-cyan/15 text-accent-cyan border-accent-cyan/30 shadow-sm"
          : "bg-bg-surface border-border-subtle text-text-muted hover:text-text-primary hover:border-accent-cyan/30"
      }`}
    >
      <span className="font-mono text-[0.72rem] leading-none opacity-85" aria-hidden="true">
        #
      </span>
      <span>Lines</span>
    </button>
  );
}
