"""
vault_reader.py — Pure Python filesystem operations for Vault navigation and recent modification queries (`--today`, `--hours`, `--tree`, `--search`).
No LangChain @tool decorators here. These functions can be used by any agent, CLI call, or HTTP route.
"""
import argparse
from datetime import date, datetime, time, timedelta, timezone
import difflib
import io
import os
import posixpath
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
import yaml

from nexus.core.constants import IGNORE_DIRS, VAULT_PATH

# Binary document extensions parsed via specialized extractors instead of raw UTF-8 `.read_text()`.
BINARY_DOCUMENT_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".xlsx", ".docx"})

# Office ZIP-bomb & XML safety ceilings (Roadmap #45 S5):
# - Cap entry count, single-member uncompressed size, and total archive expansion to stop DoS/OOM bombs.
# - Apply the compression-ratio guard only once a member/archive reaches 1 MiB so tiny repetitive XML
#   boilerplate (e.g. 2 KB of namespace declarations compressing to ~15 B) never false-positives.
_MAX_OFFICE_ZIP_ENTRIES: int = 500
_MAX_OFFICE_SINGLE_MEMBER_BYTES: int = 50 * 1024 * 1024
_MAX_OFFICE_TOTAL_UNCOMPRESSED_BYTES: int = 100 * 1024 * 1024
_MAX_OFFICE_COMPRESSION_RATIO: float = 100.0
_MIN_RATIO_CHECK_BYTES: int = 1024 * 1024
_MAX_OFFICE_FILE_BYTES: int = 100 * 1024 * 1024
_ZIP_READ_CHUNK_BYTES: int = 65_536

# Built-in OOXML SpreadsheetML `numFmtId` values designating dates, datetimes, and times.
_EXCEL_DATE_NUM_FMT_IDS: frozenset[int] = frozenset({
    14, 15, 16, 17, 27, 28, 29, 30, 31, 36, 50, 51, 52, 53, 54, 55, 56, 57, 58,
})
_EXCEL_DATETIME_NUM_FMT_IDS: frozenset[int] = frozenset({22})
_EXCEL_TIME_NUM_FMT_IDS: frozenset[int] = frozenset({18, 19, 20, 21, 45, 46, 47})
# OOXML namespaces used in `.xlsx` and `.docx` archives.
_XLSX_MAIN_NS: str = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_XLSX_REL_NS: str = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_DOCX_MAIN_NS: str = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

def read_toc_content() -> str:
    """Reads the Table of Contents.md file to understand the folder structure of the Vault."""
    toc_path = VAULT_PATH / "Table of Contents.md"
    try:
        with open(toc_path, 'r', encoding='utf-8') as f:
            return f.read()
    except Exception as e:
        return f"Error reading Table of Contents: {str(e)}"


def _resolve_vault_dir(rel_path: Optional[str]) -> Tuple[Optional[Path], Optional[str]]:
    """Resolves a folder path against VAULT_PATH, enforcing containment within VAULT_PATH.resolve().

    Rejects absolute paths, drive-letter paths, directory traversal escapes, and non-directories.
    Returns (resolved_dir_path, None) on success or (None, error_message) on failure.
    """
    resolved_vault = VAULT_PATH.resolve()
    if not rel_path:
        return resolved_vault, None

    clean = rel_path.strip()
    # Reject absolute and Windows drive-letter paths upfront before Path construction
    if (
        clean.startswith(("/", "\\"))
        or os.path.isabs(clean)
        or bool(re.match(r"^[a-zA-Z]:", clean))
        or Path(clean).is_absolute()
        or bool(Path(clean).drive)
    ):
        return None, f"Error: Refusing to access path outside the Vault: '{rel_path}'"

    # .resolve() collapses any '..' components and evaluates symlinks to their canonical target
    resolved_dir = (resolved_vault / clean).resolve()
    # is_relative_to guarantees resolved_dir is strictly inside the Vault root directory
    if not resolved_dir.is_relative_to(resolved_vault):
        return None, f"Error: Refusing to access path outside the Vault: '{rel_path}'"

    if not resolved_dir.exists() or not resolved_dir.is_dir():
        return (
            None,
            f"Error: Path '{rel_path}' does not exist or is not a directory. "
            f"Call with no arguments to see available folders.",
        )

    return resolved_dir, None


# Optional[str] / Optional[int] are union types (str | None, int | None) allowing callers to omit path/depth limits.
def get_directory_tree(
    path: Optional[str] = None,
    show_files: bool = False,
    max_depth: Optional[int] = None,
    max_files_per_dir: Optional[int] = None,
) -> str:
    """
    Returns an indented directory tree string.
    
    Args:
        path: Optional relative path from Vault root.
        show_files: If True, include files in the output.
        max_depth: Optional maximum folder depth to expand as separate lines; deeper child folders collapse inline.
        max_files_per_dir: Optional per-folder file cap; when exceeded, omits older leading files and keeps the latest tail entries.
    """
    start_path, err = _resolve_vault_dir(path)
    if err:
        return err

    lines: List[str] = []
    # Start recursive traversal at depth=1 (immediate children of start_path).
    _build_tree(
        start_path,
        lines,
        prefix="",
        show_files=show_files,
        max_depth=max_depth,
        max_files_per_dir=max_files_per_dir,
        current_depth=1,
    )

    if not lines:
        return f"No contents found at '{path or 'Vault root'}'."

    header = f"{path.strip()}/" if path else "Vault/"
    return header + "\n" + "\n".join(lines)


def _build_tree(
    directory: Path,
    lines: list,
    prefix: str,
    show_files: bool,
    max_depth: Optional[int] = None,
    max_files_per_dir: Optional[int] = None,
    current_depth: int = 1,
):
    """Recursively build an indented tree representation of a directory."""
    try:
        # Sort directory entries alphabetically by filename (case-sensitive) for deterministic prompt caching.
        entries = sorted(directory.iterdir(), key=lambda e: e.name)
    except PermissionError:
        # Ignore OS-protected folders rather than crashing the entire tree traversal.
        return

    resolved_vault = VAULT_PATH.resolve()
    # List comprehensions filter entries into directories (excluding IGNORE_DIRS and symlinks escaping the Vault) and files.
    dirs = [
        e for e in entries
        if e.is_dir()
        and e.name not in IGNORE_DIRS
        and e.resolve().is_relative_to(resolved_vault)
    ]
    files = [
        e for e in entries
        if e.is_file()
        and e.resolve().is_relative_to(resolved_vault)
    ] if show_files else []

    for d in dirs:
        # When max_depth is reached, collapse immediate child folders inline (e.g. `dir/ [sub1, sub2]`) to save vertical lines.
        if max_depth is not None and current_depth >= max_depth:
            try:
                sub_dirs = sorted(
                    e.name for e in d.iterdir()
                    if e.is_dir()
                    and e.name not in IGNORE_DIRS
                    and e.resolve().is_relative_to(resolved_vault)
                )
            except PermissionError:
                sub_dirs = []
            inline_suffix = f" [{', '.join(sub_dirs)}]" if sub_dirs else ""
            lines.append(f"{prefix}  {d.name}/{inline_suffix}")
        else:
            lines.append(f"{prefix}  {d.name}/")
            _build_tree(
                d,
                lines,
                prefix=prefix + "  ",
                show_files=show_files,
                max_depth=max_depth,
                max_files_per_dir=max_files_per_dir,
                current_depth=current_depth + 1,
            )

    # Optional per-directory file truncation (`max_files_per_dir`):
    # When seeded context briefs snapshot sections containing high-cardinality chronological folders
    # (e.g., `Saved Job Listings/YYYY-MM-DD - ...`), keeping the trailing `max_files_per_dir` entries
    # preserves the most recent ISO-dated files while preventing 10K+ char historical file dumps.
    if max_files_per_dir is not None and max_files_per_dir > 0 and len(files) > max_files_per_dir:
        omitted_count = len(files) - max_files_per_dir
        lines.append(f"{prefix}  ... (+{omitted_count} earlier files; call get_directory_structure to list all)")
        visible_files = files[-max_files_per_dir:]
    else:
        visible_files = files

    for f in visible_files:
        lines.append(f"{prefix}  {f.name}")


def _parse_frontmatter_tags(content: str) -> list:
    """Extract tags from YAML frontmatter using lightweight regex parsing."""
    fm_match = re.match(r'^---\s*\r?\n(.*?)\r?\n---', content, re.DOTALL)
    if not fm_match:
        return []

    frontmatter = fm_match.group(1)

    # Try inline style: tags: [tag1, tag2]
    inline_match = re.search(r'tags:\s*\[([^\]]*)\]', frontmatter)
    if inline_match:
        raw = inline_match.group(1)
        return [t.strip().strip('"').strip("'") for t in raw.split(',') if t.strip()]

    # Try list style: tags:\n  - tag1\n  - tag2
    list_match = re.search(r'tags:\s*\r?\n((?:\s+-\s+.*\r?\n?)+)', frontmatter)
    if list_match:
        raw_lines = list_match.group(1).strip().splitlines()
        tags = []
        for line in raw_lines:
            line = line.strip()
            if line.startswith('- '):
                tags.append(line[2:].strip().strip('"').strip("'"))
        return tags

    return []


# Compiled frontmatter fence regex: captures YAML block between leading `---` fences (`re.DOTALL` lets `.` span newlines).
_FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---(?:\r?\n|$)", re.DOTALL)
# ATX heading regex: matches `#` through `######`, capturing hashes and heading text while stripping trailing `#` closes.
_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
# Fenced code block delimiter regex: matches leading `` ``` `` or `~~~` (3+ identical chars) to ignore `#` inside code.
_CODE_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
# Obsidian callout opener regex: matches `> [!note]`, `> [!warning]`, `> [!abstract]`, etc.
_CALLOUT_OPENER_RE = re.compile(r"^>\s*\[![A-Za-z0-9_-]+\]")


# `content: str` is raw Markdown note text.
# -> Tuple[Dict[str, Any], int] returns `(parsed_yaml_dict, fm_end_line_1idx)` where `fm_end_line_1idx` is 0 if absent.
def parse_frontmatter(content: str) -> Tuple[Dict[str, Any], int]:
    """Deterministically parses YAML frontmatter via PyYAML and returns `(frontmatter_dict, closing_fence_line_1idx)`."""
    if not content:
        return {}, 0

    # Strip an optional UTF-8 Byte Order Mark (`\ufeff`) so Windows-saved notes still match leading `---`.
    normalized = content.lstrip("\ufeff")
    match = _FRONTMATTER_RE.match(normalized)
    if not match:
        return {}, 0

    # `splitlines()` drops a trailing newline, so `len(prefix.splitlines())` equals the 1-indexed closing `---` line.
    fm_end_line = len(normalized[: match.end()].splitlines())
    raw_yaml = match.group(1)
    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError:
        return {}, fm_end_line

    if isinstance(parsed, dict):
        return parsed, fm_end_line
    return {}, fm_end_line


def _extract_instructions_regex_fallback(frontmatter_body: str) -> List[str]:
    """Regex fallback for `instructions:` when PyYAML rejects unquoted colons or malformed YAML inside frontmatter."""
    if not frontmatter_body:
        return []

    # Case 1: Inline YAML array syntax (`instructions: [Rule 1, Rule 2]`).
    inline_match = re.search(r"^instructions:\s*\[([^\]]*)\]", frontmatter_body, re.MULTILINE)
    if inline_match:
        items = []
        for raw_item in inline_match.group(1).split(","):
            cleaned = raw_item.strip().strip('"').strip("'").strip()
            if cleaned:
                items.append(cleaned)
        return items

    # Case 2: Multi-line YAML bullet list syntax (`instructions:\n  - Rule 1`).
    list_match = re.search(r"^instructions:\s*\r?\n((?:\s*-\s+.*\r?\n?)+)", frontmatter_body, re.MULTILINE)
    if list_match:
        items = []
        for raw_line in list_match.group(1).splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("- "):
                val = stripped[2:].strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                    val = val[1:-1].strip()
                if val:
                    items.append(val)
        return items

    # Case 3: Single-line scalar (`instructions: Always keep synced.`).
    scalar_match = re.search(r"^instructions:\s*(.+)$", frontmatter_body, re.MULTILINE)
    if scalar_match:
        val = scalar_match.group(1).strip()
        if val and not val.startswith("["):
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1].strip()
            return [val] if val else []

    return []


# `content: str` is raw Markdown note text.
# -> Tuple[List[str], int] returns normalized `instructions:` rule strings plus the 1-indexed closing frontmatter line.
def extract_frontmatter_instructions(content: str) -> Tuple[List[str], int]:
    """Extracts and normalizes document-level `instructions:` contracts from YAML frontmatter (with regex fallback)."""
    fm, fm_end_line = parse_frontmatter(content)

    if not fm and fm_end_line > 0:
        normalized = content.lstrip("\ufeff")
        match = _FRONTMATTER_RE.match(normalized)
        if match:
            return _extract_instructions_regex_fallback(match.group(1)), fm_end_line
        return [], fm_end_line

    raw_val = fm.get("instructions")
    if raw_val is None:
        return [], fm_end_line

    if isinstance(raw_val, str):
        cleaned = raw_val.strip()
        return ([cleaned] if cleaned else []), fm_end_line

    if isinstance(raw_val, list):
        items: List[str] = []
        for entry in raw_val:
            if isinstance(entry, dict):
                # PyYAML parses unquoted `- Rule: detail` bullets as 1-key dicts; reconstruct clean text.
                for k, v in entry.items():
                    text_part = f"{k}: {v}" if v is not None else f"{k}:"
                    if text_part.strip():
                        items.append(text_part.strip())
            elif entry is not None:
                cleaned = str(entry).strip()
                if cleaned:
                    items.append(cleaned)
        return items, fm_end_line

    if isinstance(raw_val, dict):
        items = []
        for key, val in raw_val.items():
            if val is not None and str(val).strip():
                items.append(f"{key}: {str(val).strip()}")
        return items, fm_end_line

    return [], fm_end_line


