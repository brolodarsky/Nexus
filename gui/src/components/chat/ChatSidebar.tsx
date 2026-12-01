"use client";

/**
 * ChatSidebar.tsx — Collapsible conversation history menu for the Nexus Chat interface.
 * Renders either a compact 14-unit icon rail or a full resizable drawer with the shared model selector dropdown,
 * nested branch tree views, and per-row kebab menus for copying Conversation / Thread IDs.
 */

// memo: Isolates the conversation history sidebar from re-rendering during keystroke updates in the composer
import { useState, useRef, useEffect, useMemo, memo } from "react";
import type { Conversation, ModelOption } from "@/lib/api";
import ModelSelectorDropdown from "./ModelSelectorDropdown";
import {
  CHAT_SIDEBAR_WIDTH_KEY,
  DEFAULT_CHAT_SIDEBAR_WIDTH,
  MIN_CHAT_SIDEBAR_WIDTH,
  MAX_CHAT_SIDEBAR_WIDTH,
  DRAFT_NEW_KEY,
  copyTextToClipboard,
  formatShortId,
} from "./types";

// ChatSidebarProps: defines data and callbacks required by the conversation history sidebar
// - conversations: array of active (non-archived) Conversation records fetched from SQLite chats.db
// - archivedConversations: array of soft-archived Conversation records segregated from the main list
// - activeConvId: UUID of the currently selected conversation thread (or null for a fresh draft)
// - isCollapsed: boolean controlling whether the desktop sidebar renders as a slim rail (w-14) or full drawer (w-64)
// - isMobileOpen: optional boolean controlling whether the mobile (< 768px) slide-over overlay drawer is open
// - modelOptions: available LLM tiers returned by GET /api/agents/models
// - selectedModelTier: currently selected model tier ID ("strong", "medium", "low")
// - drafts: optional dictionary mapping conversation IDs (and DRAFT_NEW_KEY) to unsubmitted prompt drafts
// - activeRunConvIds: optional array of conversation UUIDs currently executing an agent turn in the background
// - sidebarView: active tab controlling whether the sidebar displays "active" or "archived" threads
// - onChangeSidebarView: callback switching between "active" and "archived" sidebar views
// - onToggleCollapse: callback invoked to expand or collapse the desktop conversation history panel
// - onCloseMobile: optional callback invoked to close the mobile slide-over drawer
// - onSelectConversation: callback invoked when the user clicks a conversation row
// - onSelectModelTier: callback updating and persisting the shared selected model tier
// - onNewChat: callback to start a blank conversation
// - onArchiveConversation: optional callback to soft-archive a conversation row
// - onUnarchiveConversation: optional callback to restore an archived conversation row
// - onDeleteConversation: optional callback to permanently delete a conversation row
export interface ChatSidebarProps {
  conversations: Conversation[];
  archivedConversations?: Conversation[];
  activeConvId: string | null;
  isCollapsed: boolean;
  isMobileOpen?: boolean;
  modelOptions: ModelOption[];
  selectedModelTier: string;
  drafts?: Record<string, string>;
  activeRunConvIds?: string[];
  sidebarView?: "active" | "archived";
  onChangeSidebarView?: (view: "active" | "archived") => void;
  onToggleCollapse: (collapsed: boolean) => void;
  onCloseMobile?: () => void;
  onSelectConversation: (id: string) => void;
  onSelectModelTier: (tierId: string) => void;
  onNewChat: () => void;
  onArchiveConversation?: (id: string) => Promise<void> | void;
  onUnarchiveConversation?: (id: string) => Promise<void> | void;
  onDeleteConversation?: (id: string) => Promise<void> | void;
}

/**
 * Parses an ISO-8601 timestamp string into Unix epoch milliseconds for numeric recency comparisons.
 * - iso: Optional ISO timestamp string (e.g., `last_updated` or `created_at` from SQLite `chats.db`).
 * - Returns 0 when missing or malformed (`!Number.isFinite`) so invalid rows sink safely to the bottom.
 */
function parseTimestampMs(iso?: string | null): number {
  if (!iso) return 0;
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? ms : 0;
}

