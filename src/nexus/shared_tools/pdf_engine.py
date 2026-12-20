"""
pdf_engine.py — Dual-mode PDF form inspection, filling, and visual QA engine.

Supports both:
1. Interactive **AcroForm** PDFs (text, checkbox, radio, choice widgets) with optional `doc.bake()` flattening.
2. **Flat / scanned raster** PDFs (zero widgets, zero text layer) via:
   - Coordinate-gridded PNG rendering (`logs/pdf_work/`) for multimodal vision placement.
   - NumPy horizontal-underline detection (`detected_lines`) returning exact PDF-point `{x0, x1, y, width}` runs.
   - Vector text overlays (with `max_width` auto-scaling and script/signature font resolution),
     crisp vector checkmarks (`check` / `x`), and image stamps (e.g. `.secrets/signature.png`).

Standing safety invariants:
- Never calls `page.find_tables()` or `use_layout=True` (known Windows `mupdfcpp64.dll` SEH crash `0xc0000005`).
- Refuses to overwrite the source PDF in-place; defaults outputs to gitignored `logs/pdf_outputs/`.
- Zero new third-party packages — uses already-installed `pymupdf`, `pillow`, and `numpy`.

Usage:
    python -m nexus.shared_tools.pdf_engine --inspect form.pdf [--no-grid] [--no-lines] [--json]
    python -m nexus.shared_tools.pdf_engine --fill form.pdf [--out filled.pdf] [--fields-json '{...}'] \
        [--overlays-json '[...]'] [--checkmarks-json '[...]'] [--images-json '[...]'] [--no-flatten] [--no-preview]
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont

from nexus.core.constants import PROJECT_ROOT

# Gitignored local staging roots (automatically pruned by `nexus.core.cache_gc` on TTL expiry).
PDF_WORK_DIR: Path = PROJECT_ROOT / "logs" / "pdf_work"
PDF_OUTPUT_DIR: Path = PROJECT_ROOT / "logs" / "pdf_outputs"
# Optional reusable transparent signature PNG kept strictly outside git.
DEFAULT_SIGNATURE_PATH: Path = PROJECT_ROOT / ".secrets" / "signature.png"

# Standard PyMuPDF Base-14 font aliases for fast viewer-universal text rendering without embedding overhead.
_BUILTIN_FONT_MAP: dict[str, str] = {
    "sans": "helv",
    "helvetica": "helv",
    "serif": "tiro",
    "times": "tiro",
    "mono": "cour",
    "courier": "cour",
    "italic": "tiit",
}

# Candidate cursive/script TrueType fonts checked in order when `font="signature"` is requested.
_SCRIPT_FONT_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\segoesc.ttf",
    r"C:\Windows\Fonts\FRSCRIPT.TTF",
    r"C:\Windows\Fonts\BRUSHSCI.TTF",
    r"C:\Windows\Fonts\SCRIPTBL.TTF",
    "/System/Library/Fonts/Supplemental/SnellRoundhand.ttc",
    "/System/Library/Fonts/Supplemental/Brush Script.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
)

# Default ink colors as normalized RGB floats in [0.0, 1.0] (PyMuPDF color space convention).
_DEFAULT_TEXT_COLOR: tuple[float, float, float] = (0.07, 0.09, 0.15)  # Deep charcoal-slate
_DEFAULT_SIGNATURE_COLOR: tuple[float, float, float] = (0.06, 0.16, 0.29)  # Classic fountain-pen navy `#0f294a`
_MIN_AUTO_FONT_SIZE: float = 6.5


def _short_path_hash(path: Path) -> str:
    """Return an 8-char deterministic SHA-256 prefix for naming work directories without path collisions."""
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:8]


# Signature breakdown:
# - color: Any accepts hex string (`"#0f294a"`), 3-item RGB float tuple `(0..1)`, or 3-item RGB int tuple `(0..255)`.
# - default: normalized `(r, g, b)` float fallback when `color` is None or empty.
# - Returns tuple[float, float, float]: normalized RGB floats clamped to `[0.0, 1.0]`.
def _parse_color(
    color: Any,
    default: tuple[float, float, float] = _DEFAULT_TEXT_COLOR,
) -> tuple[float, float, float]:
    """Normalize a hex string or RGB sequence into PyMuPDF's `(0..1)` RGB float tuple."""
    if color is None or color == "":
        return default
    if isinstance(color, str):
        hex_str = color.strip().lstrip("#")
        if len(hex_str) == 3:
            hex_str = "".join(ch * 2 for ch in hex_str)
        if len(hex_str) == 6:
            try:
                r = int(hex_str[0:2], 16) / 255.0
                g = int(hex_str[2:4], 16) / 255.0
                b = int(hex_str[4:6], 16) / 255.0
                return (r, g, b)
            except ValueError:
                return default
        return default
    if isinstance(color, (list, tuple)) and len(color) == 3:
        vals = [float(v) for v in color]
        # Auto-detect 0..255 integer/byte scales vs normalized 0..1 floats
        if any(v > 1.0 for v in vals):
            vals = [v / 255.0 for v in vals]
        return tuple(max(0.0, min(1.0, v)) for v in vals)  # type: ignore[return-value]
    return default


