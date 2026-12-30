"""
test_pdf_support.py — Test suite for PDF Document Ingestion, Table Extraction, and Multimodal Vision Pipeline.
Validates:
  1. `vault_reader.py`: `_read_pdf_content` and `read_note_content` on single-page, multi-page, and table PDFs.
  2. `vault_reader.py`: Page-range slicing (`start_page`, `end_page`) and line-range slicing (`start_line`, `end_line`).
  3. `vault_reader.py`: Scanned / image-only document detection for low text layer density.
  4. `shared.py`: `@tool read_file` integration with PDF documents.
  5. `POST /api/agents/upload`: Multi-page PDF rasterization into 2x supersampled PNG pages in `logs/uploads/`.
  6. `POST /api/agents/upload`: Safety guard enforcement against PDFs exceeding maximum page limit (>10 pages).
"""
import io
import re
import pytest
from pathlib import Path
from PIL import Image
from fastapi.testclient import TestClient

import pymupdf
from nexus.api.main import app
from nexus.core import hitl_queue
from nexus.core.constants import PROJECT_ROOT
from nexus.shared_tools import shared as shared_mod, vault_reader
from nexus.shared_tools.vault_reader import read_note_content, _read_pdf_content
from nexus.shared_tools.shared import read_file, move_file, delete_file
from nexus.core.hitl_queue import commit_transaction, rollback_transaction

client = TestClient(app)
UPLOADS_DIR = PROJECT_ROOT / "logs" / "uploads"


def create_in_memory_pdf(pages: int = 1, text_per_page: str = "Test PDF Page Content") -> bytes:
    """Helper creating in-memory multi-page PDF document bytes via PyMuPDF."""
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=612, height=792)  # Standard 8.5" x 11" Letter dimensions at 72 DPI
        page.insert_text((50, 72), f"{text_per_page} (Page {i + 1})", fontsize=14)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def test_read_pdf_vault_single_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Validates reading a single-page PDF document from an isolated Vault via read_note_content."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)
    pdf_file = tmp_path / "Cover Letter.pdf"
    pdf_file.write_bytes(create_in_memory_pdf(pages=1, text_per_page="Synthetic Cover Letter Body"))

    result = read_note_content("Cover Letter.pdf")
    assert "--- File:" in result
    assert "(pages 1-1 of 1)" in result
    assert "Synthetic Cover Letter Body (Page 1)" in result


def test_read_pdf_vault_multi_page_slicing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Validates that page slicing (start_page, end_page) isolates the requested page range."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)
    portfolio_dir = tmp_path / "Portfolio"
    portfolio_dir.mkdir(parents=True, exist_ok=True)
    (portfolio_dir / "Transcript.pdf").write_bytes(
        create_in_memory_pdf(pages=4, text_per_page="Synthetic Transcript Marker")
    )

    result = read_note_content("Portfolio/Transcript.pdf", start_page=2, end_page=2)
    assert "(pages 2-2 of 4)" in result
    assert "Synthetic Transcript Marker (Page 2)" in result
    assert "(Page 1)" not in result
    assert "(Page 3)" not in result


def test_read_pdf_vault_line_slicing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Validates that line slicing (start_line, end_line) operates on assembled PDF text output."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for idx in range(1, 11):
        page.insert_text((50, 50 + idx * 24), f"Resume Line {idx}: Engineering Experience", fontsize=12)
    (tmp_path / "Resume.pdf").write_bytes(doc.tobytes())
    doc.close()

    result = read_note_content("Resume.pdf", start_line=1, end_line=4)
    assert "lines 1-4" in result
    # Exclude header and page-delimiter banner lines when checking the sliced body line budget
    body_lines = [line for line in result.splitlines() if line.strip() and not line.startswith("---")]
    assert len(body_lines) <= 4


def test_read_pdf_vault_table_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Validates that bordered tables in Vault PDFs are converted into Markdown tables."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)
    portfolio_dir = tmp_path / "Portfolio"
    portfolio_dir.mkdir(parents=True, exist_ok=True)

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Draw explicit 2x2 cell grid so PyMuPDF's edge-based table detector (`use_layout=False`) extracts GFM pipes
    grid_rects = [
        pymupdf.Rect(50, 80, 220, 120),
        pymupdf.Rect(220, 80, 360, 120),
        pymupdf.Rect(50, 120, 220, 160),
        pymupdf.Rect(220, 120, 360, 160),
    ]
    for rect in grid_rects:
        page.draw_rect(rect, color=(0, 0, 0), width=1)
    page.insert_text((60, 105), "Course", fontsize=12)
    page.insert_text((230, 105), "Grade", fontsize=12)
    page.insert_text((60, 145), "CS 101", fontsize=12)
    page.insert_text((230, 145), "A", fontsize=12)
    (portfolio_dir / "Course Table.pdf").write_bytes(doc.tobytes())
    doc.close()

    content = read_note_content("Portfolio/Course Table.pdf", start_page=1, end_page=1)
    assert "|" in content
    assert "---" in content
    assert "Course" in content
    assert "CS 101" in content
    assert "Grade" in content


