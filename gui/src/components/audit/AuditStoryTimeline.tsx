"use client";

/**
 * AuditStoryTimeline.tsx — Calm, progressive-disclosure execution storyline for `/audit` and `/chat`.
 *
 * Replaces raw 4:1 wire-telemetry card walls with:
 *   1. An executive summary bar (semantic color only; no badge confetti).
 *   2. Collapsible surface-grouped Phases (`Vault & Context Discovery`, `Browser · messages.google.com`, etc.).
 *   3. Clean 1-line merged action rows (`+MM:SS · title · outcome · duration`).
 *   4. Inline Delegation & Sequential Relay Baton Strips nested right under their parent invocation,
 *      highlighting detached post-timeout worker legs directly in context.
 *   5. An opt-in `Telemetry: Off | On` switch hiding hashes/tokens/costs until deep inspection is needed.
 */

import { useMemo, useState, memo } from "react";
import Link from "next/link";
import type { TraceEvent } from "@/lib/api/stream";
import { resolveImageUrl } from "@/lib/api/agents";
import {
  buildAuditStoryline,
  getOutcomeStatusBadgeClass,
  type DelegationChain,
  type DelegationLeg,
  type StoryActionItem,
  type StoryPhase,
} from "@/lib/auditStoryline";
import { BrowserScreenshotLightbox } from "@/components/BrowserAuditReplay";
import MarkdownMessage from "@/components/MarkdownMessage";
import { ContextManifestInspector, formatCharsAndTokens } from "@/components/AgentTraceVisualizer";
import InfoHelpTip from "@/components/audit/InfoHelpTip";

function formatCostCompact(cost: number): string {
  if (!Number.isFinite(cost) || cost <= 0) return "";
  return cost < 0.01 ? `$${cost.toFixed(4)}` : `$${cost.toFixed(3)}`;
}

// Thin semantic left accent stripe — keeps routine rows calm neutral slate
function leftAccentClass(act: StoryActionItem): string {
  if (act.isDetachedAfterTimeout) return "border-l-2 border-l-amber-400";
  switch (act.tone) {
    case "error":
      return "border-l-2 border-l-rose-400";
    case "warning":
      return "border-l-2 border-l-amber-400";
    case "success":
      return "border-l-2 border-l-emerald-400/80";
    case "info":
      return "border-l-2 border-l-cyan-400/70";
    default:
      return "border-l-2 border-l-border-subtle";
  }
}

// ── Single Expandable Merged Action Row ──────────────────────────────────────

