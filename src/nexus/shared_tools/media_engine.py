"""
media_engine.py — Modular FFmpeg media probing, `<20 MB` dynamic audio extraction, and 1-FPS visual proxy builder.

Uses `imageio-ffmpeg` (bundled static FFmpeg inside `.venv`, zero global PATH setup) to handle
OBS `.mkv`/`.mp4` recordings, multi-track audio mixing, dynamic bitrate solving, auto-segmentation
for marathon recordings, silence trimming, and compact 1-FPS 720p visual proxies for multimodal LLMs.

Standing design & safety invariants:
- Pure-Python data/subprocess module (no LangChain `@tool` decorators here; wrappers live in `shared.py`).
- Default ephemeral output root is gitignored `logs/media_audio/`, pruned by `nexus.core.cache_gc`.
- Rejects symlinks, `.secrets/` paths, `.env*` files, `0`-byte files, and in-place source overwrites.
- Writes single-file outputs via atomic `.tmp.<ext>` + `os.replace()` so aborted runs never leave partial files.

Usage:
    python -m nexus.shared_tools.media_engine --list-obs [--limit 10] [--json]
    python -m nexus.shared_tools.media_engine --probe <file|latest> [--json]
    python -m nexus.shared_tools.media_engine <file|latest> [-f ogg|mp3|m4a|wav|flac|copy] \
        [--max-mb 19] [--tracks mix|0|1|0,1] [--start MM:SS] [--end MM:SS] [--trim-silence] [-o out_path] [--json]
"""

import argparse
import datetime
import hashlib
import json
import math
import mimetypes
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import imageio_ffmpeg

from nexus.core.constants import PROJECT_ROOT, VAULT_PATH


# ── Paths, Defaults & Format Registries ──────────────────────────────────────

# Gitignored staging directory managed by `nexus.core.cache_gc` (14-day default TTL).
MEDIA_AUDIO_DIR: Path = PROJECT_ROOT / "logs" / "media_audio"
# Conservative `<20 MB` cap leaving headroom for multipart HTTP, Telegram, and inline agent file limits.
DEFAULT_MAX_SIZE_MB: float = 19.0
# Reserve 8% headroom for container headers, VBR encoder overshoot, and page framing.
_CONTAINER_SAFETY_FACTOR: float = 0.92
# Alias tokens that resolve dynamically to the newest non-empty video file in `~/Videos`.
_LATEST_OBS_ALIASES = frozenset({"latest", "latest_obs", "obs:latest"})

# Audio container mappings: file extension -> standard IANA media MIME type.
SUPPORTED_AUDIO_EXTENSIONS: Dict[str, str] = {
    ".mp3": "audio/mp3",
    ".wav": "audio/wav",
    ".m4a": "audio/m4a",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".webm": "audio/webm",
    ".wma": "audio/x-ms-wma",
}

# Video container mappings: file extension -> standard IANA video MIME type.
SUPPORTED_VIDEO_EXTENSIONS: Dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".webm": "video/webm",
    ".wmv": "video/x-ms-wmv",
    ".flv": "video/x-flv",
    ".3gp": "video/3gpp",
    ".ts": "video/mp2t",
}


# Signature breakdown:
# - CodecSpec: Immutable dataclass bundling one output format's extension, MIME type, FFmpeg arg builder,
#   speech sample rate, preferred speech bitrate, and minimum intelligible speech floor.
# - encoder_args: Callable taking `(bitrate_kbps, speech_optimized, sample_rate, channels)` -> `list[str]`.
@dataclass(frozen=True)
class CodecSpec:
    extension: str
    mime_type: str
    encoder_args: Callable[[Optional[int], bool, Optional[int], Optional[int]], List[str]]
    speech_sample_rate: Optional[int]
    preferred_kbps: Optional[int]
    min_kbps: Optional[int]
    lossless: bool = False


def _opus_args(
    bitrate_kbps: Optional[int],
    speech_optimized: bool,
    _sample_rate: Optional[int],
    _channels: Optional[int],
) -> List[str]:
    # `-application voip` tunes Opus's hybrid SILK/CELT encoder specifically for human speech clarity at low bitrates.
    args = ["-c:a", "libopus", "-application", "voip" if speech_optimized else "audio", "-vbr", "on"]
    if bitrate_kbps:
        args.extend(["-b:a", f"{bitrate_kbps}k"])
    return args


def _mp3_args(
    bitrate_kbps: Optional[int],
    _speech_optimized: bool,
    _sample_rate: Optional[int],
    _channels: Optional[int],
) -> List[str]:
    args = ["-c:a", "libmp3lame"]
    if bitrate_kbps:
        args.extend(["-b:a", f"{bitrate_kbps}k"])
    return args


def _m4a_args(
    bitrate_kbps: Optional[int],
    _speech_optimized: bool,
    _sample_rate: Optional[int],
    _channels: Optional[int],
) -> List[str]:
    # `+faststart` moves the MP4 `moov` atom to the start of the file for instant streaming/upload parsing.
    args = ["-c:a", "aac", "-movflags", "+faststart"]
    if bitrate_kbps:
        args.extend(["-b:a", f"{bitrate_kbps}k"])
    return args


def _wav_args(
    _bitrate_kbps: Optional[int],
    _speech_optimized: bool,
    _sample_rate: Optional[int],
    _channels: Optional[int],
) -> List[str]:
    return ["-c:a", "pcm_s16le"]


def _flac_args(
    _bitrate_kbps: Optional[int],
    _speech_optimized: bool,
    _sample_rate: Optional[int],
    _channels: Optional[int],
) -> List[str]:
    return ["-c:a", "flac", "-compression_level", "8"]


def _copy_args(
    _bitrate_kbps: Optional[int],
    _speech_optimized: bool,
    _sample_rate: Optional[int],
    _channels: Optional[int],
) -> List[str]:
    return ["-c:a", "copy"]


OUTPUT_AUDIO_FORMATS: Dict[str, CodecSpec] = {
    "ogg": CodecSpec(".ogg", "audio/ogg", _opus_args, speech_sample_rate=16000, preferred_kbps=32, min_kbps=14),
    "opus": CodecSpec(".opus", "audio/opus", _opus_args, speech_sample_rate=16000, preferred_kbps=32, min_kbps=14),
    "mp3": CodecSpec(".mp3", "audio/mp3", _mp3_args, speech_sample_rate=24000, preferred_kbps=48, min_kbps=24),
    "m4a": CodecSpec(".m4a", "audio/m4a", _m4a_args, speech_sample_rate=24000, preferred_kbps=48, min_kbps=24),
    "wav": CodecSpec(".wav", "audio/wav", _wav_args, speech_sample_rate=16000, preferred_kbps=None, min_kbps=None, lossless=True),
    "flac": CodecSpec(".flac", "audio/flac", _flac_args, speech_sample_rate=16000, preferred_kbps=None, min_kbps=None, lossless=True),
    "copy": CodecSpec(".mka", "audio/x-matroska", _copy_args, speech_sample_rate=None, preferred_kbps=None, min_kbps=None, lossless=True),
}


