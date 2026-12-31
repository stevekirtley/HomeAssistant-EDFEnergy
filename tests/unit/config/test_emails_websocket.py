"""The panel's email history commands: admin only, and the single email command only ever
asks EDF for an email."""
import base64

import pytest

from custom_components.edfenergy_uk import websocket_email, websocket_emails
from custom_components.edfenergy_uk.api_client import ApiException
from custom_components.edfenergy_uk.const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  DATA_CLIENT,
  DOMAIN,
)

ACCOUNT_ID = "A-1A2B3C4D"
EMAIL_ID = base64.b64encode(b"EmailEventType:42").decode()

class StubEntry:
  def __init__(self):
    self.data = {CONFIG_KIND: CONFIG_KIND_ACCOUNT, CONFIG_ACCOUNT_ID: ACCOUNT_ID}
    self.options = {}

class StubConfigEntries:
  def async_entries(self, domain):
    return [StubEntry()]

class StubClient:
  def __init__(self, emails=None, email=None, raises=None):
    self.calls = []
    self._emails = emails
    self._email = email
    self._raises = raises

  async def async_get_emails(self, account_id, cursor=None):
    self.calls.append(("emails", account_id, cursor))
    if self._raises: raise self._raises
    return self._emails

  async def async_get_email(self, email_id):
    self.calls.append(("email", email_id))
    if self._raises: raise self._raises
    return self._email

class StubHass:
  def __init__(self, client):
    self.config_entries = StubConfigEntries()
    self.data = {DOMAIN: {ACCOUNT_ID: {DATA_CLIENT: client}}} if client is not None else {}

class StubUser:
  def __init__(self, is_admin):
    self.is_admin = is_admin

class StubConnection:
  def __init__(self, is_admin=True):
    self.result = None
    self.error = None
    self.user = StubUser(is_admin)
  def send_result(self, msg_id, result):
    self.result = result
  def send_error(self, msg_id, code, message):
    self.error = (code, message)

list_handler = getattr(websocket_emails, "__wrapped__", websocket_emails)
one_handler = getattr(websocket_email, "__wrapped__", websocket_email)

async def ask_list(client, is_admin=True, **msg):
  connection = StubConnection(is_admin)
  await list_handler(StubHass(client), connection, {"id": 1, "account_id": "a_1a2b3c4d", **msg})
  return connection

async def ask_one(client, email_id=EMAIL_ID, is_admin=True):
  connection = StubConnection(is_admin)
  await one_handler(StubHass(client), connection, {"id": 1, "account_id": "a_1a2b3c4d", "email_id": email_id})
  return connection


@pytest.mark.asyncio
async def test_the_list_is_passed_through_with_the_cursor():
  page = {"emails": [{"id": EMAIL_ID}], "total": 1, "has_more": False, "cursor": None}
  client = StubClient(emails=page)

  connection = await ask_list(client, cursor="abc")

  assert connection.error is None
  assert connection.result == page
  assert client.calls == [("emails", ACCOUNT_ID, "abc")]

@pytest.mark.asyncio
async def test_the_list_is_refused_to_anybody_but_an_administrator():
  client = StubClient(emails={"emails": []})

  connection = await ask_list(client, is_admin=False)

  assert connection.error[0] == "unauthorized"
  assert connection.result is None
  assert client.calls == []

@pytest.mark.asyncio
async def test_no_answer_from_edf_is_an_empty_list():
  connection = await ask_list(StubClient(emails=None))
  assert connection.result == {"emails": [], "total": 0, "has_more": False, "cursor": None}

@pytest.mark.asyncio
async def test_a_failed_fetch_is_an_error():
  connection = await ask_list(StubClient(raises=ApiException("boom")))
  assert connection.error[0] == "fetch_failed"

@pytest.mark.asyncio
async def test_an_account_that_is_not_loaded_is_not_found():
  connection = await ask_list(None)
  assert connection.error[0] == "not_found"

@pytest.mark.asyncio
async def test_one_email_is_passed_through():
  email = {"id": EMAIL_ID, "html": "<p>Hi</p>"}
  client = StubClient(email=email)

  connection = await ask_one(client)

  assert connection.error is None
  assert connection.result == email
  assert client.calls == [("email", EMAIL_ID)]

@pytest.mark.asyncio
async def test_one_email_is_refused_to_anybody_but_an_administrator():
  client = StubClient(email={"id": EMAIL_ID})

  connection = await ask_one(client, is_admin=False)

  assert connection.error[0] == "unauthorized"
  assert client.calls == []

@pytest.mark.asyncio
@pytest.mark.parametrize("email_id", [
  base64.b64encode(b"AccountType:1").decode(),
  base64.b64encode(b"SMSEventType:1").decode(),
  "anything",
])
async def test_an_id_that_is_not_an_email_never_reaches_edf(email_id):
  client = StubClient(email={"id": email_id})

  connection = await ask_one(client, email_id=email_id)

  assert connection.error[0] == "invalid_id"
  assert client.calls == []

@pytest.mark.asyncio
async def test_an_email_edf_will_not_return_is_not_found():
  connection = await ask_one(StubClient(email=None))
  assert connection.error[0] == "not_found"
