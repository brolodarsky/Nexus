"""
test_contacts_engine.py — Unit and integration tests for Google Contacts (People API v1).

Covers input validation/parsing, field-mask isolation for `otherContacts`, `pageSize <= 30` clamping,
deduplication, fallback local substring/phone-digit scanning, fetch-then-merge `etag` updates,
no-delete safety posture, Markdown formatting, and unified `@tool` / `CORE_TOOLS` / `FastMCP` wiring.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from googleapiclient.errors import HttpError

from nexus.shared_tools import contacts_engine


def _make_http_error(status: int, reason: str = "Error") -> HttpError:
    resp = SimpleNamespace(status=status, reason=reason)
    return HttpError(resp=resp, content=b"{}", uri="https://people.googleapis.com/v1/test")


# ── Pure Helpers ──────────────────────────────────────────────────────────────

def test_normalize_resource_name() -> None:
    assert contacts_engine.normalize_resource_name("people/c123") == "people/c123"
    assert contacts_engine.normalize_resource_name("otherContacts/c456") == "otherContacts/c456"
    assert contacts_engine.normalize_resource_name(" c789 ") == "people/c789"

    with pytest.raises(ValueError, match="empty"):
        contacts_engine.normalize_resource_name("   ")
    with pytest.raises(ValueError, match="Invalid"):
        contacts_engine.normalize_resource_name("groups/123")


def test_parse_typed_entries_labels_urls_and_validation() -> None:
    assert contacts_engine.parse_typed_entries(None) == []
    assert contacts_engine.parse_typed_entries("jane@example.com") == [{"value": "jane@example.com"}]
    assert contacts_engine.parse_typed_entries(["work:jane@acme.com", "home:jane@home.org"]) == [
        {"value": "jane@acme.com", "type": "work"},
        {"value": "jane@home.org", "type": "home"},
    ]
    assert contacts_engine.parse_typed_entries(
        ["https://example.com", "linkedin:https://linkedin.com/in/jane", "mailto:hi@acme.com"],
        allow_url_schemes=True,
    ) == [
        {"value": "https://example.com"},
        {"value": "https://linkedin.com/in/jane", "type": "linkedin"},
        {"value": "mailto:hi@acme.com"},
    ]
    assert contacts_engine.parse_typed_entries(
        [{"value": "123 Main St", "type": "home"}],
        value_key="formattedValue",
    ) == [{"formattedValue": "123 Main St", "type": "home"}]

    with pytest.raises(ValueError, match="boolean"):
        contacts_engine.parse_typed_entries([True])
    with pytest.raises(ValueError, match="Unsupported"):
        contacts_engine.parse_typed_entries([12345])


def test_parse_birthday_valid_and_invalid() -> None:
    assert contacts_engine.parse_birthday("1990-05-14") == {"year": 1990, "month": 5, "day": 14}
    assert contacts_engine.parse_birthday("--05-14") == {"month": 5, "day": 14}
    assert contacts_engine.parse_birthday("05-14") == {"month": 5, "day": 14}
    # Leap day without year validates cleanly via leap-year sentinel
    assert contacts_engine.parse_birthday("--02-29") == {"month": 2, "day": 29}

    with pytest.raises(ValueError, match="Invalid birthday"):
        contacts_engine.parse_birthday("05/14/1990")
    with pytest.raises(ValueError, match="Invalid calendar date"):
        contacts_engine.parse_birthday("2026-02-30")


# ── Search, List & Get ────────────────────────────────────────────────────────

def _make_mock_service() -> MagicMock:
    svc = MagicMock()
    svc.people.return_value = MagicMock()
    svc.otherContacts.return_value = MagicMock()
    return svc


def test_search_contacts_masks_clamping_and_dedupe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contacts_engine, "_SEARCH_WARMED", False)
    svc = _make_mock_service()

    my_person = {
        "resourceName": "people/c1",
        "etag": "e1",
        "names": [{"displayName": "Jane Doe", "givenName": "Jane", "familyName": "Doe"}],
        "emailAddresses": [{"value": "jane@acme.com", "type": "work"}],
        "phoneNumbers": [{"value": "+1 (201) 555-4548", "type": "mobile"}],
    }
    dup_other = {
        "resourceName": "otherContacts/o1",
        "names": [{"displayName": "Jane Doe"}],
        "emailAddresses": [{"value": "JANE@ACME.COM"}],
    }
    unique_other = {
        "resourceName": "otherContacts/o2",
        "emailAddresses": [{"value": "jane.other@example.com"}],
    }

    svc.people().searchContacts.return_value.execute.side_effect = [
        {},  # warmup call
        {"results": [{"person": my_person}]},
    ]
    svc.otherContacts().search.return_value.execute.return_value = {
        "results": [{"person": dup_other}, {"person": unique_other}]
    }

    res = contacts_engine.search_contacts("Jane", max_results=50, include_other_contacts=True, service=svc)
    assert res["status"] == "success"
    assert res["warnings"] == []
    assert [c["resource_name"] for c in res["contacts"]] == ["people/c1", "otherContacts/o2"]
    assert res["contacts"][0]["source"] == "contacts"
    assert res["contacts"][1]["source"] == "other_contacts"
    assert res["contacts"][1]["display_name"] == "jane.other@example.com"

    # Verify pageSize clamped to <= 30 and exact distinct masks passed
    real_search_call = svc.people().searchContacts.call_args_list[1].kwargs
    assert real_search_call["pageSize"] == 30
    assert real_search_call["readMask"] == contacts_engine.PERSON_FIELDS

    other_call = svc.otherContacts().search.call_args.kwargs
    assert other_call["pageSize"] == 30
    assert other_call["readMask"] == contacts_engine.OTHER_CONTACTS_READ_MASK
    for forbidden in ("organizations", "biographies", "addresses", "birthdays", "urls", "nicknames"):
        assert forbidden not in other_call["readMask"]


def test_search_contacts_other_contacts_403_nonfatal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contacts_engine, "_SEARCH_WARMED", True)
    svc = _make_mock_service()
    svc.people().searchContacts.return_value.execute.return_value = {
        "results": [
            {"person": {"resourceName": "people/c1", "names": [{"displayName": "Bob Smith"}]}}
        ]
    }
    svc.otherContacts().search.return_value.execute.side_effect = _make_http_error(403, "Forbidden")

    res = contacts_engine.search_contacts("Bob", include_other_contacts=True, service=svc)
    assert res["status"] == "success"
    assert len(res["contacts"]) == 1
    assert res["contacts"][0]["display_name"] == "Bob Smith"
    assert len(res["warnings"]) == 1
    assert "403" in res["warnings"][0]


def test_search_contacts_fallback_local_phone_digits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contacts_engine, "_SEARCH_WARMED", True)
    svc = _make_mock_service()
    svc.people().searchContacts.return_value.execute.return_value = {"results": []}
    svc.people().connections().list.return_value.execute.return_value = {
        "connections": [
            {
                "resourceName": "people/c10",
                "names": [{"displayName": "Availity Support"}],
                "phoneNumbers": [{"value": "+1 (800) 282-4548"}],
            },
            {
                "resourceName": "people/c11",
                "names": [{"displayName": "Someone Else"}],
                "phoneNumbers": [{"value": "+1 (555) 111-2222"}],
            },
        ]
    }

    res = contacts_engine.search_contacts("282-4548", include_other_contacts=False, service=svc)
    assert res["status"] == "success"
    assert [c["resource_name"] for c in res["contacts"]] == ["people/c10"]


def test_search_contacts_empty_query_delegates_to_list() -> None:
    svc = _make_mock_service()
    svc.people().connections().list.return_value.execute.return_value = {
        "connections": [{"resourceName": "people/c1", "names": [{"displayName": "Alice"}]}],
        "totalPeople": 1,
    }

    res = contacts_engine.search_contacts("   ", max_results=10, service=svc)
    assert res["status"] == "success"
    assert res["total_people"] == 1
    assert res["contacts"][0]["display_name"] == "Alice"
    svc.people().searchContacts.assert_not_called()


def test_get_contact_masks_and_404() -> None:
    svc = _make_mock_service()
    svc.people().get.return_value.execute.return_value = {
        "resourceName": "otherContacts/o9",
        "emailAddresses": [{"value": "x@y.com"}],
    }
    res = contacts_engine.get_contact("otherContacts/o9", service=svc)
    assert res["status"] == "success"
    assert res["source"] == "other_contacts"
    assert svc.people().get.call_args.kwargs["personFields"] == contacts_engine.OTHER_CONTACTS_READ_MASK

    svc.people().get.return_value.execute.side_effect = _make_http_error(404, "Not Found")
    err_res = contacts_engine.get_contact("people/missing", service=svc)
    assert err_res["status"] == "error"
    assert err_res["error_code"] == 404


# ── Create & Update (No Delete) ───────────────────────────────────────────────

def test_no_delete_function_or_tool_exposed() -> None:
    from nexus.agent.graph import TOOLS

    assert not hasattr(contacts_engine, "delete_contact")
    assert "delete_contact" not in {t.name for t in TOOLS}


def test_create_contact_validation_and_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contacts_engine, "_SEARCH_WARMED", True)

    # Validation happens locally before opening any service client
    bad_empty = contacts_engine.create_contact()
    assert bad_empty["status"] == "error"
    bad_bday = contacts_engine.create_contact(given_name="Jane", birthday="bad-date")
    assert bad_bday["status"] == "error"

    svc = _make_mock_service()
    svc.people().createContact.return_value.execute.return_value = {
        "resourceName": "people/c99",
        "etag": "e99",
        "names": [{"displayName": "Jane Doe", "givenName": "Jane", "familyName": "Doe"}],
        "emailAddresses": [{"value": "jane@acme.com", "type": "work"}],
        "phoneNumbers": [{"value": "+1-555-0100", "type": "mobile"}],
    }

    res = contacts_engine.create_contact(
        given_name="Jane",
        family_name="Doe",
        emails=["work:jane@acme.com"],
        phones=["mobile:+1-555-0100"],
        company="Acme",
        job_title="Engineer",
        birthday="1992-07-04",
        notes="Met at meetup",
        urls=["https://acme.com"],
        nickname="JD",
        service=svc,
    )
    assert res["status"] == "success"
    assert res["resource_name"] == "people/c99"
    assert contacts_engine._SEARCH_WARMED is False

    body = svc.people().createContact.call_args.kwargs["body"]
    assert body["names"] == [{"givenName": "Jane", "familyName": "Doe"}]
    assert body["emailAddresses"] == [{"value": "jane@acme.com", "type": "work"}]
    assert body["phoneNumbers"] == [{"value": "+1-555-0100", "type": "mobile"}]
    assert body["organizations"] == [{"name": "Acme", "title": "Engineer"}]
    assert body["birthdays"] == [{"date": {"year": 1992, "month": 7, "day": 4}}]
    assert body["biographies"] == [{"value": "Met at meetup", "contentType": "TEXT_PLAIN"}]
    assert body["urls"] == [{"value": "https://acme.com"}]
    assert body["nicknames"] == [{"value": "JD"}]


def test_update_contact_fetch_merge_and_guards() -> None:
    # Rejects Other Contacts and empty updates without hitting API
    other_err = contacts_engine.update_contact("otherContacts/o1", notes="hi")
    assert other_err["status"] == "error"
    assert "create_contact()" in other_err["error"]

    empty_err = contacts_engine.update_contact("people/c1")
    assert empty_err["status"] == "error"

    svc = _make_mock_service()
    existing = {
        "resourceName": "people/c1",
        "etag": "etag-live-1",
        "names": [{"givenName": "Jane", "familyName": "Doe"}],
        "organizations": [{"name": "Acme", "title": "Analyst"}],
        "phoneNumbers": [{"value": "+1 (555) 010-0001", "type": "mobile"}],
        "emailAddresses": [{"value": "jane@acme.com", "type": "work"}],
    }
    svc.people().get.return_value.execute.return_value = existing
    svc.people().updateContact.return_value.execute.return_value = {
        **existing,
        "names": [{"displayName": "Jane Smith", "givenName": "Jane", "familyName": "Smith"}],
    }

    res = contacts_engine.update_contact(
        "people/c1",
        family_name="Smith",
        job_title="Senior Analyst",
        phones=["+1-555-010-0001", "work:+1-555-010-0002"],  # first dupes by digits
        notes="",  # explicit clear
        service=svc,
    )
    assert res["status"] == "success"
    kwargs = svc.people().updateContact.call_args.kwargs
    body = kwargs["body"]
    assert body["etag"] == "etag-live-1"
    assert body["names"] == [{"givenName": "Jane", "familyName": "Smith"}]
    assert body["organizations"] == [{"name": "Acme", "title": "Senior Analyst"}]
    assert body["phoneNumbers"] == [
        {"value": "+1 (555) 010-0001", "type": "mobile"},
        {"value": "+1-555-010-0002", "type": "work"},
    ]
    assert body["biographies"] == []
    assert set(kwargs["updatePersonFields"].split(",")) == {
        "names",
        "organizations",
        "phoneNumbers",
        "biographies",
    }

    # replace_lists=True overwrites/clears list fields cleanly
    contacts_engine.update_contact("people/c1", emails=[], replace_lists=True, service=svc)
    replace_kwargs = svc.people().updateContact.call_args.kwargs
    assert replace_kwargs["body"]["emailAddresses"] == []
    assert replace_kwargs["updatePersonFields"] == "emailAddresses"


# ── Formatter & Unified Tool Wiring ───────────────────────────────────────────

def test_format_contacts_as_markdown() -> None:
    empty_md = contacts_engine.format_contacts_as_markdown([], title="Results", warnings=["Skipped Other"])
    assert "### Results" in empty_md
    assert "> Warning: Skipped Other" in empty_md
    assert "No matching contacts" in empty_md

    md = contacts_engine.format_contacts_as_markdown(
        [
            {
                "resource_name": "otherContacts/o2",
                "source": "other_contacts",
                "display_name": "Sam Lee",
                "emails": [{"value": "sam@example.com", "type": "work"}],
                "phones": [],
                "organizations": [{"name": "Acme", "title": "PM"}],
                "addresses": [{"formatted": "5945 SE Aldercrest Rd\nMilwaukie, OR 97267\nUS", "type": "home"}],
            }
        ],
        title="Contacts matching 'Sam'",
    )
    assert "- **Sam Lee** [Other Contact] (id: `otherContacts/o2`)" in md
    assert "  - *Email:* sam@example.com (work)" in md
    assert "  - *Org:* PM @ Acme" in md
    assert "  - *Address:* 5945 SE Aldercrest Rd, Milwaukie, OR 97267, US (home)" in md
    assert "*Phone:*" not in md


def test_contacts_tool_wrappers_and_registry_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    from nexus.agent.graph import TOOLS
    from nexus.agent.runtime import CORE_TOOLS, SUBAGENT_TOOLS_READONLY
    from nexus.mcp.server import mcp
    from nexus.shared_tools.shared import create_contact, search_contacts, update_contact

    core_names = {t.name for t in CORE_TOOLS}
    all_names = {t.name for t in TOOLS}
    ro_names = {t.name for t in SUBAGENT_TOOLS_READONLY}
    mcp_names = {t.name for t in mcp._tool_manager.list_tools()}

    for name in ("search_contacts", "create_contact", "update_contact"):
        assert name in core_names
        assert name in all_names
        assert name in mcp_names

    assert "search_contacts" in ro_names
    assert "create_contact" not in ro_names
    assert "update_contact" not in ro_names

    monkeypatch.setattr(
        contacts_engine,
        "get_contact",
        lambda resource_name: {
            "status": "success",
            "resource_name": resource_name,
            "source": "contacts",
            "display_name": "Jane Doe",
            "emails": [{"value": "jane@acme.com", "type": "work"}],
            "phones": [],
        },
    )
    monkeypatch.setattr(
        contacts_engine,
        "create_contact",
        lambda **kwargs: {
            "status": "success",
            "resource_name": "people/c77",
            "display_name": f"{kwargs['given_name']} {kwargs['family_name']}".strip(),
            "phones": [{"value": "555-0100"}],
            "emails": [],
        },
    )
    monkeypatch.setattr(
        contacts_engine,
        "update_contact",
        lambda **kwargs: {
            "status": "success",
            "resource_name": kwargs["resource_name"],
            "display_name": "Jane Updated",
        },
    )

    get_out = search_contacts.invoke({"resource_name": "people/c77"})
    assert "Jane Doe" in get_out and "people/c77" in get_out

    create_out = create_contact.invoke({"given_name": "Jane", "family_name": "Doe", "phones": ["555-0100"]})
    assert "Contact created: Jane Doe" in create_out and "555-0100" in create_out

    update_out = update_contact.invoke({"resource_name": "people/c77", "company": "NewCo"})
    assert "Contact updated: Jane Updated" in update_out
