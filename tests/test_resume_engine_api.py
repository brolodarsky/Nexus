"""
test_resume_engine_api.py — Unit and integration tests for the Resume Engine API and service.
Tests document discovery, safe path resolution, document reading, saving, and endpoint responses.
"""

import json
import os
import subprocess
import pytest
from pathlib import Path
from fastapi.testclient import TestClient

from nexus.api.main import app
from nexus.shared_tools.resume_engine import render_docx as render_docx_mod
from nexus.shared_tools.resume_engine import service


@pytest.fixture
def client():
    """Create FastAPI test client instance for testing HTTP routes."""
    return TestClient(app)


def test_list_documents_discovers_portfolio():
    """Verify service.list_documents returns portfolio resumes and cover letters."""
    docs = service.list_documents()
    assert isinstance(docs, list)
    assert len(docs) > 0

    first = docs[0]
    assert "id" in first
    assert "name" in first
    assert "category" in first
    assert first["category"] in ("resume", "cover_letter")
    assert "path" in first
    assert Path(first["path"]).exists()
    assert "size_bytes" in first
    assert "modified_at" in first


def test_get_document_content():
    """Verify service.get_document returns valid markdown source and metrics."""
    docs = service.list_documents()
    assert len(docs) > 0
    target = docs[0]["path"]

    doc = service.get_document(target)
    assert doc["name"] == docs[0]["name"]
    assert "content" in doc
    assert isinstance(doc["content"], str)
    assert len(doc["content"]) > 0
    assert doc["lines_count"] > 0
    assert doc["words_count"] > 0


def test_safe_path_traversal_guard():
    """Verify that path traversal attempts outside the portfolio directory raise ValueError."""
    # Attempting to access sensitive system files or files outside Portfolio should raise ValueError
    with pytest.raises(ValueError, match="Access denied"):
        service.get_document("../../../../.env")

    with pytest.raises(ValueError, match="Access denied"):
        service.get_document("C:/Windows/System32/drivers/etc/hosts")


def test_api_get_resume_documents(client):
    """Verify GET /api/tools/resume/documents returns 200 with structured document array."""
    resp = client.get("/api/tools/resume/documents")
    assert resp.status_code == 200
    data = resp.json()
    assert "documents" in data
    assert "total" in data
    assert data["total"] == len(data["documents"])
    assert data["total"] > 0


def test_api_get_resume_document_detail(client):
    """Verify GET /api/tools/resume/document returns 200 with raw content and counts."""
    docs_resp = client.get("/api/tools/resume/documents")
    first_path = docs_resp.json()["documents"][0]["path"]

    detail_resp = client.get("/api/tools/resume/document", params={"path": first_path})
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert "content" in detail
    assert "lines_count" in detail
    assert "words_count" in detail
    assert detail["path"] == first_path


def test_api_document_not_found(client):
    """Verify GET /api/tools/resume/document returns 404 for nonexistent document within portfolio."""
    non_existent = str(service.PORTFOLIO_DIR / "Resumes" / "NonExistentResume123.md")
    resp = client.get("/api/tools/resume/document", params={"path": non_existent})
    assert resp.status_code == 404


def test_api_document_forbidden_traversal(client):
    """Verify GET /api/tools/resume/document returns 403 for paths attempting to escape portfolio."""
    resp = client.get("/api/tools/resume/document", params={"path": "../../../../../AGENTS.md"})
    assert resp.status_code == 403


def test_api_stream_pdf_file(client):
    """Verify GET /api/tools/resume/file returns application/pdf for an existing compiled resume."""
    docs_resp = client.get("/api/tools/resume/documents")
    compiled_doc = next((d for d in docs_resp.json()["documents"] if d["has_pdf"]), None)

    if compiled_doc:
        resp = client.get("/api/tools/resume/file", params={"path": compiled_doc["path"], "format": "pdf"})
        assert resp.status_code == 200
        assert "application/pdf" in resp.headers.get("content-type", "")


