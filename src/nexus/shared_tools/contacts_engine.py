"""
contacts_engine.py — Core Google Contacts (People API v1) integration for Nexus Engine.

Provides deterministic Python functions to search, list, read, create, and update
Google Contacts using local OAuth credentials stored in .secrets/.

Standing Architectural Directives:
- Pure data access layer (No LangChain @tool decorators here; see shared.py).
- Uses token_contacts.json to isolate Contacts OAuth tokens from Gmail/Calendar tokens.
- Read + create + update only (no delete function by design, matching Gmail's safety posture).
- Searches both My Contacts and auto-saved Other Contacts using distinct People API field masks.
"""

import argparse
import json
import re
import sys
from datetime import date
from typing import Any, Optional

import google_auth_httplib2
import httplib2
from googleapiclient.discovery import Resource, build
from googleapiclient.errors import HttpError

# Reconfigure stdout/stderr to UTF-8 on Windows to safely print emoji/non-ASCII contact names
if sys.platform == "win32" and sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from nexus.core.constants import PROJECT_ROOT
from nexus.core.google_auth import get_google_credentials

# Full read/write scope for saved contacts + read-only scope for Gmail auto-saved Other Contacts
CONTACTS_SCOPES: list[str] = [
    "https://www.googleapis.com/auth/contacts",
    "https://www.googleapis.com/auth/contacts.other.readonly",
]
SECRETS_DIR: str = str(PROJECT_ROOT / ".secrets")
TOKEN_FILENAME: str = "token_contacts.json"
# Bounded TCP/HTTP socket timeout (seconds) so stalled Google API calls fail fast
DEFAULT_HTTP_TIMEOUT_SECONDS: int = 30

# CRITICAL People API constraint: `otherContacts` only permits names/emails/phones/metadata;
# requesting organizations/addresses/birthdays/biographies/urls/nicknames returns HTTP 400.
PERSON_FIELDS: str = (
    "names,emailAddresses,phoneNumbers,organizations,addresses,"
    "birthdays,biographies,urls,nicknames,metadata"
)
OTHER_CONTACTS_READ_MASK: str = "names,emailAddresses,phoneNumbers,metadata"

# Google People API hard ceilings per endpoint
MAX_SEARCH_PAGE_SIZE: int = 30
MAX_LIST_PAGE_SIZE: int = 1000
_FALLBACK_SCAN_PAGE_SIZE: int = 500

# Process-local warmup flag: People API recommends a priming `searchContacts(query="")` call
# to warm its search cache before the first real query in a session.
_SEARCH_WARMED: bool = False

# Matches optional `<label>:<value>` prefix where label starts with an ASCII letter
_TYPED_ENTRY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_ -]*):(.*)$")
# Matches ISO dates ('YYYY-MM-DD') or yearless birthdays ('--MM-DD' / 'MM-DD')
_BIRTHDAY_RE = re.compile(r"^(?:(\d{4})-|--)?(\d{2})-(\d{2})$")


def get_contacts_service(allow_interactive: bool = False) -> Resource:
    """Authenticate and build the Google People API v1 Resource client."""
    # 1. Load or refresh isolated Contacts OAuth credentials headlessly by default
    creds = get_google_credentials(
        scopes=CONTACTS_SCOPES,
        secrets_dir=SECRETS_DIR,
        token_filename=TOKEN_FILENAME,
        allow_interactive=allow_interactive,
        auth_hint="Run `.venv\\Scripts\\python.exe -m nexus.shared_tools.contacts_engine --auth` in a terminal.",
    )
    # 2. Bind AuthorizedHttp with a 30s socket timeout so stalled People API calls never hang workers
    auth_http = google_auth_httplib2.AuthorizedHttp(
        creds,
        http=httplib2.Http(timeout=DEFAULT_HTTP_TIMEOUT_SECONDS),
    )
    return build("people", "v1", http=auth_http, cache_discovery=False)


# ── Pure Validation & Normalization Helpers ───────────────────────────────────

# `resource_name: str` accepts 'people/c123', 'otherContacts/c123', or bare 'c123'.
# Returns canonical People API resource name; raises ValueError on empty or unknown prefix.
def normalize_resource_name(resource_name: str) -> str:
    """Normalize a contact resource identifier into canonical `people/*` or `otherContacts/*` form."""
    cleaned = (resource_name or "").strip()
    if not cleaned:
        raise ValueError("Contact resource_name must not be empty.")
    if "/" not in cleaned:
        return f"people/{cleaned}"
    prefix, rest = cleaned.split("/", 1)
    if prefix not in ("people", "otherContacts") or not rest.strip():
        raise ValueError(
            f"Invalid contact resource_name '{resource_name}'. "
            "Expected 'people/<id>', 'otherContacts/<id>', or a bare ID."
        )
    return f"{prefix}/{rest.strip()}"


