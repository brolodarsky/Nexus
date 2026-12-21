"""
test_tts.py — Unit and API integration tests for OpenAI Cloud TTS (`src/nexus/core/tts.py`,
`src/nexus/api/routers/tts.py`). Uses an injected fake AsyncOpenAI client so zero paid API calls run.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from nexus.api.main import app
import nexus.api.routers.tts as tts_router
import nexus.core.tts as tts_core
import nexus.shared_tools.vault_reader as vault_reader


class _FakeBinaryResponse:
    """Minimal stand-in matching `openai._legacy_response.HttpxBinaryResponseContent.aread()`."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    async def aread(self) -> bytes:
        return self._payload


class _FakeAsyncOpenAI:
    """Deterministic async mock capturing `audio.speech.create(...)` calls and optional latency."""

    def __init__(self, payload: bytes = b"ID3fakemp3bytes", delay: float = 0.0) -> None:
        self.payload = payload
        self.delay = delay
        self.calls: list[dict] = []
        self.audio = SimpleNamespace(speech=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        return _FakeBinaryResponse(self.payload)

    async def close(self) -> None:
        return None


def test_clean_markdown_for_speech_handles_obsidian_and_formatting() -> None:
    raw = (
        "\ufeff--- File: Vault/Demo.md ---\n"
        "[Description: Example note]\n"
        "---\n"
        "tags:\n"
        "  - demo\n"
        "---\n"
        "<!-- hidden html comment -->\n"
        "%% hidden obsidian comment %%\n"
        "# Main Heading\n"
        "See [[Target Note|Friendly Alias]] and [[Other Note#Details]] and [[Simple]].\n"
        "Read [the docs](https://example.com/docs) or visit https://example.com/bare.\n"
        "![Hero Diagram](https://example.com/img.png)\n"
        "> [!WARNING] Watch out\n"
        "> Quoted line with `snake_case_var`, **bold**, *italic*, _under_, and ~~strike~~.\n"
        "Price ranges like $50 to $100 and \\$25 stay intact, while $x + y = z$ unwraps.\n"
        "$$\n"
        "E = mc^2\n"
        "$$\n"
        "Line one<br/>Line two\n"
        "| Col A | Col B |\n"
        "| --- | --- |\n"
        "| One | Two |\n"
        "---\n"
        "- [x] Finish step\n"
        "- [ ] Next step\n"
        "```python\n"
        "print('secret')\n"
        "```\n"
        "```mermaid\n"
        "flowchart TD\n"
        "  A --> B\n"
        "```\n"
    )

    cleaned = tts_core.clean_markdown_for_speech(raw)

    assert "Description:" not in cleaned
    assert "tags:" not in cleaned
    assert "hidden html comment" not in cleaned
    assert "hidden obsidian comment" not in cleaned
    assert "Main Heading." in cleaned
    assert "Friendly Alias" in cleaned
    assert "Other Note, Details" in cleaned
    assert "Simple" in cleaned
    assert "the docs" in cleaned
    assert "https://example.com" not in cleaned
    assert "Hero Diagram" in cleaned
    assert "Warning: Watch out." in cleaned
    assert "snake_case_var" in cleaned
    assert "bold" in cleaned and "**" not in cleaned
    assert "italic" in cleaned and "under" in cleaned and "strike" in cleaned
    assert "$50 to $100" in cleaned
    assert "$25" in cleaned
    assert "x + y = z" in cleaned
    assert "Math formula omitted." in cleaned
    assert "Line one\nLine two" in cleaned
    assert "Col A, Col B." in cleaned
    assert "One, Two." in cleaned
    assert "| --- |" not in cleaned
    assert "Completed: Finish step" in cleaned
    assert "Next step" in cleaned
    assert "Code block omitted." in cleaned
    assert "Diagram omitted." in cleaned
    assert "print('secret')" not in cleaned


def test_chunk_speech_text_fast_first_chunk_and_splitting() -> None:
    assert tts_core.chunk_speech_text("   \n\n  ") == []

    # Fast-start chunk 0 stays under first_chunk_max_chars while subsequent chunks pack larger
    p1 = "First sentence here. " * 20  # ~420 chars
    p2 = "Second paragraph sentence. " * 25  # ~675 chars
    p3 = "Third paragraph sentence. " * 25  # ~650 chars
    combined = f"{p1.strip()}\n\n{p2.strip()}\n\n{p3.strip()}"

    chunks = tts_core.chunk_speech_text(combined, first_chunk_max_chars=500, max_chars=1500)
    assert len(chunks) == 2
    assert len(chunks[0]) <= 500
    assert len(chunks[1]) <= 1500

    # Oversized single unbroken sentence splits cleanly on word boundaries
    giant = "word " * 500
    split = tts_core.chunk_speech_text(giant.strip(), first_chunk_max_chars=300, max_chars=600)
    assert len(split) >= 4
    assert len(split[0]) <= 300
    assert all(len(c) <= 600 and c for c in split)


def test_prepare_and_synthesize_cache_and_coalescing(tmp_path: Path) -> None:
    plan = tts_core.prepare_tts_chunks("Hello **Nexus**!", voice="coral", model="gpt-4o-mini-tts", cache_dir=tmp_path)
    assert plan["voice"] == "coral"
    assert plan["model"] == "gpt-4o-mini-tts"
    assert len(plan["chunks"]) == 1
    chunk_id = plan["chunks"][0]["chunk_id"]
    assert plan["chunks"][0]["cached"] is False
    assert (tmp_path / f"{chunk_id}.json").is_file()

    # Deterministic key for identical normalized text, model, and voice
    plan_again = tts_core.prepare_tts_chunks("Hello Nexus!", voice="coral", model="gpt-4o-mini-tts", cache_dir=tmp_path)
    assert plan_again["chunks"][0]["chunk_id"] == chunk_id

    # Invalid chunk IDs rejected
    with pytest.raises(ValueError):
        tts_core.validate_chunk_id("../evil")

    fake_client = _FakeAsyncOpenAI(payload=b"ID3test-audio-payload", delay=0.05)

    async def _run_coalesced():
        return await asyncio.gather(
            tts_core.synthesize_chunk_audio(chunk_id, cache_dir=tmp_path, client=fake_client),
            tts_core.synthesize_chunk_audio(chunk_id, cache_dir=tmp_path, client=fake_client),
        )

    results = asyncio.run(_run_coalesced())
    # Both coroutines return the same MP3 path, and OpenAI was called only ONCE
    assert len(fake_client.calls) == 1
    assert fake_client.calls[0]["instructions"] == tts_core.DEFAULT_TTS_INSTRUCTIONS
    assert sorted(r[1] for r in results) == [False, True]
    assert results[0][0].read_bytes() == b"ID3test-audio-payload"

    # Subsequent call hits warm cache without contacting OpenAI
    cached_path, was_cached = asyncio.run(
        tts_core.synthesize_chunk_audio(chunk_id, cache_dir=tmp_path, client=fake_client)
    )
    assert was_cached is True
    assert cached_path == results[0][0]
    assert len(fake_client.calls) == 1


def test_legacy_model_omits_instructions_and_maps_unsupported_voice(tmp_path: Path) -> None:
    assert tts_core.resolve_tts_voice("verse", model="tts-1") == "alloy"
    plan = tts_core.prepare_tts_chunks("Legacy test.", voice="verse", model="tts-1", cache_dir=tmp_path)
    assert plan["voice"] == "alloy"

    chunk_id = plan["chunks"][0]["chunk_id"]
    fake_client = _FakeAsyncOpenAI(payload=b"legacy-mp3")
    asyncio.run(tts_core.synthesize_chunk_audio(chunk_id, cache_dir=tmp_path, client=fake_client))
    assert "instructions" not in fake_client.calls[0]


def test_tts_fastapi_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_dir = tmp_path / "tts_audio"
    fake_vault = tmp_path / "Vault"
    fake_vault.mkdir(parents=True, exist_ok=True)
    sample_note = fake_vault / "Sample.md"
    sample_note.write_text("# Demo\n\nRead this aloud.", encoding="utf-8")

    monkeypatch.setattr(tts_core, "TTS_AUDIO_DIR", cache_dir)
    monkeypatch.setattr(vault_reader, "VAULT_PATH", fake_vault)
    monkeypatch.setattr(tts_router, "VAULT_PATH", fake_vault)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy-key")

    client = TestClient(app)

    # 1. Config endpoint
    cfg_res = client.get("/api/tts/config")
    assert cfg_res.status_code == 200
    cfg = cfg_res.json()
    assert cfg["available"] is True
    assert len(cfg["voices"]) == len(tts_core.TTS_VOICE_CATALOG)

    # 2. Prepare from raw text + empty text rejection + unsupported voice rejection
    prep_res = client.post("/api/tts/prepare", json={"text": "Hello world!", "voice": "sage"})
    assert prep_res.status_code == 200
    chunk_id = prep_res.json()["chunks"][0]["chunk_id"]

    assert client.post("/api/tts/prepare", json={"text": "```python\npass\n```"}).status_code == 200
    assert client.post("/api/tts/prepare", json={"text": "---\ntags: [a]\n---\n"}).status_code == 400
    assert client.post("/api/tts/prepare", json={"text": "Hello", "voice": "unknown-voice"}).status_code == 400
    assert client.post("/api/tts/prepare", json={}).status_code == 400

    # 3. Prepare from note_path + traversal rejection
    note_res = client.post("/api/tts/prepare", json={"note_path": "Sample.md"})
    assert note_res.status_code == 200
    assert note_res.json()["chunks"][0]["text_preview"].startswith("Demo.")

    assert client.post("/api/tts/prepare", json={"note_path": "../secret.txt"}).status_code in (400, 403, 404)
    assert client.post("/api/tts/prepare", json={"note_path": "C:/Windows/win.ini"}).status_code == 400

    # 4. Prefetch + audio streaming + HTTP Range + HEAD support + 404/503 mapping
    mp3_bytes = b"0123456789abcdef" * 4

    async def _fake_synth(cid: str):
        if cid == "0" * 32:
            raise FileNotFoundError("missing")
        if cid == "f" * 32:
            raise RuntimeError("OPENAI_API_KEY is not configured for cloud TTS synthesis.")
        p = cache_dir / f"{cid}.mp3"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(mp3_bytes)
        return p, False

    monkeypatch.setattr(tts_router, "synthesize_chunk_audio", _fake_synth)

    prefetch_res = client.post(f"/api/tts/prefetch/{chunk_id}")
    assert prefetch_res.status_code == 200
    assert prefetch_res.json()["size_bytes"] == len(mp3_bytes)

    audio_res = client.get(f"/api/tts/audio/{chunk_id}")
    assert audio_res.status_code == 200
    assert audio_res.headers["content-type"].startswith("audio/mpeg")
    assert audio_res.content == mp3_bytes

    head_res = client.head(f"/api/tts/audio/{chunk_id}")
    assert head_res.status_code == 200

    range_res = client.get(f"/api/tts/audio/{chunk_id}", headers={"Range": "bytes=0-3"})
    assert range_res.status_code == 206
    assert range_res.content == b"0123"

    assert client.get("/api/tts/audio/not-a-hex-id").status_code == 400
    assert client.get(f"/api/tts/audio/{'0' * 32}").status_code == 404
    assert client.get(f"/api/tts/audio/{'f' * 32}").status_code == 503
