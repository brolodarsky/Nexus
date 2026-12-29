"""
gmail_engine.py — Core Gmail REST API (v1) integration for Nexus Engine.

Provides deterministic Python functions to search, read, thread, label, archive, trash,
and draft Gmail messages across one or multiple Gmail accounts using local OAuth credentials stored in .secrets/.

Standing Architectural Directives:
- Pure data access layer (No LangChain @tool decorators here; see shared.py for LLM wrappers).
- Uses token_gmail.json (default) and token_gmail_<account>.json to isolate accounts and calendar tokens.
- Search uses native Gmail query syntax (e.g. 'from:recruiter newer_than:7d is:unread'), defaulting to `in:inbox` (all inbox mail regardless of labels; `--include-archived` expands to archived non-inbox mail).
- Supports --account <alias> and --account all for multi-account querying and aggregation.
- No third-party send function by design: external mail stays draft-only (`create_draft`, reviewed and sent by a human), while self-only HTML digests (`send_self_email` / `--send-self`) are strictly locked to the primary self mailbox (`default`).

Usage:
    python -m nexus.shared_tools.gmail_engine --accounts
    python -m nexus.shared_tools.gmail_engine --auth [--account <ALIAS>]
    python -m nexus.shared_tools.gmail_engine --list 10 [--account <ALIAS|all>] [--include-archived]
    python -m nexus.shared_tools.gmail_engine --search "from:greenhouse.io newer_than:14d" [--account <ALIAS|all>] [--include-archived]
    python -m nexus.shared_tools.gmail_engine --read <MESSAGE_ID> [--account <ALIAS>] [-o Vault/0. Inbox/email.md]
    python -m nexus.shared_tools.gmail_engine --thread <THREAD_ID> [--account <ALIAS>]
    python -m nexus.shared_tools.gmail_engine --list-send-as [--account <ALIAS|all>]
    python -m nexus.shared_tools.gmail_engine --draft "to@x.com" "Subject" "Body" [--reply-to <MESSAGE_ID>] [--account <ALIAS|all>] [--send-as <EMAIL>]
    python -m nexus.shared_tools.gmail_engine --send-self "Subject" "Markdown body" [--no-html]
"""

import argparse
import base64
import email as email_lib
import email.header
import html
import io
import json
import mimetypes
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from html.parser import HTMLParser
from typing import Any, Optional
from urllib.parse import unquote

import google_auth_httplib2
import httplib2
from googleapiclient.discovery import build, Resource

# Reconfigure stdout/stderr to UTF-8 on Windows so emoji-laden subjects don't crash cp1252 consoles
if sys.platform == "win32" and sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Nexus absolute imports
from nexus.core.constants import PROJECT_ROOT
from nexus.core.google_auth import get_google_credentials

# gmail.modify = read + labels + archive + trash + drafts. Excludes permanent delete (needs full mail.google.com scope).
GMAIL_SCOPES: list[str] = ["https://www.googleapis.com/auth/gmail.modify"]
SECRETS_DIR: str = str(PROJECT_ROOT / ".secrets")
# Gitignored local staging root (`logs/` is excluded in `.gitignore`) for downloaded email attachments and inline photos
ATTACHMENT_CACHE_DIR: str = str(PROJECT_ROOT / "logs" / "email_attachments")
# Cap in-memory document parsing at Gmail's 25 MB attachment ceiling to prevent OOM on malformed payloads
MAX_ATTACHMENT_PARSE_BYTES: int = 25 * 1024 * 1024
# Cap cumulative raw draft attachment size at Gmail's 25 MB message ceiling
MAX_DRAFT_ATTACHMENTS_BYTES: int = 25 * 1024 * 1024
# Inline images smaller than 2 KB (e.g., 1x1 beacons, social icons) are skipped during disk staging
MIN_INLINE_IMAGE_SAVE_BYTES: int = 2048
# Cap staged raster image payloads (jpeg/png/webp) at 5 MB per `Protocol - Email Triage.md` visual inspection rule
MAX_IMAGE_SAVE_BYTES: int = 5 * 1024 * 1024
# Valid `save_attachments_filter` modes enforced before writing any MIME payload to disk
SAVE_ATTACHMENT_FILTERS: frozenset[str] = frozenset({"safe", "images_only"})
# Allowlisted raster image MIME types & extensions permitted for multimodal visual inspection
_SAFE_RASTER_IMAGE_MIMES: frozenset[str] = frozenset({
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
})
_SAFE_RASTER_IMAGE_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp"})
# Allowlisted document MIME types & extensions preserved for durable archival in `"safe"` mode
_SAFE_DOCUMENT_MIMES: frozenset[str] = frozenset({
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/msword",
    "application/vnd.ms-excel",
    "text/csv",
    "text/tab-separated-values",
    "text/plain",
    "text/markdown",
    "application/json",
    "text/calendar",
    "message/rfc822",
})
_SAFE_DOCUMENT_EXTENSIONS: frozenset[str] = frozenset({
    ".pdf",
    ".docx",
    ".xlsx",
    ".pptx",
    ".doc",
    ".xls",
    ".csv",
    ".tsv",
    ".txt",
    ".md",
    ".log",
    ".json",
    ".ics",
    ".eml",
})
# Hard blocklist of executable, script, HTML, SVG, macro-enabled Office, and archive extensions.
# Evaluated BEFORE allowlist matching so spoofed MIME headers (e.g. `invoice.exe` sent as `image/png`) never land on disk.
_BLOCKED_ATTACHMENT_EXTENSIONS: frozenset[str] = frozenset({
    # Windows/cross-platform executables, installers, shortcuts, and disk images
    ".exe", ".bat", ".cmd", ".ps1", ".psm1", ".psd1", ".vbs", ".vbe", ".js", ".jse", ".mjs",
    ".wsf", ".wsh", ".msi", ".msp", ".scr", ".lnk", ".hta", ".com", ".pif", ".jar", ".dll",
    ".reg", ".scf", ".msc", ".cpl", ".sh", ".bash", ".zsh", ".py", ".php", ".apk", ".app",
    ".dmg", ".pkg", ".iso", ".img", ".vhd", ".vhdx",
    # Active web markup / vector scripts capable of XSS or drive-by redirects when opened locally
    ".html", ".htm", ".xhtml", ".shtml", ".mht", ".mhtml", ".svg", ".svgz",
    # Macro-enabled Office formats
    ".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".pptm", ".potm", ".ppam", ".ppsm",
    # Compressed archives (can smuggle nested executables or zip bombs past MIME checks)
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".cab",
})
# Hard blocklist of dangerous MIME content types matching `_BLOCKED_ATTACHMENT_EXTENSIONS`
_BLOCKED_ATTACHMENT_MIMES: frozenset[str] = frozenset({
    "text/html",
    "application/xhtml+xml",
    "image/svg+xml",
    "text/javascript",
    "application/javascript",
    "application/x-javascript",
    "text/vbscript",
    "application/x-vbscript",
    "application/x-msdownload",
    "application/x-msdos-program",
    "application/x-executable",
    "application/x-dosexec",
    "application/x-msi",
    "application/x-bat",
    "application/x-sh",
    "application/x-shellscript",
    "application/x-csh",
    "application/x-powershell",
    "application/x-python-code",
    "text/x-python",
    "application/x-httpd-php",
    "application/java-archive",
    "application/x-ms-shortcut",
    "application/hta",
    "application/vnd.ms-word.document.macroenabled.12",
    "application/vnd.ms-word.template.macroenabled.12",
    "application/vnd.ms-excel.sheet.macroenabled.12",
    "application/vnd.ms-excel.template.macroenabled.12",
    "application/vnd.ms-excel.addin.macroenabled.12",
    "application/vnd.ms-powerpoint.presentation.macroenabled.12",
    "application/vnd.ms-powerpoint.template.macroenabled.12",
    "application/vnd.ms-powerpoint.addin.macroenabled.12",
    "application/vnd.ms-powerpoint.slideshow.macroenabled.12",
    "application/zip",
    "application/x-zip-compressed",
    "application/x-rar-compressed",
    "application/vnd.rar",
    "application/x-7z-compressed",
    "application/x-iso9660-image",
    "application/vnd.ms-cab-compressed",
})
# Prefix identifying silent tracking-pixel skips so `non_text_notice` stays concise on marketing mail
_TRACKING_PIXEL_SKIP_PREFIX: str = "skipped tiny inline image/tracking pixel"
DEFAULT_TOKEN_FILENAME: str = "token_gmail.json"  # Primary cache; custom accounts use token_gmail_<email>.json
ACCOUNTS_MAP_FILE: str = os.path.join(SECRETS_DIR, "gmail_accounts.json")
USER_ID: str = "me"  # Gmail API alias for "the authenticated account" (no EMAIL_ADDRESS env var needed)
# Reserved virtual account selectors that must never be registered or persisted as single-account token files
RESERVED_ACCOUNT_ALIASES: frozenset[str] = frozenset({"all"})
# Bounded TCP/HTTP socket timeout (seconds) so stalled Gmail API connections fail fast instead of hanging worker threads
DEFAULT_HTTP_TIMEOUT_SECONDS: int = 30


def _is_reserved_account_alias(account: Optional[str]) -> bool:
    """Return True if `account` is a reserved multi-account selector such as `'all'`."""
    return bool(account and account.strip().lower() in RESERVED_ACCOUNT_ALIASES)


# ── Multi-Account & Email Address Mapping ─────────────────────────────────────
def load_accounts_map() -> dict[str, str]:
    """
    Load the email/alias -> token_filename mapping from .secrets/gmail_accounts.json.
    
    // Reads JSON dictionary mapping email addresses and aliases to token filenames.
    // Scans .secrets/ for any unmapped token_gmail*.json files to ensure auto-discovery,
    // strictly ignoring reserved aliases (like 'all') so they can never cause recursive loops.
    """
    mapping: dict[str, str] = {}
    if os.path.exists(ACCOUNTS_MAP_FILE):
        try:
            with open(ACCOUNTS_MAP_FILE, "r", encoding="utf-8") as f:
                raw_mapping = json.load(f)
            if isinstance(raw_mapping, dict):
                mapping = {
                    k: v
                    for k, v in raw_mapping.items()
                    if not _is_reserved_account_alias(k)
                }
        except Exception:
            mapping = {}

    # Scan SECRETS_DIR for any token_gmail files on disk that aren't registered yet
    if os.path.exists(SECRETS_DIR):
        for fname in os.listdir(SECRETS_DIR):
            if fname == DEFAULT_TOKEN_FILENAME:
                # If primary token exists and no mapping has it, provide default entry
                if not any(v == DEFAULT_TOKEN_FILENAME for v in mapping.values()):
                    mapping["default"] = DEFAULT_TOKEN_FILENAME
            elif fname.startswith("token_gmail_") and fname.endswith(".json"):
                identifier = fname[len("token_gmail_") : -len(".json")]
                if (
                    identifier
                    and not _is_reserved_account_alias(identifier)
                    and identifier not in mapping
                    and fname not in mapping.values()
                ):
                    mapping[identifier] = fname
    return mapping


