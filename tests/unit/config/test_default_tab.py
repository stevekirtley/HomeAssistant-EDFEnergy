"""Which tab the panel opens on (issue 83). Only offered with the dashboard tabs on, and
stored like the tabs switch, so the Configure form and the panel always agree."""
import pytest

from custom_components.edfenergy_uk import (
  DISPLAY_ONLY_OPTIONS,
  websocket_beta_features,
  websocket_set_default_tab,
)
from custom_components.edfenergy_uk.config_flow import EDFEnergyAccountOptionsFlow
from custom_components.edfenergy_uk.const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  CONFIG_MAIN_DEFAULT_TAB,
  CONFIG_MAIN_SHOW_ACCOUNT_TAB,
  PANEL_TABS,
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
  def async_entries(self, domain, **kwargs):
    return self._entries
  def async_update_entry(self, entry, options=None):
    entry.options = options

class StubHass:
  def __init__(self, entries):
    self.config_entries = StubConfigEntries(entries)
    self.data = {}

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

set_handler = getattr(websocket_set_default_tab, "__wrapped__", websocket_set_default_tab)

def features(entry):
  connection = StubConnection()
  websocket_beta_features(StubHass([entry]), connection, {"id": 1, "account_id": "a_1a2b3c4d"})
  return connection.result

async def set_tab(entry, tab, is_admin=True, account_id="a_1a2b3c4d"):
  connection = StubConnection(is_admin)
  await set_handler(StubHass([entry]), connection, {"id": 1, "account_id": account_id, "tab": tab})
  return connection

async def form(options):
  result = await EDFEnergyAccountOptionsFlow(StubEntry(options)).async_step_init()
  return {str(key): key for key in result["data_schema"].schema}, result


# ── What the panel is told ────────────────────────────────────────────────────

def test_when_never_set_then_the_panel_opens_on_the_overview():
  assert features(StubEntry())["default_tab"] == "overview"

@pytest.mark.parametrize("tab", PANEL_TABS)
def test_when_set_then_the_panel_is_told(tab):
  assert features(StubEntry({CONFIG_MAIN_DEFAULT_TAB: tab}))["default_tab"] == tab

@pytest.mark.parametrize("value", ["advent", "", None, 3])
def test_a_tab_this_release_does_not_have_falls_back_to_the_overview(value):
  assert features(StubEntry({CONFIG_MAIN_DEFAULT_TAB: value}))["default_tab"] == "overview"


# ── Setting it from the panel ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_setting_it_from_the_panel_stores_it_and_keeps_the_rest():
  entry = StubEntry({CONFIG_MAIN_SHOW_ACCOUNT_TAB: True, "other": 1})

  connection = await set_tab(entry, "usage")

  assert connection.error is None
  assert connection.result == {"default_tab": "usage"}
  assert entry.options == {CONFIG_MAIN_SHOW_ACCOUNT_TAB: True, "other": 1, CONFIG_MAIN_DEFAULT_TAB: "usage"}

@pytest.mark.asyncio
async def test_only_an_administrator_can_set_it():
  entry = StubEntry()

  connection = await set_tab(entry, "usage", is_admin=False)

  assert connection.error[0] == "unauthorized"
  assert CONFIG_MAIN_DEFAULT_TAB not in entry.options

@pytest.mark.asyncio
async def test_an_unknown_account_is_not_found():
  connection = await set_tab(StubEntry(), "usage", account_id="a_99999999")
  assert connection.error[0] == "not_found"

def test_the_command_only_takes_tabs_the_panel_has():
  import voluptuous as vol
  schema = websocket_set_default_tab._ws_schema
  schema({"type": "edf_energy/set_default_tab", "id": 1, "account_id": "x", "tab": "usage"})
  with pytest.raises(vol.Invalid):
    schema({"type": "edf_energy/set_default_tab", "id": 1, "account_id": "x", "tab": "advent"})

def test_changing_it_does_not_reload_the_integration():
  assert CONFIG_MAIN_DEFAULT_TAB in DISPLAY_ONLY_OPTIONS


# ── The Configure form ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_form_offers_it_when_the_tabs_are_on():
  keys, result = await form({CONFIG_MAIN_SHOW_ACCOUNT_TAB: True, CONFIG_MAIN_DEFAULT_TAB: "usage"})
  assert CONFIG_MAIN_DEFAULT_TAB in keys
  assert keys[CONFIG_MAIN_DEFAULT_TAB].default() == "usage"
  selector = result["data_schema"].schema[keys[CONFIG_MAIN_DEFAULT_TAB]]
  assert selector.config["options"] == list(PANEL_TABS)

@pytest.mark.asyncio
async def test_the_form_offers_it_when_the_tabs_have_never_been_touched():
  # The tabs are on by default, so the choice is too.
  keys, _ = await form({})
  assert keys[CONFIG_MAIN_DEFAULT_TAB].default() == "overview"

@pytest.mark.asyncio
async def test_the_form_leaves_it_off_when_the_tabs_are_off():
  keys, _ = await form({CONFIG_MAIN_SHOW_ACCOUNT_TAB: False})
  assert CONFIG_MAIN_DEFAULT_TAB not in keys

@pytest.mark.asyncio
async def test_a_stored_tab_this_release_does_not_have_shows_as_the_overview():
  keys, _ = await form({CONFIG_MAIN_DEFAULT_TAB: "advent"})
  assert keys[CONFIG_MAIN_DEFAULT_TAB].default() == "overview"

@pytest.mark.asyncio
async def test_turning_the_tabs_off_keeps_the_stored_choice_for_next_time():
  flow = EDFEnergyAccountOptionsFlow(StubEntry({CONFIG_MAIN_SHOW_ACCOUNT_TAB: True, CONFIG_MAIN_DEFAULT_TAB: "usage"}))
  result = await flow.async_step_init({CONFIG_MAIN_SHOW_ACCOUNT_TAB: False})
  assert result["data"][CONFIG_MAIN_DEFAULT_TAB] == "usage"