def _resolve_script_font() -> tuple[Optional[str], str]:
    """Locate an installed cursive/script TrueType font, falling back to Base-14 Times-Italic (`tiit`)."""
    for candidate in _SCRIPT_FONT_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate, "nexus_sig"
    return None, "tiit"


def _resolve_font_spec(font_name: Optional[str]) -> tuple[Optional[str], str]:
    """Map a friendly font alias (`sans`, `serif`, `mono`, `signature`) to `(fontfile_or_None, py_fontname)`."""
    key = (font_name or "sans").strip().lower()
    if key == "signature":
        return _resolve_script_font()
    return None, _BUILTIN_FONT_MAP.get(key, "helv")


def _validate_pdf_path(pdf_path: str) -> Path:
    """Resolve and verify that `pdf_path` exists, is a regular file, and carries a `.pdf` suffix."""
    resolved = Path(pdf_path).expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"PDF file not found: {resolved}")
    if not resolved.is_file():
        raise ValueError(f"Path is not a file: {resolved}")
    if resolved.suffix.lower() != ".pdf":
        raise ValueError(f"Expected a .pdf file, got: {resolved.name}")
    return resolved


def _select_page_indices(total_pages: int, pages: Optional[list[int]]) -> list[int]:
    """Convert optional 1-indexed page numbers into validated, deduplicated 0-indexed page indices."""
    if not pages:
        return list(range(total_pages))
    selected: list[int] = []
    seen: set[int] = set()
    for pnum in pages:
        idx = int(pnum) - 1
        if idx < 0 or idx >= total_pages:
            raise ValueError(f"Page number {pnum} out of range (PDF has {total_pages} page(s)).")
        if idx not in seen:
            seen.add(idx)
            selected.append(idx)
    return selected


