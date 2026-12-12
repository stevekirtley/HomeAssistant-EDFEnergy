"""Smart charging preset buttons, for CarPlay and Android Auto.

The car's screen can only show buttons and simple switches, so the charge target and the
ready-by time get one-tap presets. They are off until somebody lists some in the options.
"""
from types import SimpleNamespace

import pytest

from custom_components.edfenergy_uk import button as button_platform
from custom_components.edfenergy_uk.config_flow import EDFEnergyAccountOptionsFlow
from custom_components.edfenergy_uk.const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  CONFIG_MAIN_CHARGE_TARGET_PRESETS,
  CONFIG_MAIN_POWER_PERKS_RELAY,
  CONFIG_MAIN_READY_BY_PRESETS,
  CONFIG_MAIN_SHOW_ACCOUNT_TAB,
  DATA_INTELLIGENT_DEVICES,
  DOMAIN,
)
from custom_components.edfenergy_uk.intelligent.preset_buttons import (
  EDFEnergyIntelligentChargeTargetPreset,
  EDFEnergyIntelligentReadyByPreset,
)
from custom_components.edfenergy_uk.intelligent.presets import (
  MAX_PRESETS,
  charge_target_preset_unique_id,
  is_preset_unique_id,
  parse_charge_target_presets,
  parse_ready_by_presets,
  ready_by_options,
  ready_by_preset_unique_id,
)
from custom_components.edfenergy_uk.intelligent.target_time_select import EDFEnergyIntelligentTargetTimeSelect

ACCOUNT_ID = "A-1A2B3C4D"


# ── Reading what was typed ────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
  ("60, 80, 100", [60, 80, 100]),
  ("100,60 80", [60, 80, 100]),
  ("80%, 80", [80]),
  ("", []),
  (None, []),
  ("   ", []),
])
def test_charge_targets_are_read_tidied_and_sorted(text, expected):
  assert parse_charge_target_presets(text) == expected


@pytest.mark.parametrize("text", ["5", "101", "eighty", "80.5", "-10"])
def test_charge_targets_the_charger_would_refuse_are_rejected(text):
  with pytest.raises(ValueError):
    parse_charge_target_presets(text)


def test_every_ten_per_cent_and_every_ready_by_time_are_allowed():
  assert parse_charge_target_presets(", ".join(str(v) for v in range(10, 101, 10))) == list(range(10, 101, 10))
  assert parse_ready_by_presets(", ".join(ready_by_options())) == ready_by_options()
  assert len(ready_by_options()) == 15


def test_too_many_charge_targets_are_rejected():
  with pytest.raises(ValueError):
    parse_charge_target_presets(", ".join(str(10 + i) for i in range(MAX_PRESETS + 1)))


@pytest.mark.parametrize("text,expected", [
  ("06:00, 07:30", ["06:00", "07:30"]),
  ("7, 6:30", ["06:30", "07:00"]),
  ("0800", ["08:00"]),
  ("04:00 11:00", ["04:00", "11:00"]),
  ("", []),
])
def test_ready_by_times_are_read_tidied_and_sorted(text, expected):
  assert parse_ready_by_presets(text) == expected


@pytest.mark.parametrize("text", ["03:30", "11:30", "07:15", "breakfast", "25:00"])
def test_ready_by_times_edf_would_refuse_are_rejected(text):
  with pytest.raises(ValueError):
    parse_ready_by_presets(text)


def test_ready_by_times_match_what_the_select_offers(monkeypatch):
  from custom_components.edfenergy_uk.intelligent import target_time_select
  monkeypatch.setattr(target_time_select, "generate_entity_id", lambda fmt, uid, hass=None: fmt.format(uid))
  device = SimpleNamespace(id="dev1", make="Make", model="Model", device_type="ELECTRIC_VEHICLE_CHARGERS")
  select = EDFEnergyIntelligentTargetTimeSelect.__new__(EDFEnergyIntelligentTargetTimeSelect)
  EDFEnergyIntelligentTargetTimeSelect.__init__(select, None, None, None, device, ACCOUNT_ID, False)

  assert ready_by_options() == select.options


# ── The options form ──────────────────────────────────────────────────────────

class StubEntry:
  def __init__(self, options=None):
    self.options = options or {}
    self.data = {CONFIG_KIND: CONFIG_KIND_ACCOUNT, CONFIG_ACCOUNT_ID: ACCOUNT_ID}


def submitted(**fields):
  return {CONFIG_MAIN_SHOW_ACCOUNT_TAB: True, CONFIG_MAIN_POWER_PERKS_RELAY: True, **fields}