# ── Probe & Encoding Plan Dataclasses ────────────────────────────────────────

@dataclass
class VideoStreamInfo:
    global_index: int
    codec: str
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None


@dataclass
class AudioStreamInfo:
    # `stream_ordinal` is the 0-based index among *audio* streams (used by FFmpeg `-map 0:a:<ordinal>`).
    stream_ordinal: int
    global_index: int
    codec: str
    sample_rate: Optional[int] = None
    channels: Optional[int] = None
    layout: Optional[str] = None
    language: Optional[str] = None
    title: Optional[str] = None


@dataclass
class MediaProbe:
    path: str
    size_bytes: int
    size_mb: float
    duration_seconds: Optional[float]
    container_valid: bool
    video_streams: List[VideoStreamInfo] = field(default_factory=list)
    audio_streams: List[AudioStreamInfo] = field(default_factory=list)
    raw_stderr: str = ""

    def to_dict(self, include_raw_stderr: bool = False) -> Dict[str, Any]:
        data = asdict(self)
        data["duration_human"] = format_timestamp_hms(self.duration_seconds) if self.duration_seconds is not None else "Unknown"
        if not include_raw_stderr:
            data.pop("raw_stderr", None)
        return data


@dataclass
class AudioEncodingPlan:
    output_format: str
    target_kbps: Optional[int]
    sample_rate: Optional[int]
    channels: Optional[int]
    requires_split: bool
    segment_seconds: Optional[float]
    estimated_total_mb: Optional[float]
    estimated_segments: int


# ── FFmpeg Binary & Timestamp Helpers ────────────────────────────────────────

def get_ffmpeg_executable() -> str:
    """Return the path to the static FFmpeg binary bundled inside `.venv` by `imageio-ffmpeg`."""
    return imageio_ffmpeg.get_ffmpeg_exe()