const ChatSidebar = memo(function ChatSidebar({
  conversations,
  archivedConversations = [],
  activeConvId,
  isCollapsed,
  isMobileOpen = false,
  modelOptions,
  selectedModelTier,
  drafts,
  activeRunConvIds,
  sidebarView = "active",
  onChangeSidebarView,
  onToggleCollapse,
  onCloseMobile,
  onSelectConversation,
  onSelectModelTier,
  onNewChat,
  onArchiveConversation,
  onUnarchiveConversation,
  onDeleteConversation,
}: ChatSidebarProps) {
  // collapsedParentIds: tracks which parent conversation UUIDs have their child branch trees collapsed in the sidebar
  const [collapsedParentIds, setCollapsedParentIds] = useState<Record<string, boolean>>({});
  // activeRunSet: O(1) lookup set of conversation UUIDs currently executing in the background
  const activeRunSet = useMemo(() => new Set(activeRunConvIds ?? []), [activeRunConvIds]);
  // Segregate displayed threads between Active and Archived lists without mutating parent arrays
  const visibleConversations =
    sidebarView === "archived" ? archivedConversations : conversations;

  // Sort a shallow copy descending by `last_updated` (or `archived_at` when viewing Archived) so the collapsed rail
  // always reflects true recency even before a background server refresh completes
  const sortedConversations = useMemo(() => {
    return [...visibleConversations].sort(
      (a, b) =>
        parseTimestampMs(
          sidebarView === "archived"
            ? b.archived_at || b.last_updated || b.created_at
            : b.last_updated || b.created_at
        ) -
        parseTimestampMs(
          sidebarView === "archived"
            ? a.archived_at || a.last_updated || a.created_at
            : a.last_updated || a.created_at
        )
    );
  }, [visibleConversations, sidebarView]);

  // Flattens `sortedConversations` into a depth-annotated tree list so child branches render nested beneath
  // their parent, while bubbling every parent cluster (and sorting sibling branches) by subtree max recency
  const treeRows = useMemo(() => {
    const idSet = new Set(sortedConversations.map((c) => c.id));
    // Map<string, Conversation[]> groups direct child branches under their `parent_conversation_id`
    const childrenMap = new Map<string, Conversation[]>();
    const roots: Conversation[] = [];

    for (const c of sortedConversations) {
      if (c.parent_conversation_id && idSet.has(c.parent_conversation_id)) {
        const list = childrenMap.get(c.parent_conversation_id) ?? [];
        list.push(c);
        childrenMap.set(c.parent_conversation_id, list);
      } else {
        roots.push(c);
      }
    }

    // Memoization cache mapping conversation UUID -> max epoch ms across the node and all of its descendants
    const subtreeMaxMs = new Map<string, number>();

    // Recursively computes max `last_updated` across a conversation's subtree; `visiting` (`Set<string>`) guards against cycles
    const getSubtreeMaxMs = (conv: Conversation, visiting: Set<string>): number => {
      const cached = subtreeMaxMs.get(conv.id);
      if (cached !== undefined) return cached;
      // Fallback to own timestamp if a cycle is encountered so recursion always terminates
      if (visiting.has(conv.id)) return parseTimestampMs(conv.last_updated || conv.created_at);

      visiting.add(conv.id);
      let maxMs = parseTimestampMs(conv.last_updated || conv.created_at);
      const kids = childrenMap.get(conv.id) ?? [];
      for (const child of kids) {
        const childMax = getSubtreeMaxMs(child, visiting);
        if (childMax > maxMs) maxMs = childMax;
      }
      visiting.delete(conv.id);

      subtreeMaxMs.set(conv.id, maxMs);
      return maxMs;
    };

    const visiting = new Set<string>();
    for (const conv of sortedConversations) {
      getSubtreeMaxMs(conv, visiting);
    }

    // Comparator sorting descending by subtree max recency, breaking ties by each node's own timestamp
    const bySubtreeRecencyDesc = (a: Conversation, b: Conversation): number => {
      const diff = (subtreeMaxMs.get(b.id) ?? 0) - (subtreeMaxMs.get(a.id) ?? 0);
      if (diff !== 0) return diff;
      return (
        parseTimestampMs(b.last_updated || b.created_at) -
        parseTimestampMs(a.last_updated || a.created_at)
      );
    };

    // Bubble root threads whose child branches were updated more recently, and sort sibling branches the same way
    roots.sort(bySubtreeRecencyDesc);
    for (const kids of childrenMap.values()) {
      kids.sort(bySubtreeRecencyDesc);
    }

    const result: Array<{ conv: Conversation; depth: number; childCount: number; isBranchCollapsed: boolean }> = [];
    const visit = (node: Conversation, depth: number) => {
      const kids = childrenMap.get(node.id) ?? [];
      const isBranchCollapsed = Boolean(collapsedParentIds[node.id]);
      result.push({ conv: node, depth, childCount: kids.length, isBranchCollapsed });
      if (!isBranchCollapsed) {
        // Render child branches in descending subtree-recency order beneath the parent
        for (const child of kids) {
          visit(child, depth + 1);
        }
      }
    };

    for (const root of roots) {
      visit(root, 0);
    }
    return result;
  }, [sortedConversations, collapsedParentIds]);

  const toggleParentBranches = (parentId: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setCollapsedParentIds((prev) => ({ ...prev, [parentId]: !prev[parentId] }));
  };

  // sidebarWidth: custom width in pixels for the expanded conversation sidebar drawer
  const [sidebarWidth, setSidebarWidth] = useState<number>(DEFAULT_CHAT_SIDEBAR_WIDTH);
  // isResizing: boolean flag tracking whether the user is actively dragging the right border handle
  const [isResizing, setIsResizing] = useState<boolean>(false);
  // openMenuTarget: tracks which conversation row's kebab popover is open and in which drawer instance (desktop vs mobile)
  // Why scope by `isMobile`: desktop `<aside>` stays mounted (via `hidden md:flex`) while mobile overlay is open, so scoping prevents ref collisions
  const [openMenuTarget, setOpenMenuTarget] = useState<{ convId: string; isMobile: boolean } | null>(null);
  // copiedKey: transient ID token key (e.g. `conv:<uuid>` or `parent:<uuid>`) currently showing "Copied!" feedback
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  // sidebarRef: DOM reference to the aside element to compute accurate relative mouse drag coordinates
  const sidebarRef = useRef<HTMLElement>(null);
  // menuContainerRef: DOM reference to the currently open row kebab container for outside-click detection
  const menuContainerRef = useRef<HTMLDivElement>(null);
  // copyTimerRef: timeout handle for resetting transient "Copied!" feedback
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Clear pending copy confirmation timer on unmount
  useEffect(() => {
    return () => {
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  // Dismiss any open sidebar row kebab menu when clicking outside or pressing Escape
  useEffect(() => {
    if (!openMenuTarget) return;
    const handleClickOutside = (e: MouseEvent) => {
      if (menuContainerRef.current && !menuContainerRef.current.contains(e.target as Node)) {
        setOpenMenuTarget(null);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpenMenuTarget(null);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [openMenuTarget]);

  // Copies a sidebar conversation, thread, or parent UUID and flashes transient "Copied!" state
  // - copyIdKey: unique key identifying which menu item triggered the copy (so sibling items stay neutral)
  // - idValue: full raw UUID string written to clipboard
  const handleCopyRowId = async (copyIdKey: string, idValue: string) => {
    const copied = await copyTextToClipboard(idValue);
    if (!copied) return;
    setCopiedKey(copyIdKey);
    if (copyTimerRef.current) {
      clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = setTimeout(() => {
      setCopiedKey(null);
      copyTimerRef.current = null;
    }, 1500);
  };

  // Restore persisted sidebar width from localStorage on mount (survives tab switches and reloads)
  useEffect(() => {
    try {
      const saved = localStorage.getItem(CHAT_SIDEBAR_WIDTH_KEY);
      if (saved) {
        const parsed = parseInt(saved, 10);
        if (!isNaN(parsed) && parsed >= MIN_CHAT_SIDEBAR_WIDTH && parsed <= MAX_CHAT_SIDEBAR_WIDTH) {
          setSidebarWidth(parsed);
        }
      }
    } catch {
      // Gracefully ignore storage quota / access errors in private browsing contexts
    }
  }, []);

  // Handle pointer down on the resize handle: initiates dragging and binds global window pointer listeners
  const handleResizeStart = (e: React.PointerEvent) => {
    e.preventDefault();
    setIsResizing(true);

    const handlePointerMove = (moveEvent: PointerEvent) => {
      if (!sidebarRef.current) return;
      // getBoundingClientRect().left gives the exact screen coordinate where the sidebar starts,
      // correctly accounting for the main global Nexus navigation rail to the left of the page
      const rect = sidebarRef.current.getBoundingClientRect();
      const newWidth = moveEvent.clientX - rect.left;
      const maxAllowed = Math.min(MAX_CHAT_SIDEBAR_WIDTH, window.innerWidth - 320);
      const clamped = Math.max(MIN_CHAT_SIDEBAR_WIDTH, Math.min(maxAllowed, newWidth));
      setSidebarWidth(clamped);
    };

    const handlePointerUp = (upEvent: PointerEvent) => {
      setIsResizing(false);
      window.removeEventListener("pointermove", handlePointerMove);
      window.removeEventListener("pointerup", handlePointerUp);

      if (sidebarRef.current) {
        const rect = sidebarRef.current.getBoundingClientRect();
        const newWidth = upEvent.clientX - rect.left;
        const maxAllowed = Math.min(MAX_CHAT_SIDEBAR_WIDTH, window.innerWidth - 320);
        const clamped = Math.max(MIN_CHAT_SIDEBAR_WIDTH, Math.min(maxAllowed, newWidth));
        try {
          localStorage.setItem(CHAT_SIDEBAR_WIDTH_KEY, String(clamped));
        } catch {
          // Gracefully ignore storage quota / access errors in private browsing contexts
        }
      }
    };

    window.addEventListener("pointermove", handlePointerMove);
    window.addEventListener("pointerup", handlePointerUp);
  };

  // Reset sidebar width to default on double-clicking the resize handle
  const handleResetWidth = () => {
    setSidebarWidth(DEFAULT_CHAT_SIDEBAR_WIDTH);
    try {
      localStorage.setItem(CHAT_SIDEBAR_WIDTH_KEY, String(DEFAULT_CHAT_SIDEBAR_WIDTH));
    } catch {
      // Gracefully ignore storage quota / access errors
    }
  };

  // Prevent text selection and maintain col-resize cursor on document body during active dragging
  useEffect(() => {
    if (isResizing) {
      document.body.style.userSelect = "none";
      document.body.style.cursor = "col-resize";
      return () => {
        document.body.style.userSelect = "";
        document.body.style.cursor = "";
      };
    }
  }, [isResizing]);

  const hasNewChatDraft = Boolean(drafts?.[DRAFT_NEW_KEY]?.trim());

  // Helper to render the expanded drawer body (shared between desktop expanded `<aside>` and mobile slide-over overlay)
  // - isMobileDrawer: boolean indicating whether the drawer is rendered inside the mobile (< 768px) overlay
  const renderExpandedContent = (isMobileDrawer: boolean) => (
    <>
      <div className="p-4 border-b border-border-subtle space-y-2">
        <div className="flex items-center gap-2">
          <button
            onClick={() => {
              onNewChat();
              if (isMobileDrawer) onCloseMobile?.();
            }}
            className="flex-1 flex items-center justify-center gap-2 py-2 px-4 rounded-xl bg-accent-cyan/10 text-accent-cyan hover:bg-accent-cyan/20 transition-colors text-sm font-medium"
          >
            <span className="text-lg">+</span>
            <span>New Chat</span>
            {hasNewChatDraft && (
              <span
                className="text-[0.62rem] px-1.5 py-0.5 rounded bg-accent-cyan/15 text-accent-cyan font-mono border border-accent-cyan/30 uppercase tracking-wider font-semibold"
                title="Unsubmitted new chat draft saved"
              >
                Draft
              </span>
            )}
          </button>
          {isMobileDrawer ? (
            <button
              onClick={() => onCloseMobile?.()}
              className="p-2 rounded-lg text-text-muted hover:text-text-primary hover:bg-bg-tertiary transition-colors shrink-0"
              title="Close conversations drawer"
              aria-label="Close conversations drawer"
            >
              ✕
            </button>
          ) : (
            <button
              onClick={() => onToggleCollapse(true)}
              className="p-2 rounded-lg text-text-muted hover:text-text-primary hover:bg-bg-tertiary transition-colors shrink-0"
              title="Collapse"
              aria-label="Collapse chat history menu"
            >
              <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M11 19l-7-7 7-7m8 14l-7-7 7-7" />
              </svg>
            </button>
          )}
        </div>

        {/* Shared Model Selector Dropdown (same component & lifted state as ChatInputBar) */}
        <ModelSelectorDropdown
          modelOptions={modelOptions}
          selectedModelTier={selectedModelTier}
          placement="down"
          fullWidth
          onSelect={onSelectModelTier}
        />

        {/* Segregated Active / Archived conversation filter tabs */}
        {onChangeSidebarView && (
          <div
            role="tablist"
            aria-label="Conversation view filter"
            className="grid grid-cols-2 gap-1 p-1 rounded-xl bg-bg-primary/60 border border-border-subtle"
          >
            <button
              type="button"
              role="tab"
              aria-selected={sidebarView === "active"}
              onClick={() => onChangeSidebarView("active")}
              className={`px-2 py-1 rounded-lg text-xs font-medium transition-colors flex items-center justify-center gap-1.5 cursor-pointer ${
                sidebarView === "active"
                  ? "bg-bg-tertiary text-text-primary shadow-xs"
                  : "text-text-muted hover:text-text-secondary"
              }`}
            >
              <span>Active</span>
              <span className="text-[0.65rem] font-mono text-text-muted">
                {conversations.length}
              </span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={sidebarView === "archived"}
              onClick={() => onChangeSidebarView("archived")}
              className={`px-2 py-1 rounded-lg text-xs font-medium transition-colors flex items-center justify-center gap-1.5 cursor-pointer ${
                sidebarView === "archived"
                  ? "bg-amber-500/15 text-amber-300 border border-amber-500/30 shadow-xs"
                  : "text-text-muted hover:text-text-secondary"
              }`}
            >
              <span>Archived</span>
              <span className="text-[0.65rem] font-mono opacity-80">
                {archivedConversations.length}
              </span>
            </button>
          </div>
        )}
      </div>

      <div className="flex-1 overflow-y-auto p-2 space-y-1">
        {treeRows.length === 0 && (
          <div className="px-3 py-8 text-center text-xs text-text-muted">
            {sidebarView === "archived"
              ? "No archived conversations yet."
              : "No active conversations yet."}
          </div>
        )}
        {treeRows.map(({ conv, depth, childCount, isBranchCollapsed }, idx) => {
          const hasDraft = Boolean(drafts?.[conv.id]?.trim());
          const isRunning = activeRunSet.has(conv.id);
          const isChildBranch = Boolean(conv.parent_conversation_id);
          const isRowMenuOpen =
            openMenuTarget?.convId === conv.id && openMenuTarget.isMobile === isMobileDrawer;
          // Open upward on bottom-most rows when the list is long enough to scroll so the popover stays visible
          const openUpward = treeRows.length >= 6 && idx >= treeRows.length - 2;
          const primaryCopyKey = `conv:${conv.id}`;
          const parentCopyKey = `parent:${conv.id}`;
          const isPrimaryCopied = copiedKey === primaryCopyKey;
          const isParentCopied = copiedKey === parentCopyKey;

          return (
            <div
              key={conv.id}
              style={depth > 0 ? { marginLeft: `${Math.min(depth * 14, 42)}px` } : undefined}
              onClick={() => {
                onSelectConversation(conv.id);
                if (isMobileDrawer) onCloseMobile?.();
              }}
              className={`group relative flex items-center px-3 py-2 rounded-lg cursor-pointer text-sm transition-colors ${
                isRowMenuOpen ? "z-30 " : ""
              }${
                depth > 0 ? "border-l-2 border-emerald-500/30 pl-2.5 text-xs " : ""
              }${
                activeConvId === conv.id
                  ? "bg-bg-tertiary text-text-primary"
                  : "text-text-secondary hover:bg-bg-tertiary/50"
              }`}
              title={`${conv.title}${isRunning ? " (Agent running)" : ""}${conv.merged_at ? " (Merged to parent)" : ""}${hasDraft ? " (Draft saved)" : ""}`}
            >
              {/* Conversation title: overflow-hidden lives here (not on the outer row) so row kebab popovers are never clipped */}
              <div className="flex-1 min-w-0 pr-1 flex flex-col justify-center overflow-hidden">
                <div className="flex items-center gap-1.5 min-w-0">
                  {childCount > 0 && (
                    <button
                      type="button"
                      onClick={(e) => toggleParentBranches(conv.id, e)}
                      title={isBranchCollapsed ? `Expand ${childCount} branch(es)` : `Collapse ${childCount} branch(es)`}
                      className="shrink-0 text-[0.65rem] text-emerald-400 hover:text-emerald-300 font-mono px-0.5 rounded hover:bg-bg-primary/60"
                    >
                      {isBranchCollapsed ? `▸${childCount}` : "▾"}
                    </button>
                  )}
                  {isRunning && (
                    <span
                      className="w-2 h-2 rounded-full bg-accent-cyan animate-pulse shrink-0"
                      title="Agent executing in background"
                    />
                  )}
                  <span className="truncate font-medium">{conv.title}</span>
                  {conv.merged_at && (
                    <span
                      className="shrink-0 text-[0.6rem] px-1 py-0.2 rounded bg-emerald-500/15 text-emerald-300 font-mono border border-emerald-500/30"
                      title="Distilled & merged into parent conversation"
                    >
                      ✓
                    </span>
                  )}
                  {hasDraft && (
                    <span
                      className="shrink-0 text-[0.62rem] px-1.5 py-0.5 rounded bg-accent-cyan/15 text-accent-cyan font-mono border border-accent-cyan/30 uppercase tracking-wider font-semibold"
                      title="Unsubmitted draft saved"
                    >
                      Draft
                    </span>
                  )}
                </div>
              </div>

              {/* Right-aligned kebab menu: stops row click propagation so inspecting/copying IDs never switches threads */}
              <div
                ref={isRowMenuOpen ? menuContainerRef : undefined}
                className="relative shrink-0 ml-1"
                onClick={(e) => e.stopPropagation()}
              >
                <button
                  type="button"
                  onClick={() =>
                    setOpenMenuTarget((prev) =>
                      prev?.convId === conv.id && prev.isMobile === isMobileDrawer
                        ? null
                        : { convId: conv.id, isMobile: isMobileDrawer }
                    )
                  }
                  title="Thread options & IDs"
                  aria-label="Thread options & IDs"
                  aria-haspopup="menu"
                  aria-expanded={isRowMenuOpen}
                  className={`p-1 rounded-md transition-all flex items-center justify-center ${
                    isRowMenuOpen
                      ? "opacity-100 bg-bg-primary/80 text-text-primary border border-border-subtle"
                      : `${
                          isMobileDrawer
                            ? "opacity-100"
                            : "opacity-0 group-hover:opacity-100 focus:opacity-100"
                        } text-text-muted hover:text-text-primary hover:bg-bg-primary/60`
                  }`}
                >
                  <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="currentColor">
                    <circle cx="12" cy="5" r="2" />
                    <circle cx="12" cy="12" r="2" />
                    <circle cx="12" cy="19" r="2" />
                  </svg>
                </button>

                {isRowMenuOpen && (
                  <div
                    role="menu"
                    aria-orientation="vertical"
                    className={`absolute right-0 ${
                      openUpward ? "bottom-full mb-1" : "top-full mt-1"
                    } w-56 rounded-xl bg-bg-secondary/95 backdrop-blur-md border border-border-subtle shadow-xl p-1 z-50 animate-in fade-in zoom-in-95 duration-100`}
                  >
                    {/* Archive / Unarchive action */}
                    {(conv.archived_at ? onUnarchiveConversation : onArchiveConversation) && (
                      <>
                        <button
                          type="button"
                          role="menuitem"
                          disabled={!conv.archived_at && isRunning}
                          onClick={() => {
                            if (!conv.archived_at && isRunning) return;
                            setOpenMenuTarget(null);
                            if (conv.archived_at) {
                              void onUnarchiveConversation?.(conv.id);
                            } else {
                              void onArchiveConversation?.(conv.id);
                            }
                          }}
                          title={
                            !conv.archived_at && isRunning
                              ? "Wait for the active run to finish before archiving"
                              : conv.archived_at
                                ? "Restore conversation to Active sidebar"
                                : "Move conversation to Archived view without losing history"
                          }
                          className={`w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium transition-colors text-left ${
                            !conv.archived_at && isRunning
                              ? "text-text-muted/60 cursor-not-allowed"
                              : conv.archived_at
                                ? "text-emerald-300 hover:bg-emerald-500/10"
                                : "text-text-secondary hover:text-amber-300 hover:bg-amber-500/10"
                          }`}
                        >
                          <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                            <path strokeLinecap="round" strokeLinejoin="round" d="M21 8v13H3V8M1 3h22v5H1zM10 12h4" />
                          </svg>
                          <span>{conv.archived_at ? "Unarchive" : "Archive"}</span>
                        </button>
                        <div className="my-1 border-t border-border-subtle" />
                      </>
                    )}

                    {/* Primary ID copy action: Thread ID for branched child conversations, Conv ID for root conversations */}
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => void handleCopyRowId(primaryCopyKey, conv.id)}
                      title={`Click to copy ${isChildBranch ? "Thread" : "Conversation"} ID: ${conv.id}`}
                      className={`w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium transition-colors text-left ${
                        isPrimaryCopied
                          ? "text-emerald-300 bg-emerald-500/10"
                          : "text-text-secondary hover:text-text-primary hover:bg-bg-tertiary"
                      }`}
                    >
                      {isPrimaryCopied ? (
                        <span className="w-3.5 text-center shrink-0 font-bold">✓</span>
                      ) : (
                        <svg className="w-3.5 h-3.5 text-text-muted shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                          <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
                          <path strokeLinecap="round" strokeLinejoin="round" d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1" />
                        </svg>
                      )}
                      <span className="truncate">
                        {isPrimaryCopied ? (
                          <>
                            Copied! (<span className="font-mono">{formatShortId(conv.id)}</span>)
                          </>
                        ) : (
                          <>
                            {isChildBranch ? "Thread ID:" : "Conv ID:"}{" "}
                            <span className="font-mono text-text-primary">{formatShortId(conv.id)}</span>
                          </>
                        )}
                      </span>
                    </button>

                    {/* Parent Conversation ID copy action for child branches */}
                    {conv.parent_conversation_id && (
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => void handleCopyRowId(parentCopyKey, conv.parent_conversation_id!)}
                        title={`Click to copy Parent Conversation ID: ${conv.parent_conversation_id}`}
                        className={`w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium transition-colors text-left ${
                          isParentCopied
                            ? "text-emerald-300 bg-emerald-500/10"
                            : "text-text-secondary hover:text-text-primary hover:bg-bg-tertiary"
                        }`}
                      >
                        {isParentCopied ? (
                          <span className="w-3.5 text-center shrink-0 font-bold">✓</span>
                        ) : (
                          <svg className="w-3.5 h-3.5 text-text-muted shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                            <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
                            <path strokeLinecap="round" strokeLinejoin="round" d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1" />
                          </svg>
                        )}
                        <span className="truncate">
                          {isParentCopied ? (
                            <>
                              Copied! (<span className="font-mono">{formatShortId(conv.parent_conversation_id)}</span>)
                            </>
                          ) : (
                            <>
                              Parent ID:{" "}
                              <span className="font-mono text-text-primary">
                                {formatShortId(conv.parent_conversation_id)}
                              </span>
                            </>
                          )}
                        </span>
                      </button>
                    )}

                    {/* Permanent Delete action (separated from Archive & IDs) */}
                    {onDeleteConversation && (
                      <>
                        <div className="my-1 border-t border-border-subtle" />
                        <button
                          type="button"
                          role="menuitem"
                          onClick={() => {
                            setOpenMenuTarget(null);
                            if (
                              window.confirm(
                                "Permanently delete this conversation? Use Archive to hide it without losing history."
                              )
                            ) {
                              void onDeleteConversation(conv.id);
                            }
                          }}
                          className="w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium text-red-400 hover:text-red-300 hover:bg-red-500/10 transition-colors text-left"
                        >
                          <svg className="w-3.5 h-3.5 text-red-400 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                            <path strokeLinecap="round" strokeLinejoin="round" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                          </svg>
                          <span>Delete</span>
                        </button>
                      </>
                    )}
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </>
  );

  return (
    <>
      {/* ── Desktop Persistent Conversation Sidebar (`md:` and up) ───────── */}
      {isCollapsed ? (
        // Collapsed Rail: Slim column with expand button, new chat icon, and conversation switcher
        <aside
          className="hidden md:flex w-14 border-r border-border-subtle bg-bg-secondary flex-col items-center py-4 shrink-0 transition-all duration-300 ease-in-out select-none"
          aria-label="Collapsed Conversations Menu"
        >
          <button
            onClick={() => onToggleCollapse(false)}
            className="p-2 rounded-lg text-text-muted hover:text-accent-cyan hover:bg-bg-tertiary transition-colors flex items-center justify-center"
            title="Expand"
            aria-label="Expand chat history menu"
          >
            <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M13 5l7 7-7 7M5 5l7 7-7 7" />
            </svg>
          </button>

          {/* Compact New Chat Action */}
          <button
            onClick={() => onNewChat()}
            className="relative mt-3 w-9 h-9 rounded-xl bg-accent-cyan/10 text-accent-cyan hover:bg-accent-cyan/20 transition-colors flex items-center justify-center text-lg font-bold"
            title={`Start New Chat${hasNewChatDraft ? " (Draft saved)" : ""}`}
            aria-label="Start New Chat"
          >
            +
            {hasNewChatDraft && (
              <span className="absolute top-1 right-1 w-2 h-2 rounded-full bg-accent-cyan border border-bg-secondary" />
            )}
          </button>

          {/* Compact Active / Archived view switcher in collapsed rail */}
          {onChangeSidebarView && (
            <button
              type="button"
              onClick={() =>
                onChangeSidebarView(sidebarView === "archived" ? "active" : "archived")
              }
              title={
                sidebarView === "archived"
                  ? `Viewing Archived (${archivedConversations.length}) — click to view Active (${conversations.length})`
                  : `View Archived (${archivedConversations.length})`
              }
              aria-label={
                sidebarView === "archived"
                  ? "Switch to active conversations"
                  : "Switch to archived conversations"
              }
              className={`relative mt-2 w-9 h-9 rounded-xl flex items-center justify-center transition-colors ${
                sidebarView === "archived"
                  ? "bg-amber-500/20 text-amber-300 border border-amber-500/40"
                  : "text-text-muted hover:text-amber-300 hover:bg-bg-tertiary"
              }`}
            >
              <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M21 8v13H3V8M1 3h22v5H1zM10 12h4" />
              </svg>
              {archivedConversations.length > 0 && sidebarView !== "archived" && (
                <span className="absolute top-1 right-1 w-1.5 h-1.5 rounded-full bg-amber-400" />
              )}
            </button>
          )}

          {/* Conversation history icons for fast switching (pure recency order) */}
          <div className="mt-4 flex-1 overflow-y-auto space-y-1.5 w-full px-2 flex flex-col items-center">
            {sortedConversations.map((conv) => {
              const hasDraft = Boolean(drafts?.[conv.id]?.trim());
              const isRunning = activeRunSet.has(conv.id);
              return (
                <button
                  key={conv.id}
                  onClick={() => onSelectConversation(conv.id)}
                  className={`relative w-9 h-9 rounded-lg flex items-center justify-center text-xs transition-all ${activeConvId === conv.id
                    ? "bg-accent-cyan/20 text-accent-cyan border border-accent-cyan/40 shadow-[0_0_10px_rgba(56,189,248,0.15)] font-bold"
                    : "text-text-muted hover:text-text-primary hover:bg-bg-tertiary"
                    }`}
                  title={`${conv.title}${isRunning ? " (Agent running)" : ""}${hasDraft ? " (Draft saved)" : ""}`}
                >
                  💬
                  {isRunning ? (
                    <span className="absolute top-1 right-1 w-2 h-2 rounded-full bg-accent-cyan animate-pulse border border-bg-secondary" />
                  ) : hasDraft ? (
                    <span className="absolute top-1 right-1 w-2 h-2 rounded-full bg-accent-cyan border border-bg-secondary" />
                  ) : null}
                </button>
              );
            })}
          </div>
        </aside>
      ) : (
        // Expanded Conversation Menu: Full titles, model preset buttons, resizable border handle, and delete actions
        <aside
          ref={sidebarRef}
          style={{ width: `${sidebarWidth}px` }}
          className={`hidden md:flex relative border-r border-border-subtle bg-bg-secondary flex-col shrink-0 ${
            isResizing ? "select-none transition-none" : "transition-[width] duration-300 ease-in-out"
          }`}
          aria-label="Conversations Menu"
        >
          {/* Draggable Resize Handle: Sits along the right border to allow smooth mouse dragging */}
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize conversations menu"
            tabIndex={0}
            onPointerDown={handleResizeStart}
            onDoubleClick={handleResetWidth}
            className={`absolute top-0 -right-1 w-2 h-full cursor-col-resize z-20 transition-colors ${
              isResizing ? "bg-accent-cyan" : "hover:bg-accent-cyan/60 active:bg-accent-cyan"
            }`}
            title="Drag to resize sidebar (double-click to reset width)"
          />
          {renderExpandedContent(false)}
        </aside>
      )}

      {/* ── Mobile Slide-Over Overlay Drawer (`< 768px` / `md:hidden`) ─────── */}
      {isMobileOpen && (
        <div className="md:hidden fixed inset-0 bottom-16 z-40 flex">
          {/* Translucent Backdrop: Tapping anywhere outside the drawer closes it */}
          <div
            className="fixed inset-0 bottom-16 bg-black/60 backdrop-blur-xs"
            onClick={() => onCloseMobile?.()}
            aria-hidden="true"
          />
          <aside
            className="relative z-10 w-72 max-w-[85vw] h-full border-r border-border-subtle bg-bg-secondary flex flex-col shadow-2xl"
            aria-label="Mobile Conversations Drawer"
          >
            {renderExpandedContent(true)}
          </aside>
        </div>
      )}
    </>
  );
});

export default ChatSidebar;

