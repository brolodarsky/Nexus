"use client";

/**
 * TtsPlayerContext.tsx — Persistent app-wide audio playback provider for OpenAI Cloud TTS.
 *
 * Mounted once in `app/layout.tsx` so playback continues uninterrupted when navigating between
 * `/`, `/chat`, and `/vault`. Owns a single hidden `<audio>` element, primes autoplay synchronously
 * inside click handlers for iOS Safari PWAs, prepares fast-start chunks via `/api/tts/prepare`,
 * and prefetches chunk `n + 1` in the background while chunk `n` plays.
 */

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  getTtsConfig,
  prefetchTtsChunk,
  prepareTts,
  resolveTtsAudioUrl,
  type TtsChunkInfo,
  type TtsVoiceOption,
} from "@/lib/api";
import {
  SILENT_WAV_DATA_URI,
  TTS_FALLBACK_VOICES,
  TTS_SPEED_OPTIONS,
  TTS_SPEED_STORAGE_KEY,
  TTS_VOICE_STORAGE_KEY,
  getNextPlaybackSpeed,
  resolveSpeakButtonAction,
  type TtsPlaybackStatus,
} from "@/lib/ttsPlayerHelpers";

// Metadata describing the note or chat message currently loaded into the mini-player
export interface TtsPlaybackSource {
  id: string;
  title: string;
  subtitle?: string;
  sourceType: "note" | "message";
  rawText: string;
}

// Options accepted by `playSource()` (used when switching voices mid-document to resume near the same part)
export interface PlaySourceOptions {
  startChunkIndex?: number;
  voiceOverride?: string;
  autoPlay?: boolean;
}

// Public contract exposed via `useTtsPlayer()`
export interface TtsPlayerContextValue {
  source: TtsPlaybackSource | null;
  status: TtsPlaybackStatus;
  error: string | null;
  chunks: TtsChunkInfo[];
  currentChunkIndex: number;
  currentTime: number;
  duration: number;
  estimatedSeconds: number;
  speed: number;
  voice: string;
  voices: readonly TtsVoiceOption[];
  available: boolean;
  isMinimized: boolean;
  setIsMinimized: (value: boolean) => void;
  playSource: (source: TtsPlaybackSource, options?: PlaySourceOptions) => Promise<void>;
  toggleSource: (source: TtsPlaybackSource) => Promise<void>;
  togglePlayPause: () => Promise<void>;
  stop: () => void;
  seekTo: (seconds: number) => void;
  skipChunk: (delta: -1 | 1) => Promise<void>;
  setVoice: (voiceId: string) => void;
  setSpeed: (speed: number) => void;
  cycleSpeed: () => void;
}

// HTMLAudioElement with optional vendor-neutral pitch preservation flag supported by Chromium/Safari
type AudioWithPitch = HTMLAudioElement & { preservesPitch?: boolean };

const TtsPlayerContext = createContext<TtsPlayerContextValue | null>(null);

function applyPlaybackRate(audio: HTMLAudioElement, rate: number): void {
  const pitchedAudio = audio as AudioWithPitch;
  audio.playbackRate = rate;
  // Keeps voices natural instead of sounding chipmunk-pitched at 1.25x–2x speed
  if (typeof pitchedAudio.preservesPitch === "boolean") {
    pitchedAudio.preservesPitch = true;
  }
}