def save_accounts_map(mapping: dict[str, str]) -> None:
    """Persist email/alias -> token_filename mapping to disk."""
    os.makedirs(SECRETS_DIR, exist_ok=True)
    with open(ACCOUNTS_MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(mapping, f, indent=2)


def get_token_filename(account: Optional[str] = "default") -> str:
    """
    Resolve the token cache filename for a given account identifier (email address or alias).

    // account: str | None representing user-provided email address, alias, or 'default'.
    // 1. Rejects reserved multi-account selectors like 'all' so token_gmail_all.json is never created.
    // 2. Matches exact email or alias in registered accounts map (case-insensitive).
    // 3. Matches substring across registered email addresses (e.g. 'william' -> 'williamvolodarsky@gmail.com').
    // 4. Fallback: generates sanitized filename token_gmail_<identifier>.json.
    """
    if _is_reserved_account_alias(account):
        raise ValueError(
            f"Account alias '{account}' is reserved for multi-account aggregation and cannot map to a single token file."
        )

    if not account or account.strip().lower() in ("default", "primary"):
        # Check if mapping specifies a default token file
        mapping = load_accounts_map()
        for k, v in mapping.items():
            if k.lower() in ("default", "primary"):
                return v
        return DEFAULT_TOKEN_FILENAME

    query = account.strip().lower()
    mapping = load_accounts_map()

    # 1. Exact match against registered keys
    for registered_id, token_file in mapping.items():
        if registered_id.lower() == query:
            return token_file

    # 2. Substring match across registered email addresses (e.g. 'william' matches 'williamvolodarsky@gmail.com')
    for registered_id, token_file in mapping.items():
        if query in registered_id.lower():
            return token_file

    # 3. Direct filename check in SECRETS_DIR
    clean_query = re.sub(r"[^\w@.\-]", "_", query)
    direct_name = f"token_gmail_{clean_query}.json"
    if os.path.exists(os.path.join(SECRETS_DIR, direct_name)):
        return direct_name

    # 4. New account file template for auth
    return direct_name


def resolve_account_display_name(account: str, token_filename: str) -> str:
    """Determine the best display name (verified email or alias) for a given account and token."""
    mapping = load_accounts_map()
    # Prefer actual email address key matching this token file
    for key, val in mapping.items():
        if val == token_filename and "@" in key:
            return key
    return account


def list_available_accounts(secrets_dir: str = SECRETS_DIR) -> list[str]:
    """
    Scan secrets directory and return all configured Gmail accounts (email addresses preferred).

    // Returns a sorted list of unique concrete identifiers (emails if known, otherwise aliases/default),
    // never including reserved selectors such as 'all'.
    """
    mapping = load_accounts_map()
    accounts: list[str] = []

    # Map each existing token file to its primary email key if available
    token_to_email: dict[str, str] = {}
    for key, token_name in mapping.items():
        if _is_reserved_account_alias(key):
            continue
        if os.path.exists(os.path.join(secrets_dir, token_name)):
            # If key contains '@', it takes precedence over aliases
            if "@" in key or token_name not in token_to_email:
                token_to_email[token_name] = key

    for token_name, display_key in token_to_email.items():
        if not _is_reserved_account_alias(display_key):
            accounts.append(display_key)

    # Ensure default token_gmail.json is included if present on disk
    if os.path.exists(os.path.join(secrets_dir, DEFAULT_TOKEN_FILENAME)):
        if DEFAULT_TOKEN_FILENAME not in token_to_email:
            accounts.append("default")

    return sorted(list(set(accounts)))


def authenticate_account(account: Optional[str] = None) -> tuple[str, str]:
    """
    Run browser OAuth2 flow, inspect the authenticated Google Profile to get the verified
    email address, register the mapping in gmail_accounts.json, and return (email, token_filename).

    // account: Optional email address or alias specified by user.
    // Returns: tuple of (verified_email_address, token_filename).
    """
    target = account.strip() if account and account.strip() else None
    if _is_reserved_account_alias(target):
        raise ValueError(
            "Cannot authenticate reserved alias 'all'. Pass a concrete email address or omit --account for default."
        )

    # 1. Determine token filename to write
    if target and "@" in target:
        clean_email = re.sub(r"[^\w@.\-]", "_", target.lower())
        token_file = f"token_gmail_{clean_email}.json"
    elif target and target.lower() not in ("default", "primary"):
        token_file = get_token_filename(target)
    else:
        # Default target
        token_file = DEFAULT_TOKEN_FILENAME

    # 2. Run interactive OAuth flow via Google auth module (explicit user `--auth` invocation)
    creds = get_google_credentials(
        scopes=GMAIL_SCOPES,
        secrets_dir=SECRETS_DIR,
        token_filename=token_file,
        allow_interactive=True,
        auth_hint=f"Run `.venv\\Scripts\\python.exe -m nexus.shared_tools.gmail_engine --auth {target or ''}`.",
    )
    auth_http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=DEFAULT_HTTP_TIMEOUT_SECONDS))
    service = build("gmail", "v1", http=auth_http, cache_discovery=False)

    # 3. Retrieve verified email address directly from Google Profile
    profile = service.users().getProfile(userId=USER_ID).execute()
    detected_email = profile.get("emailAddress", target or "default").lower()

    # 4. Persist email -> token file mapping
    mapping = load_accounts_map()
    mapping[detected_email] = token_file
    if target and target.lower() != detected_email:
        mapping[target.lower()] = token_file
    save_accounts_map(mapping)

    return detected_email, token_file


# ── Non-Text & HTML Formatting Helpers ───────────────────────────────────────

# Common 1x1 spacer/beacon filenames used in marketing emails when alt text is omitted
_TRACKING_PIXEL_NAMES: frozenset[str] = frozenset({
    "spacer.gif",
    "pixel.gif",
    "1x1.gif",
    "1x1.png",
    "blank.gif",
    "clear.gif",
    "transparent.gif",
})