@pytest.mark.asyncio
async def test_the_fields_start_empty():
  result = await EDFEnergyAccountOptionsFlow(StubEntry()).async_step_init()

  keys = {str(key): key for key in result["data_schema"].schema}
  for field in (CONFIG_MAIN_CHARGE_TARGET_PRESETS, CONFIG_MAIN_READY_BY_PRESETS):
    assert keys[field].description["suggested_value"] == ""


@pytest.mark.asyncio
async def test_presets_are_saved_tidied():
  flow = EDFEnergyAccountOptionsFlow(StubEntry())

  result = await flow.async_step_init(submitted(**{
    CONFIG_MAIN_CHARGE_TARGET_PRESETS: "100,60 80%",
    CONFIG_MAIN_READY_BY_PRESETS: "7, 6:30",
  }))

  assert result["type"] == "create_entry"
  assert result["data"][CONFIG_MAIN_CHARGE_TARGET_PRESETS] == "60, 80, 100"
  assert result["data"][CONFIG_MAIN_READY_BY_PRESETS] == "06:30, 07:00"


@pytest.mark.asyncio
async def test_a_field_left_out_of_the_submission_clears_it():
  """The frontend leaves an emptied optional field out altogether. That has to clear it,
  not quietly keep the old presets."""
  flow = EDFEnergyAccountOptionsFlow(StubEntry({CONFIG_MAIN_CHARGE_TARGET_PRESETS: "60, 80"}))

  result = await flow.async_step_init(submitted())

  assert result["type"] == "create_entry"
  assert result["data"][CONFIG_MAIN_CHARGE_TARGET_PRESETS] == ""


@pytest.mark.asyncio
async def test_a_bad_preset_is_sent_back_with_the_reason():
  flow = EDFEnergyAccountOptionsFlow(StubEntry())

  result = await flow.async_step_init(submitted(**{
    CONFIG_MAIN_CHARGE_TARGET_PRESETS: "60, 120",
    CONFIG_MAIN_READY_BY_PRESETS: "07:15",
  }))

  assert result["type"] == "form"
  assert result["errors"] == {
    CONFIG_MAIN_CHARGE_TARGET_PRESETS: "invalid_charge_target_presets",
    CONFIG_MAIN_READY_BY_PRESETS: "invalid_ready_by_presets",
  }
  assert "120%" in result["description_placeholders"]["charge_target_error"]
  assert "07:15" in result["description_placeholders"]["ready_by_error"]
  # What was typed is still there to correct.
  keys = {str(key): key for key in result["data_schema"].schema}
  assert keys[CONFIG_MAIN_CHARGE_TARGET_PRESETS].description["suggested_value"] == "60, 120"


@pytest.mark.asyncio
async def test_other_options_survive_saving_presets():
  flow = EDFEnergyAccountOptionsFlow(StubEntry({"football_free_electricity_enabled": True}))

  result = await flow.async_step_init(submitted(**{CONFIG_MAIN_CHARGE_TARGET_PRESETS: "80"}))

  assert result["data"]["football_free_electricity_enabled"] is True


# ── The buttons ───────────────────────────────────────────────────────────────

FULL = "DAIKIN"      # a provider with every feature
BASIC = "OHME"       # no charge target, no ready-by


def device(device_id, provider):
  return SimpleNamespace(id=device_id, provider=provider, make="Make", model="Model",
                         device_type="ELECTRIC_VEHICLE_CHARGERS")


class StubRegistry:
  def __init__(self, entries):
    self.entries = entries
    self.removed = []

  def async_remove(self, entity_id):
    self.removed.append(entity_id)


@pytest.fixture
def registry(monkeypatch):
  def _make(entries=()):
    reg = StubRegistry(list(entries))
    monkeypatch.setattr(button_platform.er, "async_get", lambda hass: reg)
    monkeypatch.setattr(button_platform.er, "async_entries_for_config_entry",
                        lambda r, entry_id: r.entries)
    return reg
  return _make


def hass_with(*devices):
  return SimpleNamespace(data={DOMAIN: {ACCOUNT_ID: {
    DATA_INTELLIGENT_DEVICES: SimpleNamespace(devices=list(devices))}}}, states=None)


def entry_with(targets="", times=""):
  return SimpleNamespace(entry_id="entry1", options={
    CONFIG_MAIN_CHARGE_TARGET_PRESETS: targets, CONFIG_MAIN_READY_BY_PRESETS: times})


@pytest.fixture(autouse=True)
def no_entity_ids(monkeypatch):
  from custom_components.edfenergy_uk.intelligent import preset_buttons
  monkeypatch.setattr(preset_buttons, "generate_entity_id", lambda fmt, uid, hass=None: fmt.format(uid))