# Signature breakdown:
# - page: pymupdf.Page rendered at `dpi` in grayscale (`csGRAY`).
# - min_width_pt: float minimum horizontal rule length in PDF points (filters short punctuation dashes/checkbox tops).
# - max_lines: int cap keeping JSON inspection responses compact for vision/LLM context windows.
# - Returns list[dict[str, float]]: sorted line segments `{x0, x1, y, width}` in exact PDF points.
def _detect_horizontal_lines(
    page: pymupdf.Page,
    dpi: int = 150,
    min_width_pt: float = 36.0,
    max_lines: int = 80,
) -> list[dict[str, float]]:
    """Detect printed fill-in underlines on a rasterized page using NumPy dark-pixel run scanning."""
    scale = dpi / 72.0
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    # Reshape flat grayscale byte buffer into a 2D (height, width) uint8 matrix without copying via `frombuffer`.
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    # Threshold dark ink pixels (< 160 out of 255) into a boolean mask.
    dark = arr < 160

    min_run_px = max(12, int(round(min_width_pt * scale)))
    max_page_w_pt = page.rect.width * 0.95
    margin_pt = 15.0

    # Collect raw horizontal segments `(row_y, col_x0, col_x1)` across every raster row.
    raw_runs: list[tuple[int, int, int]] = []
    # Vectorized row transitions: pad each row with False so runs starting at col 0 or ending at width-1 pair cleanly.
    for row_idx in range(dark.shape[0]):
        row = dark[row_idx]
        if int(row.sum()) < min_run_px:
            continue
        padded = np.concatenate(([False], row, [False]))
        diffs = np.diff(padded.astype(np.int8))
        starts = np.where(diffs == 1)[0]
        ends = np.where(diffs == -1)[0] - 1
        for x0_px, x1_px in zip(starts, ends):
            if (x1_px - x0_px + 1) >= min_run_px:
                # Reject thick solid bars/images by checking vertical darkness density just above/below the run.
                top = max(0, row_idx - 5)
                bot = min(dark.shape[0], row_idx + 6)
                col_slice = dark[top:bot, x0_px : x1_px + 1]
                # Count how many rows within +/-5px are predominantly dark (>70% ink across this exact span).
                thick_rows = int((col_slice.mean(axis=1) > 0.7).sum())
                if 1 <= thick_rows <= 6:
                    raw_runs.append((row_idx, int(x0_px), int(x1_px)))

    # Merge adjacent rows (within 2 px vertically) with strongly overlapping x-ranges into single underline entries.
    merged: list[dict[str, float]] = []
    for row_idx, x0_px, x1_px in raw_runs:
        matched = False
        for seg in merged:
            same_band = abs(row_idx - seg["_row_last"]) <= 2
            x_overlap = min(x1_px, seg["_x1_px"]) - max(x0_px, seg["_x0_px"])
            min_span = min(x1_px - x0_px + 1, seg["_x1_px"] - seg["_x0_px"] + 1)
            if same_band and min_span > 0 and (x_overlap / min_span) >= 0.75:
                seg["_x0_px"] = min(seg["_x0_px"], x0_px)
                seg["_x1_px"] = max(seg["_x1_px"], x1_px)
                seg["_row_sum"] += row_idx
                seg["_row_count"] += 1
                seg["_row_last"] = row_idx
                matched = True
                break
        if not matched:
            merged.append(
                {
                    "_x0_px": float(x0_px),
                    "_x1_px": float(x1_px),
                    "_row_sum": float(row_idx),
                    "_row_count": 1.0,
                    "_row_last": float(row_idx),
                }
            )

    # Convert merged pixel runs back into PDF points, filtering outer page borders/margins.
    results: list[dict[str, float]] = []
    for seg in merged:
        x0_pt = seg["_x0_px"] / scale
        x1_pt = seg["_x1_px"] / scale
        y_pt = (seg["_row_sum"] / seg["_row_count"]) / scale
        width_pt = x1_pt - x0_pt
        if width_pt > max_page_w_pt:
            continue
        if y_pt < margin_pt or y_pt > (page.rect.height - margin_pt):
            continue
        results.append(
            {
                "x0": round(x0_pt, 1),
                "x1": round(x1_pt, 1),
                "y": round(y_pt, 1),
                "width": round(width_pt, 1),
            }
        )

    results.sort(key=lambda item: (round(item["y"] / 4.0) * 4.0, item["x0"]))
    return results[:max_lines]


