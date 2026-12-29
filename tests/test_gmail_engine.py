"""
test_gmail_engine.py — Unit tests for Gmail Engine account-alias safety, headless OAuth guards, and fetch_emails resilience.
"""

import base64
import email as email_lib
import email.policy
import json
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from nexus.core import chats_db, conversation_cache
from nexus.core.google_auth import get_google_credentials
from nexus.core.hitl_queue import reset_hitl_execution_context, set_hitl_execution_context
from nexus.shared_tools import gmail_engine
from nexus.shared_tools.shared import fetch_emails


def test_reserved_all_alias_ignored_in_discovery_and_rejected_for_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Ensure token_gmail_all.json and 'all' entries can never register as a real account or trigger recursion."""
    secrets_dir = tmp_path / ".secrets"
    secrets_dir.mkdir()
    (secrets_dir / "token_gmail.json").write_text("{}", encoding="utf-8")
    (secrets_dir / "token_gmail_all.json").write_text("{}", encoding="utf-8")
    (secrets_dir / "token_gmail_work@example.com.json").write_text("{}", encoding="utf-8")
    (secrets_dir / "gmail_accounts.json").write_text(
        json.dumps({"all": "token_gmail_all.json", "work@example.com": "token_gmail_work@example.com.json"}),
        encoding="utf-8",
    )

    monkeypatch.setattr(gmail_engine, "SECRETS_DIR", str(secrets_dir))
    monkeypatch.setattr(gmail_engine, "ACCOUNTS_MAP_FILE", str(secrets_dir / "gmail_accounts.json"))

    acct_map = gmail_engine.load_accounts_map()
    assert "all" not in {k.lower() for k in acct_map}
    assert "work@example.com" in acct_map

    available = gmail_engine.list_available_accounts(secrets_dir=str(secrets_dir))
    assert "all" not in {a.lower() for a in available}
    assert "work@example.com" in available
    assert "default" in available

    with pytest.raises(ValueError, match="reserved"):
        gmail_engine.get_token_filename("all")
    with pytest.raises(ValueError, match="reserved"):
        gmail_engine.authenticate_account("ALL")
    with pytest.raises(ValueError, match="concrete account"):
        gmail_engine.get_gmail_service("all")


def test_list_messages_and_list_labels_all_aggregate_without_recursion(monkeypatch: pytest.MonkeyPatch):
    """Verify account='all' aggregates concrete accounts safely and surfaces errors when all accounts fail."""
    # Even if list_available_accounts were somehow mocked to include 'all', list_messages must filter it out
    monkeypatch.setattr(gmail_engine, "list_available_accounts", lambda: ["all", "acc1@x.com", "acc2@x.com"])

    fake_svc = MagicMock()
    fake_svc.users.return_value.labels.return_value.list.return_value.execute.return_value = {
        "labels": [{"id": "Label_1", "name": "Jobs", "type": "user"}]
    }
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": fake_svc)
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": f"token_gmail_{account}.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: acc)

    labels = gmail_engine.list_labels(account="all")
    assert len(labels) == 2
    assert {l["account"] for l in labels} == {"acc1@x.com", "acc2@x.com"}

    # Test real list_messages('all') delegating to failing single-account calls via get_gmail_service error
    monkeypatch.setattr(
        gmail_engine,
        "get_gmail_service",
        lambda account="default": (_ for _ in ()).throw(RuntimeError(f"auth failed for {account}")),
    )
    with pytest.raises(RuntimeError, match="failed across all accounts"):
        gmail_engine.list_messages(query="from:recruiter", max_results=5, account="all")


def test_google_auth_headless_guard_and_refresh_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify non-interactive auth raises cleanly instead of launching a browser, and refreshed tokens persist."""
    secrets_dir = tmp_path / ".secrets"
    secrets_dir.mkdir()

    # 1. Missing token with allow_interactive=False must raise RuntimeError immediately
    with pytest.raises(RuntimeError, match="interactive browser login is disabled"):
        get_google_credentials(
            scopes=["https://www.googleapis.com/auth/gmail.modify"],
            secrets_dir=str(secrets_dir),
            token_filename="token_missing.json",
            allow_interactive=False,
        )

    # 2. Expired token with refresh_token refreshes and writes updated JSON back to disk
    token_path = secrets_dir / "token_gmail.json"
    token_path.write_text("{}", encoding="utf-8")

    fake_creds = MagicMock()
    fake_creds.valid = False
    fake_creds.expired = True
    fake_creds.refresh_token = "refresh_123"
    fake_creds.to_json.return_value = json.dumps({"token": "fresh_tok", "refresh_token": "refresh_123"})

    def do_refresh(_req):
        fake_creds.valid = True
        fake_creds.expired = False

    fake_creds.refresh.side_effect = do_refresh

    with patch("nexus.core.google_auth.Credentials.from_authorized_user_file", return_value=fake_creds):
        res = get_google_credentials(
            scopes=["https://www.googleapis.com/auth/gmail.modify"],
            secrets_dir=str(secrets_dir),
            token_filename="token_gmail.json",
            allow_interactive=False,
        )

    assert res is fake_creds
    assert json.loads(token_path.read_text(encoding="utf-8"))["token"] == "fresh_tok"


def test_list_messages_all_deduplicates_by_id_and_prefers_email_alias(monkeypatch: pytest.MonkeyPatch):
    """Verify list_messages(account='all') deduplicates identical IDs across aliased tokens without halving max_results."""
    monkeypatch.setattr(
        gmail_engine,
        "list_available_accounts",
        lambda: ["default", "williamvolodarsky@gmail.com"],
    )

    # Simulate two aliased tokens pointing to the same mailbox returning overlapping messages
    def fake_single_list(query="", max_results=10, account="default", service=None, include_archived=False):
        if account == "default":
            return [
                {"id": "m1", "account": "default", "date": "2026-11-25T10:00:00-05:00", "subject": "One"},
                {"id": "m2", "account": "default", "date": "2026-11-24T10:00:00-05:00", "subject": "Two"},
            ]
        return [
            {"id": "m1", "account": "williamvolodarsky@gmail.com", "date": "2026-11-25T10:00:00-05:00", "subject": "One"},
            {"id": "m2", "account": "williamvolodarsky@gmail.com", "date": "2026-11-24T10:00:00-05:00", "subject": "Two"},
            {"id": "m3", "account": "williamvolodarsky@gmail.com", "date": "2026-11-23T10:00:00-05:00", "subject": "Three"},
        ]

    # Only intercept recursive single-account calls; let account='all' execute real aggregation logic
    orig_list = gmail_engine.list_messages

    def wrapper(query="", max_results=10, account="default", service=None, include_archived=False):
        if account.lower() == "all":
            return orig_list(query=query, max_results=max_results, account=account, service=service, include_archived=include_archived)
        return fake_single_list(query=query, max_results=max_results, account=account, service=service, include_archived=include_archived)

    monkeypatch.setattr(gmail_engine, "list_messages", wrapper)

    results = gmail_engine.list_messages(max_results=3, account="all")
    assert [r["id"] for r in results] == ["m1", "m2", "m3"]
    # Overlapping 'default' alias entries upgraded in place to verified email address
    assert results[0]["account"] == "williamvolodarsky@gmail.com"
    assert results[1]["account"] == "williamvolodarsky@gmail.com"


