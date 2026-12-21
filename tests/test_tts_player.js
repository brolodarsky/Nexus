/**
 * test_tts_player.js — Node.js unit and structural regression tests for the Nexus GUI TTS player.
 *
 * Verifies:
 * 1. `formatAudioTime`, `getNextPlaybackSpeed`, and `resolveSpeakButtonAction` pure helpers.
 * 2. `SILENT_WAV_DATA_URI` decodes to a valid RIFF/WAVE header (for iOS Safari autoplay unlock).
 * 3. Root layout mounts `TtsPlayerProvider` + `TtsMiniPlayer`.
 * 4. `TtsMiniPlayer` clears the fixed `h-16` mobile bottom bar (`bottom-16`).
 * 5. `SpeakButton` is wired into Vault notes, Home pinned reader/cards, and assistant Chat messages.
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");
const Module = require("module");

const repoRoot = path.resolve(__dirname, "..");
const guiDir = path.join(repoRoot, "gui");
const ts = require(path.join(guiDir, "node_modules", "typescript"));

const helpersPath = path.join(guiDir, "src", "lib", "ttsPlayerHelpers.ts");
const helpersSource = fs.readFileSync(helpersPath, "utf8");
const compiled = ts.transpileModule(helpersSource, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
  },
}).outputText;

const mod = new Module("ttsPlayerHelpers.js");
mod._compile(compiled, "ttsPlayerHelpers.js");
const {
  TTS_SPEED_OPTIONS,
  SILENT_WAV_DATA_URI,
  formatAudioTime,
  getNextPlaybackSpeed,
  resolveSpeakButtonAction,
} = mod.exports;

// 1. formatAudioTime
assert.strictEqual(formatAudioTime(0), "0:00");
assert.strictEqual(formatAudioTime(-5), "0:00");
assert.strictEqual(formatAudioTime(NaN), "0:00");
assert.strictEqual(formatAudioTime(65.9), "1:05");
assert.strictEqual(formatAudioTime(127), "2:07");
assert.strictEqual(formatAudioTime(3725), "1:02:05");

// 2. getNextPlaybackSpeed
assert.deepStrictEqual(TTS_SPEED_OPTIONS, [0.75, 1, 1.25, 1.5, 1.75, 2]);
assert.strictEqual(getNextPlaybackSpeed(0.75), 1);
assert.strictEqual(getNextPlaybackSpeed(1), 1.25);
assert.strictEqual(getNextPlaybackSpeed(2), 0.75);
assert.strictEqual(getNextPlaybackSpeed(99), 1);

// 3. resolveSpeakButtonAction
assert.strictEqual(resolveSpeakButtonAction(null, "note:a", "idle"), "play_new");
assert.strictEqual(resolveSpeakButtonAction("note:a", "note:b", "playing"), "play_new");
assert.strictEqual(resolveSpeakButtonAction("note:a", "note:a", "playing"), "pause");
assert.strictEqual(resolveSpeakButtonAction("note:a", "note:a", "paused"), "resume");
assert.strictEqual(resolveSpeakButtonAction("note:a", "note:a", "loading"), "noop");
assert.strictEqual(resolveSpeakButtonAction("note:a", "note:a", "error"), "play_new");

// 4. SILENT_WAV_DATA_URI integrity
assert(SILENT_WAV_DATA_URI.startsWith("data:audio/wav;base64,"), "Expected WAV data URI prefix");
const wavBuf = Buffer.from(SILENT_WAV_DATA_URI.split(",")[1], "base64");
assert.strictEqual(wavBuf.subarray(0, 4).toString("ascii"), "RIFF");
assert.strictEqual(wavBuf.subarray(8, 12).toString("ascii"), "WAVE");
assert.strictEqual(wavBuf.subarray(12, 16).toString("ascii"), "fmt ");
assert.strictEqual(wavBuf.subarray(36, 40).toString("ascii"), "data");
assert.strictEqual(wavBuf.length, 46);

// 5. Structural wiring checks across GUI layout and reader/chat surfaces
const layoutSrc = fs.readFileSync(path.join(guiDir, "src", "app", "layout.tsx"), "utf8");
assert(layoutSrc.includes("<TtsPlayerProvider>") && layoutSrc.includes("<TtsMiniPlayer />"), "layout.tsx must mount TTS provider and mini-player");

const miniPlayerSrc = fs.readFileSync(path.join(guiDir, "src", "components", "tts", "TtsMiniPlayer.tsx"), "utf8");
assert(miniPlayerSrc.includes("bottom-16"), "TtsMiniPlayer must sit above the fixed h-16 mobile bottom bar");

const surfaceChecks = [
  ["src", "app", "vault", "page.tsx"],
  ["src", "components", "home", "PinnedNotesReader.tsx"],
  ["src", "components", "home", "PinnedNoteCard.tsx"],
  ["src", "components", "chat", "ChatMessageItem.tsx"],
];
for (const parts of surfaceChecks) {
  const src = fs.readFileSync(path.join(guiDir, ...parts), "utf8");
  assert(src.includes("<SpeakButton"), `${parts.join("/")} must render <SpeakButton />`);
}

console.log("test_tts_player.js passed.");
