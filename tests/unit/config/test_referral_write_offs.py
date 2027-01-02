"""Writing off a referral that is never going to pay: kept in the account's options so it lasts
across updates, admin only, never sent to EDF, and flagged on the referrals the panel is sent."""
import pytest
import voluptuous as vol

from custom_components.edfenergy_uk import (
  DISPLAY_ONLY_OPTIONS,
  _changed_options,
  options_update_listener,
  websocket_referrals,
  websocket_set_referral_written_off,
)
from custom_components.edfenergy_uk.api_client import ApiException
from custom_components.edfenergy_uk.const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  CONFIG_MAIN_REFERRAL_WRITE_OFFS,
  CONFIG_MAIN_SHOW_ACCOUNT_TAB,
  DATA_CLIENT,
  DOMAIN,
  REFERRAL_WRITE_OFFS_MAX,
)

ACCOUNT_ID = "A-1A2B3C4D"

class StubEntry:
  def __init__(self, options=None):
    self.entry_id = "e1"
    self.options = options if options is not None else {}
    self.data = {CONFIG_KIND: CONFIG_KIND_ACCOUNT, CONFIG_ACCOUNT_ID: ACCOUNT_ID}

class StubConfigEntries:
  def __init__(self, entries):
    self._entries = entries
    self.updates = 0
    self.reloaded = []
  def async_entries(self, domain, **kwargs):
    return self._entries
  def async_update_entry(self, entry, options=None):
    self.updates += 1
    entry.options = options
  async def async_reload(self, entry_id):
    self.reloaded.append(entry_id)

class StubClient:
  def __init__(self, result=None, raises=None):
    self.calls = []
    self._result = result
    self._raises = raises
  async def async_get_referrals(self, account_id):
    self.calls.append(account_id)
    if self._raises: raise self._raises
    return self._result

class StubHass:
  def __init__(self, entry, client=None):
    self.config_entries = StubConfigEntries([entry])
    self.data = {DOMAIN: {ACCOUNT_ID: {DATA_CLIENT: client}}} if client is not None else {DOMAIN: {}}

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

set_handler = getattr(websocket_set_referral_written_off, "__wrapped__", websocket_set_referral_written_off)
list_handler = getattr(websocket_referrals, "__wrapped__", websocket_referrals)

async def write_off(entry, referral_id, written_off=True, is_admin=True, account_id="a_1a2b3c4d", client=None):
  hass = StubHass(entry, client)
  connection = StubConnection(is_admin)
  await set_handler(hass, connection, {
    "id": 1, "account_id": account_id, "referral_id": referral_id, "written_off": written_off,
  })
  return connection, hass

def referrals(*ids):
  return {
    "scheme": None,
    "total": len(ids),
    "total_earned": 100.0 * len(ids),
    "referrals": [{"id": i, "name": "Someone", "status": "Switch in progress", "reward": 100.0} for i in ids],
    "cursor": None,
    "has_more": False,
  }

async def list_referrals(entry, client, is_admin=True):
  connection = StubConnection(is_admin)
  await list_handler(StubHass(entry, client), connection, {"id": 1, "account_id": "a_1a2b3c4d"})
  return connection


# ── Writing one off ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_writing_one_off_stores_its_id():
  entry = StubEntry()
  connection, _ = await write_off(entry, "101")
  assert connection.error is None
  assert connection.result == {"referral_id": "101", "written_off": True}
  assert entry.options[CONFIG_MAIN_REFERRAL_WRITE_OFFS] == ["101"]

@pytest.mark.asyncio
async def test_writing_off_the_same_one_twice_stores_it_once():
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["101"]})
  await write_off(entry, "101")
  assert entry.options[CONFIG_MAIN_REFERRAL_WRITE_OFFS] == ["101"]

@pytest.mark.asyncio
async def test_more_are_added_after_the_ones_already_there():
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["101"]})
  await write_off(entry, "202")
  assert entry.options[CONFIG_MAIN_REFERRAL_WRITE_OFFS] == ["101", "202"]

@pytest.mark.asyncio
async def test_counting_one_again_removes_only_that_one():
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["101", "202", "303"]})
  connection, _ = await write_off(entry, "202", written_off=False)
  assert connection.result == {"referral_id": "202", "written_off": False}
  assert entry.options[CONFIG_MAIN_REFERRAL_WRITE_OFFS] == ["101", "303"]

@pytest.mark.asyncio
async def test_counting_again_one_never_written_off_changes_nothing_else():
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["101"]})
  await write_off(entry, "999", written_off=False)
  assert entry.options[CONFIG_MAIN_REFERRAL_WRITE_OFFS] == ["101"]

@pytest.mark.asyncio
async def test_the_other_options_are_kept():
  entry = StubEntry({CONFIG_MAIN_SHOW_ACCOUNT_TAB: True, "default_tab": "account", "api_key": "k"})
  await write_off(entry, "101")
  assert entry.options[CONFIG_MAIN_SHOW_ACCOUNT_TAB] is True
  assert entry.options["default_tab"] == "account"
  assert entry.options["api_key"] == "k"

@pytest.mark.asyncio
async def test_the_list_is_capped_and_the_oldest_go_first():
  stored = [str(n) for n in range(REFERRAL_WRITE_OFFS_MAX)]
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: stored})
  await write_off(entry, "new")
  kept = entry.options[CONFIG_MAIN_REFERRAL_WRITE_OFFS]
  assert len(kept) == REFERRAL_WRITE_OFFS_MAX
  assert kept[0] == "1" and kept[-1] == "new"

