/**
 * agents.ts — Chat operations, conversation history, model catalog, and run telemetry.
 * Connects to FastAPI `/api/agents` routes.
 */

import { apiFetch, appendTokenQuery, getApiBase, getAuthHeaders } from "./client";
import type { TraceEvent } from "./stream";

// Interface for synchronous chat response returned by POST /api/agents/ask
export interface AskResponse {
  response: string;           // Final generated markdown text from the agent
  agent: string;              // The specific agent that answered (e.g. "nexus")
  domain: string | null;      // Classified knowledge domain (e.g. "career", "general")
  confidence: number | null;  // Router confidence score between 0.0 and 1.0
  reasoning: string | null;   // Explanation of why the router selected this agent
  model_tier?: string | null; // Effective model tier used for this turn ("strong", "medium", "low")
  model_name?: string | null; // Concrete provider model identifier (e.g. "gemini-4-neon", "gemini-helium")
  cost_usd?: number | null;   // Estimated USD inference cost for this execution turn
  timestamp: string;          // ISO-8601 timestamp of response generation
}

// Interface describing verified USD per-1M-token pricing metadata returned by GET /api/agents/models
export interface ModelPricingInfo {
  input_per_m: number;        // Standard uncached input token rate in USD per 1M tokens
  output_per_m: number;       // Output / thinking token rate in USD per 1M tokens
  cached_per_m: number;       // Context-cached input read rate in USD per 1M tokens
  summary: string;            // Compact UI badge string (e.g. "$2 / $10", "$0.10 / $0.50")
  note?: string | null;       // Optional promo expiry or context-length step-up caveat
}

// Interface describing a single selectable model/tier option in the Chat UI
export interface ModelOption {
  id: string;                 // Selection key passed as `model_tier` (e.g. "ultra", "strong", "medium", "low", "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
  tier: "ultralow" | "low" | "medium" | "strong" | "ultra" | string; // Capability/cost tier
  provider?: string;          // LLM provider family ("gemini", "anthropic", "openai")
  model_name: string;         // Concrete LLM identifier (e.g. "gemini-4-carbon", "gemini-4-neon", "claude-opus-5-5")
  label: string;              // Standardized dropdown label (e.g. "Gemini 4 Carbon", "Gemini 4 Neon", "Claude Opus 5.5")
  short_label: string;        // Compact pill label (e.g. "Carbon", "Neon", "Helium", "Flash-Lite", "Fable 5.2", "Opus 5.5", "Sonnet 5.5", "Haiku 5.5")
  description: string;        // Single-sentence explanation of when to select this model
  pricing?: ModelPricingInfo; // Verified per-1M-token USD pricing summary and caveats
}

// Interface for the model catalog returned by GET /api/agents/models
export interface ModelsCatalogResponse {
  default_tier: string;       // Default tier configured in `.env` (`NEXUS_PRIMARY_TIER`)
  default_model: string;      // Concrete model name for the default tier
  provider: string;           // Active LLM provider ("gemini" or "openai")
  models: ModelOption[];      // Ordered list of selectable model options for each turn
}

// Interface for individual chat messages loaded from SQLite chats.db
export interface ChatHistoryEntry {
  id?: number;                // SQLite primary key (`messages.id`) used as deterministic branch anchor
  role: "user" | "assistant"; // Sender identifier determining bubble alignment & styling
  content: string;            // Raw markdown text of the message
  agent?: string;             // Optional agent name if sent by an AI assistant
  domain?: string | null;     // Optional domain classification
  confidence?: number | null; // Optional routing confidence score
  trace?: TraceEvent[];       // Optional array of execution steps for post-run inspection
  timestamp: string;          // ISO-8601 timestamp of message creation
  images?: string[];          // Optional array of attached image URLs or relative asset paths
  model_tier?: string | null; // Optional model tier executed during this turn
  model_name?: string | null; // Optional concrete model name executed during this turn
  cost_usd?: number | null;   // Optional calculated turn inference cost in USD
  has_trace?: boolean;        // Whether this message has full diagnostic trace events in SQLite trace_events
  run_id?: string | null;     // Linked 8-char execution run ID in `runs`
  run_status?: string | null; // Status of the linked run ("running", "done", "error", "interrupted")
}

