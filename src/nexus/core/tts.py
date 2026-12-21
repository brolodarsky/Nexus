"""
tts.py — Pure-Python OpenAI Cloud Text-to-Speech engine for the Nexus GUI.

Provides:
  1. Deterministic Markdown/Obsidian speech normalization (`clean_markdown_for_speech`).
  2. Fast-start paragraph/sentence chunking (`chunk_speech_text`) so chunk 0 plays quickly
     while subsequent chunks stay well below OpenAI's 4,096-character synthesis limit.
  3. Content-addressed disk caching & persistent JSON manifests under `logs/tts_audio/`
     (automatically TTL-pruned by `nexus.core.cache_gc`) with per-chunk `asyncio.Lock`
     coalescing so concurrent `/audio/` and `/prefetch/` requests pay OpenAI only once.
"""

import asyncio
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from nexus.core.config import EngineSettings
from nexus.core.constants import PROJECT_ROOT
from nexus.core.logger import logger

# Persistent disk cache root under `logs/` (allowlisted in `cache_gc.MANAGED_CACHE_SUBDIRS`)
TTS_AUDIO_DIR: Path = PROJECT_ROOT / "logs" / "tts_audio"

# Supported OpenAI Speech models (`gpt-4o-mini-tts` accepts expressive `instructions:`)
SUPPORTED_TTS_MODELS: tuple[str, ...] = ("gpt-4o-mini-tts", "tts-1", "tts-1-hd")

# Voice IDs supported by legacy `tts-1` / `tts-1-hd` models (used to gracefully fall back from newer voices)
CLASSIC_TTS_VOICES: frozenset[str] = frozenset(
    {"alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer"}
)

# Curated voice presets returned to the GUI voice selector dropdown
TTS_VOICE_CATALOG: tuple[dict[str, str], ...] = (
    {"id": "coral", "label": "Coral", "description": "Warm & clear"},
    {"id": "sage", "label": "Sage", "description": "Calm & steady"},
    {"id": "alloy", "label": "Alloy", "description": "Neutral & balanced"},
    {"id": "ash", "label": "Ash", "description": "Crisp & grounded"},
    {"id": "echo", "label": "Echo", "description": "Smooth & resonant"},
    {"id": "shimmer", "label": "Shimmer", "description": "Bright & expressive"},
    {"id": "verse", "label": "Verse", "description": "Conversational"},
    {"id": "ballad", "label": "Ballad", "description": "Storytelling"},
)

# Strict allowlist derived from `TTS_VOICE_CATALOG` so unknown voice strings fail fast with HTTP 400
VALID_TTS_VOICE_IDS: frozenset[str] = frozenset(v["id"] for v in TTS_VOICE_CATALOG)

# Chunk IDs are 32-char lowercase hex SHA-256 prefixes — eliminates path traversal by construction
CHUNK_ID_RE = re.compile(r"^[0-9a-f]{32}$")

# Chunking thresholds: small first chunk (~1.5s latency to audio) + larger subsequent chunks
DEFAULT_FIRST_CHUNK_MAX_CHARS: int = 700
DEFAULT_CHUNK_MAX_CHARS: int = 1800
# Upper guard on raw input size sent to `POST /api/tts/prepare` (prevents accidental multi-MB uploads)
MAX_PREPARE_INPUT_CHARS: int = 150_000

# Speaking style prompt passed ONLY to `gpt-4o-mini-tts` (legacy `tts-1*` models reject `instructions`)
DEFAULT_TTS_INSTRUCTIONS: str = (
    "Read clearly, naturally, and at a steady, engaging pace as if briefing the listener."
)

# Module-level registry mapping `chunk_id -> asyncio.Lock` so simultaneous `/audio` + `/prefetch` coalesce
_chunk_locks: dict[str, asyncio.Lock] = {}
_MAX_TRACKED_LOCKS = 512