def test_fetch_emails_two_phase_scan_selective_hydration_and_body_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify default metadata scan, explicit include_body=True 20-cap, and message_ids=[...] batch hydration."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "test_chats.db")
    chats_db.init_db()
    summaries = [
        {
            "id": f"msg_{i}",
            "account": "default",
            "thread_id": f"th_{i}",
            "date": f"2026-11-16T12:{i:02d}:00-05:00",
            "sender": f"sender{i}@example.com",
            "subject": f"Subject {i}",
            "snippet": f"Snippet {i}",
            "labels": ["INBOX", "UNREAD"] if i % 2 == 0 else ["INBOX"],
        }
        for i in range(25)
    ]

    recorded_list_calls: list[dict] = []

    def fake_list_messages(query="", max_results=10, account="default", include_archived=False):
        recorded_list_calls.append({
            "query": query,
            "max_results": max_results,
            "account": account,
            "include_archived": include_archived,
        })
        return summaries

    monkeypatch.setattr(gmail_engine, "list_messages", fake_list_messages)
    monkeypatch.setattr(gmail_engine, "list_available_accounts", lambda: ["acc1@x.com", "acc2@x.com"])

    service_calls = 0

    def fake_get_service(account="default"):
        nonlocal service_calls
        service_calls += 1
        return MagicMock()

    def fake_get_message(message_id, account="default", service=None):
        assert service is not None, "fetch_emails must pass cached service into get_message"
        if message_id == "msg_3":
            raise RuntimeError("HttpError 403 rateLimitExceeded")
        if message_id == "msg_acc2" and account == "acc1@x.com":
            raise RuntimeError("HttpError 404 Not Found")
        return {
            "id": message_id,
            "account": account,
            "thread_id": f"th_{message_id}",
            "subject": f"Full {message_id}",
            "sender": "sender@example.com",
            "date": "2026-11-16T12:00:00-05:00",
            "labels": ["INBOX", "UNREAD"],
            "body": f"Body for {message_id}",
        }

    monkeypatch.setattr(gmail_engine, "get_gmail_service", fake_get_service)
    monkeypatch.setattr(gmail_engine, "get_message", fake_get_message)

    # 1. Default scan mode returns metadata + snippets without calling get_message or creating services
    scan_items = json.loads(fetch_emails.invoke({"count": 25, "account": "all"}))
    assert len(scan_items) == 25
    assert service_calls == 0
    assert "body" not in scan_items[0]
    assert "body_omitted_reason" not in scan_items[0]
    assert scan_items[0]["snippet"] == "Snippet 0"

    # 2. Explicit include_body=True hydrates up to 20 bodies, caches service, and degrades msg_3 cleanly
    raw_json = fetch_emails.invoke({"count": 25, "account": "all", "include_body": True})
    items = json.loads(raw_json)

    assert recorded_list_calls == [
        {"query": "", "max_results": 25, "account": "all", "include_archived": False},
        {"query": "", "max_results": 25, "account": "all", "include_archived": False},
    ]
    assert len(items) == 25
    # Only 1 service built for all 20 hydrated messages on 'default'
    assert service_calls == 1
    assert items[0]["body"] == "Body for msg_0"
    assert items[0]["labels"] == ["INBOX", "UNREAD"]
    assert items[0]["cache_key"] == "cache://email/msg_0"
    assert "body_error" in items[3]
    assert items[3]["snippet"] == "Snippet 3"
    # Items 20..24 omitted body cleanly with message_ids hint
    assert "body" not in items[20]
    assert items[20]["snippet"] == "Snippet 20"
    assert "message_ids=['msg_20']" in items[20]["body_omitted_reason"]

    # 3. Selective batch hydration via message_ids skips list_messages, deduplicates IDs, and resolves across accounts
    batch_items = json.loads(
        fetch_emails.invoke({"message_ids": ["msg_0", "msg_acc2", "msg_0", "msg_3"], "account": "all"})
    )
    assert len(recorded_list_calls) == 2  # list_messages NOT called again
    assert [b["id"] for b in batch_items] == ["msg_0", "msg_acc2", "msg_3"]
    assert batch_items[0]["body"] == "Body for msg_0"
    assert batch_items[0]["account"] == "acc1@x.com"
    assert batch_items[1]["body"] == "Body for msg_acc2"
    assert batch_items[1]["account"] == "acc2@x.com"
    assert "body_error" in batch_items[2]


def test_build_effective_query_and_list_messages_archive_options(monkeypatch: pytest.MonkeyPatch):
    """Verify inbox-default (all labels, no archived) and include_archived=True (all mail)."""
    assert gmail_engine._build_effective_query("", include_archived=False) == "in:inbox"
    assert (
        gmail_engine._build_effective_query("from:openai.com newer_than:7d", include_archived=False)
        == "in:inbox (from:openai.com newer_than:7d)"
    )
    assert (
        gmail_engine._build_effective_query("from:a OR from:b", include_archived=False)
        == "in:inbox (from:a OR from:b)"
    )
    assert gmail_engine._build_effective_query("in:sent", include_archived=False) == "in:sent"
    assert gmail_engine._build_effective_query("in:anywhere from:x", include_archived=False) == "in:anywhere from:x"
    assert gmail_engine._build_effective_query("from:openai.com", include_archived=True) == "from:openai.com"
    assert gmail_engine._build_effective_query("", include_archived=True) == ""

    captured_kwargs: list[dict] = []

    def fake_list_call(**kwargs):
        captured_kwargs.append(kwargs)
        mock_exec = MagicMock()
        mock_exec.execute.return_value = {"messages": []}
        return mock_exec

    fake_svc = MagicMock()
    fake_svc.users.return_value.messages.return_value.list.side_effect = fake_list_call

    monkeypatch.setattr(gmail_engine, "list_available_accounts", lambda: ["acc1@x.com"])
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": fake_svc)
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": f"token_gmail_{account}.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: acc)

    # Default call: sweeps all of in:inbox regardless of labels
    gmail_engine.list_messages(account="all")
    # Explicit query with include_archived=True: passes raw query with no inbox restriction
    gmail_engine.list_messages(query="from:recruiter", account="all", include_archived=True)
    # Empty query with include_archived=True: omits `q` entirely to fetch all non-spam/trash mail
    gmail_engine.list_messages(query="", account="all", include_archived=True)

    assert captured_kwargs == [
        {"userId": "me", "maxResults": 10, "q": "in:inbox"},
        {"userId": "me", "maxResults": 10, "q": "from:recruiter"},
        {"userId": "me", "maxResults": 10},
    ]


def test_fetch_emails_and_cli_forward_include_archived(monkeypatch: pytest.MonkeyPatch, capsys):
    """Verify fetch_emails and CLI --list/--search/--include-archived forward query & archive flags cleanly."""
    seen: list[dict] = []

    def fake_list_messages(query="", max_results=10, account="default", include_archived=False):
        seen.append({
            "query": query,
            "max_results": max_results,
            "account": account,
            "include_archived": include_archived,
        })
        return []

    monkeypatch.setattr(gmail_engine, "list_messages", fake_list_messages)

    res = json.loads(fetch_emails.invoke({"query": "subject:offer", "count": 7, "include_archived": True}))
    assert res == []

    monkeypatch.setattr("sys.argv", ["gmail_engine", "--list", "12", "--account", "all"])
    gmail_engine.main()
    capsys.readouterr()

    monkeypatch.setattr(
        "sys.argv",
        ["gmail_engine", "--search", "from:greenhouse.io", "--max", "15", "--include-archived"],
    )
    gmail_engine.main()
    capsys.readouterr()

    assert seen == [
        {"query": "subject:offer", "max_results": 7, "account": "all", "include_archived": True},
        {"query": "", "max_results": 12, "account": "all", "include_archived": False},
        {"query": "from:greenhouse.io", "max_results": 15, "account": "default", "include_archived": True},
    ]


def _make_raw_gmail_response(mime_msg: EmailMessage, msg_id: str = "msg_mime_1") -> dict:
    """Encode an EmailMessage into the base64url payload shape returned by Gmail `format='raw'`."""
    encoded = base64.urlsafe_b64encode(mime_msg.as_bytes()).decode("ascii")
    return {
        "id": msg_id,
        "threadId": "th_mime_1",
        "internalDate": "1764000000000",
        "labelIds": ["INBOX", "UNREAD"],
        "raw": encoded,
    }