// Interface representing a persistent conversation thread in the sidebar (with DAG branching lineage)
export interface Conversation {
  id: string;                            // UUID primary key linking to chats.db
  title: string;                         // User-visible thread title (e.g. "Career Outreach")
  active_agent?: string | null;          // Legacy sticky session agent (retained as optional for backward compatibility)
  created_at: string;                    // ISO-8601 creation timestamp
  last_updated: string;                  // ISO-8601 timestamp of last user/assistant message
  parent_conversation_id?: string | null;// Optional parent conversation UUID if spawned as a branch
  parent_message_id?: number | null;     // Optional SQLite `messages.id` in the parent where the fork occurred
  branch_mode?: "tangent" | "fork" | string | null; // Branching mode ('tangent' fresh ALU vs 'fork' full clone)
  merged_at?: string | null;             // ISO-8601 timestamp when distilled and merged back to parent
  title_source?: "placeholder" | "auto" | "manual" | "legacy" | string | null; // Provenance tracking whether AI auto-title ran or user renamed manually
  last_model_tier?: string | null;       // Remembered capability tier ("strong", "medium", "low") from the latest turn
  last_model_name?: string | null;       // Remembered concrete model identifier (e.g. "claude-opus-5-5", "gemini-4-neon") from the latest turn
  archived_at?: string | null;           // ISO-8601 UTC timestamp when soft-archived (`null`/undefined = active thread)
}

// Interface representing an isolated subagent lifecycle within a structured run snapshot
export interface SubagentRunRecord {
  agent_id: string;                 // Unique subagent identifier (e.g. "subagent-1")
  agent_name: string;               // Display name (e.g. "Subagent #1 (low)")
  parent_id: string | null;         // Parent orchestrator ID (typically "nexus")
  color: string;                    // Theme color assigned to this subagent
  model_tier: string;               // Model tier ("low", "medium", "strong")
  task_prompt: string;              // Full, untruncated task_prompt passed to spawn_subagent
  started_at: string | null;        // ISO-8601 UTC start timestamp
  ended_at: string | null;          // ISO-8601 UTC completion timestamp
  final_response: string | null;    // Full synthesis returned by the subagent
  cost_usd?: number | null;         // Estimated USD cost for this subagent's execution
  input_tokens?: number;            // Total prompt tokens evaluated by this subagent
  output_tokens?: number;           // Total completion tokens generated by this subagent
  cached_tokens?: number;           // Prompt tokens served from cache
  tool_calls: Array<{
    call_id?: string;
    tool?: string;
    args?: Record<string, unknown>;
    result?: string;
    timestamp?: string;
  }>;
  steps: TraceEvent[];              // Complete ordered trace steps executed inside this subagent
}

// Interface for lightweight run summaries returned by GET /api/agents/runs
export interface RunSummary {
  run_id: string;                   // 8-char UUID run identifier
  filename: string;                 // JSON filename on disk in logs/runs/
  timestamp: string;                // ISO-8601 UTC execution timestamp
  status?: string;                  // Run lifecycle status ("running", "done", "error", "interrupted")
  source?: string | null;           // Execution origin ("chat", "telegram", "mcp", "cli", "eval")
  thread_id: string;                // Conversation/LangGraph thread UUID
  thread_key?: string;              // Canonical grouping key matching `/audit/conversations`
  conversation_id?: string | null;  // Linked Chat conversation UUID (null for CLI/eval runs)
  conversation_title?: string | null; // Joined human title from `conversations.title` for sidebar grouping
  agent_name: string;               // Root agent name (e.g. "nexus")
  domain: string | null;            // Domain classification if applicable
  input_query: string;              // Full user query text
  output_response: string;          // Full assistant markdown response
  query_preview: string;            // Retained for backward compatibility
  response_preview: string;         // Retained for backward compatibility
  latency_seconds: number | null;   // Wall-clock execution time in seconds
  cost_usd?: number | null;         // Estimated USD inference cost
  tool_calls_count: number;         // Number of root tool calls executed
  subagents_count?: number;         // Number of isolated subagents spawned during the run
  trace_events_count?: number;      // Total telemetry trace steps emitted
  metadata?: Record<string, unknown>;
}

