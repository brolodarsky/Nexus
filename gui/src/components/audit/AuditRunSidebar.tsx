"use client";

/**
 * AuditRunSidebar.tsx — Conversations-only, infinite-scroll lazy-loaded sidebar for `/audit`.
 *
 * Displays every conversation/thread stored in `chats.db` (live chat threads, historical/deleted
 * UUID threads, and standalone MCP/CLI sessions) without truncating at a fixed client-side run cap.
 * Individual runs belonging to the selected conversation render chronologically in the main panel.
 */

import { useEffect, useRef } from "react";
import type { AuditConversationSummary } from "@/lib/api";
import ColumnResizeHandle, { type UseResizableColumnResult } from "@/components/ColumnResizeHandle";
import { formatShortId } from "@/components/chat";
import InfoHelpTip from "@/components/audit/InfoHelpTip";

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

function StatusDot({ item }: { item: AuditConversationSummary }) {
  if (item.has_running) {
    return <span className="w-1.5 h-1.5 rounded-full bg-accent-cyan animate-pulse shrink-0" title="Has running turn" />;
  }
  if (item.has_error) {
    return <span className="w-1.5 h-1.5 rounded-full bg-rose-400 shrink-0" title="Contains run error" />;
  }
  if (item.has_interrupted) {
    return <span className="w-1.5 h-1.5 rounded-full bg-amber-400 shrink-0" title="Contains interrupted run" />;
  }
  return <span className="w-1.5 h-1.5 rounded-full bg-emerald-400/70 shrink-0" title="Completed cleanly" />;
}

export interface AuditRunSidebarProps {
  conversations: AuditConversationSummary[];
  totalCount: number;
  emptyHiddenCount: number;
  hasMore: boolean;
  loading: boolean;
  loadingMore: boolean;
  error: string | null;
  selectedThreadKey: string | null;
  onSelectThread: (threadKey: string) => void;
  searchQuery: string;
  onSearchChange: (value: string) => void;
  hideEmpty: boolean;
  onToggleHideEmpty: () => void;
  onLoadMore: () => void;
  resize: UseResizableColumnResult;
}

