/**
 * test_chat_model_memory.js — Node.js regression suite for per-conversation model resolution
 * and history extraction helpers in `gui/src/components/chat/types.ts`.
 *
 * Verifies:
 * 1. Exact concrete model resolution across Gemini (Neon, Hydrogen, Flash) and Anthropic (Opus, Sonnet, Haiku 5.5).
 * 2. Cross-provider tier isolation: `claude-haiku-5-5` (`tier: "low"`) and `gemini-4-hydrogen` (`tier: "low"`)
 *    never collide with Gemini Flash (`id: "low"`), and unlisted models (`gpt-5.6-sol`) return `null`.
 * 3. Retired Anthropic 4.5 IDs and legacy Gemini 4 Argon migrate cleanly to current catalog entries, while badge
 *    formatting and cost fallback preserve legacy Gemini 4 Argon attribution.
 * 4. `extractLastUsedModelFromHistory` returns the newest attributed turn while skipping trailing
 *    synthetic `branch_merge` / `branch_context` entries and falling back to trace events.
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
const ts = require(path.join(guiDir, "node_modules", "typescript"));

const typesSource = fs.readFileSync(
  path.join(guiDir, "src", "components", "chat", "types.ts"),
  "utf8"
);
const compiled = ts.transpileModule(typesSource, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
  },
}).outputText;

const mod = new Module("types.js");
const origLoad = Module._load;
Module._load = (request, parent, isMain) => {
  if (request === "@/lib/clipboard") {
    return { __esModule: true, copyTextToClipboard: async () => true };
  }
  return origLoad(request, parent, isMain);
};
try {
  mod._compile(compiled, "types.js");
} finally {
  Module._load = origLoad;
}
const {
  FALLBACK_MODELS,
  resolveConversationModelSelection,
  extractLastUsedModelFromHistory,
  formatModelBadgeLabel,
  extractTurnCost,
} = mod.exports;

// 1. Standard Gemini & Anthropic exact resolutions (including cross-provider "low" tier isolation)
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-4-carbon", tier: "ultra" }),
  "ultra"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-4-neon", tier: "strong" }),
  "strong"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-4-argon", tier: "strong" }),
  "strong"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-helium", tier: "medium" }),
  "medium"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-4-helium", tier: "medium" }),
  "medium"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-4-hydrogen", tier: "medium" }),
  "medium"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-4-hydrogen", tier: "low" }),
  "medium"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-3.5-flash-lite", tier: "low" }),
  "low"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gemini-3.8-flash", tier: "low" }),
  "low"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "claude-fable-5-2", tier: "ultra" }),
  "claude-fable-5-2"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "claude-opus-5-5", tier: "strong" }),
  "claude-opus-5-5"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "claude-sonnet-5-5", tier: "medium" }),
  "claude-sonnet-5-5"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "claude-haiku-5-5", tier: "low" }),
  "claude-haiku-5-5"
);

// 2. Retired Anthropic 4.5 IDs and legacy Hydrogen IDs migrate cleanly to current catalog entries
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "claude-sonnet-4-5", tier: "medium" }),
  "claude-sonnet-5-5"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "claude-opus-4.5", tier: "strong" }),
  "claude-opus-5-5"
);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: null, tier: "gemini-4-hydrogen" }),
  "medium"
);

// 3. Unlisted/other-provider concrete model names must return null rather than falling back to tier
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: "gpt-5.6-sol", tier: "strong" }),
  null
);

// 4. Tier-only legacy fallback works when concrete model_name is absent
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: null, tier: "strong" }),
  "strong"
);
assert.strictEqual(resolveConversationModelSelection(FALLBACK_MODELS, null), null);
assert.strictEqual(
  resolveConversationModelSelection(FALLBACK_MODELS, { name: null, tier: null }),
  null
);

// 5. History extraction skips trailing synthetic branch_merge entries and prefers newest attributed turn
assert.deepStrictEqual(
  extractLastUsedModelFromHistory([
    {
      id: 1,
      role: "user",
      content: "Hello",
      timestamp: "2026-11-25T10:00:00Z",
      model_tier: "strong",
      model_name: "gemini-4-argon",
    },
    {
      id: 2,
      role: "assistant",
      content: "Switched to Haiku",
      timestamp: "2026-11-25T10:01:00Z",
      model_tier: "low",
      model_name: "claude-haiku-5-5",
    },
    {
      id: 3,
      role: "assistant",
      content: "### 🌿 Distilled Merge from Branch",
      agent: "branch_merge",
      timestamp: "2026-11-25T10:02:00Z",
      model_tier: null,
      model_name: null,
    },
  ]),
  { name: "claude-haiku-5-5", tier: "low" }
);

// 6. Trace fallback for legacy rows lacking explicit model_name/model_tier columns
assert.deepStrictEqual(
  extractLastUsedModelFromHistory([
    {
      id: 10,
      role: "assistant",
      content: "Legacy answer",
      timestamp: "2026-11-24T12:00:00Z",
      trace: [
        {
          type: "agent_start",
          agent_id: "nexus",
          data: { model_tier: "strong", model_name: "claude-opus-5-5" },
        },
      ],
    },
  ]),
  { name: "claude-opus-5-5", tier: "strong" }
);

assert.deepStrictEqual(extractLastUsedModelFromHistory([]), null);

// 7. Badge formatting and cost fallback for Gemini 4 Carbon, Gemini 4 Neon, Gemini Helium, Claude Fable 5.2, and legacy Hydrogen / Argon / 3.8 Flash
assert.strictEqual(formatModelBadgeLabel("gemini-4-carbon", "ultra"), "GEMINI 4 CARBON");
assert.strictEqual(formatModelBadgeLabel("gemini-4-neon", "strong"), "GEMINI 4 NEON");
assert.strictEqual(formatModelBadgeLabel("gemini-helium", "medium"), "GEMINI HELIUM");
assert.strictEqual(formatModelBadgeLabel("gemini-4-hydrogen", "medium"), "GEMINI 4 HYDROGEN");
assert.strictEqual(formatModelBadgeLabel("gemini-4-argon", "strong"), "GEMINI 4 ARGON");
assert.strictEqual(formatModelBadgeLabel("gemini-3.8-flash", "low"), "GEMINI 3.8 FLASH");
assert.strictEqual(formatModelBadgeLabel("claude-fable-5-2", "ultra"), "CLAUDE FABLE 5.2");

const neonTrace = [
  {
    type: "info",
    data: { input_tokens: 1_000_000, cached_tokens: 800_000, output_tokens: 100_000 },
  },
];
// Carbon: 200k uncached * $4/1M ($0.80) + 800k cached * $0.20/1M ($0.16) + 100k out * $20/1M ($2.00) = $2.96
assert.strictEqual(extractTurnCost(neonTrace, null, "gemini-4-carbon", "ultra"), 2.96);
// Fable 5.2: 200k uncached * $8/1M ($1.60) + 800k cached * $0.20/1M ($0.16) + 100k out * $40/1M ($4.00) = $5.76
assert.strictEqual(extractTurnCost(neonTrace, null, "claude-fable-5-2", "ultra"), 5.76);
// Neon: 200k uncached * $3/1M ($0.60) + 800k cached * $0.15/1M ($0.12) + 100k out * $15/1M ($1.50) = $2.22
assert.strictEqual(extractTurnCost(neonTrace, null, "gemini-4-neon", "strong"), 2.22);
// Helium: 200k uncached * $1.50/1M ($0.30) + 800k cached * $0.075/1M ($0.06) + 100k out * $7.50/1M ($0.75) = $1.11
assert.strictEqual(extractTurnCost(neonTrace, null, "gemini-helium", "medium"), 1.11);
// Legacy Argon: 200k uncached * $2/$4 + 800k cached * $0.10/$0.20 + 100k out * $10/$20 = $1.48 (pre-Dec 1) or $2.96 (Dec 1+)
const argonCost = extractTurnCost(neonTrace, null, "gemini-4-argon", "strong");
assert.ok(argonCost === 1.48 || argonCost === 2.96, `Unexpected legacy Argon cost: ${argonCost}`);

console.log("All chat model memory tests passed!");