// Interface for full run snapshot details returned by GET /api/agents/runs/{run_id}
export interface RunSnapshot {
  run_id: string;
  timestamp: string;
  status?: string;
  source?: string | null;
  thread_id: string;
  thread_key?: string;
  conversation_id?: string | null;
  conversation_title?: string | null;
  agent_name: string;
  domain: string | null;
  confidence: number | null;
  reasoning: string | null;
  input_query: string;
  output_response: string;
  cost_usd?: number | null;
  latency_seconds: number | null;
  tool_calls: Array<{
    id?: string;
    name: string;
    args: Record<string, unknown>;
    result?: string | null;
  }>;
  subagents_count?: number;
  subagents?: SubagentRunRecord[];
  trace_events_count: number;
  trace_events: TraceEvent[];
  metadata: Record<string, unknown>;
}

// Fetches selectable per-turn model tiers and active provider catalog from GET /api/agents/models
export async function getAvailableModels(): Promise<ModelsCatalogResponse> {
  return apiFetch<ModelsCatalogResponse>("/api/agents/models");
}

// Synchronous one-shot query execution through NexusAgent with optional per-turn model tier override
export async function askBrain(
  query: string,
  conversationId: string,
  modelTier?: string,
  persistModelSelection?: boolean
): Promise<AskResponse> {
  return apiFetch<AskResponse>("/api/agents/ask", {
    method: "POST",
    body: JSON.stringify({
      query,
      conversation_id: conversationId,
      model_tier: modelTier,
      ...(persistModelSelection === false ? { persist_model_selection: false } : {}),
    }),
  });
}

// Loads historical messages for a specific conversation thread
// encodeURIComponent: Sanitizes query params to prevent URL syntax breakage
export async function getChatHistory(conversationId: string): Promise<ChatHistoryEntry[]> {
  return apiFetch<ChatHistoryEntry[]>(`/api/agents/ask/history?conversation_id=${encodeURIComponent(conversationId)}`);
}

// Fetches full untruncated trace events array on demand for a single message
// Used to lazy-load historical ThinkingPanel drawers without transferring multi-megabyte payloads in chat history
export async function getMessageTrace(messageId: number): Promise<TraceEvent[]> {
  const res = await apiFetch<{ message_id: number; trace: TraceEvent[] }>(`/api/agents/messages/${messageId}/trace`);
  return res.trace || [];
}

// Lists conversation threads for the UI sidebar (defaults to active non-archived threads)
// - options.includeArchived: when true, includes both active and archived conversations
// - options.archivedOnly: when true, returns only archived conversations
export async function getConversations(options?: {
  includeArchived?: boolean;
  archivedOnly?: boolean;
}): Promise<Conversation[]> {
  const params = new URLSearchParams();
  if (options?.archivedOnly) {
    params.set("archived_only", "true");
  } else if (options?.includeArchived) {
    params.set("include_archived", "true");
  }
  const qs = params.toString();
  return apiFetch<Conversation[]>(`/api/agents/ask/conversations${qs ? `?${qs}` : ""}`);
}

// Soft-archives a conversation thread so it moves to the Archived sidebar tab without deleting history
export async function archiveConversation(
  conversationId: string
): Promise<{ status: string; conversation_id: string; archived_at: string }> {
  return apiFetch<{ status: string; conversation_id: string; archived_at: string }>(
    `/api/agents/ask/conversations/${encodeURIComponent(conversationId)}/archive`,
    {
      method: "POST",
    }
  );
}

