"""
transcribe_media.py — Agentic multimodal audio and video transcription tool for Nexus.

Uses `media_engine.py` (bundled FFmpeg via `imageio-ffmpeg`) to pre-extract lightweight `<19 MB`
mixed mono Ogg Opus audio (or 1-FPS 720p visual proxies for silent screen captures / visual mode)
before uploading to the Google GenAI File API (`google.genai`). Stores full verbatim transcripts
in `conversation_cache` (`cache://media/<slug>`) and optionally saves structured Markdown notes
into the Obsidian Vault while keeping agent tool outputs context-window friendly.
"""
import argparse
import datetime
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import List, Optional, Tuple, Union

from google import genai
from google.genai import types

from nexus.core.config import settings
from nexus.core.constants import PROJECT_ROOT, VAULT_PATH
# Re-export unified format registries & resolver from `media_engine` so existing callers/imports stay valid.
from nexus.shared_tools.media_engine import (
    DEFAULT_MAX_SIZE_MB,
    MEDIA_AUDIO_DIR,
    SUPPORTED_AUDIO_EXTENSIONS,
    SUPPORTED_VIDEO_EXTENSIONS,
    build_visual_proxy,
    extract_audio,
    format_timestamp_hms,
    parse_timestamp_seconds,
    probe_media,
    resolve_media_file,
)

# Exact delimiter separating single-pass executive digest from the unabridged verbatim transcript.
_DIGEST_DELIMITER = "=== VERBATIM TRANSCRIPT ==="
# Matches `[MM:SS]` or `[HH:MM:SS]` markers so multi-segment transcripts shift offsets cleanly.
_TIMESTAMP_BRACKET_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]")


# ── Multi-Segment, Digest & Context-Saving Helpers ───────────────────────────

# Signature breakdown:
# - text: Raw transcript chunk generated for one media segment.
# - offset_seconds: Wall-clock start offset of this segment in the original recording.
# - Returns str: Transcript with every `[MM:SS]` / `[HH:MM:SS]` marker shifted by `offset_seconds`.
def _offset_transcript_timestamps(text: str, offset_seconds: float) -> str:
    """Shift bracketed timestamps (`[MM:SS]` or `[HH:MM:SS]`) by `offset_seconds` for split recordings."""
    if not offset_seconds or offset_seconds <= 0:
        return text

    def _shift(match: re.Match[str]) -> str:
        g1, g2, g3 = match.group(1), match.group(2), match.group(3)
        if g3 is not None:
            total = int(g1) * 3600 + int(g2) * 60 + int(g3)
        else:
            total = int(g1) * 60 + int(g2)
        shifted = total + int(round(offset_seconds))
        return f"[{format_timestamp_hms(shifted)}]"

    return _TIMESTAMP_BRACKET_RE.sub(_shift, text)


# Signature breakdown:
# - raw_text: Complete single-pass response from Gemini.
# - Returns tuple[Optional[str], str]: `(digest_or_None, verbatim_transcript)`.
def _split_digest_and_verbatim(raw_text: str) -> Tuple[Optional[str], str]:
    """Split single-pass digest output on `=== VERBATIM TRANSCRIPT ===`, falling back gracefully if absent."""
    cleaned = (raw_text or "").strip()
    if _DIGEST_DELIMITER not in cleaned:
        return None, cleaned

    before, after = cleaned.split(_DIGEST_DELIMITER, 1)
    # Strip trailing/leading stray markdown code fences around the delimiter if Gemini emitted any.
    digest_part = re.sub(r"```\s*$", "", before.strip()).strip()
    verbatim_part = re.sub(r"^```\w*\s*", "", after.strip()).strip()
    if not verbatim_part:
        return None, cleaned
    return (digest_part or None), verbatim_part


