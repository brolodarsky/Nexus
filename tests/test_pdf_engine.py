"""
test_pdf_engine.py — Unit tests for dual-mode PDF form inspection, filling, and QA previews.
"""

from pathlib import Path

import pytest
import pymupdf
from PIL import Image, ImageDraw

from nexus.shared_tools import pdf_engine


def _build_acroform_pdf(path: Path) -> Path:
    """Create a 1-page interactive AcroForm PDF containing one text field and one checkbox."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((50, 80), "Full Name:")

    txt = pymupdf.Widget()
    txt.field_name = "full_name"
    txt.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    txt.rect = pymupdf.Rect(140, 64, 340, 86)
    txt.field_value = ""
    page.add_widget(txt)

    page.insert_text((50, 120), "Resident:")
    chk = pymupdf.Widget()
    chk.field_name = "is_resident"
    chk.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    chk.rect = pymupdf.Rect(140, 108, 156, 124)
    chk.field_value = "Off"
    page.add_widget(chk)

    doc.save(str(path))
    doc.close()
    return path


def _build_flat_scanned_pdf(path: Path) -> Path:
    """Create a zero-text, zero-widget raster PDF simulating a scanned form with printed underlines."""
    dpi = 150
    w_px = int(round(612 * dpi / 72))
    h_px = int(round(792 * dpi / 72))
    img = Image.new("RGB", (w_px, h_px), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Draw two thin horizontal underlines (y=220pt and y=300pt, x=80..320pt).
    for y_pt in (220, 300):
        x0 = int(round(80 * dpi / 72))
        x1 = int(round(320 * dpi / 72))
        y = int(round(y_pt * dpi / 72))
        draw.line([(x0, y), (x1, y)], fill=(20, 20, 20), width=3)

    img_path = path.with_suffix(".png")
    img.save(str(img_path), format="PNG")

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_image(page.rect, filename=str(img_path))
    doc.save(str(path))
    doc.close()
    return path


def test_acroform_inspect_fill_and_flatten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AcroForm widgets are inspected, filled, flattened via `doc.bake()`, and preview PNGs are generated."""
    monkeypatch.setattr(pdf_engine, "PDF_WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(pdf_engine, "PDF_OUTPUT_DIR", tmp_path / "out")

    src = _build_acroform_pdf(tmp_path / "acro.pdf")
    info = pdf_engine.inspect_pdf_form(str(src), render_grid=True, detect_lines=True)
    assert info["mode"] == "acroform"
    assert info["is_form_pdf"] is True
    assert info["total_widgets"] == 2
    names = {w["field_name"] for w in info["pages"][0]["widgets"]}
    assert names == {"full_name", "is_resident"}
    assert Path(info["pages"][0]["grid_image_path"]).is_file()

    fill_res = pdf_engine.fill_pdf_form(
        str(src),
        field_values={"full_name": "Bill Volodarsky", "is_resident": True, "nonexistent": "ignored"},
        flatten=True,
        render_preview=True,
    )
    assert fill_res["flattened"] is True
    assert set(fill_res["filled_fields"]) == {"full_name", "is_resident"}
    assert fill_res["unmatched_fields"] == ["nonexistent"]
    out_pdf = Path(fill_res["output_path"])
    assert out_pdf.is_file()
    assert len(fill_res["preview_image_paths"]) == 1
    assert Path(fill_res["preview_image_paths"][0]).is_file()

    # Verify flattened PDF has zero interactive widgets left and contains rendered field text.
    with pymupdf.open(str(out_pdf)) as filled_doc:
        assert len(list(filled_doc[0].widgets() or [])) == 0
        assert "Bill Volodarsky" in filled_doc[0].get_text("text")


def test_flat_pdf_line_detection_overlays_checkmarks_and_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Flat scanned PDFs trigger underline detection, gridded PNGs, auto-shrinking text, checkmarks, and image stamps."""
    monkeypatch.setattr(pdf_engine, "PDF_WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(pdf_engine, "PDF_OUTPUT_DIR", tmp_path / "out")

    sig_png = tmp_path / "sig.png"
    Image.new("RGBA", (120, 40), (15, 41, 74, 255)).save(sig_png, format="PNG")
    monkeypatch.setattr(pdf_engine, "DEFAULT_SIGNATURE_PATH", sig_png)

    src = _build_flat_scanned_pdf(tmp_path / "flat_scan.pdf")
    info = pdf_engine.inspect_pdf_form(str(src), render_grid=True, detect_lines=True)
    assert info["mode"] == "flat"
    assert info["is_form_pdf"] is False
    assert info["default_signature_available"] is True
    lines = info["pages"][0]["detected_lines"]
    assert len(lines) == 2
    assert abs(lines[0]["y"] - 220.0) <= 3.0
    assert abs(lines[1]["y"] - 300.0) <= 3.0
    assert abs(lines[0]["x0"] - 80.0) <= 3.0
    assert abs(lines[0]["x1"] - 320.0) <= 3.0

    fill_res = pdf_engine.fill_pdf_form(
        str(src),
        text_overlays=[
            {
                "page": 1,
                "x": 82,
                "y": 216,
                "text": "William Volodarsky — Very Long Resident Label To Trigger Auto Shrink",
                "font_size": 12,
                "font": "sans",
                "max_width": 230,
                "align": "left",
            },
            {
                "page": 1,
                "x": 82,
                "y": 296,
                "text": "William Volodarsky",
                "font_size": 16,
                "font": "signature",
            },
        ],
        checkmarks=[{"page": 1, "x": 50, "y": 215, "style": "check", "size": 10}],
        image_overlays=[{"page": 1, "rect": [360, 270, 480, 300], "image_path": "default_signature"}],
        render_preview=True,
    )
    assert fill_res["overlays_applied"] == 2
    assert fill_res["checkmarks_applied"] == 1
    assert fill_res["images_applied"] == 1
    assert fill_res["flattened"] is False
    assert Path(fill_res["preview_image_paths"][0]).is_file()

    with pymupdf.open(fill_res["output_path"]) as filled_doc:
        text = filled_doc[0].get_text("text")
        assert "William Volodarsky" in text
        # Original background image (1) + stamped signature image (1) = 2 images.
        assert len(filled_doc[0].get_images(full=True)) == 2


def test_pdf_engine_safety_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing PDFs, in-place overwrites, and missing default signature fail loudly."""
    monkeypatch.setattr(pdf_engine, "DEFAULT_SIGNATURE_PATH", tmp_path / "missing_sig.png")

    with pytest.raises(FileNotFoundError):
        pdf_engine.inspect_pdf_form(str(tmp_path / "nope.pdf"))

    src = _build_acroform_pdf(tmp_path / "guard.pdf")
    with pytest.raises(ValueError, match="must differ from pdf_path"):
        pdf_engine.fill_pdf_form(str(src), output_path=str(src))

    with pytest.raises(FileNotFoundError, match="Default signature image not found"):
        pdf_engine.fill_pdf_form(
            str(src),
            output_path=str(tmp_path / "out.pdf"),
            image_overlays=[{"page": 1, "rect": [50, 50, 150, 80], "image_path": "default_signature"}],
        )
