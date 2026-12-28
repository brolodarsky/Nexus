"use client";

/**
 * page.tsx (`/audit`) — Conversation-Centric, Multi-Run Storyline Audit Log Cockpit.
 *
 * Layout:
 *   - Left sidebar: lazy-loaded infinite-scroll Conversations list (all threads in `chats.db`).
 *   - Main display: ALL runs of the selected conversation in chronological order (`Run 1 of N` -> `Run N of N`),
 *     with sticky `Prev/Next Run` (`[` / `]`) and `Prev/Next Action` (`k` / `j`) jumpers plus inline `?` help tooltips.
 *
 * Supports `?conv=<id>`, `?run=<run_id>`, and `?tab=timeline|browser|io|raw` deep links.
 */

import { useEffect, useState, useMemo, useRef, useCallback } from "react";
import Link from "next/link";
import MarkdownMessage from "@/components/MarkdownMessage";
import { useResizableColumn } from "@/components/ColumnResizeHandle";
import {
  AgentGraphView,
  TraceStepList,
  AGENT_THEME,
  formatHeaderArgValue,
  formatCharsAndTokens,
} from "@/components/AgentTraceVisualizer";
import BrowserAuditReplay from "@/components/BrowserAuditReplay";
import AuditStoryTimeline from "@/components/audit/AuditStoryTimeline";
import AuditRunSidebar from "@/components/audit/AuditRunSidebar";
import InfoHelpTip from "@/components/audit/InfoHelpTip";
import ExpandablePromptText from "@/components/audit/ExpandablePromptText";
import { extractBrowserAuditTimeline } from "@/lib/browserAudit";
import {
  buildAuditStoryline,
  collectNavigableStoryActions,
  getOutcomeStatusBadgeClass,
} from "@/lib/auditStoryline";
import { copyTextToClipboard } from "@/components/chat";
import { formatShortCallId } from "@/lib/traceToolPairing";
import {
  getAgentRun,
  getAuditConversations,
  getAuditConversationRuns,
} from "@/lib/api";
import type { AuditConversationSummary, RunSnapshot } from "@/lib/api";

type AuditTab = "timeline" | "browser" | "io" | "raw";
type RawSubView = "steps" | "topology" | "subagents" | "json";

const CONVO_PAGE_SIZE = 40;

function formatCost(cost: number | null | undefined): string {
  if (typeof cost !== "number" || !Number.isFinite(cost) || cost <= 0) return "$0.000";
  return cost < 0.01 ? `$${cost.toFixed(4)}` : `$${cost.toFixed(3)}`;
}

function extractRunTokens(snap: RunSnapshot) {
  const u = (snap.metadata?.token_usage ?? {}) as Record<string, number>;
  const input = u.input_tokens ?? 0;
  const output = u.output_tokens ?? 0;
  const cached = u.cached_tokens ?? 0;
  const cacheHitPct = input > 0 ? Math.round((cached / input) * 100) : 0;
  const costUsd =
    typeof snap.cost_usd === "number"
      ? snap.cost_usd
      : typeof (snap.metadata as Record<string, unknown> | undefined)?.cost_usd === "number"
        ? ((snap.metadata as Record<string, unknown>).cost_usd as number)
        : typeof u.cost_usd === "number"
          ? u.cost_usd
          : 0;
  const savingsUsd = typeof u.cache_savings_usd === "number" ? u.cache_savings_usd : 0;
  return { input, output, cached, cacheHitPct, costUsd, savingsUsd };
}