def _format_byte_size(num_bytes: int) -> str:
    """Format a raw byte count into a compact human-readable string (e.g. '512 B', '14.2 KB', '2.3 MB')."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _sanitize_md_label(text: str) -> str:
    """Decode HTML entities, collapse whitespace, and neutralize Markdown brackets so labels stay valid inside `[...]`."""
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return cleaned.replace("[", "(").replace("]", ")")


# Signature breakdown:
# - attr_dict: dict[str, str] lowercase HTML attribute map for an `<img>` element.
# - Returns bool: True when dimensions, CSS hiding rules, or spacer filenames identify a tracking beacon.
def _is_tracking_pixel(attr_dict: dict[str, str]) -> bool:
    """Return True if an `<img>` tag is a tiny (<=2px) or CSS-hidden tracking pixel rather than real content."""
    def _parse_px(raw_val: str) -> Optional[float]:
        val = (raw_val or "").strip().lower()
        if not val or val.endswith("%"):
            return None
        match = re.match(r"^(\d+(?:\.\d+)?)\s*(?:px)?$", val)
        return float(match.group(1)) if match else None

    # 1. Explicit HTML width/height <= 2px (ignore missing or percentage values so normal fluid images stay intact)
    for dim_attr in ("width", "height"):
        px = _parse_px(attr_dict.get(dim_attr, ""))
        if px is not None and px <= 2:
            return True

    # 2. Inline CSS hiding or <= 2px box dimensions (e.g. `style="display:none; width:1px;"`)
    style = (attr_dict.get("style") or "").lower()
    if style:
        if re.search(r"display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)", style):
            return True
        for css_dim in ("width", "height"):
            css_match = re.search(rf"(?:^|;)\s*{css_dim}\s*:\s*(\d+(?:\.\d+)?)\s*px", style)
            if css_match and float(css_match.group(1)) <= 2:
                return True

    # 3. Empty alt text combined with a known spacer/tracking-pixel filename
    alt = (attr_dict.get("alt") or "").strip()
    if not alt:
        src = (attr_dict.get("src") or attr_dict.get("data-src") or "").strip().lower()
        basename = src.split("?", 1)[0].split("#", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if basename in _TRACKING_PIXEL_NAMES:
            return True

    return False


# ── HTML → Markdown Stream Parser ─────────────────────────────────────────────
class HTMLToMarkdownParser(HTMLParser):
    """
    Robust stream parser converting raw email HTML into clean GitHub-flavored Markdown.
    
    Key mechanisms:
    1. Container Suppression: Skips non-visual blocks (<style>, <script>, <head>, <svg>, <noscript>),
       while emitting concise markers for accessible `<svg role="img" aria-label="...">` graphics.
    2. Link Preservation: Converts <a href="...">text</a> into [text](url) format.
    3. Structural Layout: Maps block tags (<p>, <div>, <tr>, <h1>-<h6>, <hr>, <li>) to markdown spacing.
    4. Inline Styles: Applies bold/italic formatting to text without producing empty asterisks (****).
    5. Non-Text Media Notices: Emits compact placeholders for meaningful `<img>`, `<video>`, `<audio>`,
       `<iframe>`, `<object>`, and `<embed>` elements while ignoring 1x1 tracking pixels.
    6. Entity Decoding: Unescapes HTML entities (&amp;, &nbsp;, &#39;) and normalizes inter-tag whitespace.
    """
    # Non-void container tags whose inner text/children should be completely discarded
    IGNORE_CONTAINER_TAGS = {"style", "script", "head", "svg", "noscript", "template"}

    def __init__(self, cid_map: Optional[dict[str, dict[str, Any]]] = None):
        super().__init__()
        self.output: list[str] = []              # Accumulator for markdown tokens
        self._ignore_stack: list[str] = []       # Tracks active ignored container tags
        self._current_href: str | None = None    # Active hyperlink URL if inside an <a> tag
        self._link_text_acc: list[str] = []      # Buffer for text inside an <a> tag
        self._bold_depth: int = 0                # Nesting level for <b> and <strong> tags
        self._italic_depth: int = 0              # Nesting level for <i> and <em> tags
        # Lookup table mapping lowercase Content-ID -> inline MIME metadata dict from _inspect_non_text_parts()
        self._cid_map: dict[str, dict[str, Any]] = cid_map or {}
        self.images: list[dict[str, str]] = []
        self.tracking_pixels_skipped: int = 0
        self.embedded_media: list[dict[str, str]] = []
        self.referenced_cids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        tag_lower = tag.lower()
        # Convert list of (name, value) tuples into a case-insensitive lookup dict
        attr_dict = {k.lower(): (v or "") for k, v in attrs}

        # 1. Ignore script/style/head/svg container elements, surfacing accessible `<svg>` labels first
        if tag_lower in self.IGNORE_CONTAINER_TAGS:
            if tag_lower == "svg" and not self._ignore_stack:
                svg_role = attr_dict.get("role", "").strip().lower()
                svg_label = _sanitize_md_label(attr_dict.get("aria-label") or attr_dict.get("title") or "")
                if svg_label or svg_role == "img":
                    marker = f"[SVG Graphic: {svg_label}]" if svg_label else "[SVG Graphic]"
                    self.embedded_media.append({"kind": "svg", "label": svg_label})
                    if self._current_href is not None:
                        self._link_text_acc.append(svg_label or marker)
                    else:
                        self.output.append(f" {marker} ")
            self._ignore_stack.append(tag_lower)
            return

        if self._ignore_stack:
            return

        # 2. Block structural elements (ensure vertical separation)
        if tag_lower in ["p", "div", "section", "article", "tr"]:
            self.output.append("\n\n")
        elif tag_lower in ["td", "th"]:
            self.output.append("  ")             # Space separation for table cells
        elif tag_lower in ["h1", "h2", "h3", "h4", "h5", "h6"]:
            level = int(tag_lower[1])
            self.output.append(f"\n\n{'#' * level} ")
        elif tag_lower == "br":
            self.output.append("\n")
        elif tag_lower == "hr":
            self.output.append("\n\n---\n\n")
        elif tag_lower == "li":
            self.output.append("\n- ")
        elif tag_lower in ["b", "strong"]:
            self._bold_depth += 1
        elif tag_lower in ["i", "em"]:
            self._italic_depth += 1
        elif tag_lower == "img":
            if _is_tracking_pixel(attr_dict):
                self.tracking_pixels_skipped += 1
                return
            src = (attr_dict.get("src") or attr_dict.get("data-src") or "").strip()
            alt = _sanitize_md_label(attr_dict.get("alt") or attr_dict.get("title") or "")
            src_lower = src.lower()

            if src_lower.startswith("cid:"):
                # Resolve `cid:<id>` against inline MIME parts so agents see filename, MIME type, and size
                cid_key = unquote(src[4:]).strip().strip("<>").lower()
                self.referenced_cids.add(cid_key)
                meta = self._cid_map.get(cid_key)
                if meta:
                    fname = _sanitize_md_label(str(meta.get("filename") or "(unnamed)"))
                    detail = f"{fname} ({meta['mime_type']}, {meta['size']})"
                    if alt and alt.lower() != fname.lower():
                        marker = f"[Inline Image: {alt} — {detail}]"
                    else:
                        marker = f"[Inline Image: {detail}]"
                else:
                    marker = f"[Inline Image: {alt}]" if alt else "[Inline Image]"
                self.images.append({
                    "kind": "cid",
                    "cid": cid_key,
                    "alt": alt,
                    "filename": str(meta.get("filename", "")) if meta else "",
                })
            elif src_lower.startswith("data:image/"):
                marker = f"[Inline Embedded Image: {alt}]" if alt else "[Inline Embedded Image]"
                self.images.append({"kind": "data_uri", "alt": alt})
            else:
                marker = f"[Image: {alt}]" if alt else "[Image]"
                self.images.append({"kind": "external", "alt": alt, "src": src})

            # Inside `<a href="..."><img></a>`, preserve label/marker so CTA links keep readable anchor text
            if self._current_href is not None:
                self._link_text_acc.append(alt or marker)
            else:
                self.output.append(f" {marker} ")
        elif tag_lower in ("video", "audio", "iframe", "object", "embed"):
            src = (attr_dict.get("src") or attr_dict.get("data") or "").strip()
            title = _sanitize_md_label(attr_dict.get("title") or attr_dict.get("aria-label") or "")
            self.embedded_media.append({"kind": tag_lower, "label": title, "src": src})
            marker = f"[Embedded {tag_lower.title()}: {title}]" if title else f"[Embedded {tag_lower.title()}]"
            if self._current_href is not None:
                self._link_text_acc.append(title or marker)
            else:
                self.output.append(f" {marker} ")
        elif tag_lower == "a":
            href = attr_dict.get("href", "").strip()
            # Ignore empty hrefs, internal hash anchors, and javascript: links
            if href and not href.startswith("javascript:") and not href.startswith("#"):
                self._current_href = href
                self._link_text_acc = []

    def handle_endtag(self, tag: str):
        tag_lower = tag.lower()

        # Handle container tag exit
        if self._ignore_stack:
            if tag_lower in self._ignore_stack:
                for i in range(len(self._ignore_stack) - 1, -1, -1):
                    if self._ignore_stack[i] == tag_lower:
                        self._ignore_stack.pop(i)
                        break
            return

        # Handle inline formatting close
        if tag_lower in ["b", "strong"]:
            if self._bold_depth > 0:
                self._bold_depth -= 1
        elif tag_lower in ["i", "em"]:
            if self._italic_depth > 0:
                self._italic_depth -= 1
        elif tag_lower == "a" and self._current_href is not None:
            raw_text = "".join(self._link_text_acc).strip()
            # Wrap link text in bold/italic if enclosed in formatting tags
            if self._bold_depth > 0 and raw_text:
                raw_text = f"**{raw_text}**"
            if self._italic_depth > 0 and raw_text:
                raw_text = f"*{raw_text}*"
            
            # Render as [text](url) or autolink <url> if no inner text
            if raw_text:
                self.output.append(f"[{raw_text}]({self._current_href})")
            else:
                self.output.append(f"<{self._current_href}>")
            self._current_href = None
            self._link_text_acc = []
        elif tag_lower in ["p", "div", "section", "article", "tr"]:
            self.output.append("\n\n")
        elif tag_lower in ["h1", "h2", "h3", "h4", "h5", "h6"]:
            self.output.append("\n\n")

    def handle_data(self, data: str):
        if self._ignore_stack:
            return

        # Discard whitespace between HTML block tags
        if not data.strip():
            if self._current_href is not None:
                self._link_text_acc.append(" ")
            return

        # Decode HTML entities (e.g. &amp; -> &, &quot; -> ", &#39; -> ')
        unescaped = html.unescape(data)
        # Collapse internal runs of whitespace/tabs into a single space
        cleaned = re.sub(r'\s+', ' ', unescaped)

        if self._current_href is not None:
            self._link_text_acc.append(cleaned)
        else:
            text = cleaned
            if self._bold_depth > 0 and text.strip():
                text = f"**{text.strip()}** "
            elif self._italic_depth > 0 and text.strip():
                text = f"*{text.strip()}* "
            self.output.append(text)

    def get_markdown(self) -> str:
        """Collapse redundant vertical blank lines and strip trailing whitespace."""
        raw = "".join(self.output)
        lines = [l.strip() for l in raw.splitlines()]
        cleaned_lines: list[str] = []
        for line in lines:
            if line:
                cleaned_lines.append(line)
            # Allow at most one blank line between text blocks
            elif cleaned_lines and cleaned_lines[-1] != "":
                cleaned_lines.append("")
        return "\n".join(cleaned_lines).strip()


def _html_to_markdown_with_meta(
    html_content: str,
    cid_map: Optional[dict[str, dict[str, Any]]] = None,
) -> tuple[str, dict[str, Any]]:
    """Convert raw HTML body into clean markdown alongside extracted image/media metadata."""
    parser = HTMLToMarkdownParser(cid_map=cid_map)
    parser.feed(html_content)
    parser.close()
    meta = {
        "images": parser.images,
        "embedded_media": parser.embedded_media,
        "tracking_pixels_skipped": parser.tracking_pixels_skipped,
        "referenced_cids": parser.referenced_cids,
    }
    return parser.get_markdown(), meta


def _html_to_markdown(html_content: str) -> str:
    """Helper converting raw HTML body into clean markdown."""
    md, _ = _html_to_markdown_with_meta(html_content)
    return md


# ── MIME Helpers (shared by raw-message parsing) ──────────────────────────────
def _decode_header(raw_header: str) -> str:
    """Decodes MIME encoded header strings (RFC 2047) into Unicode strings."""
    # e.g. '=?UTF-8?B?8J+Ugg==?= Offer' -> '🔂 Offer'; returns list of (bytes|str, charset) tuples
    parts = email_lib.header.decode_header(raw_header or "")
    decoded = []
    for part, charset in parts:
        if isinstance(part, bytes):
            decoded.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(str(part))
    return " ".join(decoded)


# Signature breakdown:
# - msg: email.message.Message parsed RFC 822 message tree.
# - cid_map: Optional mapping of lowercase Content-ID -> inline MIME metadata dict for `cid:` resolution.
# - Returns tuple[str, dict[str, Any]]: (markdown_body, aggregated_html_media_metadata).
def _extract_body_and_media(
    msg: email_lib.message.Message,
    cid_map: Optional[dict[str, dict[str, Any]]] = None,
) -> tuple[str, dict[str, Any]]:
    """
    Extract email content as markdown plus aggregated HTML visual/media telemetry.
    Prioritizes rich HTML markdown conversion, falling back to clean plain text.
    """
    plain_parts: list[str] = []
    html_parts: list[str] = []
    empty_media: dict[str, Any] = {
        "external_images": [],
        "data_uri_images": [],
        "cid_images": [],
        "embedded_media": [],
        "tracking_pixels_skipped": 0,
        "referenced_cids": set(),
    }

    if msg.is_multipart():
        # .walk() is a generator: depth-first traversal of every nested MIME part
        for part in msg.walk():
            ct = (part.get_content_type() or "").lower()
            cd = str(part.get("Content-Disposition", "")).lower()
            if "attachment" in cd or part.get_filename():
                continue

            charset = part.get_content_charset() or "utf-8"
            payload = part.get_payload(decode=True)  # decode=True undoes base64/quoted-printable transfer encoding
            if payload is None:
                continue

            text = payload.decode(charset, errors="replace")
            # Only append if non-empty to prevent empty plain-text from masking HTML parts
            if ct == "text/plain" and text.strip():
                plain_parts.append(text.strip())
            elif ct == "text/html" and text.strip():
                html_parts.append(text.strip())
    else:
        ct = (msg.get_content_type() or "").lower()
        cd = str(msg.get("Content-Disposition", "")).lower()
        # Only decode single-part bodies when they are genuinely inline text/plain or text/html (never raw binary bytes)
        if "attachment" not in cd and not msg.get_filename() and ct in ("text/plain", "text/html"):
            charset = msg.get_content_charset() or "utf-8"
            payload = msg.get_payload(decode=True)
            text = payload.decode(charset, errors="replace") if payload else ""
            if ct == "text/html" and text.strip():
                html_parts.append(text.strip())
            elif ct == "text/plain" and text.strip():
                plain_parts.append(text.strip())

    # 1. Prefer rich HTML converted to link-preserving Markdown
    if html_parts:
        converted: list[str] = []
        for h in html_parts:
            md, meta = _html_to_markdown_with_meta(h, cid_map=cid_map)
            if md:
                converted.append(md)
            for img in meta["images"]:
                if img["kind"] == "external":
                    empty_media["external_images"].append(img)
                elif img["kind"] == "data_uri":
                    empty_media["data_uri_images"].append(img)
                elif img["kind"] == "cid":
                    empty_media["cid_images"].append(img)
            empty_media["embedded_media"].extend(meta["embedded_media"])
            empty_media["tracking_pixels_skipped"] += meta["tracking_pixels_skipped"]
            empty_media["referenced_cids"].update(meta["referenced_cids"])

        combined = "\n\n---\n\n".join([c for c in converted if c])
        if combined.strip():
            return combined, empty_media

    # 2. Fall back to plain text parts
    if plain_parts:
        return "\n\n".join(plain_parts).strip(), empty_media

    return "(No readable body found)", empty_media


def _extract_body(msg: email_lib.message.Message) -> str:
    """
    Extracts and converts email content to markdown.
    Prioritizes rich HTML markdown conversion, falling back to clean plain text.
    Handles multipart/alternative and multipart/related MIME trees safely.
    """
    body, _ = _extract_body_and_media(msg)
    return body


# Common extension fallback when `mimetypes.guess_extension()` returns legacy values or None
_MIME_EXTENSION_OVERRIDES: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "text/csv": ".csv",
    "text/plain": ".txt",
    "text/calendar": ".ics",
    "message/rfc822": ".eml",
}


# Signature breakdown for _sanitize_attachment_filename:
# - filename: Raw decoded filename from the MIME Content-Disposition/Content-Type header.
# - index: 1-based non-text MIME part counter preventing name collisions within the same message.
# - mime_type: Lowercase MIME type used to synthesize an extension when unnamed or missing.
# - Returns str: Safe single-segment filename prefixed with `<index:02d>_` (never contains `/` or `..`).
def _sanitize_attachment_filename(filename: str, index: int, mime_type: str = "") -> str:
    """Normalize an attachment filename into a collision-free, traversal-safe single path segment."""
    # Split on both POSIX and Windows separators so `../../foo.csv` or `C:\bar\foo.csv` reduces strictly to `foo.csv`
    base_name = (filename or "").replace("\\", "/").split("/")[-1].strip()
    if base_name in ("", ".", "..", "(unnamed)"):
        base_name = "attachment"

    # Replace characters unsafe on Windows/POSIX filesystems while keeping dots, hyphens, spaces, and alphanumerics
    cleaned = re.sub(r"[^\w.\- ]+", "_", base_name).strip(" .")
    if not cleaned:
        cleaned = "attachment"

    # Append a deterministic extension when missing so image/PDF viewers and multimodal readers recognize the file type
    if "." not in cleaned:
        mt_lower = (mime_type or "").lower()
        guessed_ext = _MIME_EXTENSION_OVERRIDES.get(mt_lower) or mimetypes.guess_extension(mt_lower) or ".bin"
        cleaned = f"{cleaned}{guessed_ext}"

    return f"{index:02d}_{cleaned}"


# Signature breakdown for _extract_pdf_bytes_to_markdown:
# - data: Raw PDF bytes decoded from the MIME attachment part.
# - filename: Attachment filename for diagnostic headers when pages are empty or scanned.
# - Returns str: Page-delimited Markdown with GFM tables and scanned-page image flags.
def _extract_pdf_bytes_to_markdown(data: bytes, filename: str) -> str:
    """Extract text and GFM tables from in-memory PDF bytes via PyMuPDF with Windows SEH table safety."""
    import pymupdf

    # Open directly from `bytes` via `stream=data` so no temporary file is required on disk
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        total_pages = len(doc)
        if total_pages == 0:
            return f"[Empty PDF attachment: {filename} (0 pages)]"

        page_sections: list[str] = []
        for page_idx in range(total_pages):
            page = doc[page_idx]
            page_num = page_idx + 1

            # CRITICAL WINDOWS SEH SAFETY: Always pass `use_layout=False` to `find_tables()`.
            # PyMuPDF's native layout analyzer (`use_layout=True`) can trigger an uncatchable C++ access violation
            # (`0xc0000005` in `mupdfcpp64.dll`) on certain receipt/banking vector streams (see `vault_reader.py`).
            table_entries: list[tuple[tuple[float, float, float, float], str]] = []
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

            page_items: list[tuple[float, str]] = []
            try:
                blocks = page.get_text("blocks", sort=True)
            except Exception:
                blocks = []

            for b in blocks:
                # Tuple shape: `(x0, y0, x1, y1, text, block_no, block_type)` where `0` is text
                is_text_block = b[6] == 0 if len(b) > 6 else True
                if len(b) >= 5 and is_text_block:
                    block_text = b[4].strip()
                    if not block_text:
                        continue
                    block_rect = pymupdf.Rect(b[:4])
                    # Skip blocks inside a detected table box so tabular cells aren't duplicated as loose text
                    if not any(block_rect.intersects(pymupdf.Rect(t_bbox)) for t_bbox, _ in table_entries):
                        page_items.append((b[1], block_text))

            for t_bbox, t_markdown in table_entries:
                page_items.append((t_bbox[1], t_markdown))

            page_items.sort(key=lambda item: item[0])
            page_text = "\n\n".join(item[1] for item in page_items if item[1])

            # Flag scanned/image-only PDF pages so callers know to stage/inspect via multimodal vision
            if len(page_text.strip()) < 50:
                try:
                    img_count = len(page.get_images())
                except Exception:
                    img_count = 0
                if img_count > 0:
                    page_text = (
                        f"[Page {page_num}: Scanned/image PDF page ({img_count} embedded image(s), "
                        "low text layer density) — inspect saved file with multimodal vision.]"
                        + (f"\n\n{page_text}" if page_text.strip() else "")
                    )

            page_sections.append(
                f"--- Page {page_num} of {total_pages} ---\n\n{page_text if page_text.strip() else '[No text on page]'}"
            )

        return "\n\n".join(page_sections)


# Signature breakdown for _extract_docx_bytes_to_markdown:
# - data: Raw `.docx` ZIP/XML payload bytes decoded from the email attachment.
# - filename: Attachment filename for fallback diagnostics.
# - Returns str: Markdown rendering paragraphs and Word tables in original document order.
def _extract_docx_bytes_to_markdown(data: bytes, filename: str) -> str:
    """Extract paragraphs and GFM tables from in-memory Word `.docx` bytes using `python-docx`."""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(io.BytesIO(data))
    parts: list[str] = []

    # `iter_inner_content()` yields `Paragraph` and `Table` objects in exact document reading order
    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            text = (block.text or "").strip()
            if text:
                parts.append(text)
        elif isinstance(block, Table):
            rows_md: list[str] = []
            for row in block.rows:
                # Escape pipe characters and collapse multi-line cells so GFM table syntax stays intact
                cells = [
                    re.sub(r"\s+", " ", (cell.text or "")).strip().replace("|", "\\|")
                    for cell in row.cells
                ]
                if not any(cells):
                    continue
                rows_md.append("| " + " | ".join(cells) + " |")
                if len(rows_md) == 1:
                    rows_md.append("| " + " | ".join(["---"] * len(cells)) + " |")
            if rows_md:
                parts.append("\n".join(rows_md))

    return "\n\n".join(parts) if parts else f"[Empty DOCX attachment: {filename}]"


# Signature breakdown for _extract_xlsx_bytes_to_markdown:
# - data: Raw `.xlsx` OpenXML archive bytes decoded from the email attachment.
# - filename: Attachment filename for empty-workbook diagnostics.
# - Returns str: Per-sheet Markdown tables parsed via stdlib `zipfile` + `ElementTree` (zero extra deps).
def _extract_xlsx_bytes_to_markdown(data: bytes, filename: str) -> str:
    """Extract worksheet tables from an in-memory `.xlsx` archive using stdlib `zipfile` and `ElementTree`."""
    # XML namespace URIs used in OOXML SpreadsheetML parts
    main_ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

    def _col_ref_to_idx(cell_ref: str) -> int:
        # Convert column letters in cell reference (e.g. 'AB12' -> 27) into 0-based column index
        letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
        col_idx = 0
        for ch in letters:
            col_idx = col_idx * 26 + (ord(ch) - ord("A") + 1)
        return max(0, col_idx - 1)

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())

        # 1. Load shared string table (`xl/sharedStrings.xml`) referenced by `t="s"` cells
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall(f"{main_ns}si"):
                shared_strings.append("".join(t_el.text or "" for t_el in si.iter(f"{main_ns}t")))

        # 2. Resolve ordered `(sheet_name, zip_member_path)` pairs from `workbook.xml` + `.rels`
        sheet_targets: list[tuple[str, str]] = []
        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root:
                rid = rel.attrib.get("Id", "")
                target = rel.attrib.get("Target", "").lstrip("/")
                if target and not target.startswith("xl/"):
                    target = f"xl/{target}"
                if rid and target:
                    rels_map[rid] = target

        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for idx, sheet_el in enumerate(wb_root.findall(f".//{main_ns}sheet"), start=1):
                s_name = sheet_el.attrib.get("name") or f"Sheet{idx}"
                rid = sheet_el.attrib.get(f"{rel_ns}id", "")
                target = rels_map.get(rid) or f"xl/worksheets/sheet{idx}.xml"
                if target in names:
                    sheet_targets.append((s_name, target))

        if not sheet_targets:
            ws_paths = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            sheet_targets = [(os.path.basename(p), p) for p in ws_paths]

        rendered_sheets: list[str] = []
        for s_name, ws_path in sheet_targets:
            ws_root = ET.fromstring(zf.read(ws_path))
            parsed_rows: list[list[str]] = []
            max_cols = 0

            for row_el in ws_root.findall(f".//{main_ns}row"):
                row_cells: dict[int, str] = {}
                for cell_el in row_el.findall(f"{main_ns}c"):
                    ref = cell_el.attrib.get("r", "")
                    col_idx = _col_ref_to_idx(ref) if ref else (max(row_cells.keys(), default=-1) + 1)
                    cell_type = cell_el.attrib.get("t", "")
                    val_str = ""

                    if cell_type == "inlineStr":
                        val_str = "".join(t_el.text or "" for t_el in cell_el.iter(f"{main_ns}t"))
                    else:
                        v_el = cell_el.find(f"{main_ns}v")
                        raw_val = (v_el.text or "") if v_el is not None else ""
                        if cell_type == "s" and raw_val.isdigit():
                            s_idx = int(raw_val)
                            val_str = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else raw_val
                        elif cell_type == "b":
                            val_str = "TRUE" if raw_val == "1" else "FALSE"
                        else:
                            val_str = raw_val

                    cleaned_val = re.sub(r"\s+", " ", val_str).strip().replace("|", "\\|")
                    if cleaned_val:
                        row_cells[col_idx] = cleaned_val

                if row_cells:
                    row_width = max(row_cells.keys()) + 1
                    max_cols = max(max_cols, row_width)
                    parsed_rows.append([row_cells.get(c, "") for c in range(row_width)])

            if not parsed_rows:
                continue

            # Pad ragged trailing cells so every Markdown table row has identical column count
            md_lines: list[str] = [f"#### Sheet: {s_name}"]
            for r_i, r_vals in enumerate(parsed_rows):
                padded = r_vals + [""] * (max_cols - len(r_vals))
                md_lines.append("| " + " | ".join(padded) + " |")
                if r_i == 0:
                    md_lines.append("| " + " | ".join(["---"] * max_cols) + " |")
            rendered_sheets.append("\n".join(md_lines))

        return "\n\n".join(rendered_sheets) if rendered_sheets else f"[Empty XLSX attachment: {filename}]"


# Signature breakdown for _extract_attachment_text:
# - data: Raw decoded bytes of an attachment MIME part.
# - filename: Decoded attachment filename used alongside `mime_type` to dispatch the right parser.
# - mime_type: Lowercase MIME content type string (e.g. `'application/pdf'`).
# - Returns Optional[str]: Extracted Markdown/text for supported document formats, or None for images/binaries.
def _extract_attachment_text(data: bytes, filename: str, mime_type: str) -> Optional[str]:
    """Extract readable Markdown/text from PDF, DOCX, XLSX, and plain/CSV email attachments in memory."""
    if not data or len(data) > MAX_ATTACHMENT_PARSE_BYTES:
        return None

    ct = (mime_type or "").lower()
    ext = os.path.splitext((filename or "").lower())[1]

    # Skip raw images/audio/video binaries (stage them via `save_attachments_dir` for multimodal vision instead)
    if ct.startswith(("image/", "audio/", "video/")):
        return None

    try:
        if ct == "application/pdf" or ext == ".pdf":
            return _extract_pdf_bytes_to_markdown(data, filename or "attachment.pdf")
        if ct == "application/vnd.openxmlformats-officedocument.wordprocessingml.document" or ext == ".docx":
            return _extract_docx_bytes_to_markdown(data, filename or "attachment.docx")
        if ct == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" or ext == ".xlsx":
            return _extract_xlsx_bytes_to_markdown(data, filename or "attachment.xlsx")
        if (
            ct in ("text/plain", "text/csv", "text/tab-separated-values", "application/json", "text/markdown")
            or ext in (".txt", ".csv", ".tsv", ".json", ".md", ".log")
        ):
            return data.decode("utf-8", errors="replace").strip() or None
    except Exception as exc:
        return f"[Attachment text extraction failed for '{filename or '(unnamed)'}': {exc}]"

    return None


# Signature breakdown for _classify_attachment_for_save:
# - filename: Raw decoded filename from the MIME part (may contain path separators or trailing Windows dots).
# - mime_type: Lowercase MIME content type string from the MIME header.
# - size_bytes: Decoded payload byte length.
# - is_inline_media: True for inline/Content-ID image, audio, or video parts.
# - save_filter: `"safe"` (default: safe raster images <= 5 MB + safe docs <= 25 MB) or `"images_only"` (raster images <= 5 MB only).
# - Returns tuple[bool, Optional[str]]: `(allowed_to_save, skipped_reason)`.
def _classify_attachment_for_save(
    filename: str,
    mime_type: str,
    size_bytes: int,
    *,
    is_inline_media: bool = False,
    save_filter: str = "safe",
) -> tuple[bool, Optional[str]]:
    """Enforce code-level MIME, extension, and size-cap policy before staging an email payload to disk."""
    normalized_filter = (save_filter or "safe").strip().lower()
    if normalized_filter not in SAVE_ATTACHMENT_FILTERS:
        allowed_modes = ", ".join(sorted(SAVE_ATTACHMENT_FILTERS))
        raise ValueError(f"Invalid save_attachments_filter '{save_filter}'. Expected one of: {allowed_modes}.")

    if size_bytes <= 0:
        return False, "empty payload"

    ct = (mime_type or "").strip().lower()
    # Strip directory segments and trailing Windows dots/spaces so `invoice.exe.` cannot bypass extension checks
    base_name = (filename or "").replace("\\", "/").split("/")[-1].strip().rstrip(" .")
    ext = os.path.splitext(base_name.lower())[1]

    # 1. Hard blocklist runs FIRST so dangerous extensions/MIMEs are rejected even if paired with spoofed headers
    if ext in _BLOCKED_ATTACHMENT_EXTENSIONS:
        return False, f"blocked dangerous file extension '{ext}'"
    if ct in _BLOCKED_ATTACHMENT_MIMES:
        return False, f"blocked dangerous MIME type '{ct}'"

    # 2. Skip tiny inline tracking beacons and known pixel filenames without polluting `non_text_notice`
    if is_inline_media and ct.startswith("image/") and (
        size_bytes < MIN_INLINE_IMAGE_SAVE_BYTES
        or (base_name and base_name.lower() in _TRACKING_PIXEL_NAMES)
    ):
        return False, f"{_TRACKING_PIXEL_SKIP_PREFIX} (< {MIN_INLINE_IMAGE_SAVE_BYTES // 1024} KB)"

    # 3. Safe raster images (jpeg/png/webp) allowed in both modes, strictly capped at 5 MB
    is_safe_image = ct in _SAFE_RASTER_IMAGE_MIMES and (not ext or ext in _SAFE_RASTER_IMAGE_EXTENSIONS)
    if is_safe_image:
        if size_bytes > MAX_IMAGE_SAVE_BYTES:
            return (
                False,
                f"image exceeds {MAX_IMAGE_SAVE_BYTES // (1024 * 1024)} MB staging cap ({_format_byte_size(size_bytes)})",
            )
        return True, None

    # 4. `images_only` mode refuses all non-image parts and non-allowlisted image subtypes (e.g. GIF/BMP/TIFF)
    if normalized_filter == "images_only":
        if ct.startswith("image/"):
            return False, f"unsupported image type for images_only filter ('{ct}', ext '{ext or 'none'}')"
        return False, f"skipped by images_only filter ({ct or 'unknown'}, ext '{ext or 'none'}')"

    # 5. `safe` mode permits allowlisted archival documents (PDF/DOCX/XLSX/CSV/TXT/etc.) up to 25 MB.
    # Permit `application/octet-stream` ONLY when the filename extension is strictly on the safe document allowlist
    # so mailers omitting a document MIME type still archive safely without opening generic binary staging.
    is_safe_doc = (
        (ct in _SAFE_DOCUMENT_MIMES and (not ext or ext in _SAFE_DOCUMENT_EXTENSIONS))
        or (ct == "application/octet-stream" and ext in _SAFE_DOCUMENT_EXTENSIONS)
    )
    if is_safe_doc:
        if size_bytes > MAX_ATTACHMENT_PARSE_BYTES:
            return (
                False,
                f"document exceeds {MAX_ATTACHMENT_PARSE_BYTES // (1024 * 1024)} MB staging cap ({_format_byte_size(size_bytes)})",
            )
        return True, None

    # 6. Default-deny anything outside both safe allowlists (e.g. unknown binaries, audio/video blobs, `.dat`/`.bin`)
    return False, f"blocked unallowlisted file type ({ct or 'unknown'}, ext '{ext or 'none'}')"


# Signature breakdown:
# - msg: email.message.Message parsed RFC 822 MIME tree.
# - extract_text: When True, extracts text/Markdown from PDF, DOCX, XLSX, and CSV/TXT attachments in-memory.
# - save_dir: Optional directory path; when provided, saves policy-allowed attachments and raster photos to disk.
# - save_filter: `"safe"` (default: safe raster images <= 5 MB + safe docs <= 25 MB) or `"images_only"` (raster images <= 5 MB only).
# - Returns dict with `attachments` (list[dict]), `inline_media` (list[dict]), and `cid_map` (dict[str, dict]).
def _inspect_non_text_parts(
    msg: email_lib.message.Message,
    *,
    extract_text: bool = True,
    save_dir: Optional[str] = None,
    save_filter: str = "safe",
) -> dict[str, Any]:
    """
    Walk the MIME tree and inventory every attachment, inline media part, and unnamed non-text part
    (e.g. PDFs, DOCX, XLSX, images, audio, calendar invites `text/calendar`, forwarded `message/rfc822`),
    optionally extracting document text and staging policy-allowed payloads to `save_dir`.
    """
    attachments: list[dict[str, Any]] = []
    inline_media: list[dict[str, Any]] = []
    cid_map: dict[str, dict[str, Any]] = {}
    part_index = 0

    for part in msg.walk():
        ct = (part.get_content_type() or "").lower()
        if ct.startswith("multipart/"):
            continue

        # Parse disposition safely across malformed headers
        cd = (part.get_content_disposition() or "").lower()
        if not cd and "attachment" in str(part.get("Content-Disposition", "")).lower():
            cd = "attachment"

        raw_filename = part.get_filename()
        filename = _decode_header(raw_filename).strip() if raw_filename else ""
        content_id = (part.get("Content-ID") or "").strip().strip("<>")

        # Skip normal email body text/HTML parts unless explicitly attached or named as a file
        if ct in ("text/plain", "text/html") and cd != "attachment" and not filename:
            continue

        part_index += 1

        # Compute decoded payload bytes; message/rfc822 containers return None from get_payload(decode=True)
        payload = part.get_payload(decode=True)
        if isinstance(payload, (bytes, bytearray)):
            raw_bytes = bytes(payload)
            size_bytes = len(raw_bytes)
        else:
            try:
                raw_bytes = part.as_bytes()
                size_bytes = len(raw_bytes)
            except Exception:
                raw_bytes = b""
                size_bytes = 0

        entry: dict[str, Any] = {
            "filename": filename or "(unnamed)",
            "mime_type": ct,
            "size_bytes": size_bytes,
            "size": _format_byte_size(size_bytes),
            "disposition": cd or ("attachment" if filename else "part"),
        }
        if content_id:
            entry["content_id"] = content_id

        # Inline media (explicit inline, non-attachment, or Content-ID-linked media) goes to `inline_media`
        is_inline_media = ct.startswith(("image/", "audio/", "video/")) and (cd != "attachment" or bool(content_id))

        # Extract readable text/tables from document attachments directly in memory
        if extract_text and not is_inline_media and isinstance(payload, (bytes, bytearray)):
            extracted = _extract_attachment_text(raw_bytes, filename or "(unnamed)", ct)
            if extracted:
                entry["extracted_text"] = extracted

        # Stage only policy-approved payloads to disk when `save_dir` is requested (creating `save_dir` lazily)
        if save_dir and raw_bytes:
            allowed_to_save, skipped_reason = _classify_attachment_for_save(
                filename=filename or "(unnamed)",
                mime_type=ct,
                size_bytes=size_bytes,
                is_inline_media=is_inline_media,
                save_filter=save_filter,
            )
            if allowed_to_save:
                os.makedirs(save_dir, exist_ok=True)
                safe_fname = _sanitize_attachment_filename(filename or "(unnamed)", part_index, ct)
                save_root = os.path.abspath(save_dir)
                dest_path = os.path.abspath(os.path.join(save_root, safe_fname))
                # Defense-in-depth containment check verifying sanitized filename stays inside `save_root`
                if os.path.commonpath([save_root, dest_path]) != save_root:
                    entry["skipped_reason"] = "blocked unsafe resolved destination path"
                else:
                    with open(dest_path, "wb") as f:
                        f.write(raw_bytes)
                    entry["saved_path"] = dest_path
            elif skipped_reason:
                entry["skipped_reason"] = skipped_reason

        # Always index Content-ID references so HTML cid: tags resolve even if a mailer omitted/altered disposition
        if content_id:
            cid_map[content_id.lower()] = entry

        if is_inline_media:
            inline_media.append(entry)
        else:
            attachments.append(entry)

    return {"attachments": attachments, "inline_media": inline_media, "cid_map": cid_map}


def _build_non_text_notice(
    attachments: list[dict[str, Any]],
    inline_media: list[dict[str, Any]],
    html_media: dict[str, Any],
) -> str:
    """
    Build a concise, high-signal notice whenever an email contains attachments, inline/external images,
    calendar invites, forwarded messages, or embedded HTML media; returns '' for pure text emails.
    """
    ext_imgs = html_media.get("external_images", [])
    data_imgs = html_media.get("data_uri_images", [])
    emb_media = html_media.get("embedded_media", [])

    if not attachments and not inline_media and not ext_imgs and not data_imgs and not emb_media:
        return ""

    clauses: list[str] = []

    if attachments:
        # Highlight special non-plain-text MIME payloads (calendar invites, forwarded RFC822 messages)
        # and surface code-level staging blocks/skips (e.g. blocked dangerous extensions or >5 MB images).
        labels = []
        for att in attachments:
            tag = ""
            if att["mime_type"] == "text/calendar":
                tag = "calendar invite: "
            elif att["mime_type"] == "message/rfc822":
                tag = "forwarded email: "
            label = f"{tag}{att['filename']} ({att['mime_type']}, {att['size']})"
            skipped_reason = str(att.get("skipped_reason") or "").strip()
            if skipped_reason and not skipped_reason.startswith(_TRACKING_PIXEL_SKIP_PREFIX):
                label += f" [not saved: {skipped_reason}]"
            labels.append(label)
        clauses.append(f"{len(attachments)} attachment(s): {', '.join(labels)}")

    if inline_media:
        media_labels = []
        for m in inline_media:
            label = f"{m['filename']} ({m['mime_type']}, {m['size']})"
            skipped_reason = str(m.get("skipped_reason") or "").strip()
            if skipped_reason and not skipped_reason.startswith(_TRACKING_PIXEL_SKIP_PREFIX):
                label += f" [not saved: {skipped_reason}]"
            media_labels.append(label)
        clauses.append(f"{len(inline_media)} inline media part(s): {', '.join(media_labels)}")

    html_img_count = len(ext_imgs) + len(data_imgs)
    if html_img_count:
        with_alt = sum(1 for img in (ext_imgs + data_imgs) if img.get("alt"))
        alt_note = f" ({with_alt} with alt text)" if with_alt else " (no alt text)"
        clauses.append(f"{html_img_count} HTML image(s){alt_note}")

    if emb_media:
        kinds = ", ".join(sorted({m["kind"] for m in emb_media}))
        clauses.append(f"{len(emb_media)} embedded HTML media ({kinds})")

    return (
        "Email contains non-plain-text content — "
        + "; ".join(clauses)
        + ". Binary/visual contents are not extracted or visually inspected by this tool."
    )


def _header_map(payload: dict[str, Any]) -> dict[str, str]:
    """Flatten Gmail's [{'name': 'From', 'value': '...'}] header list into a {'from': '...'} dict."""
    # Dict comprehension; lowercase keys because header names are case-insensitive per RFC 5322
    return {h["name"].lower(): h["value"] for h in payload.get("headers", [])}


def _internal_date_iso(internal_date_ms: Optional[str]) -> str:
    """Convert Gmail's internalDate (epoch milliseconds as a string) into a local ISO-8601 timestamp."""
    if not internal_date_ms:
        return ""
    # / 1000: ms -> seconds; .astimezone() attaches the machine's local tz (e.g. -04:00)
    return datetime.fromtimestamp(int(internal_date_ms) / 1000).astimezone().isoformat(timespec="seconds")


def _summarize(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a messages.get(format='metadata') resource into Nexus's lightweight summary shape."""
    headers = _header_map(raw.get("payload", {}))
    return {
        "id": raw.get("id"),
        "thread_id": raw.get("threadId"),
        "date": _internal_date_iso(raw.get("internalDate")),
        "sender": headers.get("from", "(Unknown)"),
        "to": headers.get("to", ""),
        "cc": headers.get("cc", ""),
        "subject": headers.get("subject", "(No Subject)"),
        "snippet": html.unescape(raw.get("snippet", "")),  # Gmail returns snippets HTML-escaped (&#39; etc.)
        "labels": raw.get("labelIds", []),
    }


# ── Service ───────────────────────────────────────────────────────────────────
def get_gmail_service(account: str = "default") -> Resource:
    """
    Authenticate and build the Gmail API v1 Resource client for a specific account.

    // account: str specifying which concrete account token cache to load/refresh (e.g. 'default', 'work').
    // Returns: googleapiclient.discovery.Resource authorized service client instance with bounded HTTP timeouts.
    """
    if _is_reserved_account_alias(account):
        raise ValueError(
            "get_gmail_service() requires a concrete account alias or email, not 'all'."
        )
    token_file = get_token_filename(account)
    # 1. Retrieve or refresh credentials headlessly (never launch surprise browser OAuth during API/agent calls)
    creds = get_google_credentials(
        scopes=GMAIL_SCOPES,
        secrets_dir=SECRETS_DIR,
        token_filename=token_file,
        allow_interactive=False,
        auth_hint=f"Run `.venv\\Scripts\\python.exe -m nexus.shared_tools.gmail_engine --auth {account}` in a terminal.",
    )
    # 2. Bind AuthorizedHttp with a 30s socket timeout so stalled Gmail TCP calls fail cleanly instead of hanging
    auth_http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=DEFAULT_HTTP_TIMEOUT_SECONDS))
    return build("gmail", "v1", http=auth_http, cache_discovery=False)