export default function AuditRunSidebar({
  conversations,
  totalCount,
  emptyHiddenCount,
  hasMore,
  loading,
  loadingMore,
  error,
  selectedThreadKey,
  onSelectThread,
  searchQuery,
  onSearchChange,
  hideEmpty,
  onToggleHideEmpty,
  onLoadMore,
  resize,
}: AuditRunSidebarProps) {
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const sentinelRef = useRef<HTMLDivElement | null>(null);

  // Automatically fetch the next page of conversations as the user scrolls near the bottom
  useEffect(() => {
    const sentinel = sentinelRef.current;
    const root = scrollContainerRef.current;
    if (!sentinel || !hasMore || loading || loadingMore) return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          onLoadMore();
        }
      },
      { root, rootMargin: "240px" }
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasMore, loading, loadingMore, onLoadMore, conversations.length]);

  const remainingCount = Math.max(0, totalCount - conversations.length);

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
        ariaLabel="Resize Audit Log conversations list"
      />

      {/* ── Sidebar Header ── */}
      <div className="p-3.5 border-b border-border-subtle space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <h1 className="text-sm font-bold text-text-primary tracking-tight">
              Audit Log
            </h1>
            <InfoHelpTip
              title="All Conversations (Lazy-Loaded)"
              summary="Groups every recorded run in SQLite chats.db into its parent conversation thread. Selecting a thread displays all of its runs chronologically in the main panel."
              bullets={[
                "Scroll down to auto-load older threads across the entire database (no 29-thread cap).",
                "Search queries the backend directly across titles, prompts, run IDs, and UUIDs.",
                "Standalone MCP/CLI/eval runs appear with a source tag (MCP, CLI, etc.).",
              ]}
            />
          </div>
          <span className="text-[0.64rem] font-mono text-text-muted tabular-nums">
            {totalCount > conversations.length
              ? `${conversations.length} / ${totalCount}`
              : `${totalCount} convos`}
          </span>
        </div>

        {/* Server-side search input */}
        <div className="relative">
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Search all conversations, queries, or IDs..."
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

        {/* Hide-empty utility bar */}
        <div className="flex items-center justify-between gap-2 text-[0.62rem] font-mono text-text-muted">
          <span className="truncate">Ordered newest activity first</span>
          {emptyHiddenCount > 0 && (
            <div className="flex items-center gap-1 shrink-0">
              <button
                type="button"
                onClick={onToggleHideEmpty}
                className={`px-1.5 py-0.5 rounded border transition-colors cursor-pointer ${
                  hideEmpty
                    ? "border-border-subtle bg-bg-primary/50 text-text-muted hover:text-text-primary"
                    : "border-amber-500/40 bg-amber-500/10 text-amber-200"
                }`}
              >
                {hideEmpty ? `${emptyHiddenCount} empty hidden` : "Showing empty"}
              </button>
              <InfoHelpTip
                title="Empty Interrupted Stubs"
                summary="Hides 0-tool interrupted runs with empty queries (usually left behind when the backend reloads mid-boot) so thread run counts stay accurate."
              />
            </div>
          )}
        </div>
      </div>

      {/* ── Scrollable Conversations Feed ── */}
      <div ref={scrollContainerRef} className="flex-1 overflow-y-auto p-2 space-y-1.5">
        {error && (
          <div className="p-2.5 rounded-lg bg-rose-500/10 border border-rose-500/30 text-rose-200 text-xs">
            {error}
          </div>
        )}

        {loading ? (
          <div className="space-y-2 p-1">
            {[...Array(7)].map((_, i) => (
              <div key={i} className="rounded-xl bg-bg-tertiary/40 p-3 h-14 animate-pulse" />
            ))}
          </div>
        ) : conversations.length === 0 ? (
          <div className="text-center py-12 px-4 text-xs text-text-muted">
            No matching conversations found.
          </div>
        ) : (
          <>
            {conversations.map((conv) => {
              const isSelected = conv.thread_key === selectedThreadKey;
              const costStr = formatCost(conv.total_cost_usd);
              const showSource = conv.source && conv.source !== "chat";
              const shortKey = conv.conversation_id
                ? formatShortId(conv.conversation_id)
                : conv.thread_key.startsWith("run:")
                  ? `#${conv.thread_key.slice(4)}`
                  : formatShortId(conv.thread_key);

              return (
                <button
                  key={conv.thread_key}
                  type="button"
                  onClick={() => onSelectThread(conv.thread_key)}
                  className={`w-full text-left p-2.5 rounded-xl border transition-colors cursor-pointer space-y-1 ${
                    isSelected
                      ? "bg-bg-tertiary/80 border-accent-cyan/50 shadow-[0_0_12px_rgba(56,189,248,0.08)]"
                      : "bg-bg-tertiary/25 border-border-subtle/50 hover:bg-bg-tertiary/50"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-start gap-2 min-w-0 flex-1">
                      <span className="mt-1.5">
                        <StatusDot item={conv} />
                      </span>
                      <span
                        className="text-xs font-medium text-text-primary line-clamp-2 leading-snug"
                        title={conv.title}
                      >
                        {conv.title}
                      </span>
                    </div>
                    <span className="text-[0.6rem] text-text-muted shrink-0 mt-0.5">
                      {formatShortDate(conv.latest_timestamp)}
                    </span>
                  </div>

                  <div className="flex items-center gap-2 pl-3.5 text-[0.62rem] font-mono text-text-muted flex-wrap">
                    {showSource && (
                      <span className="px-1 py-0.2 rounded bg-bg-primary/70 text-text-secondary uppercase">
                        {conv.source}
                      </span>
                    )}
                    <span className={conv.runs_count > 1 ? "text-text-secondary font-medium" : ""}>
                      {conv.runs_count} run{conv.runs_count === 1 ? "" : "s"}
                    </span>
                    <span className="opacity-70">{shortKey}</span>
                    {costStr && <span className="text-text-secondary">{costStr}</span>}
                    {conv.total_subagents_count > 0 && (
                      <span>{conv.total_subagents_count} sub</span>
                    )}
                  </div>
                </button>
              );
            })}

            {/* Infinite-scroll sentinel & explicit fallback Load More control */}
            <div ref={sentinelRef} className="pt-1 pb-2 flex items-center justify-center">
              {loadingMore ? (
                <div className="text-[0.68rem] font-mono text-text-muted py-2 animate-pulse">
                  Loading more conversations…
                </div>
              ) : hasMore ? (
                <button
                  type="button"
                  onClick={onLoadMore}
                  className="w-full py-2 rounded-lg border border-border-subtle/70 bg-bg-primary/50 text-[0.68rem] font-mono text-text-secondary hover:text-text-primary hover:border-accent-cyan/40 transition-colors cursor-pointer"
                >
                  Load more ({remainingCount} remaining)
                </button>
              ) : totalCount > 0 ? (
                <div className="text-[0.64rem] font-mono text-text-muted/70 py-1">
                  All {totalCount} conversations loaded
                </div>
              ) : null}
            </div>
          </>
        )}
      </div>
    </aside>
  );
}