def _render_gridded_page(
    page: pymupdf.Page,
    out_path: Path,
    grid_step: int = 50,
    dpi: int = 150,
) -> Path:
    """Render a page to PNG with labeled PDF-point coordinate lines so vision agents read exact `(x, y)` coords."""
    step = max(20, int(grid_step))
    scale = dpi / 72.0
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    base = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("RGBA")
    # Draw semi-transparent grid lines onto an overlay canvas so underlying form labels remain fully legible.
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    try:
        label_font = ImageFont.load_default()
    except Exception:
        label_font = None

    major_color = (220, 38, 38, 95)   # Translucent red major grid lines every `grid_step` pt
    minor_color = (59, 130, 246, 55)  # Subtle blue half-step guide ticks
    label_bg = (255, 255, 255, 215)
    label_fg = (185, 28, 28, 255)

    width_pt = int(page.rect.width)
    height_pt = int(page.rect.height)
    half_step = step // 2

    # Vertical X lines + top margin labels
    for x_pt in range(0, width_pt + 1, half_step):
        x_px = int(round(x_pt * scale))
        is_major = (x_pt % step == 0)
        draw.line([(x_px, 0), (x_px, pix.height)], fill=major_color if is_major else minor_color, width=1)
        if is_major and x_pt > 0:
            text = str(x_pt)
            draw.rectangle([x_px + 2, 2, x_px + 28, 16], fill=label_bg)
            draw.text((x_px + 4, 3), text, fill=label_fg, font=label_font)

    # Horizontal Y lines + left margin labels
    for y_pt in range(0, height_pt + 1, half_step):
        y_px = int(round(y_pt * scale))
        is_major = (y_pt % step == 0)
        draw.line([(0, y_px), (pix.width, y_px)], fill=major_color if is_major else minor_color, width=1)
        if is_major and y_pt > 0:
            text = str(y_pt)
            draw.rectangle([2, y_px + 2, 28, y_px + 16], fill=label_bg)
            draw.text((4, y_px + 3), text, fill=label_fg, font=label_font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    composed = Image.alpha_composite(base, overlay).convert("RGB")
    composed.save(out_path, format="PNG")
    return out_path


def _draw_vector_checkmark(
    page: pymupdf.Page,
    x: float,
    y: float,
    size: float = 10.0,
    style: str = "check",
    color: tuple[float, float, float] = _DEFAULT_TEXT_COLOR,
) -> None:
    """Draw a crisp viewer-independent vector checkmark (`✓`) or `X` centered at `(x, y)` in PDF points."""
    half = size / 2.0
    stroke_w = max(1.0, size * 0.14)
    shape = page.new_shape()
    if (style or "check").strip().lower() == "x":
        shape.draw_line(pymupdf.Point(x - half, y - half), pymupdf.Point(x + half, y + half))
        shape.draw_line(pymupdf.Point(x - half, y + half), pymupdf.Point(x + half, y - half))
    else:
        # Two-segment tick: short down-right stroke into a longer up-right tail.
        p1 = pymupdf.Point(x - half * 0.85, y + half * 0.05)
        p2 = pymupdf.Point(x - half * 0.2, y + half * 0.72)
        p3 = pymupdf.Point(x + half * 0.9, y - half * 0.72)
        shape.draw_polyline([p1, p2, p3])
    shape.finish(color=color, width=stroke_w, lineCap=1, lineJoin=1)
    shape.commit(overlay=True)


def _measure_text_width(text: str, font_obj: pymupdf.Font, font_size: float) -> float:
    """Measure rendered horizontal text width in PDF points using PyMuPDF's font metrics."""
    return float(font_obj.text_length(text, fontsize=font_size))


# ── Public API: Inspection ───────────────────────────────────────────────────

def inspect_pdf_form(
    pdf_path: str,
    pages: Optional[list[int]] = None,
    render_grid: bool = True,
    detect_lines: bool = True,
    grid_step: int = 50,
    dpi: int = 150,
) -> dict[str, Any]:
    """Inspect a PDF form and return either its AcroForm widget schema or flat-page layout metadata."""
    src = _validate_pdf_path(pdf_path)
    work_subdir = PDF_WORK_DIR / f"{src.stem[:40]}_{_short_path_hash(src)}"

    with pymupdf.open(str(src)) as doc:
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError(f"PDF has 0 pages: {src}")
        selected_indices = _select_page_indices(total_pages, pages)

        page_reports: list[dict[str, Any]] = []
        total_widgets = 0
        pages_with_widgets = 0
        pages_without_widgets = 0

        for idx in selected_indices:
            page = doc[idx]
            page_num = idx + 1
            widgets_out: list[dict[str, Any]] = []
            for w in page.widgets() or []:
                rect = [round(float(v), 1) for v in (w.rect.x0, w.rect.y0, w.rect.x1, w.rect.y1)]
                field_type = (w.field_type_string or "").lower()
                raw_val = w.field_value
                entry: dict[str, Any] = {
                    "field_name": w.field_name,
                    "field_type": w.field_type_string,
                    "field_label": w.field_label or "",
                    "value": raw_val,
                    "rect": rect,
                }
                if field_type in ("checkbox", "radiobutton"):
                    on_val = None
                    try:
                        on_val = w.on_state()
                    except Exception:
                        pass
                    entry["on_state"] = on_val
                    entry["is_checked"] = str(raw_val) not in ("", "Off", "None", "False")
                if w.choice_values:
                    entry["options"] = list(w.choice_values)
                widgets_out.append(entry)

            total_widgets += len(widgets_out)
            if widgets_out:
                pages_with_widgets += 1
            else:
                pages_without_widgets += 1

            page_info: dict[str, Any] = {
                "page": page_num,
                "width_pt": round(float(page.rect.width), 1),
                "height_pt": round(float(page.rect.height), 1),
                "rotation": int(page.rotation or 0),
                "image_count": len(page.get_images(full=True)),
                "text_chars": len((page.get_text("text") or "").strip()),
                "widget_count": len(widgets_out),
                "widgets": widgets_out,
            }

            if render_grid:
                grid_path = work_subdir / f"page_{page_num}_grid.png"
                _render_gridded_page(page, grid_path, grid_step=grid_step, dpi=dpi)
                page_info["grid_image_path"] = str(grid_path)

            if detect_lines and not widgets_out:
                page_info["detected_lines"] = _detect_horizontal_lines(page, dpi=dpi)

            page_reports.append(page_info)

        if pages_with_widgets > 0 and pages_without_widgets > 0:
            mode = "hybrid"
        elif total_widgets > 0 or bool(doc.is_form_pdf):
            mode = "acroform"
        else:
            mode = "flat"

    return {
        "pdf_path": str(src),
        "total_pages": total_pages,
        "mode": mode,
        "is_form_pdf": mode in ("acroform", "hybrid"),
        "total_widgets": total_widgets,
        "default_signature_available": DEFAULT_SIGNATURE_PATH.is_file(),
        "default_signature_path": str(DEFAULT_SIGNATURE_PATH) if DEFAULT_SIGNATURE_PATH.is_file() else None,
        "pages": page_reports,
    }


# ── Public API: Filling & Visual QA Preview ──────────────────────────────────

def _apply_widget_value(widget: pymupdf.Widget, value: Any) -> None:
    """Apply a Python value to an AcroForm widget (handling checkboxes, radios, choice lists, and text)."""
    ftype = (widget.field_type_string or "").lower()
    if ftype in ("checkbox", "radiobutton"):
        if isinstance(value, bool):
            widget.field_value = widget.on_state() if value else "Off"
        else:
            sval = str(value).strip()
            if sval.lower() in ("true", "yes", "1", "on", "checked", "x"):
                widget.field_value = widget.on_state()
            elif sval.lower() in ("false", "no", "0", "off", "unchecked", ""):
                widget.field_value = "Off"
            else:
                widget.field_value = sval
    else:
        widget.field_value = "" if value is None else str(value)
    widget.update()


def _resolve_image_overlay_path(raw_path: Optional[str]) -> Path:
    """Resolve `image_path` (supporting `'default_signature'` / omitted sentinel -> `.secrets/signature.png`)."""
    if not raw_path or str(raw_path).strip().lower() == "default_signature":
        if not DEFAULT_SIGNATURE_PATH.is_file():
            raise FileNotFoundError(
                f"Default signature image not found at {DEFAULT_SIGNATURE_PATH}. "
                "Provide an explicit image_path or use a text_overlay with font='signature'."
            )
        return DEFAULT_SIGNATURE_PATH
    resolved = Path(str(raw_path)).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Overlay image file not found: {resolved}")
    return resolved


# Signature breakdown:
# - field_values: Optional[dict[str, Any]] mapping AcroForm `field_name` -> value.
# - text_overlays: Optional[list[dict[str, Any]]] items `{page, x, y, text, font_size=11, font="sans", color?, max_width?, align="left"}`.
# - checkmarks: Optional[list[dict[str, Any]]] items `{page, x, y, style="check"|"x", size=10, color?}`.
# - image_overlays: Optional[list[dict[str, Any]]] items `{page, rect: [x0, y0, x1, y1], image_path="default_signature"}`.
# - flatten: bool bakes interactive AcroForm widgets into page graphics (`doc.bake`) so values render in every viewer.
# - render_preview: bool writes post-fill PNGs into `logs/pdf_work/` for closed-loop visual QA.
def fill_pdf_form(
    pdf_path: str,
    output_path: Optional[str] = None,
    field_values: Optional[dict[str, Any]] = None,
    text_overlays: Optional[list[dict[str, Any]]] = None,
    checkmarks: Optional[list[dict[str, Any]]] = None,
    image_overlays: Optional[list[dict[str, Any]]] = None,
    flatten: bool = True,
    render_preview: bool = True,
    preview_dpi: int = 150,
) -> dict[str, Any]:
    """Fill AcroForm fields and/or flat-page overlays, save to a new PDF, and optionally render preview PNGs."""
    src = _validate_pdf_path(pdf_path)
    if output_path and str(output_path).strip():
        dest = Path(str(output_path)).expanduser().resolve()
    else:
        PDF_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        dest = (PDF_OUTPUT_DIR / f"{src.stem}_filled.pdf").resolve()

    # Never clobber the original blank source PDF so retries/adjustments remain lossless.
    if dest == src:
        raise ValueError("output_path must differ from pdf_path (refusing to overwrite source PDF in-place).")
    dest.parent.mkdir(parents=True, exist_ok=True)

    filled_fields: list[str] = []
    remaining_fields: set[str] = set(field_values.keys()) if field_values else set()
    touched_pages: set[int] = set()
    overlays_applied = 0
    checkmarks_applied = 0
    images_applied = 0
    flattened = False

    with pymupdf.open(str(src)) as doc:
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError(f"PDF has 0 pages: {src}")

        # 1. Fill AcroForm widgets when `field_values` is supplied.
        if field_values:
            for idx, page in enumerate(doc):
                for widget in page.widgets() or []:
                    fname = widget.field_name
                    if fname in field_values:
                        _apply_widget_value(widget, field_values[fname])
                        filled_fields.append(fname)
                        remaining_fields.discard(fname)
                        touched_pages.add(idx)

        # Cache registered custom fonts per page index so a TTF isn't embedded multiple times on the same page.
        registered_fonts: dict[tuple[int, str], pymupdf.Font] = {}

        # 2. Apply flat-page text overlays (with optional `max_width` auto-shrink and alignment).
        for item in text_overlays or []:
            page_num = int(item.get("page", 1))
            if page_num < 1 or page_num > total_pages:
                raise ValueError(f"text_overlay page {page_num} out of range (1..{total_pages}).")
            page_idx = page_num - 1
            page = doc[page_idx]
            text = str(item.get("text", ""))
            if not text:
                continue

            x = float(item["x"])
            y = float(item["y"])
            font_alias = str(item.get("font", "sans")).strip().lower()
            font_size = float(item.get("font_size", 11.0))
            default_color = _DEFAULT_SIGNATURE_COLOR if font_alias == "signature" else _DEFAULT_TEXT_COLOR
            color = _parse_color(item.get("color"), default=default_color)
            align = str(item.get("align", "left")).strip().lower()
            max_width = float(item["max_width"]) if item.get("max_width") is not None else None

            fontfile, py_fontname = _resolve_font_spec(font_alias)
            cache_key = (page_idx, py_fontname)
            if cache_key not in registered_fonts:
                if fontfile:
                    page.insert_font(fontname=py_fontname, fontfile=fontfile)
                    registered_fonts[cache_key] = pymupdf.Font(fontfile=fontfile)
                else:
                    registered_fonts[cache_key] = pymupdf.Font(fontname=py_fontname)
            font_obj = registered_fonts[cache_key]

            rendered_width = _measure_text_width(text, font_obj, font_size)
            if max_width is not None and max_width > 0 and rendered_width > max_width:
                # Proportionally scale down font size (bounded at `_MIN_AUTO_FONT_SIZE`) so long values never spill past lines.
                scaled = font_size * (max_width / rendered_width)
                font_size = max(_MIN_AUTO_FONT_SIZE, round(scaled, 2))
                rendered_width = _measure_text_width(text, font_obj, font_size)

            draw_x = x
            if max_width is not None and max_width > 0:
                if align == "center":
                    draw_x = x + (max_width - rendered_width) / 2.0
                elif align == "right":
                    draw_x = x + (max_width - rendered_width)

            page.insert_text(
                pymupdf.Point(draw_x, y),
                text,
                fontsize=font_size,
                fontname=py_fontname,
                color=color,
                overlay=True,
            )
            touched_pages.add(page_idx)
            overlays_applied += 1

        # 3. Apply viewer-independent vector checkmarks / X marks.
        for item in checkmarks or []:
            page_num = int(item.get("page", 1))
            if page_num < 1 or page_num > total_pages:
                raise ValueError(f"checkmark page {page_num} out of range (1..{total_pages}).")
            page_idx = page_num - 1
            _draw_vector_checkmark(
                doc[page_idx],
                x=float(item["x"]),
                y=float(item["y"]),
                size=float(item.get("size", 10.0)),
                style=str(item.get("style", "check")),
                color=_parse_color(item.get("color"), default=_DEFAULT_TEXT_COLOR),
            )
            touched_pages.add(page_idx)
            checkmarks_applied += 1

        # 4. Apply raster image stamps (e.g. `.secrets/signature.png`).
        for item in image_overlays or []:
            page_num = int(item.get("page", 1))
            if page_num < 1 or page_num > total_pages:
                raise ValueError(f"image_overlay page {page_num} out of range (1..{total_pages}).")
            rect_vals = item.get("rect")
            if not isinstance(rect_vals, (list, tuple)) or len(rect_vals) != 4:
                raise ValueError("image_overlay requires rect=[x0, y0, x1, y1].")
            img_path = _resolve_image_overlay_path(item.get("image_path"))
            page_idx = page_num - 1
            target_rect = pymupdf.Rect(
                float(rect_vals[0]),
                float(rect_vals[1]),
                float(rect_vals[2]),
                float(rect_vals[3]),
            )
            doc[page_idx].insert_image(
                target_rect,
                filename=str(img_path),
                keep_proportion=bool(item.get("keep_proportion", True)),
                overlay=True,
            )
            touched_pages.add(page_idx)
            images_applied += 1

        # 5. Flatten interactive AcroForm widgets into page graphics so Preview/Gmail never hide values.
        if flatten and doc.is_form_pdf:
            doc.bake(annots=True, widgets=True)
            flattened = True

        doc.save(str(dest), garbage=3, deflate=True)

        # 6. Render post-fill preview PNGs for closed-loop visual QA inspection.
        preview_paths: list[str] = []
        if render_preview:
            preview_dir = PDF_WORK_DIR / f"{src.stem[:36]}_preview_{_short_path_hash(dest)}"
            preview_dir.mkdir(parents=True, exist_ok=True)
            pages_to_render = sorted(touched_pages) if touched_pages else (
                list(range(total_pages)) if total_pages <= 5 else [0]
            )
            with pymupdf.open(str(dest)) as out_doc:
                for idx in pages_to_render:
                    pix = out_doc[idx].get_pixmap(dpi=preview_dpi, colorspace=pymupdf.csRGB, alpha=False)
                    out_png = preview_dir / f"page_{idx + 1}.png"
                    pix.save(str(out_png))
                    preview_paths.append(str(out_png))

    return {
        "source_pdf": str(src),
        "output_path": str(dest),
        "size_bytes": dest.stat().st_size,
        "filled_fields": filled_fields,
        "unmatched_fields": sorted(remaining_fields),
        "overlays_applied": overlays_applied,
        "checkmarks_applied": checkmarks_applied,
        "images_applied": images_applied,
        "flattened": flattened,
        "preview_image_paths": preview_paths,
    }


def _load_json_arg(raw: Optional[str], label: str, expected_type: type) -> Any:
    """Parse an optional CLI JSON argument and assert its top-level type (`dict` or `list`)."""
    if not raw:
        return None
    parsed = json.loads(raw)
    if not isinstance(parsed, expected_type):
        raise ValueError(f"{label} must decode to a JSON {expected_type.__name__}.")
    return parsed


def main() -> None:
    """CLI entrypoint for inspecting or filling PDF forms."""
    parser = argparse.ArgumentParser(description="Dual-mode PDF form inspector and filler (AcroForm + flat/scanned).")
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--inspect", metavar="PDF", help="Inspect PDF widgets/lines and render gridded coordinate PNGs.")
    mode_group.add_argument("--fill", metavar="PDF", help="Fill AcroForm fields and/or flat overlays into a new PDF.")

    parser.add_argument("--pages", nargs="*", type=int, default=None, help="Optional 1-indexed page numbers to inspect.")
    parser.add_argument("--no-grid", action="store_true", help="Skip rendering coordinate-gridded PNGs during --inspect.")
    parser.add_argument("--no-lines", action="store_true", help="Skip horizontal underline detection during --inspect.")
    parser.add_argument("--grid-step", type=int, default=50, help="Major grid line interval in PDF points (default: 50).")
    parser.add_argument("--dpi", type=int, default=150, help="Render DPI for grid/line detection/previews (default: 150).")

    parser.add_argument("--out", metavar="OUTPUT_PDF", default=None, help="Output PDF path (defaults to logs/pdf_outputs/).")
    parser.add_argument("--fields-json", default=None, help="JSON object mapping AcroForm field_name -> value.")
    parser.add_argument("--overlays-json", default=None, help="JSON array of text_overlay objects.")
    parser.add_argument("--checkmarks-json", default=None, help="JSON array of checkmark objects.")
    parser.add_argument("--images-json", default=None, help="JSON array of image_overlay objects.")
    parser.add_argument("--no-flatten", action="store_true", help="Keep AcroForm widgets interactive instead of baking.")
    parser.add_argument("--no-preview", action="store_true", help="Skip rendering post-fill preview PNGs.")
    parser.add_argument("--json", action="store_true", help="Emit compact/pretty JSON output (always JSON for --inspect/--fill).")
    args = parser.parse_args()

    if args.inspect:
        result = inspect_pdf_form(
            pdf_path=args.inspect,
            pages=args.pages,
            render_grid=not args.no_grid,
            detect_lines=not args.no_lines,
            grid_step=args.grid_step,
            dpi=args.dpi,
        )
    else:
        result = fill_pdf_form(
            pdf_path=args.fill,
            output_path=args.out,
            field_values=_load_json_arg(args.fields_json, "--fields-json", dict),
            text_overlays=_load_json_arg(args.overlays_json, "--overlays-json", list),
            checkmarks=_load_json_arg(args.checkmarks_json, "--checkmarks-json", list),
            image_overlays=_load_json_arg(args.images_json, "--images-json", list),
            flatten=not args.no_flatten,
            render_preview=not args.no_preview,
            preview_dpi=args.dpi,
        )

    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