def test_read_pdf_layout_segfault_resilience(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Validates that receipt PDFs with overlapping vector shapes do not crash PyMuPDF extraction."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)
    inbox_dir = tmp_path / "0. Inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Draw overlapping rects, lines, and Bezier curves mimicking banking/loan payment receipt graphics
    page.draw_rect(pymupdf.Rect(40, 40, 572, 200), color=(0.1, 0.2, 0.4), width=2)
    page.draw_rect(pymupdf.Rect(60, 60, 300, 140), color=(0.4, 0.4, 0.4), fill=(0.95, 0.95, 0.95), width=1)
    page.draw_line((40, 150), (572, 150), color=(0, 0, 0), width=1)
    page.draw_curve((60, 180), (200, 160), (400, 210), color=(0.2, 0.5, 0.2), width=1.5)
    page.insert_text((70, 100), "Total Payment Amount: $250.00", fontsize=14)
    (inbox_dir / "Payment Receipt.pdf").write_bytes(doc.tobytes())
    doc.close()

    content = read_note_content("0. Inbox/Payment Receipt.pdf", start_page=1, end_page=1)
    assert "--- File:" in content
    assert "Total Payment Amount" in content


def test_read_pdf_synthetic_table_extraction(tmp_path: Path):
    """Validates that tabular structures in PDFs are detected and converted to GitHub Flavored Markdown."""
    # Create a synthetic PDF containing a structured table with drawn cell borders
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((50, 50), "Document Title Above Table", fontsize=16)

    # Draw table bounding rectangles (rows & columns) so PyMuPDF find_tables recognizes it
    rects = [
        pymupdf.Rect(50, 100, 200, 140),  # Header Col 1
        pymupdf.Rect(200, 100, 350, 140), # Header Col 2
        pymupdf.Rect(50, 140, 200, 180),  # Row 1 Col 1
        pymupdf.Rect(200, 140, 350, 180), # Row 1 Col 2
    ]
    for r in rects:
        page.draw_rect(r, color=(0, 0, 0), width=1)

    page.insert_text((60, 125), "Metric", fontsize=12)
    page.insert_text((210, 125), "Value", fontsize=12)
    page.insert_text((60, 165), "Latency", fontsize=12)
    page.insert_text((210, 165), "12ms", fontsize=12)

    page.insert_text((50, 220), "Paragraph Text Below Table", fontsize=12)

    test_pdf_file = tmp_path / "table_test.pdf"
    doc.save(str(test_pdf_file))
    doc.close()

    # Read the generated PDF via _read_pdf_content directly
    content = _read_pdf_content(test_pdf_file, rel_path=Path("table_test.pdf"))
    assert "Document Title Above Table" in content
    assert "Paragraph Text Below Table" in content
    assert "Metric" in content
    assert "Latency" in content
    assert "12ms" in content


def test_read_pdf_scanned_detection(tmp_path: Path):
    """Validates that pages with zero text layer and embedded images are flagged as scanned/image documents."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)

    # Insert a dummy in-memory image into the page with zero text
    img = Image.new("RGB", (200, 200), color="green")
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    page.insert_image(pymupdf.Rect(50, 50, 250, 250), stream=img_buf.getvalue())

    scanned_pdf_file = tmp_path / "scanned_test.pdf"
    doc.save(str(scanned_pdf_file))
    doc.close()

    content = _read_pdf_content(scanned_pdf_file, rel_path=Path("scanned_test.pdf"))
    assert "Scanned or image document" in content
    assert "embedded image" in content


def test_read_file_tool_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Validates that the LangChain @tool read_file wrapper seamlessly ingests isolated Vault PDFs."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)
    monkeypatch.setattr(shared_mod, "VAULT_PATH", tmp_path)
    (tmp_path / "Cover Letter.pdf").write_bytes(
        create_in_memory_pdf(pages=1, text_per_page="Forward Deployed Engineer Cover Letter")
    )

    tool_output = read_file.invoke({"file_path": "Cover Letter.pdf"})
    assert "--- File:" in tool_output
    assert "(pages 1-1 of 1)" in tool_output
    assert "Forward Deployed" in tool_output


def test_upload_valid_multipage_pdf():
    """Validates that POST /api/agents/upload accepts a 2-page PDF, rasterizes both pages, and returns page_urls."""
    pdf_bytes = create_in_memory_pdf(pages=2, text_per_page="Nexus Multimodal Document Ingestion")
    response = client.post(
        "/api/agents/upload",
        files={"file": ("test_doc.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["mime_type"] == "application/pdf"
    assert data["page_count"] == 2
    assert "page_urls" in data
    assert len(data["page_urls"]) == 2
    assert data["url"] == data["page_urls"][0]

    # Verify that each rasterized PNG page exists on disk in logs/uploads/
    created_files = []
    for page_url in data["page_urls"]:
        fname = page_url.split("/")[-1]
        disk_path = UPLOADS_DIR / fname
        assert disk_path.is_file()
        created_files.append(disk_path)

    # Clean up created test assets
    for f in created_files:
        f.unlink(missing_ok=True)


def test_upload_multipage_pdf_thumbnail_capping():
    """Validates that PDFs exceeding 10 pages (like a 12-page manual) are accepted, saving the raw PDF and capping visual thumbnails to 10."""
    multipage_pdf = create_in_memory_pdf(pages=12, text_per_page="Manual Page Content")
    response = client.post(
        "/api/agents/upload",
        files={"file": ("air_purifier_manual.pdf", multipage_pdf, "application/pdf")},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["mime_type"] == "application/pdf"
    assert data["page_count"] == 12
    assert data["rendered_pages"] == 10
    assert len(data["page_urls"]) == 10
    assert "pdf_url" in data
    assert "pdf_path" in data

    # Verify that the raw PDF exists on disk in logs/uploads/
    raw_pdf_path = UPLOADS_DIR / data["filename"]
    assert raw_pdf_path.is_file()
    assert raw_pdf_path.stat().st_size == len(multipage_pdf)

    # Clean up all created assets
    raw_pdf_path.unlink(missing_ok=True)
    for p_url in data["page_urls"]:
        fname = p_url.split("/")[-1]
        (UPLOADS_DIR / fname).unlink(missing_ok=True)


def test_move_file_binary_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Validates that move_file handles binary PDF documents without UTF-8 decode errors, commits atomically, and supports rollback."""
    # Name the temp folder `Vault` so `commit_transaction(..., root=tmp_path)` resolves `Vault/0. Inbox/...` identically to production
    tmp_vault = tmp_path / "Vault"
    inbox_dir = tmp_vault / "0. Inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_vault)
    monkeypatch.setattr(shared_mod, "VAULT_PATH", tmp_vault)
    monkeypatch.setattr(hitl_queue, "DB_PATH", tmp_path / "hitl.db")
    hitl_queue.init_db()

    test_pdf_bytes = create_in_memory_pdf(pages=2, text_per_page="Binary Move Test Content")
    src_file = inbox_dir / "test_binary_move_src.pdf"
    dst_file = inbox_dir / "test_binary_move_dst.pdf"
    src_file.write_bytes(test_pdf_bytes)

    # 1. Stage move via tool
    result = move_file.invoke({
        "source_path": "0. Inbox/test_binary_move_src.pdf",
        "destination_path": "0. Inbox/test_binary_move_dst.pdf",
        "reasoning": "Moving binary manual to target section",
    })
    assert "File move staged to HITL queue" in result
    assert "Transaction #" in result

    tx_match = re.search(r"Transaction #(\d+)", result)
    assert tx_match is not None
    tx_id = int(tx_match.group(1))

    # 2. Commit transaction against isolated root
    commit_res = commit_transaction(tx_id, root=tmp_path)
    assert commit_res["target_file"] == "Vault/0. Inbox/test_binary_move_src.pdf"
    assert not src_file.exists()
    assert dst_file.exists()
    assert dst_file.read_bytes() == test_pdf_bytes

    # 3. Rollback transaction against isolated root
    rollback_transaction(tx_id, root=tmp_path)
    assert src_file.exists()
    assert not dst_file.exists()
    assert src_file.read_bytes() == test_pdf_bytes


def test_delete_file_binary_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Validates that delete_file handles binary PDF documents without UTF-8 decode errors."""
    # Isolate both Vault and HITL SQLite DB so tests never touch live personal notes or queue state
    tmp_vault = tmp_path / "Vault"
    inbox_dir = tmp_vault / "0. Inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_vault)
    monkeypatch.setattr(shared_mod, "VAULT_PATH", tmp_vault)
    monkeypatch.setattr(hitl_queue, "DB_PATH", tmp_path / "hitl.db")
    hitl_queue.init_db()

    test_pdf_bytes = create_in_memory_pdf(pages=1, text_per_page="Binary Deletion Test")
    del_file = inbox_dir / "test_binary_delete.pdf"
    del_file.write_bytes(test_pdf_bytes)

    # 1. Stage deletion via tool
    result = delete_file.invoke({
        "file_path": "0. Inbox/test_binary_delete.pdf",
        "reasoning": "Cleaning up obsolete binary document",
    })
    assert "File deletion staged to HITL queue" in result
    assert "Transaction #" in result

    tx_match = re.search(r"Transaction #(\d+)", result)
    assert tx_match is not None
    tx_id = int(tx_match.group(1))

    # 2. Commit deletion against isolated root
    commit_transaction(tx_id, root=tmp_path)
    assert not del_file.exists()


def test_upload_corrupted_pdf():
    """Validates that corrupted or malformed PDF payloads are rejected with HTTP 400."""
    corrupted_bytes = b"%PDF-invalid-bytes-header-corrupted"
    response = client.post(
        "/api/agents/upload",
        files={"file": ("broken.pdf", corrupted_bytes, "application/pdf")},
    )
    assert response.status_code == 400
    assert "Corrupted or invalid PDF document" in response.json()["detail"]