# ── Precompiled Regex Patterns for Speech Normalization ──────────────────────
_FILE_WRAPPER_RE = re.compile(r"^---\s*File:[^\n]*---\r?\n", re.IGNORECASE)
_TOOL_BANNER_RE = re.compile(r"^\[(?:Description|Context):[^\n]*\]\r?\n")
_FRONTMATTER_RE = re.compile(r"^---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_OBSIDIAN_COMMENT_RE = re.compile(r"%%[\s\S]*?%%")
# Matches fenced code blocks (` ```lang ... ``` ` or `~~~lang ... ~~~`), capturing language tag in group 2
_FENCED_CODE_RE = re.compile(r"(```|~~~)[ \t]*([a-zA-Z0-9_-]*)[^\n]*\r?\n[\s\S]*?\1", re.MULTILINE)
_DISPLAY_MATH_RE = re.compile(r"\$\$[\s\S]*?\$\$")
# Matches single-line `$...$` candidates while ignoring escaped `\$` and leading/trailing spaces inside `$`
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\s)([^\n$]+?)(?<!\s)(?<!\\)\$")
_CALLOUT_HEADER_RE = re.compile(r"^\s*>\s*\[!([A-Za-z0-9_-]+)\][+-]?[ \t]*(.*)$")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_WIKILINK_RE = re.compile(r"!?\[\[([^\]]+)\]\]")
_BARE_URL_RE = re.compile(r"https?://[^\s<>)\]]+", re.IGNORECASE)
_ANGLE_LINK_RE = re.compile(r"<(?:https?://[^>\s]+|[^>\s]+@[^>\s]+)>", re.IGNORECASE)
_HTML_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?(?:\s*\|\s*:?-{2,}:?)*\s*\|?\s*$")
_HORIZONTAL_RULE_RE = re.compile(r"^\s*(?:[-*_][ \t]*){3,}$")
_BOX_DRAWING_RE = re.compile(r"[─═━]{3,}")
_HEADING_RE = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*#*$")
_CHECKBOX_DONE_RE = re.compile(r"^\s*[-*+][ \t]+\[[xX]\][ \t]+")
_CHECKBOX_OPEN_RE = re.compile(r"^\s*[-*+][ \t]+\[[ \t]\][ \t]+")
_BULLET_RE = re.compile(r"^\s*[-*+][ \t]+")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_STRIKE_RE = re.compile(r"(\*\*|__|~~)([^\n]+?)\1")
_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*([^*\n]+?)\*(?!\*)")
# `(?<!\w)` / `(?!\w)` ensures `snake_case_identifier` underscores stay intact
_ITALIC_UNDER_RE = re.compile(r"(?<!\w)_([^_\n]+?)_(?!\w)")
_UNESCAPE_RE = re.compile(r"\\([\$*_\[\]#`])")
# Split after sentence punctuation or punctuation+closing quote/paren using fixed-width lookbehinds (stdlib `re` requirement)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=[.!?][\"')\]])\s+")
_MATH_TOKEN_RE = re.compile(r"[\\^_{}=+\-*/<>]|^[a-zA-Z]$")


# ── Configuration & Validation Helpers ───────────────────────────────────────

def resolve_openai_api_key() -> Optional[str]:
    """Return the configured OpenAI API key, reading fresh settings so env/test overrides apply."""
    key = (EngineSettings().openai_api_key or "").strip()
    return key or None


def resolve_tts_model(requested: Optional[str] = None) -> str:
    """Validate and resolve the TTS model identifier (`gpt-4o-mini-tts`, `tts-1`, or `tts-1-hd`)."""
    if requested is not None and requested.strip():
        candidate = requested.strip()
        if candidate not in SUPPORTED_TTS_MODELS:
            supported = ", ".join(SUPPORTED_TTS_MODELS)
            raise ValueError(f"Unsupported TTS model '{candidate}'. Expected one of: {supported}.")
        return candidate

    configured = (EngineSettings().nexus_tts_model or "").strip()
    return configured if configured in SUPPORTED_TTS_MODELS else SUPPORTED_TTS_MODELS[0]