def test_get_message_surfaces_attachments_inline_media_html_images_and_skips_pixels(
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify non-plain-text MIME parts, meaningful HTML images/media, and pixel filtering."""
    msg = EmailMessage()
    msg["From"] = "Recruiter <recruiter@example.com>"
    msg["To"] = "williamvolodarsky@gmail.com"
    msg["Subject"] = "Offer & Onboarding Packet"
    msg["Message-ID"] = "<offer-1@example.com>"
    msg.set_content("Plain fallback body.")

    html_body = """
    <html><body>
      <p>Hi William, please review the chart below:</p>
      <img src="https://track.example.com/open.png" width="1" height="1" alt="">
      <img src="https://track.example.com/hidden.png" style="display:none; width:10px; height:10px;">
      <img src="https://example.com/chart.png" alt="Q4 Growth Chart">
      <a href="https://example.com/portal"><img src="https://example.com/btn.png" alt="Open Portal"></a>
      <img src="cid:img123">
      <iframe title="Onboarding Walkthrough" src="https://example.com/embed"></iframe>
      <svg role="img" aria-label="Company Crest"><path d="M0 0"/></svg>
    </body></html>
    """
    msg.add_alternative(html_body, subtype="html")
    # Attach inline PNG referenced by cid:img123 on the HTML alternative part
    html_part = msg.get_payload()[1]
    html_part.add_related(
        b"\x89PNG\r\n\x1a\n" + b"0" * 120,
        maintype="image",
        subtype="png",
        cid="<img123>",
        filename="screenshot.png",
    )
    # Explicit PDF attachment
    msg.add_attachment(
        b"%PDF-1.4\n" + b"x" * 2048,
        maintype="application",
        subtype="pdf",
        filename="Offer_Letter.pdf",
    )
    # Unnamed text/calendar invite part (no filename)
    msg.add_attachment(
        "BEGIN:VCALENDAR\nMETHOD:REQUEST\nEND:VCALENDAR",
        subtype="calendar",
    )

    fake_svc = MagicMock()
    fake_svc.users.return_value.messages.return_value.get.return_value.execute.return_value = (
        _make_raw_gmail_response(msg)
    )
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": "token_gmail.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: acc)

    parsed = gmail_engine.get_message("msg_mime_1", account="default", service=fake_svc)

    # 1. Structured attachments include both Offer_Letter.pdf and unnamed text/calendar
    assert len(parsed["attachments"]) == 2
    by_mime = {a["mime_type"]: a for a in parsed["attachments"]}
    assert by_mime["application/pdf"]["filename"] == "Offer_Letter.pdf"
    assert by_mime["application/pdf"]["size_bytes"] > 2000
    assert by_mime["text/calendar"]["filename"] == "(unnamed)"

    # 2. Inline MIME media carries Content-ID and size metadata
    assert len(parsed["inline_media"]) == 1
    assert parsed["inline_media"][0]["filename"] == "screenshot.png"
    assert parsed["inline_media"][0]["content_id"] == "img123"

    # 3. Markdown body includes meaningful image/media placeholders and preserves link text, while skipping pixels
    assert "[Image: Q4 Growth Chart]" in parsed["body"]
    assert "[Open Portal](https://example.com/portal)" in parsed["body"]
    assert "[Inline Image: screenshot.png (image/png," in parsed["body"]
    assert "[Embedded Iframe: Onboarding Walkthrough]" in parsed["body"]
    assert "[SVG Graphic: Company Crest]" in parsed["body"]
    assert "track.example.com" not in parsed["body"]

    # 4. Non-text notice summarizes all non-plain-text elements and caveats binary/visual inspection
    assert parsed["has_non_text_content"] is True
    notice = parsed["non_text_notice"]
    assert "Offer_Letter.pdf (application/pdf" in notice
    assert "calendar invite: (unnamed) (text/calendar" in notice
    assert "screenshot.png (image/png" in notice
    assert "HTML image(s)" in notice
    assert "embedded HTML media" in notice
    assert "not extracted or visually inspected" in notice

    # 5. Markdown rendering surfaces Attachments and Non-Text Notice headers
    rendered_md = gmail_engine.message_to_markdown(parsed)
    assert "**Attachments:** Offer_Letter.pdf (application/pdf," in rendered_md
    assert "**Non-Text Notice:** Email contains non-plain-text content" in rendered_md


def test_get_message_plain_text_has_no_notice_and_image_only_has_placeholder(monkeypatch: pytest.MonkeyPatch):
    """Verify pure plain-text emails stay clean while image-only MIME emails avoid misleading empty-body messages."""
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": "token_gmail.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: acc)

    plain_msg = EmailMessage()
    plain_msg["From"] = "friend@example.com"
    plain_msg["To"] = "me@example.com"
    plain_msg["Subject"] = "Quick check-in"
    plain_msg.set_content("Just plain text here.")

    svc_plain = MagicMock()
    svc_plain.users.return_value.messages.return_value.get.return_value.execute.return_value = (
        _make_raw_gmail_response(plain_msg, "msg_plain")
    )
    res_plain = gmail_engine.get_message("msg_plain", service=svc_plain)
    assert res_plain["attachments"] == []
    assert res_plain["inline_media"] == []
    assert res_plain["has_non_text_content"] is False
    assert res_plain["non_text_notice"] == ""

    img_only = EmailMessage()
    img_only["From"] = "flyer@example.com"
    img_only["To"] = "me@example.com"
    img_only["Subject"] = "Event Flyer"
    img_only.set_content(b"\x89PNG\r\n\x1a\n" + b"1" * 64, maintype="image", subtype="png", filename="flyer.png")

    svc_img = MagicMock()
    svc_img.users.return_value.messages.return_value.get.return_value.execute.return_value = (
        _make_raw_gmail_response(img_only, "msg_img_only")
    )
    res_img = gmail_engine.get_message("msg_img_only", service=svc_img)
    assert res_img["has_non_text_content"] is True
    assert "non_text_notice" in res_img["body"]
    assert "flyer.png (image/png" in res_img["non_text_notice"]


def test_fetch_emails_propagates_non_text_metadata_and_caches_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify fetch_emails surfaces non-text notices/attachments in JSON + cache:// while keeping plain text lean."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "test_chats.db")
    chats_db.init_db()

    monkeypatch.setattr(
        gmail_engine,
        "list_messages",
        lambda **_kw: [
            {"id": "msg_att", "account": "default", "thread_id": "th_1", "subject": "With PDF", "labels": ["INBOX"]},
            {"id": "msg_txt", "account": "default", "thread_id": "th_2", "subject": "Plain", "labels": ["INBOX"]},
        ],
    )
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": MagicMock())

    def fake_get_msg(message_id, account="default", service=None):
        if message_id == "msg_att":
            return {
                "id": "msg_att",
                "account": "default",
                "thread_id": "th_1",
                "subject": "With PDF",
                "sender": "hr@example.com",
                "date": "2026-11-25",
                "labels": ["INBOX"],
                "attachments": [{"filename": "contract.pdf", "mime_type": "application/pdf", "size_bytes": 1024, "size": "1.0 KB", "disposition": "attachment"}],
                "inline_media": [{"filename": "logo.png", "mime_type": "image/png", "size_bytes": 500, "size": "500 B", "disposition": "inline", "content_id": "logo1"}],
                "has_non_text_content": True,
                "non_text_notice": "Email contains non-plain-text content — 1 attachment(s): contract.pdf (application/pdf, 1.0 KB).",
                "body": "See attached contract.",
            }
        return {
            "id": "msg_txt",
            "account": "default",
            "thread_id": "th_2",
            "subject": "Plain",
            "sender": "bob@example.com",
            "date": "2026-11-25",
            "labels": ["INBOX"],
            "attachments": [],
            "inline_media": [],
            "has_non_text_content": False,
            "non_text_notice": "",
            "body": "Hello world.",
        }

    monkeypatch.setattr(gmail_engine, "get_message", fake_get_msg)
    tok = set_hitl_execution_context(conversation_id="conv-att-test", thread_id="conv-att-test")
    try:
        items = json.loads(fetch_emails.invoke({"count": 2, "include_body": True}))
        assert len(items) == 2
        assert items[0]["attachments"][0]["filename"] == "contract.pdf"
        assert items[0]["inline_media"][0]["filename"] == "logo.png"
        assert "contract.pdf" in items[0]["non_text_notice"]
        # Pure plain-text email omits empty non-text keys
        assert "attachments" not in items[1]
        assert "non_text_notice" not in items[1]

        cached = conversation_cache.get_capture("conv-att-test", "cache://email/msg_att")
        assert cached is not None
        assert "**Attachments:** contract.pdf (application/pdf, 1.0 KB)" in cached["content"]
        assert "**Non-Text Notice:**" in cached["content"]

        # Verify message_ids batch mode also preserves attachments & non-text notices
        batch_items = json.loads(fetch_emails.invoke({"message_ids": ["msg_att"]}))
        assert len(batch_items) == 1
        assert batch_items[0]["attachments"][0]["filename"] == "contract.pdf"
        assert "contract.pdf" in batch_items[0]["non_text_notice"]
    finally:
        reset_hitl_execution_context(tok)


def test_list_send_as_aliases_and_create_draft_send_as(monkeypatch: pytest.MonkeyPatch, capsys):
    """Verify Send-As listing, verification guards, auto-account routing with 'all', and CLI flags."""
    aliases_by_account = {
        "williamvolodarsky@gmail.com": [
            {
                "sendAsEmail": "williamvolodarsky@gmail.com",
                "displayName": "",
                "isDefault": True,
                "isPrimary": True,
            },
            {
                "sendAsEmail": "bill@williamvolodarsky.com",
                "displayName": "William Volodarsky",
                "isDefault": False,
                "isPrimary": False,
                "verificationStatus": "accepted",
            },
            {
                "sendAsEmail": "pending@williamvolodarsky.com",
                "displayName": "Pending",
                "isDefault": False,
                "isPrimary": False,
                "verificationStatus": "pending",
            },
        ],
        "wv@fordham.edu": [
            {
                "sendAsEmail": "wv@fordham.edu",
                "displayName": "William V",
                "isDefault": True,
                "isPrimary": True,
            }
        ],
    }
    draft_payloads: list[tuple[str, dict]] = []

    def make_service(acc_name: str):
        svc = MagicMock()
        svc.users.return_value.settings.return_value.sendAs.return_value.list.return_value.execute.return_value = {
            "sendAs": aliases_by_account[acc_name]
        }

        def fake_create_draft(userId="me", body=None):
            draft_payloads.append((acc_name, body))
            mock_exec = MagicMock()
            mock_exec.execute.return_value = {
                "id": f"draft_{len(draft_payloads)}",
                "message": {"id": f"msg_{len(draft_payloads)}", "threadId": "th_new"},
            }
            return mock_exec

        svc.users.return_value.drafts.return_value.create.side_effect = fake_create_draft
        return svc

    monkeypatch.setattr(
        gmail_engine,
        "list_available_accounts",
        lambda: ["all", "williamvolodarsky@gmail.com", "wv@fordham.edu"],
    )
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": make_service(account))
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": f"token_gmail_{account}.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: acc)

    # 1. list_send_as_aliases(account="all") aggregates across accounts cleanly
    all_aliases = gmail_engine.list_send_as_aliases(account="all")
    assert len(all_aliases) == 4
    assert {a["account"] for a in all_aliases} == {"williamvolodarsky@gmail.com", "wv@fordham.edu"}

    # 2. create_draft with account="all" + send_as auto-routes to owning account and sets formatted From header
    res = gmail_engine.create_draft(
        to="recruiter@company.com",
        subject="Hello",
        body="Body text",
        account="all",
        send_as="bill@williamvolodarsky.com",
    )
    assert res["account"] == "williamvolodarsky@gmail.com"
    assert res["send_as"] == "William Volodarsky <bill@williamvolodarsky.com>"
    raw_bytes = base64.urlsafe_b64decode(draft_payloads[-1][1]["message"]["raw"])
    parsed_draft = email_lib.message_from_bytes(raw_bytes)
    assert parsed_draft["From"] == "William Volodarsky <bill@williamvolodarsky.com>"

    # 3. Caller-supplied display name overrides Gmail's stored displayName
    res_custom = gmail_engine.create_draft(
        to="recruiter@company.com",
        subject="Hello",
        body="Body text",
        account="williamvolodarsky@gmail.com",
        send_as="Bill V <bill@williamvolodarsky.com>",
    )
    assert res_custom["send_as"] == "Bill V <bill@williamvolodarsky.com>"

    # 4. Unverified / unknown aliases raise clear ValueError
    with pytest.raises(ValueError, match="not verified"):
        gmail_engine.create_draft(
            to="x@y.com", subject="S", body="B", account="all", send_as="pending@williamvolodarsky.com"
        )
    with pytest.raises(ValueError, match="not found"):
        gmail_engine.create_draft(
            to="x@y.com", subject="S", body="B", account="all", send_as="unknown@example.com"
        )

    # 5. CLI --list-send-as and --draft ... --send-as flags wire cleanly
    monkeypatch.setattr("sys.argv", ["gmail_engine", "--list-send-as", "--account", "all", "--json"])
    gmail_engine.main()
    out_aliases = json.loads(capsys.readouterr().out)
    assert len(out_aliases) == 4

    monkeypatch.setattr(
        "sys.argv",
        [
            "gmail_engine",
            "--draft",
            "to@example.com",
            "Subj",
            "Body",
            "--account",
            "all",
            "--send-as",
            "bill@williamvolodarsky.com",
        ],
    )
    gmail_engine.main()
    draft_out = capsys.readouterr().out
    assert "as 'William Volodarsky <bill@williamvolodarsky.com>'" in draft_out


def test_fetch_emails_preserves_to_and_cc_headers_in_scan_hydration_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify `To`/`Cc` headers survive `list_messages` metadata scan, `fetch_emails` JSON, and `cache://email/<id>`."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "test_chats.db")
    chats_db.init_db()

    # 1. `_summarize` extracts `cc` alongside `to`, and `list_messages` requests `Cc` in `metadataHeaders`
    raw_meta = {
        "id": "msg_cc",
        "threadId": "th_cc",
        "internalDate": "1733159513000",
        "snippet": "Sharing Jon's info",
        "labelIds": ["INBOX"],
        "payload": {
            "headers": [
                {"name": "From", "value": "Andy Levitt <andy@koog.com>"},
                {"name": "To", "value": "William Volodarsky <bill@williamvolodarsky.com>"},
                {"name": "Cc", "value": "Jon Levitt <jlevitt@frierlevitt.com>"},
                {"name": "Subject", "value": "Warm Intro"},
            ]
        },
    }
    summarized = gmail_engine._summarize(raw_meta)
    assert summarized["to"] == "William Volodarsky <bill@williamvolodarsky.com>"
    assert summarized["cc"] == "Jon Levitt <jlevitt@frierlevitt.com>"

    captured_meta_headers: list[list[str]] = []

    class FakeBatch:
        def __init__(self, callback=None):
            self._cb = callback
            self._items = []

        def add(self, req):
            self._items.append(req)

        def execute(self):
            for idx, req in enumerate(self._items):
                self._cb(str(idx), req, None)

    fake_svc = MagicMock()
    fake_svc.users.return_value.messages.return_value.list.return_value.execute.return_value = {
        "messages": [{"id": "msg_cc", "threadId": "th_cc"}]
    }

    def fake_get(userId="me", id="", format="metadata", metadataHeaders=None):
        captured_meta_headers.append(list(metadataHeaders or []))
        return raw_meta

    fake_svc.users.return_value.messages.return_value.get.side_effect = fake_get
    fake_svc.new_batch_http_request.side_effect = lambda callback=None: FakeBatch(callback=callback)
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": fake_svc)
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": "token_gmail.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: "williamvolodarsky@gmail.com")

    listed = gmail_engine.list_messages(max_results=5, account="default")
    assert len(listed) == 1
    assert "Cc" in captured_meta_headers[0]
    assert listed[0]["cc"] == "Jon Levitt <jlevitt@frierlevitt.com>"

    # 2. `fetch_emails` Phase-1 scan and selective `message_ids` hydration keep `to`/`cc` when non-empty and omit when empty
    monkeypatch.setattr(
        gmail_engine,
        "list_messages",
        lambda **_kw: [
            {
                "id": "msg_cc",
                "account": "williamvolodarsky@gmail.com",
                "thread_id": "th_cc",
                "date": "2026-12-02T12:11:53-05:00",
                "sender": "Andy Levitt <andy@koog.com>",
                "to": "William Volodarsky <bill@williamvolodarsky.com>",
                "cc": "Jon Levitt <jlevitt@frierlevitt.com>",
                "subject": "Warm Intro",
                "snippet": "Sharing Jon's info",
                "labels": ["INBOX"],
            },
            {
                "id": "msg_nocc",
                "account": "williamvolodarsky@gmail.com",
                "thread_id": "th_nocc",
                "date": "2026-12-02T10:00:00-05:00",
                "sender": "solo@example.com",
                "to": "",
                "cc": "",
                "subject": "No CC",
                "snippet": "Hello",
                "labels": ["INBOX"],
            },
        ],
    )
    monkeypatch.setattr(gmail_engine, "list_available_accounts", lambda: ["williamvolodarsky@gmail.com"])

    def fake_get_msg(message_id, account="default", service=None):
        if message_id == "msg_cc":
            return {
                "id": "msg_cc",
                "account": account,
                "thread_id": "th_cc",
                "date": "2026-12-02T12:11:53-05:00",
                "sender": "Andy Levitt <andy@koog.com>",
                "to": "William Volodarsky <bill@williamvolodarsky.com>",
                "cc": "Jon Levitt <jlevitt@frierlevitt.com>",
                "subject": "Warm Intro",
                "labels": ["INBOX"],
                "body": "Bill, I am CCing Jon.",
            }
        return {
            "id": "msg_nocc",
            "account": account,
            "thread_id": "th_nocc",
            "date": "2026-12-02T10:00:00-05:00",
            "sender": "solo@example.com",
            "to": "",
            "cc": "",
            "subject": "No CC",
            "labels": ["INBOX"],
            "body": "Plain message.",
        }

    monkeypatch.setattr(gmail_engine, "get_message", fake_get_msg)
    tok = set_hitl_execution_context(conversation_id="conv-cc-test", thread_id="conv-cc-test")
    try:
        scan = json.loads(fetch_emails.invoke({"count": 2, "account": "all"}))
        assert scan[0]["to"] == "William Volodarsky <bill@williamvolodarsky.com>"
        assert scan[0]["cc"] == "Jon Levitt <jlevitt@frierlevitt.com>"
        assert "to" not in scan[1]
        assert "cc" not in scan[1]

        hydrated = json.loads(fetch_emails.invoke({"message_ids": ["msg_cc", "msg_nocc"], "account": "all"}))
        assert hydrated[0]["to"] == "William Volodarsky <bill@williamvolodarsky.com>"
        assert hydrated[0]["cc"] == "Jon Levitt <jlevitt@frierlevitt.com>"
        assert "to" not in hydrated[1]
        assert "cc" not in hydrated[1]

        cached_cc = conversation_cache.get_capture("conv-cc-test", "cache://email/msg_cc")
        assert cached_cc is not None
        assert "- **To:** William Volodarsky <bill@williamvolodarsky.com>" in cached_cc["content"]
        assert "- **Cc:** Jon Levitt <jlevitt@frierlevitt.com>" in cached_cc["content"]

        cached_nocc = conversation_cache.get_capture("conv-cc-test", "cache://email/msg_nocc")
        assert cached_nocc is not None
        assert "- **To:**" not in cached_nocc["content"]
        assert "- **Cc:**" not in cached_nocc["content"]
    finally:
        reset_hitl_execution_context(tok)


def _build_minimal_xlsx_bytes(sheet_name: str, rows: list[list[str]]) -> bytes:
    """Build a valid in-memory `.xlsx` archive using stdlib `zipfile` for unit testing."""
    import io
    import zipfile

    buf = io.BytesIO()
    row_xml_parts: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml: list[str] = []
        for c_idx, val in enumerate(row):
            col_letter = chr(ord("A") + c_idx)
            cells_xml.append(
                f'<c r="{col_letter}{r_idx}" t="inlineStr"><is><t>{val}</t></is></c>'
            )
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
        "</worksheet>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def test_get_message_extracts_pdf_docx_xlsx_csv_and_stages_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify PDF/DOCX/XLSX/CSV in-memory extraction, traversal-safe staging, and non-pixel inline image saving."""
    import io
    import docx
    import pymupdf

    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": "token_gmail.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: "mem10065@gmail.com")

    # 1. Build a real 1-page PDF in-memory
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), "Cigna EOB Claim 109011597 Paid $96.25")
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    # 2. Build a real DOCX in-memory with a heading paragraph + 2x2 billing table
    word_doc = docx.Document()
    word_doc.add_paragraph("Patient Billing Summary")
    table = word_doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Item"
    table.cell(0, 1).text = "Amount"
    table.cell(1, 0).text = "Session: 2026-03-09"
    table.cell(1, 1).text = "$150.00"
    docx_buf = io.BytesIO()
    word_doc.save(docx_buf)
    docx_bytes = docx_buf.getvalue()

    # 3. Build a real XLSX in-memory
    xlsx_bytes = _build_minimal_xlsx_bytes("Totals", [["Patient", "Balance"], ["Adam Michaels", "$4,625.00"]])

    # 4. Assemble multipart RFC 822 email with attachments + inline photo + 100-byte tracking pixel
    msg = EmailMessage()
    msg["From"] = "Anna Kagan <annamedbill@yahoo.com>"
    msg["To"] = "mem10065@gmail.com"
    msg["Subject"] = "Claims EOBs & Insurance Card"
    msg.set_content("Plain fallback body.")
    msg.add_alternative(
        '<html><body><p>See card:</p><img src="cid:card1"><img src="cid:px1"></body></html>',
        subtype="html",
    )
    html_part = msg.get_payload()[1]
    html_part.add_related(
        b"\xff\xd8\xff\xe0" + b"J" * 3000,
        maintype="image",
        subtype="jpeg",
        cid="card1",
        filename="insurance_card.jpg",
    )
    html_part.add_related(
        b"GIF89a" + b"0" * 94,
        maintype="image",
        subtype="gif",
        cid="px1",
        filename="spacer.gif",
    )

    msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf", filename="Cigna_EOB.pdf")
    msg.add_attachment(
        docx_bytes,
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="Statement.docx",
    )
    msg.add_attachment(
        xlsx_bytes,
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="Ledger.xlsx",
    )
    msg.add_attachment(
        b"Date,Amount\n2026-05-20,2760.00\n",
        maintype="text",
        subtype="csv",
        filename="../../evil_ledger.csv",
    )

    fake_svc = MagicMock()
    fake_svc.users.return_value.messages.return_value.get.return_value.execute.return_value = (
        _make_raw_gmail_response(msg, "msg_att_1")
    )

    parsed = gmail_engine.get_message(
        "msg_att_1",
        account="mem10065@gmail.com",
        service=fake_svc,
        save_attachments_dir=str(tmp_path),
    )

    by_name = {a["filename"]: a for a in parsed["attachments"]}
    assert "Cigna EOB Claim 109011597 Paid $96.25" in by_name["Cigna_EOB.pdf"]["extracted_text"]
    assert "Patient Billing Summary" in by_name["Statement.docx"]["extracted_text"]
    assert "| Session: 2026-03-09 | $150.00 |" in by_name["Statement.docx"]["extracted_text"]
    assert "#### Sheet: Totals" in by_name["Ledger.xlsx"]["extracted_text"]
    assert "| Adam Michaels | $4,625.00 |" in by_name["Ledger.xlsx"]["extracted_text"]
    assert "2026-05-20,2760.00" in by_name["../../evil_ledger.csv"]["extracted_text"]

    # Traversal-safe staging inside tmp_path / "msg_att_1"
    expected_root = (tmp_path / "msg_att_1").resolve()
    csv_saved = Path(by_name["../../evil_ledger.csv"]["saved_path"]).resolve()
    assert csv_saved.parent == expected_root
    assert csv_saved.name.endswith("_evil_ledger.csv")
    assert csv_saved.exists()

    # Inline JPEG photo (>= 2048 bytes) is staged; 100-byte tracking pixel is NOT staged
    inline_by_name = {m["filename"]: m for m in parsed["inline_media"]}
    assert "saved_path" in inline_by_name["insurance_card.jpg"]
    assert Path(inline_by_name["insurance_card.jpg"]["saved_path"]).exists()
    assert "saved_path" not in inline_by_name["spacer.gif"]

    # Markdown rendering surfaces saved_path and extracted attachment sections
    rendered_md = gmail_engine.message_to_markdown(parsed)
    assert "### Extracted Attachment: Cigna_EOB.pdf" in rendered_md
    assert "### Extracted Attachment: Statement.docx" in rendered_md


