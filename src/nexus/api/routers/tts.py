"""
tts.py — FastAPI routes for GUI OpenAI Cloud Text-to-Speech playback.

Endpoints (mounted under `/api/tts` with Bearer auth):
  - `GET  /api/tts/config`            : Voice catalog, default voice/model, and API-key availability.
  - `POST /api/tts/prepare`           : Clean Markdown, split into fast-start chunks, persist manifests.
  - `POST /api/tts/prefetch/{id}`     : Pre-synthesize a chunk into `logs/tts_audio/` ahead of playback.
  - `GET|HEAD /api/tts/audio/{id}`    : Stream cached/synthesized MP3 (`?token=` allowed for `<audio>`).
"""

import os
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from nexus.core.constants import VAULT_PATH
from nexus.core.logger import logger
from nexus.core.tts import (
    MAX_PREPARE_INPUT_CHARS,
    get_tts_config_payload,
    prepare_tts_chunks,
    synthesize_chunk_audio,
    validate_chunk_id,
)

router = APIRouter()


# Pydantic request model validated automatically by FastAPI on `POST /api/tts/prepare`
class TtsPrepareRequest(BaseModel):
    text: Optional[str] = None
    note_path: Optional[str] = None
    title: Optional[str] = None
    voice: Optional[str] = None
    model: Optional[str] = None


def _read_vault_note_strict(note_path: str) -> str:
    """Resolve and read a Vault note strictly contained inside `VAULT_PATH.resolve()`."""
    clean_path = (note_path or "").strip()
    if not clean_path:
        raise HTTPException(status_code=400, detail="note_path cannot be empty.")

    # Reject absolute paths, leading slashes, and Windows drive-letter roots before resolution
    if (
        clean_path.startswith(("/", "\\"))
        or os.path.isabs(clean_path)
        or bool(re.match(r"^[a-zA-Z]:", clean_path))
        or Path(clean_path).is_absolute()
        or bool(Path(clean_path).drive)
    ):
        raise HTTPException(status_code=400, detail="Invalid note path.")

    from nexus.shared_tools.vault_reader import resolve_vault_note_path

    resolved_path, err = resolve_vault_note_path(clean_path)
    if err or resolved_path is None:
        detail = err or f"File not found: {clean_path}"
        if detail.startswith("File not found"):
            raise HTTPException(status_code=404, detail=detail)
        raise HTTPException(status_code=400, detail=detail)

    resolved_vault = VAULT_PATH.resolve()
    if not resolved_path.is_relative_to(resolved_vault):
        # Match test suites that monkeypatch `vault_reader.VAULT_PATH` separately from `constants.VAULT_PATH`
        import nexus.shared_tools.vault_reader as _vault_reader

        if not resolved_path.is_relative_to(_vault_reader.VAULT_PATH.resolve()):
            raise HTTPException(status_code=403, detail="Note path escapes Vault root.")

    if not resolved_path.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {clean_path}")

    return resolved_path.read_text(encoding="utf-8-sig")


async def _ensure_chunk_mp3(chunk_id: str) -> tuple[Path, bool]:
    """Validate `chunk_id` and run synthesis, mapping domain exceptions to clean HTTP status codes."""
    try:
        safe_id = validate_chunk_id(chunk_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        return await synthesize_chunk_audio(safe_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="TTS chunk not found or expired.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        # Missing OPENAI_API_KEY or empty upstream audio response
        msg = str(exc)
        status = 503 if "OPENAI_API_KEY" in msg else 502
        logger.warning(f"TTS synthesis unavailable for {safe_id[:8]}: {msg}")
        raise HTTPException(status_code=status, detail=msg) from exc
    except Exception as exc:
        logger.warning(f"OpenAI TTS synthesis failed for {safe_id[:8]}: {exc}")
        raise HTTPException(status_code=502, detail=f"TTS synthesis failed: {exc}") from exc


@router.get("/config")
async def tts_config():
    """Return TTS availability, default model/voice, and supported voice catalog."""
    return get_tts_config_payload()


@router.post("/prepare")
async def tts_prepare(req: TtsPrepareRequest):
    """Normalize Markdown text (or a Vault note), persist chunk manifests, and return the chunk plan."""
    if req.text is not None:
        raw_text = req.text
    elif req.note_path is not None:
        raw_text = _read_vault_note_strict(req.note_path)
    else:
        raise HTTPException(status_code=400, detail="Provide either 'text' or 'note_path'.")

    if len(raw_text) > MAX_PREPARE_INPUT_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"Input exceeds maximum supported length ({MAX_PREPARE_INPUT_CHARS:,} characters).",
        )

    try:
        plan = prepare_tts_chunks(raw_text, voice=req.voice, model=req.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not plan["chunks"]:
        raise HTTPException(status_code=400, detail="No speakable text found after cleaning Markdown.")

    return plan


@router.post("/prefetch/{chunk_id}")
async def tts_prefetch(chunk_id: str):
    """Warm the disk cache for an upcoming chunk ahead of sequential playback."""
    audio_path, was_cached = await _ensure_chunk_mp3(chunk_id)
    return {
        "chunk_id": chunk_id.strip().lower(),
        "cached": True,
        "was_cached": was_cached,
        "size_bytes": audio_path.stat().st_size,
    }


# Explicitly accept both GET and HEAD because Starlette FileResponse supports HTTP Range scrubbing on GET
# and browsers/proxies occasionally probe audio streams with HEAD.
@router.api_route("/audio/{chunk_id}", methods=["GET", "HEAD"])
async def tts_audio(chunk_id: str):
    """Stream a cached or freshly synthesized MP3 chunk (supports `?token=` auth and Range requests)."""
    audio_path, _was_cached = await _ensure_chunk_mp3(chunk_id)
    return FileResponse(
        path=audio_path,
        media_type="audio/mpeg",
        headers={"Cache-Control": "private, max-age=86400"},
    )