# Signature breakdown:
# - value: Optional numeric seconds (`90`, `90.5`) or timestamp string (`"1:30"`, `"01:02:03.5"`).
# - Returns Optional[float]: non-negative seconds, or `None` when input is blank/`None`.
def parse_timestamp_seconds(value: Union[str, int, float, None]) -> Optional[float]:
    """Parse seconds or `MM:SS` / `HH:MM:SS(.ms)` strings into float seconds."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid timestamp value: {value!r}")
    if isinstance(value, (int, float)):
        secs = float(value)
        if secs < 0 or not math.isfinite(secs):
            raise ValueError(f"Timestamp must be a finite non-negative number: {value!r}")
        return secs

    raw = str(value).strip()
    if not raw:
        return None
    if ":" not in raw:
        try:
            secs = float(raw)
        except ValueError as exc:
            raise ValueError(f"Invalid timestamp '{value}'. Use seconds, MM:SS, or HH:MM:SS.") from exc
        if secs < 0 or not math.isfinite(secs):
            raise ValueError(f"Timestamp must be non-negative: '{value}'")
        return secs

    parts = raw.split(":")
    if len(parts) not in (2, 3):
        raise ValueError(f"Invalid timestamp '{value}'. Use seconds, MM:SS, or HH:MM:SS.")
    try:
        nums = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp '{value}'. Use seconds, MM:SS, or HH:MM:SS.") from exc
    if any(n < 0 or not math.isfinite(n) for n in nums):
        raise ValueError(f"Timestamp components must be non-negative: '{value}'")
    if len(nums) == 2:
        return nums[0] * 60.0 + nums[1]
    return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]


def format_timestamp_hms(seconds: float) -> str:
    """Format seconds into compact `MM:SS` (under 1h) or `HH:MM:SS` (1h+) strings."""
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _short_stem_hash(path: Path) -> str:
    """Return an 8-char SHA-256 prefix so distinct files with identical stems never collide in `logs/media_audio/`."""
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:8]


def _is_sensitive_path(path: Path) -> bool:
    """Block secrets and `.env*` files so media tools can never inspect or upload credentials."""
    lower_parts = [p.lower() for p in path.parts]
    if ".secrets" in lower_parts:
        return True
    name_lower = path.name.lower()
    if name_lower == ".env" or name_lower.startswith(".env."):
        return True
    return False


# ── Recording Discovery & Unified Path Resolution ────────────────────────────

# Signature breakdown:
# - directory: Optional folder override (defaults to `Path.home() / "Videos"`).
# - limit: Maximum number of entries to return, newest `mtime` first.
# - include_audio: When True, include audio files alongside video recordings.
# - Returns list[dict[str, Any]]: metadata dicts (`name`, `path`, `size_mb`, `modified_at`, `extension`).
def list_recent_recordings(
    directory: Optional[Union[str, Path]] = None,
    limit: int = 10,
    include_audio: bool = False,
) -> List[Dict[str, Any]]:
    """List newest top-level recordings in `~/Videos` (non-recursive so nested movie/backup folders stay excluded)."""
    target_dir = Path(directory).expanduser() if directory is not None else (Path.home() / "Videos")
    if not target_dir.exists() or not target_dir.is_dir():
        return []

    allowed_exts = set(SUPPORTED_VIDEO_EXTENSIONS.keys())
    if include_audio:
        allowed_exts.update(SUPPORTED_AUDIO_EXTENSIONS.keys())

    entries: List[Tuple[float, Dict[str, Any]]] = []
    for item in target_dir.iterdir():
        try:
            # Skip subdirectories, symlinks, 0-byte files, and sensitive filenames.
            if item.is_symlink() or not item.is_file() or _is_sensitive_path(item):
                continue
            ext = item.suffix.lower()
            if ext not in allowed_exts:
                continue
            st = item.stat()
            if st.st_size <= 0:
                continue
        except OSError:
            continue

        entries.append(
            (
                st.st_mtime,
                {
                    "name": item.name,
                    "path": str(item.resolve()),
                    "size_mb": round(st.st_size / (1024 * 1024), 2),
                    "modified_at": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "extension": ext,
                },
            )
        )

    entries.sort(key=lambda pair: pair[0], reverse=True)
    safe_limit = max(1, int(limit))
    return [record for _, record in entries[:safe_limit]]


# Signature breakdown:
# - file_path: Raw user/agent input path, filename, or `"latest"` / `"latest_obs"` / `"obs:latest"`.
# - Returns Tuple[Path, str, str]: `(resolved_absolute_path, mime_type, media_category: "audio" | "video")`.
def resolve_media_file(file_path: Union[str, Path]) -> Tuple[Path, str, str]:
    """Resolve an audio or video file against Project Root, Vault, `MEDIA_AUDIO_DIR`, `~/Videos`, and `~/Downloads`.

    Checks existence in order:
      0. `"latest"` / `"latest_obs"` / `"obs:latest"` -> newest non-empty video in top-level `~/Videos`.
      1. Direct absolute path or relative to `PROJECT_ROOT`.
      2. Relative to `VAULT_PATH`.
      3. Relative to `VAULT_PATH / "0. Inbox"`.
      4. Relative to `MEDIA_AUDIO_DIR` (`logs/media_audio/`).
      5. For non-absolute inputs: `Path.home() / "Videos"` and `Path.home() / "Downloads"`.
    """
    raw_str = str(file_path or "").strip()
    if not raw_str:
        raise ValueError("Media file path cannot be empty.")

    if raw_str.lower() in _LATEST_OBS_ALIASES:
        recent = list_recent_recordings(limit=1, include_audio=False)
        if not recent:
            raise FileNotFoundError(
                f"No video recordings found in '{Path.home() / 'Videos'}' for '{raw_str}'."
            )
        raw_path = Path(recent[0]["path"])
    else:
        raw_path = Path(raw_str).expanduser()

    if raw_path.is_absolute():
        candidates = [raw_path]
    else:
        candidates = [
            (PROJECT_ROOT / raw_path),
            (VAULT_PATH / raw_path),
            (VAULT_PATH / "0. Inbox" / raw_path),
            (MEDIA_AUDIO_DIR / raw_path),
            (Path.home() / "Videos" / raw_path),
            (Path.home() / "Downloads" / raw_path),
        ]

    target: Optional[Path] = None
    for cand in candidates:
        try:
            # Inspect symlink status *before* calling `.resolve()` so symlink escapes are rejected explicitly.
            if cand.exists() and cand.is_symlink():
                raise ValueError(f"Refusing to read symlink media path: '{cand}'")
            if cand.exists() and cand.is_file():
                resolved_cand = cand.resolve()
                if _is_sensitive_path(resolved_cand):
                    raise ValueError(f"Refusing to read sensitive path as media: '{resolved_cand.name}'")
                target = resolved_cand
                break
        except ValueError:
            raise
        except OSError:
            continue

    if target is None:
        raise FileNotFoundError(
            f"Media file not found: '{file_path}'. Checked working directory, Vault root, "
            "'Vault/0. Inbox/', 'logs/media_audio/', '~/Videos', and '~/Downloads'."
        )

    size_bytes = target.stat().st_size
    if size_bytes == 0:
        raise ValueError(f"Media file is empty (0 bytes): '{target}'")

    ext = target.suffix.lower()
    if ext in SUPPORTED_AUDIO_EXTENSIONS:
        return target, SUPPORTED_AUDIO_EXTENSIONS[ext], "audio"
    if ext in SUPPORTED_VIDEO_EXTENSIONS:
        return target, SUPPORTED_VIDEO_EXTENSIONS[ext], "video"

    guessed_type, _ = mimetypes.guess_type(str(target))
    if guessed_type:
        if guessed_type.startswith("audio/"):
            return target, guessed_type, "audio"
        if guessed_type.startswith("video/"):
            return target, guessed_type, "video"

    raise ValueError(
        f"Unsupported media format '{ext}' for file '{target.name}'. "
        f"Supported audio: {list(SUPPORTED_AUDIO_EXTENSIONS.keys())}; "
        f"Supported video: {list(SUPPORTED_VIDEO_EXTENSIONS.keys())}."
    )


# ── Zero-`ffprobe` Container & Multi-Track Prober ────────────────────────────

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_STREAM_RE = re.compile(r"^\s*Stream\s+#\d+:(\d+)(?:\[[^\]]*\])?(?:\(([^)]*)\))?:\s*(Video|Audio):\s*(.+)$")
_RESOLUTION_RE = re.compile(r"\b(\d{2,5})x(\d{2,5})\b")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps\b")
_SAMPLE_RATE_RE = re.compile(r"(\d+)\s*Hz\b")
_TITLE_META_RE = re.compile(r"^\s*title\s*:\s*(.+)$", re.IGNORECASE)
_INVALID_CONTAINER_TOKENS = (
    "invalid data found when processing input",
    "moov atom not found",
    "ebml header parsing failed",
    "could not find codec parameters",
    "error opening input",
)


def _infer_channels(detail: str) -> Tuple[Optional[int], Optional[str]]:
    """Parse channel count and layout token (`mono`, `stereo`, `5.1`, etc.) from an FFmpeg audio stream line."""
    low = detail.lower()
    if "mono" in low:
        return 1, "mono"
    if "stereo" in low:
        return 2, "stereo"
    ch_match = re.search(r"\b(\d+(?:\.\d+)?)\s*channels?\b", low)
    if ch_match:
        return int(float(ch_match.group(1))), ch_match.group(0)
    surr_match = re.search(r"\b(quad|2\.1|5\.0|5\.1|6\.1|7\.1)(?:\([^)]*\))?\b", low)
    if surr_match:
        layout = surr_match.group(1)
        mapping = {"quad": 4, "2.1": 3, "5.0": 5, "5.1": 6, "6.1": 7, "7.1": 8}
        return mapping.get(layout), layout
    return None, None


# Signature breakdown:
# - file_path: Media file path or `"latest"` OBS alias.
# - timeout_sec: Subprocess timeout protecting callers against hung/corrupted inputs.
# - Returns MediaProbe: parsed duration, validity flag, video streams, and 0-based audio streams.
def probe_media(file_path: Union[str, Path], timeout_sec: int = 15) -> MediaProbe:
    """Inspect a media container via `ffmpeg -i` stderr (zero `ffprobe` binary required)."""
    resolved, _mime, _category = resolve_media_file(file_path)
    st = resolved.stat()
    size_mb = round(st.st_size / (1024 * 1024), 2)

    cmd = [get_ffmpeg_executable(), "-hide_banner", "-nostdin", "-i", str(resolved)]
    # `ffmpeg -i <file>` with no output always exits non-zero (1); container info lives on stderr.
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
        check=False,
    )
    stderr_text = proc.stderr or ""
    stderr_low = stderr_text.lower()

    duration_sec: Optional[float] = None
    dur_match = _DURATION_RE.search(stderr_text)
    if dur_match:
        hrs, mins, secs = int(dur_match.group(1)), int(dur_match.group(2)), float(dur_match.group(3))
        duration_sec = hrs * 3600.0 + mins * 60.0 + secs

    video_streams: List[VideoStreamInfo] = []
    audio_streams: List[AudioStreamInfo] = []
    last_audio: Optional[AudioStreamInfo] = None
    in_metadata = False

    for line in stderr_text.splitlines():
        stream_match = _STREAM_RE.match(line)
        if stream_match:
            global_idx = int(stream_match.group(1))
            lang = (stream_match.group(2) or "").strip() or None
            kind = stream_match.group(3)
            detail = stream_match.group(4).strip()
            codec = detail.split(",", 1)[0].split(" ", 1)[0].strip()
            in_metadata = False
            last_audio = None

            if kind == "Video":
                res_match = _RESOLUTION_RE.search(detail)
                fps_match = _FPS_RE.search(detail)
                video_streams.append(
                    VideoStreamInfo(
                        global_index=global_idx,
                        codec=codec,
                        width=int(res_match.group(1)) if res_match else None,
                        height=int(res_match.group(2)) if res_match else None,
                        fps=float(fps_match.group(1)) if fps_match else None,
                    )
                )
            else:
                sr_match = _SAMPLE_RATE_RE.search(detail)
                channels, layout = _infer_channels(detail)
                audio_info = AudioStreamInfo(
                    stream_ordinal=len(audio_streams),
                    global_index=global_idx,
                    codec=codec,
                    sample_rate=int(sr_match.group(1)) if sr_match else None,
                    channels=channels,
                    layout=layout,
                    language=lang,
                )
                audio_streams.append(audio_info)
                last_audio = audio_info
            continue

        if last_audio is not None:
            if line.strip().lower() == "metadata:":
                in_metadata = True
                continue
            if in_metadata:
                title_match = _TITLE_META_RE.match(line)
                if title_match:
                    last_audio.title = title_match.group(1).strip()
                    continue
                if not line.startswith("        "):
                    in_metadata = False

    has_invalid_err = any(tok in stderr_low for tok in _INVALID_CONTAINER_TOKENS)
    container_valid = bool((video_streams or audio_streams) and not has_invalid_err)

    return MediaProbe(
        path=str(resolved),
        size_bytes=st.st_size,
        size_mb=size_mb,
        duration_seconds=duration_sec,
        container_valid=container_valid,
        video_streams=video_streams,
        audio_streams=audio_streams,
        raw_stderr=stderr_text,
    )


# ── Dynamic `<20 MB` Bitrate & Auto-Segmentation Solver ─────────────────────

def _normalize_format(output_format: str) -> str:
    fmt = (output_format or "ogg").strip().lower().lstrip(".")
    if fmt not in OUTPUT_AUDIO_FORMATS:
        raise ValueError(
            f"Unsupported output audio format '{output_format}'. "
            f"Choose one of: {list(OUTPUT_AUDIO_FORMATS.keys())}."
        )
    return fmt


# Signature breakdown:
# - duration_seconds: Effective output duration after any `start_time`/`end_time` clip (`None` if unknown).
# - output_format: Target codec key (`ogg`, `opus`, `mp3`, `m4a`, `wav`, `flac`, `copy`).
# - max_size_mb: Maximum byte budget per output file (`None` or `<= 0` disables size clamping).
# - speech_optimized: When True, targets mono voice-band sample rate & bitrate for maximum clarity per KB.
# - requested_bitrate_kbps: Optional explicit bitrate override (clamped down only if `max_size_mb` requires it).
# - auto_split: When True, segments ultra-long recordings rather than squeezing below intelligible speech floors.
# - Returns AudioEncodingPlan: deterministic bitrate/channel/sample-rate/segmentation plan.
def compute_audio_encoding_plan(
    duration_seconds: Optional[float],
    output_format: str = "ogg",
    max_size_mb: Optional[float] = DEFAULT_MAX_SIZE_MB,
    speech_optimized: bool = True,
    requested_bitrate_kbps: Optional[int] = None,
    auto_split: bool = True,
) -> AudioEncodingPlan:
    """Compute a deterministic bitrate and optional segment plan guaranteeing each output stays `< max_size_mb`."""
    fmt = _normalize_format(output_format)
    spec = OUTPUT_AUDIO_FORMATS[fmt]
    cap_mb = float(max_size_mb) if (max_size_mb is not None and max_size_mb > 0) else None

    if fmt == "copy":
        return AudioEncodingPlan(
            output_format=fmt,
            target_kbps=None,
            sample_rate=None,
            channels=None,
            requires_split=False,
            segment_seconds=None,
            estimated_total_mb=None,
            estimated_segments=1,
        )

    channels = 1 if speech_optimized else None
    sample_rate = spec.speech_sample_rate if speech_optimized else None

    # Lossless PCM WAV / FLAC: estimate byte rate directly (16 kHz mono 16-bit PCM = 256 kbps).
    if spec.lossless:
        est_kbps = 256 if (fmt == "wav" and speech_optimized) else (1411 if fmt == "wav" else 160)
        est_total_mb = (
            (duration_seconds * est_kbps * 1000.0 / 8.0) / (1024.0 * 1024.0)
            if duration_seconds is not None and duration_seconds > 0
            else None
        )
        if cap_mb is not None and duration_seconds and est_total_mb and est_total_mb > cap_mb * _CONTAINER_SAFETY_FACTOR:
            if not auto_split:
                raise ValueError(
                    f"Estimated {fmt.upper()} output ({est_total_mb:.1f} MB) exceeds {cap_mb:.1f} MB cap. "
                    "Use `output_format='ogg'`/`'mp3'` or set `auto_split=True`."
                )
            seg_sec = max(30.0, (cap_mb * 1024.0 * 1024.0 * 8.0 * _CONTAINER_SAFETY_FACTOR) / (est_kbps * 1000.0))
            est_segments = max(2, int(math.ceil(duration_seconds / seg_sec)))
            return AudioEncodingPlan(
                output_format=fmt,
                target_kbps=None,
                sample_rate=sample_rate,
                channels=channels,
                requires_split=True,
                segment_seconds=round(seg_sec, 1),
                estimated_total_mb=round(est_total_mb, 2),
                estimated_segments=est_segments,
            )
        return AudioEncodingPlan(
            output_format=fmt,
            target_kbps=None,
            sample_rate=sample_rate,
            channels=channels,
            requires_split=False,
            segment_seconds=None,
            estimated_total_mb=round(est_total_mb, 2) if est_total_mb is not None else None,
            estimated_segments=1,
        )

    # Lossy codecs (`ogg`/`opus`, `mp3`, `m4a`): dynamically solve kbps against `max_size_mb`.
    assert spec.preferred_kbps is not None and spec.min_kbps is not None
    preferred = int(requested_bitrate_kbps) if requested_bitrate_kbps else (
        spec.preferred_kbps if speech_optimized else max(spec.preferred_kbps * 2, 96)
    )

    if cap_mb is None or duration_seconds is None or duration_seconds <= 0:
        est_mb = (
            round((duration_seconds * preferred * 1000.0 / 8.0) / (1024.0 * 1024.0), 2)
            if duration_seconds and duration_seconds > 0
            else None
        )
        return AudioEncodingPlan(
            output_format=fmt,
            target_kbps=preferred,
            sample_rate=sample_rate,
            channels=channels,
            requires_split=False,
            segment_seconds=None,
            estimated_total_mb=est_mb,
            estimated_segments=1,
        )

    budget_bits = cap_mb * 1024.0 * 1024.0 * 8.0 * _CONTAINER_SAFETY_FACTOR
    budget_kbps = int(budget_bits / (duration_seconds * 1000.0))

    if budget_kbps >= spec.min_kbps:
        target_kbps = min(preferred, budget_kbps)
        est_mb = round((duration_seconds * target_kbps * 1000.0 / 8.0) / (1024.0 * 1024.0), 2)
        return AudioEncodingPlan(
            output_format=fmt,
            target_kbps=target_kbps,
            sample_rate=sample_rate,
            channels=channels,
            requires_split=False,
            segment_seconds=None,
            estimated_total_mb=est_mb,
            estimated_segments=1,
        )

    # Below intelligible speech floor -> split cleanly into `< max_size_mb` segments at preferred quality.
    if not auto_split:
        raise ValueError(
            f"Recording duration ({format_timestamp_hms(duration_seconds)}) cannot fit inside {cap_mb:.1f} MB "
            f"as a single {fmt.upper()} file above the {spec.min_kbps} kbps speech floor "
            f"(computed budget: {budget_kbps} kbps). Enable `auto_split=True` or switch to `ogg`."
        )

    seg_kbps = min(preferred, max(spec.min_kbps, spec.preferred_kbps))
    seg_sec = max(60.0, budget_bits / (seg_kbps * 1000.0))
    est_segments = max(2, int(math.ceil(duration_seconds / seg_sec)))
    est_total_mb = round((duration_seconds * seg_kbps * 1000.0 / 8.0) / (1024.0 * 1024.0), 2)
    return AudioEncodingPlan(
        output_format=fmt,
        target_kbps=seg_kbps,
        sample_rate=sample_rate,
        channels=channels,
        requires_split=True,
        segment_seconds=round(seg_sec, 1),
        estimated_total_mb=est_total_mb,
        estimated_segments=est_segments,
    )


# ── Multi-Track Audio Selection & Filter Construction ────────────────────────

def _resolve_audio_track_selection(probe: MediaProbe, audio_tracks: str) -> List[int]:
    """Resolve `audio_tracks` (`'mix'`, `'first'`, `'0'`, `'1'`, `'0,1'`) to 0-based audio stream ordinals."""
    available = len(probe.audio_streams)
    if available == 0:
        if probe.video_streams:
            vs = probe.video_streams[0]
            dims = f"{vs.width}x{vs.height}" if (vs.width and vs.height) else "video"
            raise ValueError(
                f"No audio track detected in '{Path(probe.path).name}' "
                f"(video stream: {vs.codec} {dims}). "
                "For silent screen recordings, use `transcribe_media(..., include_visuals=True)` instead."
            )
        raise ValueError(f"No audio track detected in '{Path(probe.path).name}'.")

    spec = (audio_tracks or "mix").strip().lower()
    if spec in ("mix", "all"):
        return list(range(available))
    if spec == "first":
        return [0]

    indices: List[int] = []
    for token in spec.split(","):
        part = token.strip()
        if not part:
            continue
        if not part.isdigit():
            raise ValueError(
                f"Invalid audio_tracks selector '{audio_tracks}'. Use 'mix', 'first', '0', '1', or '0,1'."
            )
        idx = int(part)
        if idx < 0 or idx >= available:
            raise ValueError(
                f"Requested audio track {idx} is out of range for '{Path(probe.path).name}' "
                f"(detected {available} audio stream(s): 0..{available - 1})."
            )
        if idx not in indices:
            indices.append(idx)

    if not indices:
        return list(range(available))
    return indices


def _append_audio_mapping_and_filters(
    cmd: List[str],
    track_indices: List[int],
    trim_silence: bool = False,
) -> None:
    """Append FFmpeg `-map` or `-filter_complex` (`amix` + optional `silenceremove`) flags to `cmd`."""
    silence_filter = "silenceremove=stop_periods=-1:stop_duration=1.5:stop_threshold=-45dB"
    if len(track_indices) == 1:
        cmd.extend(["-map", f"0:a:{track_indices[0]}"])
        if trim_silence:
            cmd.extend(["-af", silence_filter])
        return

    # Mix multiple OBS tracks (e.g. Desktop Audio + Mic) without dropping any track.
    input_labels = "".join(f"[0:a:{i}]" for i in track_indices)
    # `duration=longest` preserves full recording span even if one mic track ends early;
    # `normalize=1` prevents digital clipping when two loud tracks overlap.
    graph = f"{input_labels}amix=inputs={len(track_indices)}:duration=longest:dropout_transition=0:normalize=1"
    if trim_silence:
        graph = f"{graph},{silence_filter}"
    graph = f"{graph}[aout]"
    cmd.extend(["-filter_complex", graph, "-map", "[aout]"])


def _determine_copy_extension(probe: MediaProbe, track_indices: List[int]) -> str:
    """Pick a compatible container extension for lossless `-c:a copy` remuxing."""
    codec = (probe.audio_streams[track_indices[0]].codec or "").lower()
    if codec == "aac":
        return ".m4a"
    if codec == "mp3":
        return ".mp3"
    if codec == "opus":
        return ".ogg"
    if codec == "flac":
        return ".flac"
    if codec.startswith("pcm_"):
        return ".wav"
    return ".mka"


def _resolve_output_target(
    resolved_source: Path,
    output_path: Optional[Union[str, Path]],
    extension: str,
    overwrite: bool,
) -> Path:
    """Resolve and validate the destination file path, refusing in-place overwrites of the source."""
    if output_path is not None and str(output_path).strip():
        out = Path(output_path).expanduser()
        if not out.is_absolute():
            out = (PROJECT_ROOT / out)
        out = out.resolve()
        if _is_sensitive_path(out):
            raise ValueError(f"Refusing to write media output to sensitive path: '{out}'")
    else:
        MEDIA_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        out = (MEDIA_AUDIO_DIR / f"{resolved_source.stem}-{_short_stem_hash(resolved_source)}{extension}").resolve()

    if out == resolved_source:
        raise ValueError(f"Refusing to overwrite source media file in-place: '{resolved_source}'")
    if out.exists() and not overwrite:
        raise FileExistsError(f"Output file already exists and overwrite=False: '{out}'")
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


# ── Primary Converter: `extract_audio` ───────────────────────────────────────

# Signature breakdown:
# - file_path: Source audio/video path, filename, or `"latest"` OBS recording alias.
# - output_path: Optional destination path (defaults to `logs/media_audio/<stem>-<hash8>.<ext>`).
# - output_format: Target audio format (`ogg` default, `opus`, `mp3`, `m4a`, `wav`, `flac`, `copy`).
# - max_size_mb: Per-file size ceiling in MiB (default `19.0`, guaranteeing `<20 MB`; `<= 0`/`None` disables).
# - audio_tracks: `'mix'` (default, blends all OBS tracks), `'first'`, `'0'`, `'1'`, or `'0,1'`.
# - speech_optimized: Optimize mono sample rate & VOIP encoder profile for spoken content clarity per KB.
# - bitrate_kbps: Optional explicit bitrate override (clamped down if `max_size_mb` requires it).
# - start_time / end_time: Optional clip bounds (seconds or `MM:SS` / `HH:MM:SS`).
# - trim_silence: Strip dead-air pauses longer than 1.5s below -45 dB.
# - auto_split: Segment marathon recordings cleanly rather than dropping below intelligible speech floors.
# - overwrite: Replace existing destination file if present.
# - timeout_sec: Subprocess wall-clock ceiling.
# - Returns dict[str, Any]: telemetry + `outputs` list (`path`, `size_mb`, `start_offset_sec`).
def extract_audio(
    file_path: Union[str, Path],
    output_path: Optional[Union[str, Path]] = None,
    output_format: str = "ogg",
    max_size_mb: Optional[float] = DEFAULT_MAX_SIZE_MB,
    audio_tracks: str = "mix",
    speech_optimized: bool = True,
    bitrate_kbps: Optional[int] = None,
    start_time: Optional[Union[str, float]] = None,
    end_time: Optional[Union[str, float]] = None,
    trim_silence: bool = False,
    auto_split: bool = True,
    overwrite: bool = True,
    timeout_sec: int = 600,
) -> Dict[str, Any]:
    """Extract, mix multi-track OBS audio, and dynamically encode to `< max_size_mb` audio file(s)."""
    fmt = _normalize_format(output_format)
    probe = probe_media(file_path)
    resolved_source = Path(probe.path)
    if not probe.container_valid:
        raise ValueError(f"Could not parse valid media streams from '{resolved_source.name}'.")

    track_indices = _resolve_audio_track_selection(probe, audio_tracks)
    if fmt == "copy" and len(track_indices) > 1:
        raise ValueError(
            "Lossless `output_format='copy'` cannot mix multiple audio tracks. "
            "Use `output_format='ogg'`/`'mp3'` or specify a single track like `audio_tracks='0'`."
        )
    if fmt == "copy" and trim_silence:
        raise ValueError("`trim_silence=True` requires re-encoding and cannot be combined with `output_format='copy'`.")

    start_sec = parse_timestamp_seconds(start_time)
    end_sec = parse_timestamp_seconds(end_time)
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError(f"end_time ({end_sec}s) must be greater than start_time ({start_sec}s).")

    # Compute effective duration for accurate bitrate solving after optional trimming.
    effective_duration = probe.duration_seconds
    if effective_duration is not None:
        clip_start = start_sec or 0.0
        clip_end = min(end_sec, effective_duration) if end_sec is not None else effective_duration
        effective_duration = max(0.5, clip_end - clip_start)
    elif start_sec is not None and end_sec is not None:
        effective_duration = max(0.5, end_sec - start_sec)

    plan = compute_audio_encoding_plan(
        duration_seconds=effective_duration,
        output_format=fmt,
        max_size_mb=max_size_mb,
        speech_optimized=speech_optimized,
        requested_bitrate_kbps=bitrate_kbps,
        auto_split=auto_split,
    )

    spec = OUTPUT_AUDIO_FORMATS[fmt]
    extension = _determine_copy_extension(probe, track_indices) if fmt == "copy" else spec.extension
    mime_type = (
        mimetypes.guess_type(f"file{extension}")[0] or spec.mime_type
        if fmt == "copy"
        else spec.mime_type
    )
    target_path = _resolve_output_target(resolved_source, output_path, extension, overwrite=overwrite)
    ffmpeg_exe = get_ffmpeg_executable()

    base_cmd: List[str] = [ffmpeg_exe, "-y", "-hide_banner", "-nostdin", "-loglevel", "error"]
    if start_sec is not None:
        base_cmd.extend(["-ss", f"{start_sec:.3f}"])
    if end_sec is not None:
        base_cmd.extend(["-to", f"{end_sec:.3f}"])
    base_cmd.extend(["-i", str(resolved_source), "-vn"])
    _append_audio_mapping_and_filters(base_cmd, track_indices, trim_silence=trim_silence)

    if plan.sample_rate is not None:
        base_cmd.extend(["-ar", str(plan.sample_rate)])
    if plan.channels is not None:
        base_cmd.extend(["-ac", str(plan.channels)])
    base_cmd.extend(spec.encoder_args(plan.target_kbps, speech_optimized, plan.sample_rate, plan.channels))

    outputs: List[Dict[str, Any]] = []
    if plan.requires_split and plan.segment_seconds is not None:
        part_pattern = target_path.parent / f"{target_path.stem}_part%03d{extension}"
        # Clear stale segments from an earlier run of the same target stem when overwriting.
        if overwrite:
            for old_seg in target_path.parent.glob(f"{target_path.stem}_part*{extension}"):
                try:
                    old_seg.unlink()
                except OSError:
                    pass
        seg_cmd = base_cmd + [
            "-f", "segment",
            "-segment_time", f"{plan.segment_seconds:.1f}",
            "-reset_timestamps", "1",
            str(part_pattern),
        ]
        proc = subprocess.run(
            seg_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg audio segmentation failed: {(proc.stderr or '').strip()[:600]}")

        seg_files = sorted(target_path.parent.glob(f"{target_path.stem}_part*{extension}"))
        if not seg_files:
            raise RuntimeError("FFmpeg segmentation completed without producing any output files.")
        for idx, seg_path in enumerate(seg_files):
            seg_bytes = seg_path.stat().st_size
            outputs.append(
                {
                    "path": str(seg_path.resolve()),
                    "size_mb": round(seg_bytes / (1024 * 1024), 2),
                    "start_offset_sec": round(idx * plan.segment_seconds, 1),
                }
            )
    else:
        # Write to a sibling temp file first and atomically replace so failed encodes never leave corrupt outputs.
        tmp_path = target_path.parent / f".{target_path.stem}.tmp.{os.getpid()}{extension}"
        run_cmd = base_cmd + [str(tmp_path)]
        try:
            proc = subprocess.run(
                run_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"FFmpeg audio extraction failed: {(proc.stderr or '').strip()[:600]}")
            if not tmp_path.exists() or tmp_path.stat().st_size == 0:
                raise RuntimeError("FFmpeg completed without writing any audio bytes.")
            os.replace(tmp_path, target_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        out_bytes = target_path.stat().st_size
        outputs.append(
            {
                "path": str(target_path.resolve()),
                "size_mb": round(out_bytes / (1024 * 1024), 2),
                "start_offset_sec": 0.0,
            }
        )

    total_output_mb = round(sum(item["size_mb"] for item in outputs), 2)
    compression_ratio = round(probe.size_mb / total_output_mb, 1) if total_output_mb > 0 else None

    return {
        "source_path": str(resolved_source),
        "source_size_mb": probe.size_mb,
        "duration_seconds": round(effective_duration, 1) if effective_duration is not None else None,
        "duration_human": format_timestamp_hms(effective_duration) if effective_duration is not None else "Unknown",
        "audio_tracks_detected": len(probe.audio_streams),
        "audio_tracks_used": track_indices,
        "output_format": fmt,
        "mime_type": mime_type,
        "bitrate_kbps": plan.target_kbps,
        "sample_rate": plan.sample_rate,
        "channels": plan.channels,
        "split_count": len(outputs),
        "outputs": outputs,
        "total_output_mb": total_output_mb,
        "compression_ratio": compression_ratio,
    }


# ── Compact 1-FPS Visual Proxy Builder (for Screen Demos & Silent Videos) ────

# Signature breakdown:
# - file_path: Source video path or `"latest"` OBS recording alias.
# - output_path: Optional `.mp4` output path (defaults to `logs/media_audio/<stem>-<hash8>-proxy.mp4`).
# - fps: Target frame sampling rate (default `1.0`, matching Gemini's native 1-FPS video sampling).
# - max_height: Maximum frame height in pixels (default `720`, downscaled proportionally with even width).
# - max_size_mb: Soft size target; bumps CRF `30 -> 35` or caps height at `540` when duration is long.
# - audio_tracks: Audio mixing selector (automatically uses `-an` when the recording has 0 audio tracks).
# - Returns dict[str, Any]: proxy file path, size telemetry, and stream details.
def build_visual_proxy(
    file_path: Union[str, Path],
    output_path: Optional[Union[str, Path]] = None,
    fps: float = 1.0,
    max_height: int = 720,
    max_size_mb: Optional[float] = 45.0,
    audio_tracks: str = "mix",
    start_time: Optional[Union[str, float]] = None,
    end_time: Optional[Union[str, float]] = None,
    timeout_sec: int = 600,
) -> Dict[str, Any]:
    """Build a lightweight 1-FPS H.264 `.mp4` proxy (with mixed mono audio if present) for multimodal video LLMs."""
    probe = probe_media(file_path)
    resolved_source = Path(probe.path)
    if not probe.container_valid or not probe.video_streams:
        raise ValueError(f"No valid video stream found in '{resolved_source.name}'.")

    start_sec = parse_timestamp_seconds(start_time)
    end_sec = parse_timestamp_seconds(end_time)
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError(f"end_time ({end_sec}s) must be greater than start_time ({start_sec}s).")

    effective_duration = probe.duration_seconds
    if effective_duration is not None:
        clip_start = start_sec or 0.0
        clip_end = min(end_sec, effective_duration) if end_sec is not None else effective_duration
        effective_duration = max(0.5, clip_end - clip_start)

    # For very long screen recordings (>45 min), slightly tighten CRF/height to stay well under upload caps.
    effective_crf = 30
    effective_height = max(240, int(max_height))
    if max_size_mb and effective_duration and effective_duration > 2700:
        effective_crf = 35
        effective_height = min(effective_height, 540)

    if output_path is not None and str(output_path).strip():
        target_path = _resolve_output_target(resolved_source, output_path, ".mp4", overwrite=True)
    else:
        MEDIA_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        target_path = (MEDIA_AUDIO_DIR / f"{resolved_source.stem}-{_short_stem_hash(resolved_source)}-proxy.mp4").resolve()
        if target_path == resolved_source:
            raise ValueError(f"Refusing to overwrite source video in-place: '{resolved_source}'")

    tmp_path = target_path.parent / f".{target_path.stem}.tmp.{os.getpid()}.mp4"
    cmd: List[str] = [get_ffmpeg_executable(), "-y", "-hide_banner", "-nostdin", "-loglevel", "error"]
    if start_sec is not None:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    if end_sec is not None:
        cmd.extend(["-to", f"{end_sec:.3f}"])
    cmd.extend(["-i", str(resolved_source)])

    has_audio = len(probe.audio_streams) > 0
    track_indices: List[int] = []
    # Explicit `-map 0:v:0` pairs with `-map 0:a:...` or `-map [aout]` so FFmpeg never drops video under `-filter_complex`.
    if has_audio:
        track_indices = _resolve_audio_track_selection(probe, audio_tracks)
        cmd.extend(["-map", "0:v:0"])
        _append_audio_mapping_and_filters(cmd, track_indices, trim_silence=False)
        cmd.extend(["-c:a", "aac", "-b:a", "32k", "-ar", "24000", "-ac", "1"])
    else:
        cmd.extend(["-map", "0:v:0", "-an"])

    # `scale=-2:'min(H,ih)'` caps height without upscaling smaller captures and enforces even width for `yuv420p`.
    vf = f"fps={max(0.25, float(fps)):.2f},scale=-2:'min({effective_height},ih)'"
    cmd.extend([
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", str(effective_crf),
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(tmp_path),
    ])

    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg visual proxy build failed: {(proc.stderr or '').strip()[:600]}")
        if not tmp_path.exists() or tmp_path.stat().st_size == 0:
            raise RuntimeError("FFmpeg visual proxy build produced an empty file.")
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    proxy_size_mb = round(target_path.stat().st_size / (1024 * 1024), 2)
    return {
        "source_path": str(resolved_source),
        "source_size_mb": probe.size_mb,
        "proxy_path": str(target_path),
        "proxy_size_mb": proxy_size_mb,
        "duration_seconds": round(effective_duration, 1) if effective_duration is not None else None,
        "duration_human": format_timestamp_hms(effective_duration) if effective_duration is not None else "Unknown",
        "fps": max(0.25, float(fps)),
        "max_height": effective_height,
        "crf": effective_crf,
        "has_audio": has_audio,
        "audio_tracks_used": track_indices,
        "compression_ratio": round(probe.size_mb / proxy_size_mb, 1) if proxy_size_mb > 0 else None,
    }


# ── Markdown Formatters (Shared by CLI & `@tool`) ───────────────────────────

def format_probe_markdown(probe: MediaProbe) -> str:
    """Format a `MediaProbe` into compact, agent-readable Markdown."""
    dur = format_timestamp_hms(probe.duration_seconds) if probe.duration_seconds is not None else "Unknown"
    lines = [
        f"### Media Probe: `{Path(probe.path).name}`",
        f"- **Path:** `{probe.path}`",
        f"- **Size:** {probe.size_mb} MB | **Duration:** {dur} | **Valid Container:** {probe.container_valid}",
        f"- **Video Streams ({len(probe.video_streams)}):**",
    ]
    if probe.video_streams:
        for vs in probe.video_streams:
            res = f"{vs.width}x{vs.height}" if (vs.width and vs.height) else "unknown res"
            fps_s = f", {vs.fps:g} fps" if vs.fps else ""
            lines.append(f"  - `0:v` (#{vs.global_index}): `{vs.codec}`, {res}{fps_s}")
    else:
        lines.append("  - *(none)*")

    lines.append(f"- **Audio Streams ({len(probe.audio_streams)}):**")
    if probe.audio_streams:
        for aus in probe.audio_streams:
            sr = f"{aus.sample_rate} Hz" if aus.sample_rate else "unknown Hz"
            ch = aus.layout or (f"{aus.channels}ch" if aus.channels else "unknown ch")
            meta_bits = [b for b in (aus.title, aus.language) if b]
            meta = f" ({', '.join(meta_bits)})" if meta_bits else ""
            lines.append(f"  - Track `{aus.stream_ordinal}` (#{aus.global_index}): `{aus.codec}`, {sr}, {ch}{meta}")
    else:
        lines.append("  - *(none — silent recording; use `transcribe_media(..., include_visuals=True)`)*")
    return "\n".join(lines)


def format_extract_result_markdown(result: Dict[str, Any]) -> str:
    """Format an `extract_audio()` result dictionary into compact Markdown."""
    tracks_used = ",".join(str(i) for i in result["audio_tracks_used"])
    ratio = f" ({result['compression_ratio']}× smaller)" if result.get("compression_ratio") else ""
    codec_info = f"`{result['output_format']}` (`{result['mime_type']}`)"
    if result.get("bitrate_kbps"):
        codec_info += f", {result['bitrate_kbps']} kbps"
    if result.get("sample_rate"):
        codec_info += f", {result['sample_rate']} Hz"
    if result.get("channels") == 1:
        codec_info += ", mono"

    lines = [
        f"### Extracted Audio ({result['split_count']} file(s))",
        f"- **Source:** `{result['source_path']}` ({result['source_size_mb']} MB, {result['duration_human']})",
        f"- **Tracks Mixed/Used:** `{tracks_used}` of {result['audio_tracks_detected']} detected",
        f"- **Encoding:** {codec_info}",
        f"- **Total Output:** {result['total_output_mb']} MB{ratio}",
        "- **Output File(s):**",
    ]
    for item in result["outputs"]:
        off = f" [offset {format_timestamp_hms(item['start_offset_sec'])}]" if result["split_count"] > 1 else ""
        lines.append(f"  - `{item['path']}` ({item['size_mb']} MB){off}")
    return "\n".join(lines)


# ── Command Line Interface (CLI) ─────────────────────────────────────────────

def main() -> None:
    """CLI entrypoint for probing OBS recordings and extracting `<20 MB` audio files."""
    parser = argparse.ArgumentParser(
        description="Probe video/OBS recordings and extract dynamically sized <20 MB audio via bundled FFmpeg."
    )
    parser.add_argument(
        "file_path",
        nargs="?",
        default=None,
        help="Media file path, filename in ~/Videos or Vault, or 'latest' for newest OBS recording.",
    )
    parser.add_argument("--list-obs", action="store_true", help="List recent top-level recordings in ~/Videos.")
    parser.add_argument("--limit", type=int, default=10, help="Max recordings to list with --list-obs (default: 10).")
    parser.add_argument("--probe", action="store_true", help="Inspect streams/duration without converting.")
    parser.add_argument(
        "-f", "--format",
        dest="output_format",
        default="ogg",
        choices=list(OUTPUT_AUDIO_FORMATS.keys()),
        help="Output audio format (default: ogg / libopus).",
    )
    parser.add_argument("--max-mb", type=float, default=DEFAULT_MAX_SIZE_MB, help="Per-file size ceiling in MiB (default: 19).")
    parser.add_argument("--tracks", default="mix", help="Audio track selector: 'mix', 'first', '0', '1', or '0,1'.")
    parser.add_argument("--start", default=None, help="Optional clip start time (seconds, MM:SS, or HH:MM:SS).")
    parser.add_argument("--end", default=None, help="Optional clip end time (seconds, MM:SS, or HH:MM:SS).")
    parser.add_argument("--bitrate", type=int, default=None, help="Optional explicit bitrate override (kbps).")
    parser.add_argument("--no-speech-opt", action="store_true", help="Preserve original channels/sample rate.")
    parser.add_argument("--trim-silence", action="store_true", help="Remove pauses >1.5s below -45 dB.")
    parser.add_argument("--no-split", action="store_true", help="Fail instead of splitting marathon recordings.")
    parser.add_argument("-o", "--output", dest="output_path", default=None, help="Optional output file path.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")

    args = parser.parse_args()
    try:
        if args.list_obs:
            rows = list_recent_recordings(limit=args.limit)
            if args.json:
                print(json.dumps(rows, indent=2))
            elif not rows:
                print(f"No video recordings found in {Path.home() / 'Videos'}.")
            else:
                for row in rows:
                    print(f"- `{row['name']}` ({row['size_mb']} MB, {row['modified_at']}) — `{row['path']}`")
            return

        if not args.file_path:
            parser.error("Provide a media file_path (or 'latest'), or pass --list-obs.")

        if args.probe:
            probe = probe_media(args.file_path)
            print(json.dumps(probe.to_dict(), indent=2) if args.json else format_probe_markdown(probe))
            return

        result = extract_audio(
            file_path=args.file_path,
            output_path=args.output_path,
            output_format=args.output_format,
            max_size_mb=args.max_mb,
            audio_tracks=args.tracks,
            speech_optimized=not args.no_speech_opt,
            bitrate_kbps=args.bitrate,
            start_time=args.start,
            end_time=args.end,
            trim_silence=args.trim_silence,
            auto_split=not args.no_split,
        )
        print(json.dumps(result, indent=2) if args.json else format_extract_result_markdown(result))
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
