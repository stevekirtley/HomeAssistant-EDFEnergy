"""The emails EDF have sent: telling an email's id from anything else, and reading the list
and a single email."""
import base64

import pytest

from custom_components.edfenergy_uk.api_client.account_emails import (
  is_email_event_id,
  parse_email,
  parse_emails,
)


def node_id(text):
  return base64.b64encode(text.encode()).decode()

EMAIL_ID = node_id("EmailEventType:123456")


def list_response(nodes, total=None, has_next=False, cursor="YXJyYXljb25uZWN0aW9uOjE5"):
  return {"data": {"account": {"events": {
    "totalCount": total if total is not None else len(nodes),
    "pageInfo": {"endCursor": cursor, "hasNextPage": has_next},
    "edges": [{"node": n} for n in nodes],
  }}}}


def email_node(id=EMAIL_ID, subject="Your energy bill", sent_at="2026-12-08T06:01:02+00:00", attachments=None, **message):
  return {
    "__typename": "EmailEventType",
    "id": id,
    "occurredAt": "2026-12-08T06:01:00+00:00",
    "message": {
      "sentAt": sent_at,
      "subject": subject,
      "templateCode": "BILLING-STATEMENT",
      "attachments": attachments if attachments is not None else [],
      **message,
    },
  }


# ── Ids ───────────────────────────────────────────────────────────────────────

def test_an_email_event_id_is_accepted():
  assert is_email_event_id(EMAIL_ID) == True

def test_an_email_event_id_without_its_padding_is_accepted():
  unpadded = node_id("EmailEventType:12345").rstrip("=")
  assert unpadded != node_id("EmailEventType:12345")
  assert is_email_event_id(unpadded) == True

@pytest.mark.parametrize("value", [
  node_id("SMSEventType:123456"),
  node_id("AccountType:123456"),
  node_id("EmailEventType:"),
  node_id("EmailEventType:12a"),
  node_id("EmailEventType:1\nAccountType:2"),
  "not base64 at all!",
  "",
  None,
  123,
  node_id("EmailEventType:" + "1" * 300),
])
def test_anything_else_is_refused(value):
  assert is_email_event_id(value) == False


# ── The list ──────────────────────────────────────────────────────────────────

def test_the_list_gives_the_headers_newest_first():
  older = node_id("EmailEventType:1")
  result = parse_emails(list_response([
    email_node(attachments=[{"id": "1", "filename": "statement.pdf"}]),
    email_node(id=older, subject="Great news!", sent_at="2026-11-01T10:00:00+00:00"),
  ], total=292, has_next=True))

  assert result["total"] == 292
  assert result["has_more"] == True
  assert result["cursor"] == "YXJyYXljb25uZWN0aW9uOjE5"
  assert result["emails"] == [
    {"id": EMAIL_ID, "sent_at": "2026-12-08T06:01:02+00:00", "subject": "Your energy bill",
     "template": "BILLING-STATEMENT", "attachments": 1},
    {"id": older, "sent_at": "2026-11-01T10:00:00+00:00", "subject": "Great news!",
     "template": "BILLING-STATEMENT", "attachments": 0},
  ]

def test_when_sent_at_is_missing_then_the_event_time_is_used():
  result = parse_emails(list_response([email_node(sent_at=None)]))
  assert result["emails"][0]["sent_at"] == "2026-12-08T06:01:00+00:00"

def test_other_kinds_of_event_are_left_out():
  result = parse_emails(list_response([
    {"__typename": "SMSEventType", "id": node_id("SMSEventType:1")},
    email_node(),
    {"__typename": "EmailEventType"},
    None,
  ]))
  assert [e["id"] for e in result["emails"]] == [EMAIL_ID]

def test_the_last_page_says_there_is_no_more():
  assert parse_emails(list_response([email_node()]))["has_more"] == False

@pytest.mark.parametrize("response", [None, {}, {"data": None}, {"data": {"account": None}}, "nonsense"])
def test_no_account_is_none(response):
  assert parse_emails(response) is None

def test_an_account_with_no_emails_is_an_empty_list():
  result = parse_emails({"data": {"account": {"events": None}}})
  assert result == {"emails": [], "total": None, "cursor": None, "has_more": False}


# ── One email ─────────────────────────────────────────────────────────────────

def test_one_email_comes_with_its_bodies_and_attachment_links():
  result = parse_email({"data": {"node": email_node(
    fromEmail="hello@example.com",
    htmlBody="<html><body>Hi</body></html>",
    textBody="Hi",
    attachments=[{"id": "1", "filename": "statement.pdf", "temporaryUrl": "https://example.com/s.pdf?sig=x"}],
  )}})

  assert result == {
    "id": EMAIL_ID,
    "sent_at": "2026-12-08T06:01:02+00:00",
    "subject": "Your energy bill",
    "template": "BILLING-STATEMENT",
    "from": "hello@example.com",
    "html": "<html><body>Hi</body></html>",
    "text": "Hi",
    "attachments": [{"filename": "statement.pdf", "url": "https://example.com/s.pdf?sig=x"}],
  }

@pytest.mark.parametrize("url", ["javascript:alert(1)", "http://example.com/s.pdf", None, 5])
def test_an_attachment_link_that_is_not_https_is_dropped(url):
  result = parse_email({"data": {"node": email_node(
    attachments=[{"id": "1", "filename": "statement.pdf", "temporaryUrl": url}],
  )}})
  assert result["attachments"] == [{"filename": "statement.pdf", "url": None}]

@pytest.mark.parametrize("response", [
  None,
  {"data": {"node": None}},
  {"data": {"node": {"__typename": "AccountType", "id": "x"}}},
  {"errors": [{"message": "nope"}]},
])
def test_anything_but_an_email_is_none(response):
  assert parse_email(response) is None
