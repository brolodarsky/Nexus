/**
 * auditStoryline.ts — Pure storyline coalescer, relay-chain grouper, and truthful-status engine.
 *
 * Transforms flat, noisy wire-level `TraceEvent[]` streams (where one tool action emits 4+ events:
 * `llm_call`, token `info`, `llm_thinking`, `tool_call`, `tool_result`) into a calm, human-scannable
 * narrative hierarchy:
 *   Run Storyline -> StoryPhase[] -> StoryActionItem[] -> inline DelegationChain[] -> relay legs.
 *
 * Zero React or `@/` alias imports so Node.js `ts.transpileModule` tests execute this module directly.
 */

import type { TraceEvent } from "./api/stream";
import type { ContextManifestEntry, ContextSummary } from "./api/agents";
import { buildToolCallPairMap, formatCallDuration, formatShortCallId } from "./traceToolPairing";
import { extractBrowserAuditStep, type BrowserAuditPayload } from "./browserAudit";

// Truthful agent/run outcome statuses replacing misleading binary `DONE`/`ERROR` labels
export type AgentOutcomeStatus =
  | "running"
  | "done"
  | "recovered"
  | "handoff"
  | "blocked"
  | "timeout"
  | "interrupted"
  | "error";

export type ActionTone = "neutral" | "success" | "warning" | "error" | "info";

export type ActionSurface =
  | "discovery"
  | "comms"
  | "web"
  | "browser"
  | "delegation"
  | "vault_write"
  | "response"
  | "system";

// Single human-level action merging optional LLM preamble (`llm_call` + tokens + thinking) with tool call/result
export interface StoryActionItem {
  key: string;
  agentId: string;
  agentLabel: string;
  kind: "tool" | "response" | "error" | "note";
  surface: ActionSurface;
  surfaceHost?: string | null;
  icon: string;
  title: string;
  subtitle: string;
  tone: ActionTone;
  status: AgentOutcomeStatus;
  timestamp: string | null;
  endTimestamp: string | null;
  elapsedSeconds: number;
  elapsedLabel: string;
  durationMs: number | null;
  durationLabel: string | null;
  toolName?: string | null;
  toolArgs?: Record<string, unknown> | null;
  toolResult?: string | null;
  toolError?: string | null;
  callId?: string | null;
  shortCallId?: string | null;
  llmCallId?: string | null;
  thinkingText?: string | null;
  responseText?: string | null;
  inputTokens: number;
  cachedTokens: number;
  outputTokens: number;
  costUsd: number;
  contextManifest?: ContextManifestEntry[];
  contextSummary?: ContextSummary;
  screenshotUrl?: string | null;
  hitlTransactionId?: string | null;
  findingTitle?: string | null;
  batonStatus?: string | null;
  batonSummary?: string | null;
  batonRemaining?: string | null;
  isTimeoutError?: boolean;
  isDetachedAfterTimeout?: boolean;
  rawEventIds: string[];
  delegationChain?: DelegationChain | null;
}

// One child worker or sequential relay leg nested under a parent `run_browser_task` / `spawn_subagent` action
export interface DelegationLeg {
  agentId: string;
  agentLabel: string;
  legNumber: number | null;
  maxRelays: number | null;
  taskId: string | null;
  modelTier: string | null;
  modelName: string | null;
  status: AgentOutcomeStatus;
  statusLabel: string;
  taskPrompt: string;
  startedAt: string | null;
  endedAt: string | null;
  durationMs: number | null;
  durationLabel: string | null;
  toolCallsCount: number;
  stepsCount: number;
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
  costUsd: number;
  findingsCount: number;
  batonStatus: string | null;
  batonSummary: string | null;
  batonRemaining: string | null;
  finalResponse: string | null;
  isDetachedAfterTimeout: boolean;
  actions: StoryActionItem[];
}

// Logical delegation group unifying sequential relay legs (sharing `task_id` / parent call) or a single subagent
export interface DelegationChain {
  id: string;
  kind: "browser_relay" | "subagent";
  taskId: string | null;
  goal: string;
  parentCallId: string | null;
  parentEndedAt: string | null;
  parentTimedOut: boolean;
  status: AgentOutcomeStatus;
  statusLabel: string;
  totalDurationMs: number | null;
  totalDurationLabel: string | null;
  totalCostUsd: number;
  totalInputTokens: number;
  totalOutputTokens: number;
  totalFindingsCount: number;
  hasDetachedActivity: boolean;
  legs: DelegationLeg[];
}

// Collapsible chronological phase bundling consecutive same-surface actions
export interface StoryPhase {
  id: string;
  index: number;
  surface: ActionSurface;
  surfaceHost: string | null;
  title: string;
  startSeconds: number;
  endSeconds: number;
  timeRangeLabel: string;
  durationLabel: string | null;
  actionCount: number;
  costUsd: number;
  warningCount: number;
  errorCount: number;
  findingsCount: number;
  hitlIds: string[];
  hasDetachedActivity: boolean;
  actions: StoryActionItem[];
}

export interface AuditStoryDigest {
  totalWireEvents: number;
  totalActions: number;
  phasesCount: number;
  subagentsCount: number;
  relayChainsCount: number;
  relayLegsCount: number;
  recoveredErrorsCount: number;
  timeoutCount: number;
  unrecoveredErrorsCount: number;
  detachedWorkersCount: number;
  hitlTransactionIds: string[];
  findingsCount: number;
  rootStatus: AgentOutcomeStatus;
  rootStatusLabel: string;
  totalCostUsd: number;
  totalDurationLabel: string | null;
}

export interface AuditStoryline {
  digest: AuditStoryDigest;
  phases: StoryPhase[];
  orphanChains: DelegationChain[];
  hitlArtifacts: Array<{ transactionId: string; title: string; timestamp: string | null }>;
  findings: Array<{ title: string; content: string; sourceUrl: string | null; legLabel: string }>;
}

// Flat navigation pointer used by `/audit`'s sticky `Prev/Next Action` jumper across multi-run conversations
export interface NavigableActionRef {
  globalIndex: number;        // 0-based index across all navigable actions in the conversation
  actionKey: string;          // Unique StoryActionItem.key (scoped by runIdPrefix when multi-run)
  runId: string;
  runIndex: number;           // 0-based index of the owning run within the conversation
  phaseId: string;            // Owning phase ID so collapsed phases auto-open on jump
  chainId?: string | null;    // Optional owning DelegationChain ID when stepping inside an open relay leg
  legAgentId?: string | null; // Optional owning DelegationLeg agentId
  title: string;
}

/**
 * Walks one or more chronological run storylines and builds the flat ordered list of jumpable actions.
 * When a delegation chain has an expanded/selected leg (`activeLegByChainId[chain.id]`), that leg's
 * inner actions are spliced right after the parent invocation so `Next Action` traverses them naturally.
 */
export function collectNavigableStoryActions(
  runStories: Array<{ runId: string; runIndex: number; storyline: AuditStoryline }>,
  activeLegByChainId?: Record<string, string | null | undefined>
): NavigableActionRef[] {
  const out: NavigableActionRef[] = [];
  for (const { runId, runIndex, storyline } of runStories) {
    for (const phase of storyline.phases) {
      for (const act of phase.actions) {
        out.push({
          globalIndex: out.length,
          actionKey: act.key,
          runId,
          runIndex,
          phaseId: phase.id,
          chainId: null,
          legAgentId: null,
          title: act.title,
        });
        const chain = act.delegationChain;
        if (chain) {
          const openLegId = activeLegByChainId?.[chain.id];
          if (openLegId) {
            const leg = chain.legs.find((l) => l.agentId === openLegId);
            if (leg) {
              for (const subAct of leg.actions) {
                out.push({
                  globalIndex: out.length,
                  actionKey: subAct.key,
                  runId,
                  runIndex,
                  phaseId: phase.id,
                  chainId: chain.id,
                  legAgentId: leg.agentId,
                  title: subAct.title,
                });
              }
            }
          }
        }
      }
    }
  }
  return out;
}

