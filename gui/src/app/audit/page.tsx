"use client";

import { useEffect, useState, useMemo, useDeferredValue, useRef, useCallback } from "react";
import MarkdownMessage from "@/components/MarkdownMessage";
import ColumnResizeHandle, { useResizableColumn } from "@/components/ColumnResizeHandle";
import { AgentGraphView, AGENT_THEME, formatHeaderArgValue, formatCharsAndTokens } from "@/components/AgentTraceVisualizer";
import BrowserAuditReplay from "@/components/BrowserAuditReplay";
import { extractBrowserAuditTimeline } from "@/lib/browserAudit";
import { copyTextToClipboard, formatShortId } from "@/components/chat";
import { formatShortCallId } from "@/lib/traceToolPairing";
import { getAgentRuns, getAgentRun } from "@/lib/api";
import type { RunSummary, RunSnapshot } from "@/lib/api";

// ── Tab Navigation Keys ──────────────────────────────────────────────────────
type AuditTab = "graph" | "browser" | "subagents" | "steps" | "io" | "json";

// Helper rendering a compact status badge for non-standard run outcomes ("interrupted", "running", "error")
function renderRunStatusBadge(status?: string | null) {
  if (status === "interrupted") {
    return (
      <span
        className="text-[0.62rem] font-mono px-1.5 py-0.5 rounded-full bg-amber-500/15 text-amber-300 border border-amber-500/35"
        title="Run was interrupted by a server restart; partial trace and output were recovered."
      >
        ⚠ Interrupted
      </span>
    );
  }
  if (status === "running") {
    return (
      <span
        className="text-[0.62rem] font-mono px-1.5 py-0.5 rounded-full bg-accent-cyan/15 text-accent-cyan border border-accent-cyan/35 animate-pulse"
        title="Run is currently executing"
      >
        ● Running
      </span>
    );
  }
  if (status === "error") {
    return (
      <span
        className="text-[0.62rem] font-mono px-1.5 py-0.5 rounded-full bg-rose-500/15 text-rose-300 border border-rose-500/35"
        title="Run terminated with an error"
      >
        ✕ Error
      </span>
    );
  }
  return null;
}

