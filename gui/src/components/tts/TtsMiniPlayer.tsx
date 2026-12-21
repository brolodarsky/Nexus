"use client";

/**
 * TtsMiniPlayer.tsx — Persistent floating read-aloud controller rendered globally by `layout.tsx`.
 *
 * Positioned `bottom-16` on mobile viewports (`< md`) so it sits cleanly above the fixed `h-16`
 * mobile bottom navigation bar in `Sidebar.tsx`, and anchored bottom-right on desktop (`md:`).
 * Supports collapsing into a compact floating pill without stopping audio.
 */

import React from "react";
import { formatAudioTime } from "@/lib/ttsPlayerHelpers";
import { useTtsPlayer } from "./TtsPlayerContext";

export default function TtsMiniPlayer() {
  const {
    source,
    status,
    error,
    chunks,
    currentChunkIndex,
    currentTime,
    duration,
    speed,
    voice,
    voices,
    isMinimized,
    setIsMinimized,
    togglePlayPause,
    stop,
    seekTo,
    skipChunk,
    setVoice,
    cycleSpeed,
  } = useTtsPlayer();

  // Hidden entirely until the user taps Listen on a note or assistant message
  if (!source) {
    return null;
  }

  const isLoading = status === "loading";
  const isPlaying = status === "playing";
  const hasPrevChunk = currentChunkIndex > 0 || currentTime > 3;
  const hasNextChunk = currentChunkIndex + 1 < chunks.length;
  const safeDuration = duration > 0 ? duration : 0;

  // Compact minimized pill view
  if (isMinimized) {
    return (
      <div
        className="fixed bottom-16 right-3 md:bottom-4 md:right-6 z-40 flex items-center gap-2 px-3 py-2 rounded-full bg-bg-secondary/95 backdrop-blur-xl border border-border-accent/40 shadow-2xl max-w-[calc(100vw-1.5rem)]"
        role="region"
        aria-label="Read aloud mini-player (minimized)"
      >
        <button
          type="button"
          onClick={() => void togglePlayPause()}
          className="w-7 h-7 rounded-full bg-accent-cyan/20 border border-accent-cyan/40 text-accent-cyan hover:bg-accent-cyan/30 flex items-center justify-center shrink-0 transition-colors cursor-pointer"
          aria-label={isPlaying ? "Pause read aloud" : "Play read aloud"}
          title={isPlaying ? "Pause" : "Resume"}
        >
          {isLoading ? (
            <span className="w-3.5 h-3.5 border-2 border-accent-cyan/30 border-t-accent-cyan rounded-full animate-spin" />
          ) : isPlaying ? (
            <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="currentColor">
              <rect x="6" y="4" width="4" height="16" rx="1" />
              <rect x="14" y="4" width="4" height="16" rx="1" />
            </svg>
          ) : (
            <svg className="w-3.5 h-3.5 translate-x-[1px]" viewBox="0 0 24 24" fill="currentColor">
              <path d="M8 5v14l11-7z" />
            </svg>
          )}
        </button>

        <span
          className="text-xs font-medium text-text-primary truncate max-w-[160px]"
          title={source.title}
        >
          {source.title}
        </span>

        <button
          type="button"
          onClick={cycleSpeed}
          className="px-1.5 py-0.5 rounded-md text-[0.65rem] font-mono bg-bg-surface text-accent-cyan border border-border-subtle hover:border-accent-cyan/40 cursor-pointer shrink-0"
          title="Cycle playback speed"
        >
          {speed}×
        </button>

        <button
          type="button"
          onClick={() => setIsMinimized(false)}
          className="p-1 text-text-muted hover:text-text-primary transition-colors cursor-pointer shrink-0"
          title="Expand player"
          aria-label="Expand read aloud player"
        >
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M5 15l7-7 7 7" />
          </svg>
        </button>

        <button
          type="button"
          onClick={stop}
          className="p-1 text-text-muted hover:text-accent-rose transition-colors cursor-pointer shrink-0"
          title="Stop and close"
          aria-label="Stop read aloud"
        >
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      </div>
    );
  }

  return (
    <div
      className="fixed bottom-16 left-2 right-2 md:bottom-4 md:left-auto md:right-6 md:w-[min(560px,calc(100vw-18rem))] z-40 rounded-2xl bg-bg-secondary/95 backdrop-blur-xl border border-border-accent/40 shadow-2xl p-3 space-y-2.5"
      role="region"
      aria-label="Read aloud player"
    >
      {/* ── Top Row: Source Title, Part Counter, Minimize & Close ── */}
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0 flex-1">
          <span className="text-sm shrink-0" aria-hidden="true">
            {source.sourceType === "note" ? "📄" : "💬"}
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 min-w-0">
              <p className="text-xs font-semibold text-text-primary truncate" title={source.title}>
                {source.title}
              </p>
              {chunks.length > 1 && (
                <span className="px-1.5 py-0.5 rounded bg-accent-cyan/10 border border-accent-cyan/25 text-[0.65rem] font-mono text-accent-cyan shrink-0">
                  Part {currentChunkIndex + 1} / {chunks.length}
                </span>
              )}
            </div>
            {source.subtitle && (
              <p className="text-[0.65rem] font-mono text-text-muted truncate">
                {source.subtitle}
              </p>
            )}
          </div>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={() => setIsMinimized(true)}
            className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-bg-surface transition-colors cursor-pointer"
            title="Minimize player"
            aria-label="Minimize read aloud player"
          >
            <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
            </svg>
          </button>
          <button
            type="button"
            onClick={stop}
            className="p-1.5 rounded-lg text-text-muted hover:text-accent-rose hover:bg-accent-rose/10 transition-colors cursor-pointer"
            title="Stop and close"
            aria-label="Stop read aloud"
          >
            <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      </div>

      {/* Error banner if API key missing or synthesis/stream fails */}
      {error && (
        <div className="px-2.5 py-1.5 rounded-lg bg-accent-rose/10 border border-accent-rose/30 text-[0.7rem] text-accent-rose">
          {error}
        </div>
      )}

      {/* ── Transport Controls, Scrubber, Speed & Voice Selector ── */}
      <div className="flex items-center gap-2 flex-wrap sm:flex-nowrap">
        <div className="flex items-center gap-1 shrink-0">
          {/* Previous Part / Restart Chunk */}
          <button
            type="button"
            onClick={() => void skipChunk(-1)}
            disabled={!hasPrevChunk}
            className="p-1.5 rounded-lg text-text-secondary hover:text-text-primary hover:bg-bg-surface disabled:opacity-35 disabled:cursor-not-allowed transition-colors cursor-pointer"
            title={currentTime > 3 ? "Restart current part" : "Previous part"}
            aria-label="Previous part"
          >
            <svg className="w-4 h-4" viewBox="0 0 24 24" fill="currentColor">
              <path d="M6 6h2v12H6zm3.5 6l8.5 6V6z" />
            </svg>
          </button>

          {/* Primary Play / Pause Toggle */}
          <button
            type="button"
            onClick={() => void togglePlayPause()}
            className="w-8 h-8 rounded-full bg-accent-cyan/20 border border-accent-cyan/45 text-accent-cyan hover:bg-accent-cyan/30 flex items-center justify-center transition-colors cursor-pointer"
            title={isPlaying ? "Pause" : "Play"}
            aria-label={isPlaying ? "Pause" : "Play"}
          >
            {isLoading ? (
              <span className="w-4 h-4 border-2 border-accent-cyan/30 border-t-accent-cyan rounded-full animate-spin" />
            ) : isPlaying ? (
              <svg className="w-4 h-4" viewBox="0 0 24 24" fill="currentColor">
                <rect x="6" y="4" width="4" height="16" rx="1" />
                <rect x="14" y="4" width="4" height="16" rx="1" />
              </svg>
            ) : (
              <svg className="w-4 h-4 translate-x-[1px]" viewBox="0 0 24 24" fill="currentColor">
                <path d="M8 5v14l11-7z" />
              </svg>
            )}
          </button>

          {/* Next Part */}
          <button
            type="button"
            onClick={() => void skipChunk(1)}
            disabled={!hasNextChunk}
            className="p-1.5 rounded-lg text-text-secondary hover:text-text-primary hover:bg-bg-surface disabled:opacity-35 disabled:cursor-not-allowed transition-colors cursor-pointer"
            title="Next part"
            aria-label="Next part"
          >
            <svg className="w-4 h-4" viewBox="0 0 24 24" fill="currentColor">
              <path d="M16 6h2v12h-2zM6 6l8.5 6L6 18z" />
            </svg>
          </button>
        </div>

        {/* Range Scrubber & Timestamps */}
        <div className="flex items-center gap-2 flex-1 min-w-[140px]">
          <span className="text-[0.65rem] font-mono text-text-muted w-9 text-right shrink-0">
            {formatAudioTime(currentTime)}
          </span>
          <input
            type="range"
            min={0}
            max={safeDuration || 1}
            step={0.1}
            value={Math.min(currentTime, safeDuration || 1)}
            disabled={safeDuration <= 0}
            onChange={(e) => seekTo(Number(e.target.value))}
            aria-label="Seek audio position"
            className="flex-1 h-1.5 accent-sky-400 bg-bg-surface rounded-lg cursor-pointer disabled:cursor-not-allowed disabled:opacity-40"
          />
          <span className="text-[0.65rem] font-mono text-text-muted w-9 shrink-0">
            {formatAudioTime(safeDuration)}
          </span>
        </div>

        {/* Speed Cycle & Voice Dropdown */}
        <div className="flex items-center gap-1.5 shrink-0 ml-auto">
          <button
            type="button"
            onClick={cycleSpeed}
            className="px-2 py-1 rounded-lg text-[0.7rem] font-mono font-semibold bg-bg-surface border border-border-subtle text-accent-cyan hover:border-accent-cyan/40 transition-colors cursor-pointer"
            title="Cycle playback speed"
            aria-label={`Playback speed ${speed}x`}
          >
            {speed}×
          </button>

          <select
            value={voice}
            onChange={(e) => setVoice(e.target.value)}
            aria-label="Select TTS voice"
            title="Select voice preset"
            className="px-2 py-1 rounded-lg text-[0.7rem] font-medium bg-bg-surface border border-border-subtle text-text-primary hover:border-accent-cyan/40 focus:outline-none focus:border-accent-cyan/60 cursor-pointer"
          >
            {voices.map((v) => (
              <option key={v.id} value={v.id} className="bg-bg-secondary text-text-primary">
                {v.label}
              </option>
            ))}
          </select>
        </div>
      </div>
    </div>
  );
}