def resolve_tts_voice(requested: Optional[str] = None, model: str = "gpt-4o-mini-tts") -> str:
    """Validate and resolve the TTS voice ID, falling back to `alloy` on legacy `tts-1*` models if needed."""
    if requested is not None and requested.strip():
        candidate = requested.strip().lower()
        if candidate not in VALID_TTS_VOICE_IDS:
            valid = ", ".join(sorted(VALID_TTS_VOICE_IDS))
            raise ValueError(f"Unsupported TTS voice '{candidate}'. Expected one of: {valid}.")
    else:
        configured = (EngineSettings().nexus_tts_voice or "").strip().lower()
        candidate = configured if configured in VALID_TTS_VOICE_IDS else "coral"

    # Legacy `tts-1` / `tts-1-hd` do not support newer expressive voices (`verse`, `ballad`)
    if model.startswith("tts-1") and candidate not in CLASSIC_TTS_VOICES:
        return "alloy"
    return candidate


def get_tts_config_payload() -> dict[str, Any]:
    """Return runtime availability, default model/voice, and voice catalog for `GET /api/tts/config`."""
    default_model = resolve_tts_model()
    default_voice = resolve_tts_voice(model=default_model)
    return {
        "available": bool(resolve_openai_api_key()),
        "model": default_model,
        "default_voice": default_voice,
        "voices": [dict(v) for v in TTS_VOICE_CATALOG],
    }


def validate_chunk_id(chunk_id: str) -> str:
    """Enforce that `chunk_id` is a 32-char lowercase hex digest to prevent path traversal."""
    cleaned = (chunk_id or "").strip().lower()
    if not CHUNK_ID_RE.match(cleaned):
        raise ValueError("Invalid TTS chunk identifier.")
    return cleaned


def compute_chunk_cache_key(text: str, voice: str, model: str) -> str:
    """Compute a deterministic 32-hex SHA-256 cache key over schema version, model, voice, and text."""
    digest = hashlib.sha256(f"v1|{model}|{voice}|{text}".encode("utf-8")).hexdigest()
    return digest[:32]


def get_chunk_audio_path(chunk_id: str, cache_dir: Optional[Path] = None) -> Path:
    """Resolve the cached MP3 path for a validated chunk identifier."""
    safe_id = validate_chunk_id(chunk_id)
    base_dir = Path(cache_dir) if cache_dir is not None else TTS_AUDIO_DIR
    return base_dir / f"{safe_id}.mp3"


def get_chunk_meta_path(chunk_id: str, cache_dir: Optional[Path] = None) -> Path:
    """Resolve the persisted JSON manifest path for a validated chunk identifier."""
    safe_id = validate_chunk_id(chunk_id)
    base_dir = Path(cache_dir) if cache_dir is not None else TTS_AUDIO_DIR
    return base_dir / f"{safe_id}.json"


# ── Markdown / Obsidian Speech Normalization ─────────────────────────────────

def _replace_fenced_code(match: re.Match[str]) -> str:
    """Replace Mermaid diagrams and code blocks with brief spoken placeholders."""
    lang = (match.group(2) or "").strip().lower()
    if lang == "mermaid":
        return "\n\nDiagram omitted.\n\n"
    return "\n\nCode block omitted.\n\n"


def _replace_inline_math(match: re.Match[str]) -> str:
    """Unwrap inline LaTeX math while leaving currency ranges (e.g. `$50 to $100`) untouched."""
    inner = match.group(1)
    # Require a math indicator or single variable letter so prose between two dollar signs isn't stripped
    if not _MATH_TOKEN_RE.search(inner):
        return match.group(0)
    return inner.replace("\\", " ")


def _replace_wikilink(match: re.Match[str]) -> str:
    """Convert Obsidian `[[Target|Alias]]`, `[[Target#Heading]]`, and `[[Target]]` into natural speech."""
    inner = match.group(1).strip()
    if "|" in inner:
        return inner.split("|", 1)[1].strip()
    if "#" in inner:
        target, heading = inner.split("#", 1)
        clean_target = target.strip()
        clean_heading = heading.replace("#", ", ").strip()
        if clean_target and clean_heading:
            return f"{clean_target}, {clean_heading}"
        return clean_heading or clean_target
    return inner