# ── Read Operations ───────────────────────────────────────────────────────────

# Helper building the effective Gmail `q` string from an optional user query and `include_archived` flag.
# - query: str = "" optional Gmail search syntax; empty returns recent mail matching the archive scope.
# - include_archived: bool = False scopes to `in:inbox` (all inbox emails regardless of labels) unless
#   the caller already specified an `in:` operator; True searches all mail including archived messages.
# - Returns: str ready for `users.messages.list(q=...)` (or "" for an unfiltered all-mail sweep).
def _build_effective_query(query: str = "", include_archived: bool = False) -> str:
    """Apply `in:inbox` by default (unless `include_archived=True` or caller already gave an `in:` scope)."""
    cleaned = (query or "").strip()
    if include_archived:
        return cleaned
    if not cleaned:
        return "in:inbox"
    if "in:" in cleaned.lower():
        return cleaned
    # Parenthesize `cleaned` so embedded `OR` clauses still require `in:inbox`
    return f"in:inbox ({cleaned})"


# Signature breakdown for list_messages:
# - query: str = "" searches all matching emails without label filtering (empty sweeps all of `in:inbox`).
# - max_results: int = 10 caps returned summaries (clamped 1-100 by Gmail API constraints).
# - account: str = "default" targets a concrete account alias/email or "all" to merge across connected accounts.
# - service: Optional[Resource] reuses an existing authenticated Gmail v1 Discovery client when provided.
# - include_archived: bool = False excludes archived (non-inbox) mail by default via `in:inbox`; set True for all mail.
def list_messages(
    query: str = "",
    max_results: int = 10,
    account: str = "default",
    service: Optional[Resource] = None,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    """
    Search messages with native Gmail query syntax and return lightweight summaries (newest first).

    // query: Optional Gmail search string (e.g. 'from:openai.com', 'subject:interview newer_than:30d', or '').
    // max_results: Max messages to return (clamped 1–100).
    // account: Target account alias ('default', 'work', etc.) or 'all' to aggregate across accounts.
    // service: Optional pre-built client (reuse across calls to skip re-auth).
    // include_archived: When False (default), restricts results to `in:inbox` (all inbox mail regardless of labels).
    //                   Pass True to search all mail including archived messages.

    Returns:
        list[dict]: Summaries with id, account, thread_id, date, sender, to, subject, snippet, labels.
    """
    # Multi-account aggregation branch: query all discovered concrete accounts and merge results
    if account.lower() == "all" and service is None:
        available = [acc for acc in list_available_accounts() if not _is_reserved_account_alias(acc)]
        if not available:
            available = ["default"]

        combined: list[dict[str, Any]] = []
        errors: list[str] = []
        for acc in available:
            try:
                acc_msgs = list_messages(
                    query=query,
                    max_results=max_results,
                    account=acc,
                    include_archived=include_archived,
                )
                combined.extend(acc_msgs)
            except RecursionError:
                raise
            except Exception as e:
                errors.append(f"{acc}: {e}")
                print(f"[Nexus] Warning: failed to fetch messages for account '{acc}': {e}", file=sys.stderr)

        # Surface an error when every configured account failed so callers don't mistake total failure for 0 emails
        if not combined and errors and len(errors) == len(available):
            raise RuntimeError(f"Gmail list_messages failed across all accounts: {'; '.join(errors)}")

        # Deduplicate messages across accounts by Gmail `id` so aliased tokens never emit duplicate
        # entries or consume `max_results` budget twice; prefer concrete email addresses over aliases.
        deduped_by_id: dict[str, dict[str, Any]] = {}
        ordered_msgs: list[dict[str, Any]] = []
        for msg in combined:
            msg_id = msg.get("id")
            if not msg_id:
                ordered_msgs.append(msg)
                continue
            existing = deduped_by_id.get(msg_id)
            if existing is None:
                deduped_by_id[msg_id] = msg
                ordered_msgs.append(msg)
            elif "@" not in str(existing.get("account", "")) and "@" in str(msg.get("account", "")):
                # Upgrade placeholder alias (e.g. 'default') in place when a later entry has a verified email
                existing["account"] = msg["account"]

        # Sort deduplicated results descending by ISO date string (newest first)
        ordered_msgs.sort(key=lambda m: m.get("date", ""), reverse=True)
        return ordered_msgs[:max_results]

    service = service or get_gmail_service(account=account)
    token_file = get_token_filename(account)
    display_acc = resolve_account_display_name(account, token_file)
    max_results = max(1, min(max_results, 100))
    effective_query = _build_effective_query(query=query, include_archived=include_archived)

    # Omit `q` when `effective_query` is empty (unfiltered all-mail sweep) so Gmail returns all non-spam/trash mail
    list_kwargs: dict[str, Any] = {"userId": USER_ID, "maxResults": max_results}
    if effective_query:
        list_kwargs["q"] = effective_query

    # Step 1: messages.list returns ONLY {id, threadId} stubs, never headers
    resp = service.users().messages().list(**list_kwargs).execute()
    stubs = resp.get("messages", [])
    if not stubs:
        return []

    # Step 2: hydrate headers for every stub in ONE HTTP round-trip via a batch request (avoids N+1 calls)
    results_by_id: dict[str, dict[str, Any]] = {}

    def _on_response(request_id: str, response: dict, exception: Exception | None) -> None:
        # Batch callback signature fixed by googleapiclient: (request_id, response, exception)
        if exception is None and response:
            item = _summarize(response)
            item["account"] = display_acc
            results_by_id[response["id"]] = item

    batch = service.new_batch_http_request(callback=_on_response)
    for stub in stubs:
        batch.add(
            service.users().messages().get(
                userId=USER_ID,
                id=stub["id"],
                format="metadata",  # headers + snippet only; skips body bytes
                metadataHeaders=["From", "To", "Cc", "Subject", "Date"],
            )
        )
    batch.execute()

    # Preserve Gmail's original (newest-first) ordering; batch responses may arrive out of order
    return [results_by_id[s["id"]] for s in stubs if s["id"] in results_by_id]


def get_message(
    message_id: str,
    account: str = "default",
    service: Optional[Resource] = None,
    *,
    extract_attachments: bool = True,
    save_attachments_dir: Optional[str] = None,
    save_attachments_filter: str = "safe",
) -> dict[str, Any]:
    """
    Fetch a full message and convert its body into clean markdown.

    // message_id: Gmail message ID (hex string from list_messages, e.g. '18f2a9c3d4e5b6a7').
    // account: Account email or alias owning this message (or 'all' to probe all configured accounts).
    // service: Optional pre-built Resource client.
    // extract_attachments: Extract text/Markdown from PDF, DOCX, XLSX, and CSV/TXT attachments in-memory.
    // save_attachments_dir: Optional root directory; stages policy-allowed attachments/photos under `<dir>/<message_id>/`.
    // save_attachments_filter: `"safe"` (default: raster images <= 5 MB + safe docs <= 25 MB) or `"images_only"` (raster images <= 5 MB only).

    Returns:
        dict: id, account, thread_id, date, sender, to, cc, subject, labels, attachments, body (markdown).
    """
    if service is None:
        if account.lower() == "all":
            # Probe each configured concrete account until the message is found
            available = [acc for acc in list_available_accounts() if not _is_reserved_account_alias(acc)] or ["default"]
            last_exc = None
            for acc in available:
                try:
                    svc = get_gmail_service(account=acc)
                    return get_message(
                        message_id,
                        account=acc,
                        service=svc,
                        extract_attachments=extract_attachments,
                        save_attachments_dir=save_attachments_dir,
                        save_attachments_filter=save_attachments_filter,
                    )
                except Exception as exc:
                    last_exc = exc
            if last_exc:
                raise last_exc
        else:
            service = get_gmail_service(account=account)

    token_file = get_token_filename(account)
    display_acc = resolve_account_display_name(account, token_file)

    # format='raw' returns the entire RFC 822 message as base64url, so stdlib `email` can parse any MIME tree
    raw = service.users().messages().get(userId=USER_ID, id=message_id, format="raw").execute()
    msg = email_lib.message_from_bytes(base64.urlsafe_b64decode(raw["raw"]))

    # Scope staged attachment files to a per-message directory so filenames across emails never overwrite
    msg_save_dir: Optional[str] = None
    if save_attachments_dir:
        safe_msg_id = re.sub(r"[^\w.\-]+", "_", str(raw.get("id") or message_id)).strip(".") or "msg"
        msg_save_dir = os.path.join(save_attachments_dir, safe_msg_id)

    # Inventory non-text MIME parts first so cid: images in HTML resolve against filename/type/size metadata
    mime_parts = _inspect_non_text_parts(
        msg,
        extract_text=extract_attachments,
        save_dir=msg_save_dir,
        save_filter=save_attachments_filter,
    )
    body, html_media = _extract_body_and_media(msg, cid_map=mime_parts["cid_map"])
    non_text_notice = _build_non_text_notice(
        attachments=mime_parts["attachments"],
        inline_media=mime_parts["inline_media"],
        html_media=html_media,
    )
    if body == "(No readable body found)" and non_text_notice:
        body = "(No plain-text body; email contains non-text content — see non_text_notice / attachments)"

    return {
        "id": raw.get("id"),
        "account": display_acc,
        "thread_id": raw.get("threadId"),
        "date": _internal_date_iso(raw.get("internalDate")),
        "sender": _decode_header(msg.get("From", "(Unknown)")),
        "to": _decode_header(msg.get("To", "")),
        "cc": _decode_header(msg.get("Cc", "")),
        "subject": _decode_header(msg.get("Subject", "(No Subject)")),
        "message_id_header": msg.get("Message-ID", ""),  # RFC 5322 ID; needed for reply threading
        "labels": raw.get("labelIds", []),
        "attachments": mime_parts["attachments"],
        "inline_media": mime_parts["inline_media"],
        "has_non_text_content": bool(non_text_notice),
        "non_text_notice": non_text_notice,
        "body": body,
    }


def get_thread(
    thread_id: str,
    account: str = "default",
    service: Optional[Resource] = None,
    *,
    extract_attachments: bool = True,
    save_attachments_dir: Optional[str] = None,
    save_attachments_filter: str = "safe",
) -> list[dict[str, Any]]:
    """
    Fetch every message in a conversation thread (oldest first), each with a markdown body.

    // thread_id: Gmail thread ID (the 'thread_id' field from list_messages/get_message).
    // account: Account email or alias owning this thread (or 'all' to probe configured accounts).
    // service: Optional pre-built Resource client.
    // extract_attachments: Extract text/Markdown from PDF, DOCX, XLSX, and CSV/TXT attachments in-memory.
    // save_attachments_dir: Optional root directory for staging policy-allowed attachments/photos under `<dir>/<message_id>/`.
    // save_attachments_filter: `"safe"` (default) or `"images_only"`.
    """
    if service is None:
        if account.lower() == "all":
            available = [acc for acc in list_available_accounts() if not _is_reserved_account_alias(acc)] or ["default"]
            last_exc = None
            for acc in available:
                try:
                    svc = get_gmail_service(account=acc)
                    return get_thread(
                        thread_id,
                        account=acc,
                        service=svc,
                        extract_attachments=extract_attachments,
                        save_attachments_dir=save_attachments_dir,
                        save_attachments_filter=save_attachments_filter,
                    )
                except Exception as exc:
                    last_exc = exc
            if last_exc:
                raise last_exc
        else:
            service = get_gmail_service(account=account)

    # threads.get has no 'raw' format, so grab IDs cheaply ('minimal') then reuse get_message's MIME parser
    thread = service.users().threads().get(userId=USER_ID, id=thread_id, format="minimal").execute()
    return [
        get_message(
            m["id"],
            account=account,
            service=service,
            extract_attachments=extract_attachments,
            save_attachments_dir=save_attachments_dir,
            save_attachments_filter=save_attachments_filter,
        )
        for m in thread.get("messages", [])
    ]


def save_message_attachments(
    message_id: str,
    account: str = "default",
    output_dir: Optional[str] = None,
    service: Optional[Resource] = None,
    *,
    save_attachments_filter: str = "safe",
) -> dict[str, Any]:
    """Convenience helper to stage policy-allowed attachments and inline raster media for `message_id` onto disk."""
    return get_message(
        message_id,
        account=account,
        service=service,
        extract_attachments=True,
        save_attachments_dir=output_dir or ATTACHMENT_CACHE_DIR,
        save_attachments_filter=save_attachments_filter,
    )


def list_labels(
    account: str = "default",
    service: Optional[Resource] = None,
) -> list[dict[str, str]]:
    """Return all labels as [{'id': 'Label_12', 'name': 'Jobs', 'type': 'user'}, ...]; supports account='all'."""
    if account.lower() == "all" and service is None:
        available = [acc for acc in list_available_accounts() if not _is_reserved_account_alias(acc)] or ["default"]
        combined_labels: list[dict[str, str]] = []
        errors: list[str] = []
        for acc in available:
            try:
                acc_labels = list_labels(account=acc)
                token_file = get_token_filename(acc)
                display_acc = resolve_account_display_name(acc, token_file)
                for lbl in acc_labels:
                    lbl["account"] = display_acc
                combined_labels.extend(acc_labels)
            except RecursionError:
                raise
            except Exception as exc:
                errors.append(f"{acc}: {exc}")
                print(f"[Nexus] Warning: failed to list labels for account '{acc}': {exc}", file=sys.stderr)
        if not combined_labels and errors and len(errors) == len(available):
            raise RuntimeError(f"Gmail list_labels failed across all accounts: {'; '.join(errors)}")
        return combined_labels

    service = service or get_gmail_service(account=account)
    labels = service.users().labels().list(userId=USER_ID).execute().get("labels", [])
    return [{"id": l["id"], "name": l["name"], "type": l.get("type", "")} for l in labels]


# Signature breakdown:
# - account: str = "default" targets a concrete account alias/email or "all" to aggregate across accounts.
# - service: Optional[Resource] reuses an existing authenticated Gmail Discovery client when provided.
# - Returns list[dict[str, Any]]: verified and pending Gmail "Send mail as" aliases per mailbox.
def list_send_as_aliases(
    account: str = "default",
    service: Optional[Resource] = None,
) -> list[dict[str, Any]]:
    """Return configured Gmail 'Send mail as' aliases for one account or across all accounts."""
    if account.lower() == "all" and service is None:
        available = [acc for acc in list_available_accounts() if not _is_reserved_account_alias(acc)] or ["default"]
        combined_aliases: list[dict[str, Any]] = []
        errors: list[str] = []
        for acc in available:
            try:
                combined_aliases.extend(list_send_as_aliases(account=acc))
            except RecursionError:
                raise
            except Exception as exc:
                errors.append(f"{acc}: {exc}")
                print(f"[Nexus] Warning: failed to list send-as aliases for account '{acc}': {exc}", file=sys.stderr)
        if not combined_aliases and errors and len(errors) == len(available):
            raise RuntimeError(f"Gmail list_send_as_aliases failed across all accounts: {'; '.join(errors)}")
        return combined_aliases

    service = service or get_gmail_service(account=account)
    token_file = get_token_filename(account)
    display_acc = resolve_account_display_name(account, token_file)
    raw_aliases = service.users().settings().sendAs().list(userId=USER_ID).execute().get("sendAs", [])
    aliases: list[dict[str, Any]] = []
    for item in raw_aliases:
        is_primary = bool(item.get("isPrimary", False))
        # Gmail leaves verificationStatus unset on the primary mailbox address itself
        verification = item.get("verificationStatus") or ("accepted" if is_primary else "")
        aliases.append({
            "account": display_acc,
            "send_as_email": item.get("sendAsEmail", ""),
            "display_name": item.get("displayName", ""),
            "reply_to_address": item.get("replyToAddress", ""),
            "is_default": bool(item.get("isDefault", False)),
            "is_primary": is_primary,
            "treat_as_alias": bool(item.get("treatAsAlias", False)),
            "verification_status": verification,
        })
    return aliases


# ── Write Operations (HITL: confirm with the user before calling) ─────────────
def _resolve_label_ids(
    names: list[str],
    service: Resource,
    account: str = "default",
) -> list[str]:
    """Map human label names ('Jobs', 'UNREAD') to Gmail label IDs ('Label_12', 'UNREAD')."""
    lookup = {l["name"].lower(): l["id"] for l in list_labels(account=account, service=service)}
    resolved: list[str] = []
    for name in names:
        label_id = lookup.get(name.lower())
        if not label_id:
            raise ValueError(f"Unknown Gmail label: '{name}'. Run --labels to see valid names.")
        resolved.append(label_id)
    return resolved


def modify_labels(
    message_id: str,
    add: Optional[list[str]] = None,
    remove: Optional[list[str]] = None,
    account: str = "default",
    service: Optional[Resource] = None,
) -> list[str]:
    """
    Add/remove labels on a message by label NAME. System labels work too
    (e.g. remove=['INBOX'] archives, remove=['UNREAD'] marks read, add=['STARRED'] stars).

    Returns:
        list[str]: The message's label IDs after modification.
    """
    service = service or get_gmail_service(account=account)
    body = {
        "addLabelIds": _resolve_label_ids(add or [], service=service, account=account),
        "removeLabelIds": _resolve_label_ids(remove or [], service=service, account=account),
    }
    res = service.users().messages().modify(userId=USER_ID, id=message_id, body=body).execute()
    return res.get("labelIds", [])


def archive_message(
    message_id: str,
    account: str = "default",
    service: Optional[Resource] = None,
) -> list[str]:
    """Archive = remove the INBOX label (message stays searchable under All Mail)."""
    return modify_labels(message_id, remove=["INBOX"], account=account, service=service)


def mark_read(
    message_id: str,
    account: str = "default",
    service: Optional[Resource] = None,
) -> list[str]:
    """Mark as read = remove the UNREAD system label."""
    return modify_labels(message_id, remove=["UNREAD"], account=account, service=service)


def trash_message(
    message_id: str,
    account: str = "default",
    service: Optional[Resource] = None,
) -> bool:
    """Move a message to Trash (Gmail auto-purges after 30 days; recoverable until then)."""
    service = service or get_gmail_service(account=account)
    service.users().messages().trash(userId=USER_ID, id=message_id).execute()
    return True


def _is_verified_send_as(alias_entry: dict[str, Any]) -> bool:
    """Return True if a Gmail Send-As entry is primary or has accepted verification."""
    return bool(
        alias_entry.get("is_primary")
        or str(alias_entry.get("verification_status", "")).strip().lower() == "accepted"
    )


def _format_send_as_from_header(
    caller_display_name: str,
    alias_entry: dict[str, Any],
) -> str:
    """Format an RFC 5322 From header from caller override or Gmail's configured Send-As displayName."""
    send_as_email = str(alias_entry.get("send_as_email", "")).strip()
    chosen_name = (caller_display_name or alias_entry.get("display_name") or "").strip()
    return formataddr((chosen_name, send_as_email)) if chosen_name else send_as_email


# Signature breakdown:
# - send_as: str email or `"Display Name <email>"` requested as the draft's `From:` identity.
# - account: str target mailbox alias or `"all"` to search every configured mailbox for the alias.
# - service: Optional[Resource] existing authenticated Gmail client (when already bound to a concrete account).
# - Returns tuple[str, str, Resource]: (resolved_account, formatted_from_header, authenticated_service).
def _resolve_send_as_header(
    send_as: str,
    account: str,
    service: Optional[Resource] = None,
) -> tuple[str, str, Resource]:
    """Validate `send_as` against verified Gmail Send-As aliases and return `(account, from_header, service)`."""
    caller_name, target_email = parseaddr((send_as or "").strip())
    target_email = target_email.strip().lower()
    if "@" not in target_email:
        raise ValueError(f"Invalid send_as address '{send_as}'. Expected an email like 'name@domain.com'.")

    # When account='all' (and no pre-bound service was given), probe configured accounts to locate the owning mailbox
    if account.lower() == "all" and service is None:
        available = [acc for acc in list_available_accounts() if not _is_reserved_account_alias(acc)] or ["default"]
        all_verified: list[str] = []
        pending_account: Optional[str] = None
        for acc in available:
            svc = get_gmail_service(account=acc)
            aliases = list_send_as_aliases(account=acc, service=svc)
            for entry in aliases:
                entry_email = str(entry.get("send_as_email", "")).strip()
                if _is_verified_send_as(entry) and entry_email:
                    all_verified.append(f"{entry_email} ({acc})")
                if entry_email.lower() == target_email:
                    if not _is_verified_send_as(entry):
                        pending_account = f"{acc} (status={entry.get('verification_status') or 'unverified'})"
                        continue
                    return acc, _format_send_as_from_header(caller_name, entry), svc
        if pending_account:
            raise ValueError(
                f"Send-As alias '{target_email}' exists on account '{pending_account}' but is not verified in Gmail."
            )
        verified_hint = ", ".join(all_verified) if all_verified else "(none found)"
        raise ValueError(
            f"Send-As alias '{target_email}' was not found on any configured Gmail account. "
            f"Verified aliases: {verified_hint}"
        )

    service = service or get_gmail_service(account=account)
    aliases = list_send_as_aliases(account=account, service=service)
    verified_emails = [str(e.get("send_as_email", "")).strip() for e in aliases if _is_verified_send_as(e)]
    for entry in aliases:
        if str(entry.get("send_as_email", "")).strip().lower() == target_email:
            if not _is_verified_send_as(entry):
                raise ValueError(
                    f"Send-As alias '{target_email}' on account '{account}' is not verified "
                    f"(status='{entry.get('verification_status') or 'unverified'}')."
                )
            return account, _format_send_as_from_header(caller_name, entry), service

    verified_hint = ", ".join(verified_emails) if verified_emails else "(none)"
    raise ValueError(
        f"Send-As alias '{target_email}' is not configured on account '{account}'. "
        f"Verified aliases for '{account}': {verified_hint}. "
        f"Run `--list-send-as --account all` to inspect all mailboxes."
    )


def create_draft(
    to: str,
    subject: str,
    body: str,
    reply_to_message_id: Optional[str] = None,
    account: str = "default",
    service: Optional[Resource] = None,
    send_as: Optional[str] = None,
    attachments: Optional[list[str]] = None,
) -> dict[str, Any]:
    """
    Create a Gmail draft (never sends). The user reviews and hits Send in Gmail.

    Args:
        to: Recipient address(es), comma-separated.
        subject: Subject line ('Re: ' is auto-prefixed for replies if missing).
        body: Plain-text body.
        reply_to_message_id: Optional Gmail message ID to reply to; threads the draft into that conversation.
        account: Account email or alias from which to draft (or 'all' when paired with `send_as`).
        service: Optional pre-built Resource client.
        send_as: Optional verified Gmail 'Send mail as' email (or 'Display Name <email>') for the From header.
        attachments: Optional list of local file paths to attach as MIME parts (total raw size <= 25 MB).

    Returns:
        dict: account, draft_id, message_id, thread_id (plus send_as and attachments metadata when specified).
    """
    formatted_from = ""
    if send_as and send_as.strip():
        account, formatted_from, service = _resolve_send_as_header(
            send_as=send_as,
            account=account,
            service=service,
        )
    else:
        if _is_reserved_account_alias(account) and service is None:
            raise ValueError(
                "create_draft() requires a concrete account or a `send_as` address (cannot draft to 'all' without `send_as`)."
            )
        service = service or get_gmail_service(account=account)

    token_file = get_token_filename(account)
    display_acc = resolve_account_display_name(account, token_file)

    mime = EmailMessage()  # Modern stdlib MIME builder (handles UTF-8 headers/body encoding for us)
    if formatted_from:
        mime["From"] = formatted_from
    mime["To"] = to
    mime.set_content(body)

    # Validate and attach any requested local files as RFC-compliant MIME parts (enforcing Gmail's 25 MB cap).
    attached_meta: list[dict[str, Any]] = []
    if attachments:
        total_bytes = 0
        for raw_path in attachments:
            if not raw_path or not str(raw_path).strip():
                continue
            path_str = os.path.expanduser(str(raw_path).strip())
            if not os.path.exists(path_str):
                raise FileNotFoundError(f"Draft attachment not found: {path_str}")
            if not os.path.isfile(path_str):
                raise ValueError(f"Draft attachment path is not a regular file: {path_str}")
            file_size = os.path.getsize(path_str)
            total_bytes += file_size
            if total_bytes > MAX_DRAFT_ATTACHMENTS_BYTES:
                raise ValueError(
                    f"Total draft attachment size ({_format_byte_size(total_bytes)}) exceeds "
                    f"Gmail's {_format_byte_size(MAX_DRAFT_ATTACHMENTS_BYTES)} limit."
                )
            guessed_mime, _ = mimetypes.guess_type(path_str)
            mime_type = guessed_mime or "application/octet-stream"
            maintype, subtype = mime_type.split("/", 1)
            filename = os.path.basename(path_str)
            with open(path_str, "rb") as fh:
                payload = fh.read()
            mime.add_attachment(payload, maintype=maintype, subtype=subtype, filename=filename)
            attached_meta.append(
                {
                    "filename": filename,
                    "mime_type": mime_type,
                    "size_bytes": len(payload),
                    "size": _format_byte_size(len(payload)),
                }
            )

    thread_id: Optional[str] = None
    if reply_to_message_id:
        # Reply threading needs BOTH Gmail's threadId AND RFC 5322 In-Reply-To/References headers
        original = get_message(reply_to_message_id, account=account, service=service)
        thread_id = original["thread_id"]
        if original["message_id_header"]:
            mime["In-Reply-To"] = original["message_id_header"]
            mime["References"] = original["message_id_header"]
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject or original['subject']}"
    mime["Subject"] = subject

    # Gmail expects the full RFC 822 bytes as base64url text in the 'raw' field
    message_body: dict[str, Any] = {"raw": base64.urlsafe_b64encode(mime.as_bytes()).decode()}
    if thread_id:
        message_body["threadId"] = thread_id

    draft = service.users().drafts().create(userId=USER_ID, body={"message": message_body}).execute()
    result: dict[str, Any] = {
        "account": display_acc,
        "draft_id": draft.get("id"),
        "message_id": draft.get("message", {}).get("id"),
        "thread_id": draft.get("message", {}).get("threadId"),
    }
    if formatted_from:
        result["send_as"] = formatted_from
    if attached_meta:
        result["attachments"] = attached_meta
    return result


