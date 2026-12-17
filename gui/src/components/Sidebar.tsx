"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, useEffect, useCallback, useRef } from "react";
import ColumnResizeHandle, { useResizableColumn } from "@/components/ColumnResizeHandle";
import {
  getPendingHitl,
  HITL_QUEUE_UPDATED_EVENT,
  type HitlQueueUpdatedDetail,
} from "@/lib/api";
import { HITL_FOCUS_SYNC_THROTTLE_MS } from "@/lib/hitlQueueSync";

// NavItem interface: models the shape of global navigation destinations
// - label: user-facing text description of the route on desktop viewports
// - mobileLabel: compact single-word tab label rendered inside the mobile bottom navigation bar (< 768px)
// - href: Next.js routing path
// - icon: emoji or glyph rendered beside or above the label
// - disabled: flag indicating upcoming features not yet implemented
interface NavItem {
  label: string;
  mobileLabel: string;
  href: string;
  icon: string;
  disabled?: boolean;
}

const NAV_ITEMS: NavItem[] = [
  { label: "Home", mobileLabel: "Home", href: "/", icon: "📌" },
  { label: "Chat", mobileLabel: "Chat", href: "/chat", icon: "💬" },
  { label: "Brain Explorer", mobileLabel: "Vault", href: "/vault", icon: "🗂️" },
  { label: "Tools", mobileLabel: "Tools", href: "/tools", icon: "🛠️" },
  { label: "HITL Queue", mobileLabel: "HITL", href: "/hitl", icon: "🔒" },
  { label: "Audit Log", mobileLabel: "Audit", href: "/audit", icon: "📜" },
];