export default function AuditPage() {
  // runs: list of recent execution summaries fetched from GET /api/agents/runs
  const [runs, setRuns] = useState<RunSummary[]>([]);
  // selectedRunId: active run ID being inspected in the detailed view
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  // activeSnapshot: complete, untruncated run details fetched from GET /api/agents/runs/{run_id}
  const [activeSnapshot, setActiveSnapshot] = useState<RunSnapshot | null>(null);
  // activeTab: current inspection view (Graph, Subagent Fleet, Full Steps, I/O, Raw JSON)
  const [activeTab, setActiveTab] = useState<AuditTab>("graph");
  // searchQuery: text filter for finding runs by prompt or ID
  const [searchQuery, setSearchQuery] = useState<string>("");
  // deferredSearchQuery: React 19 concurrent deferred value so typing in the search bar never blocks on list/detail re-renders
  const deferredSearchQuery = useDeferredValue(searchQuery);
  // loading state flags for list and detail fetches
  const [loadingList, setLoadingList] = useState<boolean>(true);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  // copiedAuditKey: tracks transient "Copied!" feedback on clickable Run ID / Conv ID badges in the detail header
  const [copiedAuditKey, setCopiedAuditKey] = useState<"run" | "conv" | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // contentScrollRef: scroll container for the right-hand audit detail body
  const contentScrollRef = useRef<HTMLDivElement>(null);
  // auditResize: drag-resizable Audit Log run list column persisted in browser `localStorage` (`nexus_audit_sidebar_width`)
  const auditResize = useResizableColumn({
    storageKey: "nexus_audit_sidebar_width",
    defaultWidth: 340,
    minWidth: 240,
    maxWidth: 620,
    minRemainingViewport: 360,
  });

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const handleCopyAuditId = useCallback(async (target: "run" | "conv", value: string) => {
    const copied = await copyTextToClipboard(value);
    if (!copied) return;
    setCopiedAuditKey(target);
    if (copyTimerRef.current) {
      clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = setTimeout(() => {
      setCopiedAuditKey(null);
      copyTimerRef.current = null;
    }, 1500);
  }, []);

  const scrollToTop = useCallback(() => {
    contentScrollRef.current?.scrollTo({ top: 0, behavior: "smooth" });
    if (typeof window !== "undefined" && window.scrollY > 0) {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }, []);

  // Fetch recent run summaries on initial mount (honoring optional `?run=<run_id>` deep link from `/hitl`)
  useEffect(() => {
    let urlRunId: string | null = null;
    try {
      const params = new URLSearchParams(window.location.search);
      const rawRun = params.get("run")?.trim().replace(/^#/, "");
      if (rawRun) {
        urlRunId = rawRun;
      }
    } catch {
      // Ignore URL parsing errors
    }

    async function loadRuns() {
      try {
        setLoadingList(true);
        // apiFetch returns RunSummary[] array ordered newest-to-oldest from logs/runs/
        const data = await getAgentRuns(50);
        setRuns(data);
        if (urlRunId) {
          setSelectedRunId(urlRunId);
        } else if (data.length > 0) {
          setSelectedRunId(data[0].run_id);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load run logs");
      } finally {
        setLoadingList(false);
      }
    }
    loadRuns();
  }, []);

  // Fetch full untruncated run snapshot when selectedRunId changes
  useEffect(() => {
    if (!selectedRunId) {
      queueMicrotask(() => setActiveSnapshot(null));
      return;
    }
    let cancelled = false;
    async function loadRunDetail(id: string) {
      try {
        setLoadingDetail(true);
        // getAgentRun fetches the complete JSON snapshot without field truncation
        const snapshot = await getAgentRun(id);
        if (!cancelled) {
          setActiveSnapshot(snapshot);
        }
      } catch (err) {
        if (!cancelled) {
          console.error("Failed to load run snapshot:", err);
        }
      } finally {
        if (!cancelled) {
          setLoadingDetail(false);
        }
      }
    }
    loadRunDetail(selectedRunId);
    return () => {
      cancelled = true;
    };
  }, [selectedRunId]);

  // Filter runs based on search input (matching query, run_id, conversation_id, thread_id, or agent name)
  const filteredRuns = useMemo(() => {
    if (!deferredSearchQuery.trim()) return runs;
    const q = deferredSearchQuery.toLowerCase();
    return runs.filter(
      (r) =>
        r.run_id.toLowerCase().includes(q) ||
        r.input_query?.toLowerCase().includes(q) ||
        r.agent_name?.toLowerCase().includes(q) ||
        r.conversation_id?.toLowerCase().includes(q) ||
        r.thread_id?.toLowerCase().includes(q)
    );
  }, [runs, deferredSearchQuery]);

  // Structured browser action timeline & screenshot frames extracted once per snapshot
  const browserTimeline = useMemo(
    () => extractBrowserAuditTimeline(activeSnapshot?.trace_events || []),
    [activeSnapshot]
  );

  // Token metrics parsed from run metadata
  const tokenMetrics = useMemo(() => {
    if (!activeSnapshot) return null;
    const u = (activeSnapshot.metadata?.token_usage ?? {}) as Record<string, number>;
    const input = u.input_tokens ?? 0;
    const output = u.output_tokens ?? 0;
    const cached = u.cached_tokens ?? 0;
    const total = u.total_tokens ?? (input + output);
    const cacheHitPct = input > 0 ? Math.round((cached / input) * 100) : 0;
    const costUsd =
      typeof activeSnapshot.cost_usd === "number"
        ? activeSnapshot.cost_usd
        : typeof (activeSnapshot.metadata as Record<string, unknown> | undefined)?.cost_usd === "number"
          ? ((activeSnapshot.metadata as Record<string, unknown>).cost_usd as number)
          : (typeof u.cost_usd === "number" ? u.cost_usd : null);
    const savingsUsd = typeof u.cache_savings_usd === "number" ? u.cache_savings_usd : null;
    return { input, output, cached, total, cacheHitPct, costUsd, savingsUsd };
  }, [activeSnapshot]);

  return (
    <div className="flex flex-col md:flex-row min-h-[calc(100dvh-4rem)] md:h-full md:max-h-screen">
      {/* ── Left Sidebar: Drag-Resizable Run Ledger List ──────────────────── */}
      <aside
        style={auditResize.panelStyle}
        className={`relative w-full md:w-[var(--panel-width)] max-h-[38vh] md:max-h-none border-b md:border-b-0 md:border-r border-border-subtle bg-bg-secondary flex flex-col shrink-0 select-none ${
          auditResize.isResizing ? "transition-none" : "transition-[width] duration-200 ease-in-out"
        }`}
      >
        <ColumnResizeHandle
          resize={auditResize}
          minWidth={240}
          maxWidth={620}
          ariaLabel="Resize Audit Log run list"
        />
        <div className="p-4 border-b border-border-subtle space-y-3">
          <div className="flex items-center justify-between">
            <div>
              <h1 className="text-base font-bold text-text-primary flex items-center gap-2">
                <span>📜</span>
                <span>Agent Audit Log</span>
              </h1>
              <p className="text-[0.68rem] text-text-muted mt-0.5">
                Full-fidelity execution traces &amp; graph topology
              </p>
            </div>
            <span className="text-[0.65rem] font-mono px-2 py-0.5 rounded-full bg-bg-tertiary text-text-secondary">
              {filteredRuns.length} runs
            </span>
          </div>

          {/* Search / Filter input (uses text-base on mobile < 768px to prevent iOS Safari auto-zoom) */}
          <div className="relative">
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search runs by query, run ID, or conversation..."
              className="w-full text-base md:text-xs px-3 py-1.5 rounded-lg bg-bg-primary/70 border border-border-subtle text-text-primary placeholder:text-text-muted focus:outline-none focus:border-accent-cyan"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                className="absolute right-2.5 top-1.5 text-xs text-text-muted hover:text-text-primary"
              >
                ✕
              </button>
            )}
          </div>
        </div>

        {/* Run List Items */}
        <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
          {error && (
            <div className="p-2.5 rounded-lg bg-accent-rose/10 border border-accent-rose/30 text-accent-rose text-xs">
              {error}
            </div>
          )}
          {loadingList ? (
            <div className="space-y-2 p-2">
              {[...Array(5)].map((_, i) => (
                <div key={i} className="glass-card p-3 h-16 animate-pulse" />
              ))}
            </div>
          ) : filteredRuns.length === 0 ? (
            <div className="text-center py-12 px-4 opacity-60 text-xs text-text-muted">
              No matching run snapshots found in telemetry database.
            </div>
          ) : (
            filteredRuns.map((r) => {
              const isSelected = r.run_id === selectedRunId;
              const dateStr = r.timestamp
                ? new Date(r.timestamp).toLocaleString(undefined, {
                    month: "short",
                    day: "numeric",
                    hour: "2-digit",
                    minute: "2-digit",
                  })
                : "Unknown time";
              const convId =
                r.conversation_id || (r.thread_id && r.thread_id !== "unspecified" ? r.thread_id : null);
              const agentLabel =
                r.agent_name === "nexus" || r.agent_name === "NexusAgent"
                  ? "Head Agent"
                  : r.agent_name || "Head Agent";
              return (
                <button
                  key={r.run_id}
                  type="button"
                  onClick={() => setSelectedRunId(r.run_id)}
                  className={`w-full text-left p-3 rounded-xl border transition-all flex flex-col gap-1.5 ${
                    isSelected
                      ? "bg-accent-cyan/15 border-accent-cyan/40 shadow-[0_0_15px_rgba(56,189,248,0.12)] text-text-primary"
                      : "bg-bg-tertiary/40 border-border-subtle/60 text-text-secondary hover:bg-bg-tertiary hover:text-text-primary"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span
                        className="font-mono text-[0.68rem] font-bold text-accent-cyan"
                        title={`Run ID: ${r.run_id}`}
                      >
                        #{r.run_id}
                      </span>
                      {renderRunStatusBadge(r.status)}
                    </div>
                    <span className="text-[0.62rem] text-text-muted shrink-0">
                      {dateStr}
                    </span>
                  </div>

                  <p className="text-xs font-medium text-text-primary line-clamp-2 leading-snug">
                    {r.input_query || "(empty query)"}
                  </p>

                  <div className="flex items-center gap-2 flex-wrap text-[0.62rem] font-mono text-text-muted pt-1 border-t border-border-subtle/30">
                    {/* Display truncated Conversation ID (`Conv ID: <8-char…>`) with full UUID tooltip; falls back to agent name */}
                    <span
                      className="px-1.5 py-0.5 rounded bg-bg-primary/60 text-cyan-300"
                      title={convId ? `Conversation ID: ${convId}` : `Agent: ${agentLabel}`}
                    >
                      {convId ? `${agentLabel} • Conv ID: ${formatShortId(convId)}` : agentLabel}
                    </span>
                    {typeof r.cost_usd === "number" && r.cost_usd > 0 && (
                      <span className="text-amber-300 font-bold">
                        💰 ${r.cost_usd < 0.01 ? r.cost_usd.toFixed(4) : r.cost_usd.toFixed(3)}
                      </span>
                    )}
                    {(() => {
                      const bSum = r.metadata?.browser_summary as { steps?: number; screenshots?: number } | undefined;
                      if (!bSum || !bSum.steps) return null;
                      return (
                        <span className="px-1.5 py-0.2 rounded bg-emerald-500/15 text-emerald-300">
                          🌐 {bSum.steps}{bSum.screenshots ? ` · 📸${bSum.screenshots}` : ""}
                        </span>
                      );
                    })()}
                    {r.subagents_count !== undefined && r.subagents_count > 0 && (
                      <span className="px-1.5 py-0.2 rounded bg-fuchsia-500/20 text-fuchsia-300">
                        ⚡ {r.subagents_count} subagent{r.subagents_count === 1 ? "" : "s"}
                      </span>
                    )}
                    {r.latency_seconds !== null && (
                      <span>⏱️ {r.latency_seconds}s</span>
                    )}
                    <span>🔧 {r.tool_calls_count} tools</span>
                  </div>
                </button>
              );
            })
          )}
        </div>
      </aside>

      {/* ── Main Panel: Run Detail Inspector ───────────────────────────────── */}
      <main className="flex-1 flex flex-col min-w-0 min-h-[55vh] md:max-h-screen bg-bg-primary">
        {loadingDetail && !activeSnapshot ? (
          <div className="flex-1 flex items-center justify-center text-xs text-text-muted animate-pulse p-8">
            Loading run snapshot #{selectedRunId}...
          </div>
        ) : !activeSnapshot ? (
          <div className="flex-1 flex flex-col items-center justify-center text-center p-8 opacity-60">
            <span className="text-4xl mb-3">🔍</span>
            <p className="text-sm text-text-secondary">
              Select a run from the ledger to inspect its full execution graph, subagents, and telemetry.
            </p>
          </div>
        ) : (
          <div className="flex-1 flex flex-col min-h-0 relative">
            {/* ── Run Overview Header ── */}
            <header className="px-4 md:px-8 py-3 md:py-4 border-b border-border-subtle bg-bg-secondary/40 shrink-0">
              <div className="flex items-center justify-between gap-4 flex-wrap mb-2">
                <div className="flex items-center gap-3">
                  <span className="text-2xl">🧠</span>
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <h2 className="text-base font-bold text-text-primary">
                        Run Snapshot{" "}
                        <button
                          type="button"
                          onClick={() => void handleCopyAuditId("run", activeSnapshot.run_id)}
                          title={`Click to copy Run ID: ${activeSnapshot.run_id}`}
                          className="font-mono text-accent-cyan hover:underline cursor-pointer"
                        >
                          {copiedAuditKey === "run" ? `Copied! (#${activeSnapshot.run_id})` : `#${activeSnapshot.run_id}`}
                        </button>
                      </h2>
                      <span className="text-[0.65rem] font-mono px-2 py-0.5 rounded-full bg-accent-cyan/15 text-accent-cyan border border-accent-cyan/30">
                        {activeSnapshot.agent_name === "nexus" || activeSnapshot.agent_name === "NexusAgent" ? "Head Agent" : (activeSnapshot.agent_name || "Head Agent")}
                      </span>
                      {renderRunStatusBadge(activeSnapshot.status)}
                      {activeSnapshot.domain && (
                        <span className="text-[0.65rem] font-mono px-2 py-0.5 rounded-full bg-bg-tertiary text-text-secondary">
                          domain: {activeSnapshot.domain}
                        </span>
                      )}
                    </div>
                    {(() => {
                      const detailConvId =
                        activeSnapshot.conversation_id ||
                        (activeSnapshot.thread_id && activeSnapshot.thread_id !== "unspecified"
                          ? activeSnapshot.thread_id
                          : null);
                      const showSeparateThreadId =
                        Boolean(activeSnapshot.conversation_id) &&
                        Boolean(activeSnapshot.thread_id) &&
                        activeSnapshot.thread_id !== "unspecified" &&
                        activeSnapshot.thread_id !== activeSnapshot.conversation_id;
                      return (
                        <p className="text-xs text-text-muted mt-0.5 font-mono flex items-center gap-1.5 flex-wrap">
                          <span>{new Date(activeSnapshot.timestamp).toLocaleString()}</span>
                          <span>•</span>
                          {detailConvId ? (
                            <button
                              type="button"
                              onClick={() => void handleCopyAuditId("conv", detailConvId)}
                              title={`Click to copy Conversation ID: ${detailConvId}`}
                              className="hover:text-accent-cyan transition-colors cursor-pointer"
                            >
                              {copiedAuditKey === "conv"
                                ? `Copied! (${detailConvId})`
                                : `Conv ID: ${detailConvId}`}
                            </button>
                          ) : (
                            <span>Thread ID: {activeSnapshot.thread_id || "unspecified"}</span>
                          )}
                          {showSeparateThreadId && (
                            <>
                              <span>•</span>
                              <span>Thread ID: {activeSnapshot.thread_id}</span>
                            </>
                          )}
                        </p>
                      );
                    })()}
                  </div>
                </div>

                {/* Quick stats pills */}
                <div className="flex items-center gap-2 flex-wrap font-mono text-xs">
                  {activeSnapshot.latency_seconds !== null && (
                    <div className="glass-card px-3 py-1.5 flex items-center gap-1.5">
                      <span className="text-text-muted">Latency:</span>
                      <span className="text-text-primary font-bold">
                        {activeSnapshot.latency_seconds}s
                      </span>
                    </div>
                  )}
                  {tokenMetrics?.costUsd != null && (
                    <div className="glass-card px-3 py-1.5 flex items-center gap-1.5">
                      <span className="text-text-muted">Cost:</span>
                      <span className="text-amber-300 font-bold">
                        ${tokenMetrics.costUsd < 0.01 ? tokenMetrics.costUsd.toFixed(4) : tokenMetrics.costUsd.toFixed(3)}
                      </span>
                      {tokenMetrics.savingsUsd != null && tokenMetrics.savingsUsd > 0 && (
                        <span className="text-emerald-400 text-[0.68rem]" title="Estimated amount saved from prompt context caching">
                          (saved ${tokenMetrics.savingsUsd.toFixed(3)})
                        </span>
                      )}
                    </div>
                  )}
                  {tokenMetrics && (
                    <div className="glass-card px-3 py-1.5 flex items-center gap-2">
                      <span className="text-text-muted">Tokens:</span>
                      <span className="text-accent-cyan font-semibold">
                        {tokenMetrics.input.toLocaleString()} in
                      </span>
                      <span className="text-emerald-400 font-semibold">
                        ({tokenMetrics.cached.toLocaleString()} cached, {tokenMetrics.cacheHitPct}%)
                      </span>
                      <span className="text-purple-300 font-semibold">
                        | {tokenMetrics.output.toLocaleString()} out
                      </span>
                    </div>
                  )}
                  <div className="glass-card px-3 py-1.5 flex items-center gap-1.5">
                    <span className="text-text-muted">Trace:</span>
                    <span className="text-text-primary font-bold">
                      {activeSnapshot.trace_events?.length ?? 0} steps
                    </span>
                  </div>
                </div>
              </div>

              {/* View Navigation Tabs */}
              <div className="flex items-center gap-1 pt-2 border-t border-border-subtle/50 text-xs overflow-x-auto">
                <button
                  type="button"
                  onClick={() => setActiveTab("graph")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors flex items-center gap-1.5 shrink-0 ${
                    activeTab === "graph"
                      ? "bg-accent-cyan/20 text-accent-cyan border border-accent-cyan/40"
                      : "text-text-secondary hover:text-text-primary hover:bg-bg-tertiary"
                  }`}
                >
                  <span>🕸️</span>
                  <span>Execution Graph (DAG)</span>
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab("browser")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors flex items-center gap-1.5 shrink-0 ${
                    activeTab === "browser"
                      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-400/45"
                      : browserTimeline.steps.length > 0
                        ? "text-emerald-300/90 hover:text-emerald-200 hover:bg-emerald-500/10"
                        : "text-text-secondary hover:text-text-primary hover:bg-bg-tertiary"
                  }`}
                >
                  <span>🌐</span>
                  <span>Browser Replay ({browserTimeline.steps.length})</span>
                  {browserTimeline.screenshotCount > 0 && (
                    <span className="text-[0.6rem] font-mono px-1.5 py-0.2 rounded-full bg-cyan-500/20 text-cyan-200">
                      📸 {browserTimeline.screenshotCount}
                    </span>
                  )}
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab("subagents")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors flex items-center gap-1.5 shrink-0 ${
                    activeTab === "subagents"
                      ? "bg-accent-cyan/20 text-accent-cyan border border-accent-cyan/40"
                      : "text-text-secondary hover:text-text-primary hover:bg-bg-tertiary"
                  }`}
                >
                  <span>⚡</span>
                  <span>
                    Subagent Swarm ({activeSnapshot.subagents?.length ?? 0})
                  </span>
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab("steps")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors flex items-center gap-1.5 shrink-0 ${
                    activeTab === "steps"
                      ? "bg-accent-cyan/20 text-accent-cyan border border-accent-cyan/40"
                      : "text-text-secondary hover:text-text-primary hover:bg-bg-tertiary"
                  }`}
                >
                  <span>📜</span>
                  <span>
                    All Steps ({activeSnapshot.trace_events?.length ?? 0})
                  </span>
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab("io")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors flex items-center gap-1.5 shrink-0 ${
                    activeTab === "io"
                      ? "bg-accent-cyan/20 text-accent-cyan border border-accent-cyan/40"
                      : "text-text-secondary hover:text-text-primary hover:bg-bg-tertiary"
                  }`}
                >
                  <span>💬</span>
                  <span>Prompt &amp; Output</span>
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab("json")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors flex items-center gap-1.5 shrink-0 ${
                    activeTab === "json"
                      ? "bg-accent-cyan/20 text-accent-cyan border border-accent-cyan/40"
                      : "text-text-secondary hover:text-text-primary hover:bg-bg-tertiary"
                  }`}
                >
                  <span>{"{ }"}</span>
                  <span>Raw Snapshot JSON</span>
                </button>
              </div>
            </header>

            {/* ── Tab Content Body ── */}
            <div
              ref={contentScrollRef}
              className="flex-1 overflow-y-auto px-4 md:px-8 py-4 md:py-6"
            >
              {/* Tab 1: Visual Execution Graph (DAG) */}
              {activeTab === "graph" && (
                <div className="max-w-6xl mx-auto space-y-4">
                  {browserTimeline.steps.length > 0 && (
                    <div className="rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-4 py-2.5 flex items-center justify-between gap-3 flex-wrap">
                      <div className="text-xs font-mono text-emerald-200">
                        🌐 Recorded <strong>{browserTimeline.steps.length}</strong> browser action
                        {browserTimeline.steps.length === 1 ? "" : "s"}
                        {browserTimeline.screenshotCount > 0
                          ? ` and ${browserTimeline.screenshotCount} Set-of-Mark screenshot${browserTimeline.screenshotCount === 1 ? "" : "s"}`
                          : ""}
                        {browserTimeline.relayCount > 0 ? ` across ${browserTimeline.groups.length} relay legs` : ""}
                      </div>
                      <button
                        type="button"
                        onClick={() => setActiveTab("browser")}
                        className="px-3 py-1 rounded-lg bg-emerald-500/20 border border-emerald-400/50 text-emerald-200 hover:bg-emerald-500/30 text-xs font-semibold transition-colors cursor-pointer"
                      >
                        Watch Visual Browser Replay →
                      </button>
                    </div>
                  )}
                  <AgentGraphView
                    events={activeSnapshot.trace_events || []}
                    isLive={false}
                  />
                </div>
              )}

              {/* Tab 1b: Interactive Visual Browser Replay & Action Sequence Cockpit */}
              {activeTab === "browser" && (
                <BrowserAuditReplay timeline={browserTimeline} />
              )}

              {/* Tab 2: Dedicated Subagent Swarm Breakdown */}
              {activeTab === "subagents" && (
                <div className="max-w-6xl mx-auto space-y-4">
                  {(!activeSnapshot.subagents || activeSnapshot.subagents.length === 0) ? (
                    <div className="glass-card p-8 text-center opacity-60 text-xs text-text-secondary">
                      No subagents were spawned during this run. The primary orchestrator completed all tasks directly.
                    </div>
                  ) : (
                    activeSnapshot.subagents.map((sub, idx) => {
                      const theme = AGENT_THEME[sub.color] ?? AGENT_THEME.magenta;
                      // Filter per-turn thinking trace events emitted by this subagent for direct audit visibility
                      const thinkingSteps = (sub.steps ?? []).filter((s) => s.type === "llm_thinking");
                      return (
                        <div
                          key={sub.agent_id ?? idx}
                          className={`rounded-2xl border ${theme.border} bg-bg-secondary/70 p-5 space-y-3.5`}
                        >
                          <div className="flex items-center justify-between border-b border-border-subtle/60 pb-3 flex-wrap gap-2">
                            <div className="flex items-center gap-2">
                              <span className="text-xl">⚡</span>
                              <div>
                                <h3 className={`font-bold text-sm ${theme.text}`}>
                                  {sub.agent_name}
                                </h3>
                                <p className="text-[0.68rem] font-mono text-text-muted mt-0.5">
                                  ID: {sub.agent_id} • Parent: {sub.parent_id ?? "nexus"} • Tier: {sub.model_tier}
                                </p>
                              </div>
                            </div>
                            <div className="flex items-center gap-2 font-mono text-[0.68rem]">
                              {typeof sub.cost_usd === "number" && sub.cost_usd > 0 && (
                                <span className="px-2 py-0.5 rounded bg-amber-500/15 border border-amber-500/30 text-amber-300 font-bold">
                                  💰 ${sub.cost_usd < 0.01 ? sub.cost_usd.toFixed(4) : sub.cost_usd.toFixed(3)}
                                </span>
                              )}
                              <span className="px-2 py-0.5 rounded bg-bg-tertiary text-text-secondary">
                                🔧 {sub.tool_calls?.length ?? 0} tool calls
                              </span>
                              <span className="px-2 py-0.5 rounded bg-bg-tertiary text-text-secondary">
                                📋 {sub.steps?.length ?? 0} steps
                              </span>
                            </div>
                          </div>

                          {/* Full Untruncated Subagent Prompt */}
                          <div>
                            <div className="text-[0.65rem] font-mono uppercase tracking-wider text-accent-cyan mb-1">
                              Full Subagent Task Prompt (Untruncated, {formatCharsAndTokens(sub.task_prompt?.length ?? 0)}):
                            </div>
                            <pre className="p-3.5 rounded-xl bg-bg-primary/90 border border-border-subtle text-text-primary font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">
                              {sub.task_prompt}
                            </pre>
                          </div>

                          {/* Subagent Natural-Language Reasoning Steps */}
                          {thinkingSteps.length > 0 && (
                            <div className="space-y-2">
                              <div className="text-[0.65rem] font-mono uppercase tracking-wider text-amber-300/90">
                                Subagent Reasoning ({thinkingSteps.length}):
                              </div>
                              {thinkingSteps.map((step, stepIdx) => {
                                const stepData = (step.data ?? {}) as Record<string, unknown>;
                                const thoughtText =
                                  typeof stepData.thinking === "string"
                                    ? stepData.thinking
                                    : step.message;
                                const stepLlmCallId =
                                  typeof stepData.llm_call_id === "string" && stepData.llm_call_id.trim()
                                    ? stepData.llm_call_id.trim()
                                    : null;
                                const shortLlmId = stepLlmCallId ? stepLlmCallId.replace(/^llm_/i, "") : null;
                                return (
                                  <div
                                    key={step.id ?? stepIdx}
                                    className="p-3.5 rounded-xl bg-amber-500/5 border border-amber-500/20 text-text-primary text-xs space-y-2"
                                  >
                                    {(step.id || shortLlmId) && (
                                      <div className="flex items-center justify-end gap-1.5 font-mono text-[0.62rem] text-text-muted">
                                        {shortLlmId && (
                                          <span
                                            className="px-1.5 py-0.5 rounded bg-accent-violet/10 border border-accent-violet/30 text-purple-300"
                                            title={`LLM Call ID: ${stepLlmCallId}`}
                                          >
                                            llm:{shortLlmId}
                                          </span>
                                        )}
                                        {step.id && (
                                          <span
                                            className="px-1.5 py-0.5 rounded bg-bg-tertiary/70 border border-border-subtle text-text-muted"
                                            title={`Event ID: ${step.id}`}
                                          >
                                            evt:{step.id}
                                          </span>
                                        )}
                                      </div>
                                    )}
                                    <MarkdownMessage content={thoughtText} />
                                  </div>
                                );
                              })}
                            </div>
                          )}

                          {/* Tool Invocations inside this Subagent */}
                          {sub.tool_calls && sub.tool_calls.length > 0 && (
                            <div>
                              <div className="text-[0.65rem] font-mono uppercase tracking-wider text-text-muted mb-1.5">
                                Tools Executed ({sub.tool_calls.length}):
                              </div>
                              <div className="space-y-2">
                                {sub.tool_calls.map((tc, tcIdx) => (
                                  <div
                                    key={tc.call_id ?? tcIdx}
                                    className="rounded-lg bg-bg-primary/80 border border-border-subtle p-3 space-y-2 text-xs"
                                  >
                                    <div className="flex items-center justify-between font-mono text-[0.72rem] flex-wrap gap-1">
                                      <div className="inline-flex items-baseline gap-0.5 flex-wrap min-w-0">
                                        <span className="font-bold text-accent-cyan">
                                          🔧 {tc.tool}
                                        </span>
                                        <span className="text-text-muted">(</span>
                                        {tc.args && Object.keys(tc.args).length > 0 ? (
                                          Object.entries(tc.args).map(([k, v], i, arr) => (
                                            <span key={k} className="inline-flex items-baseline">
                                              <span className="text-cyan-300/80 font-medium">{k}</span>
                                              <span className="text-text-muted">=</span>
                                              <span className="text-text-primary" title={typeof v === "string" ? v : JSON.stringify(v, null, 2)}>
                                                {formatHeaderArgValue(v)}
                                              </span>
                                              {i < arr.length - 1 && <span className="text-text-muted mr-1.5">,</span>}
                                            </span>
                                          ))
                                        ) : null}
                                        <span className="text-text-muted">)</span>
                                      </div>
                                      <div className="flex items-center gap-2 shrink-0">
                                        {tc.call_id && (
                                          <span
                                            className="px-1.5 py-0.5 rounded bg-bg-tertiary/70 border border-border-subtle text-text-muted text-[0.62rem]"
                                            title={`Call ID: ${tc.call_id}`}
                                          >
                                            #{formatShortCallId(tc.call_id)}
                                          </span>
                                        )}
                                        {tc.timestamp && (
                                          <span className="text-text-muted text-[0.65rem]">
                                            {new Date(tc.timestamp).toLocaleTimeString()}
                                          </span>
                                        )}
                                      </div>
                                    </div>
                                    {tc.args && Object.keys(tc.args).length > 0 && (
                                      <div>
                                        <div className="text-[0.62rem] font-mono uppercase tracking-wider text-text-muted mb-0.5">
                                          Arguments:
                                        </div>
                                        <pre className="p-2 rounded bg-bg-secondary text-text-secondary font-mono text-[0.7rem] whitespace-pre-wrap break-words">
                                          {JSON.stringify(tc.args, null, 2)}
                                        </pre>
                                      </div>
                                    )}
                                    {tc.result && (
                                      <div>
                                        <div className="text-[0.62rem] font-mono uppercase tracking-wider text-emerald-400 mb-0.5">
                                          Output ({formatCharsAndTokens(tc.result.length)}):
                                        </div>
                                        <pre className="p-2 rounded bg-bg-secondary text-text-primary font-mono text-[0.7rem] whitespace-pre-wrap break-words max-h-48 overflow-y-auto">
                                          {tc.result}
                                        </pre>
                                      </div>
                                    )}
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}

                          {/* Final Synthesis Returned by Subagent */}
                          {sub.final_response && (
                            <div>
                              <div className="text-[0.65rem] font-mono uppercase tracking-wider text-emerald-400 mb-1">
                                Synthesis Returned to Orchestrator ({formatCharsAndTokens(sub.final_response.length)}):
                              </div>
                              <div className="p-4 rounded-xl bg-bg-primary/90 border border-emerald-500/30 text-text-primary text-xs">
                                <MarkdownMessage content={sub.final_response} />
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              )}

              {/* Tab 3: Chronological Step-by-Step Trace */}
              {activeTab === "steps" && (
                <div className="max-w-6xl mx-auto space-y-2">
                  <AgentGraphView
                    events={activeSnapshot.trace_events || []}
                    isLive={false}
                  />
                </div>
              )}

              {/* Tab 4: Prompt and Final Output */}
              {activeTab === "io" && (
                <div className="max-w-4xl mx-auto space-y-6">
                  <div>
                    <h3 className="text-xs font-bold uppercase tracking-wider text-accent-cyan mb-2">
                      Input Prompt (Full Untruncated User Query)
                    </h3>
                    <div className="p-4 rounded-xl bg-accent-cyan/10 border border-accent-cyan/20 text-text-primary text-sm whitespace-pre-wrap leading-relaxed">
                      {activeSnapshot.input_query}
                    </div>
                  </div>

                  <div>
                    <h3 className="text-xs font-bold uppercase tracking-wider text-purple-300 mb-2">
                      Assistant Markdown Response
                    </h3>
                    <div className="glass-card p-6 text-sm text-text-primary leading-relaxed">
                      <MarkdownMessage content={activeSnapshot.output_response} />
                    </div>
                  </div>
                </div>
              )}

              {/* Tab 5: Raw JSON Snapshot */}
              {activeTab === "json" && (
                <div className="max-w-6xl mx-auto">
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-xs font-mono text-text-muted uppercase tracking-wider">
                      Full JSON Document ({JSON.stringify(activeSnapshot).length.toLocaleString()} bytes)
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        navigator.clipboard.writeText(JSON.stringify(activeSnapshot, null, 2));
                      }}
                      className="text-xs px-3 py-1 rounded-md bg-bg-tertiary text-accent-cyan hover:bg-bg-tertiary/80 transition-colors"
                    >
                      Copy JSON
                    </button>
                  </div>
                  <pre className="p-4 rounded-xl bg-bg-secondary/90 border border-border-subtle text-text-primary font-mono text-[0.72rem] leading-relaxed whitespace-pre-wrap break-words overflow-x-auto">
                    {JSON.stringify(activeSnapshot, null, 2)}
                  </pre>
                </div>
              )}
            </div>

            <button
              type="button"
              onClick={scrollToTop}
              aria-label="Scroll back to top of audit"
              title="Back to top"
              className="fixed md:absolute bottom-5 right-6 z-20 inline-flex items-center gap-1.5 px-3 py-2 rounded-full bg-bg-secondary/95 border border-accent-cyan/40 text-accent-cyan hover:bg-accent-cyan/20 hover:border-accent-cyan shadow-[0_4px_20px_rgba(0,0,0,0.45)] backdrop-blur-md text-xs font-semibold transition-all cursor-pointer"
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