function StoryActionRow({
  action,
  showTelemetry,
  isActive,
  onSelectAction,
  registerRef,
  onZoomImage,
}: {
  action: StoryActionItem;
  showTelemetry: boolean;
  isActive?: boolean;
  onSelectAction?: (actionKey: string) => void;
  registerRef?: (actionKey: string, el: HTMLDivElement | null) => void;
  onZoomImage: (url: string, caption: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);

  const hasDetails = Boolean(
    action.thinkingText ||
      action.toolArgs ||
      action.toolResult ||
      action.toolError ||
      action.responseText ||
      action.screenshotUrl ||
      (showTelemetry && action.contextManifest && action.contextManifest.length > 0)
  );

  const isHighlightedErr = action.tone === "error";
  const isHighlightedWarn = action.tone === "warning" || action.isDetachedAfterTimeout;

  return (
    <div
      ref={(el) => registerRef?.(action.key, el)}
      className={`rounded-lg border transition-all ${
        isActive
          ? "border-accent-cyan/70 bg-accent-cyan/10 ring-1 ring-accent-cyan/50 shadow-[0_0_16px_rgba(56,189,248,0.12)]"
          : "border-border-subtle/60 bg-bg-primary/45"
      } ${leftAccentClass(action)}`}
    >
      <button
        type="button"
        onClick={() => {
          onSelectAction?.(action.key);
          if (hasDetails) setExpanded((prev) => !prev);
        }}
        className={`w-full text-left px-3 py-2 flex items-center gap-3 min-w-0 ${
          hasDetails || onSelectAction ? "cursor-pointer hover:bg-bg-tertiary/35" : "cursor-default"
        }`}
      >
        {/* Elapsed offset */}
        <span className="w-11 shrink-0 font-mono text-[0.68rem] text-text-muted tabular-nums">
          +{action.elapsedLabel}
        </span>

        {/* Action icon + title */}
        <span className="shrink-0 text-xs w-4 text-center">{action.icon}</span>
        <span
          className={`text-xs font-medium truncate min-w-0 ${
            isHighlightedErr
              ? "text-rose-200"
              : isHighlightedWarn
                ? "text-amber-200"
                : "text-text-primary"
          }`}
          title={action.title}
        >
          {action.title}
        </span>

        {/* Detached post-timeout pill */}
        {action.isDetachedAfterTimeout && (
          <span className="shrink-0 text-[0.6rem] font-mono px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/35 text-amber-200">
            detached
          </span>
        )}

        {/* Clickable HITL pill */}
        {action.hitlTransactionId && (
          <Link
            href="/hitl"
            onClick={(e) => e.stopPropagation()}
            className="shrink-0 text-[0.6rem] font-mono px-1.5 py-0.5 rounded bg-emerald-500/15 border border-emerald-500/35 text-emerald-300 hover:bg-emerald-500/25 transition-colors"
            title={`Review staged transaction #${action.hitlTransactionId} in HITL Queue`}
          >
            HITL #{action.hitlTransactionId} ↗
          </Link>
        )}

        {/* Muted 1-line outcome summary */}
        {action.subtitle && !action.hitlTransactionId && (
          <span className="hidden sm:inline text-[0.7rem] text-text-muted truncate min-w-0 flex-1">
            {action.subtitle}
          </span>
        )}
        {(!action.subtitle || action.hitlTransactionId) && <span className="flex-1" />}

        {/* Right rail: screenshot hint, telemetry (opt-in), duration, chevron */}
        <div className="flex items-center gap-2 shrink-0 font-mono text-[0.65rem] text-text-muted">
          {action.screenshotUrl && (
            <span title="Captured Set-of-Mark screenshot" className="text-text-secondary">
              📸
            </span>
          )}
          {showTelemetry && (action.inputTokens > 0 || action.outputTokens > 0) && (
            <span className="hidden md:inline text-text-muted">
              {(action.inputTokens + action.outputTokens).toLocaleString()} tok
            </span>
          )}
          {showTelemetry && action.costUsd > 0 && (
            <span className="hidden md:inline text-text-secondary">
              {formatCostCompact(action.costUsd)}
            </span>
          )}
          {showTelemetry && action.shortCallId && (
            <span className="hidden lg:inline opacity-70" title={`Call ID: ${action.callId || action.shortCallId}`}>
              #{action.shortCallId}
            </span>
          )}
          {action.durationLabel && (
            <span className="w-12 text-right tabular-nums text-text-secondary">
              {action.durationLabel}
            </span>
          )}
          {hasDetails && (
            <span className="w-3 text-center text-text-muted/80">{expanded ? "▾" : "▸"}</span>
          )}
        </div>
      </button>

      {/* Progressive-disclosure detail drawer */}
      {expanded && hasDetails && (
        <div className="px-3 pb-3 pt-2 border-t border-border-subtle/50 space-y-2.5 text-xs">
          {action.thinkingText && (
            <div className="rounded-lg border border-amber-500/20 bg-amber-500/5 p-2.5 space-y-1">
              <div className="text-[0.62rem] font-mono uppercase tracking-wider text-amber-300/90">
                Reasoning
              </div>
              <MarkdownMessage content={action.thinkingText} openInNewTab={true} />
            </div>
          )}

          {action.screenshotUrl && (
            <button
              type="button"
              onClick={() => onZoomImage(action.screenshotUrl!, action.title)}
              className="block max-w-md rounded-lg overflow-hidden border border-border-subtle hover:border-accent-cyan cursor-zoom-in"
            >
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={resolveImageUrl(action.screenshotUrl)}
                alt={action.title}
                className="w-full h-auto max-h-56 object-contain bg-black"
              />
            </button>
          )}

          {action.toolArgs && Object.keys(action.toolArgs).length > 0 && (
            <div className="space-y-1">
              <div className="text-[0.62rem] font-mono uppercase tracking-wider text-text-muted">
                Arguments
              </div>
              <pre className="p-2.5 rounded-lg bg-bg-secondary/90 border border-border-subtle font-mono text-[0.7rem] text-text-secondary whitespace-pre-wrap break-words max-h-56 overflow-y-auto">
                {JSON.stringify(action.toolArgs, null, 2)}
              </pre>
            </div>
          )}

          {action.toolError && (
            <div className="space-y-1">
              <div className="text-[0.62rem] font-mono uppercase tracking-wider text-rose-300">
                Error
              </div>
              <pre className="p-2.5 rounded-lg bg-rose-950/25 border border-rose-500/30 font-mono text-[0.7rem] text-rose-200 whitespace-pre-wrap break-words max-h-56 overflow-y-auto">
                {action.toolError}
              </pre>
            </div>
          )}

          {action.toolResult && (
            <div className="space-y-1">
              <div className="text-[0.62rem] font-mono uppercase tracking-wider text-text-muted">
                Output ({formatCharsAndTokens(action.toolResult.length)})
              </div>
              <pre className="p-2.5 rounded-lg bg-bg-secondary/90 border border-border-subtle font-mono text-[0.7rem] text-text-primary whitespace-pre-wrap break-words max-h-72 overflow-y-auto">
                {action.toolResult}
              </pre>
            </div>
          )}

          {action.responseText && (
            <div className="p-3 rounded-lg bg-bg-secondary/80 border border-border-subtle text-text-primary">
              <MarkdownMessage content={action.responseText} openInNewTab={true} />
            </div>
          )}

          {showTelemetry && (
            <div className="space-y-2 pt-1 border-t border-border-subtle/40">
              <div className="flex items-center gap-3 flex-wrap text-[0.64rem] font-mono text-text-muted">
                {action.llmCallId && <span>llm: {action.llmCallId}</span>}
                {action.callId && <span>call: {action.callId}</span>}
                {action.rawEventIds.length > 0 && (
                  <span>events: {action.rawEventIds.join(", ")}</span>
                )}
              </div>
              {action.contextManifest && action.contextManifest.length > 0 && (
                <ContextManifestInspector
                  manifest={action.contextManifest}
                  summary={action.contextSummary}
                  title="Wire-Level Context Manifest"
                />
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// ── Inline Delegation & Sequential Relay Baton Block ─────────────────────────

function DelegationChainCard({
  chain,
  showTelemetry,
  activeActionKey,
  onSelectAction,
  registerActionRef,
  controlledLegId,
  onSelectLeg,
  onZoomImage,
}: {
  chain: DelegationChain;
  showTelemetry: boolean;
  activeActionKey?: string | null;
  onSelectAction?: (actionKey: string) => void;
  registerActionRef?: (actionKey: string, el: HTMLDivElement | null) => void;
  controlledLegId?: string | null | undefined;
  onSelectLeg?: (chainId: string, legAgentId: string | null) => void;
  onZoomImage: (url: string, caption: string) => void;
}) {
  // Default-select the most informative leg (detached/blocked/timeout/finding) so anomalies surface immediately
  const defaultLegId = useMemo(() => {
    const anomaly = chain.legs.find(
      (l) => l.isDetachedAfterTimeout || l.status === "blocked" || l.status === "timeout" || l.status === "error"
    );
    if (anomaly) return anomaly.agentId;
    const withFinding = chain.legs.find((l) => l.findingsCount > 0);
    if (withFinding) return withFinding.agentId;
    return null;
  }, [chain.legs]);

  const [localSelectedLegId, setLocalSelectedLegId] = useState<string | null>(defaultLegId);
  const [goalExpanded, setGoalExpanded] = useState<boolean>(false);

  const selectedLegId = controlledLegId !== undefined ? controlledLegId : localSelectedLegId;
  const activeLeg: DelegationLeg | null =
    selectedLegId ? chain.legs.find((l) => l.agentId === selectedLegId) ?? null : null;

  const handleToggleLeg = (agentId: string) => {
    const next = selectedLegId === agentId ? null : agentId;
    if (onSelectLeg) {
      onSelectLeg(chain.id, next);
    } else {
      setLocalSelectedLegId(next);
    }
  };

  return (
    <div className="ml-3 sm:ml-6 mt-1.5 rounded-xl border border-border-subtle bg-bg-secondary/55 border-l-2 border-l-fuchsia-400/60 p-3 space-y-2.5">
      {/* Shared goal shown ONCE instead of duplicated across every relay leg */}
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-[0.65rem] font-mono uppercase tracking-wider text-text-muted">
              {chain.kind === "browser_relay"
                ? `Sequential Relay · ${chain.legs.length} leg${chain.legs.length === 1 ? "" : "s"}`
                : `Subagent Worker${chain.legs.length > 1 ? `s (${chain.legs.length})` : ""}`}
            </span>
            <InfoHelpTip
              title={chain.kind === "browser_relay" ? "Sequential Relay Baton Chain" : "Delegated Subagent Worker"}
              summary={
                chain.kind === "browser_relay"
                  ? "Multi-step browser work rotates through bounded cheap-model legs (Leg 1 → Leg 2 → ...) instead of bloating the Head Agent's context window. All legs share one goal shown above."
                  : "An isolated subagent executed this subtask with its own fresh context window and returned only its synthesis to the Head Agent."
              }
              bullets={
                chain.kind === "browser_relay"
                  ? [
                      "Click any leg pill below to inspect its baton summary and inner steps.",
                      "Findings save to an append-only cache ledger at 0 browser-step cost.",
                      "⚠ Detached indicates a leg kept running after its parent call timed out (fixed by cooperative batch cancellation on new runs).",
                    ]
                  : ["Click the worker pill to inspect its inner tool calls and reasoning."]
              }
            />
            <span
              className={`text-[0.62rem] font-mono px-1.5 py-0.5 rounded-full border ${getOutcomeStatusBadgeClass(chain.status)}`}
            >
              {chain.statusLabel}
            </span>
            {chain.hasDetachedActivity && (
              <span className="text-[0.62rem] font-mono px-1.5 py-0.5 rounded-full border bg-amber-500/15 border-amber-500/35 text-amber-200">
                ⚠ Ran after parent timeout
              </span>
            )}
            {chain.totalFindingsCount > 0 && (
              <span className="text-[0.62rem] font-mono px-1.5 py-0.5 rounded-full border bg-emerald-500/10 border-emerald-500/25 text-emerald-300">
                📌 {chain.totalFindingsCount} finding{chain.totalFindingsCount === 1 ? "" : "s"}
              </span>
            )}
          </div>
          {chain.goal && (
            <button
              type="button"
              onClick={() => setGoalExpanded((p) => !p)}
              className="text-left text-xs text-text-secondary hover:text-text-primary transition-colors cursor-pointer block w-full"
              title="Click to toggle full goal prompt"
            >
              <span className={goalExpanded ? "whitespace-pre-wrap break-words" : "line-clamp-2"}>
                {chain.goal}
              </span>
            </button>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0 font-mono text-[0.65rem] text-text-muted">
          {chain.totalDurationLabel && <span>{chain.totalDurationLabel}</span>}
          {showTelemetry && chain.totalCostUsd > 0 && (
            <span className="text-text-secondary">{formatCostCompact(chain.totalCostUsd)}</span>
          )}
        </div>
      </div>

      {/* Horizontal Relay Baton Strip (Leg 1 -> Leg 2 -> Leg 3 -> Leg 4) */}
      <div className="flex items-center gap-1.5 flex-wrap">
        {chain.legs.map((leg, idx) => {
          const isSelected = leg.agentId === activeLeg?.agentId;
          const legLabel =
            leg.legNumber !== null
              ? `Leg ${leg.legNumber}${leg.maxRelays ? `/${leg.maxRelays}` : ""}`
              : leg.agentLabel;
          return (
            <div key={leg.agentId} className="flex items-center gap-1.5">
              {idx > 0 && <span className="text-text-muted/60 text-xs font-mono">→</span>}
              <button
                type="button"
                onClick={() => handleToggleLeg(leg.agentId)}
                className={`px-2.5 py-1.5 rounded-lg border text-left transition-all cursor-pointer flex items-center gap-1.5 text-[0.68rem] font-mono ${
                  isSelected
                    ? "bg-bg-tertiary border-accent-cyan/60 text-text-primary shadow-sm"
                    : leg.isDetachedAfterTimeout
                      ? "bg-amber-500/10 border-amber-500/35 text-amber-200 hover:bg-amber-500/15"
                      : "bg-bg-primary/60 border-border-subtle text-text-secondary hover:text-text-primary hover:border-border-subtle/90"
                }`}
              >
                <span className="font-semibold">{legLabel}</span>
                <span className={`px-1 py-0.2 rounded text-[0.58rem] border ${getOutcomeStatusBadgeClass(leg.status)}`}>
                  {leg.statusLabel}
                </span>
                {leg.isDetachedAfterTimeout && (
                  <span className="text-[0.58rem] text-amber-300" title="Executed after parent call returned/timed out">
                    ⚠
                  </span>
                )}
                {leg.findingsCount > 0 && <span className="text-[0.6rem]">📌</span>}
                <span className="text-text-muted text-[0.6rem]">{leg.toolCallsCount}</span>
                {showTelemetry && leg.costUsd > 0 && (
                  <span className="text-text-muted text-[0.6rem]">{formatCostCompact(leg.costUsd)}</span>
                )}
              </button>
            </div>
          );
        })}
      </div>

      {/* Selected Leg Expanded Baton Note + Inner Actions */}
      {activeLeg && (
        <div className="pt-2 border-t border-border-subtle/50 space-y-2">
          <div className="flex items-center justify-between gap-2 flex-wrap text-[0.68rem] font-mono text-text-muted">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-text-primary font-semibold">{activeLeg.agentLabel}</span>
              <span>({activeLeg.agentId})</span>
              {activeLeg.modelName && <span>· {activeLeg.modelName}</span>}
              {activeLeg.durationLabel && <span>· {activeLeg.durationLabel}</span>}
            </div>
            {showTelemetry && (
              <span>
                {(activeLeg.inputTokens + activeLeg.outputTokens).toLocaleString()} tok
                {activeLeg.costUsd > 0 ? ` · ${formatCostCompact(activeLeg.costUsd)}` : ""}
              </span>
            )}
          </div>

          {(activeLeg.batonSummary || activeLeg.batonRemaining) && (
            <div className="rounded-lg border border-border-subtle bg-bg-primary/60 p-2.5 text-xs space-y-1">
              {activeLeg.batonSummary && (
                <p className="text-text-secondary leading-relaxed">
                  <span className="font-mono text-[0.62rem] uppercase text-text-muted mr-1.5">
                    Baton:
                  </span>
                  {activeLeg.batonSummary}
                </p>
              )}
              {activeLeg.batonRemaining && (
                <p className="text-[0.72rem] font-mono text-text-muted">
                  Next: {activeLeg.batonRemaining}
                </p>
              )}
            </div>
          )}

          <div className="space-y-1">
            {activeLeg.actions.map((subAct) => (
              <StoryActionRow
                key={subAct.key}
                action={subAct}
                showTelemetry={showTelemetry}
                isActive={activeActionKey === subAct.key}
                onSelectAction={onSelectAction}
                registerRef={registerActionRef}
                onZoomImage={onZoomImage}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ── Collapsible Phase Group ──────────────────────────────────────────────────

function StoryPhaseSection({
  phase,
  isOpen,
  onToggle,
  showTelemetry,
  activeActionKey,
  onSelectAction,
  registerActionRef,
  selectedLegByChain,
  onSelectLegForChain,
  showPhaseHelp,
  onZoomImage,
}: {
  phase: StoryPhase;
  isOpen: boolean;
  onToggle: () => void;
  showTelemetry: boolean;
  activeActionKey?: string | null;
  onSelectAction?: (actionKey: string) => void;
  registerActionRef?: (actionKey: string, el: HTMLDivElement | null) => void;
  selectedLegByChain?: Record<string, string | null>;
  onSelectLegForChain?: (chainId: string, legAgentId: string | null) => void;
  showPhaseHelp?: boolean;
  onZoomImage: (url: string, caption: string) => void;
}) {
  return (
    <section className="rounded-xl border border-border-subtle/75 bg-bg-secondary/35 overflow-hidden">
      <div
        role="button"
        tabIndex={0}
        onClick={onToggle}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onToggle();
          }
        }}
        className="w-full px-4 py-2.5 flex items-center justify-between gap-3 text-left hover:bg-bg-tertiary/30 transition-colors cursor-pointer"
      >
        <div className="flex items-center gap-2.5 min-w-0 flex-wrap">
          <span className="w-5 h-5 rounded-full bg-bg-tertiary border border-border-subtle text-[0.65rem] font-mono text-text-secondary flex items-center justify-center shrink-0">
            {phase.index}
          </span>
          <h3 className="text-xs font-semibold text-text-primary truncate">{phase.title}</h3>
          {showPhaseHelp && (
            <InfoHelpTip
              title="Execution Phases"
              summary="Consecutive actions touching the same surface or website hostname automatically group into collapsible chapters so long runs stay readable."
            />
          )}
          <span className="text-[0.66rem] font-mono text-text-muted">
            {phase.actionCount} action{phase.actionCount === 1 ? "" : "s"}
          </span>
          {phase.hasDetachedActivity && (
            <span className="text-[0.6rem] font-mono px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/35 text-amber-200">
              detached worker
            </span>
          )}
          {phase.warningCount > 0 && !phase.hasDetachedActivity && (
            <span className="text-[0.6rem] font-mono px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/35 text-amber-200">
              {phase.warningCount} warning{phase.warningCount === 1 ? "" : "s"}
            </span>
          )}
          {phase.errorCount > 0 && (
            <span className="text-[0.6rem] font-mono px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-500/35 text-rose-200">
              {phase.errorCount} error{phase.errorCount === 1 ? "" : "s"}
            </span>
          )}
          {phase.findingsCount > 0 && (
            <span className="text-[0.6rem] font-mono px-1.5 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/25 text-emerald-300">
              {phase.findingsCount} finding{phase.findingsCount === 1 ? "" : "s"}
            </span>
          )}
          {phase.hitlIds.map((id) => (
            <span
              key={id}
              className="text-[0.6rem] font-mono px-1.5 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/25 text-emerald-300"
            >
              HITL #{id}
            </span>
          ))}
        </div>

        <div className="flex items-center gap-2.5 shrink-0 font-mono text-[0.66rem] text-text-muted">
          <span className="tabular-nums">{phase.timeRangeLabel}</span>
          {phase.durationLabel && <span className="text-text-secondary">· {phase.durationLabel}</span>}
          {showTelemetry && phase.costUsd > 0 && (
            <span className="text-text-secondary">· {formatCostCompact(phase.costUsd)}</span>
          )}
          <span className="w-3 text-center">{isOpen ? "▾" : "▸"}</span>
        </div>
      </div>

      {isOpen && (
        <div className="px-3 pb-3 pt-1.5 space-y-1.5 border-t border-border-subtle/40">
          {phase.actions.map((act) => (
            <div key={act.key}>
              <StoryActionRow
                action={act}
                showTelemetry={showTelemetry}
                isActive={activeActionKey === act.key}
                onSelectAction={onSelectAction}
                registerRef={registerActionRef}
                onZoomImage={onZoomImage}
              />
              {act.delegationChain && (
                <DelegationChainCard
                  chain={act.delegationChain}
                  showTelemetry={showTelemetry}
                  activeActionKey={activeActionKey}
                  onSelectAction={onSelectAction}
                  registerActionRef={registerActionRef}
                  controlledLegId={
                    selectedLegByChain && Object.prototype.hasOwnProperty.call(selectedLegByChain, act.delegationChain.id)
                      ? selectedLegByChain[act.delegationChain.id]
                      : undefined
                  }
                  onSelectLeg={onSelectLegForChain}
                  onZoomImage={onZoomImage}
                />
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

// ── Main Exported Storyline Component ────────────────────────────────────────

export interface AuditStoryTimelineProps {
  events: TraceEvent[];
  runId?: string;
  runStatus?: string | null;
  latencySeconds?: number | null;
  precomputedStoryline?: ReturnType<typeof buildAuditStoryline>;
  activeActionKey?: string | null;
  onSelectAction?: (actionKey: string) => void;
  registerActionRef?: (actionKey: string, el: HTMLDivElement | null) => void;
  forcedOpenPhases?: Record<string, boolean>;
  selectedLegByChain?: Record<string, string | null>;
  onSelectLegForChain?: (chainId: string, legAgentId: string | null) => void;
  browserStepsCount?: number;
  onOpenBrowserReplay?: () => void;
}

const AuditStoryTimeline = memo(function AuditStoryTimeline({
  events,
  runId,
  runStatus,
  latencySeconds,
  precomputedStoryline,
  activeActionKey,
  onSelectAction,
  registerActionRef,
  forcedOpenPhases,
  selectedLegByChain,
  onSelectLegForChain,
  browserStepsCount = 0,
  onOpenBrowserReplay,
}: AuditStoryTimelineProps) {
  const computedStoryline = useMemo(
    () =>
      precomputedStoryline ??
      buildAuditStoryline(events, {
        runStatus,
        latencySeconds,
        runIdPrefix: runId ? `${runId}:` : undefined,
      }),
    [precomputedStoryline, events, runStatus, latencySeconds, runId]
  );
  const storyline = computedStoryline;

  // Track explicitly toggled phases (`true` = collapsed); default all phases open for immediate scanning
  const [collapsedPhases, setCollapsedPhases] = useState<Record<string, boolean>>({});
  const [showTelemetry, setShowTelemetry] = useState<boolean>(false);
  const [lightbox, setLightbox] = useState<{ url: string; caption: string } | null>(null);

  const togglePhase = (id: string) => {
    setCollapsedPhases((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const isPhaseOpen = (id: string) =>
    Boolean(forcedOpenPhases?.[id]) || !collapsedPhases[id];

  const allCollapsed =
    storyline.phases.length > 0 && storyline.phases.every((p) => !isPhaseOpen(p.id));

  const toggleAllPhases = () => {
    if (allCollapsed) {
      setCollapsedPhases({});
    } else {
      const next: Record<string, boolean> = {};
      for (const ph of storyline.phases) next[ph.id] = true;
      setCollapsedPhases(next);
    }
  };

  const { digest } = storyline;

  if (events.length === 0) {
    return (
      <div className="rounded-xl border border-border-subtle bg-bg-secondary/40 p-8 text-center text-xs text-text-muted">
        No execution trace events recorded for this run yet.
      </div>
    );
  }

  return (
    <div className="space-y-3.5">
      {/* ── Calm Executive Summary Strip ── */}
      <div className="rounded-xl border border-border-subtle bg-bg-secondary/55 px-4 py-3 flex items-center justify-between gap-3 flex-wrap">
        <div className="flex items-center gap-2.5 flex-wrap text-xs">
          <span className="font-semibold text-text-primary">
            {digest.totalActions} action{digest.totalActions === 1 ? "" : "s"} in {digest.phasesCount} phase{digest.phasesCount === 1 ? "" : "s"}
          </span>
          <span className="text-[0.68rem] font-mono text-text-muted">
            ({digest.totalWireEvents} wire events condensed)
          </span>
          <InfoHelpTip
            title="4:1 Wire-to-Action Coalescing"
            summary="Raw traces emit 4+ low-level events per action (llm_call, token receipt, reasoning, tool_call, tool_result). Timeline merges each bundle into one expandable row."
          />
          {digest.relayLegsCount > 0 && (
            <span className="text-[0.65rem] font-mono px-2 py-0.5 rounded-full bg-bg-tertiary border border-border-subtle text-text-secondary">
              {digest.relayLegsCount} relay leg{digest.relayLegsCount === 1 ? "" : "s"}
            </span>
          )}
          {digest.rootStatus === "recovered" && (
            <span className="text-[0.65rem] font-mono px-2 py-0.5 rounded-full border bg-amber-500/15 border-amber-500/35 text-amber-200">
              {digest.rootStatusLabel}
            </span>
          )}
          {digest.detachedWorkersCount > 0 && (
            <span className="text-[0.65rem] font-mono px-2 py-0.5 rounded-full border bg-amber-500/15 border-amber-500/35 text-amber-200">
              ⚠ {digest.detachedWorkersCount} detached leg{digest.detachedWorkersCount === 1 ? "" : "s"}
            </span>
          )}
          {storyline.hitlArtifacts.map((h) => (
            <Link
              key={h.transactionId}
              href="/hitl"
              className="text-[0.65rem] font-mono px-2 py-0.5 rounded-full border bg-emerald-500/10 border-emerald-500/30 text-emerald-300 hover:bg-emerald-500/20 transition-colors"
            >
              HITL #{h.transactionId} ↗
            </Link>
          ))}
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          {browserStepsCount > 0 && onOpenBrowserReplay && (
            <button
              type="button"
              onClick={onOpenBrowserReplay}
              className="px-2.5 py-1 rounded-lg border border-emerald-500/35 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20 text-[0.68rem] font-medium transition-colors cursor-pointer"
            >
              Browser Replay ({browserStepsCount}) →
            </button>
          )}
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => setShowTelemetry((prev) => !prev)}
              className={`px-2.5 py-1 rounded-lg border text-[0.68rem] font-mono transition-colors cursor-pointer ${
                showTelemetry
                  ? "bg-accent-cyan/15 border-accent-cyan/40 text-accent-cyan"
                  : "bg-bg-primary/60 border-border-subtle text-text-muted hover:text-text-primary"
              }`}
              title="Toggle inline tokens, USD cost, call IDs, and context manifests"
            >
              Telemetry: {showTelemetry ? "On" : "Off"}
            </button>
            <InfoHelpTip
              title="Telemetry Detail Toggle"
              summary="Off keeps each row calm and focused on what the agent did. On reveals per-action token counts, USD cost, call/event IDs, and lazy-loaded SHA-256 context manifests."
            />
          </div>
          {storyline.phases.length > 1 && (
            <button
              type="button"
              onClick={toggleAllPhases}
              className="px-2.5 py-1 rounded-lg border border-border-subtle bg-bg-primary/60 text-text-muted hover:text-text-primary text-[0.68rem] transition-colors cursor-pointer"
            >
              {allCollapsed ? "Expand All" : "Collapse All"}
            </button>
          )}
        </div>
      </div>

      {/* ── Ordered Execution Phases ── */}
      <div className="space-y-2.5">
        {storyline.phases.map((phase, phIdx) => (
          <StoryPhaseSection
            key={phase.id}
            phase={phase}
            isOpen={isPhaseOpen(phase.id)}
            onToggle={() => togglePhase(phase.id)}
            showTelemetry={showTelemetry}
            activeActionKey={activeActionKey}
            onSelectAction={onSelectAction}
            registerActionRef={registerActionRef}
            selectedLegByChain={selectedLegByChain}
            onSelectLegForChain={onSelectLegForChain}
            showPhaseHelp={phIdx === 0}
            onZoomImage={(url, caption) => setLightbox({ url, caption })}
          />
        ))}
      </div>

      {/* Orphan chains (only shown when a subagent could not be paired to a parent call) */}
      {storyline.orphanChains.length > 0 && (
        <div className="space-y-2">
          <div className="text-[0.65rem] font-mono uppercase tracking-wider text-text-muted px-1">
            Unpaired Delegations
          </div>
          {storyline.orphanChains.map((chain) => (
            <DelegationChainCard
              key={chain.id}
              chain={chain}
              showTelemetry={showTelemetry}
              activeActionKey={activeActionKey}
              onSelectAction={onSelectAction}
              registerActionRef={registerActionRef}
              controlledLegId={
                selectedLegByChain && Object.prototype.hasOwnProperty.call(selectedLegByChain, chain.id)
                  ? selectedLegByChain[chain.id]
                  : undefined
              }
              onSelectLeg={onSelectLegForChain}
              onZoomImage={(url, caption) => setLightbox({ url, caption })}
            />
          ))}
        </div>
      )}

      {lightbox && (
        <BrowserScreenshotLightbox
          imageUrl={lightbox.url}
          caption={lightbox.caption}
          onClose={() => setLightbox(null)}
        />
      )}
    </div>
  );
});

export default AuditStoryTimeline;