// ── Formatting & Parsing Helpers ─────────────────────────────────────────────

/** Formats elapsed seconds as `M:SS` (or `H:MM:SS` for long runs) for calm left-rail timestamps. */
export function formatElapsedOffset(seconds: number): string {
  const safe = Number.isFinite(seconds) && seconds >= 0 ? Math.floor(seconds) : 0;
  const hrs = Math.floor(safe / 3600);
  const mins = Math.floor((safe % 3600) / 60);
  const secs = safe % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return hrs > 0 ? `${hrs}:${pad(mins)}:${pad(secs)}` : `${mins}:${pad(secs)}`;
}

function safeParseMs(ts?: string | null): number | null {
  if (!ts) return null;
  const ms = Date.parse(ts);
  return Number.isFinite(ms) ? ms : null;
}

function extractHostname(rawUrl?: unknown): string | null {
  if (typeof rawUrl !== "string" || !rawUrl.trim()) return null;
  try {
    return new URL(rawUrl.trim()).hostname.replace(/^www\./i, "");
  } catch {
    return null;
  }
}

function basenameOf(rawPath?: unknown): string {
  if (typeof rawPath !== "string" || !rawPath.trim()) return "";
  const parts = rawPath.replace(/\\/g, "/").split("/").filter(Boolean);
  return parts[parts.length - 1] || rawPath;
}

function compactText(text: unknown, maxLen = 84): string {
  if (text == null) return "";
  const single = String(text).replace(/\s+/g, " ").trim();
  if (single.length <= maxLen) return single;
  return `${single.slice(0, maxLen - 1).trimEnd()}…`;
}

