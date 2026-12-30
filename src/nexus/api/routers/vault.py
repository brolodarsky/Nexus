"""
vault.py — Vault exploration routes.
Exposes the Vault's structure and note contents over HTTP for the Control Panel.
"""
import asyncio
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
import os
import re
from pathlib import Path
from nexus.core.constants import VAULT_PATH, IGNORE_DIRS
from nexus.core.vault_sync import get_vault_sync_status, sync_vault_repo

router = APIRouter()


# ── Response Models ───────────────────────────────────────────

class VaultStructureResponse(BaseModel):
    tree: str
    path: str | None


class NoteContentResponse(BaseModel):
    path: str
    content: str


class SearchResult(BaseModel):
    results: str
    keyword: str
    path: str | None


class VaultSyncRequest(BaseModel):
    push: bool = True
    dry_run: bool = False


# ── Private Vault Git Sync Routes (Authenticated) ────────────

@router.get("/sync/status")
async def vault_sync_status():
    """Return full diagnostic status for the automated private `Vault/.git` sync engine."""
    return await asyncio.to_thread(get_vault_sync_status, include_scheduled_task=True)


@router.post("/sync")
async def trigger_vault_sync(body: VaultSyncRequest | None = None):
    """Run an immediate private `Vault/.git` sync (commit/push or dry-run preview)."""
    eff_body = body or VaultSyncRequest()
    return await asyncio.to_thread(
        sync_vault_repo,
        trigger="api",
        push=eff_body.push,
        dry_run=eff_body.dry_run,
    )


# ── Routes ────────────────────────────────────────────────────

@router.get("/structure", response_model=VaultStructureResponse)
async def get_vault_structure(path: str | None = Query(default=None)):
    """
    Returns an indented tree of the vault directory structure.
    Without a path, returns top-level folders only.
    With a path, returns folders AND files in that subtree.
    """
    resolved_vault = VAULT_PATH.resolve()
    if path:
        clean_path = path.strip()
        if (
            clean_path.startswith(("/", "\\"))
            or os.path.isabs(clean_path)
            or bool(re.match(r"^[a-zA-Z]:", clean_path))
            or Path(clean_path).is_absolute()
            or bool(Path(clean_path).drive)
        ):
            raise HTTPException(status_code=400, detail="Invalid directory path.")
        safe_path = (resolved_vault / clean_path).resolve()
        if not safe_path.is_relative_to(resolved_vault):
            raise HTTPException(status_code=400, detail="Invalid directory path.")

    try:
        from nexus.shared_tools.vault_reader import get_directory_tree
        tree = get_directory_tree(path=path, show_files=path is not None)
        if tree.startswith("Error:"):
            raise HTTPException(status_code=400, detail=tree)
        return VaultStructureResponse(tree=tree, path=path)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to read vault structure: {str(e)}",
        )


@router.get("/note", response_model=NoteContentResponse)
async def get_note(path: str = Query(..., description="Relative path from Vault root")):
    """
    Reads a specific note's contents from the Vault.
    """
    if not path.strip():
        raise HTTPException(status_code=400, detail="Path cannot be empty.")

    clean_path = path.strip()
    if (
        clean_path.startswith(("/", "\\"))
        or os.path.isabs(clean_path)
        or bool(re.match(r"^[a-zA-Z]:", clean_path))
        or Path(clean_path).is_absolute()
        or bool(Path(clean_path).drive)
    ):
        raise HTTPException(status_code=400, detail=f"Invalid note path: '{path}'")

    try:
        from nexus.shared_tools.vault_reader import read_note_content, resolve_vault_note_path

        # Resolve and sandbox-check the note path before reading from disk.
        # Reading Markdown/text notes directly here (instead of calling `read_note_content()`)
        # avoids injecting LLM-only tool headers (`--- File: ... ---`, `[Description: ...]`) and
        # 250-line truncation caps into the human GUI reader.
        resolved_path, err = resolve_vault_note_path(path)
        if err or resolved_path is None:
            detail = err or f"File not found: {path}"
            if detail.startswith("File not found"):
                raise HTTPException(status_code=404, detail=detail)
            raise HTTPException(status_code=400, detail=detail)

        if resolved_path.suffix.lower() == ".pdf":
            content = read_note_content(path, apply_default_cap=False)
        else:
            # `utf-8-sig` strips any leading UTF-8 BOM (`\ufeff`) so YAML `---` fences stay at offset 0.
            content = resolved_path.read_text(encoding="utf-8-sig")

        # Normalize bare wikilinks (e.g. "Protocol - Outreach Channels & Contact Research") and
        # "Vault/"-prefixed inputs to their canonical Vault-relative POSIX path so GUI breadcrumbs
        # and sidebar navigation reflect the note's real location on disk.
        resolved_vault = VAULT_PATH.resolve()
        if resolved_path.is_relative_to(resolved_vault):
            canonical_rel_path = resolved_path.relative_to(resolved_vault).as_posix()
        else:
            # Defensive fallback when tests monkeypatch `vault_reader.VAULT_PATH` without patching `vault.VAULT_PATH`.
            import nexus.shared_tools.vault_reader as _vault_reader

            canonical_rel_path = resolved_path.relative_to(_vault_reader.VAULT_PATH.resolve()).as_posix()

        return NoteContentResponse(path=canonical_rel_path, content=content)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to read note: {str(e)}",
        )


