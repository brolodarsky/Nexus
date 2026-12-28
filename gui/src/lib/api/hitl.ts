/**
 * hitl.ts — Human-in-the-Loop (HITL) safety verification, diff approvals, rebase, rollback, and conflict handling.
 * Connects to FastAPI `/api/hitl` routes.
 */

import { apiFetch } from "./client";

// Interface representing a pending file modification in the HITL transaction queue
export interface Transaction {
  id: number;                 // Auto-incrementing primary key in hitl.db
  agent_name: string;         // Display role/label of the proposing agent (e.g. "Head Agent (strong)")
  action_type: string;        // Type of modification ("modify" | "create" | "move" | "delete")
  target_file: string;        // Vault-relative path to target file (or source file for moves)
  destination_file?: string | null; // Destination Vault-relative path (for "move" action_type)
  original_content: string | null; // Previous file content (for pre-commit diff preview)
  proposed_content: string;   // New content drafted by the agent (empty for "delete")
  reasoning: string | null;   // Plain-English explanation of why change is needed
  status: string;             // "pending" | "approved" | "rejected" | "rolled_back" | "superseded"
  created_at: string;         // ISO-8601 creation timestamp
  conversation_id?: string | null; // Chat conversation UUID that triggered the edit
  thread_id?: string | null;       // LangGraph checkpointer or subagent thread ID (e.g. "<conv_id>:subagent-1")
  agent_id?: string | null;        // Machine identifier of the executing agent ("nexus" | "subagent-1")
  agent_role?: string | null;      // Human-readable role ("Head Agent (strong)" | "Subagent #1 (low)")
  run_id?: string | null;          // 8-char execution run ID linking this ticket to `runs` & `/audit`
  rejection_reason?: string | null; // Optional human feedback attached when rejecting the card
  resolved_at?: string | null;      // ISO-8601 UTC timestamp when approved, rejected, or rolled back
  source_file?: string | null;      // Allowlisted `logs/` staging path for `archive_asset` transactions
  source_sha256?: string | null;    // SHA-256 checksum verified during `archive_asset` commit
  contributor_conversation_ids?: string[]; // Deduplicated root conversation IDs that stacked edits onto this card
}

// Asynchronous HITL lifecycle event row recorded in `hitl_outcomes` for agent feedback
export interface HitlOutcome {
  id: number;                      // Primary key in hitl_outcomes
  tx_id: number;                   // Foreign transaction ID in transactions
  outcome: string;                 // "approved" | "rejected" | "rolled_back" | "rebased" | "stale_base" | "rebase_conflict"
  action_type: string;             // Action type ("modify" | "create" | "move" | "delete")
  target_file: string;             // Vault-relative target path (or source path for moves)
  destination_file?: string | null;
  conversation_id?: string | null;
  thread_id?: string | null;
  agent_id?: string | null;
  agent_role?: string | null;
  run_id?: string | null;          // 8-char execution run ID that staged the parent transaction
  detail?: string | null;          // Optional rejection reason or conflict/commit summary
  forced: number;                  // 1 if force-overridden over disk drift, else 0
  created_at: string;
  delivered_at?: string | null;    // NULL until an agent turn consumes and persists this notice
  delivered_run_id?: string | null;
  tx_status?: string | null;       // Current joined status from transactions
}

// Structured 409 body returned when approve/rollback/rebase hits a commit-integrity conflict
export interface HitlConflictDetail {
  code: "stale_base" | "merge_conflict"; // stale_base = disk drifted; merge_conflict = rebase edits overlap
  message: string;                       // Human-readable explanation from the engine
  current_content?: string | null;       // Current disk text (stale_base only); null if the note was deleted
}

// Type guard: narrows an unknown `ApiError.detail` to HitlConflictDetail (`detail is X` tells TS the check's meaning)
export function isHitlConflict(detail: unknown): detail is HitlConflictDetail {
  return typeof detail === "object" && detail !== null && "code" in detail;
}

