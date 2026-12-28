"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  getPendingHitl,
  approveHitl,
  rejectHitl,
  rebaseHitl,
  rollbackHitl,
  getRecentRevisions,
  dispatchHitlQueueUpdated,
  ApiError,
  isHitlConflict,
  type Transaction,
  type HitlConflictDetail,
  type HitlRevision,
} from "@/lib/api";
import { DiffEditor, type Monaco } from "@monaco-editor/react";
// MarkdownMessage: Shared GFM + [[Wiki-Link]] renderer, reused here for the Pre-Commit Preview tab
import MarkdownMessage from "@/components/MarkdownMessage";
// NoteFrontmatter: Collapsible YAML frontmatter inspector reused in Pre-Commit Preview so metadata fences don't render as `<hr>`
import NoteFrontmatter, { splitNoteFrontmatter } from "@/components/NoteFrontmatter";
// RenderedMarkdownDiff: Single-window rendered Markdown diff combining MarkdownMessage typography with colorful +/- hunks
import RenderedMarkdownDiff, {
  type RenderedMarkdownDiffHandle,
} from "@/components/RenderedMarkdownDiff";
import ColumnResizeHandle, { useResizableColumn } from "@/components/ColumnResizeHandle";
import {
  computeMarkdownDocumentDiff,
  hasFoldableDiffContext,
} from "@/lib/markdownDiff";
import { copyTextToClipboard, formatShortId } from "@/components/chat";
import { resolveHitlProvenance, formatHitlAgentRole, isExternalHitlAgent } from "@/lib/hitlLabels";
import {
  HITL_QUEUE_POLL_INTERVAL_MS,
  HITL_FOCUS_SYNC_THROTTLE_MS,
  areHitlTransactionListsEqual,
  areHitlRevisionListsEqual,
  reconcileSelectedTransaction,
} from "@/lib/hitlQueueSync";

// Which pane the main review area shows:
//   rendered_diff -> single-window rich Markdown diff via MarkdownMessage + NoteFrontmatter (default review mode)
//   raw_diff      -> single-window unified line/character Monaco diff (`renderSideBySide: false`)
//   preview       -> full rendered note AFTER the change (what you'll actually read in Obsidian)
//   conflict      -> 3-way stale-base view, only reachable after a 409 on approve
type ReviewView = "rendered_diff" | "raw_diff" | "preview" | "conflict";
// Inside the conflict view: inspect your own drift, or the exact overwrite approval would perform
type ConflictPane = "your_edits" | "would_write";
// Inside the conflict view: toggle between rich rendered diff and raw unified Monaco diff
type ConflictDiffMode = "rendered" | "raw";

// localStorage key persisting desktop Review Queue sidebar collapse state across route navigations
const HITL_QUEUE_COLLAPSED_STORAGE_KEY = "nexus_hitl_queue_collapsed";

// NEXUS_MONACO_THEME: Custom deep-space unified diff theme registered before Monaco mounts
// so raw unified diffs blend seamlessly with Nexus's `#06080f` / emerald / rose palette instead of flat grey `vs-dark`.
const NEXUS_MONACO_THEME = "nexus-unified-dark";

// registerNexusMonacoTheme: Defines the custom Monaco color palette (idempotent across remounts).
function registerNexusMonacoTheme(monaco: Monaco) {
  monaco.editor.defineTheme(NEXUS_MONACO_THEME, {
    base: "vs-dark",
    inherit: true,
    rules: [
      { token: "comment", foreground: "64748b", fontStyle: "italic" },
      { token: "keyword", foreground: "a78bfa" },
      { token: "string", foreground: "34d399" },
      { token: "number", foreground: "fbbf24" },
    ],
    colors: {
      "editor.background": "#06080f",
      "editor.foreground": "#e8ecf4",
      "editorLineNumber.foreground": "#4f5a73",
      "editorLineNumber.activeForeground": "#38bdf8",
      "editorGutter.background": "#06080f",
      "diffEditor.insertedTextBackground": "#34d39924",
      "diffEditor.insertedLineBackground": "#34d39914",
      "diffEditor.removedTextBackground": "#fb718526",
      "diffEditor.removedLineBackground": "#fb718514",
      "diffEditorGutter.insertedLineBackground": "#34d39926",
      "diffEditorGutter.removedLineBackground": "#fb718526",
      "diffEditorOverview.insertedForeground": "#34d399d9",
      "diffEditorOverview.removedForeground": "#fb7185d9",
      "editorOverviewRuler.addedForeground": "#34d399d9",
      "editorOverviewRuler.deletedForeground": "#fb7185d9",
      "editorOverviewRuler.modifiedForeground": "#fbbf24d9",
      "editorOverviewRuler.border": "#8892ab1f",
      "diffEditor.diagonalFill": "#0c1021",
      "scrollbarSlider.background": "#8892ab26",
      "scrollbarSlider.hoverBackground": "#8892ab45",
    },
  });
}

// Shared Monaco options — strictly single-window inline unified diff (`renderSideBySide: false`, never split side-by-side)
const DIFF_OPTIONS = {
  renderSideBySide: false, // Always render unified single-column diff across both desktop and mobile viewports
  useInlineViewWhenSpaceIsLimited: false, // Explicit `renderSideBySide: false` governs layout without responsive split switching
  renderOverviewRuler: true, // Always paint emerald/rose diff ticks along the right scrollbar overview ruler
  overviewRulerLanes: 3,
  renderIndicators: true, // Show +/- gutter markers alongside colored line/character highlights
  renderMarginRevertIcon: false,
  hideUnchangedRegions: {
    enabled: true, // Fold long untouched stretches in raw unified mode just like GitHub/Rendered Diff
    contextLineCount: 4,
    minimumLineCount: 8,
    revealLineCount: 20,
  },
  minimap: { enabled: false },
  readOnly: true,
  scrollBeyondLastLine: false,
  wordWrap: "on" as const, // `as const` narrows the string to Monaco's literal union type ("on" | "off" | ...)
  fontFamily: "var(--font-mono)",
  fontSize: 13,
  lineHeight: 22,
  padding: { top: 12, bottom: 12 },
  automaticLayout: true, // ResizeObserver listener ensures Monaco recalculates layout when parent dimensions change
};

// Normalizes an action/tool string to a canonical lowercase verb ("modify" | "create" | "write" | "move" | "delete")
function normalizeActionType(action?: string | null): string {
  return (action || "modify").toLowerCase().replace(/_file$/, "").trim();
}

// Formats an action or tool identifier into human-friendly capitalized text (e.g. "modify" -> "Modify", "write_file" -> "Write File")
function formatAction(action?: string | null): string {
  if (!action) return "Modify";
  const clean = action.replace(/_/g, " ").trim();
  return clean.charAt(0).toUpperCase() + clean.slice(1);
}

// Maps an action/tool name to semantic theme colors (amber for edits, emerald for creates, violet for moves, rose for deletes)
function getActionTheme(action?: string | null) {
  const norm = normalizeActionType(action);
  if (norm === "delete") {
    return {
      text: "text-accent-rose",
      badge: "bg-accent-rose/20 text-accent-rose border-accent-rose/40",
    };
  }
  if (norm === "create" || norm === "write" || norm === "archive_asset" || norm === "archive") {
    return {
      text: "text-accent-emerald",
      badge: "bg-accent-emerald/20 text-accent-emerald border-accent-emerald/40",
    };
  }
  if (norm === "move") {
    return {
      text: "text-accent-violet",
      badge: "bg-accent-violet/20 text-accent-violet border-accent-violet/40",
    };
  }
  return {
    text: "text-accent-amber",
    badge: "bg-accent-amber/20 text-accent-amber border-accent-amber/40",
  };
}

// Strips leading `Vault/` prefix from HITL transaction paths so `/vault?note=...` queries resolve relative to Vault root
function toVaultRelativeNotePath(filePath: string): string {
  return filePath.replace(/\\/g, "/").replace(/^Vault\//i, "").trim();
}

// Extracts a compact parent directory hint (last folder segment before filename) for dense queue cards
function formatParentFolderHint(filePath: string): string {
  const rel = toVaultRelativeNotePath(filePath);
  const parts = rel.split("/").filter(Boolean);
  if (parts.length <= 1) return "Vault Root";
  return parts[parts.length - 2];
}

// Returns true when keyboard focus resides inside an input, textarea, contenteditable region, or Monaco editor surface
function isEditableKeyboardTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (target.isContentEditable) return true;
  if (target.closest(".monaco-editor")) return true;
  return false;
}

