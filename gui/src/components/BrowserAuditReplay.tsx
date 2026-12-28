"use client";

/**
 * BrowserAuditReplay.tsx — Interactive Visual Browser Replay & Action Sequence Cockpit.
 *
 * Designed for Nexus `/audit`: renders a Playwright-trace-style DVR replay over Chrome Bridge
 * and `run_browser_task` runs—Set-of-Mark `[ref]` annotated screenshots, action sequences grouped
 * by Relay Leg / baton handoffs, DOM state deltas (`Changed` / `No-Op` / `Blocked`), 2D spatial
 * layout minimaps, form-fill field diffs (with sensitive blocked inputs redacted), findings, and
 * paired `llm_thinking` rationale cards.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { resolveImageUrl } from "@/lib/api/agents";
import {
  getBrowserActionMeta,
  type BrowserAuditLayout,
  type BrowserAuditTimelineStep,
  type BrowserTimelineSummary,
} from "@/lib/browserAudit";
import { copyTextToClipboard } from "@/lib/clipboard";

type ReplayFilter = "all" | "frames" | "interactions" | "fills" | "findings" | "alerts";

const FILTER_OPTIONS: Array<{ id: ReplayFilter; label: string }> = [
  { id: "all", label: "All Steps" },
  { id: "frames", label: "📸 Frames" },
  { id: "interactions", label: "🖱️ Interactions" },
  { id: "fills", label: "✍️ Fills" },
  { id: "findings", label: "📌 Findings" },
  { id: "alerts", label: "⚠️ Blocked / No-Op" },
];

const REGION_STYLE: Record<string, string> = {
  modal: "border-amber-400 bg-amber-500/25 text-amber-200",
  "top-bar": "border-sky-400/70 bg-sky-500/15 text-sky-200",
  "top-nav": "border-sky-400/70 bg-sky-500/15 text-sky-200",
  "left-sidebar": "border-fuchsia-400/70 bg-fuchsia-500/15 text-fuchsia-200",
  "right-drawer": "border-violet-400/70 bg-violet-500/15 text-violet-200",
  main: "border-emerald-400/70 bg-emerald-500/10 text-emerald-200",
};

function matchesFilter(step: BrowserAuditTimelineStep, filter: ReplayFilter): boolean {
  const a = step.audit;
  switch (filter) {
    case "frames":
      return Boolean(a.screenshot?.url);
    case "interactions":
      return ["click", "hover", "scroll", "navigate", "fill_form"].includes(a.action_kind);
    case "fills":
      return a.action_kind === "fill_form";
    case "findings":
      return a.action_kind === "record_finding";
    case "alerts":
      return (
        a.action_status === "blocked" ||
        a.action_status === "error" ||
        a.cache_delta === "unchanged" ||
        a.action_kind === "stuck_abort" ||
        Number(a.stuck_strike || 0) >= 2
      );
    default:
      return true;
  }
}

function DeltaBadge({ delta, status, stuckStrike }: { delta?: string | null; status: string; stuckStrike?: number }) {
  if (status === "blocked") {
    return (
      <span className="px-1.5 py-0.5 rounded text-[0.6rem] font-mono border bg-rose-500/15 border-rose-500/40 text-rose-300">
        ⛔ Blocked
      </span>
    );
  }
  if (status === "error") {
    return (
      <span className="px-1.5 py-0.5 rounded text-[0.6rem] font-mono border bg-rose-500/15 border-rose-500/40 text-rose-300">
        ✕ Error
      </span>
    );
  }
  if (stuckStrike && stuckStrike >= 2) {
    return (
      <span className="px-1.5 py-0.5 rounded text-[0.6rem] font-mono border bg-amber-500/20 border-amber-400/45 text-amber-200">
        ⚠️ Stuck {stuckStrike}/3
      </span>
    );
  }
  if (delta === "changed") {
    return (
      <span className="px-1.5 py-0.5 rounded text-[0.6rem] font-mono border bg-emerald-500/15 border-emerald-500/35 text-emerald-300">
        🟢 Changed
      </span>
    );
  }
  if (delta === "unchanged") {
    return (
      <span className="px-1.5 py-0.5 rounded text-[0.6rem] font-mono border bg-slate-500/20 border-slate-500/35 text-slate-300">
        ⚪ No-Op
      </span>
    );
  }
  if (delta === "sliced") {
    return (
      <span className="px-1.5 py-0.5 rounded text-[0.6rem] font-mono border bg-purple-500/15 border-purple-500/35 text-purple-300">
        ✂️ Sliced
      </span>
    );
  }
  if (delta === "initial") {
    return (
      <span className="px-1.5 py-0.5 rounded text-[0.6rem] font-mono border bg-sky-500/15 border-sky-500/35 text-sky-300">
        🔵 Initial
      </span>
    );
  }
  return null;
}

/**
 * Renders a proportional 2D wireframe diagram of detected page regions (`modal`, `left-sidebar`, `main`, etc.)
 * whenever a step did not capture a new screenshot or the screenshot aged out of cache.
 */
