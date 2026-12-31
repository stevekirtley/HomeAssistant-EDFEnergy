"""The emails EDF have sent to the account, for the panel's Account tab.

They come from the account's event history (`account.events`), filtered to sent emails.
Each one is a whole HTML email of 50 KB or so, so the list asks for the headers only and
the body is fetched once somebody opens that email - by the event's node id, which is the
only way GraphQL offers to pick out a single event.

None of this is stored. The emails include password resets and support conversations, so
they are fetched while the tab is open, shown, and dropped.
"""
import base64
import binascii
import re

EMAILS_PAGE_SIZE = 20

# The node id of an email event is base64 for "EmailEventType:<number>". The panel hands
# back whatever id it was given, so it is checked before it goes anywhere near `node(id:)`,
# which would otherwise answer for any kind of object on the account.
EMAIL_EVENT_ID = re.compile(r"^EmailEventType:\d+$")

emails_query = '''query($accountNumber: String!, $first: Int!, $cursor: String) {
  account(accountNumber: $accountNumber) {
    events(first: $first, after: $cursor, eventTypes: [EMAIL_SENT]) {
      totalCount
      pageInfo { endCursor hasNextPage }
      edges {
        node {
          __typename
          ... on EmailEventType {
            id
            occurredAt
            message {
              sentAt
              subject
              templateCode
              attachments { id filename }
            }
          }
        }
      }
    }
  }
}'''

email_query = '''query($id: ID!) {
  node(id: $id) {
    __typename
    ... on EmailEventType {
      id
      occurredAt
      message {
        sentAt
        subject
        fromEmail
        templateCode
        htmlBody
        textBody
        attachments { id filename temporaryUrl }
      }
    }
  }
}'''


def is_email_event_id(value) -> bool:
  """Whether this is the node id of a sent email, and not of anything else."""
  if not isinstance(value, str) or not value or len(value) > 200:
    return False
  try:
    decoded = base64.b64decode(value + "=" * (-len(value) % 4), validate=True).decode("ascii")
  except (binascii.Error, ValueError, UnicodeDecodeError):
    return False
  return EMAIL_EVENT_ID.match(decoded) is not None


def _header(node: dict) -> dict:
  message = node.get("message") or {}
  return {
    "id": node.get("id"),
    # When EDF sent it. The event's own time is the fallback; on every email seen so far
    # the two are the same.
    "sent_at": message.get("sentAt") or node.get("occurredAt"),
    "subject": message.get("subject"),
    "template": message.get("templateCode"),
  }


def parse_emails(response) -> dict | None:
  """A page of sent emails, newest first: who, when and what about, without the bodies."""
  if not isinstance(response, dict):
    return None
  account = (response.get("data") or {}).get("account")
  if not isinstance(account, dict):
    return None

  connection = account.get("events") or {}
  page_info = connection.get("pageInfo") or {}

  emails = []
  for edge in connection.get("edges") or []:
    node = (edge or {}).get("node") or {}
    # The connection is a union. Only emails were asked for, but anything else that turns
    # up is skipped rather than shown as a blank row.
    if node.get("__typename") != "EmailEventType" or not node.get("id"):
      continue
    attachments = (node.get("message") or {}).get("attachments") or []
    emails.append({
      **_header(node),
      "attachments": len(attachments),
    })

  return {
    "emails": emails,
    "total": connection.get("totalCount"),
    "cursor": page_info.get("endCursor"),
    "has_more": page_info.get("hasNextPage") == True,
  }


def parse_email(response) -> dict | None:
  """One email in full: the HTML body, the text body and links to any attachments.

  The attachment links are pre-signed and stop working after a while, which is why they
  are fetched with the body rather than with the list.
  """
  if not isinstance(response, dict):
    return None
  node = (response.get("data") or {}).get("node")
  if not isinstance(node, dict) or node.get("__typename") != "EmailEventType":
    return None

  message = node.get("message") or {}
  attachments = []
  for attachment in message.get("attachments") or []:
    url = (attachment or {}).get("temporaryUrl")
    attachments.append({
      "filename": attachment.get("filename"),
      # Only ever an https link to EDF's storage. Anything else is dropped rather than
      # handed to the panel to put in an href.
      "url": url if isinstance(url, str) and url.startswith("https://") else None,
    })

  return {
    **_header(node),
    "from": message.get("fromEmail"),
    "html": message.get("htmlBody"),
    "text": message.get("textBody"),
    "attachments": attachments,
  }