export default function HitlPage() {
  const [transactions, setTransactions] = useState<Transaction[]>([]);
  const [selectedTx, setSelectedTx] = useState<Transaction | null>(null);
  const [loading, setLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [actionLoading, setActionLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [view, setView] = useState<ReviewView>("rendered_diff");
  const [conflict, setConflict] = useState<HitlConflictDetail | null>(null);
  const [conflictPane, setConflictPane] = useState<ConflictPane>("your_edits");
  const [conflictDiffMode, setConflictDiffMode] = useState<ConflictDiffMode>("rendered");
  const [revisions, setRevisions] = useState<HitlRevision[]>([]);
  // isQueueCollapsed: toggles the left review queue sidebar between expanded (`md:w-[var(--panel-width)]`) and collapsed rail (`md:w-14`)
  const [isQueueCollapsed, setIsQueueCollapsed] = useState(false);
  // queueResize: drag-resizable Review Queue width persisted in browser `localStorage` (`nexus_hitl_queue_width`)
  const queueResize = useResizableColumn({
    storageKey: "nexus_hitl_queue_width",
    defaultWidth: 288,
    minWidth: 210,
    maxWidth: 620,
    minRemainingViewport: 340,
  });
  // isRecentCollapsed: accordion toggle to collapse/expand the Recently Applied undo ledger sub-menu;
  // defaults to true (collapsed) so historical ledger entries do not crowd out active pending transactions on mobile or desktop
  const [isRecentCollapsed, setIsRecentCollapsed] = useState(true);
  // isReasoningExpanded: defaults to false (single-line clamped summary banner ~30px tall) and expands full multi-line reasoning on click or `E`
  const [isReasoningExpanded, setIsReasoningExpanded] = useState(false);
  // isConfirmingBatch: toggles non-blocking inline confirmation strip in the queue header before committing all non-delete tickets
  const [isConfirmingBatch, setIsConfirmingBatch] = useState(false);
  // Unified Diff Toolbar view-control states shared directly with `<RenderedMarkdownDiff />`
  const [splitBeforeAfter, setSplitBeforeAfter] = useState(false);
  const [expandAllContext, setExpandAllContext] = useState(false);
  const [showUnchangedFrontmatter, setShowUnchangedFrontmatter] = useState(false);
  // hunkNav: 1-based active hunk index & total navigable hunks reported by `<RenderedMarkdownDiff />`
  const [hunkNav, setHunkNav] = useState<{ active: number; total: number }>({ active: 0, total: 0 });
  const diffViewerRef = useRef<RenderedMarkdownDiffHandle | null>(null);
  // isMobile: tracks whether viewport width is below 768px (`md:`) to auto-collapse queue panel
  // and tighten unified Monaco font/gutter metrics on narrow phone screens (diff layout itself is always single-window)
  const [isMobile, setIsMobile] = useState(false);
  // isRejecting / rejectReason: toggles the optional inline rejection-reason bar so reviewers can explain why an edit was rejected
  const [isRejecting, setIsRejecting] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const rejectInputRef = useRef<HTMLInputElement>(null);
  // copiedIdKey / copyTimerRef: tracks transient "Copied!" badge on clickable Conv ID / Run ID / Thread ID header pills
  const [copiedIdKey, setCopiedIdKey] = useState<"conv" | "run" | "thread" | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Refs coordinating background polling against active mutations, unmount, and focus/visibility event bursts
  const mountedRef = useRef(true);
  const actionLoadingRef = useRef(false);
  const selectedTxRef = useRef<Transaction | null>(null);
  const syncInFlightRef = useRef(false);
  const fetchSeqRef = useRef(0);
  const lastFocusSyncAtRef = useRef(0);

  // Keeps `actionLoadingRef` synchronized synchronously so background polls abort immediately when a mutation begins
  const setActionBusy = useCallback((busy: boolean) => {
    actionLoadingRef.current = busy;
    setActionLoading(busy);
  }, []);

  // Track mount lifecycle safely across React 19 Strict Mode double-mount cycles
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Keep `selectedTxRef` mirrored with the active ticket so background sync reconciles without stale closures
  useEffect(() => {
    selectedTxRef.current = selectedTx;
  }, [selectedTx]);

  // Clear pending copy-feedback timer on unmount
  useEffect(() => {
    return () => {
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  // Toggle queue collapse and persist user preference on desktop viewports
  const toggleQueueCollapsed = useCallback((nextValue?: boolean) => {
    setIsQueueCollapsed((prev) => {
      const next = nextValue !== undefined ? nextValue : !prev;
      try {
        if (!window.matchMedia("(max-width: 767px)").matches) {
          localStorage.setItem(HITL_QUEUE_COLLAPSED_STORAGE_KEY, String(next));
        }
      } catch {
        // Ignore storage quota/privacy errors
      }
      return next;
    });
  }, []);

  // Copies a full provenance ID from the detail header and shows 1500ms confirmation feedback
  async function handleCopyId(target: "conv" | "run" | "thread", value: string) {
    const copied = await copyTextToClipboard(value);
    if (!copied) return;
    setCopiedIdKey(target);
    if (copyTimerRef.current) {
      clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = setTimeout(() => {
      setCopiedIdKey(null);
      copyTimerRef.current = null;
    }, 1500);
  }

  // Focus the optional rejection-reason input whenever the inline reject bar opens
  useEffect(() => {
    if (isRejecting) {
      rejectInputRef.current?.focus();
    }
  }, [isRejecting]);

  // Listen to "(max-width: 767px)" media query changes and restore persisted desktop queue collapse preference
  useEffect(() => {
    const mql = window.matchMedia("(max-width: 767px)");
    const handleViewportChange = (e: MediaQueryListEvent | MediaQueryList) => {
      const mobile = e.matches;
      setIsMobile(mobile);
      if (mobile) {
        // Auto-collapse queue menu on mobile viewports to maximize vertical editor real estate
        setIsQueueCollapsed(true);
      } else {
        try {
          const saved = localStorage.getItem(HITL_QUEUE_COLLAPSED_STORAGE_KEY);
          if (saved !== null) {
            setIsQueueCollapsed(saved === "true");
          }
        } catch {
          // Ignore storage access errors
        }
      }
    };
    handleViewportChange(mql);
    mql.addEventListener("change", handleViewportChange);
    return () => mql.removeEventListener("change", handleViewportChange);
  }, []);

  // useCallback: Memoizes the function so callers can reuse a stable reference across renders.
  // keepId: After approve/rebase we re-select by ID from the FRESH list, so the panel never shows a stale
  // (already-approved or pre-rebase) copy of the transaction — the old code kept the stale object selected.
  // options.silent: Background polling & focus-recovery refreshes skip `setLoading(true)` (no "Loading queue..." flicker)
  // and preserve the active ticket + object reference unless its contents or availability actually changed.
  const fetchPending = useCallback(
    async (keepId?: number, options?: { silent?: boolean; manual?: boolean }) => {
      const silent = options?.silent ?? false;
      const manual = options?.manual ?? false;

      // Never overlap background polls or race active approve/reject/rebase/undo mutations
      if (silent && !manual && (syncInFlightRef.current || actionLoadingRef.current)) return;
      if (manual && actionLoadingRef.current) return;

      const seq = ++fetchSeqRef.current;
      syncInFlightRef.current = true;
      if (!silent) {
        setLoading(true);
      }
      if (manual) {
        setIsRefreshing(true);
      }

      try {
        // Promise.all: Runs both requests concurrently and waits for both (queue + undo list)
        const [pending, recent] = await Promise.all([getPendingHitl(), getRecentRevisions(10)]);
        if (!mountedRef.current || seq !== fetchSeqRef.current) return;
        // If a mutation began while a silent poll was in flight, let the mutation's post-action refresh win
        if (silent && actionLoadingRef.current) return;

        setTransactions((prev) => (areHitlTransactionListsEqual(prev, pending) ? prev : pending));
        setRevisions((prev) => (areHitlRevisionListsEqual(prev, recent) ? prev : recent));
        // Broadcast exact pending count so global `Sidebar.tsx` badge updates immediately in 0ms
        dispatchHitlQueueUpdated(pending.length);

        const { nextSelected, selectionChanged, contentChanged } = reconcileSelectedTransaction(
          selectedTxRef.current,
          pending,
          keepId
        );
        if (nextSelected !== selectedTxRef.current) {
          selectedTxRef.current = nextSelected;
          setSelectedTx(nextSelected);
        }
        if (selectionChanged) {
          setConflict(null);
          setCopiedIdKey(null);
          setIsRejecting(false);
          setRejectReason("");
          setShowUnchangedFrontmatter(false);
          setHunkNav({ active: 0, total: 0 });
          setView((prev) => (prev === "conflict" ? "rendered_diff" : prev));
        } else if (contentChanged) {
          setConflict(null);
          setView((prev) => (prev === "conflict" ? "rendered_diff" : prev));
        }
        if (pending.length === 0) {
          setIsConfirmingBatch(false);
        }
        if (manual) {
          setError(null);
        }
      } catch (e) {
        if ((!silent || manual) && mountedRef.current && seq === fetchSeqRef.current) {
          setError(e instanceof Error ? e.message : "Failed to fetch HITL queue");
        }
      } finally {
        if (seq === fetchSeqRef.current) {
          syncInFlightRef.current = false;
        }
        if (!silent && mountedRef.current) {
          setLoading(false);
        }
        if (manual && mountedRef.current) {
          setIsRefreshing(false);
        }
      }
    },
    []
  );

  useEffect(() => {
    let active = true; // Cleanup flag prevents setting state if the component unmounts mid-request
    const seq = ++fetchSeqRef.current;
    syncInFlightRef.current = true;
    Promise.all([getPendingHitl(), getRecentRevisions(10)])
      .then(([pending, recent]) => {
        if (!active || seq !== fetchSeqRef.current) return;
        setTransactions(pending);
        setRevisions(recent);
        dispatchHitlQueueUpdated(pending.length);
        const initialSelected = pending[0] ?? null;
        selectedTxRef.current = initialSelected;
        setSelectedTx(initialSelected);
      })
      .catch((e) => {
        if (active && seq === fetchSeqRef.current) {
          setError(e instanceof Error ? e.message : "Failed to fetch HITL queue");
        }
      })
      .finally(() => {
        if (seq === fetchSeqRef.current) {
          syncInFlightRef.current = false;
        }
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  // Automatically keep the Review Queue, badge count, and undo ledger in sync via visible-tab polling + focus/visibility/online recovery
  useEffect(() => {
    const triggerFocusSync = () => {
      if (document.visibilityState !== "visible") return;
      const now = Date.now();
      if (now - lastFocusSyncAtRef.current < HITL_FOCUS_SYNC_THROTTLE_MS) return;
      lastFocusSyncAtRef.current = now;
      void fetchPending(undefined, { silent: true });
    };

    const pollInterval = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void fetchPending(undefined, { silent: true });
      }
    }, HITL_QUEUE_POLL_INTERVAL_MS);

    document.addEventListener("visibilitychange", triggerFocusSync);
    window.addEventListener("focus", triggerFocusSync);
    window.addEventListener("online", triggerFocusSync);
    return () => {
      window.clearInterval(pollInterval);
      document.removeEventListener("visibilitychange", triggerFocusSync);
      window.removeEventListener("focus", triggerFocusSync);
      window.removeEventListener("online", triggerFocusSync);
    };
  }, [fetchPending]);

  // Switching cards clears any conflict, copy-badge, hunk-counter, or reject-draft state that belonged to the previous card
  const selectTx = useCallback(
    (tx: Transaction) => {
      selectedTxRef.current = tx;
      setSelectedTx(tx);
      setConflict(null);
      setCopiedIdKey(null);
      setIsRejecting(false);
      setRejectReason("");
      setShowUnchangedFrontmatter(false);
      setHunkNav({ active: 0, total: 0 });
      setView((prev) => (prev === "conflict" ? "rendered_diff" : prev));
      if (isMobile) {
        setIsQueueCollapsed(true);
      }
    },
    [isMobile]
  );

  const handleApprove = useCallback(
    async (force = false) => {
      if (!selectedTx) return;
      setActionBusy(true);
      setError(null);
      setCopiedIdKey(null);
      setIsRejecting(false);
      setRejectReason("");
      setIsConfirmingBatch(false);
      try {
        const res = await approveHitl(selectedTx.id, force);
        setNotice(
          `Applied Ticket #${selectedTx.id} → ${res.target_file.split("/").pop()}${
            res.forced ? " (forced)" : ""
          }. Undo is available in Recently Applied.`
        );
        setConflict(null);
        setView("rendered_diff");
        await fetchPending();
      } catch (e) {
        // 409 stale_base: the note changed on disk since staging -> open the 3-way conflict view instead of failing
        if (e instanceof ApiError && e.status === 409 && isHitlConflict(e.detail)) {
          setConflict(e.detail);
          setConflictPane("your_edits");
          setView("conflict");
        } else {
          setError(e instanceof Error ? e.message : "Failed to approve transaction");
        }
      } finally {
        setActionBusy(false);
      }
    },
    [selectedTx, fetchPending, setActionBusy]
  );

  async function handleReject() {
    if (!selectedTx) return;
    setActionBusy(true);
    setError(null);
    setCopiedIdKey(null);
    setIsConfirmingBatch(false);
    const trimmedReason = rejectReason.trim() || undefined;
    try {
      await rejectHitl(selectedTx.id, trimmedReason);
      const filename = selectedTx.target_file.split("/").pop() || selectedTx.target_file;
      setNotice(`Rejected Ticket #${selectedTx.id} → ${filename} (notice queued for agent).`);
      setConflict(null);
      setIsRejecting(false);
      setRejectReason("");
      setView("rendered_diff");
      await fetchPending();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to reject transaction");
    } finally {
      setActionBusy(false);
    }
  }

  // Non-delete pending transactions eligible for safe batch approval (`delete` tickets always require explicit individual review)
  const batchApprovableTxs = useMemo(
    () => transactions.filter((t) => normalizeActionType(t.action_type) !== "delete"),
    [transactions]
  );
  const skippedDeleteCount = transactions.length - batchApprovableTxs.length;

  // Commits all non-delete pending transactions sequentially in ascending ticket ID order, stopping cleanly on any 409 conflict
  async function handleBatchApprove() {
    if (batchApprovableTxs.length === 0) return;
    setActionBusy(true);
    setError(null);
    setCopiedIdKey(null);
    setIsRejecting(false);
    setRejectReason("");
    setIsConfirmingBatch(false);

    const ordered = [...batchApprovableTxs].sort((a, b) => a.id - b.id);
    let appliedCount = 0;
    let conflictEntry: { tx: Transaction; detail: HitlConflictDetail } | null = null;
    let failureMsg: string | null = null;

    try {
      for (const tx of ordered) {
        try {
          await approveHitl(tx.id, false);
          appliedCount++;
        } catch (e) {
          if (e instanceof ApiError && e.status === 409 && isHitlConflict(e.detail)) {
            conflictEntry = { tx, detail: e.detail };
            break;
          }
          failureMsg = `Ticket #${tx.id}: ${e instanceof Error ? e.message : "Failed to approve"}`;
          break;
        }
      }

      if (conflictEntry) {
        await fetchPending(conflictEntry.tx.id);
        setConflict(conflictEntry.detail);
        setConflictPane("your_edits");
        setView("conflict");
        if (appliedCount > 0) {
          setNotice(
            `Applied ${appliedCount} ${appliedCount === 1 ? "ticket" : "tickets"}; paused on Ticket #${conflictEntry.tx.id} due to disk drift.`
          );
        }
      } else {
        await fetchPending();
        if (failureMsg) {
          setError(
            appliedCount > 0
              ? `Applied ${appliedCount} ${appliedCount === 1 ? "ticket" : "tickets"}, then stopped — ${failureMsg}`
              : failureMsg
          );
        } else {
          const skipSuffix =
            skippedDeleteCount > 0
              ? ` (${skippedDeleteCount} deletion ${skippedDeleteCount === 1 ? "ticket" : "tickets"} kept for manual review)`
              : "";
          setNotice(
            `Batch-applied ${appliedCount} ${appliedCount === 1 ? "ticket" : "tickets"}${skipSuffix}. Undo is available in Recently Applied.`
          );
        }
      }
    } finally {
      setActionBusy(false);
    }
  }

  // Rebase: 3-way merge the agent's edit onto the current disk text, then show the refreshed diff
  async function handleRebase() {
    if (!selectedTx) return;
    setActionBusy(true);
    setError(null);
    setCopiedIdKey(null);
    setIsRejecting(false);
    setRejectReason("");
    try {
      const res = await rebaseHitl(selectedTx.id);
      setNotice(`Ticket #${selectedTx.id}: ${res.message}. Review the updated diff, then approve.`);
      setConflict(null);
      setView("rendered_diff");
      await fetchPending(selectedTx.id);
    } catch (e) {
      if (e instanceof ApiError && isHitlConflict(e.detail)) {
        setError(`Rebase failed: ${e.detail.message}`);
      } else {
        setError(e instanceof Error ? e.message : "Failed to rebase transaction");
      }
    } finally {
      setActionBusy(false);
    }
  }

  // Undo: restore the pre-approval snapshot; if the note changed since approval, ask before forcing
  async function handleUndo(rev: HitlRevision, force = false) {
    setActionBusy(true);
    setError(null);
    try {
      await rollbackHitl(rev.tx_id, force);
      setNotice(`Rolled back Ticket #${rev.tx_id} → ${rev.target_file.split("/").pop()}.`);
      await fetchPending(selectedTx?.id);
    } catch (e) {
      if (!force && e instanceof ApiError && e.status === 409) {
        // window.confirm: Blocking native dialog; returns true on OK. Forced undo still keeps the newer text in the ledger.
        const ok = window.confirm(
          `${rev.target_file.split("/").pop()} was edited after this approval.\n\n` +
            `Undo anyway? The newer text will be overwritten (but preserved in the revisions ledger).`
        );
        if (ok) {
          setActionBusy(false);
          return handleUndo(rev, true);
        }
      } else {
        setError(e instanceof Error ? e.message : "Failed to roll back transaction");
      }
    } finally {
      setActionBusy(false);
    }
  }

  // Precompute Markdown block & frontmatter diff once per selected transaction so both the Unified Sticky Toolbar
  // and `<RenderedMarkdownDiff />` share exact `+added / -removed / hunks / frontmatter` metrics with zero duplicate diffing.
  const selectedDocDiff = useMemo(() => {
    if (!selectedTx) return null;
    return computeMarkdownDocumentDiff(
      selectedTx.original_content || "",
      selectedTx.proposed_content || ""
    );
  }, [selectedTx]);

  // Determine whether the active note has distant unchanged blocks or folded table rows (`contextBlocks: 1`)
  const hasFoldableContext = useMemo(() => {
    if (!selectedDocDiff) return false;
    return hasFoldableDiffContext(selectedDocDiff.chunks, {
      contextBlocks: 1,
      minFoldBlocks: 2,
      tableContextRows: 2,
      tableMinFoldRows: 3,
    });
  }, [selectedDocDiff]);

  const handleHunkStateChange = useCallback((active: number, total: number) => {
    setHunkNav((prev) => (prev.active === active && prev.total === total ? prev : { active, total }));
  }, []);

  // Keyboard Triage Shortcuts:
  //   j / ArrowDown -> Next pending ticket       k / ArrowUp -> Previous pending ticket
  //   n             -> Next diff hunk            p           -> Previous diff hunk
  //   a             -> Approve active ticket     r           -> Open inline reject reason bar
  //   v             -> Cycle review view mode    e           -> Expand/collapse full reasoning
  //   [             -> Toggle queue sidebar
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
      if (isEditableKeyboardTarget(e.target)) return;

      const key = e.key;
      const lower = key.toLowerCase();

      if (lower === "[") {
        e.preventDefault();
        toggleQueueCollapsed();
        return;
      }

      if ((lower === "j" || key === "ArrowDown") && transactions.length > 0) {
        e.preventDefault();
        const idx = selectedTx ? transactions.findIndex((t) => t.id === selectedTx.id) : -1;
        const nextTx = transactions[(idx + 1) % transactions.length];
        if (nextTx) selectTx(nextTx);
        return;
      }

      if ((lower === "k" || key === "ArrowUp") && transactions.length > 0) {
        e.preventDefault();
        const idx = selectedTx ? transactions.findIndex((t) => t.id === selectedTx.id) : 0;
        const prevTx = transactions[(idx - 1 + transactions.length) % transactions.length];
        if (prevTx) selectTx(prevTx);
        return;
      }

      if (!selectedTx) return;

      if (lower === "n") {
        e.preventDefault();
        if (view !== "rendered_diff") {
          setView("rendered_diff");
        } else {
          diffViewerRef.current?.jumpToHunk(1);
        }
        return;
      }

      if (lower === "p") {
        e.preventDefault();
        if (view !== "rendered_diff") {
          setView("rendered_diff");
        } else {
          diffViewerRef.current?.jumpToHunk(-1);
        }
        return;
      }

      if (lower === "a" && !actionLoading && !conflict && !isRejecting) {
        e.preventDefault();
        void handleApprove(false);
        return;
      }

      if (lower === "r" && !actionLoading) {
        e.preventDefault();
        setIsRejecting((prev) => !prev);
        return;
      }

      if (lower === "v" && view !== "conflict") {
        e.preventDefault();
        setView((prev) =>
          prev === "rendered_diff"
            ? "raw_diff"
            : prev === "raw_diff"
            ? "preview"
            : "rendered_diff"
        );
        return;
      }

      if (lower === "e" && selectedTx.reasoning) {
        e.preventDefault();
        setIsReasoningExpanded((prev) => !prev);
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [
    transactions,
    selectedTx,
    view,
    actionLoading,
    conflict,
    isRejecting,
    toggleQueueCollapsed,
    selectTx,
    handleApprove,
  ]);

  // Parse structured JSON reasoning outside JSX construction to satisfy `react-hooks/error-boundaries`
  let parsedReasoning: { decision?: string; confidence?: number; alternatives_considered?: string[] } | null = null;
  if (selectedTx?.reasoning) {
    try {
      parsedReasoning = JSON.parse(selectedTx.reasoning);
    } catch {
      parsedReasoning = null;
    }
  }

  let reasoningSummaryText: string | null = null;
  let reasoningExpandedDisplay: React.ReactNode = null;
  if (selectedTx?.reasoning) {
    if (parsedReasoning && typeof parsedReasoning === "object" && "decision" in parsedReasoning) {
      const confSuffix =
        typeof parsedReasoning.confidence === "number"
          ? ` (${(parsedReasoning.confidence * 100).toFixed(0)}% confidence)`
          : "";
      reasoningSummaryText = `${parsedReasoning.decision ?? ""}${confSuffix}`;
      reasoningExpandedDisplay = (
        <div className="text-xs text-text-primary/90 space-y-1 leading-relaxed">
          <p>
            <span className="font-semibold text-text-primary">Decision:</span> {parsedReasoning.decision}
          </p>
          {typeof parsedReasoning.confidence === "number" && (
            <p>
              <span className="font-semibold text-text-primary">Confidence:</span>{" "}
              {(parsedReasoning.confidence * 100).toFixed(0)}%
            </p>
          )}
          {parsedReasoning.alternatives_considered && parsedReasoning.alternatives_considered.length > 0 && (
            <p>
              <span className="font-semibold text-text-primary">Alternatives:</span>{" "}
              {parsedReasoning.alternatives_considered.join(", ")}
            </p>
          )}
        </div>
      );
    } else {
      // Collapse newlines into single spaces for the 1-line preview strip; preserve `whitespace-pre-line` bullets when expanded
      reasoningSummaryText = selectedTx.reasoning.replace(/\s+/g, " ").trim();
      reasoningExpandedDisplay = (
        <p className="text-xs text-text-primary/90 whitespace-pre-line leading-relaxed">
          {selectedTx.reasoning}
        </p>
      );
    }
  }

  // Deduplicate Head Agent `thread_id === conversation_id` and subagent `<conv>:<agent>` composite IDs
  const selectedProvenance = selectedTx ? resolveHitlProvenance(selectedTx) : null;
  // Detect external IDE/CLI harness provenance so we render the custom External Agent badge and suppress internal `/chat` deep links
  const isSelectedExternalAgent = selectedTx
    ? isExternalHitlAgent(selectedTx.agent_role, selectedTx.agent_name, selectedTx.agent_id)
    : false;
  const selectedNormAction = normalizeActionType(selectedTx?.action_type);
  const isSelectedPureCreation =
    Boolean(selectedTx) &&
    (selectedNormAction === "create" ||
      selectedNormAction === "write" ||
      selectedNormAction === "archive_asset" ||
      !(selectedTx?.original_content || "").trim()) &&
    Boolean(selectedTx?.proposed_content?.trim());

  // Tab button styling helper (active tab gets the amber accent)
  const tabClass = (active: boolean) =>
    `px-2.5 py-1 text-xs font-medium rounded-md transition-colors cursor-pointer ${
      active
        ? "bg-accent-amber/15 text-accent-amber border border-accent-amber/30"
        : "text-text-muted hover:text-text-primary border border-transparent"
    }`;

  // diffOptions: merges static single-window DIFF_OPTIONS (`renderSideBySide: false`) with viewport-aware typography:
  // - renderSideBySide: always `false` so Monaco renders in one unified window on every screen size (never side-by-side)
  // - fontSize: 12 on mobile maximizes character density across narrow phone viewports, 13.5 on desktop
  // - lineNumbersMinChars: 3 on mobile reclaims horizontal gutter width for actual diff text
  // - padding: compact 8px top padding on mobile vs 12px on desktop
  // - automaticLayout: true guarantees ResizeObserver continuously adapts Monaco to container dimensions
  const diffOptions = {
    ...DIFF_OPTIONS,
    renderSideBySide: false,
    fontSize: isMobile ? 12 : 13.5,
    lineNumbersMinChars: isMobile ? 3 : 4,
    padding: { top: isMobile ? 8 : 12, bottom: isMobile ? 8 : 12 },
    automaticLayout: true,
  };

  // Pre-split proposed note frontmatter for the clean Pre-Commit Preview tab so YAML fences render as a Metadata pill bar
  const previewParsed = selectedTx
    ? splitNoteFrontmatter(selectedTx.proposed_content || "")
    : { cleanContent: "", frontmatterRaw: null, markdownBody: "" };

  return (
    <div className="flex flex-col md:flex-row min-h-[calc(100dvh-4rem)] md:h-screen md:overflow-hidden bg-bg-primary">
      {/* ── Collapsible Queue Sidebar Menu ────────────────── */}
      {isQueueCollapsed ? (
        // Collapsed Rail: Slim horizontal pill strip on mobile (< 768px) or vertical rail (w-14) on desktop (`md:`)
        <aside
          className="w-full md:w-14 border-b md:border-b-0 md:border-r border-border-subtle flex flex-row md:flex-col bg-bg-secondary/40 py-2 px-3 md:py-3.5 md:px-0 items-center gap-2 md:gap-0 shrink-0 transition-all duration-300 ease-in-out select-none"
          aria-label="Collapsed Review Queue"
        >
          <button
            onClick={() => toggleQueueCollapsed(false)}
            className="p-2 rounded-lg text-text-muted hover:text-accent-amber hover:bg-bg-surface transition-colors flex items-center justify-center shrink-0 cursor-pointer"
            title="Expand Review Queue ([)"
            aria-label="Expand Review Queue"
          >
            <svg className="w-4 h-4 rotate-90 md:rotate-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M13 5l7 7-7 7M5 5l7 7-7 7" />
            </svg>
          </button>

          {/* Pending Counter Badge */}
          <div
            onClick={() => toggleQueueCollapsed(false)}
            className="md:mt-2.5 cursor-pointer flex flex-row md:flex-col items-center gap-1 px-2 py-1 md:px-1.5 md:py-1.5 rounded-lg bg-accent-amber/10 border border-accent-amber/30 text-accent-amber text-[10px] font-semibold shrink-0"
            title={`${transactions.length} Pending Decisions — Click to expand ([)`}
          >
            <span>🔒</span>
            <span>{transactions.length}</span>
          </div>

          {/* List of pending transaction IDs for direct switching while collapsed */}
          <div className="md:mt-3 flex-1 overflow-x-auto md:overflow-x-visible md:overflow-y-auto flex flex-row md:flex-col items-center gap-1.5 md:gap-0 md:space-y-1.5 w-full md:px-2">
            {transactions.map((tx) => (
              <button
                key={tx.id}
                onClick={() => selectTx(tx)}
                className={`w-9 h-8 shrink-0 rounded-lg flex items-center justify-center text-[11px] font-mono transition-all cursor-pointer ${
                  selectedTx?.id === tx.id
                    ? "bg-accent-amber/20 text-accent-amber border border-accent-amber/50 shadow-[0_0_10px_rgba(251,191,36,0.2)] font-bold"
                    : "text-text-muted hover:text-text-primary hover:bg-bg-surface"
                }`}
                title={`[${formatAction(tx.action_type)}] ${tx.target_file.split("/").pop()} · Ticket #${tx.id} (${formatHitlAgentRole(tx.agent_role, tx.agent_name, tx.agent_id)})`}
              >
                #{tx.id}
              </button>
            ))}
          </div>
        </aside>
      ) : (
        // Expanded Menu: Drag-resizable column (`nexus_hitl_queue_width`, default 288px) with compact cards, batch approve, and collapsible Recently Applied ledger
        <aside
          style={queueResize.panelStyle}
          className={`relative w-full md:w-[var(--panel-width)] max-h-[36vh] md:max-h-none md:h-full border-b md:border-b-0 md:border-r border-border-subtle flex flex-col bg-bg-secondary/40 shrink-0 ${
            queueResize.isResizing ? "select-none transition-none" : "transition-[width] duration-200 ease-in-out"
          }`}
          aria-label="Review Queue Menu"
        >
          <ColumnResizeHandle
            resize={queueResize}
            minWidth={210}
            maxWidth={620}
            accent="amber"
            ariaLabel="Resize HITL review queue"
          />
          <div className="px-3 py-2.5 border-b border-border-subtle flex justify-between items-center gap-2 shrink-0">
            <div className="flex items-center gap-2 min-w-0">
              <h2 className="font-semibold text-sm text-text-primary truncate">Review Queue</h2>
              <span className="bg-accent-amber/20 text-accent-amber border border-accent-amber/30 text-[11px] px-1.5 py-0.5 rounded-full font-mono font-semibold shrink-0">
                {transactions.length}
              </span>
            </div>
            <div className="flex items-center gap-1 shrink-0">
              {batchApprovableTxs.length >= 2 && (
                <button
                  type="button"
                  onClick={() => setIsConfirmingBatch((prev) => !prev)}
                  disabled={actionLoading}
                  aria-expanded={isConfirmingBatch}
                  className="px-2 py-1 rounded-md text-[11px] font-medium bg-accent-emerald/12 border border-accent-emerald/35 text-accent-emerald hover:bg-accent-emerald/20 transition-colors disabled:opacity-50 cursor-pointer"
                  title={`Batch-approve all ${batchApprovableTxs.length} non-delete pending edits`}
                >
                  Approve All ({batchApprovableTxs.length})
                </button>
              )}
              {/* Manual Refresh Queue button */}
              <button
                type="button"
                onClick={() => void fetchPending(undefined, { silent: true, manual: true })}
                disabled={isRefreshing || actionLoading}
                className="p-1.5 rounded-lg text-text-muted hover:text-accent-amber hover:bg-bg-surface transition-colors disabled:opacity-50 cursor-pointer"
                title="Refresh Review Queue"
                aria-label="Refresh Review Queue"
              >
                <svg
                  className={`w-3.5 h-3.5 ${isRefreshing ? "animate-spin text-accent-amber" : ""}`}
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth={2}
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"
                  />
                </svg>
              </button>
              {/* Collapse toggle button */}
              <button
                onClick={() => toggleQueueCollapsed(true)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-bg-surface transition-colors cursor-pointer"
                title="Collapse Review Queue ([)"
                aria-label="Collapse Review Queue"
              >
                <svg className="w-3.5 h-3.5 rotate-90 md:rotate-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M11 19l-7-7 7-7m8 14l-7-7 7-7" />
                </svg>
              </button>
            </div>
          </div>

          {/* Non-blocking Inline Batch Approval Confirmation Strip */}
          {isConfirmingBatch && batchApprovableTxs.length >= 2 && (
            <div className="px-3 py-2 border-b border-accent-emerald/25 bg-accent-emerald/[0.07] text-xs space-y-1.5 shrink-0">
              <p className="text-text-primary leading-snug">
                Apply <span className="font-semibold text-accent-emerald">{batchApprovableTxs.length}</span> non-delete edits in ticket order?
                {skippedDeleteCount > 0 && (
                  <span className="block text-[11px] text-accent-amber mt-0.5">
                    ({skippedDeleteCount} deletion {skippedDeleteCount === 1 ? "ticket" : "tickets"} kept for manual review)
                  </span>
                )}
              </p>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void handleBatchApprove()}
                  disabled={actionLoading}
                  className="px-2.5 py-1 rounded-md bg-accent-emerald/20 border border-accent-emerald/45 text-accent-emerald hover:bg-accent-emerald/30 text-[11px] font-semibold transition-colors disabled:opacity-50 cursor-pointer"
                >
                  {actionLoading ? "Applying..." : `Confirm (${batchApprovableTxs.length})`}
                </button>
                <button
                  type="button"
                  onClick={() => setIsConfirmingBatch(false)}
                  disabled={actionLoading}
                  className="px-2 py-1 rounded-md text-[11px] text-text-muted hover:text-text-secondary transition-colors cursor-pointer"
                >
                  Cancel
                </button>
              </div>
            </div>
          )}

          <div className="overflow-y-auto flex-1">
            {loading ? (
              <div className="p-4 text-text-muted text-xs">Loading queue...</div>
            ) : transactions.length === 0 ? (
              <div className="p-8 text-center text-text-muted text-sm">
                <span className="text-2xl block mb-2">🎉</span>
                No pending decisions.
              </div>
            ) : (
              <ul className="divide-y divide-border-subtle">
                {transactions.map((tx) => {
                  const isSelected = selectedTx?.id === tx.id;
                  const isExternal = isExternalHitlAgent(tx.agent_role, tx.agent_name, tx.agent_id);
                  return (
                    <li key={tx.id}>
                      <button
                        onClick={() => selectTx(tx)}
                        className={`w-full text-left px-3 py-2.5 transition-colors cursor-pointer ${
                          isSelected
                            ? "bg-accent-amber/[0.08] border-l-2 border-accent-amber"
                            : "border-l-2 border-transparent hover:bg-bg-surface/60"
                        }`}
                      >
                        {/* Row 1: Action Verb + Ticket # + Short Timestamp */}
                        <div className="flex items-center justify-between gap-2 mb-0.5">
                          <div className="flex items-center gap-1.5 min-w-0">
                            <span className={`text-[11px] font-mono font-semibold capitalize ${getActionTheme(tx.action_type).text}`}>
                              {formatAction(tx.action_type)}
                            </span>
                            <span className="text-[11px] font-mono text-accent-amber/90 font-semibold">
                              #{tx.id}
                            </span>
                            {(tx.contributor_conversation_ids?.length ?? 0) > 1 && (
                              <span
                                className="px-1 py-0.2 rounded border border-accent-cyan/35 bg-accent-cyan/10 text-accent-cyan text-[9.5px] font-mono font-semibold shrink-0"
                                title={`Co-staged across ${tx.contributor_conversation_ids!.length} conversations: ${tx.contributor_conversation_ids!.join(", ")}`}
                              >
                                +{tx.contributor_conversation_ids!.length - 1} conv
                              </span>
                            )}
                          </div>
                          <span className="text-[10px] text-text-muted shrink-0">
                            {new Date(tx.created_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
                          </span>
                        </div>

                        {/* Row 2: Target Filename */}
                        <h3
                          className="font-semibold text-[13px] text-text-primary truncate leading-snug"
                          title={tx.destination_file ? `${tx.target_file} → ${tx.destination_file}` : tx.target_file}
                        >
                          {tx.destination_file
                            ? `${tx.target_file.split("/").pop()} → ${tx.destination_file.split("/").pop()}`
                            : tx.target_file.split("/").pop() || tx.target_file}
                        </h3>

                        {/* Row 3: Compact Folder Hint + Agent/Run Provenance (agent_id exposed on hover tooltip) */}
                        <div className="flex items-center justify-between gap-2 text-[11px] text-text-muted mt-0.5">
                          <span className="font-mono truncate" title={tx.target_file}>
                            {formatParentFolderHint(tx.destination_file || tx.target_file)}
                          </span>
                          {isExternal ? (
                            <span
                              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-accent-cyan/35 bg-accent-cyan/10 text-accent-cyan text-[10px] font-mono font-medium shrink-0"
                              title={tx.agent_id ? `Agent ID: ${tx.agent_id}` : undefined}
                            >
                              <span className="w-1.5 h-1.5 rounded-full bg-accent-cyan shrink-0" />
                              <span>External Agent</span>
                            </span>
                          ) : (
                            <span
                              className="truncate shrink-0 max-w-[58%] text-text-secondary text-[10px] font-mono"
                              title={tx.agent_id ? `Agent ID: ${tx.agent_id}` : undefined}
                            >
                              {tx.run_id ? `#${tx.run_id}` : formatHitlAgentRole(tx.agent_role, tx.agent_name, tx.agent_id)}
                            </span>
                          )}
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>

          {/* Recently Applied - Collapsible undo list backed by the `revisions` snapshot ledger */}
          {revisions.length > 0 && (
            <div className="border-t border-border-subtle shrink-0 overflow-hidden bg-bg-secondary/60">
              <button
                type="button"
                onClick={() => setIsRecentCollapsed((prev) => !prev)}
                className="w-full px-3 py-2 flex items-center justify-between text-[11px] font-semibold text-text-muted uppercase tracking-wider hover:text-text-secondary hover:bg-bg-surface/40 transition-colors cursor-pointer"
                title={isRecentCollapsed ? "Expand Recently Applied menu" : "Collapse Recently Applied menu"}
                aria-expanded={!isRecentCollapsed}
              >
                <span className="flex items-center gap-1.5">
                  <span>📜</span>
                  <span>Recently Applied ({revisions.length})</span>
                </span>
                <svg
                  className={`w-3.5 h-3.5 transition-transform duration-200 ${isRecentCollapsed ? "-rotate-90" : "rotate-0"}`}
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth={2}
                >
                  <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
                </svg>
              </button>
              {!isRecentCollapsed && (
                <div className="max-h-44 overflow-y-auto border-t border-border-subtle/60">
                  <ul className="py-1">
                    {revisions.map((rev) => (
                      <li key={rev.id} className="px-3 py-1.5 flex items-center justify-between gap-2 text-xs">
                        <span
                          className={`truncate ${rev.rolled_back ? "text-text-muted line-through" : "text-text-secondary"}`}
                          title={rev.target_file}
                        >
                          #{rev.tx_id} · {rev.target_file.split("/").pop()}
                        </span>
                        {rev.rolled_back ? (
                          <span className="text-text-muted text-[11px] shrink-0">undone</span>
                        ) : (
                          <button
                            onClick={() => handleUndo(rev)}
                            disabled={actionLoading}
                            className="shrink-0 px-2 py-0.5 rounded border border-accent-rose/30 text-accent-rose hover:bg-accent-rose/10 text-[11px] disabled:opacity-50 cursor-pointer"
                          >
                            Undo
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </aside>
      )}

      {/* ── Main Review Area ───────────────────────────────── */}
      <div className="flex-1 flex flex-col min-h-[60vh] md:min-h-0 md:h-full md:overflow-hidden bg-bg-primary min-w-0">
        {error && (
          <div className="px-4 py-2 bg-accent-rose/10 text-accent-rose border-b border-accent-rose/25 text-xs flex justify-between items-center gap-3 shrink-0">
            <span>{error}</span>
            <button onClick={() => setError(null)} className="opacity-60 hover:opacity-100 cursor-pointer">
              ✕
            </button>
          </div>
        )}
        {notice && (
          <div className="px-4 py-2 bg-accent-cyan/10 text-accent-cyan border-b border-accent-cyan/25 text-xs flex justify-between items-center gap-3 shrink-0">
            <span>{notice}</span>
            <button onClick={() => setNotice(null)} className="opacity-60 hover:opacity-100 cursor-pointer">
              ✕
            </button>
          </div>
        )}

        {!selectedTx ? (
          <div className="flex-1 flex items-center justify-center text-text-muted flex-col gap-3 p-8">
            <span className="text-4xl">🕵️‍♂️</span>
            <p className="text-sm">Select a transaction to review</p>
          </div>
        ) : (
          <>
            {/* ── Compact Header & Context Strip ──────────────── */}
            <div className="px-4 py-2.5 md:px-5 md:py-3 border-b border-border-subtle bg-bg-secondary/35 shrink-0">
              <div className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-2.5">
                <div className="min-w-0 flex-1">
                  {/* Line 1: Action Badge + Target Note Filename + Ticket # */}
                  <div className="flex items-center gap-2 flex-wrap">
                    <span
                      className={`px-1.5 py-0.5 text-[11px] font-mono font-bold rounded capitalize border shrink-0 ${
                        getActionTheme(selectedTx.action_type).badge
                      }`}
                    >
                      {formatAction(selectedTx.action_type)}
                    </span>
                    <h1 className="text-base md:text-lg font-bold text-text-primary leading-tight break-words">
                      {selectedTx.destination_file
                        ? `${selectedTx.target_file.split("/").pop()} → ${selectedTx.destination_file.split("/").pop()}`
                        : selectedTx.target_file.split("/").pop() || selectedTx.target_file}
                    </h1>
                    <span className="text-xs font-mono font-semibold text-accent-amber shrink-0">
                      Ticket #{selectedTx.id}
                    </span>
                  </div>

                  {/* Line 2: Vault Path (+ Open in Vault link) & Compound Copy/Deep-Link Provenance Pills */}
                  <div className="flex items-center flex-wrap gap-x-2 gap-y-1 mt-1 text-[11px]">
                    <span className="font-mono text-text-muted break-all">
                      {selectedTx.destination_file
                        ? `${selectedTx.target_file} → ${selectedTx.destination_file}`
                        : selectedTx.target_file}
                    </span>

                    {!isSelectedPureCreation && (
                      <Link
                        href={`/vault?note=${encodeURIComponent(toVaultRelativeNotePath(selectedTx.target_file))}`}
                        className="inline-flex items-center gap-0.5 font-mono text-accent-cyan/85 hover:text-accent-cyan transition-colors shrink-0"
                        title="Open current disk note in Brain Explorer (/vault)"
                      >
                        <span>Vault</span>
                        <span>↗</span>
                      </Link>
                    )}

                    <span className="text-text-muted">·</span>

                    {isSelectedExternalAgent ? (
                      <span
                        className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-accent-cyan/40 bg-accent-cyan/15 text-accent-cyan font-mono font-semibold text-[10px] tracking-wide shrink-0"
                        title={selectedTx.agent_id ? `Agent ID: ${selectedTx.agent_id}` : undefined}
                      >
                        <span className="w-1.5 h-1.5 rounded-full bg-accent-cyan shrink-0" />
                        <span>External Agent</span>
                      </span>
                    ) : (
                      <span
                        className="font-medium text-text-secondary"
                        title={selectedTx.agent_id ? `Agent ID: ${selectedTx.agent_id}` : undefined}
                      >
                        {formatHitlAgentRole(selectedTx.agent_role, selectedTx.agent_name, selectedTx.agent_id)}
                      </span>
                    )}

                    {/* Compound Conv ID Pill: Click left to copy UUID; internal Nexus threads also link to `/chat` */}
                    {selectedProvenance?.convId && (
                      <span className="inline-flex items-center rounded border border-border-subtle bg-bg-surface/70 font-mono overflow-hidden">
                        <button
                          type="button"
                          onClick={() => void handleCopyId("conv", selectedProvenance.convId!)}
                          title={`Click to copy Conversation ID: ${selectedProvenance.convId}`}
                          className={`px-1.5 py-0.5 transition-colors cursor-pointer ${
                            copiedIdKey === "conv"
                              ? "bg-emerald-500/15 text-emerald-300"
                              : "text-text-secondary hover:text-text-primary"
                          }`}
                        >
                          {copiedIdKey === "conv"
                            ? `✓ Copied (${formatShortId(selectedProvenance.convId)})`
                            : `Conv ID: ${formatShortId(selectedProvenance.convId)}`}
                        </button>
                        {!isSelectedExternalAgent && (
                          <Link
                            href={`/chat?conv=${encodeURIComponent(selectedProvenance.convId)}`}
                            title="Open originating conversation in Chat (/chat)"
                            className="px-1.5 py-0.5 border-l border-border-subtle text-text-muted hover:text-accent-cyan hover:bg-bg-surface transition-colors"
                          >
                            ↗
                          </Link>
                        )}
                      </span>
                    )}

                    {/* Co-contributor badge shown only when multiple conversations stacked edits onto this card */}
                    {(selectedTx.contributor_conversation_ids?.length ?? 0) > 1 && (
                      <span
                        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-accent-cyan/35 bg-accent-cyan/10 text-accent-cyan font-mono font-semibold text-[10px] shrink-0"
                        title={`Co-staged across ${selectedTx.contributor_conversation_ids!.length} conversations: ${selectedTx.contributor_conversation_ids!.join(", ")}`}
                      >
                        +{selectedTx.contributor_conversation_ids!.length - 1} conv
                      </span>
                    )}

                    {/* Compound Run ID Pill: Click left to copy Run ID, click right `↗` to inspect trace in `/audit` */}
                    {selectedTx.run_id && (
                      <span className="inline-flex items-center rounded border border-border-subtle bg-bg-surface/70 font-mono overflow-hidden">
                        <button
                          type="button"
                          onClick={() => void handleCopyId("run", selectedTx.run_id!)}
                          title={`Click to copy Run ID: ${selectedTx.run_id}`}
                          className={`px-1.5 py-0.5 transition-colors cursor-pointer ${
                            copiedIdKey === "run"
                              ? "bg-emerald-500/15 text-emerald-300"
                              : "text-accent-cyan hover:text-cyan-200"
                          }`}
                        >
                          {copiedIdKey === "run"
                            ? `✓ Copied (#${selectedTx.run_id})`
                            : `Run ID: #${selectedTx.run_id}`}
                        </button>
                        <Link
                          href={`/audit?run=${encodeURIComponent(selectedTx.run_id)}`}
                          title="Inspect execution run in Audit Log (/audit)"
                          className="px-1.5 py-0.5 border-l border-border-subtle text-text-muted hover:text-accent-cyan hover:bg-bg-surface transition-colors"
                        >
                          ↗
                        </Link>
                      </span>
                    )}

                    {selectedProvenance?.threadId && (
                      <button
                        type="button"
                        onClick={() => void handleCopyId("thread", selectedProvenance.threadId!)}
                        title={`Click to copy Thread ID: ${selectedProvenance.threadId}`}
                        className={`px-1.5 py-0.5 font-mono rounded border transition-colors cursor-pointer ${
                          copiedIdKey === "thread"
                            ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
                            : "bg-bg-surface/70 text-text-secondary border-border-subtle hover:text-text-primary hover:border-accent-cyan/40"
                        }`}
                      >
                        {copiedIdKey === "thread"
                          ? `✓ Copied (${formatShortId(selectedProvenance.threadId)})`
                          : `Thread ID: ${formatShortId(selectedProvenance.threadId)}`}
                      </button>
                    )}
                  </div>
                </div>

                {/* Primary Review Actions (Thumb-friendly on mobile, compact on desktop) */}
                <div className="flex gap-2 w-full sm:w-auto shrink-0">
                  <button
                    onClick={() => setIsRejecting((prev) => !prev)}
                    disabled={actionLoading}
                    aria-expanded={isRejecting}
                    title="Reject change (Shortcut: R)"
                    className="flex-1 sm:flex-initial justify-center px-3.5 py-2 sm:py-1.5 rounded-lg border border-accent-rose/35 text-accent-rose hover:bg-accent-rose/10 transition-colors font-medium text-xs md:text-sm disabled:opacity-50 flex items-center cursor-pointer"
                  >
                    Reject
                  </button>
                  <button
                    onClick={() => void handleApprove(false)}
                    disabled={actionLoading || conflict !== null}
                    title="Approve change (Shortcut: A)"
                    className="flex-1 sm:flex-initial justify-center px-4 py-2 sm:py-1.5 rounded-lg bg-accent-amber/12 border border-accent-amber/50 text-accent-amber hover:bg-accent-amber/22 transition-colors font-semibold text-xs md:text-sm flex items-center gap-1.5 disabled:opacity-50 shadow-[0_0_14px_rgba(251,191,36,0.1)] hover:shadow-[0_0_18px_rgba(251,191,36,0.2)] cursor-pointer"
                  >
                    {actionLoading ? "Processing..." : "Approve Change"}
                  </button>
                </div>
              </div>

              {/* Optional Inline Rejection Reason Bar */}
              {isRejecting && (
                <div className="mt-2.5 p-2.5 rounded-xl border border-accent-rose/30 bg-accent-rose/5 flex flex-col sm:flex-row gap-2 sm:items-center">
                  <input
                    ref={rejectInputRef}
                    type="text"
                    value={rejectReason}
                    onChange={(e) => setRejectReason(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !actionLoading) {
                        e.preventDefault();
                        void handleReject();
                      } else if (e.key === "Escape") {
                        e.preventDefault();
                        setIsRejecting(false);
                        setRejectReason("");
                      }
                    }}
                    disabled={actionLoading}
                    placeholder="Optional reason for the agent (leave blank or press Enter to reject)..."
                    className="flex-1 px-3 py-1.5 rounded-lg bg-bg-primary/80 border border-border-subtle text-base md:text-xs text-text-primary placeholder:text-text-muted focus:outline-none focus:border-accent-rose/50"
                  />
                  <div className="flex gap-2 shrink-0">
                    <button
                      type="button"
                      onClick={() => void handleReject()}
                      disabled={actionLoading}
                      className="flex-1 sm:flex-initial px-3 py-1.5 rounded-lg bg-accent-rose/20 border border-accent-rose/40 text-accent-rose hover:bg-accent-rose/30 text-xs font-semibold transition-colors disabled:opacity-50 cursor-pointer"
                    >
                      {actionLoading ? "Rejecting..." : "Confirm Reject"}
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setIsRejecting(false);
                        setRejectReason("");
                      }}
                      disabled={actionLoading}
                      className="px-2.5 py-1.5 rounded-lg text-xs text-text-muted hover:text-text-secondary transition-colors disabled:opacity-50 cursor-pointer"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}

              {/* Compact Single-Row Inline Agent Reasoning Banner (clamps to 1 line ~30px tall; expands full multi-line text on click or `E`) */}
              {reasoningSummaryText && (
                <div
                  role="button"
                  tabIndex={0}
                  aria-expanded={isReasoningExpanded}
                  onClick={() => setIsReasoningExpanded((prev) => !prev)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setIsReasoningExpanded((prev) => !prev);
                    }
                  }}
                  title={
                    isReasoningExpanded
                      ? "Click to collapse Agent Reasoning (Shortcut: E)"
                      : "Click to expand full Agent Reasoning (Shortcut: E)"
                  }
                  className="mt-2 px-3 py-1.5 rounded-lg border border-border-subtle border-l-2 border-l-accent-cyan bg-bg-secondary/65 hover:bg-bg-surface/60 transition-colors cursor-pointer flex items-start justify-between gap-2.5 select-none"
                >
                  <div className="flex items-start gap-2 min-w-0 flex-1">
                    <span className="inline-flex items-center gap-1 text-[10px] font-mono font-semibold uppercase tracking-wider text-accent-cyan shrink-0 pt-0.5">
                      <span>🧠</span>
                      <span>Why</span>
                    </span>
                    <div className="min-w-0 flex-1 select-text">
                      {isReasoningExpanded ? (
                        reasoningExpandedDisplay
                      ) : (
                        <p className="text-xs text-text-secondary line-clamp-1 leading-snug">
                          {reasoningSummaryText}
                        </p>
                      )}
                    </div>
                  </div>
                  <span className="text-[10px] font-mono text-text-muted hover:text-accent-cyan shrink-0 flex items-center gap-1 pt-0.5">
                    <span className="hidden sm:inline">{isReasoningExpanded ? "Less" : "More"}</span>
                    <svg
                      className={`w-3 h-3 transition-transform duration-200 ${
                        isReasoningExpanded ? "rotate-180 text-accent-cyan" : "rotate-0"
                      }`}
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth={2}
                    >
                      <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
                    </svg>
                  </span>
                </div>
              )}

              {/* Stale-Base Conflict Banner - shown after approve returns 409 */}
              {conflict && (
                <div className="mt-2.5 p-3 rounded-xl border border-accent-rose/40 bg-accent-rose/5">
                  <h3 className="text-xs font-semibold text-accent-rose mb-1">
                    ⚠️ This note changed after the agent staged its edit
                  </h3>
                  <p className="text-xs text-text-secondary mb-2.5">
                    {conflict.message} Approving as-is would erase whatever changed on disk. Rebase merges the
                    agent&apos;s edit onto the current note; Force overwrites it (the overwritten version stays
                    recoverable via Undo).
                  </p>
                  <div className="flex flex-wrap sm:flex-nowrap gap-2">
                    <button
                      onClick={handleRebase}
                      disabled={actionLoading}
                      className="flex-1 sm:flex-initial justify-center px-3 py-1.5 rounded-lg bg-accent-cyan/10 border border-accent-cyan/40 text-accent-cyan hover:bg-accent-cyan/20 text-xs font-medium disabled:opacity-50 cursor-pointer"
                    >
                      Rebase onto current
                    </button>
                    <button
                      onClick={() => void handleApprove(true)}
                      disabled={actionLoading}
                      className="flex-1 sm:flex-initial justify-center px-3 py-1.5 rounded-lg border border-accent-rose/40 text-accent-rose hover:bg-accent-rose/10 text-xs font-medium disabled:opacity-50 cursor-pointer"
                    >
                      Force approve
                    </button>
                    <button
                      onClick={() => {
                        setConflict(null);
                        setView("rendered_diff");
                      }}
                      className="w-full sm:w-auto justify-center px-3 py-1.5 rounded-lg text-text-muted hover:text-text-secondary text-xs cursor-pointer"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}
            </div>

            {/* ── Unified Sticky Sub-Toolbar (View Tabs + Diff Stats + Hunk Jumper + View Controls) ── */}
            <div className="px-4 md:px-5 py-1.5 border-b border-border-subtle bg-bg-secondary/60 flex items-center justify-between gap-2 flex-wrap shrink-0">
              {/* Left Cluster: View Switcher Tabs + Compact Diff Scorecard */}
              <div className="flex items-center gap-1.5 flex-wrap">
                <button
                  onClick={() => setView("rendered_diff")}
                  className={tabClass(view === "rendered_diff")}
                  title="Single-window rendered Markdown diff (Shortcut: V)"
                >
                  ✨ Rendered Diff
                </button>
                <button
                  onClick={() => setView("raw_diff")}
                  className={tabClass(view === "raw_diff")}
                  title="Single-window unified raw Markdown source diff (Shortcut: V)"
                >
                  📝 Raw Unified
                </button>
                <button
                  onClick={() => setView("preview")}
                  className={tabClass(view === "preview")}
                  title="Full post-commit rendered note preview (Shortcut: V)"
                >
                  👁️ Preview
                </button>
                {conflict && (
                  <button onClick={() => setView("conflict")} className={tabClass(view === "conflict")}>
                    ⚠️ Conflict (3-way)
                  </button>
                )}

                {/* Live Diff Stats Badges */}
                {selectedDocDiff && (
                  <div className="flex items-center gap-1.5 ml-1 pl-2.5 border-l border-border-subtle text-[11px] font-mono">
                    {isSelectedPureCreation ? (
                      <span className="px-1.5 py-0.5 rounded bg-accent-emerald/15 border border-accent-emerald/35 text-accent-emerald font-semibold">
                        ✨ New (+{selectedDocDiff.stats.addedLines})
                      </span>
                    ) : (
                      <>
                        <span
                          className="px-1.5 py-0.5 rounded bg-accent-emerald/15 border border-accent-emerald/35 text-accent-emerald font-semibold"
                          title={`Proposed additions: +${selectedDocDiff.stats.addedLines} lines`}
                        >
                          +{selectedDocDiff.stats.addedLines}
                        </span>
                        <span
                          className="px-1.5 py-0.5 rounded bg-accent-rose/15 border border-accent-rose/35 text-accent-rose font-semibold"
                          title={`Removed baseline: −${selectedDocDiff.stats.removedLines} lines`}
                        >
                          −{selectedDocDiff.stats.removedLines}
                        </span>
                        <span className="text-text-muted hidden sm:inline">
                          {selectedDocDiff.stats.changeHunks}{" "}
                          {selectedDocDiff.stats.changeHunks === 1 ? "hunk" : "hunks"}
                        </span>
                      </>
                    )}

                    {selectedDocDiff.frontmatterChanged ? (
                      <span
                        className="px-1.5 py-0.5 rounded bg-accent-amber/15 border border-accent-amber/35 text-accent-amber font-semibold"
                        title="YAML frontmatter modified in this ticket"
                      >
                        🏷️ FM edited
                      </span>
                    ) : (
                      selectedDocDiff.hasAnyFrontmatter &&
                      view === "rendered_diff" && (
                        <button
                          type="button"
                          onClick={() => setShowUnchangedFrontmatter((prev) => !prev)}
                          className={`px-1.5 py-0.5 rounded border transition-colors cursor-pointer ${
                            showUnchangedFrontmatter
                              ? "bg-accent-cyan/15 border-accent-cyan/35 text-accent-cyan"
                              : "bg-bg-surface/50 border-border-subtle text-text-muted hover:text-text-secondary"
                          }`}
                          title={
                            showUnchangedFrontmatter
                              ? "Hide unchanged YAML frontmatter to reclaim vertical space"
                              : "YAML frontmatter unchanged (hidden to save space — click to inspect)"
                          }
                        >
                          🏷️ {showUnchangedFrontmatter ? "Hide FM" : "FM"}
                        </button>
                      )
                    )}
                  </div>
                )}
              </div>

              {/* Right Cluster: Hunk Jumper (`↑ 1/N ↓`), Inline/Stack Toggle, Full Context Toggle & Shortcut Legend */}
              <div className="flex items-center gap-1.5 flex-wrap">
                {view === "rendered_diff" && hunkNav.total > 0 && (
                  <div className="inline-flex items-center rounded-md border border-border-subtle bg-bg-surface/65 text-[11px] font-mono overflow-hidden">
                    <button
                      type="button"
                      onClick={() => diffViewerRef.current?.jumpToHunk(-1)}
                      className="px-2 py-0.5 text-text-secondary hover:text-accent-amber hover:bg-bg-surface transition-colors cursor-pointer"
                      title="Jump to previous change hunk (Shortcut: P)"
                      aria-label="Previous change hunk"
                    >
                      ↑
                    </button>
                    <span
                      onClick={() => diffViewerRef.current?.jumpToHunkIndex(Math.max(0, hunkNav.active - 1))}
                      className="px-1.5 py-0.5 border-x border-border-subtle text-text-muted hover:text-text-primary cursor-pointer select-none"
                      title="Current hunk / Total hunks (Click to center active hunk)"
                    >
                      {hunkNav.active}/{hunkNav.total}
                    </span>
                    <button
                      type="button"
                      onClick={() => diffViewerRef.current?.jumpToHunk(1)}
                      className="px-2 py-0.5 text-text-secondary hover:text-accent-amber hover:bg-bg-surface transition-colors cursor-pointer"
                      title="Jump to next change hunk (Shortcut: N)"
                      aria-label="Next change hunk"
                    >
                      ↓
                    </button>
                  </div>
                )}

                {view === "rendered_diff" && selectedDocDiff && selectedDocDiff.stats.modifiedBlocks > 0 && (
                  <button
                    type="button"
                    onClick={() => setSplitBeforeAfter((prev) => !prev)}
                    className={`px-2 py-0.5 rounded-md text-[11px] font-medium border transition-colors cursor-pointer flex items-center gap-1 ${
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
                    <span>{splitBeforeAfter ? "Merged" : "Stack −/+"}</span>
                  </button>
                )}

                {view === "rendered_diff" && hasFoldableContext && (
                  <button
                    type="button"
                    onClick={() => setExpandAllContext((prev) => !prev)}
                    className={`px-2 py-0.5 rounded-md text-[11px] font-medium border transition-colors cursor-pointer flex items-center gap-1 ${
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
                    <span>{expandAllContext ? "Fold context" : "Full context"}</span>
                  </button>
                )}

                {/* Compact Keyboard Shortcuts Reference Chip */}
                <span
                  className="hidden lg:inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-border-subtle bg-bg-surface/40 text-[10px] font-mono text-text-muted select-none cursor-help"
                  title="Keyboard Triage Shortcuts — J/K (or ↓/↑): Next/Prev ticket · N/P: Next/Prev hunk · A: Approve · R: Reject · V: Switch view · E: Toggle reasoning · [: Toggle queue"
                >
                  <span>⌨</span>
                  <span className="hidden xl:inline">J/K · N/P · A/R</span>
                </span>
              </div>
            </div>

            {/* 1. Rendered Markdown Diff Viewer (Default — Single-Window Rich Markdown + Colorful +/- Blocks) */}
            {view === "rendered_diff" && (
              <RenderedMarkdownDiff
                ref={diffViewerRef}
                key={`rendered-diff-${selectedTx.id}`}
                originalContent={selectedTx.original_content || ""}
                proposedContent={selectedTx.proposed_content || ""}
                precomputedDiff={selectedDocDiff ?? undefined}
                hideToolbar={true}
                hideUnchangedFrontmatter={!showUnchangedFrontmatter}
                splitBeforeAfter={splitBeforeAfter}
                onToggleSplitBeforeAfter={() => setSplitBeforeAfter((prev) => !prev)}
                expandAllContext={expandAllContext}
                onToggleExpandAllContext={() => setExpandAllContext((prev) => !prev)}
                defaultContextBlocks={1}
                onHunkStateChange={handleHunkStateChange}
                actionType={selectedTx.action_type}
                destinationFile={selectedTx.destination_file}
                removedLabel="Baseline (Removed)"
                addedLabel="Proposed (Added)"
                onSwitchToRawDiff={() => setView("raw_diff")}
              />
            )}

            {/* 2. Raw Unified Diff Viewer (Single-Window Inline Monaco Diff — Never Side-by-Side) */}
            {view === "raw_diff" && (
              <div className="flex-1 h-[62vh] min-h-[460px] md:h-full md:min-h-0 relative">
                <DiffEditor
                  // key: Forces Monaco to remount cleanly when switching transactions so internal diff models dispose safely
                  key={`raw-diff-${selectedTx.id}`}
                  height={isMobile ? "62vh" : "100%"}
                  language="markdown"
                  original={selectedTx.original_content || ""}
                  modified={selectedTx.proposed_content}
                  theme={NEXUS_MONACO_THEME}
                  beforeMount={registerNexusMonacoTheme}
                  options={diffOptions}
                />
              </div>
            )}

            {/* 3. Pre-Commit Preview - full rendered note after the change */}
            {view === "preview" && (
              <div className="flex-1 min-h-0 overflow-y-auto px-3 py-3 md:px-5 md:py-4 bg-bg-primary/40">
                <div className="max-w-5xl mx-auto">
                  {selectedTx.action_type === "delete" ? (
                    <div className="p-6 rounded-xl border border-accent-rose/30 bg-accent-rose/10 text-accent-rose text-center">
                      <p className="text-base font-semibold">⚠️ Scheduled for Deletion</p>
                      <p className="text-sm mt-1 opacity-80">
                        Approving this transaction will delete{" "}
                        <code className="font-mono">{selectedTx.target_file}</code> from disk. A pre-commit snapshot
                        will be preserved in revisions for rollback.
                      </p>
                    </div>
                  ) : (
                    <>
                      {selectedTx.destination_file && (
                        <div className="mb-3 px-3 py-2 rounded-lg border border-accent-violet/35 bg-accent-violet/10 text-accent-violet text-xs font-mono">
                          📦 Relocating to: {selectedTx.destination_file}
                        </div>
                      )}
                      <article className="w-full rounded-xl border border-border-subtle/80 bg-bg-card/85 backdrop-blur-md p-4 md:p-7 shadow-xl">
                        {previewParsed.frontmatterRaw && (
                          <div className="mb-4">
                            <NoteFrontmatter rawYaml={previewParsed.frontmatterRaw} />
                          </div>
                        )}
                        <MarkdownMessage content={previewParsed.markdownBody || "_Note body is empty._"} />
                      </article>
                    </>
                  )}
                </div>
              </div>
            )}

            {/* 4. 3-Way Conflict Viewer - single-window unified view (supports both Rendered and Raw modes) */}
            {view === "conflict" && conflict && (
              <div className="flex-1 min-h-[360px] md:min-h-0 flex flex-col overflow-hidden">
                <div className="px-4 md:px-5 py-1.5 flex items-center justify-between flex-wrap gap-2 border-b border-border-subtle bg-bg-secondary/35 text-xs shrink-0">
                  <div className="flex items-center flex-wrap gap-1">
                    <button
                      onClick={() => setConflictPane("your_edits")}
                      className={tabClass(conflictPane === "your_edits")}
                    >
                      What changed on disk
                    </button>
                    <button
                      onClick={() => setConflictPane("would_write")}
                      className={tabClass(conflictPane === "would_write")}
                    >
                      What Force would write
                    </button>
                    <span className="ml-0 sm:ml-2 text-[11px] text-text-muted">
                      {conflictPane === "your_edits"
                        ? "Red: agent baseline · Green: current disk"
                        : "Red: current disk (lost on Force) · Green: agent proposal"}
                    </span>
                  </div>

                  {/* Toggle between Rendered Diff and Raw Unified Diff inside 3-way conflict inspection */}
                  <div className="flex items-center rounded-lg bg-bg-surface/70 border border-border-subtle p-0.5 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setConflictDiffMode("rendered")}
                      className={`px-2 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                        conflictDiffMode === "rendered"
                          ? "bg-accent-cyan/15 text-accent-cyan"
                          : "text-text-muted hover:text-text-primary"
                      }`}
                    >
                      ✨ Rendered
                    </button>
                    <button
                      type="button"
                      onClick={() => setConflictDiffMode("raw")}
                      className={`px-2 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                        conflictDiffMode === "raw"
                          ? "bg-accent-cyan/15 text-accent-cyan"
                          : "text-text-muted hover:text-text-primary"
                      }`}
                    >
                      📝 Raw
                    </button>
                  </div>
                </div>

                {conflictDiffMode === "rendered" ? (
                  <RenderedMarkdownDiff
                    key={`conflict-rendered-${selectedTx.id}-${conflictPane}`}
                    originalContent={
                      conflictPane === "your_edits"
                        ? selectedTx.original_content || ""
                        : conflict.current_content ?? ""
                    }
                    proposedContent={
                      conflictPane === "your_edits"
                        ? conflict.current_content ?? ""
                        : selectedTx.proposed_content || ""
                    }
                    removedLabel={
                      conflictPane === "your_edits" ? "Agent Baseline" : "Current Disk (Overwritten)"
                    }
                    addedLabel={
                      conflictPane === "your_edits" ? "Current Disk" : "Agent Proposal"
                    }
                    onSwitchToRawDiff={() => setConflictDiffMode("raw")}
                  />
                ) : (
                  <div className="flex-1 h-[60vh] min-h-[420px] md:h-full md:min-h-0 relative">
                    <DiffEditor
                      // key: Forces Monaco to remount cleanly when switching conflict panes or transactions
                      key={`conflict-raw-${selectedTx.id}-${conflictPane}`}
                      height={isMobile ? "60vh" : "100%"}
                      language="markdown"
                      original={
                        conflictPane === "your_edits"
                          ? selectedTx.original_content || ""
                          : conflict.current_content ?? ""
                      }
                      modified={
                        conflictPane === "your_edits"
                          ? conflict.current_content ?? ""
                          : selectedTx.proposed_content
                      }
                      theme={NEXUS_MONACO_THEME}
                      beforeMount={registerNexusMonacoTheme}
                      options={diffOptions}
                    />
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