def test_fetch_emails_caches_extracted_attachments_and_stages_on_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify fetch_emails stores full attachment text under cache://email/<id>/att/<idx> and honors save_attachments."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "test_chats.db")
    chats_db.init_db()
    monkeypatch.setattr(gmail_engine, "ATTACHMENT_CACHE_DIR", str(tmp_path / "att_stage"))
    monkeypatch.setattr(gmail_engine, "list_available_accounts", lambda: ["mem10065@gmail.com"])
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": MagicMock())

    recorded_dirs: list[str | None] = []

    def fake_get_msg(message_id, account="default", service=None, *, save_attachments_dir=None):
        recorded_dirs.append(save_attachments_dir)
        return {
            "id": message_id,
            "account": account,
            "thread_id": "th_att",
            "date": "2026-12-13T10:00:00-05:00",
            "sender": "annamedbill@yahoo.com",
            "to": "mem10065@gmail.com",
            "cc": "",
            "subject": "Batch EOBs",
            "labels": ["INBOX"],
            "attachments": [
                {
                    "filename": "eob_2026.pdf",
                    "mime_type": "application/pdf",
                    "size_bytes": 12000,
                    "size": "11.7 KB",
                    "disposition": "attachment",
                    "saved_path": str(tmp_path / "att_stage" / message_id / "01_eob_2026.pdf"),
                    "extracted_text": "Line 1: Claim 109011597 " + ("X" * 2000),
                }
            ],
            "inline_media": [],
            "has_non_text_content": True,
            "non_text_notice": "Email contains non-plain-text content — 1 attachment(s): eob_2026.pdf",
            "body": "See attached EOB.",
        }

    monkeypatch.setattr(gmail_engine, "get_message", fake_get_msg)
    tok = set_hitl_execution_context(conversation_id="conv-att-test", thread_id="conv-att-test")
    try:
        items = json.loads(
            fetch_emails.invoke({"message_ids": ["msg_att_1"], "account": "all", "save_attachments": True})
        )
        assert recorded_dirs == [str(tmp_path / "att_stage")]
        att_meta = items[0]["attachments"][0]
        assert "extracted_text" not in att_meta
        assert att_meta["extracted_chars"] > 2000
        assert len(att_meta["text_preview"]) == 1500
        assert att_meta["cache_key"] == "cache://email/msg_att_1/att/1"
        assert att_meta["saved_path"].endswith("01_eob_2026.pdf")

        att_cap = conversation_cache.get_capture("conv-att-test", "cache://email/msg_att_1/att/1")
        assert att_cap is not None
        assert att_cap["source_type"] == "email_attachment"
        assert "Claim 109011597" in att_cap["content"]
    finally:
        reset_hitl_execution_context(tok)


