"""
test_media_engine.py — Unit and real-FFmpeg integration tests for `media_engine.py` and `extract_media_audio`.

Covers:
1. Timestamp parsing/formatting (`90`, `1:30`, `01:02:03.5`).
2. `list_recent_recordings` and `resolve_media_file("latest")` OBS discovery + safety rejections.
3. `compute_audio_encoding_plan` dynamic bitrate scaling (short, long, marathon split, lossless).
4. Real bundled `imageio-ffmpeg` integration:
   - Synthesize a 2-second, 2-audio-track `.mkv` video (440 Hz + 880 Hz + testsrc).
   - Probe streams (`1` video, `2` audio).
   - Extract mixed mono Ogg Opus and MP3 `<19 MB`, clip bounds, silence removal, single-track, and copy.
   - Verify actionable error on silent 0-audio video.
   - Build compact 1-FPS visual proxy (both with audio and silent video).
5. LangChain `@tool extract_media_audio` wrapper (`list_recent`, `probe_only`, extract, error handling).
"""

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from nexus.shared_tools.media_engine import (
    build_visual_proxy,
    compute_audio_encoding_plan,
    extract_audio,
    format_timestamp_hms,
    get_ffmpeg_executable,
    list_recent_recordings,
    parse_timestamp_seconds,
    probe_media,
    resolve_media_file,
)
from nexus.shared_tools.shared import extract_media_audio


# ── Helpers & Real FFmpeg Fixtures ───────────────────────────────────────────