def test_no_presets_means_no_buttons(registry):
  registry()

  assert button_platform._preset_buttons(hass_with(device("dev1", FULL)), entry_with(), ACCOUNT_ID) == []


def test_a_button_for_each_preset(registry):
  registry()

  entities = button_platform._preset_buttons(
    hass_with(device("dev1", FULL)), entry_with("60, 80", "07:00"), ACCOUNT_ID)

  assert [e.name for e in entities] == ["EDF Charge Target 60%", "EDF Charge Target 80%", "EDF Ready By 07:00"]
  assert entities[0].unique_id == charge_target_preset_unique_id("dev1", 60)
  assert entities[2].unique_id == ready_by_preset_unique_id("dev1", "07:00")


def test_a_charger_without_the_setting_gets_no_button_for_it(registry):
  registry()

  assert button_platform._preset_buttons(
    hass_with(device("dev1", BASIC)), entry_with("80", "07:00"), ACCOUNT_ID) == []


def test_buttons_for_presets_taken_out_are_removed(registry):
  stale = SimpleNamespace(domain="button", unique_id=charge_target_preset_unique_id("dev1", 60),
                          entity_id="button.stale")
  kept = SimpleNamespace(domain="button", unique_id=charge_target_preset_unique_id("dev1", 80),
                         entity_id="button.kept")
  other = SimpleNamespace(domain="button", unique_id="edf_energy_A-1A2B3C4D_flextras_join",
                          entity_id="button.flextras")
  reg = registry([stale, kept, other])

  button_platform._preset_buttons(hass_with(device("dev1", FULL)), entry_with("80"), ACCOUNT_ID)

  assert reg.removed == ["button.stale"]


def test_only_preset_buttons_are_recognised_as_presets():
  assert is_preset_unique_id(charge_target_preset_unique_id("dev1", 80))
  assert is_preset_unique_id(ready_by_preset_unique_id("dev1", "07:00"))
  assert not is_preset_unique_id("edf_energy_dev1_intelligent_charge_target")
  assert not is_preset_unique_id("edf_energy_A-1_flextras_join")


class StubServices:
  def __init__(self):
    self.calls = []

  async def async_call(self, domain, service, data, blocking=False):
    self.calls.append((domain, service, data, blocking))


class StubEntityRegistry:
  def __init__(self, known):
    self.known = known

  def async_get_entity_id(self, domain, platform, unique_id):
    return self.known.get((domain, platform, unique_id))


@pytest.mark.asyncio
async def test_pressing_a_charge_target_preset_sets_the_charge_target(monkeypatch):
  from custom_components.edfenergy_uk.intelligent import preset_buttons
  monkeypatch.setattr(preset_buttons.er, "async_get", lambda hass: StubEntityRegistry({
    ("number", DOMAIN, "edf_energy_dev1_intelligent_charge_target"): "number.charge_target"}))
  button = EDFEnergyIntelligentChargeTargetPreset(None, device("dev1", FULL), 80)
  button.hass = SimpleNamespace(services=StubServices())

  await button.async_press()

  assert button.hass.services.calls == [
    ("number", "set_value", {"entity_id": "number.charge_target", "value": 80}, True)]


@pytest.mark.asyncio
async def test_pressing_a_ready_by_preset_sets_the_ready_by_time(monkeypatch):
  from custom_components.edfenergy_uk.intelligent import preset_buttons
  monkeypatch.setattr(preset_buttons.er, "async_get", lambda hass: StubEntityRegistry({
    ("select", DOMAIN, "edf_energy_dev1_intelligent_target_time"): "select.ready_by"}))
  button = EDFEnergyIntelligentReadyByPreset(None, device("dev1", FULL), "07:30")
  button.hass = SimpleNamespace(services=StubServices())

  await button.async_press()

  assert button.hass.services.calls == [
    ("select", "select_option", {"entity_id": "select.ready_by", "option": "07:30"}, True)]


@pytest.mark.asyncio
async def test_a_preset_whose_setting_has_gone_says_so(monkeypatch):
  from homeassistant.exceptions import HomeAssistantError
  from custom_components.edfenergy_uk.intelligent import preset_buttons
  monkeypatch.setattr(preset_buttons.er, "async_get", lambda hass: StubEntityRegistry({}))
  button = EDFEnergyIntelligentChargeTargetPreset(None, device("dev1", FULL), 80)
  button.hass = SimpleNamespace(services=StubServices())

  with pytest.raises(HomeAssistantError):
    await button.async_press()