# Inline CSS rules keyed by lowercase HTML tag name.
# Email clients (especially Gmail Web and mobile) strip `<style>` blocks or class selectors,
# so injecting explicit inline `style="..."` attributes guarantees consistent table/link formatting.
_EMAIL_INLINE_STYLES: dict[str, str] = {
    "h1": "margin:0 0 12px 0;font-size:20px;line-height:1.3;color:#111827;",
    "h2": "margin:20px 0 10px 0;font-size:16px;line-height:1.35;color:#111827;border-bottom:1px solid #e5e7eb;padding-bottom:4px;",
    "h3": "margin:16px 0 8px 0;font-size:14px;line-height:1.4;color:#1f2937;",
    "p": "margin:0 0 12px 0;line-height:1.55;color:#1f2937;",
    "ul": "margin:0 0 12px 0;padding-left:20px;color:#1f2937;",
    "ol": "margin:0 0 12px 0;padding-left:20px;color:#1f2937;",
    "li": "margin:0 0 5px 0;line-height:1.5;",
    "blockquote": "margin:12px 0;padding:10px 14px;border-left:4px solid #2563eb;background-color:#f8fafc;color:#1e293b;",
    "code": "font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px;background-color:#f3f4f6;padding:1px 5px;border-radius:3px;",
    "hr": "border:none;border-top:1px solid #e5e7eb;margin:16px 0;",
    "a": "color:#2563eb;text-decoration:underline;font-weight:500;",
    "table": "width:100%;border-collapse:collapse;margin:14px 0;font-size:13px;line-height:1.45;",
    "thead": "background-color:#111827;",
    "th": "padding:9px 10px;text-align:left;font-weight:600;color:#ffffff;background-color:#111827;border:1px solid #1f2937;",
    "td": "padding:8px 10px;text-align:left;vertical-align:top;color:#1f2937;border:1px solid #e5e7eb;",
}

