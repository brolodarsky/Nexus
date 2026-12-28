/**
 * test_hitl_queue_sync.js — Node.js regression suite for non-disruptive HITL Review Queue auto-sync.
 *
 * Verifies:
 * 1. `isSameHitlTransaction`, `areHitlTransactionListsEqual`, and `areHitlRevisionListsEqual` detect
 *    identical vs modified transactions/revisions accurately (normalizing `undefined` vs `null`).
 * 2. `reconcileSelectedTransaction` preserves exact object reference (`===`) when new tickets arrive
 *    and the active ticket is unchanged, auto-selects `nextPending[0]` when transitioning from empty to
 *    non-empty, flags `contentChanged: true` on in-place rebases, falls back cleanly when the active
 *    ticket disappears, and honors explicit `keepId`.
 * 3. Source-text checks confirm `hitl/page.tsx` wires visible-tab polling, focus/visibility/online
 *    recovery, reconciliation, `dispatchHitlQueueUpdated`, and the manual Refresh button, while
 *    `Sidebar.tsx` delegates polling to `/hitl` when active on that route.
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
const ts = require(path.join(guiDir, "node_modules", "typescript"));

function loadTsModule(relPath, stubLoader) {
  const absPath = path.join(repoRoot, relPath);
  const source = fs.readFileSync(absPath, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;

  const origLoad = Module._load;
  if (stubLoader) {
    Module._load = stubLoader(origLoad);
  }
  try {
    const mod = new Module(absPath);
    mod._compile(compiled, absPath);
    return mod.exports;
  } finally {
    Module._load = origLoad;
  }
}

const queueSync = loadTsModule("gui/src/lib/hitlQueueSync.ts", (origLoad) => (request, parent, isMain) => {
  if (request === "@/lib/api") {
    return { __esModule: true };
  }
  return origLoad(request, parent, isMain);
});

const {
  HITL_QUEUE_POLL_INTERVAL_MS,
  HITL_FOCUS_SYNC_THROTTLE_MS,
  isSameHitlTransaction,
  areHitlTransactionListsEqual,
  areHitlRevisionListsEqual,
  reconcileSelectedTransaction,
} = queueSync;

function makeTx(id, overrides = {}) {
  return {
    id,
    agent_name: "Head Agent (medium)",
    action_type: "modify",
    target_file: `Vault/Note-${id}.md`,
    original_content: `Original ${id}`,
    proposed_content: `Proposed ${id}`,
    reasoning: `Update note ${id}`,
    status: "pending",
    created_at: `2026-12-14T19:00:0${id % 10}Z`,
    conversation_id: "conv-1",
    thread_id: "conv-1",
    agent_id: "nexus",
    agent_role: "Head Agent (medium)",
    run_id: `run0000${id}`,
    destination_file: null,
    rejection_reason: null,
    resolved_at: null,
    ...overrides,
  };
}

function makeRev(id, txId, overrides = {}) {
  return {
    id,
    tx_id: txId,
    target_file: `Vault/Note-${txId}.md`,
    destination_file: null,
    rolled_back: 0,
    created_at: "2026-12-14T19:05:00Z",
    rolled_back_at: null,
    agent_name: "Head Agent (medium)",
    action_type: "modify",
    reasoning: `Applied ${txId}`,
    conversation_id: "conv-1",
    thread_id: "conv-1",
    agent_id: "nexus",
    agent_role: "Head Agent (medium)",
    run_id: `run0000${txId}`,
    ...overrides,
  };
}

// 1. Constants sanity
assert.strictEqual(HITL_QUEUE_POLL_INTERVAL_MS, 5000);
assert.strictEqual(HITL_FOCUS_SYNC_THROTTLE_MS, 800);

// 2. isSameHitlTransaction / list equality
const tx1a = makeTx(1);
const tx1b = makeTx(1, { destination_file: undefined, rejection_reason: undefined });
assert.strictEqual(isSameHitlTransaction(tx1a, tx1b), true);

const tx1Changed = makeTx(1, { proposed_content: "Rebased content 1" });
assert.strictEqual(isSameHitlTransaction(tx1a, tx1Changed), false);

const tx1CoStaged = makeTx(1, { contributor_conversation_ids: ["conv-1", "conv-2"] });
assert.strictEqual(isSameHitlTransaction(tx1a, tx1CoStaged), false);

assert.strictEqual(
  areHitlTransactionListsEqual([tx1a, makeTx(2)], [tx1b, makeTx(2)]),
  true,
);
assert.strictEqual(
  areHitlTransactionListsEqual([tx1a, makeTx(2)], [tx1a, makeTx(2), makeTx(3)]),
  false,
);
assert.strictEqual(
  areHitlTransactionListsEqual([tx1a, makeTx(2)], [tx1Changed, makeTx(2)]),
  false,
);

const rev1a = makeRev(10, 1);
const rev1b = makeRev(10, 1, { destination_file: undefined });
assert.strictEqual(areHitlRevisionListsEqual([rev1a], [rev1b]), true);
assert.strictEqual(
  areHitlRevisionListsEqual([rev1a], [makeRev(10, 1, { rolled_back: 1 })]),
  false,
);

// 3. reconcileSelectedTransaction scenarios
// 3a. Preserves exact object reference when new tickets arrive and active ticket is unchanged
const activeTx = makeTx(10);
const freshSame10 = makeTx(10);
const freshNew11 = makeTx(11);
const recPreserve = reconcileSelectedTransaction(activeTx, [freshSame10, freshNew11]);
assert.strictEqual(recPreserve.nextSelected, activeTx, "must preserve exact object reference");
assert.strictEqual(recPreserve.selectionChanged, false);
assert.strictEqual(recPreserve.contentChanged, false);

// 3b. Empty -> non-empty auto-selects first incoming ticket
const recEmptyToFilled = reconcileSelectedTransaction(null, [freshSame10, freshNew11]);
assert.strictEqual(recEmptyToFilled.nextSelected, freshSame10);
assert.strictEqual(recEmptyToFilled.selectionChanged, true);
assert.strictEqual(recEmptyToFilled.contentChanged, false);

// 3c. Same ticket ID updated in-place (e.g., rebased elsewhere) -> updates reference & flags contentChanged
const rebased10 = makeTx(10, { proposed_content: "Merged text" });
const recContentUpdated = reconcileSelectedTransaction(activeTx, [rebased10, freshNew11]);
assert.strictEqual(recContentUpdated.nextSelected, rebased10);
assert.strictEqual(recContentUpdated.selectionChanged, false);
assert.strictEqual(recContentUpdated.contentChanged, true);

// 3d. Active ticket disappeared -> falls back cleanly to nextPending[0] or null
const recFallback = reconcileSelectedTransaction(activeTx, [freshNew11]);
assert.strictEqual(recFallback.nextSelected, freshNew11);
assert.strictEqual(recFallback.selectionChanged, true);
assert.strictEqual(recFallback.contentChanged, false);

const recCleared = reconcileSelectedTransaction(activeTx, []);
assert.strictEqual(recCleared.nextSelected, null);
assert.strictEqual(recCleared.selectionChanged, true);
assert.strictEqual(recCleared.contentChanged, false);

// 3e. Explicit keepId overrides current selection
const recKeepId = reconcileSelectedTransaction(activeTx, [freshSame10, freshNew11], 11);
assert.strictEqual(recKeepId.nextSelected, freshNew11);
assert.strictEqual(recKeepId.selectionChanged, true);
assert.strictEqual(recKeepId.contentChanged, false);

// 4. Source-text wiring checks for hitl/page.tsx and Sidebar.tsx
const hitlPageSrc = fs.readFileSync(path.join(guiDir, "src", "app", "hitl", "page.tsx"), "utf8");
assert.ok(
  hitlPageSrc.includes("HITL_QUEUE_POLL_INTERVAL_MS") &&
    hitlPageSrc.includes("HITL_FOCUS_SYNC_THROTTLE_MS") &&
    hitlPageSrc.includes("reconcileSelectedTransaction") &&
    hitlPageSrc.includes("dispatchHitlQueueUpdated"),
  "hitl/page.tsx must import and use hitlQueueSync helpers and dispatchHitlQueueUpdated",
);
assert.ok(
  hitlPageSrc.includes('"visibilitychange"') &&
    hitlPageSrc.includes('"focus"') &&
    hitlPageSrc.includes('"online"'),
  "hitl/page.tsx must listen to visibilitychange, focus, and online events for live queue recovery",
);
assert.ok(
  hitlPageSrc.includes('title="Refresh Review Queue"') &&
    hitlPageSrc.includes('aria-label="Refresh Review Queue"'),
  "hitl/page.tsx must render a manual Refresh Review Queue button",
);

const sidebarSrc = fs.readFileSync(path.join(guiDir, "src", "components", "Sidebar.tsx"), "utf8");
assert.ok(
  sidebarSrc.includes('pathname === "/hitl"') &&
    sidebarSrc.includes("HITL_QUEUE_UPDATED_EVENT") &&
    sidebarSrc.includes('"visibilitychange"') &&
    sidebarSrc.includes('"focus"') &&
    sidebarSrc.includes('"online"'),
  "Sidebar.tsx must coordinate polling with /hitl and listen to HITL_QUEUE_UPDATED_EVENT + visibility/focus/online",
);

console.log("All HITL queue auto-sync tests passed!");