def test_render_markdown_email_html_tables_and_xss_escape():
    """Verify Markdown tables/links render with inline styles while raw HTML/script blocks are escaped."""
    md = (
        "# Show Radar\n\n"
        "> Top pick: **Maddix**\n\n"
        "| Date | Artist | Link |\n"
        "| :--- | :--- | :--- |\n"
        "| **2027-01-23** | **Maddix** | [EDMTrain](https://edmtrain.com/test) |\n\n"
        "<script>alert(1)</script>\n"
    )
    rendered = gmail_engine.render_markdown_email_html(md, title="Show Radar <Test>")
    assert "<title>Show Radar &lt;Test&gt;</title>" in rendered
    assert "<table style=" in rendered
    assert "<th style=" in rendered
    assert "<td style=" in rendered
    assert '<a href="https://edmtrain.com/test" style=' in rendered
    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered


def test_send_self_email_sends_multipart_html_and_enforces_primary_only(monkeypatch: pytest.MonkeyPatch):
    """Verify send_self_email sends multipart HTML+text to primary self only and blocks secondary/all accounts."""
    sent_payloads: list[dict] = []

    class _FakeMessages:
        def send(self, userId, body):
            sent_payloads.append({"userId": userId, "body": body})
            return SimpleNamespace(execute=lambda: {"id": "msg_sent_1", "threadId": "th_sent_1", "labelIds": ["SENT"]})

    class _FakeUsers:
        def messages(self):
            return _FakeMessages()

        def getProfile(self, userId):
            return SimpleNamespace(execute=lambda: {"emailAddress": "williamvolodarsky@gmail.com"})

    fake_service = SimpleNamespace(users=lambda: _FakeUsers())

    def fake_token_filename(account: str = "default") -> str:
        if account in ("default", "primary", "williamvolodarsky@gmail.com"):
            return "token_gmail.json"
        if account == "mem10065@gmail.com":
            return "token_gmail_mem10065@gmail.com.json"
        return f"token_gmail_{account}.json"

    monkeypatch.setattr(gmail_engine, "get_token_filename", fake_token_filename)
    monkeypatch.setattr(
        gmail_engine,
        "resolve_account_display_name",
        lambda acc, tf: "williamvolodarsky@gmail.com" if tf == "token_gmail.json" else acc,
    )
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": fake_service)

    # 1. Multipart HTML+text send to primary self mailbox
    res = gmail_engine.send_self_email(
        subject="Live Music Show Radar",
        body="| Date | Artist |\n| :--- | :--- |\n| 2027-01-23 | Maddix |",
    )
    assert res == {
        "account": "williamvolodarsky@gmail.com",
        "to": "williamvolodarsky@gmail.com",
        "subject": "Live Music Show Radar",
        "message_id": "msg_sent_1",
        "thread_id": "th_sent_1",
        "label_ids": ["SENT"],
        "format": "html+text",
    }
    raw_bytes = base64.urlsafe_b64decode(sent_payloads[0]["body"]["raw"])
    parsed = email_lib.message_from_bytes(raw_bytes, policy=email_lib.policy.default)
    assert parsed["From"] == "williamvolodarsky@gmail.com"
    assert parsed["To"] == "williamvolodarsky@gmail.com"
    assert parsed["Subject"] == "Live Music Show Radar"
    assert parsed.is_multipart()
    parts = {p.get_content_type(): p.get_content() for p in parsed.walk() if not p.is_multipart()}
    assert "text/plain" in parts
    assert "text/html" in parts
    assert "<table style=" in parts["text/html"]
    assert "Maddix" in parts["text/plain"]

    # 2. Plain-text mode when render_markdown=False
    res_plain = gmail_engine.send_self_email(
        subject="Plain Self Test",
        body="Plain body",
        render_markdown=False,
    )
    assert res_plain["format"] == "text"
    parsed_plain = email_lib.message_from_bytes(
        base64.urlsafe_b64decode(sent_payloads[1]["body"]["raw"]),
        policy=email_lib.policy.default,
    )
    assert not parsed_plain.is_multipart()
    assert parsed_plain.get_content_type() == "text/plain"

    # 3. Profile fallback when local map only returns alias 'default'
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: "default")
    res_profile = gmail_engine.send_self_email(subject="Profile Fallback", body="Hello")
    assert res_profile["to"] == "williamvolodarsky@gmail.com"

    # 4. Strict guards against 'all' and secondary mailboxes
    with pytest.raises(ValueError, match="reserved alias 'all'"):
        gmail_engine.send_self_email(subject="Blocked", body="Body", account="all")

    with pytest.raises(ValueError, match="restricted to the primary self mailbox"):
        gmail_engine.send_self_email(subject="Blocked", body="Body", account="mem10065@gmail.com")