# Precompiled regex matching HTML opening tags (`<tag ...>`) to inject inline styles without an external DOM library
_EMAIL_TAG_RE = re.compile(r"<(h1|h2|h3|p|ul|ol|li|blockquote|code|hr|a|table|thead|th|td)(\b[^>]*)>", re.IGNORECASE)


# Signature breakdown:
# - markdown_text: str Markdown source (GFM tables, headings, lists, blockquotes, links).
# - title: Optional str used as `<title>` metadata inside the HTML `<head>` shell.
# - Returns str: Self-contained responsive HTML email document with inline styles and escaped raw HTML.
def render_markdown_email_html(markdown_text: str, title: str = "") -> str:
    """Render Markdown (including GFM tables) to a Gmail-safe HTML document with inline CSS."""
    from markdown_it import MarkdownIt

    # `html=False` escapes raw `<script>` / HTML blocks in Markdown so untrusted text cannot inject markup
    md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable(["table", "strikethrough"])
    body_html = md.render(markdown_text or "")

    # Track alternating `<tr>` striping inside `<tbody>` while skipping header rows inside `<thead>`
    def _inject_inline_styles(fragment: str) -> str:
        def _replace_tag(match: re.Match[str]) -> str:
            tag = match.group(1).lower()
            attrs = match.group(2) or ""
            style = _EMAIL_INLINE_STYLES.get(tag, "")
            if not style:
                return match.group(0)
            # Avoid duplicating `style=` if markdown-it ever emits one on a tag
            if 'style="' in attrs.lower():
                return match.group(0)
            return f'<{tag}{attrs} style="{style}">'

        styled = _EMAIL_TAG_RE.sub(_replace_tag, fragment)
        # Apply subtle zebra background striping to `<tbody>` rows (`<tr>`) for easier table scanning on desktop/mobile
        in_tbody = False
        row_idx = 0
        out_parts: list[str] = []
        for token in re.split(r"(</?tbody\b[^>]*>|<tr\b[^>]*>)", styled, flags=re.IGNORECASE):
            lower = token.lower()
            if lower.startswith("<tbody"):
                in_tbody = True
                row_idx = 0
            elif lower.startswith("</tbody"):
                in_tbody = False
            elif lower.startswith("<tr") and in_tbody:
                bg = "#ffffff" if row_idx % 2 == 0 else "#f9fafb"
                row_idx += 1
                if 'style="' not in lower:
                    token = f'<tr{token[3:-1]} style="background-color:{bg};">'
            out_parts.append(token)
        return "".join(out_parts)

    styled_body = _inject_inline_styles(body_html)
    escaped_title = html.escape(title or "Nexus Digest", quote=True)
    return (
        "<!DOCTYPE html>"
        "<html><head><meta charset=\"utf-8\">"
        f"<title>{escaped_title}</title>"
        "</head>"
        "<body style=\"margin:0;padding:16px;background-color:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#111827;\">"
        "<div style=\"max-width:860px;margin:0 auto;background-color:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:22px 24px;\">"
        f"{styled_body}"
        "</div></body></html>"
    )