function LayoutWireframeMinimap({ layout }: { layout: BrowserAuditLayout }) {
  const vw = Math.max(1, layout.viewport_width || 1280);
  const vh = Math.max(1, layout.viewport_height || 800);
  return (
    <div className="w-full max-w-xl mx-auto space-y-2">
      <div className="flex items-center justify-between text-[0.68rem] font-mono text-text-muted">
        <span>2D Spatial Layout Wireframe ({layout.archetype})</span>
        <span>
          {vw}×{vh}px · ~{layout.pages_tall}× tall
        </span>
      </div>
      <div className="relative w-full aspect-[16/10] rounded-xl border border-border-subtle bg-bg-primary/90 overflow-hidden">
        {layout.regions.length > 0 ? (
          layout.regions.map((reg, idx) => {
            const leftPct = Math.max(0, Math.min(95, (reg.x / vw) * 100));
            const topPct = Math.max(0, Math.min(95, (reg.y / vh) * 100));
            const widthPct = Math.max(5, Math.min(100 - leftPct, (reg.w / vw) * 100));
            const heightPct = Math.max(8, Math.min(100 - topPct, (reg.h / vh) * 100));
            const cls = REGION_STYLE[reg.kind] || "border-cyan-400/60 bg-cyan-500/10 text-cyan-200";
            return (
              <div
                key={`${reg.kind}-${idx}`}
                style={{
                  left: `${leftPct}%`,
                  top: `${topPct}%`,
                  width: `${widthPct}%`,
                  height: `${heightPct}%`,
                }}
                className={`absolute border rounded-md px-1.5 py-0.5 text-[0.6rem] font-mono uppercase truncate ${cls}`}
              >
                {reg.kind}
              </div>
            );
          })
        ) : (
          <div className="h-full flex items-center justify-center text-xs font-mono text-text-muted">
            {layout.archetype || "Single-column viewport"}
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * Fullscreen click-to-zoom lightbox shared between BrowserAuditReplay and inline TraceStepCard previews.
 */
export function BrowserScreenshotLightbox({
  imageUrl,
  caption,
  onClose,
  onPrev,
  onNext,
}: {
  imageUrl: string;
  caption?: string;
  onClose: () => void;
  onPrev?: () => void;
  onNext?: () => void;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      else if (e.key === "ArrowLeft" && onPrev) onPrev();
      else if (e.key === "ArrowRight" && onNext) onNext();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, onPrev, onNext]);

  return (
    <div
      className="fixed inset-0 z-50 bg-black/85 backdrop-blur-sm flex flex-col items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        className="relative max-w-[96vw] max-h-[90vh] flex flex-col items-center gap-3"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="w-full flex items-center justify-between gap-4 text-xs font-mono text-slate-200">
          <span className="truncate">{caption || "Set-of-Mark Annotated Viewport Screenshot"}</span>
          <div className="flex items-center gap-2 shrink-0">
            {onPrev && (
              <button
                type="button"
                onClick={onPrev}
                className="px-2.5 py-1 rounded bg-white/10 hover:bg-white/20 border border-white/20 cursor-pointer"
              >
                ← Prev
              </button>
            )}
            {onNext && (
              <button
                type="button"
                onClick={onNext}
                className="px-2.5 py-1 rounded bg-white/10 hover:bg-white/20 border border-white/20 cursor-pointer"
              >
                Next →
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              className="px-2.5 py-1 rounded bg-rose-500/20 hover:bg-rose-500/35 border border-rose-400/40 text-rose-200 cursor-pointer"
            >
              ✕ Close (Esc)
            </button>
          </div>
        </div>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={resolveImageUrl(imageUrl)}
          alt={caption || "Annotated browser screenshot"}
          className="max-w-[94vw] max-h-[82vh] object-contain rounded-xl border border-white/20 shadow-2xl bg-black"
        />
      </div>
    </div>
  );
}

export default function BrowserAuditReplay({
  timeline,
}: {
  timeline: BrowserTimelineSummary;
}) {
  const [filter, setFilter] = useState<ReplayFilter>("all");
  const [selectedKey, setSelectedKey] = useState<string | null>(
    timeline.steps[0]?.key ?? null
  );
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [showGhostFrame, setShowGhostFrame] = useState<boolean>(true);
  const [showDomPreview, setShowDomPreview] = useState<boolean>(false);
  const [lightboxOpen, setLightboxOpen] = useState<boolean>(false);
  const [brokenImages, setBrokenImages] = useState<Record<string, boolean>>({});
  const [copiedCacheKey, setCopiedCacheKey] = useState<string | null>(null);
  const activeThumbRef = useRef<HTMLButtonElement | null>(null);

  const filteredSteps = useMemo(
    () => timeline.steps.filter((s) => matchesFilter(s, filter)),
    [timeline.steps, filter]
  );

  // Resolve current selection safely inside the filtered list
  const activeIndex = useMemo(() => {
    if (filteredSteps.length === 0) return -1;
    const found = filteredSteps.findIndex((s) => s.key === selectedKey);
    return found >= 0 ? found : 0;
  }, [filteredSteps, selectedKey]);

  const activeStep = activeIndex >= 0 ? filteredSteps[activeIndex] : null;

  const goPrev = useCallback(() => {
    if (filteredSteps.length === 0) return;
    setIsPlaying(false);
    const nextIdx = Math.max(0, activeIndex - 1);
    setSelectedKey(filteredSteps[nextIdx].key);
  }, [filteredSteps, activeIndex]);

  const goNext = useCallback(() => {
    if (filteredSteps.length === 0) return;
    const nextIdx = Math.min(filteredSteps.length - 1, activeIndex + 1);
    setSelectedKey(filteredSteps[nextIdx].key);
    if (nextIdx >= filteredSteps.length - 1) setIsPlaying(false);
  }, [filteredSteps, activeIndex]);

  // DVR playback interval (cleans up cleanly on pause, filter switch, or unmount)
  useEffect(() => {
    if (!isPlaying || filteredSteps.length <= 1) return;
    const timer = setInterval(() => {
      setSelectedKey((prevKey) => {
        const idx = filteredSteps.findIndex((s) => s.key === prevKey);
        const cur = idx >= 0 ? idx : 0;
        if (cur >= filteredSteps.length - 1) {
          setIsPlaying(false);
          return filteredSteps[cur].key;
        }
        return filteredSteps[cur + 1].key;
      });
    }, 1600);
    return () => clearInterval(timer);
  }, [isPlaying, filteredSteps]);

  // Keyboard arrow stepping when lightbox is closed (lightbox registers its own arrow listener)
  useEffect(() => {
    if (lightboxOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        goPrev();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        goNext();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lightboxOpen, goPrev, goNext]);

  // Auto-scroll active thumbnail into view inside the filmstrip
  useEffect(() => {
    activeThumbRef.current?.scrollIntoView({ behavior: "smooth", inline: "center", block: "nearest" });
  }, [activeStep?.key]);

  const handleCopyCache = useCallback(async (key: string) => {
    const ok = await copyTextToClipboard(key);
    if (!ok) return;
    setCopiedCacheKey(key);
    setTimeout(() => setCopiedCacheKey(null), 1500);
  }, []);

  if (timeline.steps.length === 0) {
    return (
      <div className="glass-card p-8 text-center text-xs text-text-secondary space-y-2">
        <div className="text-2xl">🌐</div>
        <p className="font-semibold text-text-primary">No Browser Actions Recorded</p>
        <p className="text-text-muted">
          This run did not invoke Chrome Browser Bridge tools or `run_browser_task`.
        </p>
      </div>
    );
  }

  const activeAudit = activeStep?.audit;
  const activeMeta = activeAudit ? getBrowserActionMeta(activeAudit.action_kind) : null;
  const primaryImageUrl = activeAudit?.screenshot?.url || null;
  const displayImageUrl =
    primaryImageUrl || (showGhostFrame ? activeStep?.fallbackScreenshotUrl || null : null);
  const isGhostPreview = Boolean(!primaryImageUrl && displayImageUrl);
  const isImageBroken = Boolean(displayImageUrl && brokenImages[displayImageUrl]);

  // Fold distribution bar percentages when layout info is present
  const layout = activeAudit?.layout || null;
  const foldTotal = layout
    ? Math.max(1, layout.above_fold_refs + layout.in_viewport_refs + layout.below_fold_refs)
    : 1;

  return (
    <div className="max-w-7xl mx-auto space-y-4">
      {/* ── KPI Summary Strip ── */}
      <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
        <div className="glass-card px-3 py-2.5">
          <div className="text-[0.62rem] font-mono uppercase text-text-muted">Browser Actions</div>
          <div className="text-sm font-bold text-text-primary font-mono mt-0.5">
            {timeline.steps.length}{" "}
            <span className="text-[0.65rem] font-normal text-text-muted">
              ({(timeline.totalDurationMs / 1000).toFixed(1)}s)
            </span>
          </div>
        </div>
        <div className="glass-card px-3 py-2.5">
          <div className="text-[0.62rem] font-mono uppercase text-text-muted">SoM Frames</div>
          <div className="text-sm font-bold text-cyan-300 font-mono mt-0.5">
            📸 {timeline.screenshotCount}
          </div>
        </div>
        <div className="glass-card px-3 py-2.5">
          <div className="text-[0.62rem] font-mono uppercase text-text-muted">Relay Legs</div>
          <div className="text-sm font-bold text-amber-300 font-mono mt-0.5">
            {timeline.distinctRelayLegCount > 0 ? (
              <>
                {timeline.distinctRelayLegCount} leg{timeline.distinctRelayLegCount === 1 ? "" : "s"}
                {timeline.relayCount > 0 ? ` (${timeline.relayCount} 🔁)` : ""}
              </>
            ) : (
              <span className="text-text-secondary text-xs font-normal">Direct (0 relays)</span>
            )}
          </div>
        </div>
        <div className="glass-card px-3 py-2.5">
          <div className="text-[0.62rem] font-mono uppercase text-text-muted">DOM Deltas</div>
          <div className="text-xs font-bold font-mono mt-1 flex items-center gap-1.5 flex-wrap">
            <span className="text-emerald-300">🟢 {timeline.changedCount}</span>
            <span className="text-slate-400">⚪ {timeline.unchangedCount}</span>
            <span className="text-rose-300">⛔ {timeline.blockedCount}</span>
          </div>
        </div>
        <div className="glass-card px-3 py-2.5">
          <div className="text-[0.62rem] font-mono uppercase text-text-muted">Drafts / Findings</div>
          <div className="text-sm font-bold font-mono mt-0.5">
            <span className="text-blue-300">✍️ {timeline.filledFieldsCount}</span>
            <span className="text-text-muted mx-1.5">·</span>
            <span className="text-amber-200">📌 {timeline.findingsCount}</span>
          </div>
        </div>
        <div className="glass-card px-3 py-2.5">
          <div className="text-[0.62rem] font-mono uppercase text-text-muted">Tabs &amp; Hosts</div>
          <div className="text-xs font-mono text-text-primary mt-1 truncate" title={timeline.domainsTouched.join(", ")}>
            {timeline.tabsTouched.length} tab{timeline.tabsTouched.length === 1 ? "" : "s"}
            {timeline.domainsTouched.length > 0 ? ` · ${timeline.domainsTouched[0]}` : ""}
          </div>
        </div>
      </div>

      {/* Cache ledger pill row */}
      {timeline.cacheKeys.length > 0 && (
        <div className="flex items-center gap-2 flex-wrap text-[0.68rem] font-mono">
          <span className="text-text-muted">Relay / Tab Cache Handles:</span>
          {timeline.cacheKeys.map((ck) => (
            <button
              key={ck}
              type="button"
              onClick={() => void handleCopyCache(ck)}
              className="px-2 py-0.5 rounded-md border border-border-subtle bg-bg-secondary/80 text-accent-cyan hover:border-accent-cyan/50 transition-colors cursor-pointer"
              title="Click to copy cache:// handle"
            >
              {copiedCacheKey === ck ? `✓ Copied ${ck}` : ck}
            </button>
          ))}
        </div>
      )}

      {/* ── DVR Controls & Filter Bar ── */}
      <div className="rounded-xl border border-border-subtle bg-bg-secondary/70 p-3 space-y-3">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={goPrev}
              disabled={activeIndex <= 0}
              className="px-2.5 py-1 rounded-lg border border-border-subtle bg-bg-primary/70 text-xs font-mono text-text-primary disabled:opacity-40 hover:border-accent-cyan/50 cursor-pointer"
            >
              ⏮ Prev
            </button>
            <button
              type="button"
              onClick={() => {
                if (filteredSteps.length <= 1) return;
                if (!isPlaying && activeIndex >= filteredSteps.length - 1) {
                  setSelectedKey(filteredSteps[0].key);
                }
                setIsPlaying((p) => !p);
              }}
              disabled={filteredSteps.length <= 1}
              className={`px-3 py-1 rounded-lg border text-xs font-mono font-semibold cursor-pointer disabled:opacity-40 ${
                isPlaying
                  ? "bg-amber-500/20 border-amber-400/50 text-amber-200"
                  : "bg-accent-cyan/20 border-accent-cyan/45 text-accent-cyan"
              }`}
            >
              {isPlaying ? "⏸ Pause" : "▶ Play"}
            </button>
            <button
              type="button"
              onClick={goNext}
              disabled={activeIndex < 0 || activeIndex >= filteredSteps.length - 1}
              className="px-2.5 py-1 rounded-lg border border-border-subtle bg-bg-primary/70 text-xs font-mono text-text-primary disabled:opacity-40 hover:border-accent-cyan/50 cursor-pointer"
            >
              Next ⏭
            </button>
            <span className="text-xs font-mono text-text-muted ml-2">
              {filteredSteps.length > 0 ? `Step ${activeIndex + 1} / ${filteredSteps.length}` : "0 matches"}
            </span>
          </div>

          <div className="flex items-center gap-1 flex-wrap">
            {FILTER_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => {
                  setIsPlaying(false);
                  setFilter(opt.id);
                }}
                className={`px-2 py-1 rounded-md text-[0.68rem] font-medium border transition-colors cursor-pointer ${
                  filter === opt.id
                    ? "bg-accent-cyan/20 border-accent-cyan/45 text-accent-cyan"
                    : "bg-bg-primary/50 border-border-subtle text-text-muted hover:text-text-primary"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        {/* Horizontal Filmstrip Thumbnail Scrubber */}
        {filteredSteps.length > 0 && (
          <div className="flex items-stretch gap-2 overflow-x-auto pb-1">
            {filteredSteps.map((step, idx) => {
              const meta = getBrowserActionMeta(step.audit.action_kind);
              const isSelected = step.key === activeStep?.key;
              const thumbUrl = step.audit.screenshot?.url;
              const isRelay = step.audit.action_kind === "relay_handoff" || step.audit.action_kind === "stuck_abort";
              return (
                <button
                  key={step.key}
                  ref={isSelected ? activeThumbRef : null}
                  type="button"
                  onClick={() => {
                    setIsPlaying(false);
                    setSelectedKey(step.key);
                  }}
                  className={`shrink-0 w-32 rounded-lg border p-1.5 text-left transition-all cursor-pointer flex flex-col gap-1 ${
                    isSelected
                      ? "border-accent-cyan bg-accent-cyan/15 ring-1 ring-accent-cyan/50"
                      : isRelay
                        ? "border-amber-400/45 bg-amber-500/10 hover:border-amber-300"
                        : "border-border-subtle bg-bg-primary/70 hover:border-accent-cyan/40"
                  }`}
                >
                  <div className="relative h-16 rounded overflow-hidden bg-bg-secondary flex items-center justify-center border border-border-subtle/50">
                    {thumbUrl && !brokenImages[thumbUrl] ? (
                      /* eslint-disable-next-line @next/next/no-img-element */
                      <img
                        src={resolveImageUrl(thumbUrl)}
                        alt={`Step ${idx + 1} thumbnail`}
                        loading="lazy"
                        onError={() => setBrokenImages((prev) => ({ ...prev, [thumbUrl]: true }))}
                        className="w-full h-full object-cover object-top"
                      />
                    ) : (
                      <div className="flex flex-col items-center justify-center gap-0.5 text-text-muted">
                        <span className="text-lg">{meta.icon}</span>
                        <span className="text-[0.58rem] font-mono uppercase">{meta.label}</span>
                      </div>
                    )}
                    <span className="absolute top-1 left-1 px-1 rounded bg-black/75 text-[0.58rem] font-mono text-white">
                      #{idx + 1}
                    </span>
                    {step.audit.action_status === "blocked" && (
                      <span className="absolute top-1 right-1 px-1 rounded bg-rose-600 text-[0.55rem] text-white font-bold">
                        ⛔
                      </span>
                    )}
                  </div>
                  <div className="text-[0.62rem] font-mono truncate text-text-primary">
                    {meta.icon} {step.audit.target_ref || step.audit.target_label || meta.label}
                  </div>
                  <div className="flex items-center justify-between text-[0.58rem] font-mono text-text-muted">
                    <span>+{step.elapsedSeconds}s</span>
                    {typeof step.audit.leg === "number" && <span>L{step.audit.leg}</span>}
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* ── Main Synchronized Stage: Frame Canvas + Action Sequence Rail ── */}
      {activeStep && activeAudit && activeMeta && (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-start">
          {/* Left Stage (7 cols): Visual Screenshot / Wireframe + Step Telemetry */}
          <div className="xl:col-span-7 rounded-2xl border border-border-subtle bg-bg-secondary/70 overflow-hidden">
            {/* Step Action Header */}
            <div className="px-4 py-3 border-b border-border-subtle bg-bg-primary/50 flex items-center justify-between gap-2 flex-wrap">
              <div className="flex items-center gap-2 flex-wrap">
                <span className={`px-2 py-0.5 rounded-md border text-xs font-mono font-semibold ${activeMeta.className}`}>
                  {activeMeta.icon} {activeMeta.label}
                </span>
                {activeAudit.target_ref && (
                  <span className="px-1.5 py-0.5 rounded bg-blue-500/20 border border-blue-400/40 text-blue-200 font-mono text-xs font-bold">
                    ref={activeAudit.target_ref}
                  </span>
                )}
                {activeAudit.target_label && (
                  <span className="text-xs font-mono text-text-primary truncate max-w-xs" title={activeAudit.target_label}>
                    {activeAudit.target_label}
                  </span>
                )}
                <DeltaBadge
                  delta={activeAudit.cache_delta}
                  status={activeAudit.action_status}
                  stuckStrike={activeAudit.stuck_strike}
                />
              </div>
              <div className="flex items-center gap-2 text-[0.65rem] font-mono text-text-muted">
                {typeof activeAudit.tab_id === "number" && (
                  <span className="px-1.5 py-0.5 rounded bg-bg-tertiary text-text-secondary">
                    tab #{activeAudit.tab_id}
                  </span>
                )}
                {typeof activeAudit.duration_ms === "number" && <span>{activeAudit.duration_ms}ms</span>}
                <span>+{activeStep.elapsedSeconds}s</span>
              </div>
            </div>

            {/* URL & Transition Strip */}
            {(activeAudit.url || activeAudit.title) && (
              <div className="px-4 py-2 border-b border-border-subtle/50 bg-bg-primary/30 text-[0.68rem] font-mono flex items-center gap-2 flex-wrap">
                {activeStep.urlTransitioned && (
                  <span className="px-1.5 py-0.5 rounded bg-cyan-500/15 border border-cyan-500/35 text-cyan-300">
                    🔀 URL Changed
                  </span>
                )}
                <span className="text-text-secondary font-semibold truncate">{activeAudit.title || "(Untitled)"}</span>
                {activeAudit.url && (
                  <span className="text-text-muted truncate max-w-full" title={activeAudit.url}>
                    {activeAudit.url}
                  </span>
                )}
              </div>
            )}

            {/* Viewport Visual Frame Canvas */}
            <div className="p-4 bg-bg-primary/40">
              {displayImageUrl && !isImageBroken ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-[0.65rem] font-mono text-text-muted">
                    <span>
                      {isGhostPreview
                        ? "Showing prior frame captured on this tab (text-only step)"
                        : `Set-of-Mark Frame${activeAudit.screenshot?.width ? ` · ${activeAudit.screenshot.width}×${activeAudit.screenshot.height}px` : ""}${activeAudit.screenshot?.annotated_count ? ` · ${activeAudit.screenshot.annotated_count} [ref] badges` : ""}`}
                    </span>
                    <div className="flex items-center gap-2">
                      {!primaryImageUrl && (
                        <button
                          type="button"
                          onClick={() => setShowGhostFrame(false)}
                          className="text-text-muted hover:text-text-primary cursor-pointer"
                        >
                          Hide Ghost
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => setLightboxOpen(true)}
                        className="text-accent-cyan hover:underline cursor-pointer"
                      >
                        🔍 Zoom Lightbox
                      </button>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => setLightboxOpen(true)}
                    className={`block w-full rounded-xl overflow-hidden border transition-all cursor-zoom-in ${
                      isGhostPreview
                        ? "border-dashed border-border-subtle opacity-75 hover:opacity-100"
                        : "border-accent-cyan/35 hover:border-accent-cyan"
                    }`}
                  >
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img
                      src={resolveImageUrl(displayImageUrl)}
                      alt={activeAudit.title || "Set-of-Mark browser screenshot"}
                      onError={() => setBrokenImages((prev) => ({ ...prev, [displayImageUrl]: true }))}
                      className="w-full h-auto max-h-[540px] object-contain bg-black"
                    />
                  </button>
                </div>
              ) : isImageBroken ? (
                <div className="rounded-xl border border-dashed border-amber-500/35 bg-amber-500/5 p-6 text-center text-xs font-mono text-amber-200 space-y-1">
                  <div className="text-xl">🗂️</div>
                  <p>Screenshot unavailable (likely pruned by 14-day `browser_media` TTL cache).</p>
                  {layout && (
                    <div className="pt-3">
                      <LayoutWireframeMinimap layout={layout} />
                    </div>
                  )}
                </div>
              ) : layout ? (
                <div className="space-y-3 py-2">
                  <LayoutWireframeMinimap layout={layout} />
                  {activeStep.fallbackScreenshotUrl && !showGhostFrame && (
                    <div className="text-center">
                      <button
                        type="button"
                        onClick={() => setShowGhostFrame(true)}
                        className="text-[0.68rem] font-mono text-accent-cyan hover:underline cursor-pointer"
                      >
                        Show prior screenshot from tab #{activeAudit.tab_id}
                      </button>
                    </div>
                  )}
                </div>
              ) : (
                <div className="rounded-xl border border-border-subtle bg-bg-secondary/60 p-8 text-center text-xs font-mono text-text-muted space-y-1.5">
                  <div className="text-3xl">{activeMeta.icon}</div>
                  <div className="text-text-primary font-semibold">{activeMeta.label}</div>
                  {activeAudit.reason && <p className="text-rose-300">{activeAudit.reason}</p>}
                  {activeAudit.screenshot_error && (
                    <p className="text-amber-300">Screenshot skipped: {activeAudit.screenshot_error}</p>
                  )}
                </div>
              )}

              {/* 2D Layout & Viewport Fold Distribution Meter */}
              {layout && (
                <div className="mt-3 rounded-xl border border-border-subtle bg-bg-primary/60 p-3 space-y-2 text-[0.68rem] font-mono">
                  <div className="flex items-center justify-between flex-wrap gap-2">
                    <span className="text-text-primary font-semibold">
                      Layout: <span className="text-cyan-300">{layout.archetype}</span>
                    </span>
                    <span className="text-text-muted">
                      ~{layout.pages_tall}× viewport tall
                      {typeof activeAudit.scroll_percent === "number" ? ` · scroll ${activeAudit.scroll_percent}%` : ""}
                      {activeAudit.collapsed_disclosures ? ` · ${activeAudit.collapsed_disclosures} collapsed` : ""}
                    </span>
                  </div>
                  <div className="h-2.5 w-full rounded-full overflow-hidden flex bg-bg-tertiary">
                    <div
                      style={{ width: `${(layout.above_fold_refs / foldTotal) * 100}%` }}
                      className="bg-slate-500"
                      title={`Above fold: ${layout.above_fold_refs} refs`}
                    />
                    <div
                      style={{ width: `${(layout.in_viewport_refs / foldTotal) * 100}%` }}
                      className="bg-emerald-400"
                      title={`In viewport: ${layout.in_viewport_refs} refs`}
                    />
                    <div
                      style={{ width: `${(layout.below_fold_refs / foldTotal) * 100}%` }}
                      className="bg-amber-400"
                      title={`Below fold: ${layout.below_fold_refs} refs`}
                    />
                  </div>
                  <div className="flex items-center justify-between text-[0.62rem] text-text-muted">
                    <span>Above: {layout.above_fold_refs}</span>
                    <span className="text-emerald-300">In view: {layout.in_viewport_refs}</span>
                    <span className="text-amber-300">Below fold: {layout.below_fold_refs}</span>
                  </div>
                </div>
              )}

              {/* Saved Page Media Attachments (`save_media=True`) */}
              {activeAudit.saved_media && activeAudit.saved_media.length > 0 && (
                <div className="mt-3 space-y-1.5">
                  <div className="text-[0.65rem] font-mono uppercase text-text-muted">
                    Captured Media Attachments ({activeAudit.saved_media.length})
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
                    {activeAudit.saved_media.map((m, i) => (
                      <div key={`${m.url}-${i}`} className="rounded-lg overflow-hidden border border-border-subtle bg-bg-primary/60">
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src={resolveImageUrl(m.url)} alt={m.alt || "Captured media"} className="w-full h-24 object-cover" />
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Detailed Step Cards (Rationale, Fill Diffs, Finding, Baton, DOM Preview) */}
              <div className="mt-3 space-y-2.5">
                {activeStep.rationaleText && (
                  <div className="rounded-xl border border-amber-500/25 bg-amber-500/5 p-3">
                    <div className="text-[0.62rem] font-mono uppercase tracking-wider text-amber-300 mb-1">
                      🧠 Agent Rationale (Before Action)
                    </div>
                    <p className="text-xs text-text-primary leading-relaxed whitespace-pre-wrap">
                      {activeStep.rationaleText}
                    </p>
                  </div>
                )}

                {activeAudit.finding && (
                  <div className="rounded-xl border border-amber-400/40 bg-amber-500/10 p-3 space-y-1">
                    <div className="text-[0.65rem] font-mono uppercase text-amber-300 font-bold">
                      📌 Recorded Finding #{activeAudit.finding.index}: {activeAudit.finding.title}
                    </div>
                    <p className="text-xs text-text-primary whitespace-pre-wrap">{activeAudit.finding.content}</p>
                    {activeAudit.finding.source_url && (
                      <div className="text-[0.65rem] font-mono text-cyan-300 truncate">{activeAudit.finding.source_url}</div>
                    )}
                  </div>
                )}

                {activeAudit.baton && (
                  <div className="rounded-xl border border-amber-400/45 bg-amber-500/10 p-3 space-y-1">
                    <div className="text-[0.65rem] font-mono uppercase text-amber-200 font-bold">
                      🔁 Relay Baton ({activeAudit.baton.status.toUpperCase()})
                      {activeAudit.baton.reason ? ` — ${activeAudit.baton.reason}` : ""}
                    </div>
                    <p className="text-xs text-text-primary whitespace-pre-wrap">{activeAudit.baton.summary}</p>
                    {activeAudit.baton.remaining_steps && (
                      <p className="text-[0.72rem] font-mono text-amber-100/90 pt-1 border-t border-amber-400/25">
                        Remaining: {activeAudit.baton.remaining_steps}
                      </p>
                    )}
                  </div>
                )}

                {activeAudit.fill_outcomes && activeAudit.fill_outcomes.length > 0 && (
                  <div className="rounded-xl border border-blue-500/30 bg-bg-primary/70 overflow-hidden">
                    <div className="px-3 py-2 border-b border-border-subtle text-[0.65rem] font-mono uppercase text-blue-300">
                      Drafted Form Fields ({activeAudit.fill_outcomes.length})
                    </div>
                    <div className="overflow-x-auto">
                      <table className="w-full text-[0.7rem] font-mono text-left">
                        <thead className="bg-bg-secondary/80 text-text-muted">
                          <tr>
                            <th className="px-2.5 py-1.5">Ref</th>
                            <th className="px-2.5 py-1.5">Control</th>
                            <th className="px-2.5 py-1.5">Value</th>
                            <th className="px-2.5 py-1.5">Status</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-border-subtle/40">
                          {activeAudit.fill_outcomes.map((fo, i) => (
                            <tr key={`${fo.ref}-${i}`}>
                              <td className="px-2.5 py-1.5 text-cyan-300">{fo.ref}</td>
                              <td className="px-2.5 py-1.5 text-text-secondary truncate max-w-[140px]">
                                {fo.label || "—"}
                              </td>
                              <td
                                className={`px-2.5 py-1.5 max-w-[200px] truncate ${
                                  fo.status === "blocked" ? "text-rose-300 italic" : "text-text-primary"
                                }`}
                                title={fo.value_preview || ""}
                              >
                                {fo.value_preview || "—"}
                              </td>
                              <td className="px-2.5 py-1.5">
                                <span
                                  className={`px-1.5 py-0.5 rounded text-[0.6rem] uppercase ${
                                    fo.status === "filled"
                                      ? "bg-emerald-500/20 text-emerald-300"
                                      : fo.status === "blocked"
                                        ? "bg-rose-500/20 text-rose-300"
                                        : "bg-slate-500/20 text-slate-300"
                                  }`}
                                >
                                  {fo.status}
                                </span>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {activeAudit.dom_preview && (
                  <div className="rounded-xl border border-border-subtle bg-bg-primary/60">
                    <button
                      type="button"
                      onClick={() => setShowDomPreview((prev) => !prev)}
                      className="w-full px-3 py-2 flex items-center justify-between text-[0.66rem] font-mono text-text-secondary hover:text-text-primary cursor-pointer"
                    >
                      <span>{showDomPreview ? "▾" : "▸"} Extracted DOM Markdown Preview</span>
                      <span className="text-text-muted">
                        {activeAudit.char_count ? `${activeAudit.char_count.toLocaleString()} chars` : ""}
                      </span>
                    </button>
                    {showDomPreview && (
                      <pre className="px-3 pb-3 pt-1 text-[0.68rem] font-mono text-text-primary whitespace-pre-wrap break-words max-h-64 overflow-y-auto border-t border-border-subtle/50">
                        {activeAudit.dom_preview}
                      </pre>
                    )}
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* Right Rail (5 cols): Chronological Action Sequence Grouped by Relay Leg */}
          <div className="xl:col-span-5 rounded-2xl border border-border-subtle bg-bg-secondary/70 p-3.5 space-y-3 max-h-[820px] overflow-y-auto">
            <div className="flex items-center justify-between pb-2 border-b border-border-subtle/60">
              <h3 className="text-xs font-bold uppercase tracking-wider text-text-primary">
                Action Sequence ({timeline.steps.length})
              </h3>
              <span className="text-[0.65rem] font-mono text-text-muted">Use ← / → keys</span>
            </div>

            {timeline.groups.map((grp) => (
              <div key={grp.id} className="space-y-1.5">
                <div className="flex items-center justify-between px-2 py-1 rounded-md bg-bg-primary/70 border border-border-subtle/60 text-[0.65rem] font-mono">
                  <span className="font-bold text-amber-200">{grp.label}</span>
                  <span className="text-text-muted">{grp.steps.length} step{grp.steps.length === 1 ? "" : "s"}</span>
                </div>
                {grp.steps.map((step) => {
                  const meta = getBrowserActionMeta(step.audit.action_kind);
                  const isActive = step.key === activeStep.key;
                  const inFilter = filteredSteps.some((fs) => fs.key === step.key);
                  return (
                    <button
                      key={step.key}
                      type="button"
                      onClick={() => {
                        setIsPlaying(false);
                        if (!inFilter) setFilter("all");
                        setSelectedKey(step.key);
                      }}
                      className={`w-full text-left rounded-lg border px-2.5 py-2 transition-all cursor-pointer space-y-1 ${
                        isActive
                          ? "border-accent-cyan bg-accent-cyan/15"
                          : inFilter
                            ? "border-border-subtle/70 bg-bg-primary/50 hover:border-accent-cyan/40"
                            : "border-border-subtle/40 bg-bg-primary/25 opacity-50 hover:opacity-80"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 text-[0.68rem] font-mono">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span>{meta.icon}</span>
                          <span className="font-semibold text-text-primary truncate">
                            {meta.label}
                            {step.audit.target_ref ? ` ${step.audit.target_ref}` : ""}
                          </span>
                          {step.audit.screenshot?.url && (
                            <span className="text-[0.6rem] text-cyan-300" title="Includes Set-of-Mark screenshot">
                              📸
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0 text-[0.6rem] text-text-muted">
                          {typeof step.audit.duration_ms === "number" && <span>{step.audit.duration_ms}ms</span>}
                          <span>+{step.elapsedSeconds}s</span>
                        </div>
                      </div>
                      <div className="flex items-center justify-between gap-2 flex-wrap">
                        <span className="text-[0.64rem] font-mono text-text-muted truncate max-w-[65%]">
                          {step.audit.target_label || step.audit.title || step.audit.url || step.toolName}
                        </span>
                        <DeltaBadge
                          delta={step.audit.cache_delta}
                          status={step.audit.action_status}
                          stuckStrike={step.audit.stuck_strike}
                        />
                      </div>
                    </button>
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      )}

      {lightboxOpen && displayImageUrl && !isImageBroken && (
        <BrowserScreenshotLightbox
          imageUrl={displayImageUrl}
          caption={activeAudit?.title || activeAudit?.target_label || "Browser Viewport"}
          onClose={() => setLightboxOpen(false)}
          onPrev={activeIndex > 0 ? goPrev : undefined}
          onNext={activeIndex >= 0 && activeIndex < filteredSteps.length - 1 ? goNext : undefined}
        />
      )}
    </div>
  );
}