// Restores a soft-archived conversation thread back to the Active sidebar list
export async function unarchiveConversation(
  conversationId: string
): Promise<{ status: string; conversation_id: string }> {
  return apiFetch<{ status: string; conversation_id: string }>(
    `/api/agents/ask/conversations/${encodeURIComponent(conversationId)}/unarchive`,
    {
      method: "POST",
    }
  );
}

// Creates a new conversation thread entry in chats.db (optionally seeding its remembered model metadata)
export async function createConversation(
  title: string = "New Chat",
  lastModel?: { tier?: string | null; name?: string | null }
): Promise<{ conversation_id: string }> {
  return apiFetch<{ conversation_id: string }>("/api/agents/ask/conversations", {
    method: "POST",
    body: JSON.stringify({
      title,
      // Conditional spread omits nullish model fields so payloads stay minimal for callers passing only `title`
      ...(lastModel?.tier ? { last_model_tier: lastModel.tier } : {}),
      ...(lastModel?.name ? { last_model_name: lastModel.name } : {}),
    }),
  });
}

// Deletes a conversation thread and its associated message rows via cascade
export async function deleteConversation(conversationId: string): Promise<{ status: string }> {
  return apiFetch<{ status: string }>(`/api/agents/ask/conversations/${conversationId}`, {
    method: "DELETE",
  });
}

// Updates the display title of an existing conversation thread
// - conversationId: UUID string linking to chats.db record
// - title: new user-specified or edited thread title string
// Promise settles with `{ status: "updated", conversation_id, title }` on success
export async function updateConversationTitle(
  conversationId: string,
  title: string
): Promise<{ status: string; conversation_id?: string; title?: string }> {
  return apiFetch<{ status: string; conversation_id?: string; title?: string }>(
    `/api/agents/ask/conversations/${conversationId}`,
    {
      method: "PATCH",
      body: JSON.stringify({ title }),
    }
  );
}

// Automatically generates a concise 3-6 word topic title using the low-tier model (Flash-Lite / Haiku)
// - conversationId: target conversation thread to summarize and update in SQLite chats.db
// - force: when true (manual ✨ trigger), regenerates even if already titled; when false, coalesces with backend Turn-1 job
// Promise settles with `{ status: "updated" | "unchanged", conversation_id, title }`
export async function autoGenerateConversationTitle(
  conversationId: string,
  force = true
): Promise<{ status: string; conversation_id?: string; title?: string; fallback?: boolean }> {
  return apiFetch<{ status: string; conversation_id?: string; title?: string; fallback?: boolean }>(
    `/api/agents/ask/conversations/${conversationId}/auto-title?force=${force ? "true" : "false"}`,
    {
      method: "POST",
    }
  );
}

// Fetches recent structured run summaries from SQLite `runs` (supports legacy string `agent` arg or options object)
export async function getAgentRuns(
  limit = 80,
  agentOrOptions?: string | { agent?: string; conversationId?: string }
): Promise<RunSummary[]> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (typeof agentOrOptions === "string") {
    if (agentOrOptions) params.set("agent", agentOrOptions);
  } else if (agentOrOptions) {
    if (agentOrOptions.agent) params.set("agent", agentOrOptions.agent);
    if (agentOrOptions.conversationId) params.set("conversation_id", agentOrOptions.conversationId);
  }
  return apiFetch<RunSummary[]>(`/api/agents/runs?${params.toString()}`);
}

// Paginated conversation/thread summary returned by GET /api/agents/audit/conversations
export interface AuditConversationSummary {
  thread_key: string;
  conversation_id?: string | null;
  conversation_title?: string | null;
  title: string;
  has_live_conversation: boolean;
  source: string;
  runs_count: number;
  latest_run_id: string;
  latest_timestamp: string;
  first_timestamp: string;
  total_cost_usd: number;
  total_latency_seconds: number;
  total_subagents_count: number;
  has_error: boolean;
  has_interrupted: boolean;
  has_running: boolean;
}