def test_resolve_output_stem_variants(tmp_path):
    """Verify YAML frontmatter `output_filename` resolution, extension stripping, and safety fallbacks."""
    md_path = tmp_path / "Resume - Source.md"

    # Plain unquoted value
    assert service.resolve_output_stem(md_path, "---\noutput_filename: Custom_Name\n---\n# Body\n") == "Custom_Name"
    # Double- and single-quoted values
    assert service.resolve_output_stem(md_path, '---\noutput_filename: "Quoted_Double"\n---\n# Body\n') == "Quoted_Double"
    assert service.resolve_output_stem(md_path, "---\noutput_filename: 'Quoted_Single'\n---\n# Body\n") == "Quoted_Single"
    # Accidental .pdf / .docx suffix stripping
    assert service.resolve_output_stem(md_path, "---\noutput_filename: Export_With_Ext.pdf\n---\n") == "Export_With_Ext"
    assert service.resolve_output_stem(md_path, "---\noutput_filename: Export_With_Ext.DOCX\n---\n") == "Export_With_Ext"
    # Missing frontmatter or missing key falls back to source stem
    assert service.resolve_output_stem(md_path, "# No Frontmatter\n") == "Resume - Source"
    assert service.resolve_output_stem(md_path, "---\ntags: [resume]\n---\n# Body\n") == "Resume - Source"

    # Unsafe path traversal / illegal filename characters fall back to source stem
    for bad_value in ("../evil", "sub/dir", "bad:name", ".hidden", ""):
        content = f"---\noutput_filename: '{bad_value}'\n---\n# Body\n"
        assert service.resolve_output_stem(md_path, content) == "Resume - Source"


def test_render_docx_honors_output_filename(tmp_path, monkeypatch):
    """Verify render_docx writes <output_filename>.docx to source dir and Downloads."""
    downloads_dir = tmp_path / "Downloads"
    downloads_dir.mkdir()
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    source_dir = tmp_path / "portfolio"
    source_dir.mkdir()
    md_path = source_dir / "Resume - Draft.md"
    md_path.write_text(
        "---\noutput_filename: Custom_Export_Resume\n---\n# Jane Doe\n## Summary\n- Built systems.\n",
        encoding="utf-8",
    )

    render_docx_mod.render_docx(str(md_path))

    assert (source_dir / "Custom_Export_Resume.docx").exists()
    assert (downloads_dir / "Custom_Export_Resume.docx").exists()
    assert not (source_dir / "Resume - Draft.docx").exists()


def test_render_js_honors_output_filename_and_keeps_source_metrics_key(tmp_path):
    """Verify render.js writes <output_filename>.pdf while keeping metrics.file as the source .md stem."""
    downloads_dir = tmp_path / "Downloads"
    downloads_dir.mkdir()

    source_dir = tmp_path / "portfolio"
    source_dir.mkdir()
    md_path = source_dir / "Resume - Draft.md"
    md_path.write_text(
        "---\noutput_filename: Custom_Export_Resume\n---\n# Jane Doe\n## Summary\n- Built systems.\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["USERPROFILE"] = str(tmp_path)
    proc = subprocess.run(
        ["node", "render.js", str(md_path)],
        cwd=str(service.ENGINE_DIR),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )

    assert (source_dir / "Custom_Export_Resume.pdf").exists()
    assert (downloads_dir / "Custom_Export_Resume.pdf").exists()
    assert not (source_dir / "Resume - Draft.pdf").exists()

    metrics_line = next(line for line in proc.stdout.splitlines() if "[METRICS_JSON]" in line)
    metrics = json.loads(metrics_line.split("[METRICS_JSON]", 1)[1].strip())
    assert len(metrics) == 1
    assert metrics[0]["file"] == "Resume - Draft"


def test_canonical_resumes_output_filenames_and_download_headers(client):
    """Verify canonical Vault resumes expose clean output_filename and Content-Disposition names."""
    expected_map = {
        "Resume - Technical": "William_Volodarsky_Resume_Technical",
        "Resume - Sales & Solutions Engineering": "William_Volodarsky_Resume_Solutions_Engineering",
    }

    docs = {d["name"]: d for d in service.list_documents()}
    for source_name, expected_stem in expected_map.items():
        assert source_name in docs
        doc_summary = docs[source_name]
        assert doc_summary["output_filename"] == expected_stem
        assert doc_summary["has_pdf"] is True
        assert Path(doc_summary["pdf_path"]).name == f"{expected_stem}.pdf"

        detail = service.get_document(doc_summary["path"])
        assert detail["output_filename"] == expected_stem
        assert Path(detail["pdf_path"]).name == f"{expected_stem}.pdf"

        resolved_path, mime, download_name = service.resolve_document_file(doc_summary["path"], "pdf")
        assert mime == "application/pdf"
        assert resolved_path.name == f"{expected_stem}.pdf"
        assert download_name == f"{expected_stem}.pdf"

        resp = client.get(
            "/api/tools/resume/file",
            params={"path": doc_summary["path"], "format": "pdf", "download": "true"},
        )
        assert resp.status_code == 200
        assert f'filename="{expected_stem}.pdf"' in resp.headers.get("content-disposition", "")
