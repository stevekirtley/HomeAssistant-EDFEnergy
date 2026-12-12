"""A meter's statistics kept to the days it was fitted (issue #62, second round).

21.2.0 kept the old meter from being handed the new meter's readings, but a refresh from a
date before the new meter went in still walked every day from that date. EDF answer a meter's
own consumption endpoint with zero readings for days before it was fitted, so each of those
days was imported as nothing used plus a standing charge. Backfill and gap detection worked
from the tariff agreement, which belongs to the meter point and starts long before a
replacement meter.
"""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from homeassistant.util.dt import (
  DEFAULT_TIME_ZONE,
  get_time_zone,
  set_default_time_zone,
)

from custom_components.edfenergy_uk.api_client import EDFEnergyApiClient
from custom_components.edfenergy_uk.const import DATA_ACCOUNT, DOMAIN
from custom_components.edfenergy_uk.coordinators import get_gas_meter_active_window
from custom_components.edfenergy_uk.statistics import backfill, refresh
from custom_components.edfenergy_uk.statistics.backfill import (
  async_get_earliest_missing_day,
  async_get_first_missing_day,
  async_record_outstanding_gaps,
  get_meter_days,
)
from custom_components.edfenergy_uk.statistics.gaps import find_gaps
from custom_components.edfenergy_uk.statistics.refresh import get_refresh_range
from custom_components.edfenergy_uk.utils import clamp_to_meter_window, get_local_day_start

MPAN = "1000000000001"
MPRN = "1000000001"
OLD_SERIAL = "OLD0000001"
NEW_SERIAL = "NEW0000001"
GAS_OLD = "GASOLD0001"
GAS_NEW = "GASNEW0001"
EXCHANGE_DAY = date(2026, 11, 27)
ACCOUNT_ID = "A-TEST0001"

AGREEMENTS = [{
  "start": "2026-05-13T23:00:00Z",
  "end": None,
  "tariff_code": "E-1R-TEST_PRODUCT-E",
  "product_code": "TEST_PRODUCT",
}]


@pytest.fixture(autouse=True)
def british_time():
  original = DEFAULT_TIME_ZONE
  set_default_time_zone(get_time_zone("Europe/London"))
  yield
  set_default_time_zone(original)


def meter(serial, active_from, active_to=None):
  return {"serial_number": serial, "active_from": active_from, "active_to": active_to,
          "is_export": False, "is_smart_meter": True}


def account(*meters, gas_meters=None):
  return {
    "id": ACCOUNT_ID,
    "electricity_meter_points": [{"mpan": MPAN, "meters": list(meters), "agreements": AGREEMENTS}],
    "gas_meter_points": [{"mprn": MPRN, "meters": gas_meters or [], "agreements": AGREEMENTS}],
  }


DURING_OVERLAP = account(meter(NEW_SERIAL, EXCHANGE_DAY), meter(OLD_SERIAL, date(2023, 5, 2)))
AFTER_REMOVAL = account(meter(NEW_SERIAL, EXCHANGE_DAY))
NO_DATES = account(meter(NEW_SERIAL, None))


# ── The refresh range ─────────────────────────────────────────────────────────

def test_a_refresh_from_before_the_meter_was_fitted_starts_on_the_day_it_was():
  """The reported case: asked from 24 November for a meter fitted on the 27th."""
  day, period_from, end = get_refresh_range("2026-11-24", get_local_day_start(EXCHANGE_DAY), None)

  assert day == EXCHANGE_DAY
  assert period_from == get_local_day_start(EXCHANGE_DAY)
  assert end is None


def test_a_refresh_from_after_the_meter_was_fitted_is_left_where_it_was_asked():
  day, period_from, _ = get_refresh_range("2026-12-01", get_local_day_start(EXCHANGE_DAY), None)

  assert day == date(2026, 12, 1)
  assert period_from == get_local_day_start(date(2026, 12, 1))


def test_without_dates_the_refresh_range_is_unchanged():
  day, period_from, end = get_refresh_range("2026-11-24", None, None)

  assert day == date(2026, 11, 24)
  assert period_from == get_local_day_start(date(2026, 11, 24))
  assert end is None


def test_a_meter_fitted_in_summer_starts_on_its_local_day():
  """Local midnight in BST is 23:00 the day before in UTC, and the day must not slip back."""
  fitted = date(2026, 6, 10)
  day, period_from, _ = get_refresh_range("2026-06-01", get_local_day_start(fitted), None)

  assert day == fitted
  assert period_from == datetime(2026, 6, 9, 23, 0, tzinfo=timezone.utc)


# ── The refresh itself ────────────────────────────────────────────────────────