# `content: str` is raw Markdown note text.
# `-> Optional[str]` returns the trimmed single-line `description:` value from YAML frontmatter, or None if absent.
def extract_frontmatter_description(content: str) -> Optional[str]:
    """Extract the YAML frontmatter `description:` field (with regex fallback) for unbounded `read_file` headers."""
    fm, fm_end_line = parse_frontmatter(content)
    raw_desc = fm.get("description") if isinstance(fm, dict) else None
    if raw_desc is not None:
        cleaned = " ".join(str(raw_desc).split()).strip()
        if cleaned:
            return cleaned
    if fm_end_line > 0 and not fm:
        normalized = content.lstrip("\ufeff")
        match = _FRONTMATTER_RE.match(normalized)
        if match:
            desc_m = re.search(r"^description:\s*(.+)$", match.group(1), re.MULTILINE)
            if desc_m:
                val = desc_m.group(1).strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                    val = val[1:-1].strip()
                if val:
                    return val
    return None


# `content: str` is full Markdown text; `max_headings: int` caps outline length on massive logs.
# `-> str` returns a compact line-numbered section outline (`- \`## Heading\` (L12–84)`) for truncated reads.
def format_heading_outline(content: str, max_headings: int = 35) -> str:
    """Build a compact line-numbered Markdown heading TOC appended when an unbounded `read_file` is truncated."""
    headings = extract_all_headings_with_rules(content)
    if not headings:
        return ""
    total_lines = len(content.splitlines())
    entries: List[str] = []
    for idx, h in enumerate(headings[:max_headings]):
        end_line = total_lines
        for nxt in headings[idx + 1 :]:
            if nxt["level"] <= h["level"]:
                end_line = nxt["line"] - 1
                break
        span = f"L{h['line']}" if end_line <= h["line"] else f"L{h['line']}–{end_line}"
        entries.append(f"- `{h['raw_heading']}` ({span})")
    if len(headings) > max_headings:
        entries.append(f"- ... (+{len(headings) - max_headings} more headings)")
    return "[Section Outline]:\n" + "\n".join(entries)


# `all_lines: List[str]` is the note split by line; `s_idx: int` is 0-indexed start line.
# `max_lines: int` / `max_chars: int` enforce both vertical line and character ceilings on unbounded reads.
# `-> Tuple[int, bool]` returns `(effective_end_idx_exclusive, was_truncated)`.
def compute_unbounded_read_end_idx(
    all_lines: List[str],
    s_idx: int,
    max_lines: int,
    max_chars: int,
) -> Tuple[int, bool]:
    """Compute the exclusive end-line index bounded by both `max_lines` and `max_chars` without splitting mid-line."""
    total_lines = len(all_lines)
    hard_line_end = min(total_lines, s_idx + max(1, max_lines))
    acc_chars = 0
    e_idx = s_idx
    for idx in range(s_idx, hard_line_end):
        line_len = len(all_lines[idx]) + 1
        # Always include at least the first line even if it is an unusually long single-line paragraph
        if e_idx > s_idx and (acc_chars + line_len) > max_chars:
            break
        acc_chars += line_len
        e_idx = idx + 1
    return e_idx, e_idx < total_lines


# `all_lines: List[str]` is the document split by line; `s_idx: int` is 0-indexed start line;
# `end_line: int` is 1-indexed inclusive requested end line; `max_chars: int` is hard character ceiling.
# `-> Tuple[List[str], int, bool]` returns `(selected_lines, effective_end_idx_exclusive, was_truncated)`.
def compute_explicit_read_slice(
    all_lines: List[str],
    s_idx: int,
    end_line: int,
    max_chars: int,
) -> Tuple[List[str], int, bool]:
    """Enforce a hard character ceiling on explicit `end_line` reads, including single-line wide-row clamping."""
    total_lines = len(all_lines)
    if total_lines == 0 or s_idx >= total_lines:
        return [], s_idx, False
    requested_end = min(total_lines, max(s_idx, end_line))
    if requested_end <= s_idx:
        return [], s_idx, False
    eff_max_chars = max(500, int(max_chars))
    e_idx, _ = compute_unbounded_read_end_idx(
        all_lines,
        s_idx,
        max_lines=max(1, requested_end - s_idx),
        max_chars=eff_max_chars,
    )
    e_idx = min(e_idx, requested_end)
    selected = list(all_lines[s_idx:e_idx])
    was_truncated = e_idx < requested_end
    # Clamp single-line overflow (e.g., 780-column spreadsheet rows) so one row cannot bypass `max_chars`.
    if len(selected) == 1 and len(selected[0]) > eff_max_chars:
        overflow = len(selected[0]) - eff_max_chars
        selected[0] = (
            f"{selected[0][:eff_max_chars]}…[+{overflow:,} chars truncated — "
            "very wide row; delegate this file to a subagent or use a narrower slice]"
        )
        was_truncated = True
    return selected, e_idx, was_truncated


def _is_plain_lead_in_boundary(line: str) -> bool:
    """Returns True when a line following a 1-line heading rule is EOF, blank, heading, table, HR, or list item."""
    if not line:
        return True
    if line.startswith(("#", "|", "---", "***", "- ", "* ", "+ ")):
        return True
    return bool(re.match(r"^\d+[.)]\s", line))


def _extract_inline_heading_rule_with_span(
    lines: List[str],
    heading_idx: int,
) -> Tuple[Optional[str], Optional[int]]:
    """Extracts an inline directive immediately beneath a heading and returns `(rule_text, 1idx_end_line)`."""
    n_lines = len(lines)
    j = heading_idx + 1
    blank_count = 0

    # Skip at most 1 blank line between a heading and an explicit italic/callout directive.
    while j < n_lines and not lines[j].strip():
        blank_count += 1
        if blank_count > 1:
            return None, None
        j += 1

    if j >= n_lines:
        return None, None

    s = lines[j].strip()
    if not s:
        return None, None

    # Case A: Single-asterisk (`*...*`) or single-underscore (`_..._`) italic directive (excluding `* ` bullets and `**bold**`).
    is_single_star_italic = (
        s.startswith("*")
        and not s.startswith(("* ", "**"))
        and s.endswith("*")
        and not re.fullmatch(r"\*+", s)
        and len(s) > 2
    )
    is_single_under_italic = (
        s.startswith("_")
        and not s.startswith(("_ ", "__"))
        and s.endswith("_")
        and not re.fullmatch(r"_+", s)
        and len(s) > 2
    )
    if is_single_star_italic or is_single_under_italic:
        return s[:400], j + 1

    # Case B: Obsidian callout block (`> [!note]`, `> [!warning]`, `> [!abstract]`, etc.) up to 4 lines / 400 chars.
    if _CALLOUT_OPENER_RE.match(s):
        collected: List[str] = [s]
        total_len = len(s)
        end_idx = j
        k = j + 1
        while k < n_lines and len(collected) < 4:
            nxt = lines[k].strip()
            if not nxt.startswith(">"):
                break
            if total_len + 1 + len(nxt) > 400:
                break
            collected.append(nxt)
            total_len += 1 + len(nxt)
            end_idx = k
            k += 1
        return "\n".join(collected), end_idx + 1

    # Case C: Immediate 1-line plain lead-in rule directly below heading (0 blank lines, e.g. `## Active\nReserved strictly for...`).
    if blank_count == 0 and len(s) <= 350:
        disallowed_prefixes = ("#", "- ", "* ", "+ ", "|", "```", "~~~", "---", "***", ">", "**")
        if not s.startswith(disallowed_prefixes) and not re.match(r"^\d+[.)]\s", s):
            next_stripped = lines[j + 1].strip() if (j + 1) < n_lines else ""
            if _is_plain_lead_in_boundary(next_stripped):
                return s, j + 1

    return None, None


def _extract_inline_heading_rule(lines: List[str], heading_idx: int) -> Optional[str]:
    """Detects an italic directive, Obsidian callout, or 1-line lead-in rule immediately beneath a heading."""
    rule_text, _ = _extract_inline_heading_rule_with_span(lines, heading_idx)
    return rule_text