def _normalize_markdown_line(line: str) -> str:
    """Normalize line-level Markdown syntax (callouts, tables, headings, checkboxes, bullets, rules)."""
    if _TABLE_SEP_RE.match(line):
        return ""
    if _HORIZONTAL_RULE_RE.match(line):
        return ""

    # Obsidian callout headers: `> [!WARNING] Heads up` -> `Warning: Heads up.`
    callout_match = _CALLOUT_HEADER_RE.match(line)
    if callout_match:
        callout_type = callout_match.group(1).replace("_", " ").replace("-", " ").capitalize()
        callout_title = callout_match.group(2).strip()
        if callout_title:
            suffix = "" if callout_title[-1] in ".!?:;" else "."
            return f"{callout_type}: {callout_title}{suffix}"
        return f"{callout_type}."

    # Strip leading blockquote markers (`> `) after checking for callout syntax above
    cleaned = re.sub(r"^(?:\s*>\s?)+", "", line)

    # Convert Markdown table rows (lines with leading/trailing pipes or 2+ pipes) into spoken clauses
    stripped = cleaned.strip()
    if stripped.count("|") >= 2 or (stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 2):
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        non_empty = [c for c in cells if c]
        if not non_empty:
            return ""
        joined = ", ".join(non_empty)
        return joined if joined[-1] in ".!?:;" else f"{joined}."

    # Strip Markdown headings (`## Heading`) and ensure a spoken pause at the end
    heading_match = _HEADING_RE.match(stripped)
    if heading_match:
        title = heading_match.group(1).strip()
        if not title:
            return ""
        return title if title[-1] in ".!?:;" else f"{title}."

    # Convert task-list checkboxes and strip unordered bullet markers
    if _CHECKBOX_DONE_RE.match(cleaned):
        cleaned = _CHECKBOX_DONE_RE.sub("Completed: ", cleaned, count=1)
    elif _CHECKBOX_OPEN_RE.match(cleaned):
        cleaned = _CHECKBOX_OPEN_RE.sub("", cleaned, count=1)
    else:
        cleaned = _BULLET_RE.sub("", cleaned, count=1)

    return cleaned


# Signature breakdown:
# - raw_text: str raw Vault note or assistant Markdown content.
# - Returns str: clean plain-text paragraphs ready for TTS chunking and synthesis.
def clean_markdown_for_speech(raw_text: str) -> str:
    """Strip Markdown/Obsidian syntax, frontmatter, code blocks, and URLs into speakable prose."""
    if not raw_text:
        return ""

    # 1. Strip UTF-8 BOM and defensive agent-tool wrapper headers (`--- File: ... ---` + banners)
    text = raw_text.replace("\ufeff", "")
    file_match = _FILE_WRAPPER_RE.match(text)
    if file_match:
        text = text[file_match.end():]
        while _TOOL_BANNER_RE.match(text):
            text = _TOOL_BANNER_RE.sub("", text, count=1)
        text = text.lstrip("\r\n")

    # 2. Strip top-level YAML frontmatter block
    text = _FRONTMATTER_RE.sub("", text, count=1)

    # 3. Strip HTML and Obsidian (`%% ... %%`) comments
    text = _HTML_COMMENT_RE.sub("", text)
    text = _OBSIDIAN_COMMENT_RE.sub("", text)

    # 4. Replace fenced code blocks and Mermaid diagrams with short spoken placeholders
    text = _FENCED_CODE_RE.sub(_replace_fenced_code, text)

    # 5. Replace display math blocks and carefully unwrap inline math without breaking currency
    text = _DISPLAY_MATH_RE.sub("\n\nMath formula omitted.\n\n", text)
    text = _INLINE_MATH_RE.sub(_replace_inline_math, text)

    # 6. Convert Markdown images (`![alt](url)` before `[label](url)`) and links to readable labels
    text = _MD_IMAGE_RE.sub(lambda m: m.group(1).strip(), text)
    text = _MD_LINK_RE.sub(lambda m: m.group(1).strip(), text)

    # 7. Convert Obsidian `[[Wiki-Links]]` and embeds (`![[Note]]`)
    text = _WIKILINK_RE.sub(_replace_wikilink, text)

    # 8. Drop bare URLs and angle-bracketed links/emails, convert `<br>` to newlines, drop remaining HTML tags
    text = _ANGLE_LINK_RE.sub("", text)
    text = _BARE_URL_RE.sub("", text)
    text = _HTML_BR_RE.sub("\n", text)
    text = _HTML_TAG_RE.sub("", text)

    # 9. Strip decorative box-drawing runs (`─────`, `═════`)
    text = _BOX_DRAWING_RE.sub("", text)

    # 10. Normalize line-level structures (callouts, blockquotes, tables, headings, checkboxes, bullets, rules)
    normalized_lines = [_normalize_markdown_line(line) for line in text.splitlines()]
    text = "\n".join(normalized_lines)

    # 11. Strip inline code ticks and emphasis markers while keeping `snake_case` intact
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _BOLD_STRIKE_RE.sub(r"\2", text)
    text = _ITALIC_STAR_RE.sub(r"\1", text)
    text = _ITALIC_UNDER_RE.sub(r"\1", text)

    # 12. Unescape Markdown backslash escapes (`\$`, `\*`, `\_`, `\[`, `\]`, `\#`, `` \` ``)
    text = _UNESCAPE_RE.sub(r"\1", text)

    # 13. Collapse horizontal whitespace and normalize paragraph spacing (`\n\n`)
    paragraphs: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        cleaned_lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in block.splitlines()]
        joined = "\n".join(ln for ln in cleaned_lines if ln)
        if joined:
            paragraphs.append(joined)

    return "\n\n".join(paragraphs).strip()


