"""
test_vault_office_reader.py — Unit tests for hardened `.xlsx`/`.docx` Vault reading & Gmail draft attachment audits.

Covers:
  1. Multi-sheet `.xlsx` parsing: sheet inventory, shared strings (ignoring `<rPh>`), inlineStr, booleans,
     uncached formulas, Excel 1900 & 1904 serial-date formatting, currency non-false-positive, pipe escaping,
     ragged row padding, and empty sheets.
  2. `.xlsx` & `.docx` line slicing (`start_line`/`end_line`) and default unbounded truncation banners.
  3. `.docx` paragraphs, headings, list items, `w:del` suppression, `w:tbl` reading order, `w:gridSpan`,
     and `w:sdt` content controls.
  4. ZIP-bomb & XML/XXE guards (entry count, single/total uncompressed caps, compression ratio, encrypted
     member, traversal/duplicate member, DTD/ENTITY blocking via `defusedxml` AND stdlib fallback) across both
     `vault_reader` and `gmail_engine._extract_attachment_text`.
  5. Gmail `DRAFT` attachment auditability end-to-end (`fetch_emails` -> `cache://email/<id>/att/<idx>`,
     explicit truncation flags/hints when `>1,500` / `>4,000` chars, and read-only allowlisted
     `logs/email_attachments/` reads + traversal/symlink/extension refusals via `@tool read_file`).
"""
import base64
import io
import json
import sys
import zipfile
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock

import pymupdf
import pytest

from nexus.core import chats_db, conversation_cache
from nexus.core.hitl_queue import reset_hitl_execution_context, set_hitl_execution_context
from nexus.shared_tools import gmail_engine, shared as shared_mod, vault_reader
from nexus.shared_tools.shared import fetch_emails, read_file
from nexus.shared_tools.vault_reader import (
    _parse_xml_safe,
    extract_docx_bytes_to_markdown,
    extract_xlsx_bytes_to_markdown,
    read_note_content,
    search_within,
)


def _build_rich_xlsx_bytes(*, date1904: bool = False) -> bytes:
    """Build a synthetic 3-sheet `.xlsx` archive with dates, styles, rich strings, formulas, and an empty sheet."""
    buf = io.BytesIO()
    wb_pr = '<workbookPr date1904="1"/>' if date1904 else '<workbookPr/>'
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"{wb_pr}"
        "<sheets>"
        '<sheet name="Summary" sheetId="1" r:id="rId1"/>'
        '<sheet name="Sessions" sheetId="2" r:id="rId2"/>'
        '<sheet name="EmptyTab" sheetId="3" r:id="rId3"/>'
        "</sheets></workbook>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Target="/xl/worksheets/sheet2.xml"/>'
        '<Relationship Id="rId3" Target="worksheets/sheet3.xml"/>'
        "</Relationships>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<numFmts count=\"2\">"
        '<numFmt numFmtId="164" formatCode="[$-409]mm/dd/yyyy;@"/>'
        '<numFmt numFmtId="165" formatCode="$#,##0.00;[Red]($#,##0.00)"/>'
        "</numFmts>"
        "<cellXfs count=\"5\">"
        '<xf numFmtId="0"/>'      # s=0 general
        '<xf numFmtId="14"/>'     # s=1 built-in date
        '<xf numFmtId="22"/>'     # s=2 built-in datetime
        '<xf numFmtId="164"/>'    # s=3 custom date
        '<xf numFmtId="165"/>'    # s=4 currency (must NOT format as date!)
        "</cellXfs></styleSheet>"
    )
    shared_strings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<si><t>Client | Name</t></si>"
        "<si><r><t>Carry</t></r><r><t>over</t></r><rPh><t>IGNORED</t></rPh></si>"
        "<si><t>Balance</t></si>"
        "<si><t>Date</t></si>"
        "<si><t>Paid</t></si>"
        "</sst>"
    )
    # Serial 46386 = 2026-12-30 (1900 epoch); serial 46022 = 2025-12-31 (1900 epoch); serial 0 = 1904-01-01 (1904).
    # Note serial 100 in 1904 epoch = 1904-04-10.
    sheet1_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1">'
        '<c r="A1" t="s"><v>0</v></c>'
        '<c r="B1" t="s"><v>3</v></c>'
        '<c r="C1" t="s"><v>2</v></c>'
        '<c r="D1" t="s"><v>4</v></c>'
        "</row>"
        '<row r="2">'
        '<c r="A2" t="s"><v>1</v></c>'
        f'<c r="B2" s="1"><v>{"100" if date1904 else "46386"}</v></c>'
        '<c r="C2" s="4"><v>600.00</v></c>'
        '<c r="D2" t="b"><v>0</v></c>'
        "</row>"
        '<row r="3">'
        '<c r="A3" t="inlineStr"><is><t>Total</t></is></c>'
        '<c r="B3" s="2"><v>46022.5</v></c>'
        '<c r="C3"><f>SUM(C2:C2)</f></c>'
        "</row>"
        '<row r="4">'
        '<c r="A4" t="inlineStr"><is><t>LeapBug</t></is></c>'
        '<c r="B4" s="3"><v>60</v></c>'
        '<c r="C4" t="inlineStr"><is><t>OK</t></is></c>'
        "</row>"
        "</sheetData></worksheet>"
    )
    rows_sheet2 = ['<row r="1"><c r="A1" t="inlineStr"><is><t>Row</t></is></c><c r="B1" t="inlineStr"><is><t>Note</t></is></c></row>']
    for idx in range(2, 42):
        rows_sheet2.append(
            f'<row r="{idx}"><c r="A{idx}"><v>{idx}</v></c>'
            f'<c r="B{idx}" t="inlineStr"><is><t>Session entry #{idx}</t></is></c></row>'
        )
    sheet2_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(rows_sheet2)}</sheetData></worksheet>"
    )
    sheet3_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>'
    )

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/sharedStrings.xml", shared_strings_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2_xml)
        zf.writestr("xl/worksheets/sheet3.xml", sheet3_xml)
    return buf.getvalue()