def test_create_draft_with_attachments_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    """Verify MIME attachment encoding, metadata echo, missing/oversize guards, and CLI `--attach`."""
    captured: list[dict] = []
    svc = MagicMock()

    def fake_create(userId="me", body=None):
        captured.append(body)
        mock_exec = MagicMock()
        mock_exec.execute.return_value = {"id": "draft_att_1", "message": {"id": "m_att_1", "threadId": "t_att_1"}}
        return mock_exec

    svc.users.return_value.drafts.return_value.create.side_effect = fake_create
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": svc)
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": "token_gmail.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: "williamvolodarsky@gmail.com")

    pdf_file = tmp_path / "filled_form.pdf"
    pdf_bytes = b"%PDF-1.4 fake filled form payload"
    pdf_file.write_bytes(pdf_bytes)

    res = gmail_engine.create_draft(
        to="Luke.Elgee@Horizon-House.com",
        subject="ID Pass Form",
        body="Attached is my completed form.",
        account="default",
        attachments=[str(pdf_file)],
    )
    assert res["draft_id"] == "draft_att_1"
    assert len(res["attachments"]) == 1
    assert res["attachments"][0]["filename"] == "filled_form.pdf"
    assert res["attachments"][0]["mime_type"] == "application/pdf"
    assert res["attachments"][0]["size_bytes"] == len(pdf_bytes)

    parsed = email_lib.message_from_bytes(
        base64.urlsafe_b64decode(captured[-1]["message"]["raw"]),
        policy=email_lib.policy.default,
    )
    assert parsed.is_multipart()
    attachments = list(parsed.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "filled_form.pdf"
    assert attachments[0].get_content_type() == "application/pdf"
    assert attachments[0].get_payload(decode=True) == pdf_bytes

    # Missing file guard
    with pytest.raises(FileNotFoundError, match="Draft attachment not found"):
        gmail_engine.create_draft(
            to="a@example.com", subject="S", body="B", attachments=[str(tmp_path / "missing.pdf")]
        )

    # Size limit guard (override cap to keep test tiny and instant)
    monkeypatch.setattr(gmail_engine, "MAX_DRAFT_ATTACHMENTS_BYTES", 10)
    with pytest.raises(ValueError, match="exceeds Gmail's"):
        gmail_engine.create_draft(to="a@example.com", subject="S", body="B", attachments=[str(pdf_file)])

    # CLI --draft ... --attach wires cleanly
    monkeypatch.setattr(gmail_engine, "MAX_DRAFT_ATTACHMENTS_BYTES", 25 * 1024 * 1024)
    monkeypatch.setattr(
        "sys.argv",
        [
            "gmail_engine",
            "--draft",
            "Luke.Elgee@Horizon-House.com",
            "ID Pass Form",
            "Attached.",
            "--attach",
            str(pdf_file),
        ],
    )
    gmail_engine.main()
    assert "1 attachment(s)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "filename,maintype,subtype",
    [
        ("installer.exe", "application", "x-msdownload"),
        ("run.bat", "application", "x-bat"),
        ("run.cmd", "application", "octet-stream"),
        ("script.ps1", "text", "plain"),
        ("drop.vbs", "text", "vbscript"),
        ("app.js", "application", "javascript"),
        ("setup.msi", "application", "x-msi"),
        ("saver.scr", "application", "octet-stream"),
        ("shortcut.lnk", "application", "x-ms-shortcut"),
        ("shell.hta", "application", "hta"),
        ("old.com", "application", "octet-stream"),
        ("old.pif", "application", "octet-stream"),
        ("lib.jar", "application", "java-archive"),
        ("phish.html", "text", "html"),
        ("phish.htm", "text", "html"),
        ("vector.svg", "image", "svg+xml"),
        ("macro.docm", "application", "vnd.ms-word.document.macroenabled.12"),
        ("macro.xlsm", "application", "vnd.ms-excel.sheet.macroenabled.12"),
        ("macro.pptm", "application", "vnd.ms-powerpoint.presentation.macroenabled.12"),
        ("bundle.zip", "application", "zip"),
        ("bundle.rar", "application", "vnd.rar"),
        ("bundle.7z", "application", "x-7z-compressed"),
        ("disk.iso", "application", "x-iso9660-image"),
        # Spoofing & bypass attempts
        ("spoofed_exec.exe", "image", "png"),
        ("trailing_dot.exe.", "application", "pdf"),
        ("double_ext.jpg.exe", "image", "jpeg"),
        ("html_as_png.png", "text", "html"),
        ("svg_as_png.svg", "image", "png"),
        ("mystery.bin", "application", "octet-stream"),
    ],
)
def test_save_attachments_blocks_dangerous_payloads_and_reports_reasons(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    maintype: str,
    subtype: str,
):
    """Verify dangerous/spoofed/archive/unallowlisted payloads are never written to disk by default."""
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": "token_gmail.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: acc)

    msg = EmailMessage()
    msg["From"] = "unknown@example.com"
    msg["To"] = "me@example.com"
    msg["Subject"] = "Suspicious payload"
    msg.set_content("Check attachment.")
    msg.add_attachment(b"PAYLOAD" * 512, maintype=maintype, subtype=subtype, filename=filename)

    fake_svc = MagicMock()
    fake_svc.users.return_value.messages.return_value.get.return_value.execute.return_value = (
        _make_raw_gmail_response(msg, "msg_blocked")
    )

    stage_root = tmp_path / "stage"
    parsed = gmail_engine.get_message(
        "msg_blocked",
        account="default",
        service=fake_svc,
        save_attachments_dir=str(stage_root),
    )

    # Zero files written and per-message staging directory never created when every part is blocked
    assert not (stage_root / "msg_blocked").exists()

    all_parts = parsed["attachments"] + parsed["inline_media"]
    assert len(all_parts) == 1
    part = all_parts[0]
    assert "saved_path" not in part
    assert part.get("skipped_reason")
    assert "[not saved:" in parsed["non_text_notice"]
    assert "[not saved:" in gmail_engine.message_to_markdown(parsed)