class RecordingClient:
  """Answers every day with forty eight zero readings - what EDF do before a meter is fitted."""

  def __init__(self):
    self.consumption_days = []
    self.standing_charge_days = []

  @staticmethod
  def _slots(period_from, period_to):
    slot = period_from
    while slot < period_to:
      yield slot
      slot += timedelta(minutes=30)

  async def async_get_electricity_consumption(self, mpan, serial_number, period_from, period_to,
                                             is_export=False, meter_active_from=None, meter_active_to=None):
    self.consumption_days.append(period_from)
    return [{"consumption": 0.0, "start": s, "end": s + timedelta(minutes=30)}
            for s in self._slots(period_from, period_to)]

  async def async_get_electricity_rates(self, product, code, is_smart_meter, period_from, period_to):
    return [{"value_inc_vat": 25.0, "start": s, "end": s + timedelta(minutes=30), "tariff_code": code,
             "is_capped": False} for s in self._slots(period_from, period_to)]

  async def async_get_electricity_standing_charge(self, product, code, period_from, period_to):
    self.standing_charge_days.append(period_from)
    return {"value_inc_vat": 60.0}


@pytest.fixture
def imported(monkeypatch):
  """The days the refresh wrote statistics for, standing in for the recorder."""
  days = []

  async def _consumption(period_from, *args, **kwargs):
    days.append(period_from)
    return None

  async def _cost(period_from, *args, **kwargs):
    return None

  monkeypatch.setattr(refresh, "async_import_external_statistics_from_consumption", _consumption)
  monkeypatch.setattr(refresh, "async_import_external_statistics_from_cost", _cost)
  monkeypatch.setattr(refresh, "now", lambda: datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc))
  return days


def hass_for(account_info):
  return SimpleNamespace(data={DOMAIN: {ACCOUNT_ID: {DATA_ACCOUNT: SimpleNamespace(account=account_info)}}})


@pytest.mark.asyncio
async def test_no_day_before_the_meter_was_fitted_is_asked_for_or_imported(imported):
  client = RecordingClient()

  await refresh.async_refresh_previous_electricity_consumption_data(
    hass_for(AFTER_REMOVAL), client, ACCOUNT_ID, "2026-11-24", MPAN, NEW_SERIAL, True, False, notify=False)

  first = get_local_day_start(EXCHANGE_DAY)
  assert client.consumption_days[0] == first
  assert all(day >= first for day in client.standing_charge_days)
  assert all(day >= first for day in imported)
  assert imported[0] == first


@pytest.mark.asyncio
async def test_the_replaced_meter_stops_where_its_replacement_starts(imported):
  """While EDF list both, a refresh of the old meter must not run into the new one's days."""
  client = RecordingClient()

  await refresh.async_refresh_previous_electricity_consumption_data(
    hass_for(DURING_OVERLAP), client, ACCOUNT_ID, "2026-11-24", MPAN, OLD_SERIAL, True, False, notify=False)

  assert client.consumption_days == [get_local_day_start(date(2026, 11, d)) for d in (24, 25, 26)]
  assert imported == client.consumption_days


@pytest.mark.asyncio
async def test_a_refresh_wholly_after_the_meter_came_out_does_nothing(imported):
  client = RecordingClient()

  await refresh.async_refresh_previous_electricity_consumption_data(
    hass_for(DURING_OVERLAP), client, ACCOUNT_ID, "2026-11-28", MPAN, OLD_SERIAL, True, False, notify=False)

  assert client.consumption_days == []
  assert imported == []


@pytest.mark.asyncio
async def test_a_meter_with_no_dates_refreshes_as_it_always_did(imported):
  client = RecordingClient()

  await refresh.async_refresh_previous_electricity_consumption_data(
    hass_for(NO_DATES), client, ACCOUNT_ID, "2026-11-28", MPAN, NEW_SERIAL, True, False, notify=False)

  assert client.consumption_days[0] == get_local_day_start(date(2026, 11, 28))


@pytest.mark.asyncio
async def test_a_day_of_genuinely_zero_use_inside_the_dates_keeps_its_standing_charge(imported):
  """Zeros are only thrown away outside the dates. Inside them they are a real day."""
  client = RecordingClient()

  await refresh.async_refresh_previous_electricity_consumption_data(
    hass_for(AFTER_REMOVAL), client, ACCOUNT_ID, "2026-11-28", MPAN, NEW_SERIAL, True, False, notify=False)

  assert get_local_day_start(date(2026, 11, 28)) in imported
  assert get_local_day_start(date(2026, 11, 28)) in client.standing_charge_days


# ── Readings outside the dates ────────────────────────────────────────────────

def zero_readings(day):
  start = get_local_day_start(day)
  return [{"consumption": 0.0, "start": start + timedelta(minutes=30 * i),
           "end": start + timedelta(minutes=30 * (i + 1))} for i in range(48)]


