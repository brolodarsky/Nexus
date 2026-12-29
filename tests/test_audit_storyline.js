/**
 * test_audit_storyline.js — Node.js regression suite for `gui/src/lib/auditStoryline.ts`
 * and `distinctRelayLegCount` in `gui/src/lib/browserAudit.ts`.
 *
 * Transpiles the zero-React TypeScript modules via `gui/node_modules/typescript` and verifies:
 *   1. 4:1 wire events coalesce into single merged StoryActionItems (tokens, cost, thinking, duration).
 *   2. Sequential `run_browser_task` relay legs nest under the timed-out parent invocation, deduplicate
 *      the shared goal, and flag post-timeout detached leg activity (`isDetachedAfterTimeout === true`).
 *   3. Truthful outcome statuses: recovered root timeout -> `recovered`, handoff -> `handoff`,
 *      blocked -> `blocked`.
 *   4. Phase auto-clustering splits discovery, browser domains, and HITL staging (`hitlTransactionId`).
 *   5. `extractBrowserAuditTimeline` computes `distinctRelayLegCount` accurately even when direct
 *      Head Agent reads interleave between relay legs.
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");

const repoRoot = path.resolve(__dirname, "..");
const guiLibDir = path.join(repoRoot, "gui", "src", "lib");
const ts = require(path.join(repoRoot, "gui", "node_modules", "typescript"));

const cache = new Map();
function loadTsModule(absPath) {
  if (cache.has(absPath)) return cache.get(absPath).exports;
  const source = fs.readFileSync(absPath, "utf8");
  const transpiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;

  const mod = new Module(absPath);
  mod.filename = absPath;
  const origRequire = mod.require.bind(mod);
  mod.require = (specifier) => {
    if (specifier.startsWith("./")) {
      const candidate = path.resolve(path.dirname(absPath), specifier + ".ts");
      if (fs.existsSync(candidate)) {
        return loadTsModule(candidate);
      }
    }
    return origRequire(specifier);
  };
  cache.set(absPath, mod);
  mod._compile(transpiled, absPath);
  return mod.exports;
}

const { buildAuditStoryline, collectNavigableStoryActions } = loadTsModule(path.join(guiLibDir, "auditStoryline.ts"));
const { extractBrowserAuditTimeline } = loadTsModule(path.join(guiLibDir, "browserAudit.ts"));

// Synthetic run mirroring convo `f314aa9a` (`#541c497d`)
const events = [
  {
    id: "e1",
    type: "agent_start",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:23:46.000Z",
    message: "Starting",
    data: { query: "Convert Ari's Spotify playlist", model_tier: "low", model_name: "gemini-3.5-flash-lite" },
  },
  // Phase 1: Discovery (4 wire events -> 1 action)
  {
    id: "e2",
    type: "llm_call",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:23:47.000Z",
    message: "Calling LLM",
    data: { llm_call_id: "llm_01" },
  },
  {
    id: "e3",
    type: "info",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:23:48.000Z",
    message: "Tokens: 10,000 in (8,000 cached, 80%) | 40 out · ~$0.0012",
    data: { input_tokens: 10000, cached_tokens: 8000, output_tokens: 40, cost_usd: 0.0012 },
  },
  {
    id: "e4",
    type: "llm_thinking",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:23:48.100Z",
    message: "Check Vault for Ari first.",
    data: { thinking: "Check Vault for Ari first." },
  },
  {
    id: "e5",
    type: "tool_call",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:23:48.200Z",
    message: "Calling tool: search_vault(keyword='Ari')",
    data: { tool: "search_vault", call_id: "call_sv1", args: { keyword: "Ari" } },
  },
  {
    id: "e6",
    type: "tool_result",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:23:49.200Z",
    message: "Found 2 notes",
    data: { tool: "search_vault", call_id: "call_sv1", result: "Found 2 notes matching Ari" },
  },
  // Phase 2: Google Messages browser tab
  {
    id: "e7",
    type: "tool_call",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:24:18.000Z",
    message: "read_browser_tabs",
    data: { tool: "read_browser_tabs", call_id: "call_gm1", args: { tab_ids: [10] } },
  },
  {
    id: "e8",
    type: "tool_result",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:24:20.000Z",
    message: "read_browser_tabs ok",
    data: {
      tool: "read_browser_tabs",
      call_id: "call_gm1",
      result: "Messages content",
      browser_audit: {
        action_kind: "read",
        action_status: "ok",
        ok: true,
        tab_id: 10,
        url: "https://messages.google.com/web/conversations",
        title: "Google Messages",
        cache_delta: "initial",
      },
    },
  },
  // Phase 3: Spotify relay task that times out at 23:27:16 while detached Leg 3 keeps running until 23:27:34
  {
    id: "e9",
    type: "tool_call",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:25:16.000Z",
    message: "run_browser_task",
    data: {
      tool: "run_browser_task",
      call_id: "call_rbt2",
      args: { goal: "Extract remaining Spotify tracks 25-44", tab_ids: [20] },
    },
  },
  // Subagent Leg 1
  {
    id: "s1a",
    type: "agent_start",
    agent: "Subagent #1 (low:browser-leg1)",
    agent_id: "subagent-1",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:25:18.000Z",
    message: "Starting Leg 1",
    data: { task_id: "taskA", leg: 1, max_relays: 3, task_prompt: "Extract remaining Spotify tracks 25-44" },
  },
  {
    id: "s1b",
    type: "tool_call",
    agent: "Subagent #1 (low:browser-leg1)",
    agent_id: "subagent-1",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:25:19.000Z",
    message: "browser_step",
    data: { tool: "browser_step", call_id: "bs1", args: { tab_id: 20, scroll_direction: "down", scroll_passes: 5 } },
  },
  {
    id: "s1c",
    type: "tool_result",
    agent: "Subagent #1 (low:browser-leg1)",
    agent_id: "subagent-1",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:25:21.000Z",
    message: "ok",
    data: {
      tool: "browser_step",
      call_id: "bs1",
      result: "ok",
      browser_audit: {
        action_kind: "scroll",
        action_status: "ok",
        ok: true,
        tab_id: 20,
        task_id: "taskA",
        leg: 1,
        max_relays: 3,
        url: "https://open.spotify.com/playlist/xyz",
        cache_delta: "changed",
      },
    },
  },
  {
    id: "s1d",
    type: "tool_call",
    agent: "Subagent #1 (low:browser-leg1)",
    agent_id: "subagent-1",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:25:22.000Z",
    message: "complete_or_handoff",
    data: { tool: "complete_or_handoff", call_id: "ch1", args: { status: "handoff", summary: "Scrolled halfway." } },
  },
  {
    id: "s1e",
    type: "agent_end",
    agent: "Subagent #1 (low:browser-leg1)",
    agent_id: "subagent-1",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:25:23.000Z",
    message: "Done — Handed off after 1 step(s)",
  },
  // Subagent Leg 2 (detached past parent timeout 23:27:16)
  {
    id: "s2a",
    type: "agent_start",
    agent: "Subagent #2 (low:browser-leg2)",
    agent_id: "subagent-2",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:25:24.000Z",
    message: "Starting Leg 2",
    data: { task_id: "taskA", leg: 2, max_relays: 3, task_prompt: "Extract remaining Spotify tracks 25-44" },
  },
  {
    id: "e10",
    type: "tool_error",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:27:16.000Z",
    message: "run_browser_task timeout",
    data: { tool: "run_browser_task", call_id: "call_rbt2", error: "Error: Tool 'run_browser_task' timed out after 120s without returning a response." },
  },
  // Interleaved direct Head Agent read on same tab (previously inflated relay group count!)
  {
    id: "e11",
    type: "tool_call",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:27:18.000Z",
    message: "read_browser_tabs",
    data: { tool: "read_browser_tabs", call_id: "call_sp1", args: { tab_ids: [20] } },
  },
  {
    id: "e12",
    type: "tool_result",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:27:22.000Z",
    message: "ok",
    data: {
      tool: "read_browser_tabs",
      call_id: "call_sp1",
      result: "ok",
      browser_audit: {
        action_kind: "read",
        action_status: "ok",
        ok: true,
        tab_id: 20,
        url: "https://open.spotify.com/playlist/xyz",
        cache_delta: "changed",
      },
    },
  },
  // Detached Leg 2 still running after parent timed out at 23:27:16!
  {
    id: "s2b",
    type: "tool_call",
    agent: "Subagent #2 (low:browser-leg2)",
    agent_id: "subagent-2",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:27:30.000Z",
    message: "browser_step",
    data: { tool: "browser_step", call_id: "bs2", args: { tab_id: 20 } },
  },
  {
    id: "s2c",
    type: "tool_result",
    agent: "Subagent #2 (low:browser-leg2)",
    agent_id: "subagent-2",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:27:31.000Z",
    message: "ok",
    data: {
      tool: "browser_step",
      call_id: "bs2",
      result: "ok",
      browser_audit: {
        action_kind: "read",
        action_status: "ok",
        ok: true,
        tab_id: 20,
        task_id: "taskA",
        leg: 2,
        max_relays: 3,
        url: "https://open.spotify.com/playlist/xyz",
        cache_delta: "unchanged",
      },
    },
  },
  {
    id: "s2d",
    type: "tool_call",
    agent: "Subagent #2 (low:browser-leg2)",
    agent_id: "subagent-2",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:27:32.000Z",
    message: "complete_or_handoff",
    data: { tool: "complete_or_handoff", call_id: "ch2", args: { status: "blocked", summary: "Tab closed." } },
  },
  {
    id: "s2e",
    type: "agent_end",
    agent: "Subagent #2 (low:browser-leg2)",
    agent_id: "subagent-2",
    parent_id: "nexus",
    timestamp: "2026-12-27T23:27:34.000Z",
    message: "Done — Finished (blocked) in 1 step(s)",
  },
  // Phase 4: HITL Staging
  {
    id: "e13",
    type: "tool_call",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:27:35.000Z",
    message: "create_file",
    data: { tool: "create_file", call_id: "call_cf1", args: { file_path: "5. Reference/Billz.md" } },
  },
  {
    id: "e14",
    type: "tool_result",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:27:35.500Z",
    message: "staged",
    data: { tool: "create_file", call_id: "call_cf1", result: "File creation staged to HITL queue (Transaction #3240)" },
  },
  {
    id: "e15",
    type: "llm_response",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:27:36.000Z",
    message: "Pulled playlist!",
    data: { response: "Pulled playlist!" },
  },
  {
    id: "e16",
    type: "agent_end",
    agent: "Head Agent",
    agent_id: "nexus",
    timestamp: "2026-12-27T23:27:36.500Z",
    message: "Done — Completed in 230s",
  },
];

// 1. Storyline coalescing & truthful status
const story = buildAuditStoryline(events, { runStatus: "done", latencySeconds: 230 });
assert.strictEqual(story.digest.rootStatus, "recovered", "Recovered Head Agent must not show red error");
assert.ok(story.digest.rootStatusLabel.includes("1 timeout"), `Expected timeout hint, got ${story.digest.rootStatusLabel}`);
assert.strictEqual(story.digest.relayChainsCount, 1, "Both relay legs sharing task_id must form 1 chain");
assert.strictEqual(story.digest.relayLegsCount, 2);
assert.strictEqual(story.digest.detachedWorkersCount, 1, "Leg 2 running past timeout must be flagged detached");
assert.deepStrictEqual(story.digest.hitlTransactionIds, ["3240"]);
assert.strictEqual(story.orphanChains.length, 0, "Relay chain must nest under timed-out run_browser_task");

// 2. Verify merged tokens, cost, thinking, and duration on Phase 1 discovery action
const firstAction = story.phases[0].actions[0];
assert.strictEqual(firstAction.title, 'Search Vault: "Ari"');
assert.strictEqual(firstAction.inputTokens, 10000);
assert.strictEqual(firstAction.outputTokens, 40);
assert.strictEqual(firstAction.costUsd, 0.0012);
assert.strictEqual(firstAction.thinkingText, "Check Vault for Ari first.");
assert.strictEqual(firstAction.durationLabel, "1.0s");

// 3. Verify nested relay chain + detached flag + truthful leg statuses
const allRootActions = story.phases.flatMap((p) => p.actions);
const relayParent = allRootActions.find((a) => a.toolName === "run_browser_task");
assert.ok(relayParent && relayParent.delegationChain, "run_browser_task must hold nested DelegationChain");
assert.strictEqual(relayParent.delegationChain.parentTimedOut, true);
assert.strictEqual(relayParent.delegationChain.hasDetachedActivity, true);
assert.strictEqual(relayParent.delegationChain.legs[0].status, "handoff");
assert.strictEqual(relayParent.delegationChain.legs[1].status, "blocked");
assert.strictEqual(relayParent.delegationChain.legs[1].isDetachedAfterTimeout, true);

// 4. Phase separation: discovery -> messages.google.com -> open.spotify.com -> vault_write -> response
const surfaces = story.phases.map((p) => p.surfaceHost || p.surface);
assert.deepStrictEqual(surfaces, [
  "discovery",
  "messages.google.com",
  "open.spotify.com",
  "vault_write",
  "response",
]);

// 5. `distinctRelayLegCount` must count ONLY unique (task_id, leg) tuples (2, NOT 4 interleaved groups)
const bTimeline = extractBrowserAuditTimeline(events);
assert.strictEqual(bTimeline.distinctRelayLegCount, 2, `Expected 2 distinct relay legs, got ${bTimeline.distinctRelayLegCount}`);
assert.ok(bTimeline.groups.length >= 3, "Chronological interleaved groups remain intact");
// Every chronological group must have a globally unique `id` for React keys even when direct/leg segments repeat
const singleRunGroupIds = new Set(bTimeline.groups.map((g) => g.id));
assert.strictEqual(
  singleRunGroupIds.size,
  bTimeline.groups.length,
  `Expected unique group IDs on interleaved run, got: ${bTimeline.groups.map((g) => g.id).join(", ")}`
);

// Concatenated multi-run timeline (mirrors `/audit` `All Runs`) must keep unique `id`s while preserving contiguous merging
const secondRunEvents = events.flatMap((e) =>
  e.data?.browser_audit?.leg === 1 ? [e, { ...e, id: `${e.id}-dup` }] : [e]
);
const multiRunTimeline = extractBrowserAuditTimeline([...events, ...secondRunEvents]);
const multiRunGroupIds = new Set(multiRunTimeline.groups.map((g) => g.id));
assert.strictEqual(
  multiRunGroupIds.size,
  multiRunTimeline.groups.length,
  `Expected unique group IDs across concatenated runs, got: ${multiRunTimeline.groups.map((g) => g.id).join(", ")}`
);
assert.ok(
  multiRunTimeline.groups.some((g) => g.id.includes("--seg-2")),
  "Repeated non-contiguous segments must receive `--seg-2` React key suffix"
);
assert.ok(
  multiRunTimeline.groups.some((g) => g.steps.length === 2 && g.id === "leg-1-taskA--seg-2"),
  "Contiguous steps within a repeated segment must still merge via `groupKey`"
);

// 6. Multi-run `runIdPrefix` scoping & `collectNavigableStoryActions` across runs + open relay leg
const run1Story = buildAuditStoryline(events, { runStatus: "done", runIdPrefix: "run1:" });
const run2Story = buildAuditStoryline(events, { runStatus: "done", runIdPrefix: "run2:" });
assert.notStrictEqual(run1Story.phases[0].id, run2Story.phases[0].id, "Phase IDs must be prefixed per run");
assert.notStrictEqual(
  run1Story.phases[0].actions[0].key,
  run2Story.phases[0].actions[0].key,
  "Action keys must be unique across multi-run displays"
);

const chain1 = run1Story.phases.flatMap((p) => p.actions).find((a) => a.delegationChain).delegationChain;
const navWithoutOpenLeg = collectNavigableStoryActions([
  { runId: "run1", runIndex: 0, storyline: run1Story },
  { runId: "run2", runIndex: 1, storyline: run2Story },
]);
const navWithOpenLeg = collectNavigableStoryActions(
  [
    { runId: "run1", runIndex: 0, storyline: run1Story },
    { runId: "run2", runIndex: 1, storyline: run2Story },
  ],
  { [chain1.id]: chain1.legs[0].agentId }
);
assert.ok(navWithOpenLeg.length > navWithoutOpenLeg.length, "Open relay leg actions must splice into jumper index");
assert.strictEqual(navWithOpenLeg[0].runId, "run1");
assert.strictEqual(navWithOpenLeg[navWithOpenLeg.length - 1].runId, "run2");

console.log("✅ test_audit_storyline.js passed (6/6 assertions)");