def test_save_attachments_safe_and_images_only_filters_and_size_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    """Verify safe docs + raster images <= 5 MB staging rules, images_only mode, caps, and fetch_emails forwarding."""
    monkeypatch.setattr(chats_db, "DB_PATH", tmp_path / "test_chats.db")
    chats_db.init_db()
    monkeypatch.setattr(gmail_engine, "get_token_filename", lambda account="default": "token_gmail.json")
    monkeypatch.setattr(gmail_engine, "resolve_account_display_name", lambda acc, tf: acc)

    five_mb = 5 * 1024 * 1024
    msg = EmailMessage()
    msg["From"] = "trusted@example.com"
    msg["To"] = "me@example.com"
    msg["Subject"] = "Photos and Docs"
    msg.set_content("See attached files.")
    # Safe raster images (exact 5 MB boundary allowed; 5 MB + 1 blocked)
    msg.add_attachment(b"\xff\xd8\xff" + b"J" * (five_mb - 3), maintype="image", subtype="jpeg", filename="exact_5mb.jpg")
    msg.add_attachment(b"\x89PNG\r\n\x1a\n" + b"P" * (five_mb + 1 - 8), maintype="image", subtype="png", filename="over_5mb.png")
    msg.add_attachment(b"RIFF" + b"W" * 4096, maintype="image", subtype="webp", filename="shot.webp")
    # Non-allowlisted raster format (GIF >= 2 KB)
    msg.add_attachment(b"GIF89a" + b"G" * 4096, maintype="image", subtype="gif", filename="anim.gif")
    # Safe archival documents (including octet-stream fallback strictly on allowlisted .pdf)
    msg.add_attachment(b"%PDF-1.4\n" + b"1" * 2048, maintype="application", subtype="pdf", filename="policy.pdf")
    msg.add_attachment(b"%PDF-1.4\n" + b"2" * 2048, maintype="application", subtype="octet-stream", filename="scan.pdf")
    msg.add_attachment(b"hello world\n" * 100, maintype="text", subtype="plain", filename="notes.txt")
    # Blocked archive alongside safe payloads
    msg.add_attachment(b"PK\x03\x04" + b"Z" * 1024, maintype="application", subtype="zip", filename="extras.zip")

    fake_svc = MagicMock()
    fake_svc.users.return_value.messages.return_value.get.return_value.execute.return_value = (
        _make_raw_gmail_response(msg, "msg_mixed")
    )

    # 1. Default `"safe"` mode: allows jpeg (<=5MB), webp, pdf, octet-stream pdf, txt; blocks over_5mb.png, anim.gif, extras.zip
    safe_dir = tmp_path / "safe"
    parsed_safe = gmail_engine.get_message(
        "msg_mixed", account="default", service=fake_svc, save_attachments_dir=str(safe_dir)
    )
    by_name_safe = {a["filename"]: a for a in parsed_safe["attachments"]}
    assert Path(by_name_safe["exact_5mb.jpg"]["saved_path"]).exists()
    assert Path(by_name_safe["shot.webp"]["saved_path"]).exists()
    assert Path(by_name_safe["policy.pdf"]["saved_path"]).exists()
    assert Path(by_name_safe["scan.pdf"]["saved_path"]).exists()
    assert Path(by_name_safe["notes.txt"]["saved_path"]).exists()
    assert "saved_path" not in by_name_safe["over_5mb.png"]
    assert "5 MB staging cap" in by_name_safe["over_5mb.png"]["skipped_reason"]
    assert "saved_path" not in by_name_safe["anim.gif"]
    assert "unallowlisted" in by_name_safe["anim.gif"]["skipped_reason"]
    assert "saved_path" not in by_name_safe["extras.zip"]
    assert "blocked dangerous file extension '.zip'" in by_name_safe["extras.zip"]["skipped_reason"]
    assert "over_5mb.png" in parsed_safe["non_text_notice"]
    assert "extras.zip" in parsed_safe["non_text_notice"]

    # 2. `"images_only"` mode: allows ONLY exact_5mb.jpg and shot.webp; skips PDFs/TXT with filter reason
    img_dir = tmp_path / "images_only"
    parsed_img = gmail_engine.get_message(
        "msg_mixed",
        account="default",
        service=fake_svc,
        save_attachments_dir=str(img_dir),
        save_attachments_filter="images_only",
    )
    by_name_img = {a["filename"]: a for a in parsed_img["attachments"]}
    assert Path(by_name_img["exact_5mb.jpg"]["saved_path"]).exists()
    assert Path(by_name_img["shot.webp"]["saved_path"]).exists()
    assert "saved_path" not in by_name_img["policy.pdf"]
    assert "images_only filter" in by_name_img["policy.pdf"]["skipped_reason"]
    assert "saved_path" not in by_name_img["notes.txt"]
    assert "images_only filter" in by_name_img["notes.txt"]["skipped_reason"]
    assert "saved_path" not in by_name_img["anim.gif"]
    assert "images_only filter" in by_name_img["anim.gif"]["skipped_reason"]
    assert "saved_path" not in by_name_img["over_5mb.png"]
    assert "5 MB staging cap" in by_name_img["over_5mb.png"]["skipped_reason"]

    # 3. Document staging cap respects MAX_ATTACHMENT_PARSE_BYTES
    monkeypatch.setattr(gmail_engine, "MAX_ATTACHMENT_PARSE_BYTES", 500)
    cap_dir = tmp_path / "doc_cap"
    parsed_cap = gmail_engine.get_message(
        "msg_mixed", account="default", service=fake_svc, save_attachments_dir=str(cap_dir)
    )
    by_name_cap = {a["filename"]: a for a in parsed_cap["attachments"]}
    assert "saved_path" not in by_name_cap["policy.pdf"]
    assert "staging cap" in by_name_cap["policy.pdf"]["skipped_reason"]

    # 4. Invalid filter mode fails loudly with ValueError
    with pytest.raises(ValueError, match="Invalid save_attachments_filter"):
        gmail_engine.get_message(
            "msg_mixed",
            account="default",
            service=fake_svc,
            save_attachments_dir=str(tmp_path / "bad"),
            save_attachments_filter="allow_all",
        )

    # 5. fetch_emails forwards save_attachments_filter="images_only" and caches [not saved: ...] summary
    seen_calls: list[dict] = []
    monkeypatch.setattr(gmail_engine, "list_available_accounts", lambda: ["default"])
    monkeypatch.setattr(gmail_engine, "get_gmail_service", lambda account="default": MagicMock())

    def fake_get_msg_filter(
        message_id, account="default", service=None, *, save_attachments_dir=None, save_attachments_filter="safe"
    ):
        seen_calls.append({"dir": save_attachments_dir, "filter": save_attachments_filter})
        return {
            "id": message_id,
            "account": account,
            "thread_id": "th_f",
            "date": "2026-12-28",
            "sender": "trusted@example.com",
            "subject": "Screenshot",
            "labels": ["INBOX"],
            "attachments": [
                {
                    "filename": "payload.exe",
                    "mime_type": "application/x-msdownload",
                    "size_bytes": 1000,
                    "size": "1000 B",
                    "disposition": "attachment",
                    "skipped_reason": "blocked dangerous file extension '.exe'",
                }
            ],
            "inline_media": [],
            "has_non_text_content": True,
            "non_text_notice": "Email contains non-plain-text content — 1 attachment(s): payload.exe [not saved: blocked dangerous file extension '.exe'].",
            "body": "See screenshot.",
        }

    monkeypatch.setattr(gmail_engine, "get_message", fake_get_msg_filter)
    tok = set_hitl_execution_context(conversation_id="conv-filter-test", thread_id="conv-filter-test")
    try:
        items = json.loads(
            fetch_emails.invoke(
                {
                    "message_ids": ["msg_f1"],
                    "account": "all",
                    "save_attachments": True,
                    "save_attachments_filter": "images_only",
                }
            )
        )
        assert seen_calls == [{"dir": gmail_engine.ATTACHMENT_CACHE_DIR, "filter": "images_only"}]
        assert items[0]["attachments"][0]["skipped_reason"] == "blocked dangerous file extension '.exe'"
        cached = conversation_cache.get_capture("conv-filter-test", "cache://email/msg_f1")
        assert cached is not None
        assert "[not saved: blocked dangerous file extension '.exe']" in cached["content"]
    finally:
        reset_hitl_execution_context(tok)

    # 6. CLI --save-attachments-filter forwards cleanly
    seen_cli: list[dict] = []

    def fake_cli_get_message(msg_id, account="default", save_attachments_dir=None, save_attachments_filter="safe"):
        seen_cli.append({"id": msg_id, "dir": save_attachments_dir, "filter": save_attachments_filter})
        return {
            "id": msg_id,
            "thread_id": "t",
            "subject": "S",
            "sender": "a@b.com",
            "to": "c@d.com",
            "date": "2026-12-28",
            "attachments": [],
            "inline_media": [],
            "body": "Body",
        }

    monkeypatch.setattr(gmail_engine, "get_message", fake_cli_get_message)
    monkeypatch.setattr(
        "sys.argv",
        ["gmail_engine", "--read", "msg_cli", "--save-attachments", str(tmp_path), "--save-attachments-filter", "images_only"],
    )
    gmail_engine.main()
    capsys.readouterr()
    assert seen_cli == [{"id": "msg_cli", "dir": str(tmp_path), "filter": "images_only"}]




