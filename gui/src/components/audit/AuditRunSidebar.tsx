"use client";

/**
 * AuditRunSidebar.tsx — Calm, conversation-grouped left ledger sidebar for `/audit`.
 *
 * Groups multi-turn runs under human conversation titles (`conversations.title`), hides noisy
 * 0-tool `(empty query)` interrupted runs behind an explicit opt-in toggle, and keeps `All Runs`
 * available for raw chronological inspection.
 */

import { useMemo, useState } from "react";
import type { RunSummary } from "@/lib/api";
import ColumnResizeHandle, { type UseResizableColumnResult } from "@/components/ColumnResizeHandle";
import { formatShortId } from "@/components/chat";

type SidebarMode = "conversations" | "runs";

interface ConversationGroup {
  key: string;
  conversationId: string | null;
  title: string;
  sourceLabel: string | null;
  latestTimestamp: string;
  totalCostUsd: number;
  runs: RunSummary[];
  hasError: boolean;
  hasInterrupted: boolean;
  hasRunning: boolean;
}

function isEmptyInterruptedRun(r: RunSummary): boolean {
  return (
    r.status === "interrupted" &&
    (!r.input_query || !r.input_query.trim()) &&
    (r.tool_calls_count ?? 0) === 0
  );
}

function formatShortDate(ts?: string | null): string {
  if (!ts) return "";
  return new Date(ts).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatCost(cost?: number | null): string | null {
  if (typeof cost !== "number" || cost <= 0) return null;
  return cost < 0.01 ? `$${cost.toFixed(4)}` : `$${cost.toFixed(3)}`;
}

function StatusDot({ status }: { status?: string | null }) {
  if (status === "running") {
    return <span className="w-1.5 h-1.5 rounded-full bg-accent-cyan animate-pulse shrink-0" title="Running" />;
  }
  if (status === "error") {
    return <span className="w-1.5 h-1.5 rounded-full bg-rose-400 shrink-0" title="Error" />;
  }
  if (status === "interrupted") {
    return <span className="w-1.5 h-1.5 rounded-full bg-amber-400 shrink-0" title="Interrupted" />;
  }
  return <span className="w-1.5 h-1.5 rounded-full bg-emerald-400/70 shrink-0" title="Completed" />;
}

export interface AuditRunSidebarProps {
  runs: RunSummary[];
  selectedRunId: string | null;
  onSelectRun: (runId: string) => void;
  searchQuery: string;
  onSearchChange: (value: string) => void;
  loading: boolean;
  error: string | null;
  resize: UseResizableColumnResult;
}

export default function AuditRunSidebar({
  runs,
  selectedRunId,
  onSelectRun,
  searchQuery,
  onSearchChange,
  loading,
  error,
  resize,
}: AuditRunSidebarProps) {
  const [mode, setMode] = useState<SidebarMode>("conversations");
  const [hideEmpty, setHideEmpty] = useState<boolean>(true);
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});

  const emptyCount = useMemo(() => runs.filter(isEmptyInterruptedRun).length, [runs]);

  const visibleRuns = useMemo(
    () => (hideEmpty ? runs.filter((r) => !isEmptyInterruptedRun(r)) : runs),
    [runs, hideEmpty]
  );

  const groups = useMemo<ConversationGroup[]>(() => {
    const map = new Map<string, ConversationGroup>();
    const ordered: ConversationGroup[] = [];

    for (const r of visibleRuns) {
      const convId =
        r.conversation_id || (r.thread_id && r.thread_id !== "unspecified" ? r.thread_id : null);
      const key = convId ? `conv:${convId}` : `run:${r.run_id}`;
      const existing = map.get(key);
      if (existing) {
        existing.runs.push(r);
        existing.totalCostUsd += typeof r.cost_usd === "number" ? r.cost_usd : 0;
        if (r.status === "error") existing.hasError = true;
        if (r.status === "interrupted") existing.hasInterrupted = true;
        if (r.status === "running") existing.hasRunning = true;
      } else {
        const title =
          r.conversation_title?.trim() ||
          r.input_query?.trim() ||
          `(empty query #${r.run_id})`;
        const sourceLabel =
          !convId && r.source && r.source !== "chat" ? r.source.toUpperCase() : null;
        const grp: ConversationGroup = {
          key,
          conversationId: convId,
          title,
          sourceLabel,
          latestTimestamp: r.timestamp,
          totalCostUsd: typeof r.cost_usd === "number" ? r.cost_usd : 0,
          runs: [r],
          hasError: r.status === "error",
          hasInterrupted: r.status === "interrupted",
          hasRunning: r.status === "running",
        };
        map.set(key, grp);
        ordered.push(grp);
      }
    }
    return ordered;
  }, [visibleRuns]);

  return (
    <aside
      style={resize.panelStyle}
      className={`relative w-full md:w-[var(--panel-width)] max-h-[38vh] md:max-h-none border-b md:border-b-0 md:border-r border-border-subtle bg-bg-secondary flex flex-col shrink-0 select-none ${
        resize.isResizing ? "transition-none" : "transition-[width] duration-200 ease-in-out"
      }`}
    >
      <ColumnResizeHandle
        resize={resize}
        minWidth={240}
        maxWidth={560}
        ariaLabel="Resize Audit Log run list"
      />

      <div className="p-3.5 border-b border-border-subtle space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <h1 className="text-sm font-bold text-text-primary tracking-tight">
            Audit Log
          </h1>
          <span className="text-[0.64rem] font-mono text-text-muted">
            {mode === "conversations" ? `${groups.length} threads` : `${visibleRuns.length} runs`}
          </span>
        </div>

        {/* Search input */}
        <div className="relative">
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Filter by title, query, run ID, or conv ID..."
            className="w-full text-base md:text-xs px-3 py-1.5 rounded-lg bg-bg-primary/70 border border-border-subtle text-text-primary placeholder:text-text-muted focus:outline-none focus:border-accent-cyan"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => onSearchChange("")}
              className="absolute right-2.5 top-1.5 text-xs text-text-muted hover:text-text-primary cursor-pointer"
              aria-label="Clear search"
            >
              ✕
            </button>
          )}
        </div>

        {/* Segmented mode switch + Hide empty toggle */}
        <div className="flex items-center justify-between gap-2">
          <div className="inline-flex rounded-lg bg-bg-primary/80 p-0.5 border border-border-subtle text-[0.65rem]">
            <button
              type="button"
              onClick={() => setMode("conversations")}
              className={`px-2 py-1 rounded-md font-medium transition-colors cursor-pointer ${
                mode === "conversations"
                  ? "bg-bg-tertiary text-text-primary"
                  : "text-text-muted hover:text-text-primary"
              }`}
            >
              Conversations
            </button>
            <button
              type="button"
              onClick={() => setMode("runs")}
              className={`px-2 py-1 rounded-md font-medium transition-colors cursor-pointer ${
                mode === "runs"
                  ? "bg-bg-tertiary text-text-primary"
                  : "text-text-muted hover:text-text-primary"
              }`}
            >
              All Runs
            </button>
          </div>

          {emptyCount > 0 && (
            <button
              type="button"
              onClick={() => setHideEmpty((p) => !p)}
              className="text-[0.62rem] font-mono text-text-muted hover:text-text-primary transition-colors cursor-pointer"
              title="Toggle 0-tool interrupted empty runs"
            >
              {hideEmpty ? `${emptyCount} empty hidden` : "Showing empty"}
            </button>
          )}
        </div>
      </div>

      {/* Scrollable List Body */}
      <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
        {error && (
          <div className="p-2.5 rounded-lg bg-rose-500/10 border border-rose-500/30 text-rose-200 text-xs">
            {error}
          </div>
        )}

        {loading ? (
          <div className="space-y-2 p-1">
            {[...Array(5)].map((_, i) => (
              <div key={i} className="rounded-xl bg-bg-tertiary/40 p-3 h-14 animate-pulse" />
            ))}
          </div>
        ) : visibleRuns.length === 0 ? (
          <div className="text-center py-12 px-4 text-xs text-text-muted">
            No matching runs found.
          </div>
        ) : mode === "conversations" ? (
          groups.map((grp) => {
            const containsSelected = grp.runs.some((r) => r.run_id === selectedRunId);
            const isMulti = grp.runs.length > 1;
            const isExpanded = Boolean(expandedGroups[grp.key]) || (isMulti && containsSelected);
            const costStr = formatCost(grp.totalCostUsd);
            const latestRun = grp.runs[0];
            const dotStatus = grp.hasRunning
              ? "running"
              : grp.hasError
                ? "error"
                : grp.hasInterrupted
                  ? "interrupted"
                  : "done";

            return (
              <div
                key={grp.key}
                className={`rounded-xl border transition-colors ${
                  containsSelected
                    ? "bg-bg-tertiary/75 border-accent-cyan/45"
                    : "bg-bg-tertiary/25 border-border-subtle/50 hover:bg-bg-tertiary/45"
                }`}
              >
                <button
                  type="button"
                  onClick={() => {
                    if (isMulti) {
                      setExpandedGroups((prev) => ({ ...prev, [grp.key]: !isExpanded }));
                    }
                    onSelectRun(latestRun.run_id);
                  }}
                  className="w-full text-left p-2.5 space-y-1 cursor-pointer"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-start gap-2 min-w-0 flex-1">
                      <span className="mt-1.5">
                        <StatusDot status={dotStatus} />
                      </span>
                      <span className="text-xs font-medium text-text-primary line-clamp-2 leading-snug">
                        {grp.title}
                      </span>
                    </div>
                    <span className="text-[0.6rem] text-text-muted shrink-0 mt-0.5">
                      {formatShortDate(grp.latestTimestamp)}
                    </span>
                  </div>

                  <div className="flex items-center gap-2 pl-3.5 text-[0.62rem] font-mono text-text-muted flex-wrap">
                    {grp.sourceLabel && (
                      <span className="px-1 py-0.2 rounded bg-bg-primary/70 text-text-secondary">
                        {grp.sourceLabel}
                      </span>
                    )}
                    {isMulti ? (
                      <span>{isExpanded ? "▾" : "▸"} {grp.runs.length} runs</span>
                    ) : (
                      <span>#{latestRun.run_id}</span>
                    )}
                    {grp.conversationId && !isMulti && (
                      <span className="opacity-70">{formatShortId(grp.conversationId)}</span>
                    )}
                    {costStr && <span className="text-text-secondary">{costStr}</span>}
                    {!isMulti && latestRun.latency_seconds != null && (
                      <span>{Math.round(latestRun.latency_seconds)}s</span>
                    )}
                    {!isMulti && latestRun.subagents_count ? (
                      <span>{latestRun.subagents_count} sub</span>
                    ) : null}
                  </div>
                </button>

                {isMulti && isExpanded && (
                  <div className="border-t border-border-subtle/40 px-2 pb-2 pt-1 space-y-1">
                    {grp.runs.map((r, idx) => {
                      const isSel = r.run_id === selectedRunId;
                      return (
                        <button
                          key={r.run_id}
                          type="button"
                          onClick={() => onSelectRun(r.run_id)}
                          className={`w-full text-left px-2 py-1.5 rounded-lg text-[0.68rem] transition-colors cursor-pointer flex items-center justify-between gap-2 ${
                            isSel
                              ? "bg-accent-cyan/15 text-text-primary border border-accent-cyan/35"
                              : "text-text-secondary hover:bg-bg-primary/50 hover:text-text-primary border border-transparent"
                          }`}
                        >
                          <div className="flex items-center gap-1.5 min-w-0">
                            <StatusDot status={r.status} />
                            <span className="truncate">
                              {r.input_query?.trim() || `(empty turn ${grp.runs.length - idx})`}
                            </span>
                          </div>
                          <span className="font-mono text-[0.6rem] text-text-muted shrink-0">
                            #{r.run_id.slice(0, 6)}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })
        ) : (
          visibleRuns.map((r) => {
            const isSelected = r.run_id === selectedRunId;
            const costStr = formatCost(r.cost_usd);
            return (
              <button
                key={r.run_id}
                type="button"
                onClick={() => onSelectRun(r.run_id)}
                className={`w-full text-left p-2.5 rounded-xl border transition-colors cursor-pointer space-y-1 ${
                  isSelected
                    ? "bg-bg-tertiary/75 border-accent-cyan/45"
                    : "bg-bg-tertiary/25 border-border-subtle/50 hover:bg-bg-tertiary/45"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <StatusDot status={r.status} />
                    <span className="font-mono text-[0.66rem] font-semibold text-text-primary">
                      #{r.run_id}
                    </span>
                    {r.status === "interrupted" && (
                      <span className="text-[0.58rem] font-mono text-amber-300">interrupted</span>
                    )}
                    {r.status === "error" && (
                      <span className="text-[0.58rem] font-mono text-rose-300">error</span>
                    )}
                  </div>
                  <span className="text-[0.6rem] text-text-muted shrink-0">
                    {formatShortDate(r.timestamp)}
                  </span>
                </div>
                <p className="text-xs text-text-secondary line-clamp-1">
                  {r.input_query?.trim() || r.conversation_title || "(empty query)"}
                </p>
                <div className="flex items-center gap-2 text-[0.62rem] font-mono text-text-muted flex-wrap">
                  {costStr && <span className="text-text-secondary">{costStr}</span>}
                  {r.latency_seconds != null && <span>{Math.round(r.latency_seconds)}s</span>}
                  <span>{r.tool_calls_count} tools</span>
                  {r.subagents_count ? <span>{r.subagents_count} sub</span> : null}
                </div>
              </button>
            );
          })
        )}
      </div>
    </aside>
  );
}