# Signature breakdown:
# - subject: str email subject line.
# - body: str Markdown (or plain-text) content; always sent as the `text/plain` MIME fallback part.
# - account: str target account alias (must resolve to the primary `"default"` token file; secondary accounts are rejected).
# - service: Optional[Resource] pre-authenticated Gmail v1 client (reused in tests or callers).
# - html_body: Optional[str] explicit pre-rendered HTML body override (skips `render_markdown_email_html` when provided).
# - render_markdown: bool = True automatically renders `body` into Gmail-safe HTML when `html_body` is omitted.
# - Returns dict[str, Any]: `{account, to, subject, message_id, thread_id, label_ids, format}`.
def send_self_email(
    subject: str,
    body: str,
    account: str = "default",
    service: Optional[Resource] = None,
    html_body: Optional[str] = None,
    render_markdown: bool = True,
) -> dict[str, Any]:
    """Send an email strictly to the primary authenticated self mailbox (third-party recipients disallowed by design)."""
    # Guard 1: Reject multi-account selector `'all'` so self-sends are always anchored to one concrete primary mailbox
    if _is_reserved_account_alias(account):
        raise ValueError("send_self_email() cannot target reserved alias 'all'; omit account or use 'default'.")

    # Guard 2: Lock outbound sending exclusively to the primary `"default"` token so secondary mailboxes remain draft-only
    primary_token = get_token_filename("default")
    requested_token = get_token_filename(account)
    if requested_token != primary_token:
        primary_display = resolve_account_display_name("default", primary_token)
        raise ValueError(
            f"send_self_email is restricted to the primary self mailbox ({primary_display}); "
            "secondary and third-party accounts remain draft-only."
        )

    service = service or get_gmail_service(account=account)
    self_email = resolve_account_display_name(account, requested_token)
    # Fallback to Gmail `getProfile` when the local account map only holds an alias like `'default'`
    if "@" not in self_email:
        profile = service.users().getProfile(userId=USER_ID).execute()
        self_email = str(profile.get("emailAddress", "")).strip()
    if "@" not in self_email:
        raise ValueError("Could not resolve a verified self email address for the primary Gmail account.")

    mime = EmailMessage()
    mime["From"] = self_email
    mime["To"] = self_email
    mime["Subject"] = subject
    mime.set_content(body)

    final_html: Optional[str] = None
    if html_body and html_body.strip():
        final_html = html_body
    elif render_markdown:
        final_html = render_markdown_email_html(body, title=subject)

    if final_html:
        # Multipart/alternative places plain text first and rich HTML second per RFC 2046
        mime.add_alternative(final_html, subtype="html")

    raw_message = base64.urlsafe_b64encode(mime.as_bytes()).decode()
    sent = service.users().messages().send(userId=USER_ID, body={"raw": raw_message}).execute()
    return {
        "account": self_email,
        "to": self_email,
        "subject": subject,
        "message_id": sent.get("id"),
        "thread_id": sent.get("threadId"),
        "label_ids": sent.get("labelIds", []),
        "format": "html+text" if final_html else "text",
    }


