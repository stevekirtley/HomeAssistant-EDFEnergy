"""A smart meter exchanged on the same MPAN (issue #62).

For a few days EDF list the old and the new meter against the meter point, then drop the old
one. Readings taken by meter point carry no serial number, so both meters were handed the
same readings, and once the old meter was dropped its coordinators logged a tariff error every
minute until the integration was reloaded.
"""
from datetime import date, datetime, timedelta, timezone
import logging

import pytest

from custom_components.edfenergy_uk.api_client import EDFEnergyApiClient
from custom_components.edfenergy_uk.coordinators import (
  get_electricity_meter_active_window,
  is_meter_in_account,
)
from custom_components.edfenergy_uk.coordinators import previous_consumption_and_rates
from custom_components.edfenergy_uk.coordinators.previous_consumption_and_rates import (
  PreviousConsumptionCoordinatorResult,
  async_fetch_consumption_and_rates,
)
from custom_components.edfenergy_uk.coordinators.electricity_rates import async_refresh_electricity_rates_data
from custom_components.edfenergy_uk.coordinators.gas_rates import async_refresh_gas_rates_data
from custom_components.edfenergy_uk.utils import get_local_day_start

MPAN = "1000000000001"
MPRN = "1000000001"
OLD_SERIAL = "OLD0000001"
NEW_SERIAL = "NEW0000001"
GAS_SERIAL = "GAS0000001"
EXCHANGE_DAY = date(2026, 11, 27)

AGREEMENTS = [{
  "start": "2026-01-01T00:00:00Z",
  "end": None,
  "tariff_code": "E-1R-TEST_PRODUCT-E",
  "product_code": "TEST_PRODUCT",
}]

def meter(serial, active_from, active_to=None):
  return {
    "serial_number": serial,
    "active_from": active_from,
    "active_to": active_to,
    "is_export": False,
    "is_smart_meter": True,
  }

def account(*meters, gas_meters=None):
  return {
    "id": "A-TEST0001",
    "electricity_meter_points": [{
      "mpan": MPAN,
      "meters": list(meters),
      "agreements": AGREEMENTS,
    }],
    "gas_meter_points": [{
      "mprn": MPRN,
      "meters": gas_meters if gas_meters is not None else [],
      "agreements": AGREEMENTS,
    }],
  }

DURING_OVERLAP = account(
  meter(NEW_SERIAL, EXCHANGE_DAY),
  meter(OLD_SERIAL, date(2023, 5, 2)),
)
AFTER_REMOVAL = account(meter(NEW_SERIAL, EXCHANGE_DAY))

# Active window

def test_while_both_meters_are_listed_the_old_one_stops_where_the_new_one_starts():
  assert get_electricity_meter_active_window(DURING_OVERLAP, MPAN, OLD_SERIAL) == (
    get_local_day_start(date(2023, 5, 2)),
    get_local_day_start(EXCHANGE_DAY),
  )

def test_the_new_meter_runs_from_the_exchange_with_no_end():
  assert get_electricity_meter_active_window(DURING_OVERLAP, MPAN, NEW_SERIAL) == (
    get_local_day_start(EXCHANGE_DAY),
    None,
  )

def test_without_a_successor_active_to_ends_the_window_after_that_day():
  info = account(meter(OLD_SERIAL, date(2023, 5, 2), date(2026, 11, 26)))

  assert get_electricity_meter_active_window(info, MPAN, OLD_SERIAL)[1] == get_local_day_start(EXCHANGE_DAY)

def test_a_successor_earlier_than_active_to_wins():
  info = account(
    meter(NEW_SERIAL, EXCHANGE_DAY),
    meter(OLD_SERIAL, date(2023, 5, 2), date(2026, 11, 30)),
  )

  assert get_electricity_meter_active_window(info, MPAN, OLD_SERIAL)[1] == get_local_day_start(EXCHANGE_DAY)

def test_an_unknown_meter_or_missing_dates_leave_the_window_open():
  assert get_electricity_meter_active_window(DURING_OVERLAP, MPAN, "UNKNOWN") == (None, None)
  assert get_electricity_meter_active_window(None, MPAN, OLD_SERIAL) == (None, None)
  assert get_electricity_meter_active_window(account(meter(OLD_SERIAL, None)), MPAN, OLD_SERIAL) == (None, None)

# Presence

def test_presence_follows_what_edf_list():
  assert is_meter_in_account(DURING_OVERLAP, MPAN, OLD_SERIAL, True)
  assert is_meter_in_account(AFTER_REMOVAL, MPAN, OLD_SERIAL, True) == False
  assert is_meter_in_account(AFTER_REMOVAL, "9999999999999", NEW_SERIAL, True) == False
  assert is_meter_in_account(account(gas_meters=[meter(GAS_SERIAL, None)]), MPRN, GAS_SERIAL, False)
  assert is_meter_in_account(AFTER_REMOVAL, MPRN, GAS_SERIAL, False) == False
  assert is_meter_in_account(None, MPAN, NEW_SERIAL, True) == False

# The meter point fallback

class StubResponse:
  async def __aenter__(self):
    return self
  async def __aexit__(self, *args):
    return False

class StubSession:
  def get(self, url, **kwargs):
    return StubResponse()

