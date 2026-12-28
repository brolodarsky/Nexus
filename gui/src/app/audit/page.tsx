"use client";

/**
 * page.tsx (`/audit`) — Calm, 4-tab Storyline-first Agent Audit Log Cockpit.
 *
 * Separates human comprehension from low-level wire debugging:
 *   1. `Timeline` (default): merged phases, 1-line actions, inline relay baton strips & `Telemetry: Off | On`.
 *   2. `Browser Replay`: Playwright-style Set-of-Mark screenshot DVR.
 *   3. `Prompt & Output`: full user query, staged HITL artifact links, findings & final answer.
 *   4. `Wire Trace & Topology`: uncut wire steps, DAG topology graph, subagent cards & raw JSON export.
 *
 * Supports `?run=<run_id>`, `?conv=<conversation_id>`, and `?tab=timeline|browser|io|raw` deep links.
 */

import { useEffect, useState, useMemo, useDeferredValue, useRef, useCallback } from "react";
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
import { extractBrowserAuditTimeline } from "@/lib/browserAudit";
import {
  buildAuditStoryline,
  getOutcomeStatusBadgeClass,
} from "@/lib/auditStoryline";
import { copyTextToClipboard } from "@/components/chat";
import { formatShortCallId } from "@/lib/traceToolPairing";
import { getAgentRuns, getAgentRun } from "@/lib/api";
import type { RunSummary, RunSnapshot } from "@/lib/api";

// ── Tab Navigation Keys (4 Distinct Jobs — Zero Duplication) ─────────────────
type AuditTab = "timeline" | "browser" | "io" | "raw";
type RawSubView = "steps" | "topology" | "subagents" | "json";

