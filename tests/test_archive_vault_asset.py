"""
test_archive_vault_asset.py — Tests for governed binary Vault asset archival (`archive_vault_asset`).

Covers:
1. End-to-end staging from allowlisted `logs/` subdirs -> `hitl.db` (`source_file`, `source_sha256`) ->
   atomic commit with byte-exact SHA-256 verification -> rollback removal of newly created binaries.
2. Same-turn `[[Wiki-Link]]` resolution warning suppression when pairing `archive_vault_asset` + `modify_file`.
3. Strict source containment (`.env`, `.secrets/`, `logs/chats.db`, traversal, host paths, symlinks),
   extension allowlist & source-destination matching, oversize cap, destination traversal, and `instruction_guard`.
4. Collision (`overwrite=False`/`True`), safe overwrite rollback refusal, `StaleBaseError` on missing source,
   source checksum drift, unexpected destination creation, and `MergeConflictError` on `rebase_transaction`.
5. Capability-profile (`CORE_TOOLS`, `TOOLS`, `SUBAGENT_TOOLS_DRAFTER`) and `FastMCP` parity.
"""
import hashlib
from pathlib import Path

import pytest

from nexus.agent.graph import TOOLS
from nexus.agent.runtime import (
    CORE_TOOLS,
    SUBAGENT_TOOLS_DRAFTER,
    SUBAGENT_TOOLS_READONLY,
    SUBAGENT_TOOLS_VAULT_DRAFTER,
    SUBAGENT_TOOLS_VAULT_READONLY,
)
from nexus.core import hitl_queue as hq
from nexus.core.instruction_guard import clear_seen_instructions
from nexus.mcp.server import mcp
from nexus.shared_tools import shared as shared_mod
from nexus.shared_tools import vault_reader as vr_mod