export interface AuditConversationListResponse {
  items: AuditConversationSummary[];
  total_count: number;
  empty_hidden_count: number;
  has_more: boolean;
  next_offset: number;
}

// Fetches one lazy-loaded page of conversation groups across ALL runs in SQLite `chats.db`
export async function getAuditConversations(options?: {
  limit?: number;
  offset?: number;
  query?: string;
  hideEmpty?: boolean;
}): Promise<AuditConversationListResponse> {
  const params = new URLSearchParams();
  params.set("limit", String(options?.limit ?? 40));
  params.set("offset", String(options?.offset ?? 0));
  if (options?.query && options.query.trim()) {
    params.set("q", options.query.trim());
  }
  if (options?.hideEmpty === false) {
    params.set("hide_empty", "false");
  }
  return apiFetch<AuditConversationListResponse>(`/api/agents/audit/conversations?${params.toString()}`);
}

// Fetches ALL chronological run snapshots (`Run 1` -> `Run N`) belonging to a single conversation/thread key
export async function getAuditConversationRuns(threadKey: string): Promise<RunSnapshot[]> {
  return apiFetch<RunSnapshot[]>(`/api/agents/audit/conversations/${encodeURIComponent(threadKey)}/runs`);
}

// Fetches a single complete, untruncated run snapshot by run_id
export async function getAgentRun(runId: string): Promise<RunSnapshot> {
  return apiFetch<RunSnapshot>(`/api/agents/runs/${encodeURIComponent(runId)}`);
}

// ── Content-Addressed Trace Blobs (`trace_blobs`) ──────────────────────────

// Interface describing one folded entry inside an `agent_start` or `llm_call` `context_manifest` array
export interface ContextManifestEntry {
  role: string;                // Section discriminator ("system", "protocol", "tools", "prehydrated", "history", "prompt")
  label: string;               // Human-readable label shown on the folded row
  hash: string;                // SHA-256 hex digest pointing to SQLite `trace_blobs.hash`
  kind: string;                // Backend blob kind ("system_prompt", "tool_schemas", "prehydrated_context", etc.)
  chars: number;               // Exact UTF-8 character count of the scrubbed blob
  approx_tokens: number;       // Deterministic ceiling(chars / 4) token estimate
  tool_names?: string[];       // Optional bound tool names list on `tools` entries
  context_files?: string[];    // Optional hydrated filenames on `prehydrated` entries
}

// Interface describing aggregate `context_summary` telemetry attached to `agent_start` / `llm_call`
export interface ContextSummary {
  total_chars: number;         // Sum of `chars` across all entries in `context_manifest`
  approx_tokens: number;       // Estimated total tokens (`ceil(total_chars / 4)`)
  section_count: number;       // Number of manifest blocks
  prior_messages_count: number;// Number of prior conversation/loop messages included
  tool_count: number;          // Number of bound tool schemas included
}

// Interface describing the JSON response from GET /api/agents/trace-blobs/{blob_hash}
export interface TraceBlobItem {
  hash: string;
  kind: string;
  content: string;
  char_count: number;
  approx_tokens: number;
  created_at: string;
}

// Process-local browser cache + in-flight request deduplication so sibling subagents share fetched `trace_blobs`
const traceBlobCache = new Map<string, string>();
const traceBlobInflight = new Map<string, Promise<string>>();

// Fetches one deduplicated context blob by SHA-256 hash, caching the content in browser memory
export async function getTraceBlobContent(hash: string): Promise<string> {
  const cached = traceBlobCache.get(hash);
  if (cached !== undefined) return cached;

  const inflight = traceBlobInflight.get(hash);
  if (inflight) return inflight;

  const req = apiFetch<TraceBlobItem>(`/api/agents/trace-blobs/${encodeURIComponent(hash)}`)
    .then((res) => {
      traceBlobCache.set(hash, res.content);
      return res.content;
    })
    .finally(() => {
      traceBlobInflight.delete(hash);
    });

  traceBlobInflight.set(hash, req);
  return req;
}