def client_with_empty_rest(measurement_calls):
  client = EDFEnergyApiClient(api_key="test-key")
  client._account_id = "A-TEST0001"
  client._create_client_session = lambda: StubSession()

  async def rest_auth(headers):
    return None
  async def read_response(response, url):
    return {"results": []}
  async def measurements(mpan, period_from, period_to, is_export=False):
    measurement_calls.append((period_from, period_to))
    return [{"consumption": 0.5, "start": period_from, "end": period_from + timedelta(minutes=30)}]

  client._async_get_rest_auth = rest_auth
  client.__async_read_response__ = read_response
  client.async_get_electricity_measurements = measurements
  return client

@pytest.mark.asyncio
async def test_the_fallback_is_clipped_to_the_meter_s_window():
  calls = []
  client = client_with_empty_rest(calls)
  period_from = datetime(2026, 11, 26, tzinfo=timezone.utc)
  period_to = datetime(2026, 11, 29, tzinfo=timezone.utc)
  meter_from = get_local_day_start(EXCHANGE_DAY)

  result = await client.async_get_electricity_consumption(MPAN, NEW_SERIAL, period_from, period_to, meter_active_from=meter_from)

  assert calls == [(meter_from, period_to)]
  assert len(result) == 1

@pytest.mark.asyncio
async def test_a_meter_taken_out_before_the_window_gets_nothing_and_no_request():
  """The duplicate in the report: the old meter was handed the new meter's readings."""
  calls = []
  client = client_with_empty_rest(calls)
  period_from = datetime(2026, 11, 28, tzinfo=timezone.utc)
  period_to = datetime(2026, 11, 29, tzinfo=timezone.utc)

  result = await client.async_get_electricity_consumption(MPAN, OLD_SERIAL, period_from, period_to, meter_active_to=get_local_day_start(EXCHANGE_DAY))

  assert calls == []
  assert result == []

@pytest.mark.asyncio
async def test_without_a_window_the_fallback_is_unchanged():
  calls = []
  client = client_with_empty_rest(calls)
  period_from = datetime(2026, 11, 28, tzinfo=timezone.utc)
  period_to = datetime(2026, 11, 29, tzinfo=timezone.utc)

  await client.async_get_electricity_consumption(MPAN, NEW_SERIAL, period_from, period_to)

  assert calls == [(period_from, period_to)]

# A removed meter's coordinators

class NoCallsClient:
  """Any request at all is a failure: a removed meter shouldn't be asked about."""
  def __getattr__(self, name):
    raise AssertionError(f"{name} called for a meter no longer on the account")

@pytest.mark.asyncio
async def test_previous_consumption_for_a_removed_meter_is_skipped_and_logged_once(caplog):
  previous_consumption_and_rates._REMOVED_METERS_LOGGED.clear()
  previous = PreviousConsumptionCoordinatorResult(datetime(2026, 11, 30, tzinfo=timezone.utc), 1, [], [], 0.5)
  current = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)

  with caplog.at_level(logging.DEBUG, logger="custom_components.edfenergy_uk.coordinators.previous_consumption_and_rates"):
    for _ in range(3):
      result = await async_fetch_consumption_and_rates(
        previous, current, AFTER_REMOVAL, NoCallsClient(), MPAN, OLD_SERIAL, True, True, lambda *args: None
      )

  assert result is previous
  assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
  assert len([r for r in caplog.records if "no longer on your account" in r.getMessage()]) == 1

@pytest.mark.asyncio
async def test_a_removed_meter_does_not_also_raise_no_active_tariff():
  raised = []
  removed = []
  async def raise_no_active():
    raised.append(True)
  async def remove_no_active():
    removed.append(True)

  result = await async_refresh_electricity_rates_data(
    datetime(2026, 12, 1, 12, tzinfo=timezone.utc), NoCallsClient(), AFTER_REMOVAL, MPAN, OLD_SERIAL,
    True, False, None, {}, lambda *args: None,
    raise_no_active_rate=raise_no_active, remove_no_active_rate=remove_no_active,
  )

  assert result is None
  assert raised == []
  assert removed == [True]

@pytest.mark.asyncio
async def test_a_listed_meter_with_no_tariff_still_raises_no_active_tariff():
  raised = []
  async def raise_no_active():
    raised.append(True)
  info = account(meter(NEW_SERIAL, EXCHANGE_DAY))
  info["electricity_meter_points"][0]["agreements"] = []

  await async_refresh_electricity_rates_data(
    datetime(2026, 12, 1, 12, tzinfo=timezone.utc), NoCallsClient(), info, MPAN, NEW_SERIAL,
    True, False, None, {}, lambda *args: None,
    raise_no_active_rate=raise_no_active,
  )

  assert raised == [True]

@pytest.mark.asyncio
async def test_a_removed_gas_meter_does_not_raise_no_active_tariff():
  raised = []
  async def raise_no_active():
    raised.append(True)

  result = await async_refresh_gas_rates_data(
    datetime(2026, 12, 1, 12, tzinfo=timezone.utc), NoCallsClient(), AFTER_REMOVAL, MPRN, GAS_SERIAL,
    None, lambda *args: None, raise_no_active_rate=raise_no_active,
  )

  assert result is None
  assert raised == []
