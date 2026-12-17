/**
 * test_hitl_id_labels.js — Node.js regression suite for unified HITL, Chat, and Audit ID/role labels.
 *
 * Verifies:
 * 1. `formatShortId` in `gui/src/components/chat/types.ts` formats short IDs, UUIDs, and composite
 *    `<uuid>:<suffix>` thread IDs (`<8-char>…:<suffix>`).
 * 2. `resolveHitlProvenance` in `gui/src/lib/hitlLabels.ts` deduplicates `thread_id === conversation_id`,
 *    deduplicates subagent `<conv>:<agent_id>`, retains mismatched suffixes or genuinely distinct thread IDs,
 *    falls back to `thread_id` when `conversation_id` is absent, and ignores `"unspecified"` / blank values.
 * 3. `formatHitlAgentRole` normalizes legacy `"Commander"`, `"Commander (...)"`, and `"nexus_agent"` labels
 *    to `"Head Agent"` while leaving modern `"Head Agent (...)"` and `"Subagent #..."` labels intact.
 * 4. Source-text checks confirm `hitl/page.tsx` uses shared `formatShortId` (no local duplicate),
 *    canonical `Conv ID:` / `Agent ID:` / `Thread ID:` labels (no lowercase `conv:`, `thread:`, `agent:` pills),
 *    `audit/page.tsx` uses `Conv ID: ${formatShortId(convId)}` on sidebar cards, and `ChatSidebar.tsx`
 *    uses `"Conversation options & IDs"`.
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

const chatTypes = loadTsModule("gui/src/components/chat/types.ts", (origLoad) => (request, parent, isMain) => {
  if (request === "@/lib/api") {
    return { __esModule: true };
  }
  if (request === "@/lib/clipboard") {
    return { __esModule: true, copyTextToClipboard: async () => true };
  }
  return origLoad(request, parent, isMain);
});

const hitlLabels = loadTsModule("gui/src/lib/hitlLabels.ts");

const { formatShortId } = chatTypes;
const { resolveHitlProvenance, formatHitlAgentRole, isExternalHitlAgent } = hitlLabels;

// 1. formatShortId tests
assert.strictEqual(formatShortId("14775d25-8ec1-4b9c-929d-b389fda8b569"), "14775d25…");
assert.strictEqual(formatShortId("abc12345"), "abc12345");
assert.strictEqual(formatShortId(42), "42");
assert.strictEqual(
  formatShortId("6419ce02-64e7-4da3-a61e-0d78bec044a9:subagent-1"),
  "6419ce02…:subagent-1",
);
assert.strictEqual(formatShortId("short:subagent-2"), "short:subagent-2");

// 2. resolveHitlProvenance tests
// Head Agent turn: thread_id === conversation_id -> suppress redundant threadId
assert.deepStrictEqual(
  resolveHitlProvenance({
    conversation_id: "14775d25-8ec1-4b9c-929d-b389fda8b569",
    thread_id: "14775d25-8ec1-4b9c-929d-b389fda8b569",
    agent_id: "nexus",
  }),
  { convId: "14775d25-8ec1-4b9c-929d-b389fda8b569", threadId: null },
);

// Subagent turn: thread_id === `${conversation_id}:${agent_id}` -> suppress redundant threadId
assert.deepStrictEqual(
  resolveHitlProvenance({
    conversation_id: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd",
    thread_id: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd:subagent-1",
    agent_id: "subagent-1",
  }),
  { convId: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd", threadId: null },
);

// Mismatched subagent suffix or distinct thread_id -> preserve distinct threadId
assert.deepStrictEqual(
  resolveHitlProvenance({
    conversation_id: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd",
    thread_id: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd:subagent-2",
    agent_id: "subagent-1",
  }),
  {
    convId: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd",
    threadId: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd:subagent-2",
  },
);
assert.deepStrictEqual(
  resolveHitlProvenance({
    conversation_id: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd",
    thread_id: "custom-checkpointer-thread",
    agent_id: "nexus",
  }),
  {
    convId: "06b5d671-0d3c-40c3-8738-ef3b4700d9cd",
    threadId: "custom-checkpointer-thread",
  },
);

// Thread-only legacy/CLI ticket -> fall back to threadId
assert.deepStrictEqual(
  resolveHitlProvenance({
    conversation_id: null,
    thread_id: "nexus_primary",
    agent_id: "nexus",
  }),
  { convId: null, threadId: "nexus_primary" },
);

// "unspecified" / empty / null -> null
assert.deepStrictEqual(
  resolveHitlProvenance({
    conversation_id: "   ",
    thread_id: "unspecified",
    agent_id: "nexus",
  }),
  { convId: null, threadId: null },
);

// 3. formatHitlAgentRole & isExternalHitlAgent tests
assert.strictEqual(formatHitlAgentRole("Commander"), "Head Agent");
assert.strictEqual(formatHitlAgentRole("Commander (strong)"), "Head Agent (strong)");
assert.strictEqual(formatHitlAgentRole(null, "nexus_agent"), "Head Agent");
assert.strictEqual(formatHitlAgentRole("nexus"), "Head Agent");
assert.strictEqual(formatHitlAgentRole("Head Agent (medium)"), "Head Agent (medium)");
assert.strictEqual(formatHitlAgentRole("Subagent #1 (low · drafter)"), "Subagent #1 (low · drafter)");

// Universal External Agent normalization across harnesses & legacy MCP Client rows
assert.strictEqual(isExternalHitlAgent("External Agent", null, "external:antigravity"), true);
assert.strictEqual(isExternalHitlAgent("MCP Client", "MCP Client", "mcp_client"), true);
assert.strictEqual(isExternalHitlAgent(null, null, "external:claude_code"), true);
assert.strictEqual(isExternalHitlAgent(null, null, "external:cursor"), true);
assert.strictEqual(isExternalHitlAgent("Head Agent (medium)", "nexus_agent", "nexus"), false);
assert.strictEqual(isExternalHitlAgent("Subagent #1 (low · drafter)", null, "subagent-1"), false);
assert.strictEqual(formatHitlAgentRole("External Agent", null, "external:antigravity"), "External Agent");
assert.strictEqual(formatHitlAgentRole("MCP Client", "MCP Client", "mcp_client"), "External Agent");
assert.strictEqual(formatHitlAgentRole(null, null, "external:claude_code"), "External Agent");
assert.strictEqual(formatHitlAgentRole(null, null, "external:cursor"), "External Agent");

// 4. Source-text consistency assertions across HITL, Audit, and Chat GUIs
const hitlPageSrc = fs.readFileSync(path.join(guiDir, "src", "app", "hitl", "page.tsx"), "utf8");
assert.ok(
  hitlPageSrc.includes('import { copyTextToClipboard, formatShortId } from "@/components/chat";'),
  "hitl/page.tsx must import shared copyTextToClipboard and formatShortId from @/components/chat",
);
assert.ok(
  !/function\s+formatShortId\s*\(/.test(hitlPageSrc),
  "hitl/page.tsx must not define a duplicate local formatShortId",
);
assert.ok(
  hitlPageSrc.includes("Conv ID:") && hitlPageSrc.includes("Run ID:"),
  "hitl/page.tsx must use canonical Conv ID: and Run ID: labels",
);
assert.ok(
  !/Agent ID:\s*\{/.test(hitlPageSrc),
  "hitl/page.tsx must not render an Agent ID: pill in visible badge bars (only in hover tooltips)",
);
assert.ok(
  hitlPageSrc.includes("title={tx.agent_id ? `Agent ID: ${tx.agent_id}` : undefined}") &&
    hitlPageSrc.includes("title={selectedTx.agent_id ? `Agent ID: ${selectedTx.agent_id}` : undefined}"),
  "hitl/page.tsx must expose Agent ID on role hover tooltips",
);
assert.ok(
  !/>\s*(?:conv|thread|agent):\s*\{/.test(hitlPageSrc) &&
    !/`(?:conv|thread|agent):\s*\$\{/.test(hitlPageSrc),
  "hitl/page.tsx must not render lowercase conv:/thread:/agent: pills",
);
assert.ok(
  hitlPageSrc.includes("isExternalHitlAgent") &&
    hitlPageSrc.includes("!isSelectedExternalAgent") &&
    hitlPageSrc.includes("<span>External Agent</span>"),
  "hitl/page.tsx must render the External Agent badge and suppress /chat?conv= deep link for external agents",
);

const traceVisSrc = fs.readFileSync(
  path.join(guiDir, "src", "components", "AgentTraceVisualizer.tsx"),
  "utf8",
);
assert.ok(
  traceVisSrc.includes('import { copyTextToClipboard } from "@/lib/clipboard";'),
  "AgentTraceVisualizer.tsx must import copyTextToClipboard from @/lib/clipboard to avoid circular imports",
);
assert.ok(
  traceVisSrc.includes("llm:${shortLlmCallId}") && traceVisSrc.includes("evt:${evt.id}"),
  "AgentTraceVisualizer.tsx must render compact llm: and evt: copy chips",
);

const auditPageSrc = fs.readFileSync(path.join(guiDir, "src", "app", "audit", "page.tsx"), "utf8");
assert.ok(
  auditPageSrc.includes("Conv ID: ${formatShortId(convId)}"),
  "audit/page.tsx sidebar cards must use Conv ID: ${formatShortId(convId)}",
);

const chatSidebarSrc = fs.readFileSync(
  path.join(guiDir, "src", "components", "chat", "ChatSidebar.tsx"),
  "utf8",
);
assert.ok(
  chatSidebarSrc.includes('title="Conversation options & IDs"') &&
    chatSidebarSrc.includes('aria-label="Conversation options & IDs"'),
  "ChatSidebar.tsx must label its row kebab menu 'Conversation options & IDs'",
);

console.log("All HITL/Chat/Audit ID & role label tests passed!");