# `entries: Optional[Any]` accepts None, a single string, or a list/tuple of strings or dicts.
# `value_key: str` is the People API field holding the main value ('value' or 'formattedValue').
# `allow_url_schemes: bool` prevents treating URL schemes ('https://', 'mailto:') as type labels.
def parse_typed_entries(
    entries: Optional[Any],
    *,
    value_key: str = "value",
    allow_url_schemes: bool = False,
) -> list[dict[str, str]]:
    """Parse flexible string/dict contact field entries into `{value_key: ..., 'type'?: ...}` dicts."""
    if entries is None:
        return []
    if isinstance(entries, str):
        raw_items: list[Any] = [entries]
    elif isinstance(entries, (list, tuple)):
        raw_items = list(entries)
    else:
        raise ValueError(
            f"Contact entries must be a list, string, or None; got {type(entries).__name__}."
        )

    parsed: list[dict[str, str]] = []
    for item in raw_items:
        # Guard against bool/int since Python `isinstance(True, int)` is True and neither is valid here
        if isinstance(item, bool):
            raise ValueError(f"Contact entry cannot be a boolean ({item!r}).")
        if isinstance(item, dict):
            val = item.get("value")
            if val is None:
                val = item.get(value_key)
            if val is None:
                val = item.get("formattedValue")
            val_str = str(val or "").strip()
            if not val_str:
                continue
            entry: dict[str, str] = {value_key: val_str}
            label = str(item.get("type") or "").strip().lower()
            if label:
                entry["type"] = label
            parsed.append(entry)
            continue
        if isinstance(item, str):
            raw_str = item.strip()
            if not raw_str:
                continue
            match = _TYPED_ENTRY_RE.match(raw_str)
            if match:
                prefix = match.group(1).strip().lower()
                rest = match.group(2).strip()
                # Treat 'https://...', 'http://...', 'mailto:...' as bare URLs rather than typed labels
                is_url_scheme = allow_url_schemes and (
                    rest.startswith("//") or prefix in ("http", "https", "mailto", "ftp", "tel")
                )
                if not is_url_scheme and rest:
                    parsed.append({value_key: rest, "type": prefix})
                    continue
            parsed.append({value_key: raw_str})
            continue
        raise ValueError(f"Unsupported contact entry type: {type(item).__name__}.")

    return parsed


# Parses 'YYYY-MM-DD', '--MM-DD', or 'MM-DD' into a validated People API Date dict.
def parse_birthday(birthday_str: str) -> dict[str, int]:
    """Validate and convert a birthday string into a Google People API `date` dict."""
    cleaned = (birthday_str or "").strip()
    match = _BIRTHDAY_RE.match(cleaned)
    if not match:
        raise ValueError(
            f"Invalid birthday '{birthday_str}'. Use 'YYYY-MM-DD', '--MM-DD', or 'MM-DD'."
        )
    year_str, month_str, day_str = match.group(1), match.group(2), match.group(3)
    month = int(month_str)
    day = int(day_str)
    # Use leap year 2000 as sentinel when year is omitted so Feb 29 validates cleanly
    check_year = int(year_str) if year_str else 2000
    try:
        date(check_year, month, day)
    except ValueError as err:
        raise ValueError(f"Invalid calendar date in birthday '{birthday_str}': {err}") from err
    result: dict[str, int] = {"month": month, "day": day}
    if year_str:
        result["year"] = int(year_str)
    return result


def _digits_only(text: str) -> str:
    """Strip all non-digit characters for phone deduplication and fragment matching."""
    return re.sub(r"\D", "", text or "")


def _format_birthday_dict(bday_date: dict[str, Any]) -> str:
    """Format a People API birthday `date` dict into 'YYYY-MM-DD' or '--MM-DD'."""
    month = bday_date.get("month")
    day = bday_date.get("day")
    if not month or not day:
        return ""
    year = bday_date.get("year")
    if year:
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    return f"--{int(month):02d}-{int(day):02d}"