// Batch-fetches any uncached context blobs for full-context reconstruction in one HTTP round-trip
export async function getTraceBlobsBatch(hashes: string[]): Promise<Record<string, string>> {
  const result: Record<string, string> = {};
  const missing: string[] = [];

  for (const h of hashes) {
    if (!h) continue;
    const cached = traceBlobCache.get(h);
    if (cached !== undefined) {
      result[h] = cached;
    } else if (!missing.includes(h)) {
      missing.push(h);
    }
  }

  if (missing.length > 0) {
    const res = await apiFetch<{ blobs: Record<string, TraceBlobItem> }>("/api/agents/trace-blobs/batch", {
      method: "POST",
      body: JSON.stringify({ hashes: missing }),
    });
    for (const [h, item] of Object.entries(res.blobs || {})) {
      traceBlobCache.set(h, item.content);
      result[h] = item.content;
    }
  }
  return result;
}

// Interface describing the JSON metadata returned by POST /api/agents/upload
// Supports single images as well as rasterized multi-page PDF documents
export interface UploadImageResponse {
  url: string;           // Relative URL endpoint (e.g. /api/agents/uploads/<uuid>.png)
  filename: string;      // Unique disk filename in logs/uploads/
  mime_type: string;     // MIME type (e.g. image/png, application/pdf)
  width: number;         // Resized/verified pixel width
  height: number;        // Resized/verified pixel height
  page_urls?: string[];  // For multi-page PDFs: array of all rendered page image URLs
  page_count?: number;   // Total page count for PDF documents
}

// Resolves a relative upload path, absolute URL, or base64 data URI to an absolute URL for <img> tags
export function resolveImageUrl(urlOrPath: string): string {
  if (!urlOrPath) return "";
  if (
    urlOrPath.startsWith("http://") ||
    urlOrPath.startsWith("https://") ||
    urlOrPath.startsWith("data:") ||
    urlOrPath.startsWith("blob:")
  ) {
    return urlOrPath;
  }
  const base = getApiBase();
  return appendTokenQuery(`${base}${urlOrPath.startsWith("/") ? "" : "/"}${urlOrPath}`);
}

// Uploads a binary image file via multipart/form-data to POST /api/agents/upload
export async function uploadImage(file: File): Promise<UploadImageResponse> {
  const formData = new FormData();
  formData.append("file", file);
  const base = getApiBase();
  const res = await fetch(`${base}/api/agents/upload`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: formData,
  });
  if (!res.ok) {
    const errText = await res.text();
    throw new Error(`Upload failed (${res.status}): ${errText}`);
  }
  return res.json();
}

// Interface describing the JSON response returned by POST /api/agents/stop-and-revert
export interface StopAndRevertResponse {
  status: string;                  // Outcome status (e.g. "stopped_and_reverted")
  restored_query: string;          // User prompt text restored from the reverted turn
  restored_images?: string[];      // Attached image URLs restored from the reverted turn
  cancelled_hitl_count: number;    // Count of unapproved HITL mutations cancelled
  reverted_messages_count: number; // Count of messages purged from chats.db
}

/**
 * Halts any active agent execution for the target thread and rolls back all state:
 *   1. Signals the backend worker thread and LangGraph nodes to immediately stop.
 *   2. Cancels all unapproved pending HITL transactions (file creations, edits, moves, deletions).
 *   3. Rolls back LangGraph checkpointer SQLite database (`memory.sqlite`) to pre-turn state.
 *   4. Purges the turn's user and assistant messages from SQLite `chats.db`.
 *   5. Restores the user's prompt text and attached images for immediate composer recovery.
 *
 * @param conversationId The UUID of the conversation thread to stop and revert.
 * @returns A promise resolving to the StopAndRevertResponse payload.
 */
