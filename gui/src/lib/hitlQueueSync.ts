/**
 * hitlQueueSync.ts — Pure polling constants, structural equality checks, and selection reconciliation
 * for the HITL Control Panel (`/hitl`).
 *
 * Kept outside `app/hitl/page.tsx` so Next.js App Router route validation never rejects non-page exports
 * and Node.js unit tests can import/transpile these helpers directly without DOM or React dependencies.
 */

import type { HitlRevision, Transaction } from "@/lib/api";

// 5-second visible-tab poll cadence while the reviewer has `/hitl` open so newly staged agent edits appear promptly.
export const HITL_QUEUE_POLL_INTERVAL_MS = 5_000;

// 800ms debounce window preventing duplicate fetches when `visibilitychange`, `focus`, and `online` fire back-to-back.
export const HITL_FOCUS_SYNC_THROTTLE_MS = 800;

// Normalizes optional nullable string fields (`undefined` vs `null`) into a consistent `string | null` for comparison.
function normNullable(value?: string | null): string | null {
  return value ?? null;
}

// Compares optional string arrays element-by-element (treating `undefined` as empty `[]`).
function areStringArraysEqual(a?: string[], b?: string[]): boolean {
  const left = a ?? [];
  const right = b ?? [];
  if (left.length !== right.length) return false;
  for (let i = 0; i < left.length; i++) {
    if (left[i] !== right[i]) return false;
  }
  return true;
}

/**
 * Compares two `Transaction` objects across all semantically relevant fields so background polls
 * only trigger React state updates (and Monaco/Markdown re-diffs) when a ticket genuinely changed.
 *
 * - a: Previously cached transaction object.
 * - b: Freshly fetched transaction object from `/api/hitl/pending`.
 * - Returns: `true` when all fields match identically; `false` if any metadata or diff content changed.
 */
export function isSameHitlTransaction(a: Transaction, b: Transaction): boolean {
  if (a === b) return true;
  return (
    a.id === b.id &&
    a.agent_name === b.agent_name &&
    a.action_type === b.action_type &&
    a.target_file === b.target_file &&
    normNullable(a.destination_file) === normNullable(b.destination_file) &&
    normNullable(a.original_content) === normNullable(b.original_content) &&
    a.proposed_content === b.proposed_content &&
    normNullable(a.reasoning) === normNullable(b.reasoning) &&
    a.status === b.status &&
    a.created_at === b.created_at &&
    normNullable(a.conversation_id) === normNullable(b.conversation_id) &&
    normNullable(a.thread_id) === normNullable(b.thread_id) &&
    normNullable(a.agent_id) === normNullable(b.agent_id) &&
    normNullable(a.agent_role) === normNullable(b.agent_role) &&
    normNullable(a.run_id) === normNullable(b.run_id) &&
    normNullable(a.rejection_reason) === normNullable(b.rejection_reason) &&
    normNullable(a.resolved_at) === normNullable(b.resolved_at) &&
    normNullable(a.source_file) === normNullable(b.source_file) &&
    normNullable(a.source_sha256) === normNullable(b.source_sha256) &&
    areStringArraysEqual(a.contributor_conversation_ids, b.contributor_conversation_ids)
  );
}

/**
 * Compares two `Transaction[]` arrays element-by-element using `isSameHitlTransaction`.
 * Preserves existing array references in React state when background polls return identical queues.
 *
 * - prev: Current `transactions` state array.
 * - next: Newly fetched pending queue array.
 * - Returns: `true` if length, ordering, and every transaction field are identical.
 */
export function areHitlTransactionListsEqual(
  prev: Transaction[],
  next: Transaction[],
): boolean {
  if (prev === next) return true;
  if (prev.length !== next.length) return false;
  for (let i = 0; i < prev.length; i++) {
    if (!isSameHitlTransaction(prev[i], next[i])) {
      return false;
    }
  }
  return true;
}