export default function Sidebar() {
  const pathname = usePathname();
  const isOnHitlPage = pathname === "/hitl";
  // isCollapsed state: controls whether the global sidebar displays as a full-width drawer (w-64) or a compact icon rail (w-[72px])
  const [isCollapsed, setIsCollapsed] = useState(false);
  // pendingHitlCount: live count of uncommitted transactions awaiting review in `/hitl`
  const [pendingHitlCount, setPendingHitlCount] = useState<number>(0);
  // Throttles bursty focus/visibilitychange/online events when polling off the `/hitl` route
  const lastFocusSyncAtRef = useRef<number>(0);
  // Persisted drag-resizable desktop navigation column width (`nexus_sidebar_width` in localStorage)
  const sidebarResize = useResizableColumn({
    storageKey: "nexus_sidebar_width",
    defaultWidth: 256,
    minWidth: 168,
    maxWidth: 380,
    minRemainingViewport: 420,
  });

  // Fetches current pending HITL transaction count silently (no UI error banner if backend is starting up)
  const refreshPendingHitlCount = useCallback(async () => {
    try {
      const pending = await getPendingHitl();
      setPendingHitlCount(pending.length);
    } catch {
      // Ignore transient network errors when backend is offline
    }
  }, []);

  // Refresh pending count on route navigation (skipped on `/hitl`, which owns live polling and dispatches `nexus:hitl-updated` directly)
  useEffect(() => {
    if (isOnHitlPage) return;
    queueMicrotask(() => {
      void refreshPendingHitlCount();
    });
  }, [pathname, isOnHitlPage, refreshPendingHitlCount]);

  // Listen to 0ms `nexus:hitl-updated` dispatches from `/hitl`; off `/hitl`, also poll every 15s and recover on focus/visibility/online
  useEffect(() => {
    const handleHitlUpdated = (event: Event) => {
      const custom = event as CustomEvent<HitlQueueUpdatedDetail>;
      if (typeof custom.detail?.pendingCount === "number") {
        setPendingHitlCount(custom.detail.pendingCount);
      } else {
        void refreshPendingHitlCount();
      }
    };

    window.addEventListener(HITL_QUEUE_UPDATED_EVENT, handleHitlUpdated);
    if (isOnHitlPage) {
      return () => {
        window.removeEventListener(HITL_QUEUE_UPDATED_EVENT, handleHitlUpdated);
      };
    }

    const triggerFocusSync = () => {
      if (document.visibilityState !== "visible") return;
      const now = Date.now();
      if (now - lastFocusSyncAtRef.current < HITL_FOCUS_SYNC_THROTTLE_MS) return;
      lastFocusSyncAtRef.current = now;
      void refreshPendingHitlCount();
    };

    const pollInterval = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void refreshPendingHitlCount();
      }
    }, 15000);

    document.addEventListener("visibilitychange", triggerFocusSync);
    window.addEventListener("focus", triggerFocusSync);
    window.addEventListener("online", triggerFocusSync);
    return () => {
      window.clearInterval(pollInterval);
      window.removeEventListener(HITL_QUEUE_UPDATED_EVENT, handleHitlUpdated);
      document.removeEventListener("visibilitychange", triggerFocusSync);
      window.removeEventListener("focus", triggerFocusSync);
      window.removeEventListener("online", triggerFocusSync);
    };
  }, [isOnHitlPage, refreshPendingHitlCount]);

  // Read persisted user preference on mount; running inside useEffect + queueMicrotask prevents Next.js SSR hydration mismatch and React 19 cascading render warnings
  useEffect(() => {
    queueMicrotask(() => {
      try {
        const saved = localStorage.getItem("nexus_sidebar_collapsed");
        if (saved !== null) {
          setIsCollapsed(saved === "true");
        }
      } catch {
        // Gracefully fall back to expanded state if localStorage is inaccessible (e.g. private mode)
      }
    });
  }, []);

  // toggleCollapsed: memoized handler to toggle sidebar state and sync with persistent client storage
  const toggleCollapsed = useCallback(() => {
    setIsCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem("nexus_sidebar_collapsed", String(next));
      } catch {
        // Ignore quota/privacy errors
      }
      return next;
    });
  }, []);

  // Keyboard shortcut listener: binds Ctrl+B / Cmd+B to toggle the primary menu, matching standard IDE conventions
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b") {
        e.preventDefault();
        toggleCollapsed();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [toggleCollapsed]);

  return (
    <>
      {/* ── Desktop Collapsible & Drag-Resizable Left Sidebar (`md:` and up) ── */}
      <aside
        style={!isCollapsed ? sidebarResize.panelStyle : undefined}
        className={`hidden md:flex relative flex-col min-h-screen border-r border-border-subtle bg-bg-secondary/50 py-6 shrink-0 select-none ${
          sidebarResize.isResizing ? "transition-none" : "transition-[width,padding] duration-200 ease-in-out"
        } ${isCollapsed ? "w-[72px] px-2 items-center" : "md:w-[var(--panel-width)] px-4"}`}
        aria-label="Main Navigation Menu"
      >
        {!isCollapsed && (
          <ColumnResizeHandle
            resize={sidebarResize}
            minWidth={168}
            maxWidth={380}
            ariaLabel="Resize main navigation sidebar"
          />
        )}
        {/* ── Logo & Toggle Header ──────────────────────────── */}
        <div className={`flex items-center mb-8 ${isCollapsed ? "flex-col gap-3 justify-center w-full" : "justify-between px-2"}`}>
          <div className="flex items-center gap-3">
            <div
              className="flex items-center justify-center w-9 h-9 rounded-xl overflow-hidden cursor-pointer shrink-0 border border-white/10 hover:border-accent-cyan/50 transition-colors shadow-lg shadow-accent-cyan/10 bg-bg-surface"
              onClick={toggleCollapsed}
              title={isCollapsed ? "Expand navigation (Ctrl+B)" : "Nexus Engine"}
            >
              <img
                src="/logo.png"
                alt="Nexus Logo"
                className="w-full h-full object-cover"
              />
            </div>
            {!isCollapsed && (
              <div className="overflow-hidden">
                <h1 className="text-base font-semibold tracking-tight text-text-primary leading-tight">
                  Nexus
                </h1>
                <p className="text-[0.65rem] font-medium uppercase tracking-widest text-text-muted">
                  Engine v0.1
                </p>
              </div>
            )}
          </div>

          {/* Collapse / Expand Toggle Button */}
          <button
            onClick={toggleCollapsed}
            className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-bg-surface transition-colors flex items-center justify-center"
            title={isCollapsed ? "Expand menu (Ctrl+B)" : "Collapse menu (Ctrl+B)"}
            aria-label={isCollapsed ? "Expand menu" : "Collapse menu"}
          >
            {isCollapsed ? (
              // Double right chevron indicates expanding the menu outward
              <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M13 5l7 7-7 7M5 5l7 7-7 7" />
              </svg>
            ) : (
              // Double left chevron indicates collapsing the menu inward
              <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M11 19l-7-7 7-7m8 14l-7-7 7-7" />
              </svg>
            )}
          </button>
        </div>

        {/* ── Navigation Items ────────────────────────────────── */}
        <nav className={`flex flex-col gap-1.5 flex-1 w-full ${isCollapsed ? "items-center" : ""}`}>
          {!isCollapsed && (
            <p className="px-3 mb-2 text-[0.65rem] font-semibold uppercase tracking-widest text-text-muted">
              Navigation
            </p>
          )}
          {NAV_ITEMS.map((item) => {
            const isActive = pathname === item.href;
            const showHitlBadge = item.href === "/hitl" && pendingHitlCount > 0;
            const badgeText = pendingHitlCount > 99 ? "99+" : String(pendingHitlCount);
            return isCollapsed ? (
              // Collapsed Rail Item: Centered icon with HTML title tooltip and optional amber HITL count corner badge
              <Link
                key={item.href}
                href={item.disabled ? "#" : item.href}
                title={`${item.label}${showHitlBadge ? ` (${pendingHitlCount} Pending)` : ""}${
                  item.disabled ? " (Coming Soon)" : ""
                }`}
                className={`relative flex items-center justify-center w-11 h-11 rounded-xl transition-all ${
                  isActive
                    ? "bg-accent-cyan/15 text-accent-cyan border border-accent-cyan/30 shadow-[0_0_12px_rgba(56,189,248,0.15)]"
                    : "text-text-secondary hover:bg-bg-surface hover:text-text-primary"
                } ${item.disabled ? "opacity-35 cursor-not-allowed pointer-events-none" : ""}`}
                aria-disabled={item.disabled}
                tabIndex={item.disabled ? -1 : undefined}
              >
                <span className="text-lg">{item.icon}</span>
                {showHitlBadge && (
                  <span className="absolute -top-1 -right-1 min-w-[18px] h-[18px] px-1 rounded-full bg-accent-amber text-bg-primary text-[10px] font-mono font-bold flex items-center justify-center shadow-[0_0_8px_rgba(251,191,36,0.45)]">
                    {badgeText}
                  </span>
                )}
              </Link>
            ) : (
              // Expanded Menu Item: Full-width link with icon, text label, and badges
              <Link
                key={item.href}
                href={item.disabled ? "#" : item.href}
                className={`sidebar-link ${isActive ? "sidebar-link-active" : ""} ${
                  item.disabled ? "opacity-40 cursor-not-allowed pointer-events-none" : ""
                }`}
                aria-disabled={item.disabled}
                tabIndex={item.disabled ? -1 : undefined}
              >
                <span className="text-lg">{item.icon}</span>
                <span className="truncate">{item.label}</span>
                {showHitlBadge && (
                  <span
                    className="ml-auto px-2 py-0.5 rounded-full text-[0.68rem] font-mono font-semibold bg-accent-amber/20 text-accent-amber border border-accent-amber/35 shrink-0"
                    title={`${pendingHitlCount} pending HITL ${pendingHitlCount === 1 ? "decision" : "decisions"}`}
                  >
                    {badgeText}
                  </span>
                )}
                {item.disabled && (
                  <span className="ml-auto text-[0.6rem] uppercase tracking-wider opacity-60">
                    Soon
                  </span>
                )}
              </Link>
            );
          })}
        </nav>

        {/* ── Footer / System Status ──────────────────────────── */}
        <div className={`mt-auto pt-4 border-t border-border-subtle w-full ${isCollapsed ? "flex justify-center" : "px-3"}`}>
          <div
            className="flex items-center gap-2"
            title="System Online — Nexus Engine Background Core Active"
          >
            <div className="w-2.5 h-2.5 rounded-full bg-accent-emerald animate-pulse shrink-0" />
            {!isCollapsed && <span className="text-xs text-text-secondary">System Online</span>}
          </div>
        </div>
      </aside>

      {/* ── Mobile Fixed Bottom Navigation Bar (`< 768px` / below `md:`) ── */}
      {/* Uses h-16, z-50, backdrop-blur, and iOS safe-area bottom inset padding for effortless one-handed thumb navigation */}
      <nav
        className="md:hidden fixed bottom-0 inset-x-0 h-16 z-50 border-t border-border-subtle bg-bg-secondary/90 backdrop-blur-xl pb-[env(safe-area-inset-bottom)] flex items-center justify-around px-1 select-none"
        aria-label="Mobile Bottom Navigation"
      >
        {NAV_ITEMS.map((item) => {
          const isActive = pathname === item.href;
          const showHitlBadge = item.href === "/hitl" && pendingHitlCount > 0;
          const badgeText = pendingHitlCount > 99 ? "99+" : String(pendingHitlCount);
          return (
            <Link
              key={item.href}
              href={item.disabled ? "#" : item.href}
              aria-disabled={item.disabled}
              tabIndex={item.disabled ? -1 : undefined}
              className={`relative flex-1 flex flex-col items-center justify-center gap-0.5 h-12 mx-0.5 rounded-xl transition-all ${
                isActive
                  ? "bg-accent-cyan/15 text-accent-cyan border border-accent-cyan/30 shadow-[0_0_10px_rgba(56,189,248,0.12)] font-semibold"
                  : "text-text-secondary hover:text-text-primary active:bg-bg-surface"
              } ${item.disabled ? "opacity-35 cursor-not-allowed pointer-events-none" : ""}`}
            >
              <span className="text-base leading-none">{item.icon}</span>
              <span className="text-[0.65rem] leading-tight tracking-tight truncate max-w-full px-0.5">
                {item.mobileLabel}
              </span>
              {showHitlBadge && (
                <span className="absolute top-1 right-1.5 min-w-[16px] h-[16px] px-1 rounded-full bg-accent-amber text-bg-primary text-[9px] font-mono font-bold flex items-center justify-center shadow">
                  {badgeText}
                </span>
              )}
            </Link>
          );
        })}
      </nav>
    </>
  );
}