# `content: str` is raw Markdown note text.
# -> List[Dict[str, Any]] returns headings in file order with `level`, `text`, `raw_heading`, `line`, `inline_rule`, `rule_end_line`.
def extract_all_headings_with_rules(content: str) -> List[Dict[str, Any]]:
    """Scans Markdown headings (skipping frontmatter and fenced code blocks) alongside any inline heading rules."""
    if not content:
        return []

    _, fm_end_line = parse_frontmatter(content)
    lines = content.splitlines()
    headings: List[Dict[str, Any]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for idx, raw_line in enumerate(lines):
        line_num = idx + 1
        # Skip YAML frontmatter lines (`1..fm_end_line`) so YAML comments or `---` never parse as body headings.
        if line_num <= fm_end_line:
            continue

        stripped = raw_line.strip()
        fence_match = _CODE_FENCE_RE.match(raw_line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and stripped == marker:
                in_fence = False
                fence_char = ""
                fence_len = 0
            continue

        if in_fence:
            continue

        h_match = _ATX_HEADING_RE.match(stripped)
        if not h_match:
            continue

        hashes, text = h_match.group(1), h_match.group(2).strip()
        inline_rule, rule_end_line = _extract_inline_heading_rule_with_span(lines, idx)
        headings.append(
            {
                "level": len(hashes),
                "text": text,
                "raw_heading": stripped,
                "line": line_num,
                "inline_rule": inline_rule,
                "rule_end_line": rule_end_line,
            }
        )

    return headings


# `target_line_1idx: int` is the 1-indexed line whose enclosing heading stack is needed.
# `inclusive: bool = False` includes a heading sitting exactly on `target_line_1idx` when True (write gate) vs strictly `<` (partial read).
def extract_heading_context_for_line(
    content: str,
    target_line_1idx: int,
    inclusive: bool = False,
) -> List[Dict[str, Any]]:
    """Returns the active ancestor heading stack (outermost to innermost) enclosing `target_line_1idx`."""
    if target_line_1idx <= 0:
        return []

    stack: List[Dict[str, Any]] = []
    for heading in extract_all_headings_with_rules(content):
        h_line = heading["line"]
        if h_line < target_line_1idx:
            # Pop headings at equal or deeper level (`>=`) so ended sibling/child sections unwind cleanly.
            while stack and stack[-1]["level"] >= heading["level"]:
                stack.pop()
            stack.append(heading)
        elif h_line == target_line_1idx:
            # If `target_line_1idx` is itself a heading, still unwind ended siblings before optionally pushing it.
            while stack and stack[-1]["level"] >= heading["level"]:
                stack.pop()
            if inclusive:
                stack.append(heading)
            break
        else:
            break
    return stack


def format_partial_read_context(
    content: str,
    start_line_1idx: int,
    end_line_1idx: int,
) -> str:
    """Formats missing frontmatter `instructions:` and enclosing heading rules to prepend on sliced `read_file` reads."""
    fm_instructions, fm_end_line = extract_frontmatter_instructions(content)
    # Include frontmatter instructions whenever the slice starts past line 1 OR ends before the closing `---` fence.
    include_fm = bool(fm_instructions) and (start_line_1idx > 1 or end_line_1idx < fm_end_line)
    enclosing = extract_heading_context_for_line(content, start_line_1idx, inclusive=False) if start_line_1idx > 1 else []

    if not include_fm and not enclosing:
        return ""

    parts: List[str] = ["[Document Context — Always obey when reading or editing this slice]"]
    if include_fm:
        parts.append("Document Instructions (frontmatter):")
        for rule in fm_instructions:
            parts.append(f"  - {rule}")
    if enclosing:
        parts.append("Enclosing Section Path:")
        for heading in enclosing:
            rule = heading.get("inline_rule")
            if rule:
                formatted_rule = rule.replace("\n", "\n      ")
                parts.append(f"  - `{heading['raw_heading']}` (L{heading['line']}) — {formatted_rule}")
            else:
                parts.append(f"  - `{heading['raw_heading']}` (L{heading['line']})")
    return "\n".join(parts)


# `raw_seg: str` is one segment of a `>`-delimited heading selector (e.g. `"## Tasks"` or `"Tasks"`).
# `-> Tuple[Optional[int], str]` returns `(optional_heading_level, normalized_lowercase_title)`.
def _parse_heading_selector_segment(raw_seg: str) -> Tuple[Optional[int], str]:
    """Parse a single heading path segment into an optional `#`-count level and normalized title text."""
    cleaned = raw_seg.strip().strip("`")
    m = _ATX_HEADING_RE.match(cleaned)
    if m:
        return len(m.group(1)), m.group(2).strip().lower()
    return None, cleaned.lower()


# `content: str` is full Markdown note text.
# `section_heading: str` is a heading or `>`-delimited ancestor chain (e.g. `"# Today > ## Tasks"` or `"## Event Log"`).
# `section_mode: str` selects `"append"` (append at end of section) vs `"replace"` (replace section body/block).
# `new_body: str` is the Markdown text to append or replace into the resolved section.
# `-> Tuple[Optional[str], Optional[str], Optional[str]]` returns `(patched_content, gate_target_text, error_msg)`.
def apply_markdown_section_edit(
    content: str,
    section_heading: str,
    section_mode: str,
    new_body: str,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Apply a disambiguated `append` or `replace` edit to a Markdown section identified by `section_heading`.

    Rejects duplicate/ambiguous bare section names instead of duplicating text across multiple sections,
    returning exact `'# Parent > ## Child' (L<n>)` paths so the caller can disambiguate cleanly.
    """
    mode = (section_mode or "append").strip().lower()
    if mode not in ("append", "replace"):
        return None, None, f"Error: Invalid `section_mode='{section_mode}'`. Expected `'append'` or `'replace'`."

    raw_segments = [seg.strip() for seg in (section_heading or "").split(">") if seg.strip()]
    if not raw_segments:
        return None, None, "Error: `section_heading` cannot be empty when performing a section edit."

    parsed_segments = [_parse_heading_selector_segment(seg) for seg in raw_segments]
    if any(not title for _, title in parsed_segments):
        return None, None, f"Error: Malformed `section_heading='{section_heading}'`."

    all_headings = extract_all_headings_with_rules(content)
    if not all_headings:
        return None, None, "Error: Target note has no Markdown headings; use `target` + `replacement` instead."

    uses_crlf = "\r\n" in content
    nl = "\r\n" if uses_crlf else "\n"
    norm_content = content.replace("\r\n", "\n")
    lines = norm_content.split("\n")
    # Drop trailing empty element caused by a final newline so line indices stay 0..N-1
    had_trailing_nl = norm_content.endswith("\n")
    if had_trailing_nl:
        lines = lines[:-1]
    total_lines = len(lines)

    # Build section descriptors with full ancestor chains and `[start_line_1idx, end_line_1idx]` spans
    sections: List[Dict[str, Any]] = []
    for idx, h in enumerate(all_headings):
        end_line_1idx = total_lines
        for nxt in all_headings[idx + 1 :]:
            if nxt["level"] <= h["level"]:
                end_line_1idx = nxt["line"] - 1
                break
        ancestors = extract_heading_context_for_line(norm_content, h["line"], inclusive=True)
        path_display = " > ".join(a["raw_heading"] for a in ancestors)
        sections.append(
            {
                "heading": h,
                "ancestors": ancestors,
                "path_display": path_display,
                "start_line": h["line"],
                "end_line": end_line_1idx,
            }
        )

    def _matches_chain(ancestors: List[Dict[str, Any]]) -> bool:
        """Check whether `parsed_segments` matches the target heading (last ancestor) and ordered ancestors."""
        if len(parsed_segments) > len(ancestors):
            return False
        target_lvl, target_title = parsed_segments[-1]
        leaf = ancestors[-1]
        if leaf["text"].lower() != target_title:
            return False
        if target_lvl is not None and leaf["level"] != target_lvl:
            return False
        if len(parsed_segments) == 1:
            return True
        # Match preceding path segments in order across earlier ancestors (`# Today > ### Morning` or `# Today > ## Tasks`)
        anc_idx = 0
        for req_lvl, req_title in parsed_segments[:-1]:
            found = False
            while anc_idx < len(ancestors) - 1:
                cand = ancestors[anc_idx]
                anc_idx += 1
                if cand["text"].lower() == req_title and (req_lvl is None or cand["level"] == req_lvl):
                    found = True
                    break
            if not found:
                return False
        return True

    matched = [sec for sec in sections if _matches_chain(sec["ancestors"])]
    if not matched:
        available = ", ".join(f"`{s['path_display']}` (L{s['start_line']})" for s in sections[:12])
        more = f" (+{len(sections) - 12} more)" if len(sections) > 12 else ""
        return (
            None,
            None,
            f"Error: Section `{section_heading}` not found. Available sections: {available}{more}.",
        )

    if len(matched) > 1:
        candidates = "; ".join(f"`{s['path_display']}` (L{s['start_line']})" for s in matched)
        return (
            None,
            None,
            (
                f"Error: Ambiguous `section_heading='{section_heading}'` matched {len(matched)} sections: {candidates}. "
                f"Pass the full `'Parent > Child'` heading path in `section_heading` so entries are never duplicated."
            ),
        )

    target_sec = matched[0]
    h_info = target_sec["heading"]
    h_idx = target_sec["start_line"] - 1
    end_idx = target_sec["end_line"]
    # Return the exact 1-indexed start line (`L:<n>`) so `check_write_instruction_gate` inspects the disambiguated section
    gate_anchor = f"__LINE__:{target_sec['start_line']}"
    clean_body = new_body.replace("\r\n", "\n").strip("\n")

    if mode == "append":
        if not clean_body.strip():
            return None, None, "Error: `replacement` cannot be empty when `section_mode='append'`."
        # Locate last non-blank line inside this section so appended entries sit cleanly above trailing blank separators
        last_content_idx = h_idx
        for i in range(end_idx - 1, h_idx, -1):
            if lines[i].strip():
                last_content_idx = i
                break
        body_lines = clean_body.split("\n")
        # Insert a blank separator line when appending directly under a bare heading or appending a new Markdown subheading
        needs_leading_blank = clean_body.lstrip().startswith("#") or (
            last_content_idx == h_idx and not clean_body.lstrip().startswith(("- ", "* ", "+ ", "|"))
        )
        inserted: List[str] = ([""] if needs_leading_blank else []) + body_lines
        # Ensure one blank line separates the appended block from any following sibling/parent heading
        trailing_sep: List[str] = [""] if end_idx < total_lines else []
        new_lines = lines[: last_content_idx + 1] + inserted + trailing_sep + lines[end_idx:]
    else:
        # `mode == "replace"`: if `clean_body` opens with an ATX heading of the same level (e.g. rolling `# Today (Mon)`
        # forward to `# Today (Tue)`), replace the heading line itself; otherwise preserve the heading + any inline rule.
        first_line = clean_body.split("\n", 1)[0].strip() if clean_body else ""
        first_h = _ATX_HEADING_RE.match(first_line)
        replace_heading_line = bool(first_h and len(first_h.group(1)) == h_info["level"])
        if replace_heading_line:
            body_start_idx = h_idx
            replacement_lines = clean_body.split("\n") if clean_body else []
        else:
            rule_end_1idx = h_info.get("rule_end_line")
            # Preserve inline heading directive (`*rule*` / callout) unless the caller explicitly repeated it
            inline_rule_txt = (h_info.get("inline_rule") or "").strip()
            repeats_rule = bool(inline_rule_txt and clean_body.lstrip().startswith(inline_rule_txt))
            body_start_idx = (rule_end_1idx if (rule_end_1idx and not repeats_rule) else target_sec["start_line"])
            replacement_lines = ([""] + clean_body.split("\n")) if clean_body else []

        trailing_sep = [""] if (end_idx < total_lines and replacement_lines) else []
        new_lines = lines[:body_start_idx] + replacement_lines + trailing_sep + lines[end_idx:]

    assembled = nl.join(new_lines) + (nl if (had_trailing_nl or content == "") else "")
    return assembled, gate_anchor, None


# Optional[int] (int | None) allows callers to optionally slice a specific 1-indexed line range (start_line..end_line) for large files.
# Optional[int] for start_page/end_page allows document callers to inspect specific page slices of multi-page PDF documents.
def _read_pdf_content(
    pdf_path: Path,
    rel_path: Path,
    start_page: Optional[int] = None,
    end_page: Optional[int] = None,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
) -> str:
    """Reads and extracts text, structured tables, and layout-aware content from a PDF document.

    Utilizes PyMuPDF (`pymupdf`) to extract text with columnar block sorting and convert detected
    tabular regions directly into GitHub Flavored Markdown tables (`tab.to_markdown()`).
    Flags scanned/image-only pages where text density is near zero so agents recognize image documents.

    Args:
        pdf_path: Absolute resolved Path to the target PDF file on disk.
        rel_path: Vault-relative Path for header display.
        start_page: Optional 1-indexed starting page number (inclusive).
        end_page: Optional 1-indexed ending page number (inclusive).
        start_line: Optional 1-indexed starting line number of the assembled text (inclusive).
        end_line: Optional 1-indexed ending line number of the assembled text (inclusive).
    """
    try:
        import pymupdf
    except ImportError:
        return f"Error reading PDF {rel_path}: 'pymupdf' package is not installed."

    try:
        # Open PDF document handle using PyMuPDF context manager for deterministic resource disposal
        with pymupdf.open(pdf_path) as doc:
            total_pages = len(doc)
            if total_pages == 0:
                return f"--- File: {rel_path} (Empty PDF document, 0 pages) ---"

            s_page = max(1, start_page) if start_page and start_page > 0 else 1
            e_page = min(total_pages, end_page) if end_page and end_page > 0 else total_pages

            if s_page > total_pages:
                return (
                    f"Error: Requested start_page ({s_page}) exceeds total document pages "
                    f"({total_pages}) in '{rel_path}'."
                )

            extracted_sections: List[str] = []

            # Iterate 0-indexed page indices within requested [s_page-1, e_page) bounds
            for page_idx in range(s_page - 1, e_page):
                # Assign to persistent local variable to avoid weakref garbage collection during table analysis
                page = doc[page_idx]
                page_num = page_idx + 1

                # 1. Detect tabular structures via PyMuPDF native table recognition
                # CRITICAL RESILIENCE DIRECTIVE (`use_layout=False`):
                # PyMuPDF 2.1's native C++ layout analyzer (invoked by default via `page.get_layout()` when `use_layout=True`)
                # contains an uncatchable access violation / NULL pointer dereference bug (SEH 0xc0000005) in `mupdfcpp64.dll`
                # on specific PDF drawing vector streams or receipt fonts (e.g., student loan or banking payment receipts).
                # Because native C++ segfaults bypass Python exception handling and terminate the entire process,
                # passing `use_layout=False` restricts detection to line/edge-based vector analysis, which is memory-safe,
                # fast, and prevents catastrophic crashes of the backend server worker.
                table_entries: List[Tuple[Tuple[float, float, float, float], str]] = []
                try:
                    tabs = page.find_tables(use_layout=False)
                    if tabs and tabs.tables:
                        for tab in tabs:
                            try:
                                md_tab = tab.to_markdown()
                                if md_tab and md_tab.strip():
                                    table_entries.append((tab.bbox, md_tab.strip()))
                            except Exception:
                                pass
                except Exception:
                    pass

                # 2. Extract layout-aware text blocks sorted top-to-bottom, column-by-column
                # Each block tuple: (x0, y0, x1, y1, text, block_no, block_type) where block_type == 0 is text
                page_items: List[Tuple[float, str]] = []
                try:
                    blocks = page.get_text("blocks", sort=True)
                except Exception:
                    blocks = []

                for b in blocks:
                    # Filter for text blocks (block_type 0) with non-whitespace content
                    is_text_block = b[6] == 0 if len(b) > 6 else True
                    if len(b) >= 5 and is_text_block:
                        block_text = b[4].strip()
                        if not block_text:
                            continue

                        # Check if this text block intersects any detected table bounding box
                        block_rect = pymupdf.Rect(b[:4])
                        intersects_table = any(
                            block_rect.intersects(pymupdf.Rect(t_bbox))
                            for t_bbox, _ in table_entries
                        )
                        # Exclude duplicate text that is already captured inside a markdown table
                        if not intersects_table:
                            # Use vertical coordinate y0 (b[1]) for natural page reading sequence
                            page_items.append((b[1], block_text))

                # Inject detected markdown tables positioned by their top boundary (bbox y0)
                for t_bbox, t_markdown in table_entries:
                    page_items.append((t_bbox[1], t_markdown))

                # Sort combined text blocks and markdown tables in chronological reading order
                page_items.sort(key=lambda item: item[0])
                page_text = "\n\n".join(item[1] for item in page_items if item[1])

                # 3. Detect scanned / image-only pages (< 50 chars of extractable text)
                if len(page_text.strip()) < 50:
                    try:
                        images = page.get_images()
                        img_count = len(images)
                    except Exception:
                        img_count = 0

                    if img_count > 0:
                        page_text = (
                            f"[Page {page_num}: Scanned or image document ({img_count} embedded image(s), "
                            f"low text layer density). Use chat upload for multimodal vision inspection.]\n"
                            + (f"\n{page_text}" if page_text.strip() else "")
                        )

                extracted_sections.append(
                    f"--- Page {page_num} of {total_pages} ---\n\n{page_text if page_text.strip() else '[No text on page]'}"
                )

            full_extracted = "\n\n".join(extracted_sections)

            # Optional line slicing on the final assembled text
            if start_line is not None or end_line is not None:
                lines = full_extracted.splitlines()
                total_lines = len(lines)
                s_idx = max(0, (start_line - 1) if start_line and start_line > 0 else 0)
                e_idx = min(total_lines, end_line if end_line is not None else total_lines)
                sliced_body = "\n".join(lines[s_idx:e_idx])
                return (
                    f"--- File: {rel_path} (pages {s_page}-{e_page} of {total_pages}, "
                    f"lines {s_idx + 1}-{e_idx} of {total_lines}) ---\n\n{sliced_body}"
                )

            return f"--- File: {rel_path} (pages {s_page}-{e_page} of {total_pages}) ---\n\n{full_extracted}"
    except Exception as exc:
        return f"Error reading PDF file {rel_path}: {str(exc)}"


# `raw_bytes: bytes` -> `ET.Element` parsed safely with DTD, entity expansion, and XXE blocked.
def _parse_xml_safe(raw_bytes: bytes) -> ET.Element:
    """Parse XML bytes safely, blocking DTDs, billion-laughs entities, and external entities (XXE)."""
    # Prefer `defusedxml` when installed (`forbid_dtd` defaults to False, so pass all 3 flags explicitly).
    try:
        from defusedxml import ElementTree as SafeET

        return SafeET.fromstring(
            raw_bytes,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )
    except ImportError:
        pass

    # Pure-stdlib fallback: reject DTD/ENTITY declarations across UTF-8 and UTF-16 encodings before parsing.
    raw_lower = raw_bytes.lower()
    raw_ascii_folded = raw_lower.replace(b"\x00", b"")
    if b"<!doctype" in raw_ascii_folded or b"<!entity" in raw_ascii_folded:
        raise ValueError("Refusing XML payload containing forbidden DTD or ENTITY declarations.")
    return ET.fromstring(raw_bytes)


# `zf: zipfile.ZipFile` -> `Dict[str, zipfile.ZipInfo]` mapping normalized POSIX member paths to validated headers.
def _validate_office_zip_archive(zf: zipfile.ZipFile) -> Dict[str, zipfile.ZipInfo]:
    """Validate an OOXML ZIP archive's entry count, encryption flags, path safety, and zip-bomb limits."""
    infos = zf.infolist()
    if len(infos) > _MAX_OFFICE_ZIP_ENTRIES:
        raise ValueError(
            f"Office archive exceeds max entry count ({len(infos)} > {_MAX_OFFICE_ZIP_ENTRIES})."
        )

    members: Dict[str, zipfile.ZipInfo] = {}
    total_uncompressed = 0
    total_compressed = 0

    for info in infos:
        if info.is_dir():
            continue
        # Bit 0 (`0x1`) flags encrypted ZIP members; reject rather than prompting or failing mid-stream.
        if info.flag_bits & 0x1:
            raise ValueError(f"Office archive contains encrypted member '{info.filename}'.")

        norm_name = posixpath.normpath(info.filename.replace("\\", "/")).lstrip("/")
        if not norm_name or norm_name == "." or ".." in norm_name.split("/"):
            raise ValueError(f"Office archive contains unsafe member path '{info.filename}'.")
        if norm_name in members:
            raise ValueError(f"Office archive contains duplicate member '{norm_name}'.")

        if info.file_size < 0 or info.compress_size < 0:
            raise ValueError(f"Office archive contains invalid size header for '{norm_name}'.")
        if info.file_size > _MAX_OFFICE_SINGLE_MEMBER_BYTES:
            raise ValueError(
                f"Office archive member '{norm_name}' exceeds single-member limit "
                f"({info.file_size:,} > {_MAX_OFFICE_SINGLE_MEMBER_BYTES:,} bytes)."
            )
        if info.file_size >= _MIN_RATIO_CHECK_BYTES:
            ratio = info.file_size / max(1, info.compress_size)
            if ratio > _MAX_OFFICE_COMPRESSION_RATIO:
                raise ValueError(
                    f"Office archive member '{norm_name}' exceeds compression-ratio limit "
                    f"({ratio:.1f}x > {_MAX_OFFICE_COMPRESSION_RATIO:.0f}x)."
                )

        total_uncompressed += info.file_size
        total_compressed += info.compress_size
        if total_uncompressed > _MAX_OFFICE_TOTAL_UNCOMPRESSED_BYTES:
            raise ValueError(
                f"Office archive exceeds total uncompressed size limit "
                f"({total_uncompressed:,} > {_MAX_OFFICE_TOTAL_UNCOMPRESSED_BYTES:,} bytes)."
            )
        members[norm_name] = info

    if total_uncompressed >= _MIN_RATIO_CHECK_BYTES:
        archive_ratio = total_uncompressed / max(1, total_compressed)
        if archive_ratio > _MAX_OFFICE_COMPRESSION_RATIO:
            raise ValueError(
                f"Office archive exceeds total compression-ratio limit "
                f"({archive_ratio:.1f}x > {_MAX_OFFICE_COMPRESSION_RATIO:.0f}x)."
            )

    return members


# `budget: Dict[str, int]` tracks cumulative actual decompressed bytes across all members read in one archive,
# preventing attackers from defeating header checks via spoofed `ZipInfo.file_size` values.
def _read_zip_member_safe(zf: zipfile.ZipFile, info: zipfile.ZipInfo, budget: Dict[str, int]) -> bytes:
    """Stream-read a validated ZIP member while enforcing actual decompressed byte and ratio caps."""
    chunks: List[bytes] = []
    member_read = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(_ZIP_READ_CHUNK_BYTES)
            if not chunk:
                break
            chunk_len = len(chunk)
            member_read += chunk_len
            budget["total_read"] += chunk_len
            if member_read > _MAX_OFFICE_SINGLE_MEMBER_BYTES:
                raise ValueError(
                    f"Office archive member '{info.filename}' exceeded single-member limit during decompression."
                )
            if budget["total_read"] > _MAX_OFFICE_TOTAL_UNCOMPRESSED_BYTES:
                raise ValueError(
                    "Office archive exceeded total uncompressed size limit during decompression."
                )
            chunks.append(chunk)

    if member_read >= _MIN_RATIO_CHECK_BYTES:
        actual_ratio = member_read / max(1, info.compress_size)
        if actual_ratio > _MAX_OFFICE_COMPRESSION_RATIO:
            raise ValueError(
                f"Office archive member '{info.filename}' exceeded compression-ratio limit during decompression "
                f"({actual_ratio:.1f}x > {_MAX_OFFICE_COMPRESSION_RATIO:.0f}x)."
            )
    return b"".join(chunks)


# `format_code: str` is an Excel custom number format string (e.g. `"mm/dd/yyyy"`, `"$#,##0.00"`).
# -> Optional[str] returns `"date"`, `"datetime"`, `"time"`, or `None` for non-date numeric/text formats.
def _classify_excel_num_fmt(format_code: str) -> Optional[str]:
    """Classify an Excel custom `formatCode` positive section as date, datetime, time, or non-temporal."""
    positive_section = (format_code or "").split(";", 1)[0]
    # Remove quoted literals (`"days"`), escaped chars (`\.`), and bracketed metadata (`[Red]`, `[$-409]`).
    cleaned = re.sub(r'"[^"]*"', "", positive_section)
    cleaned = re.sub(r"\\.", "", cleaned)
    cleaned = re.sub(r"\[[^\]]*\]", "", cleaned).lower()
    if not cleaned:
        return None

    has_date = bool(re.search(r"(?:y|d|m{3,})", cleaned))
    has_time = bool(re.search(r"(?:h|s)", cleaned))
    if has_date and has_time:
        return "datetime"
    if has_date:
        return "date"
    if has_time:
        return "time"
    return None


# `raw_val: str` is the XML `<v>` string; `fmt_kind: str` is `"date"` | `"datetime"` | `"time"`.
# `date1904: bool` switches between Mac 1904 epoch and Windows 1900 epoch (adjusting for Lotus 1-2-3's leap bug).
def _format_excel_serial_date(raw_val: str, fmt_kind: str, date1904: bool) -> str:
    """Convert an Excel numeric date/time serial into ISO-8601 (`YYYY-MM-DD`, `YYYY-MM-DD HH:MM[:SS]`, or `HH:MM[:SS]`)."""
    try:
        serial = float(raw_val)
    except (ValueError, TypeError):
        return raw_val
    if not (0.0 <= serial < 2_958_466.0):
        return raw_val

    int_part = int(serial)
    frac_part = serial - int_part
    total_seconds = round(frac_part * 86_400)
    if total_seconds >= 86_400:
        int_part += 1
        total_seconds = 0

    if fmt_kind == "time" and int_part == 0:
        hh, rem = divmod(total_seconds, 3600)
        mm, ss = divmod(rem, 60)
        return f"{hh:02d}:{mm:02d}:{ss:02d}" if ss else f"{hh:02d}:{mm:02d}"

    if int_part == 0:
        return raw_val
    if date1904:
        base_date = date(1904, 1, 1) + timedelta(days=int_part)
    elif int_part < 60:
        base_date = date(1900, 1, 1) + timedelta(days=int_part - 1)
    elif int_part == 60:
        # Preserve Excel's non-existent 1900-02-29 Lotus 1-2-3 compatibility serial without raising ValueError.
        return raw_val
    else:
        base_date = date(1899, 12, 30) + timedelta(days=int_part)

    date_str = base_date.isoformat()
    if fmt_kind == "datetime" or (fmt_kind == "date" and total_seconds > 0):
        hh, rem = divmod(total_seconds, 3600)
        mm, ss = divmod(rem, 60)
        return f"{date_str} {hh:02d}:{mm:02d}:{ss:02d}" if ss else f"{date_str} {hh:02d}:{mm:02d}"
    return date_str


# Recursively concatenate `<t>` text descendants while skipping phonetic ruby annotations (`<rPh>`).
def _collect_xlsx_text(elem: ET.Element) -> str:
    """Extract concatenated text from an OOXML `<si>` or `<is>` element, ignoring `<rPh>` phonetic runs."""
    parts: List[str] = []
    if elem.tag == f"{_XLSX_MAIN_NS}rPh":
        return ""
    if elem.tag == f"{_XLSX_MAIN_NS}t" and elem.text:
        parts.append(elem.text)
    for child in elem:
        parts.append(_collect_xlsx_text(child))
    return "".join(parts)


# `data: bytes` is raw `.xlsx` ZIP/XML archive content; `filename: str` labels empty/fallback diagnostics.
# -> str returns a sheet-inventory banner plus GFM pipe-delimited tables parsed safely with stdlib ZIP + XML guards.
def extract_xlsx_bytes_to_markdown(data: bytes, filename: str) -> str:
    """Extract sheet inventory and GFM tables (with Excel serial-date formatting) from `.xlsx` bytes."""
    def _col_ref_to_idx(cell_ref: str) -> int:
        # Convert base-26 column letters (e.g. `'AB12'` -> `27`) into a 0-based column index.
        letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
        col_idx = 0
        for ch in letters:
            col_idx = col_idx * 26 + (ord(ch) - ord("A") + 1)
        return max(0, col_idx - 1)

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = _validate_office_zip_archive(zf)
        budget: Dict[str, int] = {"total_read": 0}

        # 1. Parse `xl/styles.xml` so `cell/@s` style indices map to date/datetime/time formats when applicable.
        style_fmt_kinds: List[Optional[str]] = []
        if "xl/styles.xml" in members:
            styles_root = _parse_xml_safe(_read_zip_member_safe(zf, members["xl/styles.xml"], budget))
            custom_fmts: Dict[int, str] = {}
            for nf in styles_root.findall(f".//{_XLSX_MAIN_NS}numFmts/{_XLSX_MAIN_NS}numFmt"):
                raw_id = nf.attrib.get("numFmtId", "")
                if raw_id.isdigit():
                    custom_fmts[int(raw_id)] = nf.attrib.get("formatCode", "")
            for xf in styles_root.findall(f".//{_XLSX_MAIN_NS}cellXfs/{_XLSX_MAIN_NS}xf"):
                raw_id = xf.attrib.get("numFmtId", "")
                fmt_kind: Optional[str] = None
                if raw_id.isdigit():
                    fid = int(raw_id)
                    if fid in _EXCEL_DATETIME_NUM_FMT_IDS:
                        fmt_kind = "datetime"
                    elif fid in _EXCEL_DATE_NUM_FMT_IDS:
                        fmt_kind = "date"
                    elif fid in _EXCEL_TIME_NUM_FMT_IDS:
                        fmt_kind = "time"
                    elif fid in custom_fmts:
                        fmt_kind = _classify_excel_num_fmt(custom_fmts[fid])
                style_fmt_kinds.append(fmt_kind)

        # 2. Load shared string table (`xl/sharedStrings.xml`) referenced by `t="s"` cells.
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in members:
            ss_root = _parse_xml_safe(_read_zip_member_safe(zf, members["xl/sharedStrings.xml"], budget))
            for si in ss_root.findall(f"{_XLSX_MAIN_NS}si"):
                shared_strings.append(_collect_xlsx_text(si))

        # 3. Resolve ordered `(sheet_name, member_path)` pairs and epoch (`date1904`) from `workbook.xml` + `.rels`.
        rels_map: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in members:
            rels_root = _parse_xml_safe(_read_zip_member_safe(zf, members["xl/_rels/workbook.xml.rels"], budget))
            for rel in rels_root:
                rid = rel.attrib.get("Id", "")
                raw_target = rel.attrib.get("Target", "").replace("\\", "/")
                if not raw_target:
                    continue
                if raw_target.startswith("/"):
                    norm_target = posixpath.normpath(raw_target.lstrip("/"))
                else:
                    norm_target = posixpath.normpath(posixpath.join("xl", raw_target))
                if rid and not norm_target.startswith("..") and norm_target in members:
                    rels_map[rid] = norm_target

        date1904 = False
        sheet_targets: List[Tuple[str, str]] = []
        if "xl/workbook.xml" in members:
            wb_root = _parse_xml_safe(_read_zip_member_safe(zf, members["xl/workbook.xml"], budget))
            wb_pr = wb_root.find(f"{_XLSX_MAIN_NS}workbookPr")
            if wb_pr is not None:
                date1904 = wb_pr.attrib.get("date1904", "").strip().lower() in ("1", "true")
            for idx, sheet_el in enumerate(wb_root.findall(f".//{_XLSX_MAIN_NS}sheet"), start=1):
                s_name = sheet_el.attrib.get("name") or f"Sheet{idx}"
                rid = sheet_el.attrib.get(f"{_XLSX_REL_NS}id", "")
                target = rels_map.get(rid) or f"xl/worksheets/sheet{idx}.xml"
                if target in members:
                    sheet_targets.append((s_name, target))

        if not sheet_targets:
            ws_paths = sorted(n for n in members if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            sheet_targets = [(posixpath.basename(p), p) for p in ws_paths]

        # 4. Parse each worksheet and track compact inventory stats for line-1 orientation.
        inventory_parts: List[str] = []
        rendered_sheets: List[str] = []
        for s_name, ws_path in sheet_targets:
            ws_root = _parse_xml_safe(_read_zip_member_safe(zf, members[ws_path], budget))
            parsed_rows: List[List[str]] = []
            max_cols = 0

            for row_el in ws_root.findall(f".//{_XLSX_MAIN_NS}row"):
                row_cells: Dict[int, str] = {}
                for cell_el in row_el.findall(f"{_XLSX_MAIN_NS}c"):
                    ref = cell_el.attrib.get("r", "")
                    col_idx = _col_ref_to_idx(ref) if ref else (max(row_cells.keys(), default=-1) + 1)
                    cell_type = cell_el.attrib.get("t", "")
                    val_str = ""

                    if cell_type == "inlineStr":
                        is_el = cell_el.find(f"{_XLSX_MAIN_NS}is")
                        val_str = _collect_xlsx_text(is_el if is_el is not None else cell_el)
                    else:
                        v_el = cell_el.find(f"{_XLSX_MAIN_NS}v")
                        raw_val = (v_el.text or "") if v_el is not None else ""
                        if cell_type == "s" and raw_val.isdigit():
                            s_idx = int(raw_val)
                            val_str = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else raw_val
                        elif cell_type == "b":
                            val_str = "TRUE" if raw_val == "1" else "FALSE"
                        elif cell_type in ("str", "e"):
                            val_str = raw_val
                        elif raw_val:
                            # Apply Excel serial-date conversion only when the cell's style `xf` is temporal.
                            style_attr = cell_el.attrib.get("s", "")
                            fmt_kind = (
                                style_fmt_kinds[int(style_attr)]
                                if style_attr.isdigit() and 0 <= int(style_attr) < len(style_fmt_kinds)
                                else None
                            )
                            val_str = (
                                _format_excel_serial_date(raw_val, fmt_kind, date1904)
                                if fmt_kind is not None
                                else raw_val
                            )
                        else:
                            # Surface uncached formulas rather than silently dropping cells written without recalc.
                            f_el = cell_el.find(f"{_XLSX_MAIN_NS}f")
                            if f_el is not None and f_el.text:
                                val_str = f"={f_el.text.strip()}"

                    cleaned_val = re.sub(r"\s+", " ", val_str).strip().replace("|", "\\|")
                    if cleaned_val:
                        row_cells[col_idx] = cleaned_val

                if row_cells:
                    row_width = max(row_cells.keys()) + 1
                    max_cols = max(max_cols, row_width)
                    parsed_rows.append([row_cells.get(c, "") for c in range(row_width)])

            if not parsed_rows:
                inventory_parts.append(f"`{s_name}` (empty)")
                continue

            inventory_parts.append(f"`{s_name}` ({len(parsed_rows)} rows × {max_cols} cols)")
            md_lines: List[str] = [f"#### Sheet: {s_name}"]
            for r_i, r_vals in enumerate(parsed_rows):
                # Pad ragged trailing cells so every GFM table row has identical column count.
                padded = r_vals + [""] * (max_cols - len(r_vals))
                md_lines.append("| " + " | ".join(padded) + " |")
                if r_i == 0:
                    md_lines.append("| " + " | ".join(["---"] * max_cols) + " |")
            rendered_sheets.append("\n".join(md_lines))

        if not sheet_targets:
            return f"[Empty XLSX attachment: {filename}]"
        inv_banner = f"**Sheets ({len(sheet_targets)}):** " + ", ".join(inventory_parts)
        if not rendered_sheets:
            return f"{inv_banner}\n\n[No non-empty cells in workbook: {filename}]"
        return inv_banner + "\n\n" + "\n\n".join(rendered_sheets)


# Recursively extract inline WordprocessingML text runs while skipping deleted tracked changes (`w:del`).
def _extract_docx_inline_text(elem: ET.Element) -> str:
    """Collect visible text from a Word `<w:p>` element (preserving tabs/breaks, skipping `<w:del>` / `<w:instrText>`)."""
    tag = elem.tag
    if tag in (f"{_DOCX_MAIN_NS}del", f"{_DOCX_MAIN_NS}instrText", f"{_DOCX_MAIN_NS}pPr"):
        return ""
    if tag == f"{_DOCX_MAIN_NS}t":
        return elem.text or ""
    if tag == f"{_DOCX_MAIN_NS}tab":
        return "\t"
    if tag in (f"{_DOCX_MAIN_NS}br", f"{_DOCX_MAIN_NS}cr"):
        return "\n"
    return "".join(_extract_docx_inline_text(child) for child in elem)


def _format_docx_paragraph(p_el: ET.Element) -> str:
    """Render one Word `<w:p>` paragraph as plain text, Markdown heading (`#`..`######`), or `- ` list item."""
    text = _extract_docx_inline_text(p_el).strip()
    if not text:
        return ""
    p_pr = p_el.find(f"{_DOCX_MAIN_NS}pPr")
    if p_pr is not None:
        p_style = p_pr.find(f"{_DOCX_MAIN_NS}pStyle")
        style_val = (p_style.attrib.get(f"{_DOCX_MAIN_NS}val", "") if p_style is not None else "").strip().lower()
        heading_match = re.fullmatch(r"heading\s*([1-6])", style_val)
        if heading_match:
            return f"{'#' * int(heading_match.group(1))} {text}"
        if style_val == "title":
            return f"# {text}"
        if p_pr.find(f"{_DOCX_MAIN_NS}numPr") is not None:
            return f"- {text}"
    return text


def _format_docx_table(tbl_el: ET.Element) -> str:
    """Render a Word `<w:tbl>` element as a GFM pipe-delimited table honoring `w:gridSpan` column widths."""
    parsed_rows: List[List[str]] = []
    max_cols = 0
    for tr_el in tbl_el.findall(f"{_DOCX_MAIN_NS}tr"):
        row_cells: List[str] = []
        for tc_el in tr_el.findall(f"{_DOCX_MAIN_NS}tc"):
            # Flatten nested paragraphs/tables inside a cell so pipe-delimited GFM rows never split mid-cell.
            cell_parts: List[str] = []
            for child in tc_el:
                if child.tag == f"{_DOCX_MAIN_NS}p":
                    pt = _extract_docx_inline_text(child).strip()
                    if pt:
                        cell_parts.append(pt)
                elif child.tag == f"{_DOCX_MAIN_NS}tbl":
                    nested = _format_docx_table(child)
                    if nested:
                        cell_parts.append(nested)
            cell_text = re.sub(r"\s+", " ", " ".join(cell_parts)).strip().replace("|", "\\|")
            row_cells.append(cell_text)

            # Respect merged horizontal spans (`<w:gridSpan w:val="N"/>`) so subsequent cells stay aligned.
            tc_pr = tc_el.find(f"{_DOCX_MAIN_NS}tcPr")
            grid_span_el = tc_pr.find(f"{_DOCX_MAIN_NS}gridSpan") if tc_pr is not None else None
            if grid_span_el is not None:
                raw_span = grid_span_el.attrib.get(f"{_DOCX_MAIN_NS}val", "")
                if raw_span.isdigit() and int(raw_span) > 1:
                    row_cells.extend([""] * (int(raw_span) - 1))

        if any(row_cells):
            max_cols = max(max_cols, len(row_cells))
            parsed_rows.append(row_cells)

    if not parsed_rows or max_cols == 0:
        return ""
    md_lines: List[str] = []
    for r_i, r_vals in enumerate(parsed_rows):
        padded = r_vals + [""] * (max_cols - len(r_vals))
        md_lines.append("| " + " | ".join(padded) + " |")
        if r_i == 0:
            md_lines.append("| " + " | ".join(["---"] * max_cols) + " |")
    return "\n".join(md_lines)


def _walk_docx_blocks(container: ET.Element, out_parts: List[str]) -> None:
    """Walk Word `<w:body>` (and `<w:sdtContent>` wrappers) emitting paragraphs and tables in reading order."""
    for child in container:
        if child.tag == f"{_DOCX_MAIN_NS}p":
            para = _format_docx_paragraph(child)
            if para:
                out_parts.append(para)
        elif child.tag == f"{_DOCX_MAIN_NS}tbl":
            table_md = _format_docx_table(child)
            if table_md:
                out_parts.append(table_md)
        elif child.tag == f"{_DOCX_MAIN_NS}sdt":
            sdt_content = child.find(f"{_DOCX_MAIN_NS}sdtContent")
            if sdt_content is not None:
                _walk_docx_blocks(sdt_content, out_parts)


# `data: bytes` is raw `.docx` ZIP/XML payload; `filename: str` labels empty-document diagnostics.
# -> str returns Markdown paragraphs and `w:tbl` tables in exact reading order using stdlib ZIP + safe XML parsing.
def extract_docx_bytes_to_markdown(data: bytes, filename: str) -> str:
    """Extract paragraphs and GFM tables in reading order from `.docx` bytes with zip-bomb and XXE guards."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = _validate_office_zip_archive(zf)
        if "word/document.xml" not in members:
            raise ValueError(f"DOCX archive '{filename}' is missing 'word/document.xml'.")
        budget: Dict[str, int] = {"total_read": 0}
        doc_root = _parse_xml_safe(_read_zip_member_safe(zf, members["word/document.xml"], budget))

    body = doc_root.find(f"{_DOCX_MAIN_NS}body")
    if body is None:
        return f"[Empty DOCX attachment: {filename}]"

    parts: List[str] = []
    _walk_docx_blocks(body, parts)
    return "\n\n".join(parts) if parts else f"[Empty DOCX attachment: {filename}]"


# Format extracted binary-document Markdown (`.xlsx`/`.docx`) with `start_line`/`end_line` slicing and default caps.
def _format_extracted_document_output(
    rel_path: Path,
    extracted_text: str,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    apply_default_cap: bool = True,
    header_prefix: str = "File",
) -> str:
    """Apply line slicing and `EngineSettings` unbounded truncation banners to extracted Office Markdown."""
    all_lines = extracted_text.splitlines()
    total_lines = len(all_lines)
    s_idx = max(0, (start_line - 1) if start_line and start_line > 0 else 0)
    was_truncated = False

    selected_override: Optional[List[str]] = None
    if end_line is not None and apply_default_cap and total_lines > 0:
        from nexus.core.config import EngineSettings

        cfg = EngineSettings()
        selected_override, e_idx, was_truncated = compute_explicit_read_slice(
            all_lines,
            s_idx,
            end_line,
            max_chars=max(500, int(cfg.nexus_read_file_explicit_max_chars or 24_000)),
        )
    elif end_line is not None:
        e_idx = min(total_lines, end_line)
    elif apply_default_cap and total_lines > 0:
        from nexus.core.config import EngineSettings

        cfg = EngineSettings()
        e_idx, was_truncated = compute_unbounded_read_end_idx(
            all_lines,
            s_idx,
            max_lines=max(1, int(cfg.nexus_read_file_default_max_lines or 250)),
            max_chars=max(500, int(cfg.nexus_read_file_default_max_chars or 14_000)),
        )
    else:
        e_idx = total_lines

    rel_norm = str(rel_path).replace("\\", "/")
    if start_line is not None or end_line is not None or was_truncated:
        selected = "\n".join(selected_override if selected_override is not None else all_lines[s_idx:e_idx])
        header = f"--- {header_prefix}: {rel_path} (lines {s_idx + 1}-{e_idx} of {total_lines}) ---"
        if was_truncated:
            outline = format_heading_outline(extracted_text)
            outline_block = f"\n{outline}" if outline else ""
            footer = (
                f"\n\n[Truncated: showing lines {s_idx + 1}–{e_idx} of {total_lines} "
                f"({len(selected):,} of {len(extracted_text):,} chars). "
                f"Use `read_file(\"{rel_norm}\", start_line={e_idx + 1}, end_line=...)` to inspect remaining sections.]"
                f"{outline_block}"
            )
            return f"{header}\n\n{selected}{footer}"
        return f"{header}\n\n{selected}"

    return f"--- {header_prefix}: {rel_path} ---\n\n{extracted_text}"


def _read_office_content(
    office_path: Path,
    rel_path: Path,
    kind: str,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    apply_default_cap: bool = True,
    header_prefix: str = "File",
) -> str:
    """Safely read an `.xlsx` or `.docx` file from disk and render it as line-sliceable Markdown."""
    kind_upper = kind.upper()
    try:
        file_size = office_path.stat().st_size
        if file_size > _MAX_OFFICE_FILE_BYTES:
            return (
                f"Error reading {kind_upper} file {rel_path}: "
                f"file size ({file_size:,} bytes) exceeds {_MAX_OFFICE_FILE_BYTES:,}-byte cap."
            )
        raw_bytes = office_path.read_bytes()
        if kind == "xlsx":
            extracted = extract_xlsx_bytes_to_markdown(raw_bytes, office_path.name)
        elif kind == "docx":
            extracted = extract_docx_bytes_to_markdown(raw_bytes, office_path.name)
        else:
            return f"Error reading {kind_upper} file {rel_path}: unsupported Office format '{kind}'."
        return _format_extracted_document_output(
            rel_path=rel_path,
            extracted_text=extracted,
            start_line=start_line,
            end_line=end_line,
            apply_default_cap=apply_default_cap,
            header_prefix=header_prefix,
        )
    except Exception as exc:
        return f"Error reading {kind_upper} file {rel_path}: {str(exc)}"


def read_note_content(
    note_path: str,
    domain_path: Optional[str] = None,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    start_page: Optional[int] = None,
    end_page: Optional[int] = None,
    apply_default_cap: bool = True,
) -> str:
    """Reads the contents of a specific note or file in the Vault (supports Markdown, text, PDF, XLSX, and DOCX documents).

    When `end_line` is omitted (an unbounded read) and `apply_default_cap=True`, enforces `EngineSettings`
    line/character ceilings (`nexus_read_file_default_max_lines`, `nexus_read_file_default_max_chars`),
    surfaces any YAML frontmatter `description:` banner, and appends a line-numbered `[Section Outline]`
    whenever the note is truncated.

    Args:
        note_path: The file name or relative path.
        domain_path: Optional path relative to Vault to restrict search and resolution.
        start_line: Optional 1-indexed starting line number (inclusive).
        end_line: Optional 1-indexed ending line number (inclusive).
        start_page: Optional 1-indexed starting page for PDF documents (inclusive).
        end_page: Optional 1-indexed ending page for PDF documents (inclusive).
        apply_default_cap: If True (default), cap unbounded reads (`end_line is None`) and surface frontmatter `description:`.
    """
    resolved_path, err = resolve_vault_note_path(note_path, domain_path=domain_path)
    if err:
        return err

    try:
        try:
            rel_path = resolved_path.relative_to(VAULT_PATH.resolve())
        except ValueError:
            rel_path = resolved_path

        # Dispatch binary document formats to safe specialized extractors before UTF-8 `.read_text()`.
        suffix_low = resolved_path.suffix.lower()
        if suffix_low == ".pdf":
            return _read_pdf_content(
                resolved_path,
                rel_path=rel_path,
                start_page=start_page,
                end_page=end_page,
                start_line=start_line,
                end_line=end_line,
            )
        if suffix_low in (".xlsx", ".docx"):
            return _read_office_content(
                resolved_path,
                rel_path=rel_path,
                kind=suffix_low[1:],
                start_line=start_line,
                end_line=end_line,
                apply_default_cap=apply_default_cap,
            )

        content = resolved_path.read_text(encoding="utf-8")
        is_unbounded = end_line is None
        desc_text = extract_frontmatter_description(content) if is_unbounded else None
        desc_banner = f"[Description: {desc_text}]\n" if desc_text else ""

        # Compute effective line window: explicit slice OR default-capped unbounded read
        all_lines = content.splitlines()
        total_lines = len(all_lines)
        s_idx = max(0, (start_line - 1) if start_line and start_line > 0 else 0)

        if start_line is not None or end_line is not None:
            was_truncated = False
            selected_override: Optional[List[str]] = None
            if end_line is not None and apply_default_cap and total_lines > 0:
                from nexus.core.config import EngineSettings
                cfg = EngineSettings()
                selected_override, e_idx, was_truncated = compute_explicit_read_slice(
                    all_lines,
                    s_idx,
                    end_line,
                    max_chars=max(500, int(cfg.nexus_read_file_explicit_max_chars or 24_000)),
                )
            elif end_line is not None:
                e_idx = min(total_lines, end_line)
            elif apply_default_cap and total_lines > 0:
                from nexus.core.config import EngineSettings
                cfg = EngineSettings()
                e_idx, was_truncated = compute_unbounded_read_end_idx(
                    all_lines,
                    s_idx,
                    max_lines=max(1, int(cfg.nexus_read_file_default_max_lines or 250)),
                    max_chars=max(500, int(cfg.nexus_read_file_default_max_chars or 14_000)),
                )
            else:
                e_idx = total_lines

            selected = "\n".join(selected_override if selected_override is not None else all_lines[s_idx:e_idx])
            ctx_banner = format_partial_read_context(content, s_idx + 1, e_idx)
            header = f"--- File: {rel_path} (lines {s_idx + 1}-{e_idx} of {total_lines}) ---"
            prefix = f"{header}\n{desc_banner}{ctx_banner}\n\n" if ctx_banner else f"{header}\n{desc_banner}\n"
            if was_truncated:
                outline = format_heading_outline(content)
                outline_block = f"\n{outline}" if outline else ""
                rel_norm = str(rel_path).replace("\\", "/")
                footer = (
                    f"\n\n[Truncated: showing lines {s_idx + 1}–{e_idx} of {total_lines} "
                    f"({len(selected):,} of {len(content):,} chars). "
                    f"Use `read_file(\"{rel_norm}\", start_line={e_idx + 1}, end_line=...)` or "
                    f"`search_vault(keyword=..., path=\"{rel_norm}\")` to inspect specific sections.]"
                    f"{outline_block}"
                )
                return f"{prefix}{selected}{footer}"
            return f"{prefix}{selected}"

        # Unbounded full read (`start_line is None and end_line is None`)
        if apply_default_cap and total_lines > 0:
            from nexus.core.config import EngineSettings
            cfg = EngineSettings()
            e_idx, was_truncated = compute_unbounded_read_end_idx(
                all_lines,
                0,
                max_lines=max(1, int(cfg.nexus_read_file_default_max_lines or 250)),
                max_chars=max(500, int(cfg.nexus_read_file_default_max_chars or 14_000)),
            )
            if was_truncated:
                selected = "\n".join(all_lines[0:e_idx])
                ctx_banner = format_partial_read_context(content, 1, e_idx)
                header = f"--- File: {rel_path} (lines 1-{e_idx} of {total_lines}) ---"
                prefix = f"{header}\n{desc_banner}{ctx_banner}\n\n" if ctx_banner else f"{header}\n{desc_banner}\n"
                outline = format_heading_outline(content)
                outline_block = f"\n{outline}" if outline else ""
                rel_norm = str(rel_path).replace("\\", "/")
                footer = (
                    f"\n\n[Truncated: showing lines 1–{e_idx} of {total_lines} "
                    f"({len(selected):,} of {len(content):,} chars). "
                    f"Use `read_file(\"{rel_norm}\", start_line={e_idx + 1}, end_line=...)` or "
                    f"`search_vault(keyword=..., path=\"{rel_norm}\")` to inspect specific sections.]"
                    f"{outline_block}"
                )
                return f"{prefix}{selected}{footer}"

        return f"--- File: {rel_path} ---\n{desc_banner}\n" + content
    except Exception as e:
        return f"Error reading file {note_path}: {str(e)}"


# Tuple[Optional[Path], Optional[str]] returns (resolved_path, None) on success or (None, error_message) on failure.
def resolve_vault_note_path(note_path: str, domain_path: Optional[str] = None) -> Tuple[Optional[Path], Optional[str]]:
    """Deterministically resolves a note path or filename to an exact Path inside VAULT_PATH.

    Supports exact relative paths (e.g. '3. Operations/3.1. Career Strategy & Revenue/Job Hunt War Room.md'),
    paths omitting '.md', or unique base filenames (e.g. 'Job Hunt War Room').
    Enforces strict containment within VAULT_PATH (or the domain directory if domain_path is provided).
    """
    if not note_path or not note_path.strip():
        return None, "Error: Path cannot be empty."

    clean_input = note_path.strip()
    # Reject absolute and Windows drive-letter paths upfront (e.g., 'C:\\Windows\\win.ini', '/etc/passwd', '\\boot.ini')
    if (
        clean_input.startswith(("/", "\\"))
        or os.path.isabs(clean_input)
        or bool(re.match(r"^[a-zA-Z]:", clean_input))
        or Path(clean_input).is_absolute()
        or bool(Path(clean_input).drive)
    ):
        return None, f"Error: Refusing to access path outside the Vault: '{note_path}'"

    # If clean_input begins with 'Vault/' or 'Vault\\', strip the redundant prefix for resolution
    norm_input = clean_input
    if norm_input.replace("\\", "/").startswith("Vault/"):
        norm_input = norm_input[6:]

    resolved_vault = VAULT_PATH.resolve()

    if domain_path:
        clean_domain = domain_path.strip()
        if (
            clean_domain.startswith(("/", "\\"))
            or os.path.isabs(clean_domain)
            or bool(re.match(r"^[a-zA-Z]:", clean_domain))
            or Path(clean_domain).is_absolute()
            or bool(Path(clean_domain).drive)
        ):
            return None, f"Error: Refusing to access path outside the Vault: '{domain_path}'"
        resolved_domain = (resolved_vault / clean_domain.lstrip("/\\")).resolve()
        if not resolved_domain.is_relative_to(resolved_vault):
            return None, f"Error: Refusing to access path outside the Vault: '{domain_path}'"
        search_root = resolved_domain
        resolved_root = resolved_domain
    else:
        search_root = resolved_vault
        resolved_root = resolved_vault

    # Candidate 1: Direct path relative to search_root
    target_path = search_root / norm_input
    # .resolve() collapses '..' segments and follows symlinks to their canonical target on disk
    resolved_target = target_path.resolve()
    # Path.is_relative_to (Python 3.9+): True only if resolved_target is within resolved_root
    if not resolved_target.is_relative_to(resolved_root):
        err_msg = (
            f"Error: Cannot read {note_path}. Restricted to the {domain_path} domain."
            if domain_path
            else f"Error: Refusing to access path outside the Vault: '{note_path}'"
        )
        return None, err_msg

    if resolved_target.exists() and resolved_target.is_file():
        return resolved_target, None

    # Candidate 2: Try appending '.md' if not already present
    if not norm_input.endswith(".md"):
        target_md = search_root / f"{norm_input}.md"
        resolved_md = target_md.resolve()
        if not resolved_md.is_relative_to(resolved_root):
            err_msg = (
                f"Error: Cannot read {note_path}. Restricted to the {domain_path} domain."
                if domain_path
                else f"Error: Refusing to access path outside the Vault: '{note_path}'"
            )
            return None, err_msg
        if resolved_md.exists() and resolved_md.is_file():
            return resolved_md, None

    # Candidate 3: If domain_path is set, caller might have passed a full vault-relative path
    if domain_path:
        vault_target = (resolved_vault / norm_input).resolve()
        if vault_target.is_relative_to(resolved_root) and vault_target.exists() and vault_target.is_file():
            return vault_target, None
        if not norm_input.endswith(".md"):
            vault_target_md = (resolved_vault / f"{norm_input}.md").resolve()
            if vault_target_md.is_relative_to(resolved_root) and vault_target_md.exists() and vault_target_md.is_file():
                return vault_target_md, None

    # Fallback: search by base filename across search_root
    base_name = os.path.basename(norm_input)
    if not base_name.endswith(".md"):
        base_name += ".md"

    found_paths: List[Path] = []
    for root, dirs, files in os.walk(search_root):
        dirs[:] = [
            d for d in dirs
            if d not in IGNORE_DIRS
            and (Path(root) / d).resolve().is_relative_to(resolved_root)
        ]
        for file in files:
            if file == base_name or file == os.path.basename(norm_input):
                candidate_file = (Path(root) / file).resolve()
                if candidate_file.is_relative_to(resolved_root) and candidate_file.is_file():
                    found_paths.append(candidate_file)

    if not found_paths:
        scope = f" in {domain_path}" if domain_path else ""
        return None, f"File not found{scope}: {note_path}. Try using search to find the correct path."
    elif len(found_paths) == 1:
        resolved_match = found_paths[0].resolve()
        if not resolved_match.is_relative_to(resolved_root):
            return None, f"Error: Refusing to access path outside the Vault: '{note_path}'"
        return resolved_match, None
    else:
        rel_paths = [str(p.relative_to(resolved_vault)).replace("\\", "/") for p in found_paths]
        scope = f" in {domain_path}" if domain_path else ""
        return None, f"Multiple files found for {note_path}{scope}. Please be more specific. Matches:\n" + "\n".join(rel_paths)


def _parse_frontmatter_aliases(content: str) -> List[str]:
    """Extract note aliases from YAML frontmatter (`aliases: [A, B]` or `aliases:\\n  - A`) for wiki-link resolution."""
    fm_match = re.match(r'^---\s*\r?\n(.*?)\r?\n---', content, re.DOTALL)
    if not fm_match:
        return []

    frontmatter = fm_match.group(1)
    # Inline YAML array syntax: aliases: [Alias One, Alias Two]
    inline_match = re.search(r'^aliases:\s*\[([^\]]*)\]', frontmatter, re.MULTILINE)
    if inline_match:
        return [a.strip().strip('"').strip("'") for a in inline_match.group(1).split(',') if a.strip()]

    # Multi-line YAML bullet list syntax: aliases:\n  - Alias One
    list_match = re.search(r'^aliases:\s*\r?\n((?:\s+-\s+.*\r?\n?)+)', frontmatter, re.MULTILINE)
    if list_match:
        aliases: List[str] = []
        for line in list_match.group(1).strip().splitlines():
            stripped = line.strip()
            if stripped.startswith('- '):
                val = stripped[2:].strip().strip('"').strip("'")
                if val:
                    aliases.append(val)
        return aliases
    return []


# -> Dict[str, Any] returns normalized lookup sets/lists built from a single Vault walk for fast path/wiki-link verification.
def _build_vault_file_index() -> Dict[str, Any]:
    """Builds an in-memory index of all Vault relative paths, basenames, stems, and YAML frontmatter aliases."""
    resolved_vault = VAULT_PATH.resolve()
    rel_paths: List[str] = []
    rel_paths_lower: Set[str] = set()
    rel_stems_lower: Set[str] = set()
    basenames: List[str] = []
    basenames_lower: Set[str] = set()
    stems_lower: Set[str] = set()
    aliases_lower: Set[str] = set()

    if not resolved_vault.exists():
        return {
            "rel_paths": rel_paths,
            "rel_paths_lower": rel_paths_lower,
            "rel_stems_lower": rel_stems_lower,
            "basenames": basenames,
            "basenames_lower": basenames_lower,
            "stems_lower": stems_lower,
            "aliases_lower": aliases_lower,
        }

    for root, dirs, files in os.walk(resolved_vault):
        # Prune ignored/non-Vault directories in-place so os.walk skips .git, .obsidian, etc.
        dirs[:] = [
            d for d in dirs
            if d not in IGNORE_DIRS
            and (Path(root) / d).resolve().is_relative_to(resolved_vault)
        ]
        for file in files:
            if file.startswith("."):
                continue
            filepath = (Path(root) / file).resolve()
            if not filepath.is_relative_to(resolved_vault):
                continue

            rel_str = str(filepath.relative_to(resolved_vault)).replace("\\", "/")
            rel_low = rel_str.lower()
            base_low = file.lower()
            rel_paths.append(rel_str)
            rel_paths_lower.add(rel_low)
            basenames.append(file)
            basenames_lower.add(base_low)

            if base_low.endswith(".md"):
                stems_lower.add(base_low[:-3])
                rel_stems_lower.add(rel_low[:-3])
                # Read only the leading 4 KB head to extract YAML frontmatter aliases without loading large note bodies.
                try:
                    with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                        head = f.read(4096)
                    for alias in _parse_frontmatter_aliases(head):
                        aliases_lower.add(alias.lower())
                except OSError:
                    pass

    return {
        "rel_paths": sorted(rel_paths),
        "rel_paths_lower": rel_paths_lower,
        "rel_stems_lower": rel_stems_lower,
        "basenames": sorted(set(basenames)),
        "basenames_lower": basenames_lower,
        "stems_lower": stems_lower,
        "aliases_lower": aliases_lower,
    }


# `note_path: str` is an unresolved Vault path or filename; `max_matches: int` caps fuzzy fallback suggestions.
# -> Dict[str, Any] returns nearest existing parent directory listing + closest matching filenames on disk.
def find_nearest_directory_and_matches(note_path: str, max_matches: int = 8) -> Dict[str, Any]:
    """Finds the nearest existing Vault parent directory listing and similar filenames for a missing path."""
    if not note_path or not note_path.strip():
        return {"nearest_dir": None, "directory_listing": None, "similar_files": []}

    clean = note_path.strip().replace("\\", "/")
    if (
        clean.startswith("/")
        or os.path.isabs(clean)
        or bool(re.match(r"^[a-zA-Z]:", clean))
        or Path(clean).is_absolute()
        or bool(Path(clean).drive)
    ):
        return {"nearest_dir": None, "directory_listing": None, "similar_files": []}

    if clean.startswith("Vault/"):
        clean = clean[6:]
    clean = clean.lstrip("/")

    resolved_vault = VAULT_PATH.resolve()
    candidate = (resolved_vault / clean).resolve()
    if not candidate.is_relative_to(resolved_vault):
        return {"nearest_dir": None, "directory_listing": None, "similar_files": []}

    # Walk upward from the target's parent until we hit an existing directory inside the Vault.
    nearest_dir: Optional[Path] = None
    probe = candidate.parent
    while probe != resolved_vault and probe.is_relative_to(resolved_vault):
        if probe.exists() and probe.is_dir():
            nearest_dir = probe
            break
        probe = probe.parent

    nearest_rel: Optional[str] = None
    directory_listing: Optional[str] = None
    if nearest_dir is not None and nearest_dir != resolved_vault:
        nearest_rel = str(nearest_dir.relative_to(resolved_vault)).replace("\\", "/")
        raw_tree = get_directory_tree(path=nearest_rel, show_files=True, max_depth=2)
        tree_lines = raw_tree.splitlines()
        if len(tree_lines) > 40:
            directory_listing = "\n".join(tree_lines[:40]) + f"\n... ({len(tree_lines) - 40} more entries omitted)"
        else:
            directory_listing = raw_tree

    # Rank Vault files by token overlap + difflib similarity against the requested filename stem.
    index = _build_vault_file_index()
    req_base = os.path.basename(clean)
    req_stem = req_base[:-3] if req_base.lower().endswith(".md") else os.path.splitext(req_base)[0]
    req_tokens = {t for t in re.split(r"[^a-z0-9]+", req_stem.lower()) if len(t) >= 2}

    scored: List[Tuple[float, str]] = []
    for rel_p in index["rel_paths"]:
        cand_base = os.path.basename(rel_p)
        cand_stem = cand_base[:-3] if cand_base.lower().endswith(".md") else os.path.splitext(cand_base)[0]
        cand_tokens = {t for t in re.split(r"[^a-z0-9]+", cand_stem.lower()) if len(t) >= 2}
        overlap = len(req_tokens & cand_tokens)
        seq_ratio = difflib.SequenceMatcher(None, req_stem.lower(), cand_stem.lower()).ratio()
        if overlap > 0 or seq_ratio >= 0.45:
            # Weight token overlap strongly so shared domain words (e.g. "Resume") surface canonical notes first.
            scored.append((overlap * 2.0 + seq_ratio, rel_p))

    scored.sort(key=lambda item: (-item[0], item[1]))
    similar_files = [item[1] for item in scored[:max_matches]]

    return {
        "nearest_dir": nearest_rel,
        "directory_listing": directory_listing,
        "similar_files": similar_files,
    }


_TEMPLATE_HINT_CHARS = set("*?<>{}")
_PROSE_LEAD_WORDS_RE = re.compile(
    r"^(?:use|read|see|check|open|edit|update|create|write|inspect|review|hydrate|"
    r"compare|using|via|from|with|and|or|to|in|for|on|at|into|against|including|"
    r"between|both|plus|then)\s+",
    re.IGNORECASE,
)


# `context_brief: str` is the Markdown handoff text passed to `spawn_conversation`.
# -> List[str] returns deduplicated broken `[[Wiki-Links]]` or `.md`/`.pdf`/`.docx` references not found on disk.
def verify_context_brief_paths(context_brief: str) -> List[str]:
    """Scans a conversation context brief for `[[Wiki-Links]]` and `.md`/`.pdf`/`.docx` paths absent from the Vault."""
    if not context_brief or not context_brief.strip():
        return []

    index = _build_vault_file_index()
    # Include explicit "Vault/<rel_path>" forms alongside "<rel_path>" and basenames, longest-first,
    # so wrong-folder paths like "2. Health/Resume - Master.md" never falsely match bare basenames after '/'.
    known_variants = (
        set(index["rel_paths"])
        | {f"Vault/{p}" for p in index["rel_paths"]}
        | set(index["basenames"])
    )
    known_suffixes = sorted(known_variants, key=len, reverse=True)
    known_suffixes_lower = [s.lower() for s in known_suffixes]

    def _should_ignore(raw: str) -> bool:
        val = raw.strip()
        if not val or val.lower().startswith(("#", "http://", "https://", "mailto:", "file://", "cache://")):
            return True
        if any(ch in _TEMPLATE_HINT_CHARS for ch in val):
            return True
        if "YYYY-MM-DD" in val or val.lower() in (".md", ".pdf", ".docx"):
            return True
        return False

    def _is_valid_ref(raw: str, allow_stem_or_alias: bool) -> bool:
        norm = raw.strip().strip("`\"'").replace("\\", "/").lstrip("./")
        if norm.startswith("Vault/"):
            norm = norm[6:]
        low = norm.lower()
        if "/" in low:
            if low in index["rel_paths_lower"]:
                return True
            return allow_stem_or_alias and (low in index["rel_stems_lower"])
        if low in index["basenames_lower"]:
            return True
        return allow_stem_or_alias and (low in index["stems_lower"] or low in index["aliases_lower"])

    missing: List[str] = []
    seen_missing_lower: Set[str] = set()

    def _record_missing(candidate: str) -> None:
        cleaned = candidate.strip().strip("`\"'")
        key = cleaned.lower()
        if cleaned and key not in seen_missing_lower:
            seen_missing_lower.add(key)
            missing.append(cleaned)

    # Mask URLs, `cache://...` handles, and `{{cache:...}}` placeholders upfront so external/cache refs
    # ending in `.md`/`.pdf`/`.docx` are never flagged as phantom Vault filenames.
    scan_text = re.sub(
        r"(?:https?|cache)://[^\s)\]>\"'`]+|\{\{\s*cache\s*:[^{}\r\n]+\}\}",
        lambda m: " " * len(m.group(0)),
        context_brief,
        flags=re.IGNORECASE,
    )

    # 1. Scan Obsidian [[Wiki-Links]] (stripping |Display Alias and #Heading Anchor)
    def _scan_wikilink(match: re.Match) -> str:
        inner = match.group(1)
        target = inner.split("|", 1)[0].split("#", 1)[0].strip()
        if not _should_ignore(target) and not _is_valid_ref(target, allow_stem_or_alias=True):
            _record_missing(target)
        return " " * len(match.group(0))

    scan_text = re.sub(r"\[\[([^\[\]\n]+?)\]\]", _scan_wikilink, scan_text)

    # 2. Scan Markdown links [label](target.ext)
    def _scan_md_link(match: re.Match) -> str:
        target = match.group(1).strip()
        if not _should_ignore(target) and not _is_valid_ref(target, allow_stem_or_alias=False):
            _record_missing(target)
        return " " * len(match.group(0))

    scan_text = re.sub(r"\[[^\]\n]*\]\(([^)\n]+?\.(?:md|pdf|docx))\)", _scan_md_link, scan_text, flags=re.IGNORECASE)

    # 3. Scan inline-code backticked references `path/to/file.ext`
    def _scan_backtick(match: re.Match) -> str:
        target = match.group(1).strip()
        if not _should_ignore(target) and not _is_valid_ref(target, allow_stem_or_alias=False):
            _record_missing(target)
        return " " * len(match.group(0))

    scan_text = re.sub(r"`([^`\n]+?\.(?:md|pdf|docx))`", _scan_backtick, scan_text, flags=re.IGNORECASE)

    # 4. Scan remaining unquoted prose lines for `.md` / `.pdf` / `.docx` filename references
    ext_re = re.compile(r"\.(?:md|pdf|docx)(?=$|[^A-Za-z0-9_])", re.IGNORECASE)
    hard_delim_re = re.compile(r'[\[\]()`"\'*;|\n<>]')
    prose_sep_re = re.compile(r"(?:^|[:;,]\s+)")

    for line in scan_text.splitlines():
        for ext_match in ext_re.finditer(line):
            prefix = line[: ext_match.end()]
            prefix_low = prefix.lower()

            # Fast path: if a known real Vault file ends right at this extension on a non-slash boundary, it exists on disk.
            matched_known = False
            for known_low in known_suffixes_lower:
                if prefix_low.endswith(known_low):
                    boundary_idx = len(prefix_low) - len(known_low)
                    if boundary_idx == 0 or prefix_low[boundary_idx - 1] in " \t:;,(\"'*":
                        matched_known = True
                        break
            if matched_known:
                continue

            # Extract the candidate filename/path backward up to the nearest punctuation/markdown delimiter.
            delim_matches = list(hard_delim_re.finditer(prefix))
            start_idx = delim_matches[-1].end() if delim_matches else 0
            cand = prefix[start_idx:]

            sep_matches = list(prose_sep_re.finditer(cand))
            if sep_matches:
                cand = cand[sep_matches[-1].end() :]

            cand = cand.lstrip(" -•\t")
            # Strip leading prose verbs/prepositions (e.g. "Use Resume - Fake.md" -> "Resume - Fake.md").
            while True:
                stripped_cand = _PROSE_LEAD_WORDS_RE.sub("", cand)
                if stripped_cand == cand:
                    break
                cand = stripped_cand

            cand = cand.strip()
            if not _should_ignore(cand) and not _is_valid_ref(cand, allow_stem_or_alias=False):
                _record_missing(cand)

    return missing


# `markdown_text: str` is newly added Markdown text (`replacement` / `content`) being staged to HITL.
# `extra_valid_paths: Optional[Set[str]]` carries pending HITL `create_file` paths staged in the current session.
# `-> List[str]` returns deduplicated `[[Wiki-Link]]` targets that do not match any Vault file, stem, or YAML alias.
def find_unresolved_wikilinks(
    markdown_text: str,
    extra_valid_paths: Optional[Set[str]] = None,
) -> List[str]:
    """Fast deterministic check scanning only non-code `[[Wiki-Links]]` against the live Vault + pending HITL index."""
    if not markdown_text or "[[" not in markdown_text:
        return []

    # Strip fenced code blocks and inline code spans so syntax examples like `` `[[Fake Note]]` `` never trigger warnings
    stripped_lines: List[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for raw_line in markdown_text.splitlines():
        fence_m = _CODE_FENCE_RE.match(raw_line)
        if fence_m:
            marker = fence_m.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and raw_line.strip() == marker:
                in_fence = False
            continue
        if not in_fence:
            stripped_lines.append(re.sub(r"`[^`\n]*`", " ", raw_line))

    clean_text = "\n".join(stripped_lines)
    raw_links = re.findall(r"\[\[([^\[\]\n]+?)\]\]", clean_text)
    if not raw_links:
        return []

    index = _build_vault_file_index()
    extra_rel_lower: Set[str] = set()
    extra_stems_lower: Set[str] = set()
    for p in (extra_valid_paths or set()):
        norm_p = p.strip().replace("\\", "/").lstrip("/")
        if norm_p.startswith("Vault/"):
            norm_p = norm_p[6:]
        low_p = norm_p.lower()
        extra_rel_lower.add(low_p)
        base_p = os.path.basename(low_p)
        extra_rel_lower.add(base_p)
        if base_p.endswith(".md"):
            extra_stems_lower.add(base_p[:-3])
            extra_stems_lower.add(low_p[:-3])

    unresolved: List[str] = []
    seen_low: Set[str] = set()
    for inner in raw_links:
        target = inner.split("|", 1)[0].split("#", 1)[0].strip()
        if not target or target.startswith(("#", "http://", "https://", "cache://")):
            continue
        if any(ch in _TEMPLATE_HINT_CHARS for ch in target) or "YYYY" in target:
            continue
        norm = target.replace("\\", "/").lstrip("./")
        if norm.startswith("Vault/"):
            norm = norm[6:]
        low = norm.lower()
        if "/" in low:
            exists = (
                low in index["rel_paths_lower"]
                or low in index["rel_stems_lower"]
                or low in extra_rel_lower
                or low in extra_stems_lower
            )
        else:
            exists = (
                low in index["basenames_lower"]
                or low in index["stems_lower"]
                or low in index["aliases_lower"]
                or low in extra_rel_lower
                or low in extra_stems_lower
            )
        if not exists and low not in seen_low:
            seen_low.add(low)
            unresolved.append(target)
    return unresolved


# Signature breakdown for search_within:
# - keyword: Optional[str] single search term (retained for backward compatibility with single-keyword callers).
# - root_path: Optional[str] relative Vault folder path OR single Vault note path to scope the search.
# - tags: Optional[List[str]] YAML frontmatter tags; a note must share at least one tag to match.
# - keywords: Optional[List[str]] list of search terms evaluated in a single Vault walk (OR semantics).
# - Returns: formatted Markdown digest of matching files (or `L<n>` lines when scoped to a single file).
def search_within(
    keyword: Optional[str] = None,
    root_path: Optional[str] = None,
    tags: Optional[List[str]] = None,
    keywords: Optional[List[str]] = None,
) -> str:
    """Searches notes in a Vault folder (or lines inside a single Vault note) for one or more keyword strings."""
    single_file_target: Optional[Path] = None
    search_root, err = _resolve_vault_dir(root_path)
    if err:
        # Preserve strict Vault-containment rejection, but allow `root_path` to target a single existing Vault file!
        if "outside the Vault" in err:
            return err
        if root_path:
            resolved_note, note_err = resolve_vault_note_path(root_path)
            if resolved_note is not None and resolved_note.suffix.lower() not in BINARY_DOCUMENT_EXTENSIONS:
                single_file_target = resolved_note
                err = None
            elif note_err and "Multiple files found" in note_err:
                return note_err
        if err:
            return err

    # Merge `keyword` and `keywords` into a case-insensitively deduplicated list preserving caller order
    raw_terms: List[str] = []
    if keyword is not None:
        raw_terms.append(keyword)
    if keywords:
        raw_terms.extend(keywords)

    terms: List[str] = []
    seen_terms: Set[str] = set()
    for raw_t in raw_terms:
        cleaned = str(raw_t or "").strip()
        if not cleaned:
            continue
        low = cleaned.lower()
        if low not in seen_terms:
            seen_terms.add(low)
            terms.append(cleaned)

    if not terms:
        return "Error: Provide at least one non-empty keyword to search_vault."

    resolved_vault = VAULT_PATH.resolve()
    is_multi = len(terms) > 1
    terms_lower = [t.lower() for t in terms]
    tags_lower = {t.lower() for t in tags} if tags else None

    # Fast single-file line-grep mode: when `root_path` resolved to an individual Vault note, return exact `L<n>` hits!
    if single_file_target is not None:
        rel_file_str = str(single_file_target.relative_to(resolved_vault)).replace("\\", "/")
        try:
            file_content = single_file_target.read_text(encoding="utf-8")
        except Exception as exc:
            return f"Error reading file '{rel_file_str}': {exc}"

        if tags_lower:
            note_tags_lower = {t.lower() for t in _parse_frontmatter_tags(file_content)}
            if not tags_lower.intersection(note_tags_lower):
                quoted = ", ".join(f"'{t}'" for t in terms)
                return f"No results found for [{quoted}] in '{rel_file_str}' (filtered by tags: {', '.join(tags)})."

        line_hits: List[Tuple[int, List[str], str]] = []
        for line_idx, raw_line in enumerate(file_content.splitlines(), start=1):
            low_line = raw_line.lower()
            hit_terms = [t for t, t_low in zip(terms, terms_lower) if t_low in low_line]
            if hit_terms:
                trimmed = raw_line.strip()
                if len(trimmed) > 180:
                    trimmed = trimmed[:177] + "..."
                line_hits.append((line_idx, hit_terms, trimmed))

        if not line_hits:
            if is_multi:
                quoted = ", ".join(f"'{t}'" for t in terms)
                return f"No results found for keywords [{quoted}] in '{rel_file_str}'."
            return f"No results found for keyword: '{terms[0]}' in '{rel_file_str}'."

        max_lines = 30
        label = (
            f"Found {len(line_hits)} matching line(s) for [{', '.join(repr(t) for t in terms)}] in '{rel_file_str}':\n"
            if is_multi
            else f"Found '{terms[0]}' on {len(line_hits)} line(s) in '{rel_file_str}':\n"
        )
        for line_no, hit_terms, preview in line_hits[:max_lines]:
            term_badge = f" [matched: {', '.join(hit_terms)}]" if is_multi else ""
            label += f"- L{line_no}{term_badge}: {preview}\n"
        if len(line_hits) > max_lines:
            label += f"...and {len(line_hits) - max_lines} more matching lines."
        return label

    # Each match stores (hit_count, rel_path_str, matched_terms_list, snippet_text)
    matches: List[Tuple[int, str, List[str], str]] = []

    for root, dirs, files in os.walk(search_root):
        dirs[:] = [
            d for d in dirs
            if d not in IGNORE_DIRS
            and (Path(root) / d).resolve().is_relative_to(resolved_vault)
        ]

        for file in files:
            if not file.endswith('.md'):
                continue

            filepath = (Path(root) / file).resolve()
            if not filepath.is_relative_to(resolved_vault):
                continue

            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    content = f.read()

                if tags_lower:
                    note_tags = _parse_frontmatter_tags(content)
                    note_tags_lower = {t.lower() for t in note_tags}
                    if not tags_lower.intersection(note_tags_lower):
                        continue

                content_lower = content.lower()
                matched_terms: List[str] = []
                earliest_idx: Optional[int] = None
                earliest_len = 0

                for term, term_low in zip(terms, terms_lower):
                    pos = content_lower.find(term_low)
                    if pos != -1:
                        matched_terms.append(term)
                        if earliest_idx is None or pos < earliest_idx:
                            earliest_idx = pos
                            earliest_len = len(term)

                if matched_terms and earliest_idx is not None:
                    start = max(0, earliest_idx - 40)
                    end = min(len(content), earliest_idx + earliest_len + 40)
                    snippet = content[start:end].replace('\n', ' ')
                    rel_path = str(filepath.relative_to(resolved_vault))
                    matches.append((len(matched_terms), rel_path, matched_terms, snippet))
            except Exception:
                pass

    scope = f"in '{root_path}'" if root_path else "across the entire vault"
    tag_info = f" (filtered by tags: {', '.join(tags)})" if tags else ""

    if not matches:
        if is_multi:
            quoted = ", ".join(f"'{t}'" for t in terms)
            return f"No results found for keywords [{quoted}] {scope}{tag_info}."
        return f"No results found for keyword: '{terms[0]}' {scope}{tag_info}."

    if not is_multi:
        # Preserve exact single-keyword output format for backward compatibility
        output = f"Found '{terms[0]}' in {len(matches)} files {scope}:\n"
        for _, rel_path, _, snippet in matches[:20]:
            output += f"- {rel_path}: \"...{snippet}...\"\n"
        if len(matches) > 20:
            output += f"...and {len(matches) - 20} more files."
        return output

    # Multi-keyword results: rank files matching more distinct terms first, then alphabetically by path
    matches.sort(key=lambda item: (-item[0], item[1]))
    quoted = ", ".join(f"'{t}'" for t in terms)
    max_display = 25
    output = f"Found matches for [{quoted}] in {len(matches)} files {scope}:\n"
    for _, rel_path, matched_terms, snippet in matches[:max_display]:
        matched_str = ", ".join(matched_terms)
        output += f"- {rel_path} [matched: {matched_str}]: \"...{snippet}...\"\n"
    if len(matches) > max_display:
        output += f"...and {len(matches) - max_display} more files."

    return output


# Signature: `(raw_path: Optional[str]) -> str` strips any leading `Vault/` prefix and normalizes slashes for rel-path matching.
def _normalize_hitl_rel_path(raw_path: Optional[str]) -> str:
    clean = (raw_path or "").strip().replace("\\", "/").lstrip("/")
    if clean.startswith("Vault/"):
        return clean[len("Vault/"):]
    return clean


# Signature: `(cutoff_ts: float) -> Set[str]` queries `hitl.db` revisions to identify notes that pre-existed `cutoff_ts`.
def _find_preexisting_files_from_hitl(cutoff_ts: float) -> Set[str]:
    """Cross-checks the HITL `revisions` ledger so notes edited in-window are never misbadged as `[NEW]`.

    Older Windows commits via `os.replace` clobbered NTFS `CreationTime` (`st_ctime`) on existing notes;
    walking committed non-rolled-back revisions (`rolled_back = 0`) recovers ground-truth prior existence.
    """
    try:
        from nexus.core import hitl_queue
        db_path = Path(hitl_queue.DB_PATH)
    except Exception:
        db_path = Path(__file__).resolve().parent.parent / "hitl.db"

    if not db_path.exists():
        return set()

    # SQLite `CURRENT_TIMESTAMP` stores UTC `YYYY-MM-DD HH:MM:SS` strings; convert `cutoff_ts` to match lexicographically.
    cutoff_utc_str = datetime.fromtimestamp(cutoff_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    preexisting: Set[str] = set()
    first_seen_in_window: Set[str] = set()
    conn: Optional[sqlite3.Connection] = None

    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT REPLACE(target_file, '\\', '/') AS src_file,
                   REPLACE(destination_file, '\\', '/') AS dst_file,
                   prior_content IS NOT NULL AS had_prior,
                   applied_content = '' AS is_delete,
                   created_at
            FROM revisions
            WHERE rolled_back = 0
            ORDER BY id ASC
            """
        )
        for src_raw, dst_raw, had_prior, is_delete, created_at in cursor.fetchall():
            src_rel = _normalize_hitl_rel_path(src_raw)
            dst_rel = _normalize_hitl_rel_path(dst_raw) if dst_raw else ""
            created_str = str(created_at or "")

            if created_str < cutoff_utc_str:
                # Reconstruct which files already existed before the requested time window began.
                if dst_rel:
                    preexisting.discard(src_rel)
                    preexisting.add(dst_rel)
                elif is_delete:
                    preexisting.discard(src_rel)
                elif src_rel:
                    preexisting.add(src_rel)
            else:
                # Within the window, only the first revision on a path settles whether it already existed (`had_prior`).
                eff_rel = dst_rel if dst_rel else src_rel
                if eff_rel and eff_rel not in first_seen_in_window:
                    first_seen_in_window.add(eff_rel)
                    if had_prior:
                        preexisting.add(eff_rel)
    except sqlite3.Error:
        return set()
    finally:
        if conn is not None:
            conn.close()

    return preexisting


# Optional[float] / Optional[str] allow callers to filter by rolling hours, specific date, or default to today (local midnight).
def get_recent_modifications(
    hours: Optional[float] = None,
    since_date: Optional[str] = None,
    root_path: Optional[str] = None,
    limit: int = 50,
    markdown_only: bool = False,
) -> str:
    """
    Returns a deterministic, newest-first summary of Vault documents modified within a time window.

    Args:
        hours: Optional rolling lookback window in hours (e.g. 6.0 for last 6 hours).
               If both `hours` and `since_date` are omitted, defaults to today since 00:00:00 local time.
        since_date: Optional ISO date string 'YYYY-MM-DD' to query modifications since 00:00:00 on that date.
        root_path: Optional relative folder path from Vault root to scope the scan to a specific section.
        limit: Maximum number of modified documents to return (default: 50).
        markdown_only: If True, only include `.md` notes; otherwise include all non-hidden Vault documents (excluding `.gitkeep`).
    """
    search_root, err = _resolve_vault_dir(root_path)
    if err:
        return err

    resolved_vault = VAULT_PATH.resolve()

    # Resolve the local cutoff datetime based on caller arguments (hours -> since_date -> today at midnight).
    now_local = datetime.now()
    if hours is not None:
        cutoff_dt = now_local - timedelta(hours=hours)
        window_label = f"last {hours:g} hour(s) (since {cutoff_dt.strftime('%Y-%m-%d %H:%M:%S')})"
    elif since_date:
        try:
            parsed_date = datetime.strptime(since_date.strip(), "%Y-%m-%d").date()
            cutoff_dt = datetime.combine(parsed_date, time.min)
            window_label = f"since {since_date} 00:00:00"
        except ValueError:
            return f"Error: Invalid since_date '{since_date}'. Expected format: YYYY-MM-DD."
    else:
        # datetime.combine(date, time.min) anchors the default cutoff to 00:00:00 local time today.
        cutoff_dt = datetime.combine(now_local.date(), time.min)
        window_label = f"today ({now_local.strftime('%Y-%m-%d')} since 00:00:00)"

    # Convert cutoff datetime to a POSIX float timestamp (seconds since epoch) for fast comparison against os.stat().
    cutoff_ts: float = cutoff_dt.timestamp()
    # Query committed HITL revisions once so edited pre-existing notes are never flagged `[NEW]` due to legacy `os.replace` ctime drift.
    preexisting_hitl_files = _find_preexisting_files_from_hitl(cutoff_ts)

    # Tuple holds: (mtime_ts, is_new_in_window, rel_path_str, size_bytes)
    matched_files: List[Tuple[float, bool, str, int]] = []

    for root, dirs, files in os.walk(search_root):
        # Mutating dirs[:] in-place prunes IGNORE_DIRS (e.g. .git, .obsidian, Audio) so os.walk never descends into them.
        dirs[:] = [
            d for d in dirs
            if d not in IGNORE_DIRS
            and (Path(root) / d).resolve().is_relative_to(resolved_vault)
        ]

        for file in files:
            # Skip hidden dotfiles (e.g. .gitkeep, .DS_Store) that carry no user content.
            if file.startswith("."):
                continue
            if markdown_only and not file.endswith(".md"):
                continue

            filepath = (Path(root) / file).resolve()
            if not filepath.is_relative_to(resolved_vault):
                continue

            try:
                stat_info = filepath.stat()
            except OSError:
                # Ignore transient lock/permission errors on individual files during walk.
                continue

            if stat_info.st_mtime >= cutoff_ts:
                # Forward-slash relative path keeps output uniform across Windows and POSIX platforms.
                rel_path = str(filepath.relative_to(resolved_vault)).replace("\\", "/")
                # Compare filesystem birth/creation timestamp against `cutoff_ts` AND cross-check HITL pre-existence history.
                birthtime_ts = getattr(stat_info, "st_birthtime", stat_info.st_ctime)
                is_new = (birthtime_ts >= cutoff_ts) and (rel_path not in preexisting_hitl_files)
                matched_files.append((stat_info.st_mtime, is_new, rel_path, stat_info.st_size))

    scope_label = f"in '{root_path}'" if root_path else "across the Vault"
    if not matched_files:
        return f"No documents modified {window_label} {scope_label}."

    # Sort descending by modification timestamp (x[0]) so the most recently touched files appear at the top.
    matched_files.sort(key=lambda x: x[0], reverse=True)

    total_count = len(matched_files)
    displayed = matched_files[: max(1, limit)]

    lines: List[str] = [
        f"Modified documents {window_label} {scope_label} ({total_count} found):"
    ]
    for mtime_ts, is_new, rel_path, size_bytes in displayed:
        mtime_str = datetime.fromtimestamp(mtime_ts).strftime("%Y-%m-%d %H:%M:%S")
        action_badge = "NEW" if is_new else "EDITED"
        lines.append(f"- [{mtime_str}] [{action_badge}] {rel_path} ({size_bytes:,} bytes)")

    if total_count > len(displayed):
        lines.append(f"...and {total_count - len(displayed)} older modification(s) omitted (limit={limit}).")

    return "\n".join(lines)


def main() -> None:
    """CLI entrypoint for `python -m nexus.shared_tools.vault_reader`."""
    # Force UTF-8 stdout on Windows consoles so box-drawing characters and em-dashes do not raise UnicodeEncodeError.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="python -m nexus.shared_tools.vault_reader",
        description="Deterministic Vault filesystem inspector: query documents edited today, browse folder trees, read notes, or grep content.",
    )
    parser.add_argument(
        "--today",
        action="store_true",
        help="List all Vault documents modified today (since 00:00:00 local time). Default action when no mode flag is passed.",
    )
    parser.add_argument(
        "--hours",
        type=float,
        default=None,
        help="List Vault documents modified within the last N hours (e.g. --hours 6).",
    )
    parser.add_argument(
        "--since",
        type=str,
        default=None,
        help="List Vault documents modified since YYYY-MM-DD 00:00:00 (e.g. --since 2026-10-18).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum number of modified documents to display (default: 50).",
    )
    parser.add_argument(
        "--md-only",
        action="store_true",
        help="Only include .md files in recent modification queries.",
    )
    parser.add_argument(
        "--path",
        type=str,
        default=None,
        help="Optional Vault-relative folder path to scope queries (e.g. '3. Operations/3.1. Career Strategy & Revenue').",
    )
    parser.add_argument(
        "--tree",
        action="store_true",
        help="Print the Vault directory tree instead of recent modifications.",
    )
    parser.add_argument(
        "--files",
        action="store_true",
        help="Include file names when printing --tree.",
    )
    parser.add_argument(
        "--depth",
        type=int,
        default=None,
        help="Maximum folder depth to expand when printing --tree.",
    )
    parser.add_argument(
        "--read",
        type=str,
        default=None,
        metavar="NOTE",
        help="Read a specific note by name or Vault-relative path.",
    )
    parser.add_argument(
        "--search",
        nargs="+",
        default=None,
        metavar="KEYWORD",
        help="Search notes for one or more keyword strings (optionally scoped by --path).",
    )

    args = parser.parse_args()

    if args.read:
        print(read_note_content(args.read, domain_path=args.path))
    elif args.search:
        if len(args.search) == 1:
            print(search_within(args.search[0], root_path=args.path))
        else:
            print(search_within(keywords=args.search, root_path=args.path))
    elif args.tree:
        print(get_directory_tree(path=args.path, show_files=args.files or (args.path is not None), max_depth=args.depth))
    else:
        # Default to get_recent_modifications (--today if neither --hours nor --since is provided).
        print(
            get_recent_modifications(
                hours=args.hours,
                since_date=args.since,
                root_path=args.path,
                limit=args.limit,
                markdown_only=args.md_only,
            )
        )


if __name__ == "__main__":
    main()