/**
 * Compares two `HitlRevision[]` undo ledger arrays element-by-element.
 * Prevents needless re-renders of the collapsible Recently Applied drawer during background polls.
 *
 * - prev: Current `revisions` state array.
 * - next: Newly fetched recent revisions array.
 * - Returns: `true` if length, ordering, and every revision field are identical.
 */
export function areHitlRevisionListsEqual(
  prev: HitlRevision[],
  next: HitlRevision[],
): boolean {
  if (prev === next) return true;
  if (prev.length !== next.length) return false;
  for (let i = 0; i < prev.length; i++) {
    const a = prev[i];
    const b = next[i];
    if (a === b) continue;
    if (
      a.id !== b.id ||
      a.tx_id !== b.tx_id ||
      a.target_file !== b.target_file ||
      normNullable(a.destination_file) !== normNullable(b.destination_file) ||
      a.rolled_back !== b.rolled_back ||
      a.created_at !== b.created_at ||
      normNullable(a.rolled_back_at) !== normNullable(b.rolled_back_at) ||
      a.agent_name !== b.agent_name ||
      a.action_type !== b.action_type ||
      normNullable(a.reasoning) !== normNullable(b.reasoning) ||
      normNullable(a.conversation_id) !== normNullable(b.conversation_id) ||
      normNullable(a.thread_id) !== normNullable(b.thread_id) ||
      normNullable(a.agent_id) !== normNullable(b.agent_id) ||
      normNullable(a.agent_role) !== normNullable(b.agent_role) ||
      normNullable(a.run_id) !== normNullable(b.run_id)
    ) {
      return false;
    }
  }
  return true;
}

// Result returned by `reconcileSelectedTransaction` describing what changed for the active ticket panel.
export interface SelectedTxReconciliation {
  nextSelected: Transaction | null;
  selectionChanged: boolean; // True when active ticket ID changed (including null <-> ticket)
  contentChanged: boolean;   // True when same ticket ID remained selected but its fields changed (e.g. rebased elsewhere)
}

/**
 * Reconciles the reviewer's currently selected ticket against a freshly fetched pending queue.
 *
 * Guarantees non-disruptive live sync:
 * 1. When `keepId` is supplied (e.g., post-rebase or undo), selects that ticket if still pending.
 * 2. Otherwise preserves `current.id` if still present so incoming tickets never steal focus from what the user is reading.
 * 3. Preserves the exact `current` object reference (`===`) when its contents are unchanged so `<RenderedMarkdownDiff>`
 *    and Monaco `<DiffEditor>` do not recompute diffs or lose scroll position.
 * 4. Auto-selects `nextPending[0]` when the queue transitions from empty to non-empty or when the active ticket was resolved elsewhere.
 *
 * - current: Currently selected `Transaction` (or `null` when queue was empty).
 * - nextPending: Freshly fetched pending `Transaction[]` list.
 * - keepId: Optional explicit transaction ID to keep focused after an operation.
 * - Returns: `SelectedTxReconciliation` detailing the next selection and whether ID or content changed.
 */
export function reconcileSelectedTransaction(
  current: Transaction | null,
  nextPending: Transaction[],
  keepId?: number,
): SelectedTxReconciliation {
  const targetId = keepId !== undefined ? keepId : current?.id;
  const preferred =
    targetId !== undefined ? nextPending.find((t) => t.id === targetId) : undefined;
  const candidate = preferred ?? nextPending[0] ?? null;

  if (current !== null && candidate !== null && current.id === candidate.id) {
    if (isSameHitlTransaction(current, candidate)) {
      return {
        nextSelected: current,
        selectionChanged: false,
        contentChanged: false,
      };
    }
    return {
      nextSelected: candidate,
      selectionChanged: false,
      contentChanged: true,
    };
  }

  return {
    nextSelected: candidate,
    selectionChanged: (current?.id ?? null) !== (candidate?.id ?? null),
    contentChanged: false,
  };
}