def _normalize_person(person: dict[str, Any], source: str = "contacts") -> dict[str, Any]:
    """Flatten a raw Google People API Person resource into a compact, uniform dictionary."""
    names = person.get("names") or []
    primary_name = names[0] if names else {}
    given_name = str(primary_name.get("givenName") or "").strip()
    family_name = str(primary_name.get("familyName") or "").strip()
    display_name = str(primary_name.get("displayName") or "").strip()
    if not display_name:
        display_name = " ".join(part for part in (given_name, family_name) if part).strip()

    emails = [
        {
            "value": str(item.get("value") or "").strip(),
            "type": str(item.get("type") or "").strip(),
        }
        for item in (person.get("emailAddresses") or [])
        if str(item.get("value") or "").strip()
    ]
    phones = [
        {
            "value": str(item.get("value") or "").strip(),
            "type": str(item.get("type") or "").strip(),
        }
        for item in (person.get("phoneNumbers") or [])
        if str(item.get("value") or "").strip()
    ]
    organizations = [
        {
            "name": str(item.get("name") or "").strip(),
            "title": str(item.get("title") or "").strip(),
        }
        for item in (person.get("organizations") or [])
        if str(item.get("name") or "").strip() or str(item.get("title") or "").strip()
    ]
    addresses = [
        {
            "formatted": str(item.get("formattedValue") or "").strip(),
            "type": str(item.get("type") or "").strip(),
        }
        for item in (person.get("addresses") or [])
        if str(item.get("formattedValue") or "").strip()
    ]
    urls = [
        {
            "value": str(item.get("value") or "").strip(),
            "type": str(item.get("type") or "").strip(),
        }
        for item in (person.get("urls") or [])
        if str(item.get("value") or "").strip()
    ]
    nicknames = person.get("nicknames") or []
    nickname = str(nicknames[0].get("value") or "").strip() if nicknames else ""

    birthdays = person.get("birthdays") or []
    birthday = _format_birthday_dict(birthdays[0].get("date") or {}) if birthdays else ""

    biographies = person.get("biographies") or []
    notes = str(biographies[0].get("value") or "").strip() if biographies else ""

    # Fallback display name for Other Contacts or phone-only entries lacking a structured name
    if not display_name:
        if emails:
            display_name = emails[0]["value"]
        elif phones:
            display_name = phones[0]["value"]
        else:
            display_name = "(Unnamed Contact)"

    return {
        "resource_name": str(person.get("resourceName") or "").strip(),
        "etag": str(person.get("etag") or "").strip(),
        "source": source,
        "display_name": display_name,
        "given_name": given_name,
        "family_name": family_name,
        "nickname": nickname,
        "emails": emails,
        "phones": phones,
        "organizations": organizations,
        "addresses": addresses,
        "birthday": birthday,
        "notes": notes,
        "urls": urls,
    }


def _contact_matches_query(contact: dict[str, Any], query: str) -> bool:
    """Case-insensitive substring + digit-only phone fragment check for fallback contact scans."""
    q = (query or "").strip().lower()
    if not q:
        return True

    haystacks: list[str] = [
        contact.get("display_name", ""),
        contact.get("given_name", ""),
        contact.get("family_name", ""),
        contact.get("nickname", ""),
        contact.get("notes", ""),
    ]
    for e in contact.get("emails") or []:
        haystacks.append(e.get("value", ""))
    for p in contact.get("phones") or []:
        haystacks.append(p.get("value", ""))
    for o in contact.get("organizations") or []:
        haystacks.append(o.get("name", ""))
        haystacks.append(o.get("title", ""))
    for a in contact.get("addresses") or []:
        haystacks.append(a.get("formatted", ""))
    for u in contact.get("urls") or []:
        haystacks.append(u.get("value", ""))

    if any(q in field.lower() for field in haystacks if field):
        return True

    # Digit-only fallback lets queries like '4548' or '201-555' match '+1 (201) 555-4548'
    q_digits = _digits_only(q)
    if len(q_digits) >= 3:
        for p in contact.get("phones") or []:
            if q_digits in _digits_only(p.get("value", "")):
                return True
    return False


