/**
 * ttsPlayerHelpers.ts — Pure, Node-testable state helpers and constants for the Nexus GUI TTS player.
 * Keeping playback math and state transitions outside React lets `tests/test_tts_player.js`
 * verify them directly without mounting a browser DOM.
 */

import type { TtsVoiceOption } from "@/lib/api/tts";

// Playback states emitted by `TtsPlayerContext`
export type TtsPlaybackStatus = "idle" | "loading" | "playing" | "paused" | "error";

// Discrete playback speed presets cycled by the mini-player speed button
export const TTS_SPEED_OPTIONS = [0.75, 1, 1.25, 1.5, 1.75, 2] as const;

// `localStorage` keys persisting the user's preferred voice preset and playback speed
export const TTS_VOICE_STORAGE_KEY = "nexus_tts_voice";
export const TTS_SPEED_STORAGE_KEY = "nexus_tts_speed";

// Mirrors backend `TTS_VOICE_CATALOG` so the voice selector renders gracefully before `/api/tts/config` responds
export const TTS_FALLBACK_VOICES: readonly TtsVoiceOption[] = [
  { id: "coral", label: "Coral", description: "Warm & clear" },
  { id: "sage", label: "Sage", description: "Calm & steady" },
  { id: "alloy", label: "Alloy", description: "Neutral & balanced" },
  { id: "ash", label: "Ash", description: "Crisp & grounded" },
  { id: "echo", label: "Echo", description: "Smooth & resonant" },
  { id: "shimmer", label: "Shimmer", description: "Bright & expressive" },
  { id: "verse", label: "Verse", description: "Conversational" },
  { id: "ballad", label: "Ballad", description: "Storytelling" },
];

// Valid 46-byte silent 8kHz mono 16-bit PCM WAV data URI used synchronously on user click to unlock
// HTMLAudioElement autoplay permissions on iOS Safari PWA before async `/api/tts/prepare` completes.
export const SILENT_WAV_DATA_URI =
  "data:audio/wav;base64,UklGRiYAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQIAAAAAAA==";

/**
 * Formats seconds into compact clock notation (`0:00`, `2:07`, `1:02:05`).
 * Non-finite or negative durations safely render as `0:00`.
 */
export function formatAudioTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return "0:00";
  }
  const totalSeconds = Math.floor(seconds);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const secs = totalSeconds % 60;
  const paddedSecs = String(secs).padStart(2, "0");
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${paddedSecs}`;
  }
  return `${minutes}:${paddedSecs}`;
}

/**
 * Cycles to the next speed preset in `TTS_SPEED_OPTIONS`, wrapping from `2` back to `0.75`.
 */
export function getNextPlaybackSpeed(current: number): number {
  const idx = TTS_SPEED_OPTIONS.findIndex((preset) => preset === current);
  if (idx === -1) {
    return 1;
  }
  return TTS_SPEED_OPTIONS[(idx + 1) % TTS_SPEED_OPTIONS.length];
}

/**
 * Determines what clicking a `SpeakButton` should do given the currently active source and status.
 * - Different source, idle, or errored -> `"play_new"`
 * - Same source currently playing -> `"pause"`
 * - Same source currently paused -> `"resume"`
 * - Same source currently loading -> `"noop"` (prevents duplicate overlapping prepare calls)
 */
export function resolveSpeakButtonAction(
  activeSourceId: string | null,
  targetSourceId: string,
  status: TtsPlaybackStatus
): "play_new" | "pause" | "resume" | "noop" {
  if (activeSourceId !== targetSourceId) {
    return "play_new";
  }
  if (status === "playing") {
    return "pause";
  }
  if (status === "paused") {
    return "resume";
  }
  if (status === "loading") {
    return "noop";
  }
  return "play_new";
}
