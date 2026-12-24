"""The off peak and current rate sensors when the rates are missing or have run out (#51).

Each test drives a sensor minute by minute and records every state it would write to Home
Assistant, because what matters to an automation is the sequence: a start must not pass
through off or unknown on its way back to the state it was already in, and rates that have run
out must say unknown rather than off.
"""
import zoneinfo
from datetime import datetime, timedelta, timezone

import pytest
from homeassistant.util.dt import set_default_time_zone

from custom_components.edfenergy_uk.coordinators.electricity_rates import ElectricityRatesCoordinatorResult
from custom_components.edfenergy_uk.electricity import current_rate as current_rate_module
from custom_components.edfenergy_uk.electricity import off_peak as off_peak_module
from custom_components.edfenergy_uk.electricity.current_rate import EDFEnergyElectricityCurrentRate
from custom_components.edfenergy_uk.electricity.off_peak import EDFEnergyElectricityOffPeak

TARIFF = "E-1R-EDF_EV_FIX_GOELEC_12M_HH-K"
OFF_PEAK, PEAK = 6.66, 28.523
DAY = datetime(2026, 12, 21, tzinfo=timezone.utc)   # December, so local time is UTC


@pytest.fixture(autouse=True)
def london():
  set_default_time_zone(zoneinfo.ZoneInfo("Europe/London"))
  yield
  set_default_time_zone(zoneinfo.ZoneInfo("UTC"))


def goelec(start: datetime, end: datetime) -> list:
  """Half hours from start to end at 6.66p from 23:00 to 06:00 and the peak price otherwise."""
  rates, t = [], start
  while t < end:
    rates.append({"start": t, "end": t + timedelta(minutes=30), "tariff_code": TARIFF, "is_capped": False,
                  "value_inc_vat": OFF_PEAK if (t.hour >= 23 or t.hour < 6) else PEAK})
    t += timedelta(minutes=30)
  return rates


class Coordinator:
  def __init__(self):
    self.data = None


class Hass:
  def async_create_task(self, coro):
    coro.close()


def off_peak_sensor(coordinator, restored=None):
  entity = EDFEnergyElectricityOffPeak.__new__(EDFEnergyElectricityOffPeak)
  entity.coordinator = coordinator
  entity._hass = Hass()
  entity._mpan, entity._serial_number = "1111111111111", "SERIAL"
  entity._state = restored
  entity._attributes = {"current_start": None, "current_end": None, "next_start": None, "next_end": None, "off_peak_windows": []}
  entity._off_peak_history = []
  entity._rates_missing_since = None
  entity._last_updated = None
  entity.written = []
  entity.async_write_ha_state = lambda: entity.written.append(entity.is_on)
  return entity


def current_rate_sensor(coordinator, restored=None):
  entity = EDFEnergyElectricityCurrentRate.__new__(EDFEnergyElectricityCurrentRate)
  entity.coordinator = coordinator
  entity._mpan, entity._serial_number = "1111111111111", "SERIAL"
  entity._is_export, entity._is_smart_meter = False, True
  entity._state = restored
  entity._attributes = {}
  entity._electricity_price_cap = None
  entity._rates_missing_since = None
  entity._last_updated = None
  entity.written = []
  entity.async_write_ha_state = lambda: entity.written.append(entity.native_value)
  return entity


def tick(monkeypatch, module, entity, at):
  monkeypatch.setattr(module, "now", lambda: at)
  entity._handle_coordinator_update()
  return entity.written[-1]


def result(rates):
  return ElectricityRatesCoordinatorResult(DAY, 1, rates)


# ── off peak: a start or reload ───────────────────────────────────────────────

@pytest.mark.parametrize("restored", [True, False])
def test_a_start_holds_the_restored_state_until_the_rates_load(monkeypatch, restored):
  coordinator = Coordinator()
  sensor = off_peak_sensor(coordinator, restored)
  start = DAY + timedelta(hours=2 if restored else 12)

  for minute in range(0, 12):                     # the dispatch wait, with no rates yet
    tick(monkeypatch, off_peak_module, sensor, start + timedelta(minutes=minute))
  coordinator.data = result(goelec(DAY - timedelta(days=1), DAY + timedelta(days=2)))
  tick(monkeypatch, off_peak_module, sensor, start + timedelta(minutes=12))

  # Never a flicker: every state written is the one it started with.
  assert set(sensor.written) == {restored}


def test_rates_that_never_load_end_in_unknown_not_a_stale_state(monkeypatch):
  sensor = off_peak_sensor(Coordinator(), restored=True)
  start = DAY + timedelta(hours=2)

  states = [tick(monkeypatch, off_peak_module, sensor, start + timedelta(minutes=m)) for m in range(0, 16)]

  assert states[:15] == [True] * 15
  assert states[15] is None


def test_rates_that_go_missing_later_are_held_then_unknown_then_recover(monkeypatch):
  coordinator = Coordinator()
  coordinator.data = result(goelec(DAY - timedelta(days=1), DAY + timedelta(days=2)))
  sensor = off_peak_sensor(coordinator)
  at = DAY + timedelta(hours=2)
  assert tick(monkeypatch, off_peak_module, sensor, at) is True

  coordinator.data = None    # gone from minute 1, so held for minutes 1 to 15
  held = [tick(monkeypatch, off_peak_module, sensor, at + timedelta(minutes=m)) for m in range(1, 17)]
  assert held == [True] * 15 + [None]

  coordinator.data = result(goelec(DAY - timedelta(days=1), DAY + timedelta(days=2)))
  assert tick(monkeypatch, off_peak_module, sensor, at + timedelta(minutes=17)) is True