# ── Fast-Start Chunking ──────────────────────────────────────────────────────

def _split_long_segment(segment: str, limit: int) -> list[str]:
    """Split an oversized paragraph by sentence boundary, falling back to word boundaries if needed."""
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(segment.strip()) if s.strip()]
    if not sentences:
        return []

    pieces: list[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) <= limit:
            if not current:
                current = sentence
            elif len(current) + 1 + len(sentence) <= limit:
                current = f"{current} {sentence}"
            else:
                pieces.append(current)
                current = sentence
            continue

        # Flush accumulated sentences before slicing an unusually long single sentence
        if current:
            pieces.append(current)
            current = ""

        remaining = sentence
        while len(remaining) > limit:
            split_at = remaining.rfind(" ", 0, limit)
            if split_at <= 0:
                # Pathological unbroken token (e.g. base64 string): hard-slice at limit
                pieces.append(remaining[:limit].strip())
                remaining = remaining[limit:].strip()
            else:
                pieces.append(remaining[:split_at].strip())
                remaining = remaining[split_at + 1:].strip()
        if remaining:
            current = remaining

    if current:
        pieces.append(current)
    return [p for p in pieces if p]


# Signature breakdown:
# - cleaned_text: str plain-text paragraphs produced by `clean_markdown_for_speech()`.
# - first_chunk_max_chars: int smaller limit for chunk 0 to minimize time-to-first-audio.
# - max_chars: int ceiling for subsequent chunks (well below OpenAI's 4,096-char API cap).
# - Returns list[str]: ordered, non-empty chunks ready for sequential playback and prefetching.
def chunk_speech_text(
    cleaned_text: str,
    first_chunk_max_chars: int = DEFAULT_FIRST_CHUNK_MAX_CHARS,
    max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
) -> list[str]:
    """Pack paragraphs into fast-start chunk 0 followed by steady-size subsequent chunks."""
    if not cleaned_text or not cleaned_text.strip():
        return []

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned_text.strip()) if p.strip()]
    chunks: list[str] = []
    current = ""

    def active_limit() -> int:
        return first_chunk_max_chars if len(chunks) == 0 else max_chars

    for para in paragraphs:
        limit = active_limit()
        if not current and len(para) <= limit:
            current = para
            continue
        if current and len(current) + 2 + len(para) <= limit:
            current = f"{current}\n\n{para}"
            continue

        # Flush current buffer before adding a paragraph that would overflow `active_limit()`
        if current:
            chunks.append(current)
            current = ""

        # Re-evaluate limit now that chunk 0 may have just been flushed
        limit = active_limit()
        if len(para) <= limit:
            current = para
        else:
            split_parts = _split_long_segment(para, limit)
            for idx, part in enumerate(split_parts):
                if idx < len(split_parts) - 1:
                    chunks.append(part)
                else:
                    current = part

    if current:
        chunks.append(current)
    return [c for c in chunks if c]