def _dedupe_other_contacts(
    primary: list[dict[str, Any]],
    others: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return `others` excluding entries matching `primary` by resource_name or lowercased email."""
    seen_resources = {c["resource_name"] for c in primary if c.get("resource_name")}
    seen_emails = {
        e["value"].lower()
        for c in primary
        for e in (c.get("emails") or [])
        if e.get("value")
    }
    unique_others: list[dict[str, Any]] = []
    for entry in others:
        res_name = entry.get("resource_name", "")
        if res_name and res_name in seen_resources:
            continue
        entry_emails = {e["value"].lower() for e in (entry.get("emails") or []) if e.get("value")}
        if entry_emails and (entry_emails & seen_emails):
            continue
        if res_name:
            seen_resources.add(res_name)
        seen_emails.update(entry_emails)
        unique_others.append(entry)
    return unique_others


# ── Read Operations ───────────────────────────────────────────────────────────

def _warmup_search_cache(service: Resource) -> None:
    """Issue a one-time empty `searchContacts` call to prime Google's server-side search cache."""
    global _SEARCH_WARMED
    if _SEARCH_WARMED:
        return
    try:
        service.people().searchContacts(query="", readMask="names", pageSize=1).execute()
    except Exception:
        # Warmup is best-effort; real queries report actionable errors on their own
        pass
    _SEARCH_WARMED = True


def get_contact(
    resource_name: str,
    service: Optional[Resource] = None,
) -> dict[str, Any]:
    """Fetch a single contact by resource name (`people/*` or `otherContacts/*`)."""
    try:
        norm = normalize_resource_name(resource_name)
    except ValueError as err:
        return {"status": "error", "resource_name": resource_name, "error": str(err)}

    client = service or get_contacts_service()
    is_other = norm.startswith("otherContacts/")
    mask = OTHER_CONTACTS_READ_MASK if is_other else PERSON_FIELDS
    source = "other_contacts" if is_other else "contacts"

    try:
        person = client.people().get(resourceName=norm, personFields=mask).execute()
        normalized = _normalize_person(person, source=source)
        normalized["status"] = "success"
        return normalized
    except HttpError as err:
        return {
            "status": "error",
            "resource_name": norm,
            "error_code": err.resp.status,
            "error": f"Google People API HttpError {err.resp.status}: {err._get_reason()}",
        }


def list_contacts(
    max_results: int = 50,
    include_other_contacts: bool = False,
    sort_order: str = "FIRST_NAME_ASCENDING",
    service: Optional[Resource] = None,
) -> dict[str, Any]:
    """List saved Google Contacts (and optionally auto-saved Other Contacts)."""
    safe_max = max(1, min(int(max_results), MAX_LIST_PAGE_SIZE))
    client = service or get_contacts_service()
    warnings: list[str] = []

    try:
        resp = (
            client.people()
            .connections()
            .list(
                resourceName="people/me",
                pageSize=safe_max,
                personFields=PERSON_FIELDS,
                sortOrder=sort_order,
            )
            .execute()
        )
    except HttpError as err:
        return {
            "status": "error",
            "contacts": [],
            "warnings": [],
            "error_code": err.resp.status,
            "error": f"Google People API HttpError {err.resp.status}: {err._get_reason()}",
        }

    contacts = [
        _normalize_person(p, source="contacts")
        for p in (resp.get("connections") or [])
    ]
    total_people = resp.get("totalPeople", len(contacts))

    if include_other_contacts and len(contacts) < safe_max:
        try:
            other_resp = (
                client.otherContacts()
                .list(pageSize=safe_max, readMask=OTHER_CONTACTS_READ_MASK)
                .execute()
            )
            others = [
                _normalize_person(p, source="other_contacts")
                for p in (other_resp.get("otherContacts") or [])
            ]
            contacts.extend(_dedupe_other_contacts(contacts, others))
        except HttpError as err:
            warnings.append(
                f"Other Contacts list skipped (HttpError {err.resp.status}: {err._get_reason()})."
            )

    return {
        "status": "success",
        "contacts": contacts[:safe_max],
        "total_people": total_people,
        "warnings": warnings,
    }


def search_contacts(
    query: str,
    max_results: int = 20,
    include_other_contacts: bool = True,
    service: Optional[Resource] = None,
) -> dict[str, Any]:
    """Search My Contacts (with local substring/phone fallback) and optionally Other Contacts."""
    cleaned = (query or "").strip()
    if not cleaned:
        return list_contacts(
            max_results=max_results,
            include_other_contacts=False,
            service=service,
        )

    safe_max = max(1, min(int(max_results), 100))
    # People API search endpoints return HTTP 400 if pageSize exceeds 30
    api_page_size = min(safe_max, MAX_SEARCH_PAGE_SIZE)
    client = service or get_contacts_service()
    warnings: list[str] = []

    _warmup_search_cache(client)

    # 1. Primary search across saved My Contacts
    try:
        search_resp = (
            client.people()
            .searchContacts(
                query=cleaned,
                pageSize=api_page_size,
                readMask=PERSON_FIELDS,
            )
            .execute()
        )
    except HttpError as err:
        return {
            "status": "error",
            "query": cleaned,
            "contacts": [],
            "warnings": [],
            "error_code": err.resp.status,
            "error": f"Google People API HttpError {err.resp.status}: {err._get_reason()}",
        }

    primary_matches = [
        _normalize_person(item.get("person") or {}, source="contacts")
        for item in (search_resp.get("results") or [])
        if item.get("person")
    ]

    # 2. Fallback local scan catches partial phone digits, domain fragments, orgs, and notes
    #    that Google's prefix-oriented searchContacts index omits.
    if not primary_matches:
        try:
            scan_resp = (
                client.people()
                .connections()
                .list(
                    resourceName="people/me",
                    pageSize=_FALLBACK_SCAN_PAGE_SIZE,
                    personFields=PERSON_FIELDS,
                )
                .execute()
            )
            for person in (scan_resp.get("connections") or []):
                normalized = _normalize_person(person, source="contacts")
                if _contact_matches_query(normalized, cleaned):
                    primary_matches.append(normalized)
        except HttpError as err:
            warnings.append(
                f"Fallback local contact scan skipped (HttpError {err.resp.status}: {err._get_reason()})."
            )

    combined = list(primary_matches)

    # 3. Optionally query Gmail auto-saved Other Contacts using its restricted readMask
    if include_other_contacts:
        try:
            other_resp = (
                client.otherContacts()
                .search(
                    query=cleaned,
                    pageSize=api_page_size,
                    readMask=OTHER_CONTACTS_READ_MASK,
                )
                .execute()
            )
            other_matches = [
                _normalize_person(item.get("person") or {}, source="other_contacts")
                for item in (other_resp.get("results") or [])
                if item.get("person")
            ]
            combined.extend(_dedupe_other_contacts(primary_matches, other_matches))
        except HttpError as err:
            warnings.append(
                f"Other Contacts search skipped (HttpError {err.resp.status}: {err._get_reason()})."
            )

    return {
        "status": "success",
        "query": cleaned,
        "contacts": combined[:safe_max],
        "warnings": warnings,
    }


# ── Write Operations (Create & Update Only — No Delete) ───────────────────────

def create_contact(
    given_name: str = "",
    family_name: str = "",
    emails: Optional[Any] = None,
    phones: Optional[Any] = None,
    company: str = "",
    job_title: str = "",
    addresses: Optional[Any] = None,
    birthday: str = "",
    notes: str = "",
    urls: Optional[Any] = None,
    nickname: str = "",
    service: Optional[Resource] = None,
) -> dict[str, Any]:
    """Create a new saved Google Contact in My Contacts."""
    global _SEARCH_WARMED
    # Validate all caller inputs locally before opening an authenticated API client
    try:
        parsed_emails = parse_typed_entries(emails, value_key="value")
        parsed_phones = parse_typed_entries(phones, value_key="value")
        parsed_addresses = parse_typed_entries(addresses, value_key="formattedValue")
        parsed_urls = parse_typed_entries(urls, value_key="value", allow_url_schemes=True)
        parsed_birthday = parse_birthday(birthday) if (birthday or "").strip() else None
    except ValueError as err:
        return {"status": "error", "error": str(err)}

    g_name = (given_name or "").strip()
    f_name = (family_name or "").strip()
    org_name = (company or "").strip()
    org_title = (job_title or "").strip()
    nick = (nickname or "").strip()
    bio = (notes or "").strip()

    if not any((g_name, f_name, parsed_emails, parsed_phones, org_name)):
        return {
            "status": "error",
            "error": "Provide at least one identifying field (given_name, family_name, emails, phones, or company).",
        }

    body: dict[str, Any] = {}
    if g_name or f_name:
        name_obj: dict[str, str] = {}
        if g_name:
            name_obj["givenName"] = g_name
        if f_name:
            name_obj["familyName"] = f_name
        body["names"] = [name_obj]
    if parsed_emails:
        body["emailAddresses"] = parsed_emails
    if parsed_phones:
        body["phoneNumbers"] = parsed_phones
    if org_name or org_title:
        org_obj: dict[str, str] = {}
        if org_name:
            org_obj["name"] = org_name
        if org_title:
            org_obj["title"] = org_title
        body["organizations"] = [org_obj]
    if parsed_addresses:
        body["addresses"] = parsed_addresses
    if parsed_birthday:
        body["birthdays"] = [{"date": parsed_birthday}]
    if bio:
        body["biographies"] = [{"value": bio, "contentType": "TEXT_PLAIN"}]
    if parsed_urls:
        body["urls"] = parsed_urls
    if nick:
        body["nicknames"] = [{"value": nick}]

    client = service or get_contacts_service()
    try:
        created = client.people().createContact(body=body, personFields=PERSON_FIELDS).execute()
        # Reset search warmup so subsequent searchContacts sees the new contact cleanly
        _SEARCH_WARMED = False
        normalized = _normalize_person(created, source="contacts")
        normalized["status"] = "success"
        return normalized
    except HttpError as err:
        return {
            "status": "error",
            "error_code": err.resp.status,
            "error": f"Google People API HttpError {err.resp.status}: {err._get_reason()}",
        }


def _merge_typed_list(
    existing_items: list[dict[str, Any]],
    new_items: list[dict[str, str]],
    *,
    value_key: str = "value",
    is_phone: bool = False,
) -> list[dict[str, str]]:
    """Append `new_items` onto `existing_items` while deduplicating case-insensitively (or by phone digits)."""
    merged: list[dict[str, str]] = []
    seen_keys: set[str] = set()

    def _entry_key(val: str) -> str:
        if is_phone:
            digits = _digits_only(val)
            # Use digit-only identity for standard phone numbers (>=7 digits) so formatting differences dedupe
            if len(digits) >= 7:
                return f"d:{digits}"
        return f"s:{val.strip().lower()}"

    for item in existing_items:
        val = str(item.get(value_key) or "").strip()
        if not val:
            continue
        entry: dict[str, str] = {value_key: val}
        label = str(item.get("type") or "").strip()
        if label:
            entry["type"] = label
        key = _entry_key(val)
        if key not in seen_keys:
            seen_keys.add(key)
            merged.append(entry)

    for item in new_items:
        val = str(item.get(value_key) or "").strip()
        if not val:
            continue
        key = _entry_key(val)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        entry = {value_key: val}
        label = str(item.get("type") or "").strip()
        if label:
            entry["type"] = label
        merged.append(entry)

    return merged


def update_contact(
    resource_name: str,
    given_name: Optional[str] = None,
    family_name: Optional[str] = None,
    emails: Optional[Any] = None,
    phones: Optional[Any] = None,
    company: Optional[str] = None,
    job_title: Optional[str] = None,
    addresses: Optional[Any] = None,
    birthday: Optional[str] = None,
    notes: Optional[str] = None,
    urls: Optional[Any] = None,
    nickname: Optional[str] = None,
    replace_lists: bool = False,
    service: Optional[Resource] = None,
) -> dict[str, Any]:
    """Update an existing My Contacts record using fetch-then-merge and live `etag` verification."""
    global _SEARCH_WARMED
    try:
        norm = normalize_resource_name(resource_name)
    except ValueError as err:
        return {"status": "error", "resource_name": resource_name, "error": str(err)}

    # People API forbids direct writes to Gmail auto-saved Other Contacts
    if norm.startswith("otherContacts/"):
        return {
            "status": "error",
            "resource_name": norm,
            "error": (
                "Cannot directly update an auto-saved Other Contact ('otherContacts/...'). "
                "Use create_contact() to save them to My Contacts first."
            ),
        }

    editable_values = (
        given_name,
        family_name,
        emails,
        phones,
        company,
        job_title,
        addresses,
        birthday,
        notes,
        urls,
        nickname,
    )
    if all(v is None for v in editable_values):
        return {
            "status": "error",
            "resource_name": norm,
            "error": "No fields provided to update.",
        }

    # Validate provided field inputs locally before calling the People API
    try:
        parsed_emails = parse_typed_entries(emails, value_key="value") if emails is not None else None
        parsed_phones = parse_typed_entries(phones, value_key="value") if phones is not None else None
        parsed_addresses = (
            parse_typed_entries(addresses, value_key="formattedValue") if addresses is not None else None
        )
        parsed_urls = (
            parse_typed_entries(urls, value_key="value", allow_url_schemes=True) if urls is not None else None
        )
        parsed_birthday: Optional[dict[str, int]] = None
        if birthday is not None and birthday.strip():
            parsed_birthday = parse_birthday(birthday)
    except ValueError as err:
        return {"status": "error", "resource_name": norm, "error": str(err)}

    client = service or get_contacts_service()

    # 1. Fetch live contact + etag so partial updates never wipe sibling fields or fail optimistic locking
    try:
        existing = client.people().get(resourceName=norm, personFields=PERSON_FIELDS).execute()
    except HttpError as err:
        return {
            "status": "error",
            "resource_name": norm,
            "error_code": err.resp.status,
            "error": f"Google People API HttpError {err.resp.status}: {err._get_reason()}",
        }

    body: dict[str, Any] = {
        "resourceName": norm,
        "etag": existing.get("etag", ""),
    }
    update_fields: list[str] = []

    # 2. Names (merge partial given_name / family_name into existing primary name)
    if given_name is not None or family_name is not None:
        existing_names = existing.get("names") or []
        base_name: dict[str, Any] = dict(existing_names[0]) if existing_names else {}
        name_obj: dict[str, str] = {}
        eff_given = given_name.strip() if given_name is not None else str(base_name.get("givenName") or "").strip()
        eff_family = family_name.strip() if family_name is not None else str(base_name.get("familyName") or "").strip()
        if eff_given:
            name_obj["givenName"] = eff_given
        if eff_family:
            name_obj["familyName"] = eff_family
        body["names"] = [name_obj] if name_obj else []
        update_fields.append("names")

    # 3. Organizations (merge partial company / job_title into existing primary organization)
    if company is not None or job_title is not None:
        existing_orgs = existing.get("organizations") or []
        base_org: dict[str, Any] = dict(existing_orgs[0]) if existing_orgs else {}
        org_obj: dict[str, str] = {}
        eff_company = company.strip() if company is not None else str(base_org.get("name") or "").strip()
        eff_title = job_title.strip() if job_title is not None else str(base_org.get("title") or "").strip()
        if eff_company:
            org_obj["name"] = eff_company
        if eff_title:
            org_obj["title"] = eff_title
        body["organizations"] = [org_obj] if org_obj else []
        update_fields.append("organizations")

    # 4. Multi-valued lists (merge+dedupe by default; overwrite/clear when replace_lists=True)
    if parsed_emails is not None:
        body["emailAddresses"] = (
            parsed_emails
            if replace_lists
            else _merge_typed_list(existing.get("emailAddresses") or [], parsed_emails, value_key="value")
        )
        update_fields.append("emailAddresses")

    if parsed_phones is not None:
        body["phoneNumbers"] = (
            parsed_phones
            if replace_lists
            else _merge_typed_list(
                existing.get("phoneNumbers") or [],
                parsed_phones,
                value_key="value",
                is_phone=True,
            )
        )
        update_fields.append("phoneNumbers")

    if parsed_addresses is not None:
        body["addresses"] = (
            parsed_addresses
            if replace_lists
            else _merge_typed_list(
                existing.get("addresses") or [],
                parsed_addresses,
                value_key="formattedValue",
            )
        )
        update_fields.append("addresses")

    if parsed_urls is not None:
        body["urls"] = (
            parsed_urls
            if replace_lists
            else _merge_typed_list(existing.get("urls") or [], parsed_urls, value_key="value")
        )
        update_fields.append("urls")

    # 5. Single-value fields (empty string clears the field cleanly)
    if birthday is not None:
        body["birthdays"] = [{"date": parsed_birthday}] if parsed_birthday else []
        update_fields.append("birthdays")

    if notes is not None:
        cleaned_notes = notes.strip()
        body["biographies"] = [{"value": cleaned_notes, "contentType": "TEXT_PLAIN"}] if cleaned_notes else []
        update_fields.append("biographies")

    if nickname is not None:
        cleaned_nick = nickname.strip()
        body["nicknames"] = [{"value": cleaned_nick}] if cleaned_nick else []
        update_fields.append("nicknames")

    try:
        updated = (
            client.people()
            .updateContact(
                resourceName=norm,
                updatePersonFields=",".join(update_fields),
                personFields=PERSON_FIELDS,
                body=body,
            )
            .execute()
        )
        _SEARCH_WARMED = False
        normalized = _normalize_person(updated, source="contacts")
        normalized["status"] = "success"
        return normalized
    except HttpError as err:
        return {
            "status": "error",
            "resource_name": norm,
            "error_code": err.resp.status,
            "error": f"Google People API HttpError {err.resp.status}: {err._get_reason()}",
        }


# ── Markdown Formatter ────────────────────────────────────────────────────────

def _format_typed_list_summary(items: list[dict[str, str]], value_key: str = "value") -> str:
    """Render typed entries as compact comma-separated strings (e.g. '555-0100 (mobile)')."""
    parts: list[str] = []
    for item in items:
        raw_val = (item.get(value_key) or "").strip()
        if not raw_val:
            continue
        # Collapse embedded newlines (e.g., multi-line postal formattedValue) so Markdown sub-bullets stay single-line
        val = ", ".join(line.strip() for line in raw_val.splitlines() if line.strip())
        label = (item.get("type") or "").strip()
        parts.append(f"{val} ({label})" if label else val)
    return ", ".join(parts)


def format_contacts_as_markdown(
    contacts: list[dict[str, Any]],
    title: str = "Google Contacts",
    warnings: Optional[list[str]] = None,
) -> str:
    """Format normalized contact dicts into concise, readable Markdown bullets."""
    lines: list[str] = [f"### {title}"]
    for warn in (warnings or []):
        lines.append(f"> Warning: {warn}")

    if not contacts:
        lines.append("*No matching contacts found.*")
        return "\n".join(lines)

    for contact in contacts:
        display_name = contact.get("display_name") or "(Unnamed Contact)"
        badge = " [Other Contact]" if contact.get("source") == "other_contacts" else ""
        res_name = contact.get("resource_name") or ""
        id_suffix = f" (id: `{res_name}`)" if res_name else ""
        lines.append(f"- **{display_name}**{badge}{id_suffix}")

        nickname = contact.get("nickname") or ""
        if nickname:
            lines.append(f"  - *Nickname:* {nickname}")

        phone_str = _format_typed_list_summary(contact.get("phones") or [], value_key="value")
        if phone_str:
            lines.append(f"  - *Phone:* {phone_str}")

        email_str = _format_typed_list_summary(contact.get("emails") or [], value_key="value")
        if email_str:
            lines.append(f"  - *Email:* {email_str}")

        orgs = contact.get("organizations") or []
        if orgs:
            org_parts: list[str] = []
            for o in orgs:
                o_name = (o.get("name") or "").strip()
                o_title = (o.get("title") or "").strip()
                if o_name and o_title:
                    org_parts.append(f"{o_title} @ {o_name}")
                elif o_name or o_title:
                    org_parts.append(o_name or o_title)
            if org_parts:
                lines.append(f"  - *Org:* {', '.join(org_parts)}")

        addr_str = _format_typed_list_summary(contact.get("addresses") or [], value_key="formatted")
        if addr_str:
            lines.append(f"  - *Address:* {addr_str}")

        bday = contact.get("birthday") or ""
        if bday:
            lines.append(f"  - *Birthday:* {bday}")

        url_str = _format_typed_list_summary(contact.get("urls") or [], value_key="value")
        if url_str:
            lines.append(f"  - *URL:* {url_str}")

        notes = contact.get("notes") or ""
        if notes:
            compact_notes = " ".join(notes.splitlines()).strip()
            lines.append(f"  - *Notes:* {compact_notes}")

    return "\n".join(lines)


# ── Interactive CLI Entrypoint ────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Google Contacts (People API v1) CLI for Nexus Engine.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python -m nexus.shared_tools.contacts_engine --auth\n"
            "  python -m nexus.shared_tools.contacts_engine --search 'Jane'\n"
            "  python -m nexus.shared_tools.contacts_engine --list --max 25\n"
            "  python -m nexus.shared_tools.contacts_engine --get people/c1234567890\n"
            "  python -m nexus.shared_tools.contacts_engine --create Jane --family Doe --email work:jane@acme.com --phone mobile:+1-555-0100\n"
        ),
    )
    parser.add_argument("--auth", action="store_true", help="Perform initial OAuth browser authorization")
    parser.add_argument("--search", metavar="QUERY", help="Search My Contacts (and Other Contacts unless --no-other)")
    parser.add_argument("--list", action="store_true", help="List saved Google Contacts")
    parser.add_argument("--get", metavar="RESOURCE_NAME", help="Fetch a single contact by resource name")
    parser.add_argument("--create", metavar="GIVEN_NAME", help="Create a new contact with the given first name")
    parser.add_argument("--family", default="", help="Family/last name for --create")
    parser.add_argument("--email", action="append", default=None, metavar="EMAIL", help="Email (repeatable; optional label like 'work:a@b.com')")
    parser.add_argument("--phone", action="append", default=None, metavar="PHONE", help="Phone (repeatable; optional label like 'mobile:555-0100')")
    parser.add_argument("--company", default="", help="Company/organization name for --create")
    parser.add_argument("--title", default="", help="Job title for --create")
    parser.add_argument("--birthday", default="", help="Birthday ('YYYY-MM-DD', '--MM-DD', or 'MM-DD') for --create")
    parser.add_argument("--notes", default="", help="Notes/biography for --create")
    parser.add_argument("--max", type=int, default=20, help="Maximum contacts to return (default: 20)")
    parser.add_argument("--no-other", action="store_true", help="Exclude Other Contacts from --search")
    parser.add_argument("--include-other", action="store_true", help="Include Other Contacts in --list")
    parser.add_argument("--json", action="store_true", help="Output raw JSON")

    args = parser.parse_args()

    if args.auth:
        print("[Nexus] Authenticating Google Contacts...")
        get_contacts_service(allow_interactive=True)
        print("[Nexus] Contacts authentication successful! Token stored at .secrets/token_contacts.json")
        return

    if args.get:
        res = get_contact(resource_name=args.get)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif res.get("status") == "error":
            print(f"[Nexus] Error: {res.get('error')}")
        else:
            print(format_contacts_as_markdown([res], title=f"Contact: {res.get('display_name')}"))
        return

    if args.create is not None:
        res = create_contact(
            given_name=args.create,
            family_name=args.family,
            emails=args.email,
            phones=args.phone,
            company=args.company,
            job_title=args.title,
            birthday=args.birthday,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif res.get("status") == "error":
            print(f"[Nexus] Contact creation failed: {res.get('error')}")
        else:
            print(f"[Nexus] Contact created: {res.get('display_name')} ({res.get('resource_name')})")
        return

    if args.search is not None:
        res = search_contacts(
            query=args.search,
            max_results=args.max,
            include_other_contacts=not args.no_other,
        )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif res.get("status") == "error":
            print(f"[Nexus] Search failed: {res.get('error')}")
        else:
            print(
                format_contacts_as_markdown(
                    res.get("contacts") or [],
                    title=f"Contacts matching '{args.search}'",
                    warnings=res.get("warnings"),
                )
            )
        return

    # Default action or --list
    res = list_contacts(
        max_results=args.max,
        include_other_contacts=args.include_other,
    )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif res.get("status") == "error":
        print(f"[Nexus] List failed: {res.get('error')}")
    else:
        print(
            format_contacts_as_markdown(
                res.get("contacts") or [],
                title="Google Contacts",
                warnings=res.get("warnings"),
            )
        )


if __name__ == "__main__":
    main()