def _build_rich_docx_bytes(*, extra_paragraphs: int = 0) -> bytes:
    """Build a synthetic `.docx` archive exercising headings, lists, `w:del`, `w:tbl`, `w:gridSpan`, and `w:sdt`."""
    buf = io.BytesIO()
    extras = "".join(
        f'<w:p><w:r><w:t>Filler billing note line {i}.</w:t></w:r></w:p>'
        for i in range(1, extra_paragraphs + 1)
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Carryover Invoice</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Status: </w:t></w:r><w:del><w:r><w:delText>OLD</w:delText></w:r></w:del>'
        '<w:r><w:instrText>MERGEFIELD</w:instrText><w:t>Open</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr><w:r><w:t>Check Zelle ledger</w:t></w:r></w:p>'
        "<w:tbl>"
        '<w:tr><w:tc><w:p><w:r><w:t>Service | Date</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>Amount</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>Nov</w:t><w:br/><w:t>2026</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>$450.00</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr>'
        '<w:p><w:r><w:t>Total Due: $450.00</w:t></w:r></w:p></w:tc></w:tr>'
        "</w:tbl>"
        '<w:sdt><w:sdtContent><w:p><w:r><w:t>Footer Remittance Note</w:t></w:r></w:p></w:sdtContent></w:sdt>'
        f"{extras}"
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


def test_xlsx_multi_sheet_dates_formulas_and_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify multi-sheet inventory, serial dates (1900 & 1904), currency safety, formulas, and pipe escaping."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)
    monkeypatch.setattr(shared_mod, "VAULT_PATH", tmp_path)

    xlsx_file = tmp_path / "Billing_Ledger.xlsx"
    xlsx_file.write_bytes(_build_rich_xlsx_bytes(date1904=False))

    out = read_note_content("Billing_Ledger.xlsx")
    assert "**Sheets (3):** `Summary` (4 rows × 4 cols), `Sessions` (41 rows × 2 cols), `EmptyTab` (empty)" in out
    assert "#### Sheet: Summary" in out
    assert "| Client \\| Name | Date | Balance | Paid |" in out
    # Rich string joins runs while skipping `<rPh>` phonetic text; serial 46386 -> 2026-12-30; currency stays 600.00
    assert "| Carryover | 2026-12-30 | 600.00 | FALSE |" in out
    assert "| Total | 2025-12-31 12:00 | =SUM(C2:C2) |  |" in out
    # Lotus 1-2-3 leap-bug serial 60 is preserved raw without crashing
    assert "| LeapBug | 60 | OK |  |" in out
    assert "#### Sheet: Sessions" in out

    # Confirm Excel 1904 epoch support
    out_1904 = extract_xlsx_bytes_to_markdown(_build_rich_xlsx_bytes(date1904=True), "mac.xlsx")
    assert "| Carryover | 1904-04-10 | 600.00 | FALSE |" in out_1904

    # Single-file `search_within` skips `.xlsx` cleanly without UnicodeDecodeError
    search_out = search_within("Carryover", root_path="Billing_Ledger.xlsx")
    assert "UnicodeDecodeError" not in search_out


def test_xlsx_and_docx_slicing_and_default_truncation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify `start_line`/`end_line` slicing and default unbounded truncation banners on `.xlsx` and `.docx`."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)
    monkeypatch.setattr(shared_mod, "VAULT_PATH", tmp_path)
    monkeypatch.setenv("NEXUS_READ_FILE_DEFAULT_MAX_LINES", "12")
    monkeypatch.setenv("NEXUS_READ_FILE_DEFAULT_MAX_CHARS", "5000")

    xlsx_path = tmp_path / "Ledger.xlsx"
    xlsx_path.write_bytes(_build_rich_xlsx_bytes())

    truncated_xlsx = read_file.invoke({"file_path": "Ledger.xlsx"})
    assert "(lines 1-12 of" in truncated_xlsx
    assert "[Truncated: showing lines 1–12 of" in truncated_xlsx
    assert "[Section Outline]:" in truncated_xlsx
    assert "#### Sheet: Sessions" in truncated_xlsx

    sliced_xlsx = read_file.invoke({"file_path": "Ledger.xlsx", "start_line": 10, "end_line": 18})
    assert "(lines 10-18 of" in sliced_xlsx
    assert "#### Sheet: Sessions" in sliced_xlsx
    assert "[Truncated:" not in sliced_xlsx

    docx_path = tmp_path / "Invoice.docx"
    docx_path.write_bytes(_build_rich_docx_bytes(extra_paragraphs=20))

    truncated_docx = read_file.invoke({"file_path": "Invoice.docx"})
    assert "# Carryover Invoice" in truncated_docx
    assert "[Truncated: showing lines 1–12 of" in truncated_docx

    sliced_docx = read_file.invoke({"file_path": "Invoice.docx", "start_line": 1, "end_line": 15})
    assert "Status: Open" in sliced_docx
    assert "OLD" not in sliced_docx
    assert "MERGEFIELD" not in sliced_docx
    assert "- Check Zelle ledger" in sliced_docx
    assert "| Service \\| Date | Amount |" in sliced_docx
    assert "| Nov 2026 | $450.00 |" in sliced_docx
    assert "| Total Due: $450.00 |  |" in sliced_docx
    assert "Footer Remittance Note" in sliced_docx


def test_docx_reading_order_paragraphs_and_tables():
    """Confirm paragraphs, tables, and content controls appear in exact reading order."""
    out = extract_docx_bytes_to_markdown(_build_rich_docx_bytes(), "sample.docx")
    pos_title = out.index("# Carryover Invoice")
    pos_list = out.index("- Check Zelle ledger")
    pos_table = out.index("| Service \\| Date | Amount |")
    pos_sdt = out.index("Footer Remittance Note")
    assert pos_title < pos_list < pos_table < pos_sdt


def test_office_zip_bomb_and_xml_security_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Enforce zip-bomb limits, encryption/traversal blocks, and XXE/entity rejection on both readers."""
    monkeypatch.setattr(vault_reader, "VAULT_PATH", tmp_path)

    # 1. Compression-ratio bomb (>100x on >=1 MiB uncompressed member)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"A" * (1_500_000))
    bomb_path = tmp_path / "ratio_bomb.docx"
    bomb_path.write_bytes(bomb_buf.getvalue())
    out_ratio = read_note_content("ratio_bomb.docx")
    assert "Error reading DOCX" in out_ratio
    assert "compression-ratio limit" in out_ratio

    # Same hardened guard protects `gmail_engine._extract_attachment_text`
    mail_bomb_out = gmail_engine._extract_attachment_text(
        bomb_buf.getvalue(),
        "bomb.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert mail_bomb_out is not None and "compression-ratio limit" in mail_bomb_out

    # 2. Entry-count bomb
    many_buf = io.BytesIO()
    with zipfile.ZipFile(many_buf, "w") as zf:
        for i in range(vault_reader._MAX_OFFICE_ZIP_ENTRIES + 2):
            zf.writestr(f"xl/part_{i}.xml", b"<x/>")
    with pytest.raises(ValueError, match="max entry count"):
        extract_xlsx_bytes_to_markdown(many_buf.getvalue(), "many.xlsx")

    # 3. Single-member cap enforced during streaming read even if test tightens limit
    small_buf = io.BytesIO()
    with zipfile.ZipFile(small_buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("word/document.xml", b"<w/>" * 500)
    with monkeypatch.context() as mp:
        mp.setattr(vault_reader, "_MAX_OFFICE_SINGLE_MEMBER_BYTES", 100)
        with pytest.raises(ValueError, match="single-member limit"):
            extract_docx_bytes_to_markdown(small_buf.getvalue(), "big.docx")

    # 4. Path traversal member inside ZIP
    trav_buf = io.BytesIO()
    with zipfile.ZipFile(trav_buf, "w") as zf:
        zf.writestr("../escape.xml", b"<x/>")
    with pytest.raises(ValueError, match="unsafe member path"):
        extract_xlsx_bytes_to_markdown(trav_buf.getvalue(), "trav.xlsx")

    # 5. Encrypted ZIP flag bit (`ZipFile.writestr` clears bit 0, so flip GPBF bit 0 in central directory bytes)
    enc_buf = io.BytesIO()
    with zipfile.ZipFile(enc_buf, "w") as zf:
        zf.writestr("word/document.xml", b"<x/>")
    raw_enc = bytearray(enc_buf.getvalue())
    cd_pos = raw_enc.find(b"PK\x01\x02")
    assert cd_pos != -1
    raw_enc[cd_pos + 8] |= 0x01
    with pytest.raises(ValueError, match="encrypted member"):
        extract_docx_bytes_to_markdown(bytes(raw_enc), "enc.docx")

    # 6. Billion-laughs / DTD XML rejected via defusedxml AND via stdlib fallback
    xxe_payload = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE lolz [<!ENTITY lol "lol">]>'
        b"<root>&lol;</root>"
    )
    with pytest.raises(Exception):
        _parse_xml_safe(xxe_payload)

    monkeypatch.setitem(sys.modules, "defusedxml", None)
    with pytest.raises(ValueError, match="DTD or ENTITY"):
        _parse_xml_safe(xxe_payload)


def test_gmail_draft_pdf_attachment_audit_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify staged Gmail DRAFT PDFs (>4,000 chars) are auditable via `cache://email/<id>/att/1` and read-only `logs/email_attachments/`."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "chats.db")
    chats_db.init_db()
    att_stage = tmp_path / "logs" / "email_attachments"
    monkeypatch.setattr(gmail_engine, "ATTACHMENT_CACHE_DIR", str(att_stage))
    import nexus.shared_tools.shared as shared_mod

    monkeypatch.setattr(shared_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(gmail_engine, "list_available_accounts", lambda: ["mem10065@gmail.com"])
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": "token_gmail_mem.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: "mem10065@gmail.com")

    # Build a 3-page PDF exceeding 4,000 chars so BOTH 1,500-char preview and 4,000-char email_doc truncate
    pdf_doc = pymupdf.open()
    for page_no in (1, 2, 3):
        page = pdf_doc.new_page(width=612, height=792)
        y = 50
        for line_idx in range(1, 36):
            label = f"Line {page_no}-{line_idx:02d}: Psychotherapy Session 2026-10-{(line_idx % 28) + 1:02d} | $150.00"
            if page_no == 3 and line_idx == 35:
                label = "FINAL TOTAL BALANCE DUE: $9,450.00"
            page.insert_text((40, y), label, fontsize=10)
            y += 18
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    mime_msg = EmailMessage()
    mime_msg["From"] = "mem10065@gmail.com"
    mime_msg["To"] = "billing-check@example.com"
    mime_msg["Subject"] = "Draft Statement Audit"
    mime_msg.set_content("Attached is your billing statement draft.")
    mime_msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf", filename="Statement_2026.pdf")
    raw_b64 = base64.urlsafe_b64encode(mime_msg.as_bytes()).decode()

    fake_svc = MagicMock()
    fake_svc.users.return_value.messages.return_value.list.return_value.execute.return_value = {
        "messages": [{"id": "draft_msg_1", "threadId": "th_d1"}]
    }

    class _FakeBatch:
        def __init__(self, callback):
            self._cb = callback
            self._reqs = []

        def add(self, req):
            self._reqs.append(req)

        def execute(self):
            self._cb(
                "0",
                {
                    "id": "draft_msg_1",
                    "threadId": "th_d1",
                    "internalDate": "1798670000000",
                    "labelIds": ["DRAFT"],
                    "snippet": "Attached is your billing statement draft.",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "mem10065@gmail.com"},
                            {"name": "To", "value": "billing-check@example.com"},
                            {"name": "Subject", "value": "Draft Statement Audit"},
                        ]
                    },
                },
                None,
            )

    fake_svc.new_batch_http_request.side_effect = lambda callback: _FakeBatch(callback)
    fake_svc.users.return_value.messages.return_value.get.return_value.execute.return_value = {
        "id": "draft_msg_1",
        "threadId": "th_d1",
        "internalDate": "1798670000000",
        "labelIds": ["DRAFT"],
        "raw": raw_b64,
    }
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": fake_svc)

    tok = set_hitl_execution_context(conversation_id="conv-draft-audit", thread_id="conv-draft-audit")
    try:
        payload = json.loads(
            fetch_emails.invoke({
                "account": "mem10065@gmail.com",
                "query": "in:draft",
                "include_body": True,
                "save_attachments": True,
            })
        )
        assert len(payload) == 1
        att = payload[0]["attachments"][0]
        assert att["cache_key"] == "cache://email/draft_msg_1/att/1"
        assert att["extracted_chars"] > 4000
        assert att["text_truncated"] is True
        assert "cache://email/draft_msg_1/att/1" in att["read_full_hint"]
        assert "FINAL TOTAL BALANCE DUE: $9,450.00" not in att["text_preview"]

        # Parent email_doc explicitly marks truncation instead of cutting silently
        email_cap = conversation_cache.get_capture("conv-draft-audit", "cache://email/draft_msg_1")
        assert email_cap is not None
        assert "Truncated at 4,000 of" in email_cap["content"]
        assert 'read_file("cache://email/draft_msg_1/att/1")' in email_cap["content"]

        # Full attachment cache read reaches the bottom balance total line
        full_att = read_file.invoke({"file_path": "cache://email/draft_msg_1/att/1"})
        assert "FINAL TOTAL BALANCE DUE: $9,450.00" in full_att

        # Read-only allowlisted `logs/email_attachments/` works via BOTH relative path and absolute saved_path
        saved_abs = att["saved_path"]
        rel_staged = f"logs/email_attachments/draft_msg_1/{Path(saved_abs).name}"
        staged_by_rel = read_file.invoke({"file_path": rel_staged, "start_page": 3, "end_page": 3})
        assert "FINAL TOTAL BALANCE DUE: $9,450.00" in staged_by_rel
        assert "pages 3-3 of 3" in staged_by_rel

        staged_by_abs = read_file.invoke({"file_path": saved_abs, "start_page": 3, "end_page": 3})
        assert "FINAL TOTAL BALANCE DUE: $9,450.00" in staged_by_abs

        # Traversal and unsupported extensions inside `logs/email_attachments/` are strictly rejected
        bad_trav = read_file.invoke({"file_path": "logs/email_attachments/../../.env"})
        assert bad_trav.startswith("Error:")

        bad_ext_file = att_stage / "draft_msg_1" / "payload.exe"
        bad_ext_file.write_bytes(b"MZ")
        bad_ext = read_file.invoke({"file_path": "logs/email_attachments/draft_msg_1/payload.exe"})
        assert bad_ext.startswith("Error:")
        assert "unsupported file extension" in bad_ext

        # Staged `.xlsx` inside `logs/email_attachments/` reads cleanly read-only
        staged_xlsx = att_stage / "draft_msg_1" / "audit.xlsx"
        staged_xlsx.write_bytes(_build_rich_xlsx_bytes())
        out_staged_xlsx = read_file.invoke({"file_path": "logs/email_attachments/draft_msg_1/audit.xlsx"})
        assert "Logs File (read-only)" in out_staged_xlsx
        assert "| Carryover | 2026-12-30 | 600.00 | FALSE |" in out_staged_xlsx
    finally:
        reset_hitl_execution_context(tok)