export default function AuditPage() {
  // ── Paginated Sidebar Conversations State ──
  const [conversations, setConversations] = useState<AuditConversationSummary[]>([]);
  const [totalConversations, setTotalConversations] = useState<number>(0);
  const [emptyHiddenCount, setEmptyHiddenCount] = useState<number>(0);
  const [hasMoreConversations, setHasMoreConversations] = useState<boolean>(false);
  const [nextOffset, setNextOffset] = useState<number>(0);
  const [loadingList, setLoadingList] = useState<boolean>(true);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [listError, setListError] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState<string>("");
  const [debouncedQuery, setDebouncedQuery] = useState<string>("");
  const [hideEmpty, setHideEmpty] = useState<boolean>(true);

  // ── Selected Conversation & All Chronological Runs State ──
  const [selectedThreadKey, setSelectedThreadKey] = useState<string | null>(null);
  const [threadRuns, setThreadRuns] = useState<RunSnapshot[]>([]);
  const [loadingRuns, setLoadingRuns] = useState<boolean>(false);
  const [runsError, setRunsError] = useState<string | null>(null);

  // ── Tabs, Subviews & Multi-Run Collapse/Focus State ──
  const [activeTab, setActiveTab] = useState<AuditTab>("timeline");
  const [rawSubView, setRawSubView] = useState<RawSubView>("steps");
  const [expandAllRawSteps, setExpandAllRawSteps] = useState<boolean>(false);
  const [rawExpandVersion, setRawExpandVersion] = useState<number>(0);

  const [collapsedRuns, setCollapsedRuns] = useState<Record<string, boolean>>({});
  const [activeRunIndex, setActiveRunIndex] = useState<number>(0);
  const [highlightedRunId, setHighlightedRunId] = useState<string | null>(null);

  const [activeActionKey, setActiveActionKey] = useState<string | null>(null);
  const [forcedOpenPhases, setForcedOpenPhases] = useState<Record<string, boolean>>({});
  const [selectedLegByChain, setSelectedLegByChain] = useState<Record<string, string | null>>({});

  // Optional run filter for Browser Replay DVR when a conversation has multiple browser runs
  const [replayRunFilter, setReplayRunFilter] = useState<string>("all");

  // Transient deep-link target resolved from `?run=<id>`
  const pendingTargetRunIdRef = useRef<string | null>(null);
  const hasInitializedUrlRef = useRef<boolean>(false);
  const listRequestIdRef = useRef<number>(0);
  const runsRequestIdRef = useRef<number>(0);

  // DOM refs for smooth scroll jumps across runs and actions
  const contentScrollRef = useRef<HTMLDivElement | null>(null);
  const runCardRefs = useRef<Map<string, HTMLElement>>(new Map());
  const actionRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const flashTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const auditResize = useResizableColumn({
    storageKey: "nexus_audit_sidebar_width",
    defaultWidth: 320,
    minWidth: 240,
    maxWidth: 560,
    minRemainingViewport: 360,
  });

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      if (flashTimerRef.current) clearTimeout(flashTimerRef.current);
    };
  }, []);

  const handleCopy = useCallback(async (tag: string, value: string) => {
    const ok = await copyTextToClipboard(value);
    if (!ok) return;
    setCopiedKey(tag);
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => {
      setCopiedKey(null);
      copyTimerRef.current = null;
    }, 1500);
  }, []);

  const scrollToTop = useCallback(() => {
    contentScrollRef.current?.scrollTo({ top: 0, behavior: "smooth" });
    if (typeof window !== "undefined" && window.scrollY > 0) {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }, []);

  // Debounce server-side search queries by 250ms so typing stays silky smooth
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(searchQuery.trim());
    }, 250);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  // One-time mount parser for `?conv=`, `?run=`, and `?tab=` URL parameters (keeps static pre-rendering green)
  useEffect(() => {
    if (hasInitializedUrlRef.current) return;
    hasInitializedUrlRef.current = true;

    let urlConv: string | null = null;
    let urlRun: string | null = null;
    let urlTab: AuditTab | null = null;
    try {
      const params = new URLSearchParams(window.location.search);
      urlConv = params.get("conv")?.trim() || null;
      urlRun = params.get("run")?.trim().replace(/^#/, "") || null;
      const rawTab = params.get("tab")?.trim().toLowerCase();
      if (rawTab === "timeline" || rawTab === "browser" || rawTab === "io" || rawTab === "raw") {
        urlTab = rawTab;
      }
    } catch {
      // Ignore URL parsing errors
    }

    if (urlTab) {
      queueMicrotask(() => setActiveTab(urlTab!));
    }
    if (urlRun) {
      pendingTargetRunIdRef.current = urlRun;
      void getAgentRun(urlRun)
        .then((snap) => {
          const targetKey =
            snap.thread_key ||
            snap.conversation_id ||
            (snap.thread_id && snap.thread_id !== "unspecified" ? snap.thread_id : `run:${snap.run_id}`);
          pendingTargetRunIdRef.current = snap.run_id;
          setSelectedThreadKey(targetKey);
        })
        .catch(() => {
          if (urlConv) setSelectedThreadKey(urlConv);
        });
    } else if (urlConv) {
      queueMicrotask(() => setSelectedThreadKey(urlConv));
    }
  }, []);

  // Fetch page 1 of conversations whenever debounced search or `hideEmpty` changes
  useEffect(() => {
    const reqId = ++listRequestIdRef.current;
    async function loadFirstPage() {
      try {
        setLoadingList(true);
        setListError(null);
        const page = await getAuditConversations({
          limit: CONVO_PAGE_SIZE,
          offset: 0,
          query: debouncedQuery || undefined,
          hideEmpty,
        });
        if (reqId !== listRequestIdRef.current) return;
        setConversations(page.items);
        setTotalConversations(page.total_count);
        setEmptyHiddenCount(page.empty_hidden_count);
        setHasMoreConversations(page.has_more);
        setNextOffset(page.next_offset);

        // Auto-select the newest conversation only if no deep-link or selection is active yet
        setSelectedThreadKey((prev) => {
          if (prev) return prev;
          if (pendingTargetRunIdRef.current) return prev;
          return page.items[0]?.thread_key ?? null;
        });
      } catch (err) {
        if (reqId !== listRequestIdRef.current) return;
        setListError(err instanceof Error ? err.message : "Failed to load conversations");
      } finally {
        if (reqId === listRequestIdRef.current) setLoadingList(false);
      }
    }
    void loadFirstPage();
  }, [debouncedQuery, hideEmpty]);

  // Infinite-scroll lazy loader fetching the next page and deduplicating by `thread_key`
  const handleLoadMoreConversations = useCallback(async () => {
    if (loadingList || loadingMore || !hasMoreConversations) return;
    const reqId = listRequestIdRef.current;
    try {
      setLoadingMore(true);
      const page = await getAuditConversations({
        limit: CONVO_PAGE_SIZE,
        offset: nextOffset,
        query: debouncedQuery || undefined,
        hideEmpty,
      });
      if (reqId !== listRequestIdRef.current) return;
      setConversations((prev) => {
        const seen = new Set(prev.map((c) => c.thread_key));
        const additions = page.items.filter((c) => !seen.has(c.thread_key));
        return [...prev, ...additions];
      });
      setTotalConversations(page.total_count);
      setEmptyHiddenCount(page.empty_hidden_count);
      setHasMoreConversations(page.has_more);
      setNextOffset(page.next_offset);
    } catch (err) {
      console.error("Failed to lazy-load more conversations:", err);
    } finally {
      setLoadingMore(false);
    }
  }, [loadingList, loadingMore, hasMoreConversations, nextOffset, debouncedQuery, hideEmpty]);

  // Load ALL chronological runs for the selected conversation in one batched request
  useEffect(() => {
    if (!selectedThreadKey) {
      queueMicrotask(() => {
        setThreadRuns([]);
        setActiveRunIndex(0);
        setActiveActionKey(null);
      });
      return;
    }
    const reqId = ++runsRequestIdRef.current;
    async function loadThreadRuns(key: string) {
      try {
        setLoadingRuns(true);
        setRunsError(null);
        const runs = await getAuditConversationRuns(key);
        if (reqId !== runsRequestIdRef.current) return;
        setThreadRuns(runs);
        setForcedOpenPhases({});
        setSelectedLegByChain({});
        setActiveActionKey(null);
        setReplayRunFilter("all");

        // Resolve initial collapse state: expand all runs when <= 6; for long threads keep last 3 + target expanded
        const targetRunId = pendingTargetRunIdRef.current;
        const targetIdx = targetRunId ? runs.findIndex((r) => r.run_id === targetRunId) : -1;
        const initialCollapsed: Record<string, boolean> = {};
        if (runs.length > 6) {
          runs.forEach((r, idx) => {
            const keepOpen = idx >= runs.length - 3 || idx === targetIdx;
            if (!keepOpen) initialCollapsed[r.run_id] = true;
          });
        }
        setCollapsedRuns(initialCollapsed);
        setActiveRunIndex(targetIdx >= 0 ? targetIdx : 0);

        if (targetIdx >= 0 && targetRunId) {
          pendingTargetRunIdRef.current = null;
          setHighlightedRunId(targetRunId);
          requestAnimationFrame(() => {
            runCardRefs.current.get(targetRunId)?.scrollIntoView({ behavior: "smooth", block: "start" });
          });
          if (flashTimerRef.current) clearTimeout(flashTimerRef.current);
          flashTimerRef.current = setTimeout(() => setHighlightedRunId(null), 1800);
        } else {
          contentScrollRef.current?.scrollTo({ top: 0 });
        }
      } catch (err) {
        if (reqId !== runsRequestIdRef.current) return;
        setRunsError(err instanceof Error ? err.message : "Failed to load conversation runs");
      } finally {
        if (reqId === runsRequestIdRef.current) setLoadingRuns(false);
      }
    }
    void loadThreadRuns(selectedThreadKey);
  }, [selectedThreadKey]);

  // ── Precomputed Per-Run Storylines & Browser Timelines ──
  const runBundles = useMemo(
    () =>
      threadRuns.map((snapshot, idx) => ({
        snapshot,
        runIndex: idx,
        runNumber: idx + 1,
        tokens: extractRunTokens(snapshot),
        storyline: buildAuditStoryline(snapshot.trace_events || [], {
          runStatus: snapshot.status,
          latencySeconds: snapshot.latency_seconds,
          runIdPrefix: `${snapshot.run_id}:`,
        }),
        browserTimeline: extractBrowserAuditTimeline(snapshot.trace_events || []),
      })),
    [threadRuns]
  );

  // Conversation-level aggregates for the top header
  const convoSummary = useMemo(() => {
    const selectedSidebarItem = conversations.find((c) => c.thread_key === selectedThreadKey);
    const firstRun = threadRuns[0];
    const title =
      selectedSidebarItem?.title ||
      firstRun?.conversation_title?.trim() ||
      firstRun?.input_query?.trim().slice(0, 80) ||
      (selectedThreadKey ? `Thread ${selectedThreadKey.slice(0, 8)}` : "Audit Log");

    let totalCost = 0;
    let totalSavings = 0;
    let totalIn = 0;
    let totalCached = 0;
    let totalOut = 0;
    let totalLatency = 0;
    let totalWireEvents = 0;
    let totalActions = 0;
    let totalBrowserSteps = 0;
    let hasError = false;
    let hasRecovered = false;
    let hasInterrupted = false;
    let hasRunning = false;

    for (const b of runBundles) {
      totalCost += b.tokens.costUsd;
      totalSavings += b.tokens.savingsUsd;
      totalIn += b.tokens.input;
      totalCached += b.tokens.cached;
      totalOut += b.tokens.output;
      totalLatency += b.snapshot.latency_seconds ?? 0;
      totalWireEvents += b.snapshot.trace_events?.length ?? 0;
      totalActions += b.storyline.digest.totalActions;
      totalBrowserSteps += b.browserTimeline.steps.length;
      if (b.storyline.digest.rootStatus === "error") hasError = true;
      if (b.storyline.digest.rootStatus === "recovered") hasRecovered = true;
      if (b.storyline.digest.rootStatus === "interrupted") hasInterrupted = true;
      if (b.storyline.digest.rootStatus === "running") hasRunning = true;
    }

    const cacheHitPct = totalIn > 0 ? Math.round((totalCached / totalIn) * 100) : 0;
    const statusKey = hasRunning
      ? "running"
      : hasError
        ? "error"
        : hasInterrupted
          ? "interrupted"
          : hasRecovered
            ? "recovered"
            : "done";
    const statusLabel = hasRunning
      ? "Running"
      : hasError
        ? "Has Error"
        : hasInterrupted
          ? "Interrupted"
          : hasRecovered
            ? "Recovered"
            : "Done";

    const liveConvId =
      threadRuns.find((r) => Boolean(r.conversation_id))?.conversation_id ??
      selectedSidebarItem?.conversation_id ??
      null;

    return {
      title,
      liveConvId,
      totalCost,
      totalSavings,
      totalIn,
      totalOut,
      cacheHitPct,
      totalLatency,
      totalWireEvents,
      totalActions,
      totalBrowserSteps,
      statusKey,
      statusLabel,
    };
  }, [conversations, selectedThreadKey, threadRuns, runBundles]);

  // Combined Browser Replay timeline across all runs (or scoped to one run via pill selector)
  const activeBrowserTimeline = useMemo(() => {
    if (replayRunFilter !== "all") {
      const target = runBundles.find((b) => b.snapshot.run_id === replayRunFilter);
      return target ? target.browserTimeline : extractBrowserAuditTimeline([]);
    }
    const mergedEvents = threadRuns.flatMap((r) => r.trace_events || []);
    return extractBrowserAuditTimeline(mergedEvents);
  }, [replayRunFilter, runBundles, threadRuns]);

  // Flat navigable action index powering `Prev Action` / `Next Action` across all runs
  const navigableActions = useMemo(
    () =>
      collectNavigableStoryActions(
        runBundles.map((b) => ({
          runId: b.snapshot.run_id,
          runIndex: b.runIndex,
          storyline: b.storyline,
        })),
        selectedLegByChain
      ),
    [runBundles, selectedLegByChain]
  );

  const activeActionIndex = useMemo(() => {
    if (!activeActionKey) return -1;
    return navigableActions.findIndex((a) => a.actionKey === activeActionKey);
  }, [navigableActions, activeActionKey]);

  const registerActionRef = useCallback((key: string, el: HTMLDivElement | null) => {
    if (el) actionRefs.current.set(key, el);
    else actionRefs.current.delete(key);
  }, []);

  const handleSelectLegForChain = useCallback((chainId: string, legAgentId: string | null) => {
    setSelectedLegByChain((prev) => ({ ...prev, [chainId]: legAgentId }));
  }, []);

  // ── Jump Handlers: Prev/Next Run & Prev/Next Action ──
  const jumpToRun = useCallback(
    (targetIdx: number) => {
      if (runBundles.length === 0) return;
      const clamped = Math.max(0, Math.min(runBundles.length - 1, targetIdx));
      const targetBundle = runBundles[clamped];
      const runId = targetBundle.snapshot.run_id;

      setActiveRunIndex(clamped);
      setCollapsedRuns((prev) => ({ ...prev, [runId]: false }));
      setHighlightedRunId(runId);

      if (activeTab === "browser" && replayRunFilter !== "all") {
        setReplayRunFilter(runId);
      }

      requestAnimationFrame(() => {
        runCardRefs.current.get(runId)?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      if (flashTimerRef.current) clearTimeout(flashTimerRef.current);
      flashTimerRef.current = setTimeout(() => setHighlightedRunId(null), 1600);
    },
    [runBundles, activeTab, replayRunFilter]
  );

  const jumpToAction = useCallback(
    (direction: -1 | 1) => {
      if (navigableActions.length === 0) return;
      let nextIdx: number;
      if (activeActionIndex < 0) {
        nextIdx = direction === 1 ? 0 : navigableActions.length - 1;
      } else {
        nextIdx = Math.max(0, Math.min(navigableActions.length - 1, activeActionIndex + direction));
      }
      const target = navigableActions[nextIdx];
      setActiveActionKey(target.actionKey);
      setActiveRunIndex(target.runIndex);
      setCollapsedRuns((prev) => ({ ...prev, [target.runId]: false }));
      setForcedOpenPhases((prev) => ({ ...prev, [target.phaseId]: true }));

      requestAnimationFrame(() => {
        actionRefs.current.get(target.actionKey)?.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    },
    [navigableActions, activeActionIndex]
  );

  // Input-guarded keyboard shortcuts: `[` / `]` jump runs; `k` / `j` jump actions on Timeline tab
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || target?.isContentEditable) return;

      if (e.key === "[") {
        e.preventDefault();
        jumpToRun(activeRunIndex - 1);
      } else if (e.key === "]") {
        e.preventDefault();
        jumpToRun(activeRunIndex + 1);
      } else if (activeTab === "timeline" && e.key === "j") {
        e.preventDefault();
        jumpToAction(1);
      } else if (activeTab === "timeline" && e.key === "k") {
        e.preventDefault();
        jumpToAction(-1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeRunIndex, activeTab, jumpToRun, jumpToAction]);

  const focusedRawBundle = runBundles[Math.min(activeRunIndex, Math.max(0, runBundles.length - 1))] ?? null;

  return (
    <div className="flex flex-col md:flex-row min-h-[calc(100dvh-4rem)] md:h-full md:max-h-screen">
      {/* ── Left Sidebar: Conversations Only (Lazy-Loaded Infinite Scroll) ── */}
      <AuditRunSidebar
        conversations={conversations}
        totalCount={totalConversations}
        emptyHiddenCount={emptyHiddenCount}
        hasMore={hasMoreConversations}
        loading={loadingList}
        loadingMore={loadingMore}
        error={listError}
        selectedThreadKey={selectedThreadKey}
        onSelectThread={(key) => {
          pendingTargetRunIdRef.current = null;
          setSelectedThreadKey(key);
        }}
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        hideEmpty={hideEmpty}
        onToggleHideEmpty={() => setHideEmpty((p) => !p)}
        onLoadMore={() => void handleLoadMoreConversations()}
        resize={auditResize}
      />

      {/* ── Main Display: All Runs of Selected Conversation ── */}
      <main className="flex-1 flex flex-col min-w-0 min-h-[55vh] md:max-h-screen bg-bg-primary">
        {loadingRuns && threadRuns.length === 0 ? (
          <div className="flex-1 flex items-center justify-center text-xs text-text-muted animate-pulse p-8">
            Loading conversation runs…
          </div>
        ) : runsError ? (
          <div className="p-8 text-xs text-rose-300">{runsError}</div>
        ) : threadRuns.length === 0 ? (
          <div className="flex-1 flex flex-col items-center justify-center text-center p-8 text-text-muted space-y-2">
            <p className="text-sm text-text-secondary">
              Select a conversation from the left menu to inspect all of its runs chronologically.
            </p>
          </div>
        ) : (
          <div className="flex-1 flex flex-col min-h-0 relative">
            {/* ── Sticky Conversation Header, Tabs & Run/Action Jumpers ── */}
            <header className="px-4 md:px-7 py-3 border-b border-border-subtle bg-bg-secondary/45 shrink-0 space-y-2.5">
              {/* Row 1: Title, Status, Totals & Open in Chat */}
              <div className="flex items-start justify-between gap-3 flex-wrap">
                <div className="min-w-0 space-y-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h2
                      className="text-base font-bold text-text-primary truncate max-w-2xl"
                      title={convoSummary.title}
                    >
                      {convoSummary.title}
                    </h2>
                    <span className="text-[0.65rem] font-mono px-2 py-0.5 rounded-full bg-bg-tertiary border border-border-subtle text-text-secondary">
                      {threadRuns.length} run{threadRuns.length === 1 ? "" : "s"}
                    </span>
                    <span
                      className={`text-[0.65rem] font-mono px-2 py-0.5 rounded-full border ${getOutcomeStatusBadgeClass(
                        convoSummary.statusKey as Parameters<typeof getOutcomeStatusBadgeClass>[0]
                      )}`}
                    >
                      {convoSummary.statusLabel}
                    </span>
                    <InfoHelpTip
                      title="Truthful Status Badges"
                      summary="Status labels distinguish real unrecovered failures from transient faults that the agent recovered from."
                      bullets={[
                        "Done: finished cleanly with zero tool errors.",
                        "Recovered: hit a tool error or timeout, then recovered and finished.",
                        "Handoff: browser relay leg passed its baton to the next leg.",
                        "Blocked / Timed Out: stopped by a circuit breaker, closed tab, or deadline.",
                        "Interrupted: server reloaded or stopped mid-turn.",
                      ]}
                    />
                  </div>

                  <div className="text-[0.68rem] text-text-muted font-mono flex items-center gap-2 flex-wrap">
                    {selectedThreadKey && (
                      <button
                        type="button"
                        onClick={() => void handleCopy("conv", convoSummary.liveConvId || selectedThreadKey)}
                        className="hover:text-accent-cyan cursor-pointer"
                        title={`Click to copy ID: ${convoSummary.liveConvId || selectedThreadKey}`}
                      >
                        {copiedKey === "conv"
                          ? "Copied ID"
                          : `Thread ${selectedThreadKey.slice(0, 12)}…`}
                      </button>
                    )}
                    <span>·</span>
                    <span>{convoSummary.totalActions} actions</span>
                    <span>·</span>
                    <span>{convoSummary.totalWireEvents} wire events</span>
                  </div>
                </div>

                {/* Aggregate cost / tokens / cache KPIs */}
                <div className="flex items-center gap-2 flex-wrap font-mono text-[0.68rem]">
                  <div className="px-2.5 py-1 rounded-lg bg-bg-primary/60 border border-border-subtle text-text-secondary">
                    {convoSummary.totalLatency > 0 ? `${Math.round(convoSummary.totalLatency)}s total` : "—"}
                  </div>
                  <div className="px-2.5 py-1 rounded-lg bg-bg-primary/60 border border-border-subtle text-text-primary flex items-center gap-1.5">
                    <span>{formatCost(convoSummary.totalCost)}</span>
                    {convoSummary.totalSavings > 0 && (
                      <span className="text-emerald-400/90">
                        (saved {formatCost(convoSummary.totalSavings)})
                      </span>
                    )}
                  </div>
                  {convoSummary.totalIn > 0 && (
                    <div className="px-2.5 py-1 rounded-lg bg-bg-primary/60 border border-border-subtle text-text-muted flex items-center gap-1.5">
                      <span>
                        {convoSummary.totalIn.toLocaleString()} in ({convoSummary.cacheHitPct}% cached) · {convoSummary.totalOut.toLocaleString()} out
                      </span>
                      <InfoHelpTip
                        title="Tokens & Prompt Cache Savings"
                        summary="Total billed tokens across every run and subagent in this conversation. Cached input tokens come from provider KV prompt caching at a steep discount."
                      />
                    </div>
                  )}
                  {convoSummary.liveConvId && (
                    <Link
                      href={`/chat?conv=${encodeURIComponent(convoSummary.liveConvId)}`}
                      className="px-2.5 py-1 rounded-lg border border-border-subtle bg-bg-tertiary/70 text-text-secondary hover:text-accent-cyan hover:border-accent-cyan/40 transition-colors"
                    >
                      Open in Chat ↗
                    </Link>
                  )}
                </div>
              </div>

              {/* Row 2: 4 Tabs (left) + Run & Action Jump Controls (right) */}
              <div className="flex items-center justify-between gap-3 pt-2 border-t border-border-subtle/50 flex-wrap">
                <div className="flex items-center gap-1 text-xs overflow-x-auto">
                  {(
                    [
                      { id: "timeline", label: "Timeline" },
                      { id: "browser", label: `Browser Replay (${convoSummary.totalBrowserSteps})` },
                      { id: "io", label: "Prompts & Outputs" },
                      { id: "raw", label: `Wire Trace & Topology (${convoSummary.totalWireEvents})` },
                    ] as const
                  ).map((t) => (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => setActiveTab(t.id)}
                      className={`px-3 py-1.5 rounded-lg font-medium transition-colors shrink-0 cursor-pointer ${
                        activeTab === t.id
                          ? "bg-bg-tertiary text-text-primary border border-border-subtle"
                          : "text-text-muted hover:text-text-primary hover:bg-bg-tertiary/40"
                      }`}
                    >
                      {t.label}
                    </button>
                  ))}
                  <InfoHelpTip
                    title="Audit View Tabs"
                    summary="Four distinct views over the same SQLite telemetry—pick the level of detail you need:"
                    bullets={[
                      "Timeline: calm human story showing all runs, phases, merged actions & inline relay batons.",
                      "Browser Replay: visual Set-of-Mark screenshot DVR across browser steps.",
                      "Prompts & Outputs: clean input queries, staged HITL artifacts, findings & final replies.",
                      "Wire Trace & Topology: uncut raw events, DAG graph, subagent cards & JSON export.",
                    ]}
                    className="ml-1"
                  />
                </div>

                {/* Sticky Run & Action Jumpers */}
                <div className="flex items-center gap-2 flex-wrap text-[0.68rem] font-mono">
                  {/* Run Jumper */}
                  <div className="inline-flex items-center rounded-lg border border-border-subtle bg-bg-primary/70 overflow-hidden">
                    <button
                      type="button"
                      onClick={() => jumpToRun(activeRunIndex - 1)}
                      disabled={activeRunIndex <= 0}
                      className="px-2 py-1 text-text-secondary hover:bg-bg-tertiary hover:text-text-primary disabled:opacity-35 transition-colors cursor-pointer disabled:cursor-default"
                      title="Jump to previous run (Shortcut: [)"
                    >
                      ↑ Prev Run
                    </button>
                    <span className="px-2 py-1 border-x border-border-subtle/70 text-text-primary tabular-nums">
                      Run {Math.min(activeRunIndex + 1, threadRuns.length)}/{threadRuns.length}
                    </span>
                    <button
                      type="button"
                      onClick={() => jumpToRun(activeRunIndex + 1)}
                      disabled={activeRunIndex >= threadRuns.length - 1}
                      className="px-2 py-1 text-text-secondary hover:bg-bg-tertiary hover:text-text-primary disabled:opacity-35 transition-colors cursor-pointer disabled:cursor-default"
                      title="Jump to next run (Shortcut: ])"
                    >
                      Next Run ↓
                    </button>
                  </div>

                  {/* Action Jumper (Timeline tab) */}
                  {activeTab === "timeline" && navigableActions.length > 0 && (
                    <div className="inline-flex items-center rounded-lg border border-border-subtle bg-bg-primary/70 overflow-hidden">
                      <button
                        type="button"
                        onClick={() => jumpToAction(-1)}
                        disabled={activeActionIndex === 0}
                        className="px-2 py-1 text-text-secondary hover:bg-bg-tertiary hover:text-text-primary disabled:opacity-35 transition-colors cursor-pointer disabled:cursor-default"
                        title="Jump to previous action (Shortcut: k)"
                      >
                        ↑ Prev Action
                      </button>
                      <span className="px-2 py-1 border-x border-border-subtle/70 text-text-primary tabular-nums">
                        {activeActionIndex >= 0 ? activeActionIndex + 1 : "—"}/{navigableActions.length}
                      </span>
                      <button
                        type="button"
                        onClick={() => jumpToAction(1)}
                        disabled={activeActionIndex >= navigableActions.length - 1}
                        className="px-2 py-1 text-text-secondary hover:bg-bg-tertiary hover:text-text-primary disabled:opacity-35 transition-colors cursor-pointer disabled:cursor-default"
                        title="Jump to next action (Shortcut: j)"
                      >
                        Next Action ↓
                      </button>
                    </div>
                  )}

                  <InfoHelpTip
                    title="Run & Action Jumpers"
                    summary="Step through every turn and action in the conversation without scrolling endlessly."
                    bullets={[
                      "Prev / Next Run (keys [ and ]): expands and scrolls to each turn banner.",
                      "Prev / Next Action (keys k and j on Timeline): expands collapsed runs/phases and highlights each step.",
                      "Open a relay leg pill to include its inner browser steps in Next Action traversal.",
                    ]}
                  />
                </div>
              </div>
            </header>

            {/* ── Main Scrollable Content Body ── */}
            <div ref={contentScrollRef} className="flex-1 overflow-y-auto px-4 md:px-7 py-5">
              {/* TAB 1: Multi-Run Timeline Display */}
              {activeTab === "timeline" && (
                <div className="max-w-5xl mx-auto space-y-5">
                  {runBundles.map((bundle) => {
                    const { snapshot: snap, runIndex, runNumber, storyline, tokens } = bundle;
                    const isCollapsed = Boolean(collapsedRuns[snap.run_id]);
                    const isHighlighted = highlightedRunId === snap.run_id;
                    const isCurrent = activeRunIndex === runIndex;
                    const modelLabel =
                      typeof snap.metadata?.model_name === "string"
                        ? snap.metadata.model_name
                        : typeof snap.metadata?.model_tier === "string"
                          ? snap.metadata.model_tier
                          : null;

                    return (
                      <section
                        key={snap.run_id}
                        ref={(el) => {
                          if (el) runCardRefs.current.set(snap.run_id, el);
                          else runCardRefs.current.delete(snap.run_id);
                        }}
                        className={`rounded-2xl border transition-all overflow-hidden ${
                          isHighlighted
                            ? "border-accent-cyan ring-2 ring-accent-cyan/40 bg-bg-secondary/35"
                            : isCurrent && threadRuns.length > 1
                              ? "border-border-subtle bg-bg-secondary/25"
                              : "border-border-subtle/80 bg-bg-secondary/20"
                        }`}
                      >
                        {/* Labelled Run Header Banner */}
                        <div
                          role="button"
                          tabIndex={0}
                          onClick={() => {
                            // Ignore clicks ending a text selection so highlighting inside the banner doesn't collapse the run
                            if (window.getSelection()?.toString()) return;
                            setActiveRunIndex(runIndex);
                            setCollapsedRuns((prev) => ({ ...prev, [snap.run_id]: !prev[snap.run_id] }));
                          }}
                          onKeyDown={(e) => {
                            // Only toggle when the banner itself has focus, not nested copy/expand buttons
                            if (e.target !== e.currentTarget) return;
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              setActiveRunIndex(runIndex);
                              setCollapsedRuns((prev) => ({ ...prev, [snap.run_id]: !prev[snap.run_id] }));
                            }
                          }}
                          className="px-4 py-3 bg-bg-secondary/60 border-b border-border-subtle/60 flex items-start justify-between gap-3 flex-wrap cursor-pointer hover:bg-bg-tertiary/30 transition-colors"
                        >
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex items-center gap-2 flex-wrap">
                              <span className="text-[0.66rem] font-mono font-bold px-2 py-0.5 rounded-md bg-bg-tertiary border border-border-subtle text-text-primary">
                                Run {runNumber} of {threadRuns.length}
                              </span>
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void handleCopy(`run-${snap.run_id}`, snap.run_id);
                                }}
                                className="font-mono text-[0.68rem] text-accent-cyan hover:underline cursor-pointer"
                                title={`Click to copy Run ID: ${snap.run_id}`}
                              >
                                {copiedKey === `run-${snap.run_id}` ? "Copied!" : `#${snap.run_id}`}
                              </button>
                              <span
                                className={`text-[0.62rem] font-mono px-2 py-0.5 rounded-full border ${getOutcomeStatusBadgeClass(
                                  storyline.digest.rootStatus
                                )}`}
                              >
                                {storyline.digest.rootStatusLabel}
                              </span>
                              {modelLabel && (
                                <span className="text-[0.62rem] font-mono px-1.5 py-0.5 rounded bg-bg-primary/60 border border-border-subtle text-text-muted">
                                  {modelLabel}
                                </span>
                              )}
                              {snap.source && snap.source !== "chat" && (
                                <span className="text-[0.6rem] font-mono px-1.5 py-0.5 rounded bg-bg-primary/60 border border-border-subtle text-text-secondary uppercase">
                                  {snap.source}
                                </span>
                              )}
                            </div>
                            <ExpandablePromptText
                              text={snap.input_query?.trim() || "(empty query)"}
                              expandLabel="Show full prompt"
                              collapseLabel="Show less"
                              copyLabel="Copy prompt"
                            />
                          </div>

                          <div className="flex items-center gap-2.5 shrink-0 font-mono text-[0.66rem] text-text-muted pt-0.5">
                            <span>{new Date(snap.timestamp).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</span>
                            {snap.latency_seconds != null && (
                              <span className="text-text-secondary">· {snap.latency_seconds}s</span>
                            )}
                            {tokens.costUsd > 0 && (
                              <span className="text-text-secondary">· {formatCost(tokens.costUsd)}</span>
                            )}
                            <span className="w-3 text-center">{isCollapsed ? "▸" : "▾"}</span>
                          </div>
                        </div>

                        {!isCollapsed && (
                          <div className="p-3.5">
                            <AuditStoryTimeline
                              events={snap.trace_events || []}
                              runId={snap.run_id}
                              precomputedStoryline={storyline}
                              activeActionKey={activeActionKey}
                              onSelectAction={(key) => {
                                setActiveActionKey(key);
                                setActiveRunIndex(runIndex);
                              }}
                              registerActionRef={registerActionRef}
                              forcedOpenPhases={forcedOpenPhases}
                              selectedLegByChain={selectedLegByChain}
                              onSelectLegForChain={handleSelectLegForChain}
                              browserStepsCount={bundle.browserTimeline.steps.length}
                              onOpenBrowserReplay={() => {
                                setReplayRunFilter(snap.run_id);
                                setActiveTab("browser");
                              }}
                            />
                          </div>
                        )}
                      </section>
                    );
                  })}
                </div>
              )}

              {/* TAB 2: Browser Replay DVR (All Runs or Scoped to One Run) */}
              {activeTab === "browser" && (
                <div className="max-w-7xl mx-auto space-y-4">
                  {runBundles.filter((b) => b.browserTimeline.steps.length > 0).length > 1 && (
                    <div className="flex items-center gap-1.5 flex-wrap text-xs font-mono">
                      <span className="text-text-muted mr-1">Scope:</span>
                      <button
                        type="button"
                        onClick={() => setReplayRunFilter("all")}
                        className={`px-2.5 py-1 rounded-lg border cursor-pointer ${
                          replayRunFilter === "all"
                            ? "bg-bg-tertiary border-accent-cyan/40 text-text-primary"
                            : "bg-bg-secondary/50 border-border-subtle text-text-muted hover:text-text-primary"
                        }`}
                      >
                        All Runs ({convoSummary.totalBrowserSteps})
                      </button>
                      {runBundles
                        .filter((b) => b.browserTimeline.steps.length > 0)
                        .map((b) => (
                          <button
                            key={b.snapshot.run_id}
                            type="button"
                            onClick={() => setReplayRunFilter(b.snapshot.run_id)}
                            className={`px-2.5 py-1 rounded-lg border cursor-pointer ${
                              replayRunFilter === b.snapshot.run_id
                                ? "bg-bg-tertiary border-accent-cyan/40 text-text-primary"
                                : "bg-bg-secondary/50 border-border-subtle text-text-muted hover:text-text-primary"
                            }`}
                          >
                            Run {b.runNumber} · #{b.snapshot.run_id} ({b.browserTimeline.steps.length})
                          </button>
                        ))}
                    </div>
                  )}
                  <BrowserAuditReplay timeline={activeBrowserTimeline} />
                </div>
              )}

              {/* TAB 3: All Prompts, Staged HITL Artifacts, Findings & Outputs */}
              {activeTab === "io" && (
                <div className="max-w-4xl mx-auto space-y-6">
                  {runBundles.map((bundle) => {
                    const { snapshot: snap, runNumber, storyline } = bundle;
                    return (
                      <section
                        key={snap.run_id}
                        ref={(el) => {
                          if (el) runCardRefs.current.set(snap.run_id, el);
                          else runCardRefs.current.delete(snap.run_id);
                        }}
                        className="rounded-2xl border border-border-subtle bg-bg-secondary/30 p-5 space-y-4"
                      >
                        <div className="flex items-center justify-between gap-2 flex-wrap border-b border-border-subtle/50 pb-2.5">
                          <div className="flex items-center gap-2 font-mono text-xs">
                            <span className="font-bold text-text-primary">
                              Run {runNumber} of {threadRuns.length}
                            </span>
                            <span className="text-accent-cyan">#{snap.run_id}</span>
                            <span
                              className={`text-[0.62rem] px-2 py-0.5 rounded-full border ${getOutcomeStatusBadgeClass(
                                storyline.digest.rootStatus
                              )}`}
                            >
                              {storyline.digest.rootStatusLabel}
                            </span>
                          </div>
                          <span className="text-[0.68rem] font-mono text-text-muted">
                            {new Date(snap.timestamp).toLocaleString()}
                          </span>
                        </div>

                        <div>
                          <h3 className="text-[0.65rem] font-mono uppercase tracking-wider text-text-muted mb-1.5">
                            Input Prompt
                          </h3>
                          <div className="p-3.5 rounded-xl bg-bg-primary/60 border border-border-subtle text-text-primary text-sm whitespace-pre-wrap leading-relaxed">
                            {snap.input_query || "(empty query)"}
                          </div>
                        </div>

                        {storyline.hitlArtifacts.length > 0 && (
                          <div className="flex flex-wrap gap-2">
                            {storyline.hitlArtifacts.map((art) => (
                              <Link
                                key={art.transactionId}
                                href="/hitl"
                                className="px-2.5 py-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20 text-xs font-mono transition-colors"
                              >
                                HITL #{art.transactionId} · {art.title} ↗
                              </Link>
                            ))}
                          </div>
                        )}

                        {storyline.findings.length > 0 && (
                          <div className="space-y-1.5">
                            <h3 className="text-[0.65rem] font-mono uppercase tracking-wider text-text-muted">
                              Recorded Browser Findings ({storyline.findings.length})
                            </h3>
                            {storyline.findings.map((f, i) => (
                              <div
                                key={`${f.title}-${i}`}
                                className="rounded-lg border border-border-subtle bg-bg-primary/50 p-3 space-y-1"
                              >
                                <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                                  <span>{f.title}</span>
                                  <span className="font-mono text-[0.62rem] text-text-muted">{f.legLabel}</span>
                                </div>
                                <p className="text-xs text-text-secondary whitespace-pre-wrap">{f.content}</p>
                              </div>
                            ))}
                          </div>
                        )}

                        <div>
                          <h3 className="text-[0.65rem] font-mono uppercase tracking-wider text-text-muted mb-1.5">
                            Assistant Response
                          </h3>
                          <div className="glass-card p-5 text-sm text-text-primary leading-relaxed">
                            <MarkdownMessage content={snap.output_response || ""} />
                          </div>
                        </div>
                      </section>
                    );
                  })}
                </div>
              )}

              {/* TAB 4: Wire Trace, Topology Graph, Subagent Cards & Raw JSON */}
              {activeTab === "raw" && focusedRawBundle && (
                <div className="max-w-6xl mx-auto space-y-4">
                  {/* Run switcher strip synced with Prev/Next Run */}
                  {runBundles.length > 1 && (
                    <div className="flex items-center gap-1.5 flex-wrap text-xs font-mono">
                      <span className="text-text-muted mr-1">Inspecting:</span>
                      {runBundles.map((b) => (
                        <button
                          key={b.snapshot.run_id}
                          type="button"
                          onClick={() => setActiveRunIndex(b.runIndex)}
                          className={`px-2.5 py-1 rounded-lg border cursor-pointer ${
                            activeRunIndex === b.runIndex
                              ? "bg-bg-tertiary border-accent-cyan/40 text-text-primary"
                              : "bg-bg-secondary/50 border-border-subtle text-text-muted hover:text-text-primary"
                          }`}
                        >
                          Run {b.runNumber} · #{b.snapshot.run_id}
                        </button>
                      ))}
                    </div>
                  )}

                  <div className="flex items-center justify-between gap-3 flex-wrap">
                    <div className="flex items-center gap-2">
                      <div className="inline-flex rounded-lg bg-bg-secondary/80 p-0.5 border border-border-subtle text-xs">
                        {(
                          [
                            { id: "steps", label: `Wire Steps (${focusedRawBundle.snapshot.trace_events?.length ?? 0})` },
                            { id: "topology", label: "Topology Graph" },
                            { id: "subagents", label: `Subagent Cards (${focusedRawBundle.snapshot.subagents?.length ?? 0})` },
                            { id: "json", label: "Raw JSON" },
                          ] as const
                        ).map((opt) => (
                          <button
                            key={opt.id}
                            type="button"
                            onClick={() => setRawSubView(opt.id)}
                            className={`px-3 py-1.5 rounded-md font-medium transition-colors cursor-pointer ${
                              rawSubView === opt.id
                                ? "bg-bg-tertiary text-text-primary"
                                : "text-text-muted hover:text-text-primary"
                            }`}
                          >
                            {opt.label}
                          </button>
                        ))}
                      </div>
                      <InfoHelpTip
                        title="Low-Level Wire Telemetry"
                        summary="Lossless engine debugging view showing every raw event stored in SQLite trace_events and content-addressed SHA-256 trace_blobs."
                        bullets={[
                          "Wire Steps: every llm_call, token receipt, thinking chunk, tool_call & tool_result with jump links.",
                          "Topology Graph: parent-child agent DAG node tree.",
                          "Subagent Cards: full untruncated prompts, reasoning & tool transcripts per worker.",
                          "Raw JSON: complete exportable run snapshot payload.",
                        ]}
                      />
                    </div>

                    {rawSubView === "steps" && (
                      <button
                        type="button"
                        onClick={() => {
                          setExpandAllRawSteps((p) => !p);
                          setRawExpandVersion((v) => v + 1);
                        }}
                        className="text-xs px-2.5 py-1 rounded-md border border-border-subtle bg-bg-secondary text-text-secondary hover:text-text-primary cursor-pointer"
                      >
                        {expandAllRawSteps ? "Collapse All" : "Expand All"}
                      </button>
                    )}

                    {rawSubView === "json" && (
                      <button
                        type="button"
                        onClick={() =>
                          void handleCopy("json", JSON.stringify(focusedRawBundle.snapshot, null, 2))
                        }
                        className="text-xs px-3 py-1 rounded-md border border-border-subtle bg-bg-tertiary text-text-primary hover:border-accent-cyan/40 cursor-pointer"
                      >
                        {copiedKey === "json" ? "Copied JSON!" : "Copy JSON"}
                      </button>
                    )}
                  </div>

                  {rawSubView === "steps" && (
                    <TraceStepList
                      events={focusedRawBundle.snapshot.trace_events || []}
                      isLive={false}
                      forceExpanded={expandAllRawSteps}
                      expandVersion={rawExpandVersion}
                    />
                  )}

                  {rawSubView === "topology" && (
                    <AgentGraphView events={focusedRawBundle.snapshot.trace_events || []} isLive={false} />
                  )}

                  {rawSubView === "subagents" && (
                    <div className="space-y-4">
                      {!focusedRawBundle.snapshot.subagents || focusedRawBundle.snapshot.subagents.length === 0 ? (
                        <div className="rounded-xl border border-border-subtle bg-bg-secondary/40 p-8 text-center text-xs text-text-muted">
                          No subagents were spawned during Run {focusedRawBundle.runNumber}.
                        </div>
                      ) : (
                        focusedRawBundle.snapshot.subagents.map((sub, idx) => {
                          const theme = AGENT_THEME[sub.color] ?? AGENT_THEME.magenta;
                          const thinkingSteps = (sub.steps ?? []).filter((s) => s.type === "llm_thinking");
                          return (
                            <div
                              key={sub.agent_id ?? idx}
                              className={`rounded-2xl border ${theme.border} bg-bg-secondary/70 p-5 space-y-3.5`}
                            >
                              <div className="flex items-center justify-between border-b border-border-subtle/60 pb-3 flex-wrap gap-2">
                                <div>
                                  <h3 className={`font-bold text-sm ${theme.text}`}>{sub.agent_name}</h3>
                                  <p className="text-[0.68rem] font-mono text-text-muted mt-0.5">
                                    ID: {sub.agent_id} · Parent: {sub.parent_id ?? "nexus"} · Tier: {sub.model_tier}
                                  </p>
                                </div>
                                <div className="flex items-center gap-2 font-mono text-[0.68rem] text-text-secondary">
                                  {typeof sub.cost_usd === "number" && sub.cost_usd > 0 && (
                                    <span>{formatCost(sub.cost_usd)}</span>
                                  )}
                                  <span>{sub.tool_calls?.length ?? 0} tools</span>
                                  <span>{sub.steps?.length ?? 0} steps</span>
                                </div>
                              </div>

                              <div>
                                <div className="text-[0.65rem] font-mono uppercase tracking-wider text-text-muted mb-1">
                                  Full Subagent Task Prompt ({formatCharsAndTokens(sub.task_prompt?.length ?? 0)})
                                </div>
                                <pre className="p-3.5 rounded-xl bg-bg-primary/90 border border-border-subtle text-text-primary font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">
                                  {sub.task_prompt}
                                </pre>
                              </div>

                              {thinkingSteps.length > 0 && (
                                <div className="space-y-2">
                                  <div className="text-[0.65rem] font-mono uppercase tracking-wider text-amber-300/90">
                                    Reasoning ({thinkingSteps.length})
                                  </div>
                                  {thinkingSteps.map((step, stepIdx) => {
                                    const stepData = (step.data ?? {}) as Record<string, unknown>;
                                    const thoughtText =
                                      typeof stepData.thinking === "string" ? stepData.thinking : step.message;
                                    return (
                                      <div
                                        key={step.id ?? stepIdx}
                                        className="p-3.5 rounded-xl bg-amber-500/5 border border-amber-500/20 text-text-primary text-xs"
                                      >
                                        <MarkdownMessage content={thoughtText} />
                                      </div>
                                    );
                                  })}
                                </div>
                              )}

                              {sub.tool_calls && sub.tool_calls.length > 0 && (
                                <div className="space-y-2">
                                  <div className="text-[0.65rem] font-mono uppercase tracking-wider text-text-muted">
                                    Tools Executed ({sub.tool_calls.length})
                                  </div>
                                  {sub.tool_calls.map((tc, tcIdx) => (
                                    <div
                                      key={tc.call_id ?? tcIdx}
                                      className="rounded-lg bg-bg-primary/80 border border-border-subtle p-3 space-y-2 text-xs"
                                    >
                                      <div className="flex items-center justify-between font-mono text-[0.72rem] flex-wrap gap-1">
                                        <div className="inline-flex items-baseline gap-0.5 flex-wrap min-w-0">
                                          <span className="font-bold text-text-primary">{tc.tool}</span>
                                          <span className="text-text-muted">(</span>
                                          {tc.args &&
                                            Object.entries(tc.args).map(([k, v], i, arr) => (
                                              <span key={k} className="inline-flex items-baseline">
                                                <span className="text-text-secondary">{k}=</span>
                                                <span className="text-text-primary">{formatHeaderArgValue(v)}</span>
                                                {i < arr.length - 1 && <span className="text-text-muted mr-1.5">,</span>}
                                              </span>
                                            ))}
                                          <span className="text-text-muted">)</span>
                                        </div>
                                        {tc.call_id && (
                                          <span className="text-[0.62rem] text-text-muted">
                                            #{formatShortCallId(tc.call_id)}
                                          </span>
                                        )}
                                      </div>
                                      {tc.result && (
                                        <pre className="p-2 rounded bg-bg-secondary text-text-primary font-mono text-[0.7rem] whitespace-pre-wrap break-words max-h-48 overflow-y-auto">
                                          {tc.result}
                                        </pre>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                          );
                        })
                      )}
                    </div>
                  )}

                  {rawSubView === "json" && (
                    <pre className="p-4 rounded-xl bg-bg-secondary/90 border border-border-subtle text-text-primary font-mono text-[0.72rem] leading-relaxed whitespace-pre-wrap break-words overflow-x-auto">
                      {JSON.stringify(focusedRawBundle.snapshot, null, 2)}
                    </pre>
                  )}
                </div>
              )}
            </div>

            <button
              type="button"
              onClick={scrollToTop}
              aria-label="Scroll back to top of audit"
              title="Back to top"
              className="fixed md:absolute bottom-5 right-6 z-20 inline-flex items-center gap-1.5 px-3 py-2 rounded-full bg-bg-secondary/95 border border-border-subtle text-text-secondary hover:text-text-primary hover:border-accent-cyan/40 shadow-[0_4px_20px_rgba(0,0,0,0.45)] backdrop-blur-md text-xs font-medium transition-all cursor-pointer"
            >
              <span>↑</span>
              <span>Top</span>
            </button>
          </div>
        )}
      </main>
    </div>
  );
}