# Signature breakdown:
# - cache_doc: Complete Markdown note persisted into `cache://media/<slug>` (used for exact 1-based line numbers).
# - max_entries: Upper bound on sampled index anchors so the inline map stays compact.
# - Returns str: Markdown bullet list mapping `L<n>` -> `[MM:SS]` -> short snippet for targeted `read_file` slicing.
def _build_timestamped_line_index(cache_doc: str, max_entries: int = 24) -> str:
    """Build a compact evenly-sampled `L<n> [MM:SS] snippet` index matching `cache://media/<slug>` line numbers."""
    hits: List[Tuple[int, str, str]] = []
    in_transcript = False
    for line_no, line in enumerate(cache_doc.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("## Verbatim Transcript"):
            in_transcript = True
            continue
        if not in_transcript and "## Verbatim Transcript" in cache_doc:
            continue
        if not stripped:
            continue
        ts_match = _TIMESTAMP_BRACKET_RE.search(stripped)
        if ts_match:
            ts_label = ts_match.group(0)
            snippet = stripped.replace(ts_label, "", 1).strip()
            if len(snippet) > 90:
                snippet = snippet[:87].rstrip() + "..."
            hits.append((line_no, ts_label, snippet))

    if not hits:
        total_lines = len(cache_doc.splitlines())
        return f"- *(No bracketed timestamps detected; slice `L1`–`L{total_lines}` via `read_file`.)*"

    if len(hits) <= max_entries:
        sampled = hits
    else:
        # Evenly sample start-to-end so a 3-hour recording gives uniform timeline coverage.
        step = (len(hits) - 1) / float(max_entries - 1)
        sampled = [hits[int(round(i * step))] for i in range(max_entries)]

    return "\n".join(f"- `L{ln}` `{ts}` {snip}" for ln, ts, snip in sampled)


def _build_transcription_prompt(
    *,
    include_timestamps: bool,
    include_visuals: bool,
    include_digest: bool,
    custom_prompt: Optional[str],
) -> str:
    """Build the Gemini prompt covering speech verbatim rules, optional `[Screen: ...]` notes, and single-pass digest."""
    if custom_prompt:
        return custom_prompt.strip()

    if include_visuals:
        role_line = (
            "You are an expert audio and video transcriber and screen-recording analyst. "
            "Transcribe ALL spoken audio verbatim AND interleave concise `[Screen: ...]` observations "
            "for meaningful visual actions, UI transitions, commands run, file edits, or on-screen errors.\n\n"
        )
        visual_directive = (
            "5. Annotate significant visual changes inline as `[Screen: <concise description>]` "
            "(skip minor cursor jitter or unchanged static frames).\n"
        )
    else:
        role_line = (
            "You are an expert audio and video transcriber. Transcribe the spoken audio from this media file "
            "verbatim into clean, accurate, properly punctuated text.\n\n"
        )
        visual_directive = ""

    if include_timestamps:
        base_rules = (
            f"{role_line}"
            "Strict Directives:\n"
            "1. Include periodic timestamps (e.g., [MM:SS] or [HH:MM:SS]) at natural speaking transitions, "
            "speaker changes, or approximately every 30 to 60 seconds.\n"
            "2. Identify distinct speakers where discernible (e.g., 'Speaker 1:', 'Speaker 2:', or by name "
            "if names are introduced in the dialogue).\n"
            "3. Transcribe VERBATIM. Do NOT summarize, condense, synthesize, or omit any spoken words.\n"
            "4. Output clean raw text without conversational preambles or pleasantries.\n"
            f"{visual_directive}"
        )
    else:
        base_rules = (
            f"{role_line}"
            "Strict Directives:\n"
            "1. Identify distinct speakers where discernible (e.g., 'Speaker 1:', 'Speaker 2:', or by name "
            "if names are introduced in the dialogue).\n"
            "2. Transcribe VERBATIM. Do NOT summarize, condense, synthesize, or omit any spoken words.\n"
            "3. Output clean raw text without conversational preambles or pleasantries.\n"
            f"{visual_directive}"
        )

    if not include_digest:
        return base_rules

    return (
        f"{base_rules}\n"
        "Output Structure (TWO exact sections separated by the delimiter line below):\n"
        "1. First output `## Executive Summary & Timestamped Timeline` containing:\n"
        "   - A concise 2–5 bullet summary of what happened, key decisions, outcomes, and speakers.\n"
        "   - A compact chronological `[MM:SS]` timeline of major topic or screen transitions.\n"
        f"2. Next output this exact line by itself:\n{_DIGEST_DELIMITER}\n"
        "3. Finally output the complete, unabridged VERBATIM transcript (with all timestamps/speakers"
        f"{' and [Screen: ...] markers' if include_visuals else ''})."
    )


def _resolve_vault_transcript_path(resolved_file: Path, output_note_path: Optional[str]) -> Tuple[Path, str]:
    """Validate and resolve the target Vault transcript Markdown path, blocking traversal outside `VAULT_PATH`."""
    resolved_vault = VAULT_PATH.resolve()
    if output_note_path:
        note_rel = output_note_path.strip().replace("\\", "/").lstrip("/")
        if note_rel.startswith("Vault/"):
            note_rel = note_rel[len("Vault/"):]
        if not note_rel or re.match(r"^[a-zA-Z]:", note_rel):
            raise ValueError(f"Invalid Vault output path: '{output_note_path}'")
        if not note_rel.lower().endswith(".md"):
            note_rel = f"{note_rel}.md"
        target_note = (resolved_vault / note_rel).resolve()
        if not target_note.is_relative_to(resolved_vault):
            raise ValueError(f"Refusing to save transcript outside the Vault: '{output_note_path}'")
    else:
        transcripts_dir = (resolved_vault / "0. Inbox" / "Transcripts").resolve()
        transcripts_dir.mkdir(parents=True, exist_ok=True)
        target_note = (transcripts_dir / f"Transcript — {resolved_file.stem}.md").resolve()

    target_note.parent.mkdir(parents=True, exist_ok=True)
    rel_to_vault = target_note.relative_to(resolved_vault)
    return target_note, f"Vault/{str(rel_to_vault).replace(chr(92), '/')}"


def _persist_media_capture_cache(title: str, content: str) -> Optional[str]:
    """Persist full transcript document into `conversation_cache` (`cache://media/<slug>`), non-fatally."""
    try:
        from nexus.core.conversation_cache import get_active_conversation_id, put_capture

        return put_capture(
            conversation_id=get_active_conversation_id(),
            source_type="media",
            title=title,
            content=content,
            source_url=None,
        )
    except Exception:
        return None


# ── Core Transcription Engine ────────────────────────────────────────────────

# `file_path: str | Path` path to the audio/video file (or `"latest"` OBS recording alias).
# `output_note_path: Optional[str]` optional relative path in Vault to save Markdown transcript note.
# `include_timestamps: bool` whether to format transcript with [MM:SS] timestamps at speaker turns.
# `save_to_vault: bool` whether to persist the formatted transcript note into the Obsidian Vault.
# `model: Optional[str]` Gemini model override (defaults to configured `gemini_model_low`).
# `custom_prompt: Optional[str]` optional specialized instructions for the Gemini transcription model.
# `include_visuals: bool` build/upload a 1-FPS 720p visual proxy and interleave `[Screen: ...]` actions.
# `audio_tracks: str` OBS audio track selector (`"mix"`, `"first"`, `"0"`, `"1"`, `"0,1"`).
# `start_time / end_time: Optional[str | float]` optional clip bounds (`MM:SS`, `HH:MM:SS`, or seconds).
# `include_digest: bool` emit a single-pass `## Executive Summary & Timestamped Timeline` before verbatim text.
# `max_inline_chars: Optional[int]` when exceeded, return compact digest + `cache://media/<slug>` + line index.
# `-> str` returns the transcript (or compact context-saving view when `max_inline_chars` triggers).
def transcribe_media_file(
    file_path: Union[str, Path],
    output_note_path: Optional[str] = None,
    include_timestamps: bool = True,
    save_to_vault: bool = True,
    model: Optional[str] = None,
    custom_prompt: Optional[str] = None,
    include_visuals: bool = False,
    audio_tracks: str = "mix",
    start_time: Optional[Union[str, float]] = None,
    end_time: Optional[Union[str, float]] = None,
    include_digest: bool = False,
    max_inline_chars: Optional[int] = None,
) -> str:
    """Transcribe an audio or video file via Gemini File API with FFmpeg pre-extraction & context-saving caching."""
    # 1. Resolve API credentials from live settings
    api_key = settings.gemini_api_key or settings.google_api_key
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not configured in .env. Cannot transcribe media.")

    # 2. Locate and validate media file (supports `"latest"` OBS recording alias in `~/Videos`)
    resolved_file, mime_type, media_category = resolve_media_file(file_path)
    file_size_bytes = resolved_file.stat().st_size
    file_size_mb = round(file_size_bytes / (1024 * 1024), 2)

    # Validate Vault output path up front before spending FFmpeg CPU or API tokens.
    target_note: Optional[Path] = None
    saved_note_rel: Optional[str] = None
    if save_to_vault:
        target_note, saved_note_rel = _resolve_vault_transcript_path(resolved_file, output_note_path)

    # 3. Resolve active model identifier (defaults to fast low-tier model e.g. gemini-3.5-flash-lite)
    effective_model = model or settings.gemini_model_low or "gemini-3.5-flash-lite"
    if not effective_model.startswith("models/"):
        effective_model = f"models/{effective_model}"

    base_offset_sec = parse_timestamp_seconds(start_time) or 0.0
    effective_visuals = bool(include_visuals)
    auto_visual_reason: Optional[str] = None
    duration_str = "Unknown"
    prep_note = "direct upload"
    upload_items: List[Tuple[Path, str, float]] = []
    temp_artifacts: List[Path] = []

    # 4. Instantiate Google GenAI client
    client = genai.Client(api_key=api_key)

    try:
        # ── Phase A: Local FFmpeg Pre-Extraction Fast-Path ────────────────────
        # Skip shelling out to FFmpeg for already-small unclipped audio files.
        is_small_unclipped_audio = (
            media_category == "audio"
            and file_size_mb <= DEFAULT_MAX_SIZE_MB
            and start_time is None
            and end_time is None
        )
        if is_small_unclipped_audio:
            upload_items.append((resolved_file, mime_type, 0.0))
        else:
            probe = probe_media(resolved_file)
            if probe.duration_seconds is not None:
                duration_str = format_timestamp_hms(probe.duration_seconds)

            # Synthetic non-container byte stubs (e.g. unit-test fixtures) fall back to direct raw upload.
            if not probe.container_valid:
                upload_items.append((resolved_file, mime_type, base_offset_sec))
            elif media_category == "video" and (effective_visuals or len(probe.audio_streams) == 0):
                if len(probe.audio_streams) == 0 and not effective_visuals:
                    effective_visuals = True
                    auto_visual_reason = "No audio track detected; auto-switched to 1-FPS visual analysis."
                MEDIA_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
                tmp_proxy = MEDIA_AUDIO_DIR / f".transcribe_{uuid.uuid4().hex[:10]}_proxy.mp4"
                temp_artifacts.append(tmp_proxy)
                proxy_info = build_visual_proxy(
                    file_path=resolved_file,
                    output_path=tmp_proxy,
                    fps=1.0,
                    max_height=720,
                    audio_tracks=audio_tracks,
                    start_time=start_time,
                    end_time=end_time,
                )
                proxy_path = Path(proxy_info["proxy_path"])
                if proxy_path not in temp_artifacts:
                    temp_artifacts.append(proxy_path)
                upload_items.append((proxy_path, "video/mp4", base_offset_sec))
                duration_str = proxy_info["duration_human"]
                prep_note = (
                    f"1-FPS 720p visual proxy ({proxy_info['proxy_size_mb']} MB vs {file_size_mb} MB source)"
                )
            else:
                MEDIA_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
                tmp_audio = MEDIA_AUDIO_DIR / f".transcribe_{uuid.uuid4().hex[:10]}.ogg"
                temp_artifacts.append(tmp_audio)
                audio_info = extract_audio(
                    file_path=resolved_file,
                    output_path=tmp_audio,
                    output_format="ogg",
                    max_size_mb=DEFAULT_MAX_SIZE_MB,
                    audio_tracks=audio_tracks,
                    speech_optimized=True,
                    start_time=start_time,
                    end_time=end_time,
                    auto_split=True,
                )
                for seg in audio_info["outputs"]:
                    seg_path = Path(seg["path"])
                    if seg_path not in temp_artifacts:
                        temp_artifacts.append(seg_path)
                    upload_items.append((seg_path, "audio/ogg", base_offset_sec + float(seg["start_offset_sec"])))
                duration_str = audio_info["duration_human"]
                tracks_str = ",".join(str(t) for t in audio_info["audio_tracks_used"])
                prep_note = (
                    f"{audio_info['split_count']} Ogg Opus segment(s), "
                    f"{audio_info['total_output_mb']} MB vs {file_size_mb} MB source "
                    f"(tracks: {tracks_str}/{audio_info['audio_tracks_detected']})"
                )

        # ── Phase B: Upload, Poll, Generate & Clean Cloud File Per Segment ────
        prompt_instruction = _build_transcription_prompt(
            include_timestamps=include_timestamps,
            include_visuals=effective_visuals,
            include_digest=include_digest and custom_prompt is None,
            custom_prompt=custom_prompt,
        )
        gen_config = types.GenerateContentConfig(
            max_output_tokens=65536,
            temperature=0.0,  # Zero temperature for deterministic, hallucination-resistant transcription
            http_options=types.HttpOptions(timeout=600000),  # 10 minutes HTTP timeout
        )

        digest_parts: List[str] = []
        verbatim_parts: List[str] = []

        for seg_idx, (up_path, up_mime, seg_offset) in enumerate(upload_items, start=1):
            uploaded_file: Optional[types.File] = None
            try:
                upload_config = types.UploadFileConfig(
                    mime_type=up_mime,
                    display_name=up_path.name,
                )
                uploaded_file = client.files.upload(file=up_path, config=upload_config)

                # Poll while Google transcode servers finish indexing video/audio containers.
                poll_interval_sec = 2.0
                max_poll_seconds = 600.0
                elapsed = 0.0
                while uploaded_file.state == types.FileState.PROCESSING:
                    if elapsed >= max_poll_seconds:
                        raise TimeoutError(
                            f"Gemini server-side media processing timed out after {int(elapsed)}s for '{resolved_file.name}'."
                        )
                    time.sleep(poll_interval_sec)
                    elapsed += poll_interval_sec
                    uploaded_file = client.files.get(name=uploaded_file.name)

                if uploaded_file.state == types.FileState.FAILED:
                    err = getattr(uploaded_file, "error", None) or "Unknown processing error"
                    raise RuntimeError(f"Gemini media processing failed for '{resolved_file.name}': {err}")

                # Extract server duration only when local probe did not already supply one.
                if duration_str == "Unknown" and uploaded_file.video_metadata and uploaded_file.video_metadata.end_offset:
                    duration_str = str(uploaded_file.video_metadata.end_offset)

                response = client.models.generate_content(
                    model=effective_model,
                    contents=[uploaded_file, prompt_instruction],
                    config=gen_config,
                )
                raw_chunk = (response.text or "").strip()
                if not raw_chunk:
                    raise RuntimeError(f"Gemini returned an empty transcript for '{resolved_file.name}'.")

                if include_digest and custom_prompt is None:
                    chunk_digest, chunk_verbatim = _split_digest_and_verbatim(raw_chunk)
                    if chunk_digest:
                        shifted_digest = _offset_transcript_timestamps(chunk_digest, seg_offset)
                        if len(upload_items) > 1:
                            digest_parts.append(f"### Segment {seg_idx} (offset {format_timestamp_hms(seg_offset)})\n{shifted_digest}")
                        else:
                            digest_parts.append(shifted_digest)
                    verbatim_parts.append(_offset_transcript_timestamps(chunk_verbatim, seg_offset))
                else:
                    verbatim_parts.append(_offset_transcript_timestamps(raw_chunk, seg_offset))
            finally:
                # Always delete uploaded cloud media to prevent orphaned Google AI Studio storage bloat.
                if uploaded_file and uploaded_file.name:
                    try:
                        client.files.delete(name=uploaded_file.name)
                    except Exception:
                        pass

        raw_transcript = "\n\n".join(verbatim_parts).strip()
        digest_text = "\n\n".join(digest_parts).strip() if digest_parts else None

        # ── Phase C: Build Structured Note & Persist to Vault + Cache ─────────
        try:
            source_display = str(resolved_file.relative_to(PROJECT_ROOT)).replace("\\", "/")
        except ValueError:
            source_display = str(resolved_file)

        now_iso = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        digest_block = ""
        if digest_text:
            clean_digest = re.sub(r"^##\s+Executive Summary.*?\n+", "", digest_text, flags=re.IGNORECASE).strip()
            digest_block = f"## Executive Summary & Timestamped Timeline\n\n{clean_digest}\n\n---\n\n"

        note_content = (
            "---\n"
            f"aliases:\n"
            f"  - Transcript — {resolved_file.stem}\n"
            f"tags:\n"
            f"  - transcript\n"
            f"  - {media_category}\n"
            f"  - media\n"
            f"  - capture\n"
            f"type: transcript\n"
            f"description: \"Verbatim transcript and timeline extracted from {resolved_file.name}.\"\n"
            f"source_file: \"{source_display}\"\n"
            f"media_type: \"{mime_type}\"\n"
            f"file_size_mb: {file_size_mb}\n"
            f"duration: \"{duration_str}\"\n"
            f"transcribed_at: {now_iso}\n"
            f"model: \"{effective_model}\"\n"
            "---\n\n"
            f"# Transcript — {resolved_file.stem}\n\n"
            f"**Source:** `{source_display}` ({file_size_mb} MB)  \n"
            f"**Transcribed:** {now_iso} via `{effective_model}`  \n"
            f"**Duration:** {duration_str}  \n"
            f"**Upload Prep:** {prep_note}\n\n"
            "---\n\n"
            f"{digest_block}"
            "## Verbatim Transcript\n\n"
            f"{raw_transcript}\n"
        )

        if save_to_vault and target_note is not None:
            target_note.write_text(note_content, encoding="utf-8")

        cache_key = _persist_media_capture_cache(
            title=f"Transcript — {resolved_file.stem}",
            content=note_content,
        )

        # ── Phase D: Context-Window-Aware Return Formatting ───────────────────
        # Compact return mode avoids flooding agent context with 50k–150k chars of raw speech.
        if max_inline_chars is not None and len(raw_transcript) > max_inline_chars:
            lines: List[str] = [
                f"### Media Extraction: `{resolved_file.name}`",
                f"- **Duration:** {duration_str} | **Source:** {file_size_mb} MB | **Prep:** {prep_note}",
                f"- **Full Transcript Size:** {len(raw_transcript):,} chars (~{len(raw_transcript) // 4:,} tok) — stored out-of-context.",
            ]
            if auto_visual_reason:
                lines.append(f"- **Note:** {auto_visual_reason}")
            if cache_key:
                short_key = cache_key[len("cache://"):] if cache_key.startswith("cache://") else cache_key
                lines.append(
                    f"- **Cache Key:** `{cache_key}` *(slice via `read_file(\"{cache_key}\", start_line=..., end_line=...)` "
                    f"or splice verbatim via `{{{{cache:{short_key}}}}}`)*"
                )
            if saved_note_rel:
                lines.append(f"- **Saved Note:** `{saved_note_rel}`")
            if digest_text:
                clean_digest = re.sub(r"^##\s+Executive Summary.*?\n+", "", digest_text, flags=re.IGNORECASE).strip()
                lines.append(f"\n## Executive Summary & Timestamped Timeline\n\n{clean_digest}")
            line_index = _build_timestamped_line_index(note_content, max_entries=24)
            lines.append(f"\n## Verbatim Transcript Line Index (`{cache_key or saved_note_rel or 'full'}`)\n\n{line_index}")
            return "\n".join(lines)

        # Full inline return (preserves pure verbatim string when save_to_vault=False and include_digest=False).
        header_parts: List[str] = []
        if include_digest and cache_key:
            short_key = cache_key[len("cache://"):] if cache_key.startswith("cache://") else cache_key
            header_parts.append(f"- **Cache Key:** `{cache_key}` *(embed verbatim via `{{{{cache:{short_key}}}}}`)*")
        if auto_visual_reason:
            header_parts.append(f"- **Note:** {auto_visual_reason}")
        if include_digest and digest_text:
            clean_digest = re.sub(r"^##\s+Executive Summary.*?\n+", "", digest_text, flags=re.IGNORECASE).strip()
            body = (
                (("\n".join(header_parts) + "\n\n") if header_parts else "")
                + f"## Executive Summary & Timestamped Timeline\n\n{clean_digest}\n\n"
                + f"## Verbatim Transcript\n\n{raw_transcript}"
            )
        else:
            body = (("\n".join(header_parts) + "\n\n") if header_parts else "") + raw_transcript

        if saved_note_rel:
            return f"{body}\n\n---\n*Saved full transcript note to `{saved_note_rel}`.*"
        return body

    finally:
        # Always remove temporary local FFmpeg extraction artifacts created for this call.
        for artifact in temp_artifacts:
            if artifact.exists():
                try:
                    artifact.unlink()
                except OSError:
                    pass


# ── Command Line Interface (CLI) Entrypoint ──────────────────────────────────

def main() -> None:
    """CLI entrypoint for standalone media transcription."""
    parser = argparse.ArgumentParser(
        description="Transcribe audio or video files into verbatim text using FFmpeg pre-extraction + Gemini File API."
    )
    parser.add_argument(
        "file_path",
        help="Path to the audio/video file (e.g. 'Vault/0. Inbox/meeting.mp4', 'recording.mkv', or 'latest').",
    )
    parser.add_argument(
        "-o", "--output",
        dest="output_note",
        default=None,
        help="Optional relative path in Vault to save Markdown transcript note (e.g. '0. Inbox/MyTranscript.md').",
    )
    parser.add_argument("--no-timestamps", action="store_true", help="Omit periodic [MM:SS] timestamps.")
    parser.add_argument("--no-save", action="store_true", help="Skip saving the transcript note to the Vault.")
    parser.add_argument("--model", default=None, help="Gemini model override. Defaults to configured gemini_model_low.")
    parser.add_argument("--prompt", default=None, help="Custom prompt instructions for the Gemini transcription model.")
    parser.add_argument("--visuals", action="store_true", help="Upload 1-FPS 720p visual proxy and annotate [Screen: ...] events.")
    parser.add_argument("--tracks", default="mix", help="Audio track selector: 'mix', 'first', '0', '1', or '0,1'.")
    parser.add_argument("--start", default=None, help="Optional clip start time (seconds, MM:SS, or HH:MM:SS).")
    parser.add_argument("--end", default=None, help="Optional clip end time (seconds, MM:SS, or HH:MM:SS).")
    parser.add_argument("--digest", action="store_true", help="Include single-pass executive summary & timeline.")
    parser.add_argument("--compact", action="store_true", help="Return compact digest + line index when transcript >6000 chars.")

    args = parser.parse_args()

    try:
        sys.stderr.write(f"Transcribing media file '{args.file_path}' via Gemini API...\n")
        extra_kwargs = {}
        if args.visuals:
            extra_kwargs["include_visuals"] = True
        if args.tracks != "mix":
            extra_kwargs["audio_tracks"] = args.tracks
        if args.start is not None:
            extra_kwargs["start_time"] = args.start
        if args.end is not None:
            extra_kwargs["end_time"] = args.end
        if args.digest:
            extra_kwargs["include_digest"] = True
        if args.compact:
            extra_kwargs["max_inline_chars"] = 6000

        transcript = transcribe_media_file(
            file_path=args.file_path,
            output_note_path=args.output_note,
            include_timestamps=not args.no_timestamps,
            save_to_vault=not args.no_save,
            model=args.model,
            custom_prompt=args.prompt,
            **extra_kwargs,
        )
        print(transcript)
    except Exception as exc:
        sys.stderr.write(f"Error transcribing media file: {exc}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