@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, "101", {"101": True}, 5])
async def test_a_malformed_stored_value_is_replaced_not_trusted(stored):
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: stored})
  await write_off(entry, "202")
  assert entry.options[CONFIG_MAIN_REFERRAL_WRITE_OFFS] == ["202"]

@pytest.mark.asyncio
async def test_anything_but_text_in_the_stored_list_is_dropped():
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["101", 7, None, {"x": 1}]})
  await write_off(entry, "202")
  assert entry.options[CONFIG_MAIN_REFERRAL_WRITE_OFFS] == ["101", "202"]

@pytest.mark.asyncio
async def test_only_an_admin_can_write_one_off():
  entry = StubEntry()
  connection, hass = await write_off(entry, "101", is_admin=False)
  assert connection.error[0] == "unauthorized"
  assert hass.config_entries.updates == 0
  assert CONFIG_MAIN_REFERRAL_WRITE_OFFS not in entry.options

@pytest.mark.asyncio
async def test_an_unknown_account_is_not_found():
  entry = StubEntry()
  connection, hass = await write_off(entry, "101", account_id="a_99999999")
  assert connection.error[0] == "not_found"
  assert hass.config_entries.updates == 0

@pytest.mark.asyncio
async def test_nothing_is_sent_to_edf():
  client = StubClient(referrals("101"))
  await write_off(StubEntry(), "101", client=client)
  assert client.calls == []

def test_the_command_only_takes_a_plain_referral_id():
  schema = websocket_set_referral_written_off._ws_schema
  base = {"type": "edf_energy/set_referral_written_off", "id": 1, "account_id": "x", "written_off": True}
  schema({**base, "referral_id": "123456"})
  schema({**base, "referral_id": "abc_DEF-9"})
  for bad in ("", "1 2", "12/34", "<b>", "x" * 65, 123):
    with pytest.raises(vol.Invalid):
      schema({**base, "referral_id": bad})
  with pytest.raises(vol.Invalid):
    schema({**base, "referral_id": "1", "written_off": "yes"})


# ── What the panel is sent ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_each_referral_says_whether_it_is_written_off():
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["202"]})
  connection = await list_referrals(entry, StubClient(referrals("101", "202", "303")))
  flags = {r["id"]: r["written_off"] for r in connection.result["referrals"]}
  assert flags == {"101": False, "202": True, "303": False}

@pytest.mark.asyncio
async def test_with_none_written_off_every_referral_says_so():
  connection = await list_referrals(StubEntry(), StubClient(referrals("101", "202")))
  assert [r["written_off"] for r in connection.result["referrals"]] == [False, False]

@pytest.mark.asyncio
async def test_a_referral_without_an_id_is_never_written_off():
  result = referrals("101")
  result["referrals"].append({"id": None, "name": "Someone", "status": "Switch in progress", "reward": 100.0})
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["101"]})
  connection = await list_referrals(entry, StubClient(result))
  assert [r["written_off"] for r in connection.result["referrals"]] == [True, False]

@pytest.mark.asyncio
async def test_edfs_own_totals_are_passed_on_untouched():
  # The panel does the leaving out, from the flags, so it can show the written off amount on
  # its own line. The figures from EDF reach it as EDF sent them.
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["101"]})
  connection = await list_referrals(entry, StubClient(referrals("101", "202")))
  assert connection.result["total_earned"] == 200.0
  assert connection.result["total"] == 2

@pytest.mark.asyncio
async def test_no_answer_from_edf_is_still_an_empty_list():
  connection = await list_referrals(StubEntry(), StubClient(None))
  assert connection.result == {"referrals": [], "scheme": None, "total": 0}

@pytest.mark.asyncio
async def test_a_failed_fetch_is_still_reported_as_one():
  connection = await list_referrals(StubEntry(), StubClient(raises=ApiException("down")))
  assert connection.error[0] == "fetch_failed"


# ── Saving it does not restart anything ───────────────────────────────────────

def test_the_write_offs_are_a_display_only_option():
  assert CONFIG_MAIN_REFERRAL_WRITE_OFFS in DISPLAY_ONLY_OPTIONS

@pytest.mark.asyncio
async def test_writing_one_off_does_not_reload_the_integration():
  entry = StubEntry({CONFIG_MAIN_SHOW_ACCOUNT_TAB: True})
  hass = StubHass(entry)
  _changed_options(hass, entry)                       # first sight, remembered

  await set_handler(hass, StubConnection(), {
    "id": 1, "account_id": "a_1a2b3c4d", "referral_id": "101", "written_off": True,
  })
  await options_update_listener(hass, entry)

  assert hass.config_entries.reloaded == []

@pytest.mark.asyncio
async def test_counting_one_again_does_not_reload_the_integration_either():
  entry = StubEntry({CONFIG_MAIN_REFERRAL_WRITE_OFFS: ["101", "202"]})
  hass = StubHass(entry)
  _changed_options(hass, entry)

  await set_handler(hass, StubConnection(), {
    "id": 1, "account_id": "a_1a2b3c4d", "referral_id": "101", "written_off": False,
  })
  await options_update_listener(hass, entry)

  assert hass.config_entries.reloaded == []
