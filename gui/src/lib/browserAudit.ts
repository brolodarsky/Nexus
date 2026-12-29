/**
 * browserAudit.ts — Client-side parser, normalizer, and timeline grouper for Visual Browser Replay.
 *
 * Consumes structured `data.browser_audit` payloads emitted by `src/nexus/shared_tools/browser_audit.py`
 * (and deterministically falls back to parsing Markdown outputs on historical traces) so both
 * `/audit`'s dedicated Browser Replay tab and `/chat`'s Thinking Panel render crisp Set-of-Mark
 * screenshots, action sequences, DOM state deltas, 2D spatial layout minimaps, form-fill diffs,
 * findings, and relay baton handoffs.
 */

import type { TraceEvent } from "@/lib/api/stream";

export type BrowserActionKind =
  | "read"
  | "slice"
  | "navigate"
  | "click"
  | "hover"
  | "scroll"
  | "fill_form"
  | "open_tabs"
  | "close_tabs"
  | "record_finding"
  | "relay_handoff"
  | "stuck_abort"
  | "task_receipt";

export interface BrowserAuditScreenshot {
  url: string;
  path?: string;
  width?: number;
  height?: number;
  bytes?: number;
  annotated_count?: number;
}

export interface BrowserLayoutRegion {
  kind: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface BrowserAuditLayout {
  archetype: string;
  annotated_count: number;
  total_refs: number;
  in_viewport_refs: number;
  above_fold_refs: number;
  below_fold_refs: number;
  viewport_width: number;
  viewport_height: number;
  scroll_height: number;
  pages_tall: number;
  regions: BrowserLayoutRegion[];
}

export interface BrowserFillOutcome {
  ref: string;
  label?: string;
  status: string;
  value_preview?: string;
  fill_method?: string | null;
  reason?: string | null;
}

export interface BrowserSavedMediaItem {
  url: string;
  kind?: string;
  mime_type?: string;
  alt?: string;
}

export interface BrowserAuditPayload {
  schema_version?: number;
  source?: string;
  action_kind: BrowserActionKind | string;
  action_status: string;
  ok: boolean;
  tab_id?: number | null;
  tab_count?: number;
  profile_label?: string | null;
  url?: string;
  title?: string | null;
  target_ref?: string | null;
  target_label?: string | null;
  reason?: string | null;
  cache_delta?: string | null;
  cache_key?: string | null;
  char_count?: number;
  collapsed_disclosures?: number;
  scroll_percent?: number | null;
  screenshot?: BrowserAuditScreenshot | null;
  screenshot_error?: string | null;
  saved_media?: BrowserSavedMediaItem[];
  layout?: BrowserAuditLayout | null;
  layout_summary?: string | null;
  dom_preview?: string | null;
  fill_outcomes?: BrowserFillOutcome[];
  filled_count?: number;
  blocked_count?: number;
  skipped_count?: number;
  not_found_count?: number;
  submit_search?: boolean;
  urls?: string[];
  finding?: {
    index: number;
    title: string;
    content: string;
    source_url?: string | null;
  };
  baton?: {
    status: string;
    summary: string;
    remaining_steps?: string;
    reason?: string | null;
  };
  duration_ms?: number | null;
  task_id?: string | null;
  leg?: number | null;
  max_relays?: number | null;
  step_in_leg?: number | null;
  stuck_strike?: number;
  total_steps?: number;
  findings_count?: number;
  draft_fills_count?: number;
}

export interface BrowserAuditTimelineStep {
  key: string;
  eventIndex: number;
  eventId?: string;
  agentId: string;
  agentLabel: string;
  toolName: string;
  timestamp: string;
  elapsedSeconds: number;
  audit: BrowserAuditPayload;
  callArgs: Record<string, unknown> | null;
  rationaleText: string | null;
  urlTransitioned: boolean;
  previousUrl: string | null;
  fallbackScreenshotUrl: string | null;
}

export interface BrowserRelayGroup {
  id: string; // Globally unique React key per chronological segment (adds `--seg-N` on repeated interleaved/multi-run segments)
  groupKey: string; // Logical relay-leg or direct-agent key used solely to merge contiguous steps
  label: string;
  leg: number | null;
  maxRelays: number | null;
  agentId: string;
  steps: BrowserAuditTimelineStep[];
}

export interface BrowserTimelineSummary {
  steps: BrowserAuditTimelineStep[];
  groups: BrowserRelayGroup[];
  screenshotCount: number;
  relayCount: number;
  distinctRelayLegCount: number; // Unique (task_id, leg) count across relay legs (immune to interleaved Head Agent reads)
  changedCount: number;
  unchangedCount: number;
  blockedCount: number;
  filledFieldsCount: number;
  findingsCount: number;
  tabsTouched: number[];
  domainsTouched: string[];
  cacheKeys: string[];
  totalDurationMs: number;
}

const BROWSER_MEDIA_API_PREFIX = "/api/agents/browser-media";
const ALLOWED_EXT_RE = /\.(jpg|jpeg|png|webp|gif)$/i;
const SAFE_SEGMENT_RE = /^[A-Za-z0-9._-]+$/;
const BROWSER_TOOL_SET = new Set([
  "read_browser_tabs",
  "fill_browser_form",
  "open_browser_tabs",
  "close_browser_tabs",
  "run_browser_task",
  "browser_step",
  "browser_fill",
  "record_finding",
  "complete_or_handoff",
]);

/**
 * Converts a local `logs/browser_media/<folder>/<filename>` path into the secure FastAPI URL
 * served at `GET /api/agents/browser-media/{folder}/{filename}` (returns `null` if unsafe).
 */
export function browserDiskPathToApiUrl(rawPath: string | null | undefined): string | null {
  if (!rawPath || typeof rawPath !== "string") return null;
  const cleaned = rawPath.trim().replace(/\\/g, "/");
  if (!cleaned) return null;

  let folder = "";
  let filename = "";
  if (cleaned.startsWith(`${BROWSER_MEDIA_API_PREFIX}/`)) {
    const parts = cleaned.slice(BROWSER_MEDIA_API_PREFIX.length + 1).split("/");
    if (parts.length !== 2) return null;
    [folder, filename] = parts;
  } else {
    const match = cleaned.match(/(?:^|\/)logs\/browser_media\/([^/]+)\/([^/]+)$/i);
    if (!match) return null;
    folder = match[1];
    filename = match[2];
  }

  if (
    !SAFE_SEGMENT_RE.test(folder) ||
    !SAFE_SEGMENT_RE.test(filename) ||
    folder.startsWith(".") ||
    filename.startsWith(".") ||
    folder.includes("..") ||
    filename.includes("..") ||
    !ALLOWED_EXT_RE.test(filename)
  ) {
    return null;
  }

  return `${BROWSER_MEDIA_API_PREFIX}/${folder}/${filename}`;
}

/**
 * Compact display metadata (emoji glyph, human label, badge tone) for each browser action kind.
 */
export function getBrowserActionMeta(kind: string): {
  icon: string;
  label: string;
  className: string;
} {
  switch (kind) {
    case "click":
      return { icon: "🖱️", label: "Click", className: "bg-emerald-500/15 text-emerald-300 border-emerald-500/35" };
    case "hover":
      return { icon: "🎯", label: "Hover", className: "bg-sky-500/15 text-sky-300 border-sky-500/35" };
    case "scroll":
      return { icon: "📜", label: "Scroll", className: "bg-indigo-500/15 text-indigo-300 border-indigo-500/35" };
    case "navigate":
      return { icon: "🧭", label: "Navigate", className: "bg-cyan-500/15 text-cyan-300 border-cyan-500/35" };
    case "slice":
      return { icon: "✂️", label: "DOM Slice", className: "bg-purple-500/15 text-purple-300 border-purple-500/35" };
    case "fill_form":
      return { icon: "✍️", label: "Draft Fill", className: "bg-blue-500/15 text-blue-300 border-blue-500/35" };
    case "open_tabs":
      return { icon: "➕", label: "Open Tabs", className: "bg-teal-500/15 text-teal-300 border-teal-500/35" };
    case "close_tabs":
      return { icon: "✖️", label: "Close Tabs", className: "bg-slate-500/20 text-slate-300 border-slate-500/35" };
    case "record_finding":
      return { icon: "📌", label: "Finding", className: "bg-amber-500/15 text-amber-300 border-amber-500/35" };
    case "relay_handoff":
      return { icon: "🔁", label: "Relay Baton", className: "bg-amber-500/20 text-amber-200 border-amber-400/45" };
    case "stuck_abort":
      return { icon: "⛔", label: "Stuck Abort", className: "bg-rose-500/20 text-rose-300 border-rose-500/45" };
    case "task_receipt":
      return { icon: "🧾", label: "Worker Receipt", className: "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/35" };
    default:
      return { icon: "👁️", label: "Read Tab", className: "bg-cyan-500/10 text-cyan-200 border-cyan-500/30" };
  }
}

/**
 * Normalizes a structured `data.browser_audit` payload or synthesizes one from legacy Markdown output.
 */
function parseLegacyBrowserMarkdown(
  toolName: string,
  resultText: string,
  callArgs: Record<string, unknown> | null
): BrowserAuditPayload | null {
  if (!resultText || !BROWSER_TOOL_SET.has(toolName)) return null;

  const tabIdMatch = resultText.match(/\[tab_id:\s*(\d+)\]/i);
  const urlMatch = resultText.match(/\*\*URL:\*\*\s*(https?:\/\/\S+)/i);
  const cacheMatch = resultText.match(/\*\*Cache Key:\*\*\s*`(cache:\/\/[^`]+)`/i);
  const stateMatch = resultText.match(/\*\*State:\*\*\s*([^\n|]+)/i);
  const shotMatch = resultText.match(
    /\*\*(?:Annotated |Final Annotated )?Screenshot:\*\*\s*`?([^`\n]+\.(?:jpg|jpeg|png|webp|gif))`?/i
  );
  const layoutMatch = resultText.match(/\*\*Layout:\*\*\s*([^\n]+)/i);
  const collapsedMatch = resultText.match(/Collapsed sections:\s*(\d+)/i);
  const scrollPctMatch = resultText.match(/\*\*Viewport:\*\*\s*(\d+)%/i);

  const shotUrl = shotMatch ? browserDiskPathToApiUrl(shotMatch[1]) : null;
  const stateText = (stateMatch?.[1] || "").toLowerCase();
  const cacheDelta = stateText.includes("unchanged")
    ? "unchanged"
    : stateText.includes("changed")
      ? "changed"
      : stateText.includes("sliced")
        ? "sliced"
        : stateText.includes("initial")
          ? "initial"
          : null;

  let actionKind: BrowserActionKind = "read";
  let targetRef: string | null = null;
  let targetLabel: string | null = null;
  let actionStatus = "ok";

  if (toolName === "fill_browser_form" || toolName === "browser_fill") {
    actionKind = "fill_form";
    const blocked = resultText.match(/(\d+)\s+blocked/i);
    const filled = resultText.match(/(\d+)\s+filled/i);
    const bCount = blocked ? Number(blocked[1]) : 0;
    const fCount = filled ? Number(filled[1]) : 0;
    actionStatus = bCount > 0 && fCount === 0 ? "blocked" : "ok";
    targetLabel = `${fCount} filled, ${bCount} blocked`;
    return {
      source: "legacy_parsed",
      action_kind: actionKind,
      action_status: actionStatus,
      ok: !resultText.startsWith("Error:") && !resultText.startsWith("❌"),
      tab_id: tabIdMatch ? Number(tabIdMatch[1]) : (typeof callArgs?.tab_id === "number" ? callArgs.tab_id : null),
      url: urlMatch?.[1] || "",
      target_label: targetLabel,
      filled_count: fCount,
      blocked_count: bCount,
      screenshot: shotUrl ? { url: shotUrl, path: shotMatch?.[1] } : null,
      dom_preview: resultText.slice(0, 1000),
    };
  }

  if (toolName === "open_browser_tabs") actionKind = "open_tabs";
  else if (toolName === "close_browser_tabs") actionKind = "close_tabs";
  else if (toolName === "run_browser_task") actionKind = "task_receipt";
  else if (toolName === "record_finding") actionKind = "record_finding";
  else if (toolName === "complete_or_handoff") actionKind = "relay_handoff";
  else if (callArgs?.click_ref) {
    actionKind = "click";
    targetRef = String(callArgs.click_ref);
  } else if (callArgs?.hover_ref) {
    actionKind = "hover";
    targetRef = String(callArgs.hover_ref);
  } else if (callArgs?.navigate_url) {
    actionKind = "navigate";
    targetLabel = String(callArgs.navigate_url);
  } else if (callArgs?.scroll_direction || Number(callArgs?.scroll_passes || 0) > 0) {
    actionKind = "scroll";
    targetLabel = `${String(callArgs?.scroll_direction || "down")} ×${Number(callArgs?.scroll_passes || 1)}`;
  } else if (callArgs?.selector || callArgs?.text_filter) {
    actionKind = "slice";
    targetLabel = String(callArgs.selector || callArgs.text_filter);
  }

  if (resultText.includes("⛔") || /status:\s*blocked/i.test(resultText)) {
    actionStatus = "blocked";
  } else if (resultText.startsWith("Error:") || resultText.startsWith("❌")) {
    actionStatus = "error";
  }

  return {
    source: "legacy_parsed",
    action_kind: actionKind,
    action_status: actionStatus,
    ok: actionStatus !== "error",
    tab_id: tabIdMatch ? Number(tabIdMatch[1]) : null,
    url: urlMatch?.[1] || "",
    target_ref: targetRef,
    target_label: targetLabel,
    cache_delta: cacheDelta,
    cache_key: cacheMatch?.[1] || null,
    collapsed_disclosures: collapsedMatch ? Number(collapsedMatch[1]) : 0,
    scroll_percent: scrollPctMatch ? Number(scrollPctMatch[1]) : null,
    screenshot: shotUrl ? { url: shotUrl, path: shotMatch?.[1] } : null,
    layout_summary: layoutMatch?.[1]?.trim() || null,
    dom_preview: resultText.slice(0, 1000),
  };
}

/**
 * Finds matching `tool_call` args and the nearest preceding `llm_thinking` / intermediate `llm_response`
 * from the same agent so the audit UI explains *why* each browser action happened.
 */
function findCallAndRationale(
  events: TraceEvent[],
  targetIndex: number,
  evt: TraceEvent
): { callArgs: Record<string, unknown> | null; rationaleText: string | null } {
  const data = (evt.data ?? {}) as Record<string, unknown>;
  const callId = typeof data.call_id === "string" ? data.call_id : null;
  const agentId = evt.agent_id || evt.agent || "nexus";

  let callArgs: Record<string, unknown> | null = null;
  let callIndex = targetIndex;

  if (evt.type === "tool_result" || evt.type === "tool_error") {
    for (let i = targetIndex - 1; i >= 0; i -= 1) {
      const prev = events[i];
      if (!prev || prev.type !== "tool_call") continue;
      const pData = (prev.data ?? {}) as Record<string, unknown>;
      const pCallId = typeof pData.call_id === "string" ? pData.call_id : null;
      if ((callId && pCallId === callId) || (!callId && pData.tool === data.tool && (prev.agent_id || prev.agent || "nexus") === agentId)) {
        callArgs = pData.args && typeof pData.args === "object" ? (pData.args as Record<string, unknown>) : null;
        callIndex = i;
        break;
      }
    }
  }

  let rationaleText: string | null = null;
  for (let i = callIndex - 1; i >= Math.max(0, callIndex - 8); i -= 1) {
    const prev = events[i];
    if (!prev) continue;
    if ((prev.agent_id || prev.agent || "nexus") !== agentId) continue;
    if (prev.type === "tool_result" || prev.type === "tool_error" || prev.type === "agent_start") break;
    if (prev.type === "llm_thinking") {
      const pData = (prev.data ?? {}) as Record<string, unknown>;
      const text = typeof pData.thinking === "string" ? pData.thinking : prev.message;
      if (text && text.trim()) {
        rationaleText = text.trim();
        break;
      }
    }
    if (prev.type === "llm_response" && !rationaleText) {
      const pData = (prev.data ?? {}) as Record<string, unknown>;
      const text = typeof pData.response === "string" ? pData.response : prev.message;
      if (text && text.trim() && text.trim() !== "(response received)") {
        rationaleText = text.trim();
      }
    }
  }

  return { callArgs, rationaleText };
}

/**
 * Extracts a single `BrowserAuditTimelineStep` from a trace event if it represents browser activity.
 * Safe to pass a 1-element `[evt]` array from `TraceStepCard` for inline card previews.
 */
export function extractBrowserAuditStep(
  evt: TraceEvent,
  index: number,
  allEvents: TraceEvent[]
): BrowserAuditTimelineStep | null {
  const data = (evt.data ?? {}) as Record<string, unknown>;
  const toolName = typeof data.tool === "string" ? data.tool : "";
  const rawAudit =
    data.browser_audit && typeof data.browser_audit === "object"
      ? (data.browser_audit as BrowserAuditPayload)
      : null;

  let audit: BrowserAuditPayload | null = rawAudit;
  if (!audit && evt.type === "tool_result" && BROWSER_TOOL_SET.has(toolName)) {
    const resultText = typeof data.result === "string" ? data.result : "";
    const { callArgs } = findCallAndRationale(allEvents, index, evt);
    audit = parseLegacyBrowserMarkdown(toolName, resultText, callArgs);
  }
  if (!audit) return null;

  const { callArgs, rationaleText } = findCallAndRationale(allEvents, index, evt);
  const agentId = evt.agent_id || evt.agent || "nexus";
  const agentLabel =
    agentId === "nexus" || evt.agent === "NexusAgent" || evt.agent === "Head Agent"
      ? "Head Agent"
      : evt.agent || agentId;

  // Normalize screenshot URL in case a stored trace only populated `path`
  const normalizedShot = audit.screenshot
    ? {
        ...audit.screenshot,
        url: audit.screenshot.url || browserDiskPathToApiUrl(audit.screenshot.path) || "",
      }
    : null;

  return {
    key: `${evt.id || "evt"}-${index}`,
    eventIndex: index,
    eventId: evt.id,
    agentId,
    agentLabel,
    toolName: toolName || String(audit.action_kind || "browser"),
    timestamp: evt.timestamp,
    elapsedSeconds: 0,
    audit: {
      ...audit,
      screenshot: normalizedShot && normalizedShot.url ? normalizedShot : null,
    },
    callArgs,
    rationaleText,
    urlTransitioned: false,
    previousUrl: null,
    fallbackScreenshotUrl: null,
  };
}

/**
 * Extracts, enriches, and groups all browser actions & screenshots across a run's `trace_events`.
 */
export function extractBrowserAuditTimeline(events: TraceEvent[]): BrowserTimelineSummary {
  const rawSteps: BrowserAuditTimelineStep[] = [];
  for (let i = 0; i < events.length; i += 1) {
    const step = extractBrowserAuditStep(events[i], i, events);
    if (step) rawSteps.push(step);
  }

  // If inner worker steps exist, hide the redundant top-level `task_receipt` wrapper unless there are no inner steps
  const hasInnerWorkerSteps = rawSteps.some(
    (s) => s.audit.source === "browser_worker" && s.audit.action_kind !== "task_receipt"
  );
  const steps = hasInnerWorkerSteps
    ? rawSteps.filter((s) => s.audit.action_kind !== "task_receipt")
    : rawSteps;

  const firstMs = steps[0]?.timestamp ? Date.parse(steps[0].timestamp) : NaN;
  const lastUrlByTab = new Map<number, string>();
  const lastShotByTab = new Map<number, string>();
  const tabsSet = new Set<number>();
  const domainsSet = new Set<string>();
  const cacheSet = new Set<string>();

  let screenshotCount = 0;
  let relayCount = 0;
  let changedCount = 0;
  let unchangedCount = 0;
  let blockedCount = 0;
  let filledFieldsCount = 0;
  let findingsCount = 0;
  let totalDurationMs = 0;

  for (const step of steps) {
    const tsMs = step.timestamp ? Date.parse(step.timestamp) : NaN;
    step.elapsedSeconds =
      Number.isFinite(firstMs) && Number.isFinite(tsMs)
        ? Math.max(0, Number(((tsMs - firstMs) / 1000).toFixed(1)))
        : 0;

    const a = step.audit;
    if (typeof a.duration_ms === "number" && Number.isFinite(a.duration_ms)) {
      totalDurationMs += a.duration_ms;
    }
    if (typeof a.tab_id === "number") {
      tabsSet.add(a.tab_id);
    }
    if (a.url) {
      try {
        domainsSet.add(new URL(a.url).hostname);
      } catch {
        // Ignore unparseable URL strings
      }
      if (typeof a.tab_id === "number") {
        const prevUrl = lastUrlByTab.get(a.tab_id) || null;
        if (prevUrl && prevUrl !== a.url) {
          step.urlTransitioned = true;
          step.previousUrl = prevUrl;
        }
        lastUrlByTab.set(a.tab_id, a.url);
      }
    }
    if (a.cache_key) {
      cacheSet.add(a.cache_key);
    }
    if (a.screenshot?.url) {
      screenshotCount += 1;
      if (typeof a.tab_id === "number") {
        lastShotByTab.set(a.tab_id, a.screenshot.url);
      }
    } else if (typeof a.tab_id === "number" && lastShotByTab.has(a.tab_id)) {
      step.fallbackScreenshotUrl = lastShotByTab.get(a.tab_id) || null;
    }

    if (a.cache_delta === "changed") changedCount += 1;
    else if (a.cache_delta === "unchanged") unchangedCount += 1;

    if (a.action_kind === "relay_handoff") relayCount += 1;
    else if (a.action_kind === "record_finding") findingsCount += 1;
    else if (a.action_kind === "fill_form") {
      filledFieldsCount += Number(a.filled_count || 0);
      blockedCount += Number(a.blocked_count || 0);
    }
    if (a.action_status === "blocked" && a.action_kind !== "fill_form") {
      blockedCount += 1;
    }
  }

  // Group chronologically by relay leg (or agent node for direct browser tool calls)
  // Track distinct `(task_id, leg)` tuples separately so interleaved direct reads never inflate relay leg counts
  const distinctRelayLegs = new Set<string>();
  // Track occurrences per logical `groupKey` so interleaved or multi-run segments never collide as duplicate React keys
  const groupOccurrences = new Map<string, number>();
  const groups: BrowserRelayGroup[] = [];
  for (const step of steps) {
    const leg = typeof step.audit.leg === "number" ? step.audit.leg : null;
    const maxRelays = typeof step.audit.max_relays === "number" ? step.audit.max_relays : null;
    if (leg !== null) {
      distinctRelayLegs.add(`${step.audit.task_id || step.agentId}::${leg}`);
    }
    const groupKey = leg !== null ? `leg-${leg}-${step.audit.task_id || step.agentId}` : `agent-${step.agentId}`;
    const lastGroup = groups[groups.length - 1];
    if (lastGroup && lastGroup.groupKey === groupKey) {
      lastGroup.steps.push(step);
    } else {
      const occurrence = (groupOccurrences.get(groupKey) ?? 0) + 1;
      groupOccurrences.set(groupKey, occurrence);
      groups.push({
        id: occurrence === 1 ? groupKey : `${groupKey}--seg-${occurrence}`,
        groupKey,
        label: leg !== null ? `Relay Leg ${leg}${maxRelays ? `/${maxRelays}` : ""}` : `${step.agentLabel} (Direct)`,
        leg,
        maxRelays,
        agentId: step.agentId,
        steps: [step],
      });
    }
  }

  return {
    steps,
    groups,
    screenshotCount,
    relayCount,
    distinctRelayLegCount: distinctRelayLegs.size,
    changedCount,
    unchangedCount,
    blockedCount,
    filledFieldsCount,
    findingsCount,
    tabsTouched: Array.from(tabsSet),
    domainsTouched: Array.from(domainsSet),
    cacheKeys: Array.from(cacheSet),
    totalDurationMs,
  };
}