// Lightweight row from the `revisions` snapshot ledger, used for the Undo list
export interface HitlRevision {
  id: number;                 // Revision primary key
  tx_id: number;              // Transaction that produced this write
  target_file: string;        // Vault-relative path that was written
  destination_file?: string | null; // Optional destination path for moved notes
  rolled_back: number;        // 0 = live, 1 = already undone (SQLite has no boolean type)
  created_at: string;         // When the approval was applied
  rolled_back_at: string | null;
  agent_name: string;
  action_type: string;
  reasoning: string | null;
  conversation_id?: string | null;
  thread_id?: string | null;
  agent_id?: string | null;
  agent_role?: string | null;
  run_id?: string | null;          // 8-char execution run ID that staged the transaction
}

// Result returned by approve / rollback
export interface HitlCommitResult {
  status: string;
  message: string;
  revision_id: number;
  target_file: string;
  destination_file?: string | null;
  forced: boolean;            // True only if a real conflict was overridden with force
}

// Lists all uncommitted changes awaiting human approval in the HITL panel (oldest-first / FIFO)
export async function getPendingHitl(): Promise<Transaction[]> {
  return apiFetch<Transaction[]>("/api/hitl/pending");
}

// Commits a pending transaction to disk (Phase 2 of Two-Phase Commit)
// force=true overrides a 409 stale_base conflict (prior disk content is still snapshotted for Undo)
export async function approveHitl(id: number, force = false): Promise<HitlCommitResult> {
  return apiFetch<HitlCommitResult>(`/api/hitl/${id}/approve${force ? "?force=true" : ""}`, { method: "POST" });
}

// Discards a pending transaction without applying changes to disk, optionally recording a rejection reason for the agent
export async function rejectHitl(
  id: number,
  reason?: string,
): Promise<{ status: string; message: string; reason?: string | null }> {
  const trimmed = reason?.trim();
  return apiFetch<{ status: string; message: string; reason?: string | null }>(
    `/api/hitl/${id}/reject`,
    trimmed
      ? { method: "POST", body: JSON.stringify({ reason: trimmed }) }
      : { method: "POST" },
  );
}

// Queries recent HITL lifecycle outcomes (approved, rejected, rolled_back, rebased, stale_base, rebase_conflict)
export async function getHitlOutcomes(params?: {
  conversation_id?: string;
  status?: string;
  only_undelivered?: boolean;
  limit?: number;
}): Promise<HitlOutcome[]> {
  // URLSearchParams: Safely encodes optional query parameters without trailing `?` when empty
  const search = new URLSearchParams();
  if (params?.conversation_id) search.set("conversation_id", params.conversation_id);
  if (params?.status) search.set("status", params.status);
  if (params?.only_undelivered) search.set("only_undelivered", "true");
  if (params?.limit !== undefined) search.set("limit", String(params.limit));
  const qs = search.toString();
  return apiFetch<HitlOutcome[]>(`/api/hitl/outcomes${qs ? `?${qs}` : ""}`);
}

// Restores an approved note to its pre-approval snapshot (409 if edited since approval unless force=true)
export async function rollbackHitl(id: number, force = false): Promise<HitlCommitResult> {
  return apiFetch<HitlCommitResult>(`/api/hitl/${id}/rollback${force ? "?force=true" : ""}`, { method: "POST" });
}

// Re-stages a stale pending edit on top of the current disk text via 3-way merge (409 merge_conflict on overlap)
export async function rebaseHitl(id: number): Promise<{ status: string; rebased: boolean; message: string }> {
  return apiFetch<{ status: string; rebased: boolean; message: string }>(`/api/hitl/${id}/rebase`, { method: "POST" });
}

// Lists recently applied revisions (newest first) for the Undo list
export async function getRecentRevisions(limit = 10): Promise<HitlRevision[]> {
  return apiFetch<HitlRevision[]>(`/api/hitl/revisions/recent?limit=${limit}`);
}

// Custom DOM event name broadcast whenever the HITL pending queue count changes so `Sidebar.tsx` updates in 0ms without polling lag
export const HITL_QUEUE_UPDATED_EVENT = "nexus:hitl-updated";

// Payload shape carried inside `CustomEvent<HitlQueueUpdatedDetail>`
export interface HitlQueueUpdatedDetail {
  pendingCount?: number; // Exact pending transaction count when already known by the caller (`/hitl`)
}

// Dispatches a cross-component browser event notifying the global navigation rail that HITL pending count changed
export function dispatchHitlQueueUpdated(pendingCount?: number): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent<HitlQueueUpdatedDetail>(HITL_QUEUE_UPDATED_EVENT, {
      detail: { pendingCount },
    })
  );
}