export function TtsPlayerProvider({ children }: { children: React.ReactNode }) {
  const [source, setSource] = useState<TtsPlaybackSource | null>(null);
  const [status, setStatus] = useState<TtsPlaybackStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const [chunks, setChunks] = useState<TtsChunkInfo[]>([]);
  const [currentChunkIndex, setCurrentChunkIndex] = useState<number>(0);
  const [currentTime, setCurrentTime] = useState<number>(0);
  const [duration, setDuration] = useState<number>(0);
  const [estimatedSeconds, setEstimatedSeconds] = useState<number>(0);
  const [speed, setSpeedState] = useState<number>(1);
  const [voice, setVoiceState] = useState<string>("coral");
  const [voices, setVoices] = useState<readonly TtsVoiceOption[]>(TTS_FALLBACK_VOICES);
  const [available, setAvailable] = useState<boolean>(true);
  const [isMinimized, setIsMinimized] = useState<boolean>(false);

  // Single persistent `<audio>` element owned by the root layout
  const audioRef = useRef<HTMLAudioElement | null>(null);
  // Monotonic token invalidated on every new play/stop so stale async callbacks cannot overwrite newer state
  const sessionIdRef = useRef<number>(0);
  // Separate abort controllers for `/api/tts/prepare` and background `/api/tts/prefetch/{id}`
  const prepareAbortRef = useRef<AbortController | null>(null);
  const prefetchAbortRef = useRef<AbortController | null>(null);
  // Suppresses synthetic `pause`/`ended`/`error` events fired while playing the silent iOS unlock WAV
  const isUnlockingRef = useRef<boolean>(false);
  // Refs mirror reactive state so `<audio>` event listeners always read fresh values without rebinding
  const sourceRef = useRef<TtsPlaybackSource | null>(null);
  const chunksRef = useRef<TtsChunkInfo[]>([]);
  const chunkIndexRef = useRef<number>(0);
  const speedRef = useRef<number>(1);
  const voiceRef = useRef<string>("coral");
  const statusRef = useRef<TtsPlaybackStatus>("idle");

  useEffect(() => {
    sourceRef.current = source;
  }, [source]);
  useEffect(() => {
    chunksRef.current = chunks;
  }, [chunks]);
  useEffect(() => {
    chunkIndexRef.current = currentChunkIndex;
  }, [currentChunkIndex]);
  useEffect(() => {
    speedRef.current = speed;
  }, [speed]);
  useEffect(() => {
    voiceRef.current = voice;
  }, [voice]);
  useEffect(() => {
    statusRef.current = status;
  }, [status]);

  // Hydrate persisted voice & speed via `queueMicrotask` to avoid SSR hydration mismatches in React 19
  useEffect(() => {
    let hasSavedVoice = false;
    queueMicrotask(() => {
      try {
        const savedVoice = localStorage.getItem(TTS_VOICE_STORAGE_KEY);
        if (savedVoice) {
          hasSavedVoice = true;
          setVoiceState(savedVoice);
          voiceRef.current = savedVoice;
        }
        const savedSpeedRaw = localStorage.getItem(TTS_SPEED_STORAGE_KEY);
        if (savedSpeedRaw) {
          const parsed = Number(savedSpeedRaw);
          if (TTS_SPEED_OPTIONS.some((preset) => preset === parsed)) {
            setSpeedState(parsed);
            speedRef.current = parsed;
          }
        }
      } catch {
        // Ignore storage restrictions in private/sandboxed browsing contexts
      }

      void getTtsConfig()
        .then((cfg) => {
          setAvailable(cfg.available);
          if (cfg.voices.length > 0) {
            setVoices(cfg.voices);
          }
          if (!hasSavedVoice && cfg.default_voice) {
            setVoiceState(cfg.default_voice);
            voiceRef.current = cfg.default_voice;
          }
        })
        .catch(() => {
          // Silently retain fallback voice list if backend is starting up
        });
    });
  }, []);

  const abortPendingRequests = useCallback(() => {
    if (prepareAbortRef.current) {
      prepareAbortRef.current.abort();
      prepareAbortRef.current = null;
    }
    if (prefetchAbortRef.current) {
      prefetchAbortRef.current.abort();
      prefetchAbortRef.current = null;
    }
  }, []);

  // Triggers fire-and-forget backend disk caching for `chunks[index + 1]` so transitions feel gapless
  const prefetchNextChunk = useCallback((chunkList: TtsChunkInfo[], activeIdx: number) => {
    if (prefetchAbortRef.current) {
      prefetchAbortRef.current.abort();
      prefetchAbortRef.current = null;
    }
    const nextChunk = chunkList[activeIdx + 1];
    if (!nextChunk || nextChunk.cached) {
      return;
    }
    const controller = new AbortController();
    prefetchAbortRef.current = controller;
    void prefetchTtsChunk(nextChunk.chunk_id, controller.signal)
      .then(() => {
        if (prefetchAbortRef.current === controller) {
          prefetchAbortRef.current = null;
        }
      })
      .catch(() => {
        // Non-fatal: the `<audio>` tag will synthesize the chunk on demand when playback reaches it
      });
  }, []);

  // Loads a specific prepared chunk into `<audio>` and starts (or cues) playback
  const loadAndPlayChunk = useCallback(
    async (
      chunkList: TtsChunkInfo[],
      index: number,
      sessionId: number,
      shouldAutoPlay: boolean
    ) => {
      const audio = audioRef.current;
      const targetChunk = chunkList[index];
      if (!audio || !targetChunk) return;

      isUnlockingRef.current = false;
      chunkIndexRef.current = index;
      setCurrentChunkIndex(index);
      setCurrentTime(0);
      setDuration(0);
      setError(null);
      setStatus(shouldAutoPlay ? "loading" : "paused");

      audio.src = resolveTtsAudioUrl(targetChunk.audio_url);
      applyPlaybackRate(audio, speedRef.current);
      audio.load();

      // Warm chunk `index + 1` in parallel while chunk `index` downloads/plays
      prefetchNextChunk(chunkList, index);

      if (!shouldAutoPlay) {
        return;
      }

      try {
        await audio.play();
        if (sessionId !== sessionIdRef.current) return;
        applyPlaybackRate(audio, speedRef.current);
        setStatus("playing");
      } catch (err) {
        if (sessionId !== sessionIdRef.current) return;
        const msg = err instanceof Error ? err.message : "Audio playback failed.";
        // AbortError commonly happens when the user rapidly switches tracks; ignore quietly
        if (msg.toLowerCase().includes("abort")) {
          return;
        }
        setStatus("error");
        setError(msg);
      }
    },
    [prefetchNextChunk]
  );

  // Cleanly cancels active requests and resets audio element + mini-player visibility
  const stop = useCallback(() => {
    sessionIdRef.current += 1;
    abortPendingRequests();
    isUnlockingRef.current = false;
    const audio = audioRef.current;
    if (audio) {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
    }
    sourceRef.current = null;
    chunksRef.current = [];
    setSource(null);
    setChunks([]);
    setCurrentChunkIndex(0);
    setCurrentTime(0);
    setDuration(0);
    setEstimatedSeconds(0);
    setError(null);
    setStatus("idle");
    setIsMinimized(false);
  }, [abortPendingRequests]);

  // Starts reading a note or message from scratch (or at `options.startChunkIndex`)
  const playSource = useCallback(
    async (nextSource: TtsPlaybackSource, options?: PlaySourceOptions) => {
      const shouldAutoPlay = options?.autoPlay ?? true;
      const effectiveVoice = options?.voiceOverride ?? voiceRef.current;
      const sessionId = ++sessionIdRef.current;
      abortPendingRequests();

      // Synchronously unlock iOS Safari `<audio>` inside the click call stack before awaiting `fetch()`
      const audio = audioRef.current;
      if (audio && shouldAutoPlay) {
        isUnlockingRef.current = true;
        try {
          audio.src = SILENT_WAV_DATA_URI;
          const unlockPromise = audio.play();
          if (unlockPromise && typeof unlockPromise.catch === "function") {
            unlockPromise.catch(() => {});
          }
        } catch {
          isUnlockingRef.current = false;
        }
      }

      sourceRef.current = nextSource;
      setSource(nextSource);
      setStatus("loading");
      setError(null);
      setCurrentTime(0);
      setDuration(0);
      setIsMinimized(false);

      const controller = new AbortController();
      prepareAbortRef.current = controller;

      try {
        const plan = await prepareTts(
          {
            text: nextSource.rawText,
            title: nextSource.title,
            voice: effectiveVoice,
          },
          controller.signal
        );
        if (sessionId !== sessionIdRef.current) return;
        prepareAbortRef.current = null;

        if (!plan.chunks.length) {
          isUnlockingRef.current = false;
          setStatus("error");
          setError("No speakable text found in this item.");
          return;
        }

        const clampedIndex = Math.max(
          0,
          Math.min(options?.startChunkIndex ?? 0, plan.chunks.length - 1)
        );
        chunksRef.current = plan.chunks;
        setChunks(plan.chunks);
        setEstimatedSeconds(plan.estimated_seconds);
        await loadAndPlayChunk(plan.chunks, clampedIndex, sessionId, shouldAutoPlay);
      } catch (err) {
        if (sessionId !== sessionIdRef.current) return;
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        isUnlockingRef.current = false;
        const message = err instanceof Error ? err.message : "Failed to prepare speech audio.";
        setStatus("error");
        setError(message);
      }
    },
    [abortPendingRequests, loadAndPlayChunk]
  );

  const togglePlayPause = useCallback(async () => {
    const audio = audioRef.current;
    const activeSource = sourceRef.current;
    if (!activeSource || !audio) return;

    if (statusRef.current === "playing") {
      audio.pause();
      setStatus("paused");
      return;
    }

    if (chunksRef.current.length === 0) {
      await playSource(activeSource);
      return;
    }

    // If audio reached the very end of the last chunk, replay from chunk 0
    const isAtFinalEnd =
      chunkIndexRef.current >= chunksRef.current.length - 1 &&
      audio.ended;
    if (isAtFinalEnd) {
      await loadAndPlayChunk(chunksRef.current, 0, ++sessionIdRef.current, true);
      return;
    }

    try {
      isUnlockingRef.current = false;
      applyPlaybackRate(audio, speedRef.current);
      await audio.play();
      setStatus("playing");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Unable to resume playback.";
      setStatus("error");
      setError(msg);
    }
  }, [loadAndPlayChunk, playSource]);

  const toggleSource = useCallback(
    async (targetSource: TtsPlaybackSource) => {
      const action = resolveSpeakButtonAction(
        sourceRef.current?.id ?? null,
        targetSource.id,
        statusRef.current
      );
      if (action === "noop") return;
      if (action === "pause" || action === "resume") {
        await togglePlayPause();
        return;
      }
      await playSource(targetSource);
    },
    [playSource, togglePlayPause]
  );

  const seekTo = useCallback((seconds: number) => {
    const audio = audioRef.current;
    if (!audio || !Number.isFinite(seconds)) return;
    const maxDuration = Number.isFinite(audio.duration) ? audio.duration : seconds;
    const clamped = Math.max(0, Math.min(seconds, maxDuration));
    audio.currentTime = clamped;
    setCurrentTime(clamped);
  }, []);

  const skipChunk = useCallback(
    async (delta: -1 | 1) => {
      const audio = audioRef.current;
      const chunkList = chunksRef.current;
      if (!audio || chunkList.length === 0) return;

      // Standard podcast UX: pressing Previous after >3s restarts the current chunk before stepping back
      if (delta === -1 && audio.currentTime > 3) {
        audio.currentTime = 0;
        setCurrentTime(0);
        return;
      }

      const nextIndex = chunkIndexRef.current + delta;
      if (nextIndex < 0) {
        audio.currentTime = 0;
        setCurrentTime(0);
        return;
      }
      if (nextIndex >= chunkList.length) {
        return;
      }

      const shouldKeepPlaying = statusRef.current === "playing" || statusRef.current === "loading";
      await loadAndPlayChunk(chunkList, nextIndex, ++sessionIdRef.current, shouldKeepPlaying);
    },
    [loadAndPlayChunk]
  );

  const setSpeed = useCallback((nextSpeed: number) => {
    if (!TTS_SPEED_OPTIONS.some((preset) => preset === nextSpeed)) {
      return;
    }
    speedRef.current = nextSpeed;
    setSpeedState(nextSpeed);
    try {
      localStorage.setItem(TTS_SPEED_STORAGE_KEY, String(nextSpeed));
    } catch {
      // Ignore storage quota/privacy errors
    }
    if (audioRef.current) {
      applyPlaybackRate(audioRef.current, nextSpeed);
    }
  }, []);

  const cycleSpeed = useCallback(() => {
    setSpeed(getNextPlaybackSpeed(speedRef.current));
  }, [setSpeed]);

  const setVoice = useCallback(
    (voiceId: string) => {
      if (!voiceId || voiceId === voiceRef.current) return;
      voiceRef.current = voiceId;
      setVoiceState(voiceId);
      try {
        localStorage.setItem(TTS_VOICE_STORAGE_KEY, voiceId);
      } catch {
        // Ignore storage quota/privacy errors
      }
      // Reload active note/message at the current chunk index using the newly selected voice
      if (sourceRef.current) {
        const shouldAutoPlay = statusRef.current === "playing" || statusRef.current === "loading";
        void playSource(sourceRef.current, {
          startChunkIndex: chunkIndexRef.current,
          voiceOverride: voiceId,
          autoPlay: shouldAutoPlay,
        });
      }
    },
    [playSource]
  );

  // Sync lock-screen / media-key metadata and transport actions when supported by the browser
  useEffect(() => {
    if (typeof navigator === "undefined" || !("mediaSession" in navigator)) return;
    try {
      const ms = navigator.mediaSession;
      if (!source) {
        ms.metadata = null;
        return;
      }
      if (typeof MediaMetadata !== "undefined") {
        ms.metadata = new MediaMetadata({
          title: source.title,
          artist: source.sourceType === "note" ? "Nexus Vault" : "Nexus Agent",
          album: source.subtitle || "Read Aloud",
        });
      }
      ms.setActionHandler("play", () => void togglePlayPause());
      ms.setActionHandler("pause", () => void togglePlayPause());
      ms.setActionHandler("previoustrack", () => void skipChunk(-1));
      ms.setActionHandler("nexttrack", () => void skipChunk(1));
      ms.setActionHandler("stop", () => stop());
    } catch {
      // Ignore MediaSession errors on browsers with partial support
    }
  }, [source, togglePlayPause, skipChunk, stop]);

  // Abort in-flight requests if the root provider ever unmounts
  useEffect(() => {
    return () => {
      abortPendingRequests();
    };
  }, [abortPendingRequests]);

  // Attach native `<audio>` lifecycle listeners once
  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;

    const handleTimeUpdate = () => {
      if (isUnlockingRef.current || !sourceRef.current) return;
      setCurrentTime(audio.currentTime || 0);
    };
    const handleDuration = () => {
      if (isUnlockingRef.current || !sourceRef.current) return;
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        setDuration(audio.duration);
      }
    };
    const handlePlaying = () => {
      if (isUnlockingRef.current || !sourceRef.current) return;
      applyPlaybackRate(audio, speedRef.current);
      setStatus("playing");
      setError(null);
    };
    const handleWaiting = () => {
      if (isUnlockingRef.current || !sourceRef.current) return;
      if (statusRef.current === "playing") {
        setStatus("loading");
      }
    };
    const handlePause = () => {
      if (isUnlockingRef.current || !sourceRef.current || audio.ended) return;
      if (statusRef.current !== "error") {
        setStatus("paused");
      }
    };
    const handleEnded = () => {
      if (isUnlockingRef.current || !sourceRef.current) return;
      const nextIdx = chunkIndexRef.current + 1;
      if (nextIdx < chunksRef.current.length) {
        void loadAndPlayChunk(chunksRef.current, nextIdx, sessionIdRef.current, true);
      } else {
        setStatus("paused");
      }
    };
    const handleError = () => {
      if (isUnlockingRef.current || !sourceRef.current) return;
      setStatus("error");
      setError("Failed to stream synthesized audio. Verify OPENAI_API_KEY and retry.");
    };

    audio.addEventListener("timeupdate", handleTimeUpdate);
    audio.addEventListener("loadedmetadata", handleDuration);
    audio.addEventListener("durationchange", handleDuration);
    audio.addEventListener("playing", handlePlaying);
    audio.addEventListener("waiting", handleWaiting);
    audio.addEventListener("pause", handlePause);
    audio.addEventListener("ended", handleEnded);
    audio.addEventListener("error", handleError);

    return () => {
      audio.removeEventListener("timeupdate", handleTimeUpdate);
      audio.removeEventListener("loadedmetadata", handleDuration);
      audio.removeEventListener("durationchange", handleDuration);
      audio.removeEventListener("playing", handlePlaying);
      audio.removeEventListener("waiting", handleWaiting);
      audio.removeEventListener("pause", handlePause);
      audio.removeEventListener("ended", handleEnded);
      audio.removeEventListener("error", handleError);
    };
  }, [loadAndPlayChunk]);

  const value = useMemo<TtsPlayerContextValue>(
    () => ({
      source,
      status,
      error,
      chunks,
      currentChunkIndex,
      currentTime,
      duration,
      estimatedSeconds,
      speed,
      voice,
      voices,
      available,
      isMinimized,
      setIsMinimized,
      playSource,
      toggleSource,
      togglePlayPause,
      stop,
      seekTo,
      skipChunk,
      setVoice,
      setSpeed,
      cycleSpeed,
    }),
    [
      source,
      status,
      error,
      chunks,
      currentChunkIndex,
      currentTime,
      duration,
      estimatedSeconds,
      speed,
      voice,
      voices,
      available,
      isMinimized,
      playSource,
      toggleSource,
      togglePlayPause,
      stop,
      seekTo,
      skipChunk,
      setVoice,
      setSpeed,
      cycleSpeed,
    ]
  );

  return (
    <TtsPlayerContext.Provider value={value}>
      {children}
      {/* Single hidden audio element persisted across route changes */}
      <audio ref={audioRef} preload="auto" playsInline className="hidden" aria-hidden="true" />
    </TtsPlayerContext.Provider>
  );
}

/**
 * Consumer hook returning the active TTS player state and controls.
 * Throws early if invoked outside `<TtsPlayerProvider>`.
 */
export function useTtsPlayer(): TtsPlayerContextValue {
  const ctx = useContext(TtsPlayerContext);
  if (!ctx) {
    throw new Error("useTtsPlayer must be used within a TtsPlayerProvider.");
  }
  return ctx;
}