# ── Disk Cache, Manifest Persistence & Async Synthesis ───────────────────────

def _atomic_write_bytes(target_path: Path, payload: bytes) -> None:
    """Write bytes via a PID/UUID sibling temp file and `os.replace` so concurrent readers never see half-files."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f"{target_path.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_bytes(payload)
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _get_chunk_lock(chunk_id: str) -> asyncio.Lock:
    """Return a per-`chunk_id` `asyncio.Lock`, pruning unlocked idle entries if the map grows large."""
    lock = _chunk_locks.get(chunk_id)
    if lock is not None:
        return lock

    if len(_chunk_locks) >= _MAX_TRACKED_LOCKS:
        idle_keys = [k for k, v in _chunk_locks.items() if not v.locked()]
        for key in idle_keys[: _MAX_TRACKED_LOCKS // 2]:
            _chunk_locks.pop(key, None)

    new_lock = asyncio.Lock()
    _chunk_locks[chunk_id] = new_lock
    return new_lock


# Signature breakdown:
# - raw_text: str raw Markdown note or agent message content.
# - voice: Optional[str] requested voice preset (defaults to `EngineSettings.nexus_tts_voice`).
# - model: Optional[str] requested OpenAI TTS model (defaults to `EngineSettings.nexus_tts_model`).
# - cache_dir: Optional[Path] override used by unit tests (defaults to `logs/tts_audio/`).
# - Returns dict[str, Any]: chunk plan with metadata, cache hits, duration estimate, and audio URLs.
def prepare_tts_chunks(
    raw_text: str,
    voice: Optional[str] = None,
    model: Optional[str] = None,
    cache_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Normalize Markdown, chunk text, persist JSON manifests to disk, and return playback metadata."""
    resolved_model = resolve_tts_model(model)
    resolved_voice = resolve_tts_voice(voice, model=resolved_model)
    cleaned = clean_markdown_for_speech(raw_text)
    raw_chunks = chunk_speech_text(cleaned)

    base_dir = Path(cache_dir) if cache_dir is not None else TTS_AUDIO_DIR
    chunks_payload: list[dict[str, Any]] = []
    total_chars = 0

    for idx, chunk_text in enumerate(raw_chunks):
        chunk_id = compute_chunk_cache_key(chunk_text, resolved_voice, resolved_model)
        meta_path = get_chunk_meta_path(chunk_id, cache_dir=base_dir)
        audio_path = get_chunk_audio_path(chunk_id, cache_dir=base_dir)

        # Persist manifest atomically so audio synthesis works cleanly even across `uvicorn --reload` restarts
        if not meta_path.is_file():
            manifest = {
                "chunk_id": chunk_id,
                "text": chunk_text,
                "voice": resolved_voice,
                "model": resolved_model,
            }
            _atomic_write_bytes(meta_path, json.dumps(manifest, ensure_ascii=False).encode("utf-8"))

        is_cached = audio_path.is_file() and audio_path.stat().st_size > 0
        preview = chunk_text[:90].replace("\n", " ").strip()
        if len(chunk_text) > 90:
            preview = f"{preview}..."

        total_chars += len(chunk_text)
        chunks_payload.append(
            {
                "index": idx,
                "chunk_id": chunk_id,
                "text_preview": preview,
                "char_count": len(chunk_text),
                "cached": is_cached,
                "audio_url": f"/api/tts/audio/{chunk_id}",
            }
        )

    estimated_seconds = max(1, round(total_chars / 15)) if total_chars > 0 else 0
    return {
        "voice": resolved_voice,
        "model": resolved_model,
        "total_chars": total_chars,
        "estimated_seconds": estimated_seconds,
        "chunks": chunks_payload,
    }