@router.get("/search", response_model=SearchResult)
async def search_vault(
    keyword: str = Query(..., description="Search term"),
    path: str | None = Query(default=None, description="Optional folder scope"),
):
    """
    Searches notes in the vault for a keyword. Optionally scoped to a folder.
    """
    if not keyword.strip():
        raise HTTPException(status_code=400, detail="Keyword cannot be empty.")

    resolved_vault = VAULT_PATH.resolve()
    if path:
        clean_path = path.strip()
        if (
            clean_path.startswith(("/", "\\"))
            or os.path.isabs(clean_path)
            or bool(re.match(r"^[a-zA-Z]:", clean_path))
            or Path(clean_path).is_absolute()
            or bool(Path(clean_path).drive)
        ):
            raise HTTPException(status_code=400, detail="Invalid folder path.")
        safe_path = (resolved_vault / clean_path).resolve()
        if not safe_path.is_relative_to(resolved_vault):
            raise HTTPException(status_code=400, detail="Invalid folder path.")

    try:
        from nexus.shared_tools.vault_reader import search_within
        results = search_within(keyword, root_path=path)
        if results.startswith("Error:"):
            raise HTTPException(status_code=400, detail=results)
        return SearchResult(results=results, keyword=keyword, path=path)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Search failed: {str(e)}",
        )


class VaultEntry(BaseModel):
    name: str
    path: str
    type: str
    size: int | None = None
    mtime: float | None = None


# VaultNoteSummary: models lightweight metadata for all markdown notes across the Vault
# Used by the GUI Home page to support instant fuzzy-search, folder filtering, and note pinning
class VaultNoteSummary(BaseModel):
    name: str                   # Base filename with extension (e.g. "Goals.md")
    title: str                  # Clean display title stripped of ".md" extension (e.g. "Goals")
    path: str                   # Vault-relative path using forward slashes (e.g. "1. Core/1.1. Philosophy & Personal North Star/Goals.md")
    folder: str                 # Vault-relative parent directory (e.g. "1. Core/1.1. Philosophy & Personal North Star") or "Vault Root"
    size: int | None = None     # File size in bytes (None if inaccessible)
    mtime: float | None = None  # POSIX timestamp of last modification in seconds since epoch


@router.get("/notes", response_model=list[VaultNoteSummary])
async def list_all_notes():
    """
    Returns a flat list of all markdown notes in the Vault, sorted alphabetically by path.
    Enables rapid client-side search, filtering, and selection for pinned notes on the Home page.
    """
    notes: list[VaultNoteSummary] = []
    resolved_vault = VAULT_PATH.resolve()
    try:
        # os.walk: Recursively traverses directory tree; modifying dirs[:] in-place prunes ignored folders from traversal
        for root, dirs, files in os.walk(resolved_vault):
            dirs[:] = [
                d for d in dirs
                if d not in IGNORE_DIRS
                and not d.startswith(".")
                and (Path(root) / d).resolve().is_relative_to(resolved_vault)
            ]
            for file in files:
                if file.endswith(".md"):
                    full_path = (Path(root) / file).resolve()
                    if not full_path.is_relative_to(resolved_vault):
                        continue
                    # Normalizing to forward slashes ensures cross-platform consistency between Windows and Unix
                    rel_path = str(full_path.relative_to(resolved_vault)).replace("\\", "/")
                    folder_rel = str(Path(root).resolve().relative_to(resolved_vault)).replace("\\", "/")
                    if folder_rel == ".":
                        folder_rel = "Vault Root"
                    stat = full_path.stat()
                    # Strip .md suffix for clean display title
                    clean_title = file[:-3] if file.endswith(".md") else file
                    notes.append(VaultNoteSummary(
                        name=file,
                        title=clean_title,
                        path=rel_path,
                        folder=folder_rel,
                        size=stat.st_size,
                        mtime=stat.st_mtime,
                    ))
        # Deterministic case-insensitive alphabetical sort by relative path
        notes.sort(key=lambda n: n.path.lower())
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to scan notes: {str(e)}")

    return notes


@router.get("/list", response_model=list[VaultEntry])
async def list_vault(path: str | None = Query(default=None)):
    """
    Lists the entries of a specific vault directory as a JSON list.
    """
    resolved_vault = VAULT_PATH.resolve()
    target_dir = resolved_vault
    if path:
        clean_path = path.strip()
        # Reject absolute and drive-letter paths upfront
        if (
            clean_path.startswith(("/", "\\"))
            or os.path.isabs(clean_path)
            or bool(re.match(r"^[a-zA-Z]:", clean_path))
            or Path(clean_path).is_absolute()
            or bool(Path(clean_path).drive)
        ):
            raise HTTPException(status_code=400, detail="Invalid directory path")
        # Prevent directory traversal attacks by resolving both sides
        safe_path = (resolved_vault / clean_path).resolve()
        if not safe_path.is_relative_to(resolved_vault):
            raise HTTPException(status_code=400, detail="Invalid directory path")
        target_dir = safe_path

    if not target_dir.exists() or not target_dir.is_dir():
        raise HTTPException(status_code=404, detail="Directory not found")

    entries = []
    try:
        for item in sorted(target_dir.iterdir(), key=lambda e: (e.is_file(), e.name.lower())):
            # Skip items resolving outside the vault (symlink protection)
            if not item.resolve().is_relative_to(resolved_vault):
                continue

            if item.is_dir() and item.name in IGNORE_DIRS:
                continue
            
            if item.name.startswith("."):
                continue

            rel_path = str(item.resolve().relative_to(resolved_vault)).replace("\\", "/")
            entry_type = "directory" if item.is_dir() else "file"
            
            if entry_type == "file" and not item.name.endswith(".md"):
                continue

            entries.append(VaultEntry(
                name=item.name,
                path=rel_path,
                type=entry_type,
                size=item.stat().st_size if item.is_file() else None,
                mtime=item.stat().st_mtime if item.is_file() else None,
            ))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list directory: {str(e)}")

    return entries