export async function stopAndRevertTurn(
  conversationId: string
): Promise<StopAndRevertResponse> {
  return apiFetch<StopAndRevertResponse>("/api/agents/stop-and-revert", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ conversation_id: conversationId }),
  });
}

// Interface describing the runtime state of an in-flight background turn returned by /api/agents/ask/active
export interface ActiveRunStatus {
  active: boolean;                 // True when a background pipeline thread is currently executing for this conversation
  conversation_id: string;         // Target conversation UUID
  query?: string;                  // User prompt currently being processed
  model_tier?: string | null;      // Model tier selected for this active turn
  model_name?: string | null;      // Concrete model identifier executing this turn (e.g. "gemini-4-neon")
  model_label?: string | null;     // Formatted model label for the live status indicator
  user_message_id?: number | null; // SQLite messages.id assigned to the turn's user message
  started_at?: string;             // ISO-8601 UTC start timestamp
  step_count?: number;             // Number of trace events buffered so far on the server
  is_stopped?: boolean;            // Whether Stop & Revert has been signaled for this run
}

// Fetches all currently active background conversation turns (used for sidebar running indicators)
export async function getActiveRuns(): Promise<{ active_runs: ActiveRunStatus[] }> {
  return apiFetch<{ active_runs: ActiveRunStatus[] }>("/api/agents/ask/active");
}

// Checks whether a specific conversation has an active in-flight turn that the UI can re-attach to
export async function getActiveRunStatus(conversationId: string): Promise<ActiveRunStatus> {
  return apiFetch<ActiveRunStatus>(`/api/agents/ask/active/${encodeURIComponent(conversationId)}`);
}

// Lightweight metadata summary for one cached external capture (`conversation_captures` row minus `content` body)
export interface ConversationCaptureSummary {
  cache_key: string;          // Deterministic handle (`cache://tab/<slug>`, `cache://web/<slug>`, `cache://email/<id>`)
  conversation_id: string;    // Owning conversation thread UUID
  source_type: string;        // Origin category token ("tab", "web", "email")
  source_url: string | null;  // Canonicalized origin HTTP(S) URL, or null for non-URL captures (e.g., emails)
  title: string;              // Human-readable capture title
  char_count: number;         // Character length of the verbatim stored body
  created_at: string;         // ISO-8601 UTC timestamp when this capture was last stored or updated
}

// Full capture payload returned on demand when inspecting one entry in the Cache viewer modal
export interface ConversationCaptureDetail extends ConversationCaptureSummary {
  content: string;            // Unabridged verbatim Markdown or plain-text capture body
}

// Response envelope from GET /api/agents/ask/conversations/{conversation_id}/captures
export interface ConversationCapturesListResponse {
  conversation_id: string;              // Thread UUID queried
  count: number;                        // Total cached captures in this conversation (powers live header count)
  captures: ConversationCaptureSummary[]; // Ordered newest-first metadata list (omits raw `content`)
}

// Fetches lightweight capture metadata list for `conversationId` (`Promise` settles with count + summaries)
export async function getConversationCaptures(
  conversationId: string
): Promise<ConversationCapturesListResponse> {
  return apiFetch<ConversationCapturesListResponse>(
    `/api/agents/ask/conversations/${encodeURIComponent(conversationId)}/captures`
  );
}

// Fetches one capture's full verbatim `content` by `cacheKey` (sent via `?key=` query param because `cache://` contains slashes)
export async function getConversationCaptureItem(
  conversationId: string,
  cacheKey: string
): Promise<ConversationCaptureDetail> {
  return apiFetch<ConversationCaptureDetail>(
    `/api/agents/ask/conversations/${encodeURIComponent(conversationId)}/captures/item?key=${encodeURIComponent(cacheKey)}`
  );
}