export default function AuditPage() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [activeSnapshot, setActiveSnapshot] = useState<RunSnapshot | null>(null);
  const [activeTab, setActiveTab] = useState<AuditTab>("timeline");
  const [rawSubView, setRawSubView] = useState<RawSubView>("steps");
  const [expandAllRawSteps, setExpandAllRawSteps] = useState<boolean>(false);
  const [rawExpandVersion, setRawExpandVersion] = useState<number>(0);

  const [searchQuery, setSearchQuery] = useState<string>("");
  const deferredSearchQuery = useDeferredValue(searchQuery);
  const [loadingList, setLoadingList] = useState<boolean>(true);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [copiedAuditKey, setCopiedAuditKey] = useState<"run" | "conv" | "json" | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const contentScrollRef = useRef<HTMLDivElement>(null);

  // Drag-resizable left ledger sidebar persisted in `localStorage`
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
    };
  }, []);

  const handleCopy = useCallback(async (target: "run" | "conv" | "json", value: string) => {
    const copied = await copyTextToClipboard(value);
    if (!copied) return;
    setCopiedAuditKey(target);
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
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

  // Load recent runs + honor `?run=`, `?conv=`, and `?tab=` URL parameters (kept inside useEffect for static pre-rendering)
  useEffect(() => {
    let urlRunId: string | null = null;
    let urlConvId: string | null = null;
    let urlTab: AuditTab | null = null;

    try {
      const params = new URLSearchParams(window.location.search);
      const rawRun = params.get("run")?.trim().replace(/^#/, "");
      const rawConv = params.get("conv")?.trim();
      const rawTab = params.get("tab")?.trim().toLowerCase();
      if (rawRun) urlRunId = rawRun;
      if (rawConv) urlConvId = rawConv;
      if (rawTab === "timeline" || rawTab === "browser" || rawTab === "io" || rawTab === "raw") {
        urlTab = rawTab;
      }
    } catch {
      // Ignore URL parsing errors
    }

    if (urlTab) {
      queueMicrotask(() => setActiveTab(urlTab!));
    }

    async function loadRuns() {
      try {
        setLoadingList(true);
        const recent = await getAgentRuns(80);
        let merged = recent;

        // If deep-linked by conversation UUID, ensure that thread's runs are loaded even if older than the top 80
        let convMatches: RunSummary[] = [];
        if (urlConvId) {
          convMatches = await getAgentRuns(40, { conversationId: urlConvId });
          const seen = new Set(recent.map((r) => r.run_id));
          merged = [...convMatches.filter((r) => !seen.has(r.run_id)), ...recent];
        }
        setRuns(merged);

        if (urlRunId) {
          setSelectedRunId(urlRunId);
        } else if (convMatches.length > 0) {
          setSelectedRunId(convMatches[0].run_id);
        } else if (merged.length > 0) {
          // Prefer the first non-empty run on initial land so users don't open onto a 0-tool crash stub
          const firstSubstantive =
            merged.find(
              (r) =>
                !(
                  r.status === "interrupted" &&
                  (!r.input_query || !r.input_query.trim()) &&
                  (r.tool_calls_count ?? 0) === 0
                )
            ) ?? merged[0];
          setSelectedRunId(firstSubstantive.run_id);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load run logs");
      } finally {
        setLoadingList(false);
      }
    }
    void loadRuns();
  }, []);

  // Fetch full untruncated run snapshot whenever selectedRunId changes
  useEffect(() => {
    if (!selectedRunId) {
      queueMicrotask(() => setActiveSnapshot(null));
      return;
    }
    let cancelled = false;
    async function loadRunDetail(id: string) {
      try {
        setLoadingDetail(true);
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
    void loadRunDetail(selectedRunId);
    return () => {
      cancelled = true;
    };
  }, [selectedRunId]);

  const filteredRuns = useMemo(() => {
    if (!deferredSearchQuery.trim()) return runs;
    const q = deferredSearchQuery.toLowerCase();
    return runs.filter(
      (r) =>
        r.run_id.toLowerCase().includes(q) ||
        r.conversation_title?.toLowerCase().includes(q) ||
        r.input_query?.toLowerCase().includes(q) ||
        r.agent_name?.toLowerCase().includes(q) ||
        r.conversation_id?.toLowerCase().includes(q) ||
        r.thread_id?.toLowerCase().includes(q)
    );
  }, [runs, deferredSearchQuery]);

  const browserTimeline = useMemo(
    () => extractBrowserAuditTimeline(activeSnapshot?.trace_events || []),
    [activeSnapshot]
  );

  // Storyline digest drives the truthful header status badge, HITL artifacts, and findings summary
  const storyline = useMemo(
    () =>
      buildAuditStoryline(activeSnapshot?.trace_events || [], {
        runStatus: activeSnapshot?.status,
        latencySeconds: activeSnapshot?.latency_seconds,
      }),
    [activeSnapshot]
  );

  const tokenMetrics = useMemo(() => {
    if (!activeSnapshot) return null;
    const u = (activeSnapshot.metadata?.token_usage ?? {}) as Record<string, number>;
    const input = u.input_tokens ?? 0;
    const output = u.output_tokens ?? 0;
    const cached = u.cached_tokens ?? 0;
    const cacheHitPct = input > 0 ? Math.round((cached / input) * 100) : 0;
    const costUsd =
      typeof activeSnapshot.cost_usd === "number"
        ? activeSnapshot.cost_usd
        : typeof (activeSnapshot.metadata as Record<string, unknown> | undefined)?.cost_usd === "number"
          ? ((activeSnapshot.metadata as Record<string, unknown>).cost_usd as number)
          : typeof u.cost_usd === "number"
            ? u.cost_usd
            : null;
    const savingsUsd = typeof u.cache_savings_usd === "number" ? u.cache_savings_usd : null;
    return { input, output, cached, cacheHitPct, costUsd, savingsUsd };
  }, [activeSnapshot]);

  const detailConvId =
    activeSnapshot?.conversation_id ||
    (activeSnapshot?.thread_id && activeSnapshot.thread_id !== "unspecified"
      ? activeSnapshot.thread_id
      : null);

  return (
    <div className="flex flex-col md:flex-row min-h-[calc(100dvh-4rem)] md:h-full md:max-h-screen">
      {/* ── Left Resizable Sidebar: Conversations / All Runs ── */}
      <AuditRunSidebar
        runs={filteredRuns}
        selectedRunId={selectedRunId}
        onSelectRun={setSelectedRunId}
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        loading={loadingList}
        error={error}
        resize={auditResize}
      />

      {/* ── Main Inspection Surface ── */}
      <main className="flex-1 flex flex-col min-w-0 min-h-[55vh] md:max-h-screen bg-bg-primary">
        {loadingDetail && !activeSnapshot ? (
          <div className="flex-1 flex items-center justify-center text-xs text-text-muted animate-pulse p-8">
            Loading run snapshot #{selectedRunId}...
          </div>
        ) : !activeSnapshot ? (
          <div className="flex-1 flex flex-col items-center justify-center text-center p-8 text-text-muted space-y-2">
            <p className="text-sm text-text-secondary">
              Select a conversation or run from the sidebar to inspect its execution sequence.
            </p>
          </div>
        ) : (
          <div className="flex-1 flex flex-col min-h-0 relative">
            {/* ── Calm Run Header ── */}
            <header className="px-4 md:px-7 py-3.5 border-b border-border-subtle bg-bg-secondary/35 shrink-0 space-y-2.5">
              <div className="flex items-start justify-between gap-4 flex-wrap">
                <div className="min-w-0 space-y-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h2 className="text-base font-bold text-text-primary truncate max-w-2xl">
                      {activeSnapshot.conversation_title?.trim() ||
                        activeSnapshot.input_query?.trim().slice(0, 80) ||
                        `Run #${activeSnapshot.run_id}`}
                    </h2>
                    <span
                      className={`text-[0.65rem] font-mono px-2 py-0.5 rounded-full border ${getOutcomeStatusBadgeClass(
                        storyline.digest.rootStatus
                      )}`}
                    >
                      {storyline.digest.rootStatusLabel}
                    </span>
                    {activeSnapshot.source && activeSnapshot.source !== "chat" && (
                      <span className="text-[0.62rem] font-mono px-1.5 py-0.5 rounded bg-bg-tertiary border border-border-subtle text-text-secondary uppercase">
                        {activeSnapshot.source}
                      </span>
                    )}
                  </div>

                  <div className="text-[0.7rem] text-text-muted font-mono flex items-center gap-2 flex-wrap">
                    <button
                      type="button"
                      onClick={() => void handleCopy("run", activeSnapshot.run_id)}
                      title={`Click to copy Run ID: ${activeSnapshot.run_id}`}
                      className="text-text-secondary hover:text-accent-cyan cursor-pointer"
                    >
                      {copiedAuditKey === "run" ? `Copied #${activeSnapshot.run_id}` : `#${activeSnapshot.run_id}`}
                    </button>
                    <span>·</span>
                    <span>{new Date(activeSnapshot.timestamp).toLocaleString()}</span>
                    {detailConvId && (
                      <>
                        <span>·</span>
                        <button
                          type="button"
                          onClick={() => void handleCopy("conv", detailConvId)}
                          title={`Click to copy Conversation ID: ${detailConvId}`}
                          className="hover:text-accent-cyan cursor-pointer"
                        >
                          {copiedAuditKey === "conv"
                            ? "Copied Conv ID"
                            : `Conv ${detailConvId.slice(0, 8)}…`}
                        </button>
                      </>
                    )}
                  </div>
                </div>

                {/* Compact neutral KPI strip + Open in Chat */}
                <div className="flex items-center gap-2 flex-wrap font-mono text-[0.7rem]">
                  <div className="px-2.5 py-1 rounded-lg bg-bg-primary/60 border border-border-subtle text-text-secondary">
                    {activeSnapshot.latency_seconds != null
                      ? `${activeSnapshot.latency_seconds}s`
                      : storyline.digest.totalDurationLabel || "—"}
                  </div>
                  {tokenMetrics?.costUsd != null && (
                    <div
                      className="px-2.5 py-1 rounded-lg bg-bg-primary/60 border border-border-subtle text-text-primary"
                      title={
                        tokenMetrics.savingsUsd
                          ? `Prompt cache saved $${tokenMetrics.savingsUsd.toFixed(3)}`
                          : undefined
                      }
                    >
                      ${tokenMetrics.costUsd < 0.01 ? tokenMetrics.costUsd.toFixed(4) : tokenMetrics.costUsd.toFixed(3)}
                      {tokenMetrics.savingsUsd != null && tokenMetrics.savingsUsd > 0 && (
                        <span className="text-emerald-400/90 ml-1">
                          (saved ${tokenMetrics.savingsUsd.toFixed(3)})
                        </span>
                      )}
                    </div>
                  )}
                  {tokenMetrics && tokenMetrics.input > 0 && (
                    <div className="px-2.5 py-1 rounded-lg bg-bg-primary/60 border border-border-subtle text-text-muted">
                      {tokenMetrics.input.toLocaleString()} in ({tokenMetrics.cacheHitPct}% cached) · {tokenMetrics.output.toLocaleString()} out
                    </div>
                  )}
                  {detailConvId && (
                    <Link
                      href={`/chat?conv=${encodeURIComponent(detailConvId)}`}
                      className="px-2.5 py-1 rounded-lg border border-border-subtle bg-bg-tertiary/70 text-text-secondary hover:text-accent-cyan hover:border-accent-cyan/40 transition-colors"
                    >
                      Open in Chat ↗
                    </Link>
                  )}
                </div>
              </div>

              {/* ── 4 Distinct Tabs ── */}
              <div className="flex items-center gap-1 pt-2 border-t border-border-subtle/50 text-xs overflow-x-auto">
                <button
                  type="button"
                  onClick={() => setActiveTab("timeline")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors shrink-0 cursor-pointer ${
                    activeTab === "timeline"
                      ? "bg-bg-tertiary text-text-primary border border-border-subtle"
                      : "text-text-muted hover:text-text-primary hover:bg-bg-tertiary/40"
                  }`}
                >
                  Timeline
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab("browser")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors shrink-0 cursor-pointer flex items-center gap-1.5 ${
                    activeTab === "browser"
                      ? "bg-bg-tertiary text-text-primary border border-border-subtle"
                      : "text-text-muted hover:text-text-primary hover:bg-bg-tertiary/40"
                  }`}
                >
                  <span>Browser Replay</span>
                  <span className="font-mono text-[0.65rem] text-text-muted">
                    ({browserTimeline.steps.length})
                  </span>
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab("io")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors shrink-0 cursor-pointer ${
                    activeTab === "io"
                      ? "bg-bg-tertiary text-text-primary border border-border-subtle"
                      : "text-text-muted hover:text-text-primary hover:bg-bg-tertiary/40"
                  }`}
                >
                  Prompt &amp; Output
                </button>

                <button
                  type="button"
                  onClick={() => setActiveTab("raw")}
                  className={`px-3 py-1.5 rounded-lg font-medium transition-colors shrink-0 cursor-pointer flex items-center gap-1.5 ${
                    activeTab === "raw"
                      ? "bg-bg-tertiary text-text-primary border border-border-subtle"
                      : "text-text-muted hover:text-text-primary hover:bg-bg-tertiary/40"
                  }`}
                >
                  <span>Wire Trace &amp; Topology</span>
                  <span className="font-mono text-[0.65rem] text-text-muted">
                    ({activeSnapshot.trace_events?.length ?? 0})
                  </span>
                </button>
              </div>
            </header>

            {/* ── Tab Content Body ── */}
            <div ref={contentScrollRef} className="flex-1 overflow-y-auto px-4 md:px-7 py-5">
              {/* Tab 1: Storyline Timeline (Default) */}
              {activeTab === "timeline" && (
                <div className="max-w-5xl mx-auto">
                  <AuditStoryTimeline
                    events={activeSnapshot.trace_events || []}
                    runStatus={activeSnapshot.status}
                    latencySeconds={activeSnapshot.latency_seconds}
                    browserStepsCount={browserTimeline.steps.length}
                    onOpenBrowserReplay={() => setActiveTab("browser")}
                  />
                </div>
              )}

              {/* Tab 2: Interactive Visual Browser Replay DVR */}
              {activeTab === "browser" && <BrowserAuditReplay timeline={browserTimeline} />}

              {/* Tab 3: Prompt, Staged Artifacts, Findings & Output */}
              {activeTab === "io" && (
                <div className="max-w-4xl mx-auto space-y-5">
                  <div>
                    <h3 className="text-[0.68rem] font-mono uppercase tracking-wider text-text-muted mb-2">
                      Input Prompt
                    </h3>
                    <div className="p-4 rounded-xl bg-bg-secondary/60 border border-border-subtle text-text-primary text-sm whitespace-pre-wrap leading-relaxed">
                      {activeSnapshot.input_query || "(empty query)"}
                    </div>
                  </div>

                  {storyline.hitlArtifacts.length > 0 && (
                    <div className="space-y-2">
                      <h3 className="text-[0.68rem] font-mono uppercase tracking-wider text-text-muted">
                        Staged HITL Artifacts ({storyline.hitlArtifacts.length})
                      </h3>
                      <div className="flex flex-wrap gap-2">
                        {storyline.hitlArtifacts.map((art) => (
                          <Link
                            key={art.transactionId}
                            href="/hitl"
                            className="px-3 py-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20 text-xs font-mono transition-colors"
                          >
                            #{art.transactionId} · {art.title} ↗
                          </Link>
                        ))}
                      </div>
                    </div>
                  )}

                  {storyline.findings.length > 0 && (
                    <div className="space-y-2">
                      <h3 className="text-[0.68rem] font-mono uppercase tracking-wider text-text-muted">
                        Recorded Browser Findings ({storyline.findings.length})
                      </h3>
                      <div className="space-y-2">
                        {storyline.findings.map((f, i) => (
                          <div
                            key={`${f.title}-${i}`}
                            className="rounded-xl border border-border-subtle bg-bg-secondary/50 p-3.5 space-y-1"
                          >
                            <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                              <span>{f.title}</span>
                              <span className="font-mono text-[0.65rem] text-text-muted">{f.legLabel}</span>
                            </div>
                            <p className="text-xs text-text-secondary whitespace-pre-wrap">{f.content}</p>
                            {f.sourceUrl && (
                              <div className="text-[0.65rem] font-mono text-text-muted truncate">{f.sourceUrl}</div>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  <div>
                    <h3 className="text-[0.68rem] font-mono uppercase tracking-wider text-text-muted mb-2">
                      Assistant Response
                    </h3>
                    <div className="glass-card p-6 text-sm text-text-primary leading-relaxed">
                      <MarkdownMessage content={activeSnapshot.output_response || ""} />
                    </div>
                  </div>
                </div>
              )}

              {/* Tab 4: Lossless Wire Trace, Topology, Subagent Cards & Raw JSON */}
              {activeTab === "raw" && (
                <div className="max-w-6xl mx-auto space-y-4">
                  <div className="flex items-center justify-between gap-3 flex-wrap">
                    <div className="inline-flex rounded-lg bg-bg-secondary/80 p-0.5 border border-border-subtle text-xs">
                      {(
                        [
                          { id: "steps", label: `Wire Steps (${activeSnapshot.trace_events?.length ?? 0})` },
                          { id: "topology", label: "Topology Graph" },
                          { id: "subagents", label: `Subagent Cards (${activeSnapshot.subagents?.length ?? 0})` },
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
                        onClick={() => void handleCopy("json", JSON.stringify(activeSnapshot, null, 2))}
                        className="text-xs px-3 py-1 rounded-md border border-border-subtle bg-bg-tertiary text-text-primary hover:border-accent-cyan/40 cursor-pointer"
                      >
                        {copiedAuditKey === "json" ? "Copied JSON!" : "Copy JSON"}
                      </button>
                    )}
                  </div>

                  {rawSubView === "steps" && (
                    <TraceStepList
                      events={activeSnapshot.trace_events || []}
                      isLive={false}
                      forceExpanded={expandAllRawSteps}
                      expandVersion={rawExpandVersion}
                    />
                  )}

                  {rawSubView === "topology" && (
                    <AgentGraphView events={activeSnapshot.trace_events || []} isLive={false} />
                  )}

                  {rawSubView === "subagents" && (
                    <div className="space-y-4">
                      {!activeSnapshot.subagents || activeSnapshot.subagents.length === 0 ? (
                        <div className="rounded-xl border border-border-subtle bg-bg-secondary/40 p-8 text-center text-xs text-text-muted">
                          No subagents were spawned during this run.
                        </div>
                      ) : (
                        activeSnapshot.subagents.map((sub, idx) => {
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
                                    <span>
                                      ${sub.cost_usd < 0.01 ? sub.cost_usd.toFixed(4) : sub.cost_usd.toFixed(3)}
                                    </span>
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
                      {JSON.stringify(activeSnapshot, null, 2)}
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
