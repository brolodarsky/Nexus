/**
 * hitlLabels.ts — Pure formatting and provenance-deduplication helpers for the HITL Control Panel (`/hitl`).
 * Kept outside `app/hitl/page.tsx` so Next.js App Router route validation never rejects non-page exports.
 */

// HitlProvenance: normalized conversation & thread IDs to render without duplicate or redundant pills.
// - convId: canonical chat conversation UUID (`null` for legacy/CLI tickets lacking `conversation_id`).
// - threadId: genuinely distinct LangGraph/subagent thread ID (`null` when identical to `convId` or `<convId>:<agentId>`).
export interface HitlProvenance {
  convId: string | null;
  threadId: string | null;
}

// Normalizes optional ID strings by trimming whitespace and treating empty or `"unspecified"` sentinels as null.
function normalizeIdValue(raw?: string | null): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.toLowerCase() === "unspecified") return null;
  return trimmed;
}

/**
 * Resolves which provenance IDs (`convId` and optional distinct `threadId`) should be displayed on a HITL card.
 * Deduplicates identical `thread_id === conversation_id` (Head Agent turns) and redundant subagent composite
 * IDs (`<conversation_id>:<agent_id>`) that are already communicated by `Conv ID` + `Agent ID`.
 *
 * - tx: Partial HITL transaction carrying `conversation_id`, `thread_id`, and `agent_id`.
 * - Returns: `HitlProvenance` with `convId` and optional `threadId` (`null` when redundant).
 */
export function resolveHitlProvenance(tx: {
  conversation_id?: string | null;
  thread_id?: string | null;
  agent_id?: string | null;
}): HitlProvenance {
  const convId = normalizeIdValue(tx.conversation_id);
  const threadId = normalizeIdValue(tx.thread_id);
  const agentId = normalizeIdValue(tx.agent_id);

  if (!threadId) {
    return { convId, threadId: null };
  }
  // Legacy/CLI/eval tickets without `conversation_id` fall back to displaying their `thread_id`
  if (!convId) {
    return { convId: null, threadId };
  }
  // Suppress `thread_id` when it matches `conversation_id` (Head Agent default)
  if (threadId === convId) {
    return { convId, threadId: null };
  }
  // Suppress composite `<convId>:<agentId>` when `Agent ID` already carries `agentId`
  if (agentId && threadId === `${convId}:${agentId}`) {
    return { convId, threadId: null };
  }
  return { convId, threadId };
}

// Known harness prefixes/tokens identifying an external IDE or CLI agent rather than Nexus's internal graph.
const EXTERNAL_AGENT_TOKENS = new Set([
  "external agent",
  "mcp client",
  "mcp_client",
  "antigravity",
  "claude_code",
  "cursor",
  "codex",
]);

/**
 * Returns `true` when an HITL transaction originated from an external IDE/CLI harness
 * (via MCP or the External Agent Adapter) rather than Nexus's internal `Head Agent` or `Subagent` runtime.
 *
 * - agentRole: Optional explicit role column (`tx.agent_role`).
 * - fallbackAgentName: Optional legacy `tx.agent_name` column.
 * - agentId: Optional `tx.agent_id` provenance (e.g. `"external:antigravity"`, `"external:claude_code"`).
 */
export function isExternalHitlAgent(
  agentRole?: string | null,
  fallbackAgentName?: string | null,
  agentId?: string | null,
): boolean {
  const candidates = [agentRole, fallbackAgentName, agentId];
  for (const candidate of candidates) {
    const lower = candidate?.trim().toLowerCase();
    if (!lower) continue;
    if (EXTERNAL_AGENT_TOKENS.has(lower)) return true;
    if (lower.startsWith("external:") || lower.startsWith("external agent (")) return true;
  }
  return false;
}

/**
 * Normalizes historical/backend agent role labels so legacy `"Commander"` and raw `"nexus"` identifiers
 * display consistently as `"Head Agent"`, while external IDE/CLI harness writes normalize to `"External Agent"`.
 *
 * - agentRole: Optional explicit role string stored on the HITL transaction (e.g. `"Commander (strong)"`).
 * - fallbackAgentName: Optional legacy `agent_name` column fallback (e.g. `"nexus_agent"`).
 * - agentId: Optional `agent_id` column used to detect `"external:<harness>"` provenance.
 * - Returns: Human-readable role label (e.g. `"Head Agent"`, `"External Agent"`, `"Subagent #1 (low · drafter)"`).
 */
export function formatHitlAgentRole(
  agentRole?: string | null,
  fallbackAgentName?: string | null,
  agentId?: string | null,
): string {
  if (isExternalHitlAgent(agentRole, fallbackAgentName, agentId)) {
    return "External Agent";
  }

  const raw = agentRole?.trim() || fallbackAgentName?.trim() || "Head Agent";
  const lower = raw.toLowerCase();

  // Exact match normalization for legacy root-agent identifiers
  if (
    lower === "nexus" ||
    lower === "nexus_agent" ||
    lower === "nexusagent" ||
    lower === "commander"
  ) {
    return "Head Agent";
  }

  // Preserve tier/profile suffix on legacy `"Commander (<rest>)"` strings
  if (lower.startsWith("commander (")) {
    return `Head Agent (${raw.slice("commander (".length)}`;
  }

  return raw;
}