def _touch_mtime(path: Path) -> None:
    """Refresh file mtime on cache hit so `cache_gc` treats actively replayed chunks as fresh."""
    try:
        os.utime(path, None)
    except OSError:
        pass


# Signature breakdown:
# - chunk_id: str 32-char lowercase hex digest produced by `prepare_tts_chunks()`.
# - cache_dir: Optional[Path] override for tests (defaults to `logs/tts_audio/`).
# - client: Optional[Any] injectable `AsyncOpenAI`-compatible mock for deterministic tests.
# - Returns tuple[Path, bool]: `(mp3_path, was_cached)` where `was_cached=True` skips OpenAI billing.
async def synthesize_chunk_audio(
    chunk_id: str,
    cache_dir: Optional[Path] = None,
    client: Optional[Any] = None,
) -> tuple[Path, bool]:
    """Return a cached MP3 chunk or synthesize it via OpenAI Audio Speech with per-chunk locking."""
    safe_id = validate_chunk_id(chunk_id)
    base_dir = Path(cache_dir) if cache_dir is not None else TTS_AUDIO_DIR
    audio_path = get_chunk_audio_path(safe_id, cache_dir=base_dir)
    meta_path = get_chunk_meta_path(safe_id, cache_dir=base_dir)

    # Fast path: serve existing non-empty MP3 without acquiring the lock or contacting OpenAI
    if audio_path.is_file() and audio_path.stat().st_size > 0:
        _touch_mtime(audio_path)
        return audio_path, True

    lock = _get_chunk_lock(safe_id)
    # `async with lock`: serializes concurrent `/audio/{id}` and `/prefetch/{id}` calls for the same chunk
    async with lock:
        # Double-check after waiting on the lock in case a sibling coroutine just populated the cache
        if audio_path.is_file() and audio_path.stat().st_size > 0:
            _touch_mtime(audio_path)
            return audio_path, True

        if not meta_path.is_file():
            raise FileNotFoundError(f"TTS chunk manifest not found for '{safe_id}'.")

        manifest = json.loads(meta_path.read_text(encoding="utf-8"))
        text = str(manifest.get("text") or "").strip()
        model = resolve_tts_model(manifest.get("model"))
        voice = resolve_tts_voice(manifest.get("voice"), model=model)
        if not text:
            raise ValueError("TTS chunk manifest contains no speakable text.")

        owns_client = client is None
        if owns_client:
            api_key = resolve_openai_api_key()
            if not api_key:
                raise RuntimeError("OPENAI_API_KEY is not configured for cloud TTS synthesis.")
            from openai import AsyncOpenAI

            active_client = AsyncOpenAI(api_key=api_key, timeout=60.0)
        else:
            active_client = client

        try:
            create_kwargs: dict[str, Any] = {
                "model": model,
                "voice": voice,
                "input": text,
                "response_format": "mp3",
                "speed": 1.0,
            }
            # Only `gpt-4o-mini-tts` accepts style `instructions`; `tts-1`/`tts-1-hd` reject the field
            if model.startswith("gpt-4o-mini-tts"):
                create_kwargs["instructions"] = DEFAULT_TTS_INSTRUCTIONS

            # `await` yields to the event loop while OpenAI generates the MP3 stream
            response = await active_client.audio.speech.create(**create_kwargs)
            audio_bytes = await response.aread()
            if not audio_bytes:
                raise RuntimeError("OpenAI TTS returned empty audio payload.")

            _atomic_write_bytes(audio_path, audio_bytes)
            _touch_mtime(meta_path)
            logger.info(
                f"Synthesized TTS chunk {safe_id[:8]} ({len(text)} chars, {len(audio_bytes)} bytes, "
                f"model={model}, voice={voice})."
            )
            return audio_path, False
        finally:
            if owns_client:
                try:
                    await active_client.close()
                except Exception:
                    pass