@pytest.fixture
def env_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated temp project root with `Vault/`, `logs/`, and a fresh `hitl.db`."""
    vault_dir = tmp_path / "Vault"
    (vault_dir / "0. Inbox").mkdir(parents=True, exist_ok=True)
    for sub in hq.ARCHIVE_ALLOWED_SOURCE_SUBDIRS:
        (tmp_path / "logs" / sub).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(hq, "DB_PATH", tmp_path / "hitl.db")
    hq.init_db()
    monkeypatch.setattr(shared_mod, "VAULT_PATH", vault_dir)
    monkeypatch.setattr(vr_mod, "VAULT_PATH", vault_dir)
    clear_seen_instructions()
    hq.set_hitl_execution_context(
        conversation_id="conv-archive-test",
        thread_id="conv-archive-test",
        agent_id="nexus",
        agent_role="Head Agent",
    )
    return tmp_path


def _write_bytes(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def test_archive_end_to_end_stage_commit_and_rollback(env_root: Path) -> None:
    payload = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
    src = env_root / "logs" / "email_attachments" / "msg123" / "01_policy.pdf"
    expected_sha = _write_bytes(src, payload)

    out = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/msg123/01_policy.pdf",
            "destination_path": "0. Inbox/Insurance Policy.pdf",
            "reasoning": "Archive revised policy PDF before trashing email.",
        }
    )
    assert "✅ Binary asset archival staged to HITL queue" in out
    assert expected_sha in out

    pending = hq.get_pending_transactions()
    assert len(pending) == 1
    tx = pending[0]
    assert tx["action_type"] == "archive_asset"
    assert tx["target_file"] == "Vault/0. Inbox/Insurance Policy.pdf"
    assert tx["source_file"] == "logs/email_attachments/msg123/01_policy.pdf"
    assert tx["source_sha256"] == expected_sha
    assert tx["original_content"] is None
    assert expected_sha in tx["proposed_content"]

    dst = env_root / "Vault" / "0. Inbox" / "Insurance Policy.pdf"
    assert not dst.exists()  # HITL: disk untouched until approved

    commit_res = hq.commit_transaction(tx["id"], env_root)
    assert commit_res["sha256"] == expected_sha
    assert commit_res["size_bytes"] == len(payload)
    assert commit_res["forced"] is False
    assert dst.read_bytes() == payload
    assert src.exists()  # Copy, not destructive move from logs/
    assert hq.get_transaction(tx["id"])["status"] == "approved"
    assert hq.get_recent_revisions()[0]["tx_id"] == tx["id"]
    outcomes = hq.get_hitl_outcomes(conversation_id="conv-archive-test")
    assert outcomes[0]["outcome"] == "approved"

    # Rollback cleanly removes newly created binary
    rb_res = hq.rollback_transaction(tx["id"], env_root)
    assert rb_res["target_file"] == "Vault/0. Inbox/Insurance Policy.pdf"
    assert not dst.exists()
    assert hq.get_transaction(tx["id"])["status"] == "rolled_back"


def test_same_turn_wikilink_recognizes_pending_archived_pdf(env_root: Path) -> None:
    note_path = env_root / "Vault" / "0. Inbox" / "Index.md"
    note_path.write_text("# Index\n\n- Pending\n", encoding="utf-8")
    src = env_root / "logs" / "email_attachments" / "m1" / "Doc.pdf"
    _write_bytes(src, b"%PDF-1.4\n%%EOF\n")

    archive_out = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/m1/Doc.pdf",
            "destination_path": "0. Inbox/Doc.pdf",
            "reasoning": "Stage binary PDF.",
        }
    )
    assert archive_out.startswith("✅")

    mod_out = shared_mod.modify_file.invoke(
        {
            "file_path": "0. Inbox/Index.md",
            "target": "- Pending",
            "replacement": "- [[Doc.pdf]]",
            "reasoning": "Link staged PDF.",
        }
    )
    assert mod_out.startswith("✅")
    assert "Unresolved Wiki-Link" not in mod_out


@pytest.mark.parametrize(
    "bad_source",
    [
        ".env",
        ".secrets/api_token",
        "logs/chats.db",
        "logs/email_attachments/../../.env",
        str(Path("C:/Windows/win.ini")),
        "/etc/passwd",
        "",
    ],
)
def test_rejects_disallowed_source_paths(env_root: Path, bad_source: str) -> None:
    (env_root / ".env").write_text("SECRET=1", encoding="utf-8")
    (env_root / "logs" / "chats.db").write_bytes(b"sqlite")
    out = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": bad_source,
            "destination_path": "0. Inbox/copy.pdf",
            "reasoning": "Should fail.",
        }
    )
    assert out.startswith("Error:")
    assert hq.get_pending_transactions() == []


@pytest.mark.parametrize("bad_ext", [".exe", ".ps1", ".html", ".zip"])
def test_rejects_disallowed_extensions(env_root: Path, bad_ext: str) -> None:
    src = env_root / "logs" / "email_attachments" / f"bad{bad_ext}"
    _write_bytes(src, b"data")
    out = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": f"logs/email_attachments/bad{bad_ext}",
            "destination_path": f"0. Inbox/bad{bad_ext}",
            "reasoning": "Should reject extension.",
        }
    )
    assert out.startswith("Error:")
    assert "disallowed" in out.lower()


def test_rejects_extension_mismatch_missing_ext_and_destination_traversal(env_root: Path) -> None:
    src_txt = env_root / "logs" / "email_attachments" / "note.txt"
    _write_bytes(src_txt, b"hello")

    mismatch = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/note.txt",
            "destination_path": "0. Inbox/spoof.pdf",
            "reasoning": "Mismatch test.",
        }
    )
    assert mismatch.startswith("Error:") and "match" in mismatch.lower()

    no_ext = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/note.txt",
            "destination_path": "0. Inbox/noext",
            "reasoning": "Missing ext test.",
        }
    )
    assert no_ext.startswith("Error:") and "extension" in no_ext.lower()

    traversal = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/note.txt",
            "destination_path": "../escaped.txt",
            "reasoning": "Traversal test.",
        }
    )
    assert traversal.startswith("Error:") and "outside the Vault" in traversal


def test_rejects_symlinks_on_source_and_destination(env_root: Path) -> None:
    real_pdf = env_root / "logs" / "email_attachments" / "real.pdf"
    _write_bytes(real_pdf, b"%PDF-1.4\n%%EOF\n")
    src_link = env_root / "logs" / "email_attachments" / "link.pdf"
    dst_link = env_root / "Vault" / "0. Inbox" / "link_dst.pdf"

    try:
        src_link.symlink_to(real_pdf)
        dst_link.symlink_to(real_pdf)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation not permitted in this OS environment")

    src_out = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/link.pdf",
            "destination_path": "0. Inbox/out.pdf",
            "reasoning": "Symlink source test.",
        }
    )
    assert src_out.startswith("Error:") and "symlink" in src_out.lower()

    dst_out = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/real.pdf",
            "destination_path": "0. Inbox/link_dst.pdf",
            "reasoning": "Symlink destination test.",
            "overwrite": True,
        }
    )
    assert dst_out.startswith("Error:") and "symlink" in dst_out.lower()


def test_rejects_oversized_source(env_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = env_root / "logs" / "media_audio" / "clip.mp3"
    _write_bytes(src, b"x" * 128)
    monkeypatch.setattr(hq, "ARCHIVE_MAX_BYTES", 64)

    out = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/media_audio/clip.mp3",
            "destination_path": "0. Inbox/clip.mp3",
            "reasoning": "Oversize test.",
        }
    )
    assert out.startswith("Error:") and "oversized" in out.lower()


def test_instruction_guard_gates_governed_section(env_root: Path) -> None:
    sec_dir = env_root / "Vault" / "3. Ops"
    sec_dir.mkdir(parents=True, exist_ok=True)
    (sec_dir / "Section Instructions.md").write_text("# Rules\nAlways archive PDFs carefully.\n", encoding="utf-8")
    src = env_root / "logs" / "email_attachments" / "doc.pdf"
    _write_bytes(src, b"%PDF-1.4\n%%EOF\n")

    blocked = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/doc.pdf",
            "destination_path": "3. Ops/doc.pdf",
            "reasoning": "Governed section test.",
        }
    )
    assert "Instruction" in blocked or "read_file" in blocked
    assert hq.get_pending_transactions() == []

    # Reading Section Instructions satisfies the gate
    shared_mod.read_file.invoke({"file_path": "3. Ops/Section Instructions.md"})
    allowed = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/email_attachments/doc.pdf",
            "destination_path": "3. Ops/doc.pdf",
            "reasoning": "Governed section test after reading rules.",
        }
    )
    assert allowed.startswith("✅")


def test_overwrite_collision_and_safe_rollback_refusal(env_root: Path) -> None:
    old_bytes = b"%PDF-1.4\nOLD\n%%EOF\n"
    new_bytes = b"%PDF-1.4\nNEW\n%%EOF\n"
    dst = env_root / "Vault" / "0. Inbox" / "Report.pdf"
    _write_bytes(dst, old_bytes)
    src = env_root / "logs" / "pdf_outputs" / "Report.pdf"
    new_sha = _write_bytes(src, new_bytes)

    refused = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/pdf_outputs/Report.pdf",
            "destination_path": "0. Inbox/Report.pdf",
            "reasoning": "Collision check.",
        }
    )
    assert refused.startswith("Error:") and "already exists" in refused

    staged = shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/pdf_outputs/Report.pdf",
            "destination_path": "0. Inbox/Report.pdf",
            "reasoning": "Intentional overwrite.",
            "overwrite": True,
        }
    )
    assert staged.startswith("✅")
    tx_id = hq.get_pending_transactions()[0]["id"]

    res = hq.commit_transaction(tx_id, env_root)
    assert res["sha256"] == new_sha
    assert dst.read_bytes() == new_bytes

    # Rollback refuses to clobber an overwritten binary (original bytes were not stored in SQLite)
    with pytest.raises(hq.HitlCommitError, match="Cannot roll back overwritten binary asset"):
        hq.rollback_transaction(tx_id, env_root)
    assert dst.read_bytes() == new_bytes


def test_stale_base_and_rebase_rejection(env_root: Path) -> None:
    src = env_root / "logs" / "browser_media" / "shot.png"
    _write_bytes(src, b"\x89PNG\r\n\x1a\nORIGINAL")
    shared_mod.archive_vault_asset.invoke(
        {
            "source_path": "logs/browser_media/shot.png",
            "destination_path": "0. Inbox/shot.png",
            "reasoning": "Stage PNG.",
        }
    )
    tx_id = hq.get_pending_transactions()[0]["id"]

    # Rebase is rejected for binary archival
    with pytest.raises(hq.MergeConflictError, match="cannot be text-rebased"):
        hq.rebase_transaction(tx_id, env_root)

    # Source checksum drift triggers StaleBaseError
    _write_bytes(src, b"\x89PNG\r\n\x1a\nTAMPERED")
    with pytest.raises(hq.StaleBaseError, match="checksum changed"):
        hq.commit_transaction(tx_id, env_root)

    # Missing source triggers StaleBaseError
    src.unlink()
    with pytest.raises(hq.StaleBaseError, match="does not exist"):
        hq.commit_transaction(tx_id, env_root)

    # Unexpected file created at destination also triggers StaleBaseError
    _write_bytes(src, b"\x89PNG\r\n\x1a\nORIGINAL")
    _write_bytes(env_root / "Vault" / "0. Inbox" / "shot.png", b"\x89PNG\r\n\x1a\nHUMAN")
    with pytest.raises(hq.StaleBaseError, match="created at the destination"):
        hq.commit_transaction(tx_id, env_root)


def test_archive_vault_asset_capability_profiles_and_mcp_parity() -> None:
    assert "archive_vault_asset" in {t.name for t in CORE_TOOLS}
    assert "archive_vault_asset" in {t.name for t in TOOLS}
    assert "archive_vault_asset" in {t.name for t in SUBAGENT_TOOLS_DRAFTER}
    assert "archive_vault_asset" in {t.name for t in mcp._tool_manager.list_tools()}
    assert "archive_vault_asset" not in {t.name for t in SUBAGENT_TOOLS_READONLY}
    assert "archive_vault_asset" not in {t.name for t in SUBAGENT_TOOLS_VAULT_READONLY}
    assert "archive_vault_asset" not in {t.name for t in SUBAGENT_TOOLS_VAULT_DRAFTER}