# ── Formatting ────────────────────────────────────────────────────────────────
def _format_attachment_item(att: Any) -> str:
    """Format a structured attachment dict (or legacy filename string) for Markdown rendering."""
    if isinstance(att, dict):
        base = f"{att.get('filename', '(unnamed)')} ({att.get('mime_type', 'application/octet-stream')}, {att.get('size', '?')})"
        if att.get("saved_path"):
            return f"{base} -> saved: {att['saved_path']}"
        if att.get("skipped_reason"):
            return f"{base} [not saved: {att['skipped_reason']}]"
        return base
    return str(att)


def message_to_markdown(msg: dict[str, Any]) -> str:
    """Render a get_message() dict as a Vault-ready markdown block."""
    raw_attachments = msg.get("attachments", [])
    attachments = ", ".join(_format_attachment_item(a) for a in raw_attachments) or "None"
    saved_inline = [m for m in msg.get("inline_media", []) if isinstance(m, dict) and m.get("saved_path")]
    saved_inline_line = (
        f"**Saved Inline Media:** {', '.join(_format_attachment_item(m) for m in saved_inline)}  \n"
        if saved_inline
        else ""
    )
    notice_line = f"**Non-Text Notice:** {msg['non_text_notice']}  \n" if msg.get("non_text_notice") else ""
    account_line = f"**Account:** {msg['account']}  \n" if msg.get("account") else ""
    cc_line = f"**Cc:** {msg['cc']}  \n" if msg.get("cc") else ""

    extracted_blocks: list[str] = []
    for att in raw_attachments:
        if isinstance(att, dict) and att.get("extracted_text"):
            extracted_blocks.append(
                f"\n\n### Extracted Attachment: {att.get('filename', '(unnamed)')}\n\n{att['extracted_text']}"
            )

    return (
        f"# {msg['subject']}\n\n"
        f"**From:** {msg['sender']}  \n"
        f"**To:** {msg['to']}  \n"
        f"{account_line}"
        f"{cc_line}"
        f"**Date:** {msg['date']}  \n"
        f"**Gmail ID:** {msg['id']} (thread {msg['thread_id']})  \n"
        f"**Attachments:** {attachments}  \n"
        f"{saved_inline_line}"
        f"{notice_line}\n"
        f"---\n\n"
        f"{msg['body']}"
        + "".join(extracted_blocks)
    )


def format_send_as_table(aliases: list[dict[str, Any]]) -> str:
    """Fixed-width terminal table of Gmail 'Send mail as' aliases."""
    if not aliases:
        return "No Send-As aliases found."
    header = f"{'Account':<30} {'Send-As Email':<32} {'Display Name':<24} {'Default':<8} Status"
    lines = [header, "-" * 110]
    for a in aliases:
        acc = str(a.get("account", ""))[:30]
        email_addr = str(a.get("send_as_email", ""))[:32]
        disp = str(a.get("display_name", ""))[:24]
        default_flag = "yes" if a.get("is_default") else ("primary" if a.get("is_primary") else "no")
        status = str(a.get("verification_status", "") or "unknown")
        lines.append(f"{acc:<30} {email_addr:<32} {disp:<24} {default_flag:<8} {status}")
    return "\n".join(lines)


def format_messages_table(messages: list[dict[str, Any]]) -> str:
    """Fixed-width terminal table of message summaries."""
    if not messages:
        return "No messages found."
    has_account = any("account" in m for m in messages)
    col_acc_w, col_sender_w, col_subj_w = 30, 32, 60
    if has_account:
        header = f"{'Account':<{col_acc_w}} {'ID':<18} {'Date':<26} {'From':<{col_sender_w}} Subject"
        lines = [header, "-" * (col_acc_w + 18 + 26 + col_sender_w + col_subj_w + 4)]
        for m in messages:
            acc = (m.get("account") or "")[:col_acc_w]
            sender = m["sender"][:col_sender_w] + ("…" if len(m["sender"]) > col_sender_w else "")
            subject = m["subject"][:col_subj_w] + ("…" if len(m["subject"]) > col_subj_w else "")
            lines.append(f"{acc:<{col_acc_w}} {m['id']:<18} {m['date']:<26} {sender:<{col_sender_w}} {subject}")
    else:
        lines = [f"{'ID':<18} {'Date':<26} {'From':<{col_sender_w}} Subject", "-" * 140]
        for m in messages:
            sender = m["sender"][:col_sender_w] + ("…" if len(m["sender"]) > col_sender_w else "")
            subject = m["subject"][:col_subj_w] + ("…" if len(m["subject"]) > col_subj_w else "")
            lines.append(f"{m['id']:<18} {m['date']:<26} {sender:<{col_sender_w}} {subject}")
    return "\n".join(lines)


# ── Interactive CLI Entrypoint ────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Gmail REST API (v1) CLI for Nexus Engine with multi-account support.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python -m nexus.shared_tools.gmail_engine --accounts\n"
            "  python -m nexus.shared_tools.gmail_engine --auth user@gmail.com\n"
            "  python -m nexus.shared_tools.gmail_engine --list 10 --account all\n"
            "  python -m nexus.shared_tools.gmail_engine --search \"from:greenhouse.io\" --account user@gmail.com\n"
            "  python -m nexus.shared_tools.gmail_engine --read 18f2a9c3d4e5b6a7 --account user@gmail.com -o out.md\n"
            "  python -m nexus.shared_tools.gmail_engine --list-send-as --account all\n"
            "  python -m nexus.shared_tools.gmail_engine --draft \"a@b.com\" \"Hello\" \"Body\" --account all --send-as alias@domain.com\n"
        ),
    )
    # Account targeting
    parser.add_argument(
        "--account",
        metavar="ACCOUNT",
        default="default",
        help="Account email or alias to target (e.g. 'user@gmail.com', 'default', or 'all' for queries). Default: 'default'"
    )
    parser.add_argument(
        "--accounts",
        action="store_true",
        help="List all configured/authenticated Gmail account emails in .secrets/"
    )
    parser.add_argument(
        "--list-send-as",
        action="store_true",
        help="List configured Gmail 'Send mail as' aliases (supports --account <ALIAS|all> and --json)"
    )
    # Read
    parser.add_argument(
        "--auth",
        nargs="?",
        const="DEFAULT",
        metavar="EMAIL",
        help="Run OAuth login flow and record verified email (optionally passing email as argument)"
    )
    parser.add_argument(
        "--list",
        metavar="N",
        type=int,
        help="List the N most recent inbox messages (regardless of labels; add --include-archived for all mail)",
    )
    parser.add_argument("--search", metavar="QUERY", help="Search with Gmail syntax (from:, subject:, newer_than:, is:unread)")
    parser.add_argument("--max", type=int, default=10, help="Max results for --search (default: 10)")
    parser.add_argument(
        "--include-archived",
        action="store_true",
        help="Include archived (non-inbox) messages in --list/--search results",
    )
    parser.add_argument("--read", metavar="MESSAGE_ID", help="Print a full message as markdown")
    parser.add_argument("--thread", metavar="THREAD_ID", help="Print every message in a thread as markdown")
    parser.add_argument(
        "--save-attachments",
        nargs="?",
        const=ATTACHMENT_CACHE_DIR,
        default=None,
        metavar="DIR",
        help="Save policy-allowed attachments and raster photos (<= 5 MB) to DIR (defaults to logs/email_attachments/)",
    )
    parser.add_argument(
        "--save-attachments-filter",
        choices=sorted(SAVE_ATTACHMENT_FILTERS),
        default="safe",
        help="Staging filter for --save-attachments: 'safe' (raster images <= 5 MB + safe docs <= 25 MB) or 'images_only'",
    )
    parser.add_argument("--labels", action="store_true", help="List all label names and IDs")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of tables/markdown")
    parser.add_argument("-o", "--output", help="Save --read/--thread markdown to this path")
    # Write (HITL)
    parser.add_argument("--draft", nargs=3, metavar=("TO", "SUBJECT", "BODY"), help="Create a draft (never sends)")
    parser.add_argument(
        "--send-self",
        nargs=2,
        metavar=("SUBJECT", "BODY"),
        help="Send a self-only digest email to the primary authenticated mailbox (renders Markdown to HTML by default)",
    )
    parser.add_argument(
        "--no-html",
        action="store_true",
        help="Send --send-self as plain text only (skip Markdown-to-HTML rendering)",
    )
    parser.add_argument("--reply-to", metavar="MESSAGE_ID", help="Thread the --draft as a reply to this message")
    parser.add_argument(
        "--send-as",
        "--from",
        dest="send_as",
        metavar="EMAIL",
        help="Verified Gmail 'Send mail as' address (or 'Name <email>') for --draft From header (works with --account all)",
    )
    parser.add_argument(
        "--attach",
        nargs="*",
        default=None,
        metavar="FILE",
        help="Local file path(s) to attach to --draft (cumulative raw size <= 25 MB)",
    )
    parser.add_argument("--modify", metavar="MESSAGE_ID", help="Change labels on a message (use with --add/--remove)")
    parser.add_argument("--add", nargs="*", default=[], help="Label names to add (with --modify)")
    parser.add_argument("--remove", nargs="*", default=[], help="Label names to remove (with --modify)")
    parser.add_argument("--archive", metavar="MESSAGE_ID", help="Archive a message (remove INBOX)")
    parser.add_argument("--mark-read", metavar="MESSAGE_ID", help="Mark a message as read")
    parser.add_argument("--trash", metavar="MESSAGE_ID", help="Move a message to Trash")
    args = parser.parse_args()

    def _emit(text: str) -> None:
        # Write markdown to disk when -o is given, otherwise stream to stdout
        if args.output:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(text)
            print(f"[Nexus] Saved to {args.output}", file=sys.stderr)
        else:
            print(text)

    if args.accounts:
        accs = list_available_accounts()
        if not accs:
            print("No Gmail accounts currently configured in .secrets/. Run --auth to connect an account.")
        else:
            print(f"Configured Gmail Accounts ({len(accs)}):")
            for acc in accs:
                token_name = get_token_filename(acc)
                print(f"  - {acc:<32} (.secrets/{token_name})")
        return

    if args.auth is not None:
        target = args.account if args.account != "default" else (args.auth if args.auth != "DEFAULT" else None)
        email, token_file = authenticate_account(account=target)
        print(f"[Nexus] Gmail authentication successful for '{email}'. Token stored at .secrets/{token_file}")
        return

    if args.list_send_as:
        aliases = list_send_as_aliases(account=args.account)
        print(json.dumps(aliases, indent=2, ensure_ascii=False) if args.json else format_send_as_table(aliases))
        return

    if args.list is not None or args.search is not None:
        query = args.search or ""
        count = args.list if args.list is not None else args.max
        msgs = list_messages(
            query=query,
            max_results=count,
            account=args.account,
            include_archived=args.include_archived,
        )
        print(json.dumps(msgs, indent=2, ensure_ascii=False) if args.json else format_messages_table(msgs))
        return

    if args.read:
        msg = get_message(
            args.read,
            account=args.account,
            save_attachments_dir=args.save_attachments,
            save_attachments_filter=args.save_attachments_filter,
        )
        _emit(json.dumps(msg, indent=2, ensure_ascii=False) if args.json else message_to_markdown(msg))
        return

    if args.thread:
        msgs = get_thread(
            args.thread,
            account=args.account,
            save_attachments_dir=args.save_attachments,
            save_attachments_filter=args.save_attachments_filter,
        )
        if args.json:
            _emit(json.dumps(msgs, indent=2, ensure_ascii=False))
        else:
            _emit("\n\n---\n\n".join(message_to_markdown(m) for m in msgs))
        return

    if args.labels:
        labels_list = list_labels(account=args.account)
        if args.json:
            print(json.dumps(labels_list, indent=2, ensure_ascii=False))
        else:
            for l in labels_list:
                acc_prefix = f"{l['account']:<32} " if l.get("account") else ""
                print(f"{acc_prefix}{l['id']:<28} {l['type']:<8} {l['name']}")
        return

    if args.draft:
        to, subject, body = args.draft
        res = create_draft(
            to=to,
            subject=subject,
            body=body,
            reply_to_message_id=args.reply_to,
            account=args.account,
            send_as=args.send_as,
            attachments=args.attach,
        )
        from_suffix = f" as '{res['send_as']}'" if res.get("send_as") else ""
        att_list = res.get("attachments") or []
        att_suffix = f", {len(att_list)} attachment(s)" if att_list else ""
        print(f"[Nexus] Draft created for account '{res.get('account', args.account)}'{from_suffix} (draft {res['draft_id']}, thread {res['thread_id']}{att_suffix}). Review and send in Gmail.")
        return

    if args.send_self:
        subject, body = args.send_self
        res = send_self_email(
            subject=subject,
            body=body,
            account=args.account,
            render_markdown=not args.no_html,
        )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(
                f"[Nexus] Self-email sent to {res['to']} ({res['format']}, message {res['message_id']}, thread {res['thread_id']})."
            )
        return

    if args.modify:
        labels = modify_labels(args.modify, add=args.add, remove=args.remove, account=args.account)
        print(f"[Nexus] Labels now for {args.modify} ({args.account}): {', '.join(labels)}")
        return

    if args.archive:
        archive_message(args.archive, account=args.account)
        print(f"[Nexus] Archived {args.archive} on account '{args.account}'.")
        return

    if args.mark_read:
        mark_read(args.mark_read, account=args.account)
        print(f"[Nexus] Marked {args.mark_read} as read on account '{args.account}'.")
        return

    if args.trash:
        trash_message(args.trash, account=args.account)
        print(f"[Nexus] Moved {args.trash} to Trash on account '{args.account}' (recoverable for 30 days).")
        return

    parser.print_help()


if __name__ == "__main__":
    main()