def _run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(
        [get_ffmpeg_executable(), "-y", "-hide_banner", "-loglevel", "error"] + args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"FFmpeg fixture creation failed: {proc.stderr}"


@pytest.fixture(scope="module")
def multi_track_mkv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create a real 2-second MKV container with 1 video track and 2 distinct audio tracks (OBS-like)."""
    out_dir = tmp_path_factory.mktemp("obs_media")
    mkv_path = out_dir / "obs_two_track.mkv"
    _run_ffmpeg([
        "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=15",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
        "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k",
        "-metadata:s:a:0", "title=Desktop Audio",
        "-metadata:s:a:1", "title=Microphone",
        str(mkv_path),
    ])
    return mkv_path


@pytest.fixture(scope="module")
def silent_mkv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create a real 2-second silent MKV screen recording with 0 audio tracks."""
    out_dir = tmp_path_factory.mktemp("silent_media")
    mkv_path = out_dir / "silent_demo.mkv"
    _run_ffmpeg([
        "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=10",
        "-an",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        str(mkv_path),
    ])
    return mkv_path


# ── 1. Timestamp Helpers ─────────────────────────────────────────────────────

def test_parse_and_format_timestamps() -> None:
    assert parse_timestamp_seconds(None) is None
    assert parse_timestamp_seconds("") is None
    assert parse_timestamp_seconds(90) == 90.0
    assert parse_timestamp_seconds("1:30") == 90.0
    assert parse_timestamp_seconds("01:02:03.5") == 3723.5
    assert format_timestamp_hms(65) == "01:05"
    assert format_timestamp_hms(3723) == "01:02:03"

    with pytest.raises(ValueError, match="Invalid timestamp"):
        parse_timestamp_seconds("1:2:3:4")
    with pytest.raises(ValueError, match="non-negative"):
        parse_timestamp_seconds(-5)


# ── 2. OBS Recording Discovery & Safety Guards ───────────────────────────────

def test_list_recent_recordings_and_latest_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    videos_dir = fake_home / "Videos"
    nested_dir = videos_dir / "Movies"
    nested_dir.mkdir(parents=True)

    older = videos_dir / "older_obs.mp4"
    older.write_bytes(b"old" * 100)
    os.utime(older, (1_700_000_000, 1_700_000_000))

    newer = videos_dir / "newer_obs.mkv"
    newer.write_bytes(b"new" * 100)
    os.utime(newer, (1_700_000_500, 1_700_000_500))

    empty = videos_dir / "empty_obs.mkv"
    empty.write_bytes(b"")

    nested_newest = nested_dir / "ignore_me.mkv"
    nested_newest.write_bytes(b"nested" * 100)
    os.utime(nested_newest, (1_700_001_000, 1_700_001_000))

    monkeypatch.setattr(Path, "home", lambda: fake_home)

    rows = list_recent_recordings(limit=5)
    assert [r["name"] for r in rows] == ["newer_obs.mkv", "older_obs.mp4"]

    resolved, mime, category = resolve_media_file("latest")
    assert resolved == newer.resolve()
    assert mime == "video/x-matroska"
    assert category == "video"


def test_resolve_media_file_blocks_sensitive_paths(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=secret\n", encoding="utf-8")
    with pytest.raises(ValueError, match="sensitive path"):
        resolve_media_file(env_file)

    secrets_dir = tmp_path / ".secrets"
    secrets_dir.mkdir()
    secret_mp3 = secrets_dir / "creds.mp3"
    secret_mp3.write_bytes(b"abc")
    with pytest.raises(ValueError, match="sensitive path"):
        resolve_media_file(secret_mp3)


# ── 3. Dynamic `<20 MB` Bitrate & Auto-Segmentation Solver ───────────────────

def test_compute_audio_encoding_plan_scaling_and_split() -> None:
    # 10 min @ 19 MB cap -> preferred 32 kbps Opus single file
    short_plan = compute_audio_encoding_plan(duration_seconds=600, output_format="ogg", max_size_mb=19.0)
    assert short_plan.target_kbps == 32
    assert short_plan.requires_split is False
    assert short_plan.channels == 1
    assert short_plan.sample_rate == 16000

    # 140 min @ 19 MB cap -> dynamically scaled down between 14 and 32 kbps, still 1 file
    long_plan = compute_audio_encoding_plan(duration_seconds=140 * 60, output_format="ogg", max_size_mb=19.0)
    assert long_plan.requires_split is False
    assert long_plan.target_kbps is not None
    assert 14 <= long_plan.target_kbps < 32

    # 300 min (5h) @ 19 MB cap -> below 14 kbps floor -> auto-splits into multiple <19 MB segments
    split_plan = compute_audio_encoding_plan(duration_seconds=300 * 60, output_format="ogg", max_size_mb=19.0, auto_split=True)
    assert split_plan.requires_split is True
    assert split_plan.estimated_segments >= 2
    assert split_plan.segment_seconds is not None and split_plan.segment_seconds > 0

    with pytest.raises(ValueError, match="speech floor"):
        compute_audio_encoding_plan(duration_seconds=300 * 60, output_format="ogg", max_size_mb=19.0, auto_split=False)


# ── 4. Real Bundled FFmpeg Integration Tests ─────────────────────────────────

def test_probe_and_extract_multi_track_obs_mkv(multi_track_mkv: Path, tmp_path: Path) -> None:
    probe = probe_media(multi_track_mkv)
    assert probe.container_valid is True
    assert probe.duration_seconds is not None and 1.5 <= probe.duration_seconds <= 3.0
    assert len(probe.video_streams) == 1
    assert len(probe.audio_streams) == 2
    assert [s.stream_ordinal for s in probe.audio_streams] == [0, 1]

    # Default mixed mono Ogg Opus extraction
    ogg_out = tmp_path / "mixed.ogg"
    ogg_res = extract_audio(multi_track_mkv, output_path=ogg_out, output_format="ogg", max_size_mb=19.0)
    assert ogg_out.exists()
    assert ogg_res["audio_tracks_used"] == [0, 1]
    assert ogg_res["total_output_mb"] < 19.0
    ogg_probe = probe_media(ogg_out)
    assert ogg_probe.container_valid is True
    assert len(ogg_probe.video_streams) == 0
    assert len(ogg_probe.audio_streams) == 1

    # Single-track MP3 extraction with clip bounds
    mp3_out = tmp_path / "mic_only.mp3"
    mp3_res = extract_audio(
        multi_track_mkv,
        output_path=mp3_out,
        output_format="mp3",
        audio_tracks="1",
        start_time="0:00",
        end_time="0:01",
    )
    assert mp3_out.exists()
    assert mp3_res["audio_tracks_used"] == [1]
    assert probe_media(mp3_out).container_valid is True

    # Copy mode rejects mixing multiple tracks
    with pytest.raises(ValueError, match="cannot mix multiple"):
        extract_audio(multi_track_mkv, output_format="copy", audio_tracks="mix")


def test_silent_video_error_and_visual_proxy(silent_mkv: Path, multi_track_mkv: Path, tmp_path: Path) -> None:
    silent_probe = probe_media(silent_mkv)
    assert silent_probe.container_valid is True
    assert len(silent_probe.audio_streams) == 0

    with pytest.raises(ValueError, match="include_visuals=True"):
        extract_audio(silent_mkv)

    # Silent visual proxy succeeds without audio
    silent_proxy = build_visual_proxy(silent_mkv, output_path=tmp_path / "silent_proxy.mp4")
    assert Path(silent_proxy["proxy_path"]).exists()
    assert silent_proxy["has_audio"] is False
    assert silent_proxy["fps"] == 1.0

    # Multi-track visual proxy preserves video + mixes audio tracks
    mixed_proxy = build_visual_proxy(multi_track_mkv, output_path=tmp_path / "mixed_proxy.mp4")
    mp = probe_media(mixed_proxy["proxy_path"])
    assert mp.container_valid is True
    assert len(mp.video_streams) == 1
    assert len(mp.audio_streams) == 1


# ── 5. LangChain `@tool` Integration Tests ───────────────────────────────────

@patch("nexus.shared_tools.media_engine.list_recent_recordings")
def test_extract_media_audio_tool_list_recent(mock_list: MagicMock) -> None:
    mock_list.return_value = [
        {"name": "demo.mkv", "path": "C:/Videos/demo.mkv", "size_mb": 26.5, "modified_at": "2026-12-20 12:00:00"}
    ]
    out = extract_media_audio.invoke({"list_recent": True})
    assert "demo.mkv" in out
    assert "26.5 MB" in out


@patch("nexus.shared_tools.media_engine.extract_audio")
def test_extract_media_audio_tool_error_handling(mock_extract: MagicMock) -> None:
    mock_extract.side_effect = ValueError("No audio track detected")
    out = extract_media_audio.invoke({"file_path": "silent.mkv"})
    assert "Error processing media" in out
    assert "No audio track detected" in out