def test_readings_before_the_meter_was_fitted_are_dropped():
  items = zero_readings(date(2026, 11, 26)) + zero_readings(EXCHANGE_DAY)

  kept = clamp_to_meter_window(items, get_local_day_start(EXCHANGE_DAY), None)

  assert len(kept) == 48
  assert kept[0]["start"] == get_local_day_start(EXCHANGE_DAY)


def test_readings_after_the_meter_came_out_are_dropped():
  items = zero_readings(date(2026, 11, 26)) + zero_readings(EXCHANGE_DAY)

  kept = clamp_to_meter_window(items, None, get_local_day_start(EXCHANGE_DAY))

  assert len(kept) == 48
  assert kept[-1]["end"] == get_local_day_start(EXCHANGE_DAY)


def test_without_dates_readings_are_untouched():
  items = zero_readings(EXCHANGE_DAY)

  assert clamp_to_meter_window(items, None, None) is items
  assert clamp_to_meter_window(None, get_local_day_start(EXCHANGE_DAY), None) is None


class StubResponse:
  async def __aenter__(self):
    return self

  async def __aexit__(self, *args):
    return False


class StubSession:
  def get(self, url, **kwargs):
    return StubResponse()


def client_answering(rest_items, measurement_calls):
  client = EDFEnergyApiClient(api_key="test-key")
  client._account_id = ACCOUNT_ID
  client._create_client_session = lambda: StubSession()

  async def rest_auth(headers):
    return None

  async def read_response(response, url):
    return {"results": [{"consumption": i["consumption"], "interval_start": i["start"].isoformat(),
                         "interval_end": i["end"].isoformat()} for i in rest_items]}

  async def measurements(mpan, period_from, period_to, is_export=False):
    measurement_calls.append((period_from, period_to))
    return []

  client._async_get_rest_auth = rest_auth
  client.__async_read_response__ = read_response
  client._EDFEnergyApiClient__async_read_response__ = read_response
  client.async_get_electricity_measurements = measurements
  return client


@pytest.mark.asyncio
async def test_edf_s_zeros_for_a_day_before_the_meter_are_not_returned():
  """What EDF actually sent in the report: a full day of zeros for a meter not yet fitted."""
  calls = []
  client = client_answering(zero_readings(date(2026, 11, 24)), calls)
  period_from = get_local_day_start(date(2026, 11, 24))
  period_to = get_local_day_start(date(2026, 11, 25))

  result = await client.async_get_electricity_consumption(
    MPAN, NEW_SERIAL, period_from, period_to, meter_active_from=get_local_day_start(EXCHANGE_DAY))

  assert result == []
  assert calls == []


@pytest.mark.asyncio
async def test_readings_inside_the_dates_come_back_as_before():
  calls = []
  client = client_answering(zero_readings(date(2026, 11, 28)), calls)
  period_from = get_local_day_start(date(2026, 11, 28))
  period_to = get_local_day_start(date(2026, 11, 29))

  result = await client.async_get_electricity_consumption(
    MPAN, NEW_SERIAL, period_from, period_to, meter_active_from=get_local_day_start(EXCHANGE_DAY))

  assert len(result) == 48


# ── Gas meters have dates too ─────────────────────────────────────────────────

def test_gas_meters_get_the_same_window():
  info = account(meter(NEW_SERIAL, EXCHANGE_DAY),
                 gas_meters=[meter(GAS_NEW, EXCHANGE_DAY), meter(GAS_OLD, date(2023, 5, 2))])

  assert get_gas_meter_active_window(info, MPRN, GAS_OLD) == (
    get_local_day_start(date(2023, 5, 2)), get_local_day_start(EXCHANGE_DAY))
  assert get_gas_meter_active_window(info, MPRN, GAS_NEW) == (get_local_day_start(EXCHANGE_DAY), None)


# ── Backfill and gaps ─────────────────────────────────────────────────────────

def test_meter_days_are_local_and_the_last_is_inclusive():
  assert get_meter_days(DURING_OVERLAP, MPAN, OLD_SERIAL) == (date(2023, 5, 2), date(2026, 11, 26))
  assert get_meter_days(DURING_OVERLAP, MPAN, NEW_SERIAL) == (EXCHANGE_DAY, None)
  assert get_meter_days(None, MPAN, NEW_SERIAL) == (None, None)


NOW = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def last_statistic(monkeypatch):
  def _set(value):
    async def _fake(hass, statistic_id):
      return value
    monkeypatch.setattr(backfill, "async_get_last_statistic_start", _fake)
  return _set


@pytest.mark.asyncio
async def test_a_replaced_meter_never_looks_behind(last_statistic):
  """Its statistics end when it came out. Without its last day it looks a fortnight behind."""
  last_statistic(datetime(2026, 11, 26, 23, 0, tzinfo=timezone.utc))

  assert await async_get_first_missing_day(None, "x", NOW) is not None
  assert await async_get_first_missing_day(None, "x", NOW, meter_last_day=date(2026, 11, 26)) is None


