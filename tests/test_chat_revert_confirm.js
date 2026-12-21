/**
 * test_chat_revert_confirm.js — Node.js regression suite for the completed-turn
 * 2-step inline revert confirmation guard in `ChatMessageItem.tsx`.
 *
 * Verifies:
 * 1. `REVERT_CONFIRM_TIMEOUT_MS` is 4000 ms.
 * 2. `resolveRevertButtonClick(false)` arms confirmation without triggering revert.
 * 3. `resolveRevertButtonClick(true)` triggers revert and disarms confirmation.
 * 4. `ChatMessageItem.tsx` routes completed-turn `Revert turn` through `handleRevertClick`
 *    and renders `"Confirm revert?"` when armed.
 * 5. Active-stream `Stop & Revert` buttons in `ChatMessageThread.tsx` and `ChatInputBar.tsx`
 *    remain instant (`onClick={onStopAndRevert}`).
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
const ts = require(path.join(guiDir, "node_modules", "typescript"));

const itemPath = path.join(guiDir, "src", "components", "chat", "ChatMessageItem.tsx");
const itemSource = fs.readFileSync(itemPath, "utf8");
const compiled = ts.transpileModule(itemSource, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    jsx: ts.JsxEmit.React,
  },
}).outputText;

const origLoad = Module._load;
Module._load = function (request) {
  if (request === "react") {
    return {
      __esModule: true,
      default: { Fragment: "Fragment", createElement: () => null },
      memo: (fn) => fn,
      useMemo: (fn) => fn(),
      useState: (v) => [v, () => {}],
      useRef: (v) => ({ current: v }),
      useEffect: () => {},
      useCallback: (fn) => fn,
    };
  }
  if (
    request === "@/components/MarkdownMessage" ||
    request === "@/lib/api" ||
    request === "@/components/AgentTraceVisualizer" ||
    request === "@/components/tts" ||
    request === "./MessageBranchTrigger" ||
    request === "./types"
  ) {
    return {
      __esModule: true,
      default: () => null,
      ThinkingPanel: () => null,
      SpeakButton: () => null,
      resolveImageUrl: (u) => u,
      copyTextToClipboard: async () => true,
      extractTurnCost: () => null,
      formatModelBadgeLabel: () => null,
      formatShortId: (s) => s,
    };
  }
  return origLoad.apply(this, arguments);
};

let exportsObj;
try {
  const mod = new Module("ChatMessageItem.js");
  mod._compile(compiled, "ChatMessageItem.js");
  exportsObj = mod.exports;
} finally {
  Module._load = origLoad;
}

const { REVERT_CONFIRM_TIMEOUT_MS, resolveRevertButtonClick } = exportsObj;

// 1. Auto-disarm timeout constant
assert.strictEqual(typeof REVERT_CONFIRM_TIMEOUT_MS, "number");
assert(Number.isFinite(REVERT_CONFIRM_TIMEOUT_MS) && REVERT_CONFIRM_TIMEOUT_MS > 0);
assert.strictEqual(REVERT_CONFIRM_TIMEOUT_MS, 4000);

// 2. First click arms without reverting
assert.deepStrictEqual(resolveRevertButtonClick(false), {
  nextConfirming: true,
  shouldRevert: false,
});

// 3. Second click confirms and disarms
assert.deepStrictEqual(resolveRevertButtonClick(true), {
  nextConfirming: false,
  shouldRevert: true,
});

// 4. Structural check: completed-turn button in ChatMessageItem.tsx uses handleRevertClick & Confirm revert?
assert(
  itemSource.includes("onClick={handleRevertClick}"),
  "ChatMessageItem.tsx must wire Revert turn button to handleRevertClick"
);
assert(
  !itemSource.includes("onClick={onRevertTurn}"),
  "ChatMessageItem.tsx must NOT wire completed-turn Revert button directly to onRevertTurn"
);
assert(
  itemSource.includes("Confirm revert?"),
  "ChatMessageItem.tsx must render 'Confirm revert?' when armed"
);

// 5. Structural check: active-stream Stop & Revert stays instant
const threadSource = fs.readFileSync(
  path.join(guiDir, "src", "components", "chat", "ChatMessageThread.tsx"),
  "utf8"
);
const inputBarSource = fs.readFileSync(
  path.join(guiDir, "src", "components", "chat", "ChatInputBar.tsx"),
  "utf8"
);
assert(
  threadSource.includes("onClick={onStopAndRevert}"),
  "ChatMessageThread.tsx active-stream Stop & Revert must remain instant"
);
assert(
  inputBarSource.includes("onClick={onStopAndRevert}"),
  "ChatInputBar.tsx active-stream Stop & Revert must remain instant"
);

console.log("test_chat_revert_confirm.js passed!");