function extractHitlTransactionId(text?: string | null): string | null {
  if (!text) return null;
  const match = text.match(/Transaction\s*#(\d+)/i);
  return match ? match[1] : null;
}

function isTimeoutMessage(text?: string | null): boolean {
  if (!text) return false;
  return /timed?\s*out|deadline_exceeded|wall-clock budget/i.test(text);
}

function parseTokenMetricsFromEvent(evt: TraceEvent): {
  input: number;
  cached: number;
  output: number;
  costUsd: number;
} {
  const data = (evt.data ?? {}) as Record<string, unknown>;
  let input = 0;
  let cached = 0;
  let output = 0;
  let costUsd = 0;

  if (typeof data.cost_usd === "number" && Number.isFinite(data.cost_usd)) {
    costUsd = data.cost_usd;
  } else if (evt.message?.includes("~$")) {
    const costMatch = evt.message.match(/~\$([\d.]+)/);
    if (costMatch) costUsd = parseFloat(costMatch[1]) || 0;
  }

  if (typeof data.input_tokens === "number") {
    input = data.input_tokens;
    output = typeof data.output_tokens === "number" ? data.output_tokens : 0;
    cached = typeof data.cached_tokens === "number" ? data.cached_tokens : 0;
  } else if (evt.message?.startsWith("Tokens:")) {
    const m = evt.message.match(
      /Tokens:\s*([\d,]+)\s*in\s*\(([\d,]+)\s*cached.*?\)\s*\|\s*([\d,]+)\s*out/i
    );
    if (m) {
      input = parseInt(m[1].replace(/,/g, ""), 10) || 0;
      cached = parseInt(m[2].replace(/,/g, ""), 10) || 0;
      output = parseInt(m[3].replace(/,/g, ""), 10) || 0;
    }
  }

  return { input, cached, output, costUsd };
}

function parseEmailOrCountHint(result?: string | null): string {
  if (!result) return "";
  if (/no emails found|0 messages|0 matches|no matching/i.test(result)) return "0 matches";
  const countMatch = result.match(/(?:Found|Showing|Returned)\s+(\d+)\s+(?:email|message|result|note|file|tab|match)/i);
  if (countMatch) return `${countMatch[1]} match${countMatch[1] === "1" ? "" : "es"}`;
  const tabCount = result.match(/(\d+)\/\d+\s+tabs?\s+read/i);
  if (tabCount) return `${tabCount[1]} tab${tabCount[1] === "1" ? "" : "s"} read`;
  const lines = result.split("\n").filter((l) => l.trim()).length;
  if (lines === 0) return "empty";
  return `${Math.ceil(result.length / 4).toLocaleString()} ~tok`;
}

// ── Truthful Status Resolution (Shared with AgentTraceVisualizer) ────────────

export interface NodeStatusInput {
  isRoot: boolean;
  endedAt: string | null;
  hasFinalResponse: boolean;
  toolErrorCount: number;
  timeoutErrorCount: number;
  endMessage?: string | null;
  completionToolStatus?: string | null;
  runStatus?: string | null;
}

/**
 * Resolves a truthful, human-meaningful outcome status for either the root Head Agent
 * or any child subagent/relay leg. Prevents transient recovered timeouts from permanently
 * branding a completed run as red `ERROR`, and prevents `blocked`/`handoff` legs from showing `DONE`.
 */
export function resolveTruthfulAgentStatus(input: NodeStatusInput): {
  status: AgentOutcomeStatus;
  label: string;
} {
  const endMsg = (input.endMessage || "").toLowerCase();
  const compStatus = (input.completionToolStatus || "").toLowerCase();
  const runStatus = (input.runStatus || "").toLowerCase();

  if (runStatus === "interrupted" || /stopped by user|interrupted/.test(endMsg)) {
    return { status: "interrupted", label: "Interrupted" };
  }

  if (!input.isRoot) {
    if (compStatus === "blocked" || /finished \(blocked\)|aborted by 3-strike/.test(endMsg)) {
      return { status: "blocked", label: "Blocked" };
    }
    if (/parent tool batch timed out|wall-clock budget|timed out/.test(endMsg)) {
      return { status: "timeout", label: "Timed Out" };
    }
    if (compStatus === "handoff" || /handed off|rotated relay/.test(endMsg)) {
      return { status: "handoff", label: "Handoff" };
    }
    if (/failed:/i.test(endMsg)) {
      return { status: "error", label: "Error" };
    }
  }

  const finished = Boolean(input.endedAt) || input.hasFinalResponse || runStatus === "done";

  if (input.isRoot && runStatus === "error") {
    return { status: "error", label: "Error" };
  }

  if (finished && (input.toolErrorCount > 0 || input.timeoutErrorCount > 0)) {
    if (input.timeoutErrorCount > 0) {
      const other = Math.max(0, input.toolErrorCount - input.timeoutErrorCount);
      const label =
        other > 0
          ? `Recovered (${input.timeoutErrorCount} timeout, ${other} error)`
          : `Recovered (${input.timeoutErrorCount} timeout${input.timeoutErrorCount === 1 ? "" : "s"})`;
      return { status: "recovered", label };
    }
    return {
      status: "recovered",
      label: `Recovered (${input.toolErrorCount} error${input.toolErrorCount === 1 ? "" : "s"})`,
    };
  }

  if (!finished) {
    if (input.toolErrorCount > 0) {
      return { status: "error", label: "Error" };
    }
    return { status: "running", label: "Running" };
  }

  return { status: "done", label: "Done" };
}

/** Returns calm semantic Tailwind classes for a status badge. */
export function getOutcomeStatusBadgeClass(status: AgentOutcomeStatus): string {
  switch (status) {
    case "recovered":
    case "handoff":
    case "timeout":
    case "interrupted":
      return "bg-amber-500/15 text-amber-200 border-amber-500/35";
    case "blocked":
    case "error":
      return "bg-rose-500/15 text-rose-200 border-rose-500/35";
    case "running":
      return "bg-cyan-500/15 text-cyan-200 border-cyan-500/35";
    case "done":
    default:
      return "bg-emerald-500/10 text-emerald-300 border-emerald-500/25";
  }
}

// ── Human-Readable Tool Action Summarizer ────────────────────────────────────

function summarizeToolAction(
  toolName: string,
  args: Record<string, unknown> | null,
  result: string | null,
  error: string | null,
  browserAudit: BrowserAuditPayload | null
): {
  surface: ActionSurface;
  surfaceHost: string | null;
  icon: string;
  title: string;
  subtitle: string;
  tone: ActionTone;
  hitlTransactionId: string | null;
  findingTitle: string | null;
} {
  const a = args || {};
  const errShort = error ? compactText(error, 110) : "";
  const hitlId = extractHitlTransactionId(result);

  if (error) {
    const isTo = isTimeoutMessage(error);
    return {
      surface: toolName.includes("browser") ? "browser" : "system",
      surfaceHost: extractHostname(browserAudit?.url || a.navigate_url),
      icon: isTo ? "⏱" : "✕",
      title: isTo ? `${toolName} timed out` : `${toolName} failed`,
      subtitle: errShort,
      tone: isTo ? "warning" : "error",
      hitlTransactionId: null,
      findingTitle: null,
    };
  }

  switch (toolName) {
    case "search_vault":
      return {
        surface: "discovery",
        surfaceHost: null,
        icon: "🔎",
        title: `Search Vault: "${compactText(a.keyword || a.query || "", 42)}"`,
        subtitle: parseEmailOrCountHint(result),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "get_directory_structure":
      return {
        surface: "discovery",
        surfaceHost: null,
        icon: "📁",
        title: `List Vault Folder: ${compactText(a.path || "/", 44)}`,
        subtitle: parseEmailOrCountHint(result),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "get_recent_modifications":
      return {
        surface: "discovery",
        surfaceHost: null,
        icon: "🕒",
        title: "Check Recent Vault Edits",
        subtitle: parseEmailOrCountHint(result),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "read_file": {
      const fp = String(a.file_path || a.path || "");
      const isCache = fp.startsWith("cache://");
      return {
        surface: "discovery",
        surfaceHost: null,
        icon: isCache ? "📦" : "📄",
        title: isCache ? `Read Cache: ${compactText(fp.replace("cache://", ""), 46)}` : `Read Note: ${basenameOf(fp) || compactText(fp, 44)}`,
        subtitle: result ? `${Math.ceil(result.length / 4).toLocaleString()} ~tok` : "",
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    }
    case "create_file":
    case "modify_file":
    case "move_file":
    case "delete_file":
    case "archive_vault_asset": {
      const verb =
        toolName === "create_file"
          ? "Stage Create"
          : toolName === "modify_file"
            ? "Stage Edit"
            : toolName === "move_file"
              ? "Stage Move"
              : toolName === "delete_file"
                ? "Stage Delete"
                : "Stage Asset";
      const targetName = basenameOf(a.file_path || a.source_path || a.dest_path || "");
      return {
        surface: "vault_write",
        surfaceHost: null,
        icon: "📝",
        title: `${verb}: ${targetName || "Vault file"}`,
        subtitle: hitlId ? `HITL #${hitlId}` : compactText(a.reasoning || result || "Staged to HITL queue", 72),
        tone: hitlId ? "success" : "info",
        hitlTransactionId: hitlId,
        findingTitle: null,
      };
    }
    case "fetch_emails":
      return {
        surface: "comms",
        surfaceHost: null,
        icon: "✉️",
        title: a.query ? `Search Gmail: "${compactText(a.query, 42)}"` : "Fetch Gmail Inbox",
        subtitle: parseEmailOrCountHint(result),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "search_contacts":
      return {
        surface: "comms",
        surfaceHost: null,
        icon: "👤",
        title: `Search Contacts: "${compactText(a.query || "", 42)}"`,
        subtitle: parseEmailOrCountHint(result),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "ingest_phone_chat":
      return {
        surface: "comms",
        surfaceHost: null,
        icon: "📱",
        title: `Capture Phone Screen (${a.screens ?? 1} screen${a.screens === 1 ? "" : "s"})`,
        subtitle: compactText(result || "", 72),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "get_calendar_schedule":
    case "create_calendar_event":
    case "update_calendar_event":
    case "delete_calendar_event":
      return {
        surface: "comms",
        surfaceHost: null,
        icon: "📅",
        title: toolName === "get_calendar_schedule" ? "Read Calendar Schedule" : `${toolName.replace(/_/g, " ")}`,
        subtitle: compactText(a.title || a.summary || result || "", 72),
        tone: toolName === "get_calendar_schedule" ? "neutral" : "info",
        hitlTransactionId: hitlId,
        findingTitle: null,
      };
    case "search_web":
      return {
        surface: "web",
        surfaceHost: null,
        icon: "🌐",
        title: `Web Search: "${compactText(a.query || "", 44)}"`,
        subtitle: parseEmailOrCountHint(result),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "read_webpage":
      return {
        surface: "web",
        surfaceHost: extractHostname(a.url),
        icon: "🔗",
        title: `Read Webpage: ${extractHostname(a.url) || compactText(a.url || "", 40)}`,
        subtitle: parseEmailOrCountHint(result),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "get_youtube_transcript":
      return {
        surface: "web",
        surfaceHost: "youtube.com",
        icon: "▶️",
        title: "Fetch YouTube Transcript",
        subtitle: compactText(a.url_or_id || "", 60),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "list_browser_tabs":
      return {
        surface: "browser",
        surfaceHost: null,
        icon: "🗂️",
        title: a.query ? `List Chrome Tabs: "${compactText(a.query, 34)}"` : "List All Chrome Tabs",
        subtitle: parseEmailOrCountHint(result),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    case "open_browser_tabs": {
      const rawUrls = Array.isArray(a.urls) ? a.urls : typeof a.urls === "string" ? [a.urls] : [];
      const firstHost = extractHostname(rawUrls[0] || browserAudit?.url);
      return {
        surface: "browser",
        surfaceHost: firstHost,
        icon: "↗",
        title: `Open Tab${rawUrls.length > 1 ? `s (${rawUrls.length})` : ""}${firstHost ? `: ${firstHost}` : ""}`,
        subtitle: compactText(rawUrls[0] || result || "", 72),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    }
    case "close_browser_tabs": {
      const ids = Array.isArray(a.tab_ids) ? a.tab_ids : [];
      return {
        surface: "browser",
        surfaceHost: null,
        icon: "✕",
        title: `Close Tab${ids.length > 1 ? "s" : ""}${ids.length > 0 ? ` #${ids.join(", #")}` : ""}`,
        subtitle: compactText(result?.includes("1 closed") ? "1 closed" : result || "", 60),
        tone: "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    }
    case "read_browser_tabs":
    case "browser_step": {
      const host = extractHostname(browserAudit?.url || a.navigate_url);
      const tabLabel = browserAudit?.tab_id ? `#${browserAudit.tab_id}` : Array.isArray(a.tab_ids) && a.tab_ids.length ? `#${a.tab_ids[0]}` : "";
      let title = `Read Tab ${tabLabel}${host ? ` · ${host}` : ""}`.trim();
      if (a.click_ref) {
        title = `Click ${a.click_ref}${browserAudit?.target_label ? ` (${compactText(browserAudit.target_label, 30)})` : ""}`;
      } else if (a.hover_ref) {
        title = `Hover ${a.hover_ref}`;
      } else if (a.navigate_url) {
        title = `Navigate → ${host || compactText(a.navigate_url, 38)}`;
      } else if (a.text_filter) {
        title = `Filter Tab ${tabLabel}: "${compactText(a.text_filter, 34)}"`;
      } else if (a.selector) {
        title = `Slice DOM (${compactText(a.selector, 34)})`;
      } else if (a.scroll_direction || a.scroll_passes) {
        title = `Scroll ${a.scroll_direction || "down"} ×${a.scroll_passes || 1}${tabLabel ? ` (${tabLabel})` : ""}`;
      }
      const delta = browserAudit?.cache_delta;
      const subParts: string[] = [];
      if (delta === "changed") subParts.push("changed");
      else if (delta === "unchanged") subParts.push("no-op");
      else if (delta === "sliced") subParts.push("sliced");
      if (browserAudit?.title) subParts.push(compactText(browserAudit.title, 44));
      else if (result && /error|failed|timed out/i.test(result.slice(0, 120))) subParts.push(compactText(result, 70));
      const isSoftErr = Boolean(result && /^Error:/i.test(result.trim()));
      return {
        surface: "browser",
        surfaceHost: host,
        icon: a.click_ref ? "🖱️" : a.scroll_direction ? "↕" : a.navigate_url ? "🧭" : "🌐",
        title,
        subtitle: subParts.join(" · ") || parseEmailOrCountHint(result),
        tone: isSoftErr ? "warning" : delta === "unchanged" ? "neutral" : "neutral",
        hitlTransactionId: null,
        findingTitle: null,
      };
    }
    case "fill_browser_form":
    case "browser_fill": {
      const filled = browserAudit?.filled_count ?? 0;
      const blocked = browserAudit?.blocked_count ?? 0;
      return {
        surface: "browser",
        surfaceHost: extractHostname(browserAudit?.url),
        icon: "✍️",
        title: `Draft Form (${filled} filled${blocked ? `, ${blocked} blocked` : ""})`,
        subtitle: compactText(browserAudit?.title || browserAudit?.url || "", 60),
        tone: blocked > 0 ? "warning" : "info",
        hitlTransactionId: null,
        findingTitle: null,
      };
    }
    case "record_finding": {
      const fTitle = String(a.title || browserAudit?.finding?.title || "Finding");
      return {
        surface: "browser",
        surfaceHost: extractHostname(a.source_url || browserAudit?.url),
        icon: "📌",
        title: `Recorded Finding: "${compactText(fTitle, 48)}"`,
        subtitle: compactText(a.content || browserAudit?.finding?.content || "", 76),
        tone: "success",
        hitlTransactionId: null,
        findingTitle: fTitle,
      };
    }
    case "complete_or_handoff": {
      const st = String(a.status || "completed").toLowerCase();
      return {
        surface: "delegation",
        surfaceHost: null,
        icon: st === "blocked" ? "⛔" : st === "handoff" ? "🔁" : "✓",
        title: st === "blocked" ? "Signaled Blocked" : st === "handoff" ? "Relay Handoff" : "Completed Task",
        subtitle: compactText(a.summary || a.remaining_steps || "", 80),
        tone: st === "blocked" ? "error" : st === "handoff" ? "warning" : "success",
        hitlTransactionId: null,
        findingTitle: null,
      };
    }
    case "run_browser_task": {
      const goal = compactText(a.goal || "Browser worker task", 66);
      return {
        surface: "browser",
        surfaceHost: extractHostname(browserAudit?.url || (Array.isArray(a.start_urls) ? a.start_urls[0] : null)),
        icon: "🔁",
        title: `Browser Relay: ${goal}`,
        subtitle: compactText(browserAudit?.title || "", 64),
        tone: "info",
        hitlTransactionId: null,
        findingTitle: null,
      };
    }
    case "spawn_subagent":
      return {
        surface: "delegation",
        surfaceHost: null,
        icon: "⚡",
        title: `Subagent: ${compactText(a.task_prompt || "Delegated subtask", 62)}`,
        subtitle: a.model_tier ? `tier: ${a.model_tier}` : "",
        tone: "info",
        hitlTransactionId: null,
        findingTitle: null,
      };
    default:
      return {
        surface: "system",
        surfaceHost: null,
        icon: "🔧",
        title: toolName.replace(/_/g, " "),
        subtitle: compactText(result || JSON.stringify(a), 72),
        tone: "neutral",
        hitlTransactionId: hitlId,
        findingTitle: null,
      };
  }
}

// ── Per-Agent Event Stream -> Merged Story Actions ───────────────────────────

function coalesceAgentEvents(
  agentEvents: TraceEvent[],
  agentId: string,
  agentLabel: string,
  runStartMs: number | null,
  isRoot: boolean
): {
  actions: StoryActionItem[];
  toolErrorCount: number;
  timeoutErrorCount: number;
  completionToolStatus: string | null;
  batonStatus: string | null;
  batonSummary: string | null;
  batonRemaining: string | null;
  endMessage: string | null;
  finalResponse: string | null;
  taskId: string | null;
  legNumber: number | null;
  maxRelays: number | null;
  modelTier: string | null;
  modelName: string | null;
  taskPrompt: string;
  startedAt: string | null;
  endedAt: string | null;
  inputTokens: number;
  cachedTokens: number;
  outputTokens: number;
  costUsd: number;
  findings: Array<{ title: string; content: string; sourceUrl: string | null; legLabel: string }>;
} {
  const pairMap = buildToolCallPairMap(agentEvents);
  const actions: StoryActionItem[] = [];
  const findings: Array<{ title: string; content: string; sourceUrl: string | null; legLabel: string }> = [];

  let toolErrorCount = 0;
  let timeoutErrorCount = 0;
  let completionToolStatus: string | null = null;
  let batonStatus: string | null = null;
  let batonSummary: string | null = null;
  let batonRemaining: string | null = null;
  let endMessage: string | null = null;
  let finalResponse: string | null = null;
  let taskId: string | null = null;
  let legNumber: number | null = null;
  let maxRelays: number | null = null;
  let modelTier: string | null = null;
  let modelName: string | null = null;
  let taskPrompt = "";
  let startedAt: string | null = null;
  let endedAt: string | null = null;
  let totalIn = 0;
  let totalCached = 0;
  let totalOut = 0;
  let totalCost = 0;

  // Pending LLM preamble buffered until attached to the next `tool_call` or `llm_response`
  let pendingLlm: {
    llmCallId: string | null;
    manifest?: ContextManifestEntry[];
    summary?: ContextSummary;
    thinking: string[];
    input: number;
    cached: number;
    output: number;
    costUsd: number;
    rawIds: string[];
    costAttached: boolean;
  } | null = null;

  const consumePending = () => {
    const out = pendingLlm;
    pendingLlm = null;
    return out;
  };

  for (let idx = 0; idx < agentEvents.length; idx += 1) {
    const evt = agentEvents[idx];
    const data = (evt.data ?? {}) as Record<string, unknown>;
    if (!startedAt && evt.timestamp) startedAt = evt.timestamp;

    if (typeof data.task_id === "string" && data.task_id) taskId = taskId || data.task_id;
    if (typeof data.leg === "number") legNumber = legNumber ?? data.leg;
    if (typeof data.max_relays === "number") maxRelays = maxRelays ?? data.max_relays;

    const bStep = extractBrowserAuditStep(evt, idx, agentEvents);
    const bAudit = bStep?.audit ?? null;
    if (bAudit?.task_id && !taskId) taskId = bAudit.task_id;
    if (typeof bAudit?.leg === "number" && legNumber === null) legNumber = bAudit.leg;
    if (typeof bAudit?.max_relays === "number" && maxRelays === null) maxRelays = bAudit.max_relays;

    if (evt.type === "agent_start") {
      if (typeof data.model_tier === "string") modelTier = data.model_tier;
      if (typeof data.model_name === "string") modelName = data.model_name;
      taskPrompt =
        typeof data.task_prompt === "string"
          ? data.task_prompt
          : typeof data.query === "string"
            ? data.query
            : typeof data.context === "string"
              ? data.context
              : evt.message || "";
      continue;
    }

    if (evt.type === "agent_end") {
      endedAt = evt.timestamp || endedAt;
      endMessage = evt.message || endMessage;
      continue;
    }

    if (evt.type === "llm_call") {
      pendingLlm = {
        llmCallId: typeof data.llm_call_id === "string" ? data.llm_call_id : null,
        manifest: Array.isArray(data.context_manifest) ? (data.context_manifest as ContextManifestEntry[]) : undefined,
        summary: data.context_summary && typeof data.context_summary === "object" ? (data.context_summary as ContextSummary) : undefined,
        thinking: [],
        input: 0,
        cached: 0,
        output: 0,
        costUsd: 0,
        rawIds: evt.id ? [evt.id] : [],
        costAttached: false,
      };
      continue;
    }

    if (evt.type === "info") {
      const tok = parseTokenMetricsFromEvent(evt);
      if (tok.input || tok.output || tok.costUsd) {
        totalIn += tok.input;
        totalCached += tok.cached;
        totalOut += tok.output;
        totalCost += tok.costUsd;
        if (pendingLlm) {
          pendingLlm.input += tok.input;
          pendingLlm.cached += tok.cached;
          pendingLlm.output += tok.output;
          pendingLlm.costUsd += tok.costUsd;
          if (evt.id) pendingLlm.rawIds.push(evt.id);
        }
      }
      if (bAudit?.action_kind === "relay_handoff" && bAudit.baton) {
        batonStatus = bAudit.baton.status || "handoff";
        batonSummary = bAudit.baton.summary || null;
        batonRemaining = bAudit.baton.remaining_steps || null;
      } else if (bAudit?.action_kind === "stuck_abort" && bAudit.baton) {
        batonStatus = "blocked";
        batonSummary = bAudit.baton.summary || "Stuck-loop circuit breaker aborted leg.";
      }
      continue;
    }

    if (evt.type === "llm_thinking") {
      const text = typeof data.thinking === "string" ? data.thinking : evt.message || "";
      if (text.trim()) {
        if (!pendingLlm) {
          pendingLlm = {
            llmCallId: typeof data.llm_call_id === "string" ? data.llm_call_id : null,
            thinking: [],
            input: 0,
            cached: 0,
            output: 0,
            costUsd: 0,
            rawIds: [],
            costAttached: false,
          };
        }
        pendingLlm.thinking.push(text.trim());
        if (evt.id) pendingLlm.rawIds.push(evt.id);
      }
      continue;
    }

    if (evt.type === "tool_call") {
      const pair = pairMap.get(idx);
      const resultEvt = pair?.counterpartIndex != null ? agentEvents[pair.counterpartIndex] : null;
      const resultData = (resultEvt?.data ?? {}) as Record<string, unknown>;
      const resultAuditStep =
        pair?.counterpartIndex != null && resultEvt
          ? extractBrowserAuditStep(resultEvt, pair.counterpartIndex, agentEvents)
          : null;
      const effAudit = resultAuditStep?.audit ?? bAudit;

      const toolName = String(data.tool || pair?.toolName || "tool");
      const toolArgs =
        data.args && typeof data.args === "object" && !Array.isArray(data.args)
          ? (data.args as Record<string, unknown>)
          : pair?.callArgs ?? null;
      const toolResult = typeof resultData.result === "string" ? resultData.result : null;
      const toolError =
        pair?.isError
          ? typeof resultData.error === "string"
            ? resultData.error
            : resultEvt?.message || "Tool error"
          : null;

      if (pair?.isError) {
        toolErrorCount += 1;
        if (isTimeoutMessage(toolError)) timeoutErrorCount += 1;
      }

      if (toolName === "complete_or_handoff" && toolArgs) {
        const st = typeof toolArgs.status === "string" ? toolArgs.status.toLowerCase() : null;
        if (st) {
          completionToolStatus = st;
          batonStatus = batonStatus || st;
        }
        if (typeof toolArgs.summary === "string" && !batonSummary) {
          batonSummary = toolArgs.summary;
        }
        if (typeof toolArgs.remaining_steps === "string" && !batonRemaining) {
          batonRemaining = toolArgs.remaining_steps;
        }
      }

      if (toolName === "record_finding" && !pair?.isError) {
        const fTitle = String(toolArgs?.title || effAudit?.finding?.title || "Finding");
        const fContent = String(toolArgs?.content || effAudit?.finding?.content || "");
        const fUrl = typeof toolArgs?.source_url === "string" ? toolArgs.source_url : effAudit?.url || null;
        findings.push({
          title: fTitle,
          content: fContent,
          sourceUrl: fUrl,
          legLabel: legNumber !== null ? `Leg ${legNumber}` : agentLabel,
        });
      }

      // Attach LLM preamble tokens/cost only once per LLM turn when parallel tool calls share a turn
      const attachPre = pendingLlm;
      const attachCost = Boolean(attachPre && !attachPre.costAttached);
      if (attachPre) attachPre.costAttached = true;

      const summary = summarizeToolAction(toolName, toolArgs, toolResult, toolError, effAudit);
      const startMs = safeParseMs(evt.timestamp);
      const elapsedSeconds =
        runStartMs !== null && startMs !== null ? Math.max(0, (startMs - runStartMs) / 1000) : 0;
      const isTo = Boolean(toolError && isTimeoutMessage(toolError));
      const rawIds: string[] = [];
      if (attachCost && attachPre) rawIds.push(...attachPre.rawIds);
      if (evt.id) rawIds.push(evt.id);
      if (resultEvt?.id) rawIds.push(resultEvt.id);

      actions.push({
        key: `${agentId}-act-${idx}`,
        agentId,
        agentLabel,
        kind: "tool",
        surface: summary.surface,
        surfaceHost: summary.surfaceHost,
        icon: summary.icon,
        title: summary.title,
        subtitle: summary.subtitle,
        tone: summary.tone,
        status: pair?.isError ? (isTo ? "timeout" : "error") : "done",
        timestamp: evt.timestamp || null,
        endTimestamp: resultEvt?.timestamp || null,
        elapsedSeconds,
        elapsedLabel: formatElapsedOffset(elapsedSeconds),
        durationMs: pair?.durationMs ?? null,
        durationLabel: pair?.durationLabel ?? (pair?.durationMs != null ? formatCallDuration(pair.durationMs) : null),
        toolName,
        toolArgs,
        toolResult,
        toolError,
        callId: pair?.callId ?? null,
        shortCallId: pair?.shortCallId ?? (pair?.callId ? formatShortCallId(pair.callId) : null),
        llmCallId: attachPre?.llmCallId ?? null,
        thinkingText: attachCost && attachPre && attachPre.thinking.length ? attachPre.thinking.join("\n\n") : null,
        inputTokens: attachCost && attachPre ? attachPre.input : 0,
        cachedTokens: attachCost && attachPre ? attachPre.cached : 0,
        outputTokens: attachCost && attachPre ? attachPre.output : 0,
        costUsd: attachCost && attachPre ? attachPre.costUsd : 0,
        contextManifest: attachCost && attachPre ? attachPre.manifest : undefined,
        contextSummary: attachCost && attachPre ? attachPre.summary : undefined,
        screenshotUrl: effAudit?.screenshot?.url ?? null,
        hitlTransactionId: summary.hitlTransactionId,
        findingTitle: summary.findingTitle,
        batonStatus: toolName === "complete_or_handoff" ? completionToolStatus : effAudit?.baton?.status ?? null,
        batonSummary: effAudit?.baton?.summary ?? null,
        batonRemaining: effAudit?.baton?.remaining_steps ?? null,
        isTimeoutError: isTo,
        rawEventIds: rawIds,
      });
      continue;
    }

    if (evt.type === "llm_response") {
      const respText = typeof data.response === "string" ? data.response : evt.message || "";
      const isIntermediate = Boolean(data.intermediate);
      if (!isIntermediate) {
        finalResponse = respText;
      }
      const pre = consumePending();
      const startMs = safeParseMs(evt.timestamp);
      const elapsedSeconds =
        runStartMs !== null && startMs !== null ? Math.max(0, (startMs - runStartMs) / 1000) : 0;

      // Only emit a separate response row for final answers or substantive intermediate notes on the root agent
      if (isRoot || !isIntermediate) {
        actions.push({
          key: `${agentId}-resp-${idx}`,
          agentId,
          agentLabel,
          kind: "response",
          surface: "response",
          surfaceHost: null,
          icon: isIntermediate ? "💭" : "💬",
          title: isIntermediate ? "Intermediate Note" : "Final Answer",
          subtitle: compactText(respText, 96),
          tone: isIntermediate ? "neutral" : "success",
          status: "done",
          timestamp: evt.timestamp || null,
          endTimestamp: evt.timestamp || null,
          elapsedSeconds,
          elapsedLabel: formatElapsedOffset(elapsedSeconds),
          durationMs: null,
          durationLabel: null,
          llmCallId: pre?.llmCallId ?? null,
          thinkingText: pre && pre.thinking.length ? pre.thinking.join("\n\n") : null,
          responseText: respText,
          inputTokens: pre ? pre.input : 0,
          cachedTokens: pre ? pre.cached : 0,
          outputTokens: pre ? pre.output : 0,
          costUsd: pre ? pre.costUsd : 0,
          contextManifest: pre?.manifest,
          contextSummary: pre?.summary,
          rawEventIds: [...(pre?.rawIds ?? []), ...(evt.id ? [evt.id] : [])],
        });
      }
      continue;
    }

    if (evt.type === "error") {
      toolErrorCount += 1;
      const errText = evt.message || "Execution error";
      if (isTimeoutMessage(errText)) timeoutErrorCount += 1;
      const pre = consumePending();
      const startMs = safeParseMs(evt.timestamp);
      const elapsedSeconds =
        runStartMs !== null && startMs !== null ? Math.max(0, (startMs - runStartMs) / 1000) : 0;
      actions.push({
        key: `${agentId}-err-${idx}`,
        agentId,
        agentLabel,
        kind: "error",
        surface: "system",
        surfaceHost: null,
        icon: "✕",
        title: "Agent Error",
        subtitle: compactText(errText, 96),
        tone: "error",
        status: isTimeoutMessage(errText) ? "timeout" : "error",
        timestamp: evt.timestamp || null,
        endTimestamp: evt.timestamp || null,
        elapsedSeconds,
        elapsedLabel: formatElapsedOffset(elapsedSeconds),
        durationMs: null,
        durationLabel: null,
        toolError: errText,
        isTimeoutError: isTimeoutMessage(errText),
        inputTokens: pre?.input ?? 0,
        cachedTokens: pre?.cached ?? 0,
        outputTokens: pre?.output ?? 0,
        costUsd: pre?.costUsd ?? 0,
        rawEventIds: [...(pre?.rawIds ?? []), ...(evt.id ? [evt.id] : [])],
      });
    }
  }

  return {
    actions,
    toolErrorCount,
    timeoutErrorCount,
    completionToolStatus,
    batonStatus,
    batonSummary,
    batonRemaining,
    endMessage,
    finalResponse,
    taskId,
    legNumber,
    maxRelays,
    modelTier,
    modelName,
    taskPrompt,
    startedAt,
    endedAt,
    inputTokens: totalIn,
    cachedTokens: totalCached,
    outputTokens: totalOut,
    costUsd: totalCost,
    findings,
  };
}

// ── Relay-Chain Grouping & Phase Clustering ──────────────────────────────────

function phaseTitleFor(surface: ActionSurface, host: string | null): string {
  switch (surface) {
    case "discovery":
      return "Vault & Context Discovery";
    case "comms":
      return "Comms, Gmail & Contacts";
    case "web":
      return host ? `Web · ${host}` : "Web & Media";
    case "browser":
      return host ? `Browser · ${host}` : "Browser Inspection";
    case "delegation":
      return "Subagent Delegation";
    case "vault_write":
      return "Vault & HITL Staging";
    case "response":
      return "Synthesis & Final Answer";
    default:
      return "System Steps";
  }
}

function buildPhases(actions: StoryActionItem[]): StoryPhase[] {
  const phases: StoryPhase[] = [];

  for (const act of actions) {
    const prev = phases[phases.length - 1];
    // Split browser phases when the active target hostname changes (e.g. messages.google.com -> open.spotify.com)
    const canJoin =
      prev &&
      prev.surface === act.surface &&
      (act.surface !== "browser" || !act.surfaceHost || !prev.surfaceHost || prev.surfaceHost === act.surfaceHost);

    if (canJoin && prev) {
      prev.actions.push(act);
      if (!prev.surfaceHost && act.surfaceHost) {
        prev.surfaceHost = act.surfaceHost;
        prev.title = phaseTitleFor(prev.surface, prev.surfaceHost);
      }
      prev.endSeconds = Math.max(prev.endSeconds, act.elapsedSeconds + (act.durationMs ? act.durationMs / 1000 : 0));
    } else {
      phases.push({
        id: `phase-${phases.length + 1}`,
        index: phases.length + 1,
        surface: act.surface,
        surfaceHost: act.surfaceHost ?? null,
        title: phaseTitleFor(act.surface, act.surfaceHost ?? null),
        startSeconds: act.elapsedSeconds,
        endSeconds: act.elapsedSeconds + (act.durationMs ? act.durationMs / 1000 : 0),
        timeRangeLabel: "",
        durationLabel: null,
        actionCount: 0,
        costUsd: 0,
        warningCount: 0,
        errorCount: 0,
        findingsCount: 0,
        hitlIds: [],
        hasDetachedActivity: false,
        actions: [act],
      });
    }
  }

  for (const ph of phases) {
    ph.actionCount = ph.actions.length;
    const hitlSet = new Set<string>();
    for (const a of ph.actions) {
      ph.costUsd += a.costUsd || 0;
      if (a.delegationChain) {
        ph.costUsd += a.delegationChain.totalCostUsd || 0;
        ph.findingsCount += a.delegationChain.totalFindingsCount || 0;
        if (a.delegationChain.hasDetachedActivity) ph.hasDetachedActivity = true;
        if (a.delegationChain.status === "timeout" || a.delegationChain.status === "blocked") {
          ph.warningCount += 1;
        }
      }
      if (a.tone === "warning" || a.isTimeoutError) ph.warningCount += 1;
      if (a.tone === "error") ph.errorCount += 1;
      if (a.hitlTransactionId) hitlSet.add(a.hitlTransactionId);
    }
    ph.hitlIds = Array.from(hitlSet);
    const startLabel = formatElapsedOffset(ph.startSeconds);
    const endLabel = formatElapsedOffset(ph.endSeconds);
    ph.timeRangeLabel = startLabel === endLabel ? startLabel : `${startLabel}–${endLabel}`;
    const spanMs = Math.max(0, Math.round((ph.endSeconds - ph.startSeconds) * 1000));
    ph.durationLabel = spanMs >= 500 ? formatCallDuration(spanMs) : null;
  }

  return phases;
}

/**
 * Main entrypoint converting a flat `TraceEvent[]` array into a calm, nested `AuditStoryline`.
 * Groups child relay legs cleanly under their parent `run_browser_task` / `spawn_subagent` calls
 * and flags any leg/action that executed after the parent tool call already timed out or returned.
 */
export function buildAuditStoryline(
  events: TraceEvent[],
  options?: { runStatus?: string | null; latencySeconds?: number | null; runIdPrefix?: string }
): AuditStoryline {
  if (!events || events.length === 0) {
    const emptyStatus = resolveTruthfulAgentStatus({
      isRoot: true,
      endedAt: null,
      hasFinalResponse: false,
      toolErrorCount: 0,
      timeoutErrorCount: 0,
      runStatus: options?.runStatus,
    });
    return {
      digest: {
        totalWireEvents: 0,
        totalActions: 0,
        phasesCount: 0,
        subagentsCount: 0,
        relayChainsCount: 0,
        relayLegsCount: 0,
        recoveredErrorsCount: 0,
        timeoutCount: 0,
        unrecoveredErrorsCount: 0,
        detachedWorkersCount: 0,
        hitlTransactionIds: [],
        findingsCount: 0,
        rootStatus: emptyStatus.status,
        rootStatusLabel: emptyStatus.label,
        totalCostUsd: 0,
        totalDurationLabel:
          typeof options?.latencySeconds === "number" ? formatCallDuration(options.latencySeconds * 1000) : null,
      },
      phases: [],
      orphanChains: [],
      hitlArtifacts: [],
      findings: [],
    };
  }

  // Partition events by unique agent ID while preserving order of appearance
  const runStartMs = safeParseMs(events.find((e) => e.timestamp)?.timestamp);
  const buckets = new Map<string, { label: string; isRoot: boolean; events: TraceEvent[] }>();
  const agentOrder: string[] = [];

  for (const evt of events) {
    const rawAgent = evt.agent || "Head Agent";
    const isSub =
      Boolean(evt.agent_id && evt.agent_id.startsWith("subagent")) ||
      rawAgent.toLowerCase().startsWith("subagent");
    const agentId = evt.agent_id || (isSub ? rawAgent : "nexus");
    const isRoot = !isSub && (agentId === "nexus" || !evt.parent_id);
    const label = isRoot ? "Head Agent" : rawAgent;

    if (!buckets.has(agentId)) {
      buckets.set(agentId, { label, isRoot, events: [] });
      agentOrder.push(agentId);
    }
    buckets.get(agentId)!.events.push(evt);
  }

  const rootId = agentOrder.find((id) => buckets.get(id)?.isRoot) ?? agentOrder[0];
  const rootBucket = buckets.get(rootId)!;
  const rootData = coalesceAgentEvents(rootBucket.events, rootId, rootBucket.label, runStartMs, true);

  // Build normalized child leg summaries
  const childLegs: DelegationLeg[] = [];
  const allFindings: Array<{ title: string; content: string; sourceUrl: string | null; legLabel: string }> = [
    ...rootData.findings,
  ];

  for (const aid of agentOrder) {
    if (aid === rootId) continue;
    const b = buckets.get(aid)!;
    const cd = coalesceAgentEvents(b.events, aid, b.label, runStartMs, false);
    allFindings.push(...cd.findings);

    const startMs = safeParseMs(cd.startedAt);
    const endMs = safeParseMs(cd.endedAt);
    const durMs = startMs !== null && endMs !== null && endMs >= startMs ? endMs - startMs : null;
    const resolved = resolveTruthfulAgentStatus({
      isRoot: false,
      endedAt: cd.endedAt,
      hasFinalResponse: Boolean(cd.finalResponse),
      toolErrorCount: cd.toolErrorCount,
      timeoutErrorCount: cd.timeoutErrorCount,
      endMessage: cd.endMessage,
      completionToolStatus: cd.completionToolStatus,
    });

    childLegs.push({
      agentId: aid,
      agentLabel: b.label,
      legNumber: cd.legNumber,
      maxRelays: cd.maxRelays,
      taskId: cd.taskId,
      modelTier: cd.modelTier,
      modelName: cd.modelName,
      status: resolved.status,
      statusLabel: resolved.label,
      taskPrompt: cd.taskPrompt,
      startedAt: cd.startedAt,
      endedAt: cd.endedAt,
      durationMs: durMs,
      durationLabel: formatCallDuration(durMs),
      toolCallsCount: cd.actions.filter((a) => a.kind === "tool").length,
      stepsCount: b.events.length,
      inputTokens: cd.inputTokens,
      outputTokens: cd.outputTokens,
      cachedTokens: cd.cachedTokens,
      costUsd: cd.costUsd,
      findingsCount: cd.findings.length,
      batonStatus: cd.batonStatus,
      batonSummary: cd.batonSummary,
      batonRemaining: cd.batonRemaining,
      finalResponse: cd.finalResponse,
      isDetachedAfterTimeout: false,
      actions: cd.actions,
    });
  }

  // Group child legs into logical `DelegationChain`s (sequential browser relay legs share one chain)
  const chains: DelegationChain[] = [];
  const taskMap = new Map<string, DelegationChain>();

  for (const leg of childLegs) {
    const isBrowserRelay =
      leg.legNumber !== null || /browser-leg/i.test(leg.agentLabel) || Boolean(leg.taskId);

    if (isBrowserRelay) {
      // Group by `taskId` when available, otherwise start a new chain on `legNumber === 1`
      let targetChain: DelegationChain | undefined;
      if (leg.taskId && taskMap.has(leg.taskId)) {
        targetChain = taskMap.get(leg.taskId);
      } else if (!leg.taskId && leg.legNumber !== null && leg.legNumber > 1 && chains.length > 0) {
        const last = chains[chains.length - 1];
        if (last.kind === "browser_relay" && last.legs[last.legs.length - 1].legNumber === leg.legNumber - 1) {
          targetChain = last;
        }
      }

      if (targetChain) {
        targetChain.legs.push(leg);
        continue;
      }

      const chain: DelegationChain = {
        id: `chain-${chains.length + 1}`,
        kind: "browser_relay",
        taskId: leg.taskId,
        goal: leg.taskPrompt,
        parentCallId: null,
        parentEndedAt: null,
        parentTimedOut: false,
        status: leg.status,
        statusLabel: leg.statusLabel,
        totalDurationMs: null,
        totalDurationLabel: null,
        totalCostUsd: 0,
        totalInputTokens: 0,
        totalOutputTokens: 0,
        totalFindingsCount: 0,
        hasDetachedActivity: false,
        legs: [leg],
      };
      chains.push(chain);
      if (leg.taskId) taskMap.set(leg.taskId, chain);
    } else {
      chains.push({
        id: `chain-${chains.length + 1}`,
        kind: "subagent",
        taskId: null,
        goal: leg.taskPrompt,
        parentCallId: null,
        parentEndedAt: null,
        parentTimedOut: false,
        status: leg.status,
        statusLabel: leg.statusLabel,
        totalDurationMs: leg.durationMs,
        totalDurationLabel: leg.durationLabel,
        totalCostUsd: leg.costUsd,
        totalInputTokens: leg.inputTokens,
        totalOutputTokens: leg.outputTokens,
        totalFindingsCount: leg.findingsCount,
        hasDetachedActivity: false,
        legs: [leg],
      });
    }
  }

  // Match each DelegationChain to its parent `run_browser_task` / `spawn_subagent` action
  const usedChains = new Set<DelegationChain>();
  const delegationActions = rootData.actions.filter(
    (a) => a.toolName === "run_browser_task" || a.toolName === "spawn_subagent"
  );

  for (const parentAct of delegationActions) {
    const desiredKind = parentAct.toolName === "run_browser_task" ? "browser_relay" : "subagent";
    const pStartMs = safeParseMs(parentAct.timestamp);
    const pEndMs = safeParseMs(parentAct.endTimestamp);

    // Prefer a chain whose first leg started inside `[parentStart - 500ms, parentEnd + 5000ms]`
    let match = chains.find((c) => {
      if (usedChains.has(c) || c.kind !== desiredKind) return false;
      const firstStart = safeParseMs(c.legs[0]?.startedAt);
      if (firstStart === null || pStartMs === null) return false;
      const upper = pEndMs !== null ? pEndMs + 5000 : pStartMs + 60_000;
      return firstStart >= pStartMs - 500 && firstStart <= upper;
    });

    // Fallback: FIFO match by kind so older traces with clock skew still nest accurately
    if (!match) {
      match = chains.find((c) => !usedChains.has(c) && c.kind === desiredKind);
    }

    if (match) {
      usedChains.add(match);
      match.parentCallId = parentAct.callId ?? null;
      match.parentEndedAt = parentAct.endTimestamp ?? null;
      match.parentTimedOut = Boolean(parentAct.isTimeoutError);
      if (parentAct.toolArgs && typeof parentAct.toolArgs.goal === "string" && parentAct.toolArgs.goal.trim()) {
        match.goal = parentAct.toolArgs.goal.trim();
      } else if (parentAct.toolArgs && typeof parentAct.toolArgs.task_prompt === "string" && parentAct.toolArgs.task_prompt.trim()) {
        match.goal = parentAct.toolArgs.task_prompt.trim();
      }

      // Flag any leg or inner action that ran after the parent tool call returned/timed out
      if (pEndMs !== null) {
        for (const leg of match.legs) {
          const legEndMs = safeParseMs(leg.endedAt);
          if (legEndMs !== null && legEndMs > pEndMs + 500) {
            leg.isDetachedAfterTimeout = true;
            match.hasDetachedActivity = true;
            for (const subAct of leg.actions) {
              const aMs = safeParseMs(subAct.endTimestamp || subAct.timestamp);
              if (aMs !== null && aMs > pEndMs + 500) {
                subAct.isDetachedAfterTimeout = true;
              }
            }
          }
        }
      }

      parentAct.delegationChain = match;
    }
  }

  // Finalize aggregate rollups on every chain
  let detachedWorkersCount = 0;
  let relayChainsCount = 0;
  let relayLegsCount = 0;

  for (const chain of chains) {
    if (chain.kind === "browser_relay") {
      relayChainsCount += 1;
      relayLegsCount += chain.legs.length;
    }
    let costSum = 0;
    let inSum = 0;
    let outSum = 0;
    let findSum = 0;
    for (const leg of chain.legs) {
      costSum += leg.costUsd;
      inSum += leg.inputTokens;
      outSum += leg.outputTokens;
      findSum += leg.findingsCount;
      if (leg.isDetachedAfterTimeout) detachedWorkersCount += 1;
    }
    chain.totalCostUsd = costSum;
    chain.totalInputTokens = inSum;
    chain.totalOutputTokens = outSum;
    chain.totalFindingsCount = findSum;

    const firstStart = safeParseMs(chain.legs[0]?.startedAt);
    const lastEnd = safeParseMs(chain.legs[chain.legs.length - 1]?.endedAt);
    if (firstStart !== null && lastEnd !== null && lastEnd >= firstStart) {
      chain.totalDurationMs = lastEnd - firstStart;
      chain.totalDurationLabel = formatCallDuration(chain.totalDurationMs);
    }

    const lastLeg = chain.legs[chain.legs.length - 1];
    if (chain.parentTimedOut) {
      chain.status = "timeout";
      chain.statusLabel = chain.hasDetachedActivity
        ? "Timed out (detached leg kept running)"
        : "Timed out";
    } else if (lastLeg) {
      chain.status = lastLeg.status;
      chain.statusLabel = lastLeg.statusLabel;
    }
  }

  const orphanChains = chains.filter((c) => !usedChains.has(c));
  const phases = buildPhases(rootData.actions);

  // When rendering multiple runs on the same `/audit` page, prefix every generated key/ID with
  // `runIdPrefix` so React keys, phase toggles, chain states, and scroll refs never collide across runs.
  const prefix = options?.runIdPrefix ? `${options.runIdPrefix}` : "";
  if (prefix) {
    for (const ph of phases) {
      ph.id = `${prefix}${ph.id}`;
      for (const act of ph.actions) {
        act.key = `${prefix}${act.key}`;
        if (act.delegationChain) {
          act.delegationChain.id = `${prefix}${act.delegationChain.id}`;
          for (const leg of act.delegationChain.legs) {
            for (const subAct of leg.actions) {
              subAct.key = `${prefix}${subAct.key}`;
            }
          }
        }
      }
    }
    for (const ch of orphanChains) {
      ch.id = `${prefix}${ch.id}`;
      for (const leg of ch.legs) {
        for (const subAct of leg.actions) {
          subAct.key = `${prefix}${subAct.key}`;
        }
      }
    }
  }

  // Collect staged HITL transaction artifacts across root + child actions
  const hitlArtifacts: Array<{ transactionId: string; title: string; timestamp: string | null }> = [];
  const seenHitl = new Set<string>();
  const allActionsForScan = [
    ...rootData.actions,
    ...childLegs.flatMap((l) => l.actions),
  ];
  for (const act of allActionsForScan) {
    if (act.hitlTransactionId && !seenHitl.has(act.hitlTransactionId)) {
      seenHitl.add(act.hitlTransactionId);
      hitlArtifacts.push({
        transactionId: act.hitlTransactionId,
        title: act.title,
        timestamp: act.timestamp,
      });
    }
  }

  const rootResolved = resolveTruthfulAgentStatus({
    isRoot: true,
    endedAt: rootData.endedAt,
    hasFinalResponse: Boolean(rootData.finalResponse),
    toolErrorCount: rootData.toolErrorCount,
    timeoutErrorCount: rootData.timeoutErrorCount,
    endMessage: rootData.endMessage,
    runStatus: options?.runStatus,
  });

  const totalCostUsd =
    rootData.costUsd + childLegs.reduce((acc, leg) => acc + (leg.costUsd || 0), 0);
  const lastEvtMs = safeParseMs(events[events.length - 1]?.timestamp);
  const computedDurMs =
    typeof options?.latencySeconds === "number"
      ? options.latencySeconds * 1000
      : runStartMs !== null && lastEvtMs !== null && lastEvtMs >= runStartMs
        ? lastEvtMs - runStartMs
        : null;

  return {
    digest: {
      totalWireEvents: events.length,
      totalActions: rootData.actions.length,
      phasesCount: phases.length,
      subagentsCount: childLegs.length,
      relayChainsCount,
      relayLegsCount,
      recoveredErrorsCount: rootResolved.status === "recovered" ? rootData.toolErrorCount : 0,
      timeoutCount: rootData.timeoutErrorCount,
      unrecoveredErrorsCount: rootResolved.status === "error" ? Math.max(1, rootData.toolErrorCount) : 0,
      detachedWorkersCount,
      hitlTransactionIds: hitlArtifacts.map((h) => h.transactionId),
      findingsCount: allFindings.length,
      rootStatus: rootResolved.status,
      rootStatusLabel: rootResolved.label,
      totalCostUsd,
      totalDurationLabel: formatCallDuration(computedDurMs),
    },
    phases,
    orphanChains,
    hitlArtifacts,
    findings: allFindings,
  };
}