@pytest.mark.asyncio
async def test_a_replaced_meter_behind_its_own_last_day_is_still_filled(last_statistic):
  last_statistic(datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc))

  assert await async_get_first_missing_day(None, "x", NOW, meter_last_day=date(2026, 11, 26)) == "2026-11-21"


@pytest.fixture
def gap_bounds(monkeypatch):
  """What the gap finder was told the supply covered."""
  seen = []

  async def _fake(hass, statistic_id, current, retention_in_days, supply_start=None, supply_end=None):
    seen.append((supply_start, supply_end))
    return []

  async def _save(*args, **kwargs):
    return None

  monkeypatch.setattr(backfill, "async_find_gaps", _fake)
  monkeypatch.setattr(backfill, "async_save_consumption_gaps", _save)
  return seen


@pytest.mark.asyncio
async def test_gaps_are_only_looked_for_while_the_new_meter_was_fitted(last_statistic, gap_bounds):
  last_statistic(NOW - timedelta(days=1))

  await async_get_earliest_missing_day(None, "x", NOW, AFTER_REMOVAL, MPAN, NEW_SERIAL)
  await async_record_outstanding_gaps(None, "x", NOW, AFTER_REMOVAL, MPAN, NEW_SERIAL, False)

  assert gap_bounds == [(EXCHANGE_DAY, None), (EXCHANGE_DAY, None)]


@pytest.mark.asyncio
async def test_gaps_for_the_old_meter_stop_at_its_last_day(last_statistic, gap_bounds):
  last_statistic(NOW - timedelta(days=1))

  await async_get_earliest_missing_day(None, "x", NOW, DURING_OVERLAP, MPAN, OLD_SERIAL)

  assert gap_bounds == [(date(2026, 5, 14), date(2026, 11, 26))]


@pytest.mark.asyncio
async def test_without_meter_dates_the_agreement_still_bounds_the_gaps(last_statistic, gap_bounds):
  last_statistic(NOW - timedelta(days=1))

  await async_get_earliest_missing_day(None, "x", NOW, NO_DATES, MPAN, NEW_SERIAL)

  assert gap_bounds == [(date(2026, 5, 14), None)]


def hourly_rows(days):
  rows = []
  total = 0.0
  for day in days:
    start = get_local_day_start(day)
    for hour in range(24):
      total += 0.5
      rows.append({"start": (start + timedelta(hours=hour)).timestamp(), "sum": total})
  return rows


def test_rows_left_from_before_the_meter_do_not_make_a_day_look_missing():
  """Statistics on the 24th and 25th, none on the 26th, the meter fitted on the 27th."""
  rows = hourly_rows([date(2026, 11, 24), date(2026, 11, 25)] +
                     [EXCHANGE_DAY + timedelta(days=i) for i in range(10)])
  current = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)

  assert [g.day for g in find_gaps(rows, current, 90, date(2026, 5, 14), None)] == [date(2026, 11, 26)]
  assert find_gaps(rows, current, 90, EXCHANGE_DAY, None) == []


class RecordingGasClient:
  def __init__(self):
    self.consumption_days = []

  async def async_get_gas_consumption(self, mprn, serial_number, period_from, period_to,
                                      meter_active_from=None, meter_active_to=None):
    self.consumption_days.append(period_from)
    return []

  async def async_get_gas_rates(self, product, code, period_from, period_to):
    return []

  async def async_get_gas_standing_charge(self, product, code, period_from, period_to):
    return {"value_inc_vat": 30.0}


@pytest.mark.asyncio
async def test_a_gas_refresh_is_kept_to_the_gas_meter_s_dates(imported):
  info = account(meter(NEW_SERIAL, EXCHANGE_DAY),
                 gas_meters=[meter(GAS_NEW, EXCHANGE_DAY), meter(GAS_OLD, date(2023, 5, 2))])

  new_client = RecordingGasClient()
  await refresh.async_refresh_previous_gas_consumption_data(
    hass_for(info), new_client, ACCOUNT_ID, "2026-11-24", MPRN, GAS_NEW, "m³", 40.0, notify=False)
  old_client = RecordingGasClient()
  await refresh.async_refresh_previous_gas_consumption_data(
    hass_for(info), old_client, ACCOUNT_ID, "2026-11-24", MPRN, GAS_OLD, "m³", 40.0, notify=False)

  assert new_client.consumption_days[0] == get_local_day_start(EXCHANGE_DAY)
  assert old_client.consumption_days == [get_local_day_start(date(2026, 11, d)) for d in (24, 25, 26)]
