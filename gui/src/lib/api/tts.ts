/**
 * tts.ts — API client wrappers for Nexus GUI OpenAI Cloud Text-to-Speech endpoints (`/api/tts/*`).
 */

import { apiFetch, appendTokenQuery, getApiBase } from "./client";

// Voice metadata entry returned inside `GET /api/tts/config`
export interface TtsVoiceOption {
  id: string;
  label: string;
  description: string;
}

// Payload returned by `GET /api/tts/config`
export interface TtsConfigResponse {
  available: boolean;
  model: string;
  default_voice: string;
  voices: TtsVoiceOption[];
}

// Single normalized chunk returned by `POST /api/tts/prepare`
export interface TtsChunkInfo {
  index: number;
  chunk_id: string;
  text_preview: string;
  char_count: number;
  cached: boolean;
  audio_url: string;
}

// Request body accepted by `POST /api/tts/prepare`
export interface TtsPrepareRequest {
  text?: string;
  note_path?: string;
  title?: string;
  voice?: string;
  model?: string;
}

// Full playback plan returned by `POST /api/tts/prepare`
export interface TtsPrepareResponse {
  voice: string;
  model: string;
  total_chars: number;
  estimated_seconds: number;
  chunks: TtsChunkInfo[];
}

// Response body returned by `POST /api/tts/prefetch/{chunk_id}`
export interface TtsPrefetchResponse {
  chunk_id: string;
  cached: boolean;
  was_cached: boolean;
  size_bytes: number;
}

/**
 * Fetches TTS configuration (API key availability, default model/voice, and voice catalog).
 */
export async function getTtsConfig(): Promise<TtsConfigResponse> {
  return apiFetch<TtsConfigResponse>("/api/tts/config");
}

/**
 * Sends raw Markdown text or a Vault note path to be cleaned, chunked, and queued for playback.
 * Accepts an optional `AbortSignal` so rapid note/message switches cancel superseded requests.
 */
export async function prepareTts(
  payload: TtsPrepareRequest,
  signal?: AbortSignal
): Promise<TtsPrepareResponse> {
  return apiFetch<TtsPrepareResponse>("/api/tts/prepare", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

/**
 * Warms the backend MP3 disk cache for an upcoming chunk ahead of sequential playback.
 */
export async function prefetchTtsChunk(
  chunkId: string,
  signal?: AbortSignal
): Promise<TtsPrefetchResponse> {
  return apiFetch<TtsPrefetchResponse>(`/api/tts/prefetch/${encodeURIComponent(chunkId)}`, {
    method: "POST",
    signal,
  });
}

/**
 * Resolves a backend `/api/tts/audio/<id>` path to a full origin URL with `?token=` attached
 * so native HTML `<audio>` elements can stream chunks across localhost, LAN, and Tailscale.
 */
export function resolveTtsAudioUrl(audioPath: string): string {
  const baseUrl = getApiBase();
  const absoluteUrl = audioPath.startsWith("http") ? audioPath : `${baseUrl}${audioPath}`;
  return appendTokenQuery(absoluteUrl);
}