def test_a_placeholder_result_with_no_rates_is_treated_as_no_rates(monkeypatch):
  coordinator = Coordinator()
  coordinator.data = ElectricityRatesCoordinatorResult(DAY, 2, None, last_error=Exception("down"))
  sensor = off_peak_sensor(coordinator, restored=False)

  states = [tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(minutes=m)) for m in range(0, 16)]

  assert states == [False] * 15 + [None]


@pytest.mark.asyncio
@pytest.mark.parametrize("last_state,expected", [("unknown", None), ("unavailable", None), ("on", True), ("off", False)])
async def test_the_last_state_is_restored_as_it_was(monkeypatch, last_state, expected):
  # Forcing unknown to off made every restart look like the end of an off peak window to
  # anything triggered on the sensor going off.
  from homeassistant.core import State

  coordinator = Coordinator()
  coordinator.async_add_listener = lambda *args, **kwargs: (lambda: None)
  sensor = off_peak_sensor(coordinator)
  sensor.coordinator_context = None
  sensor._is_export, sensor._intelligent_device_ids, sensor._account_id = False, [], "A-TEST"

  async def restored_state():
    return State("binary_sensor.test", last_state, {})

  async def load_history(hass, mpan, serial_number):
    return [], True

  sensor.async_get_last_state = restored_state
  monkeypatch.setattr(off_peak_module, "async_load_off_peak_history_store", load_history)

  await sensor.async_added_to_hass()

  assert sensor.is_on is expected


# ── off peak: rates that have run out ─────────────────────────────────────────

def test_rates_that_run_out_say_unknown_at_midnight_not_off(monkeypatch):
  """From #51: a stale token, rates cached to the end of the next day, off at midnight."""
  coordinator = Coordinator()
  coordinator.data = result(goelec(DAY - timedelta(days=1), DAY + timedelta(days=1)))   # ends 22 Dec 00:00
  sensor = off_peak_sensor(coordinator)

  assert tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(hours=23, minutes=30)) is True
  assert tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(days=1)) is None
  assert tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(days=1, hours=3)) is None
  assert sensor._attributes["current_start"] is None


def test_rates_that_cover_now_behave_exactly_as_before(monkeypatch):
  coordinator = Coordinator()
  coordinator.data = result(goelec(DAY - timedelta(days=1), DAY + timedelta(days=2)))
  sensor = off_peak_sensor(coordinator)

  assert tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(hours=3)) is True
  assert sensor._attributes["current_end"] == DAY + timedelta(hours=6)
  assert tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(hours=12)) is False
  assert sensor._attributes["next_start"] == DAY + timedelta(hours=23)
  assert tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(hours=23)) is True


def test_an_empty_rate_list_is_left_as_it_was(monkeypatch):
  # No rates to run out, and the empty rates repair already covers it.
  coordinator = Coordinator()
  coordinator.data = result([])
  sensor = off_peak_sensor(coordinator)

  assert tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(hours=3)) is False


def test_a_flat_rate_day_is_still_off_not_unknown(monkeypatch):
  coordinator = Coordinator()
  coordinator.data = result([dict(r, value_inc_vat=PEAK) for r in goelec(DAY - timedelta(days=1), DAY + timedelta(days=2))])
  sensor = off_peak_sensor(coordinator)

  assert tick(monkeypatch, off_peak_module, sensor, DAY + timedelta(hours=3)) is False


# ── current rate ──────────────────────────────────────────────────────────────

def test_current_rate_holds_through_a_start_then_reads_the_rates(monkeypatch):
  coordinator = Coordinator()
  sensor = current_rate_sensor(coordinator, restored=0.0666)

  for minute in range(0, 12):
    tick(monkeypatch, current_rate_module, sensor, DAY + timedelta(hours=2, minutes=minute))
  coordinator.data = result(goelec(DAY - timedelta(days=1), DAY + timedelta(days=2)))
  tick(monkeypatch, current_rate_module, sensor, DAY + timedelta(hours=2, minutes=12))

  assert set(sensor.written) == {0.0666}


def test_current_rate_with_no_rates_for_long_says_unknown(monkeypatch):
  sensor = current_rate_sensor(Coordinator(), restored=0.0666)

  states = [tick(monkeypatch, current_rate_module, sensor, DAY + timedelta(minutes=m)) for m in range(0, 16)]

  assert states == [0.0666] * 15 + [None]


def test_current_rate_from_rates_is_unchanged(monkeypatch):
  coordinator = Coordinator()
  coordinator.data = result(goelec(DAY - timedelta(days=1), DAY + timedelta(days=2)))
  sensor = current_rate_sensor(coordinator)

  assert tick(monkeypatch, current_rate_module, sensor, DAY + timedelta(hours=3)) == 0.0666
  assert tick(monkeypatch, current_rate_module, sensor, DAY + timedelta(hours=12)) == 0.28523
