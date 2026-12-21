"use client";

/**
 * SpeakButton.tsx — Reusable Listen / Pause / Resume trigger mounted on Vault notes,
 * Home pinned cards/reader, and assistant Chat message bubbles.
 */

import React from "react";
import { useTtsPlayer } from "./TtsPlayerContext";

export interface SpeakButtonProps {
  sourceId: string;
  title: string;
  subtitle?: string;
  sourceType: "note" | "message";
  rawText: string;
  variant?: "button" | "compact" | "icon";
  disabled?: boolean;
  className?: string;
}

export default function SpeakButton({
  sourceId,
  title,
  subtitle,
  sourceType,
  rawText,
  variant = "button",
  disabled = false,
  className = "",
}: SpeakButtonProps) {
  const { source, status, available, toggleSource } = useTtsPlayer();

  const isThisSource = source?.id === sourceId;
  const isThisLoading = isThisSource && status === "loading";
  const isThisPlaying = isThisSource && status === "playing";
  const isThisPaused = isThisSource && status === "paused";
  const isDisabled = disabled || !rawText.trim() || (!available && !isThisSource);

  const label = isThisLoading
    ? "Loading..."
    : isThisPlaying
      ? "Pause"
      : isThisPaused
        ? "Resume"
        : "Listen";

  const tooltip = !available
    ? "Set OPENAI_API_KEY in .env to enable cloud read-aloud"
    : isThisLoading
      ? "Preparing speech audio..."
      : isThisPlaying
        ? "Pause read aloud"
        : isThisPaused
          ? "Resume read aloud"
          : sourceType === "note"
            ? "Read note aloud"
            : "Read message aloud";

  const handleClick = (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    if (isDisabled) return;
    void toggleSource({
      id: sourceId,
      title,
      subtitle,
      sourceType,
      rawText,
    });
  };

  const icon = isThisLoading ? (
    <span className="w-3.5 h-3.5 border-2 border-accent-cyan/30 border-t-accent-cyan rounded-full animate-spin shrink-0" />
  ) : isThisPlaying ? (
    <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="currentColor">
      <rect x="6" y="4" width="4" height="16" rx="1" />
      <rect x="14" y="4" width="4" height="16" rx="1" />
    </svg>
  ) : (
    <svg
      className="w-3.5 h-3.5 shrink-0"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
    >
      <path strokeLinecap="round" strokeLinejoin="round" d="M11 5L6 9H2v6h4l5 4V5z" />
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        d="M15.54 8.46a5 5 0 010 7.07M19.07 4.93a10 10 0 010 14.14"
      />
    </svg>
  );

  if (variant === "icon") {
    return (
      <button
        type="button"
        onClick={handleClick}
        disabled={isDisabled}
        title={tooltip}
        aria-label={tooltip}
        aria-pressed={isThisPlaying}
        className={`p-1 rounded-full transition-colors flex items-center justify-center cursor-pointer disabled:opacity-35 disabled:cursor-not-allowed ${
          isThisSource
            ? "bg-accent-cyan/15 text-accent-cyan border border-accent-cyan/35"
            : "text-text-muted hover:text-accent-cyan hover:bg-bg-surface"
        } ${className}`}
      >
        {icon}
      </button>
    );
  }

  const paddingClass = variant === "compact" ? "px-2.5 py-1.5 rounded-lg" : "px-3 py-1.5 rounded-xl";

  return (
    <button
      type="button"
      onClick={handleClick}
      disabled={isDisabled}
      title={tooltip}
      aria-label={tooltip}
      aria-pressed={isThisPlaying}
      className={`${paddingClass} border text-xs font-medium transition-all flex items-center gap-1.5 cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
        isThisSource
          ? "bg-accent-cyan/15 text-accent-cyan border-accent-cyan/40 shadow-sm"
          : "border-border-subtle bg-bg-surface text-text-secondary hover:text-accent-cyan hover:border-accent-cyan/30"
      } ${className}`}
    >
      {icon}
      <span>{label}</span>
    </button>
  );
}
