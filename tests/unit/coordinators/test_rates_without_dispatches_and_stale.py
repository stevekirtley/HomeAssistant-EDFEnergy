"""Rates for a smart charging tariff when the dispatches don't arrive, and rates that stop refreshing (#51).

The rates wait for the dispatches after a start so the off peak sensor doesn't go off and back
on under a running charge. That wait used to have no end: dispatches that never loaded meant no
rates at all, and every sensor built on them sat on whatever it last said. These pin down that
the wait still happens, that it ends, and that the dispatches are applied when they do arrive.

The rest cover the repair for rates that have stopped refreshing - raised only on evidence of
failure, never for rates that are simply not moving because there is nothing new to fetch.
"""
from datetime import datetime, timedelta

import mock
import pytest

from custom_components.edfenergy_uk.api_client import EDFEnergyApiClient
from custom_components.edfenergy_uk.api_client.intelligent_dispatches import IntelligentDispatchItem, IntelligentDispatches
from custom_components.edfenergy_uk.coordinators import electricity_rates as rates_module
from custom_components.edfenergy_uk.coordinators.electricity_rates import (
  ElectricityRatesCoordinatorResult,
  async_refresh_electricity_rates_data,
  rates_stale_since,
  update_rates_stale_issue,
)
from custom_components.edfenergy_uk.coordinators.intelligent_dispatches import IntelligentDispatchesCoordinatorResult
from custom_components.edfenergy_uk.storage.intelligent_dispatches_history import IntelligentDispatchesHistory
from tests.unit.coordinators.test_async_refresh_electricity_rates_data import get_account_info, mpan, serial_number
from unit import create_rate_data

CURRENT = datetime.strptime("2023-07-14T10:30:01+01:00", "%Y-%m-%dT%H:%M:%S%z")
PERIOD_FROM = (CURRENT - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
PERIOD_TO = (CURRENT + timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
SMART_ACCOUNT = get_account_info(product_code="INTELLI-VAR-22-10-14")
PEAK, OFF_PEAK = 30, 7


class Api:
  """Counts the calls and hands back two-price rates for whatever period is asked for."""

  def __init__(self):
    self.calls = 0

  async def get(self, *args, **kwargs):
    self.calls += 1
    *_, period_from, period_to = args
    return create_rate_data(period_from, period_to, [PEAK, OFF_PEAK])


async def refresh(api, existing, dispatches, current=CURRENT, wait_until=None):
  with mock.patch.multiple(EDFEnergyApiClient, async_get_electricity_rates=api.get):
    return await async_refresh_electricity_rates_data(
      current, EDFEnergyApiClient("NOT_REAL"), SMART_ACCOUNT, mpan, serial_number, True, False,
      existing, dispatches, lambda name, data: None, dispatches_wait_until=wait_until,
    )


def a_dispatch(start, end, retrieved):
  planned = [IntelligentDispatchItem(start, end, -5, "smart-charge", None)]
  return {"1": IntelligentDispatchesCoordinatorResult(
    retrieved, 1, IntelligentDispatches("SMART_CONTROL_IN_PROGRESS", planned, []), IntelligentDispatchesHistory([]), 1, retrieved)}


def value_at(result, when):
  return next(r["value_inc_vat"] for r in result.rates if r["start"] <= when < r["end"])


# ── waiting for the dispatches ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_within_the_wait_nothing_is_published_without_the_dispatches():
  api = Api()

  result = await refresh(api, None, {"1": None}, wait_until=CURRENT + timedelta(minutes=1))

  assert result is None
  assert api.calls == 0


@pytest.mark.asyncio
async def test_without_a_wait_given_it_waits_as_it_always_has():
  api = Api()

  result = await refresh(api, None, {"1": None}, wait_until=None)

  assert result is None
  assert api.calls == 0


@pytest.mark.asyncio
async def test_once_the_wait_is_over_the_rates_are_published_without_them():
  api = Api()

  result = await refresh(api, None, {"1": None}, wait_until=CURRENT - timedelta(seconds=1))

  assert result is not None
  assert api.calls == 1
  assert result.rates[0]["start"] == PERIOD_FROM and result.rates[-1]["end"] == PERIOD_TO
  # Nothing adjusted: there was nothing to adjust with.
  assert not any(r.get("is_intelligent_adjusted") for r in result.rates)


@pytest.mark.asyncio
async def test_dispatches_that_arrive_after_the_wait_are_applied_without_waiting_for_the_next_fetch():
  api = Api()
  first = await refresh(api, None, {"1": None}, wait_until=CURRENT - timedelta(seconds=1))
  peak_slot = next(r for r in first.rates if r["value_inc_vat"] == PEAK and r["start"] > CURRENT)
  assert value_at(first, peak_slot["start"]) == PEAK

  later = CURRENT + timedelta(minutes=2)
  dispatches = a_dispatch(peak_slot["start"], peak_slot["end"], CURRENT + timedelta(minutes=1))
  second = await refresh(api, first, dispatches, current=later, wait_until=CURRENT - timedelta(seconds=1))

  assert api.calls == 1    # the cached rates were adjusted, not fetched again
  assert value_at(second, peak_slot["start"]) == OFF_PEAK
  assert next(r for r in second.rates if r["start"] == peak_slot["start"])["is_intelligent_adjusted"] is True


@pytest.mark.asyncio
async def test_dispatches_that_are_there_are_used_whatever_the_wait():
  api = Api()
  start = CURRENT.replace(minute=0, second=0) + timedelta(hours=2)

  result = await refresh(api, None, a_dispatch(start, start + timedelta(minutes=30), CURRENT),
                         wait_until=CURRENT + timedelta(minutes=5))

  assert api.calls == 1
  assert value_at(result, start) == OFF_PEAK


# ── no tariff for a while ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_with_no_tariff_the_cached_rates_are_kept_and_the_repair_still_raised():
  api = Api()
  existing = ElectricityRatesCoordinatorResult(CURRENT, 1, create_rate_data(PERIOD_FROM, PERIOD_TO, [PEAK, OFF_PEAK]))
  raised = []

  async def raise_no_active_rate():
    raised.append(True)

  with mock.patch.multiple(EDFEnergyApiClient, async_get_electricity_rates=api.get):
    result = await async_refresh_electricity_rates_data(
      CURRENT, EDFEnergyApiClient("NOT_REAL"), get_account_info(is_active_agreement=False), mpan, serial_number,
      True, False, existing, {}, lambda name, data: None, raise_no_active_rate=raise_no_active_rate,
    )

  assert result is existing
  assert raised == [True]
  assert api.calls == 0


# ── when rates stop refreshing ────────────────────────────────────────────────

def result(last_evaluated, error=None, rates=True):
  return ElectricityRatesCoordinatorResult(
    last_evaluated, 1, create_rate_data(PERIOD_FROM, PERIOD_TO, [PEAK, OFF_PEAK]) if rates else None, last_error=error)


@pytest.mark.parametrize("age,error,failing,expected_stale", [
  (timedelta(hours=20), None, False, False),        # nothing to fetch is not a failure
  (timedelta(hours=5, minutes=59), Exception("x"), False, False),
  (timedelta(hours=6), Exception("x"), False, True),
  (timedelta(hours=30), Exception("x"), False, True),
  (timedelta(hours=7), None, True, True),           # a refresh that raised leaves no error behind
  (timedelta(hours=5), None, True, False),
])
def test_the_rates_are_only_called_stale_on_failures_that_have_gone_on(age, error, failing, expected_stale):
  since = rates_stale_since(result(CURRENT - age, error), CURRENT, failing)

  assert (since == CURRENT - age) if expected_stale else since is None


def test_no_result_at_all_is_left_to_the_repairs_that_explain_it():
  # No tariff, no account or a removed meter already have repairs; a second one about the same
  # meter only confuses (#62).
  assert rates_stale_since(None, CURRENT, failing=True) is None


def test_a_first_fetch_that_never_worked_is_stale_once_it_has_gone_on():
  never = result(CURRENT - timedelta(hours=7), Exception("auth"), rates=False)

  assert rates_stale_since(never, CURRENT) == CURRENT - timedelta(hours=7)


class Issues:
  def __init__(self):
    self.open = {}

  def create(self, hass, domain, key, **kwargs):
    self.open[key] = kwargs

  def delete(self, hass, domain, key):
    self.open.pop(key, None)


@pytest.fixture
def issues(monkeypatch):
  registry = Issues()
  monkeypatch.setattr(rates_module.ir, "async_create_issue", registry.create)
  monkeypatch.setattr(rates_module.ir, "async_delete_issue", registry.delete)
  return registry


def test_the_repair_is_raised_with_when_the_rates_last_refreshed(issues):
  update_rates_stale_issue(None, "A-TEST", mpan, serial_number, result(CURRENT - timedelta(hours=8), Exception("x")), CURRENT)

  [issue] = issues.open.values()
  assert issue["translation_key"] == "electricity_rates_stale"
  assert issue["is_fixable"] is False
  assert issue["translation_placeholders"]["mpan"] == mpan
  assert issue["translation_placeholders"]["since"]


def test_the_repair_clears_itself_once_the_rates_refresh(issues):
  update_rates_stale_issue(None, "A-TEST", mpan, serial_number, result(CURRENT - timedelta(hours=8), Exception("x")), CURRENT)
  update_rates_stale_issue(None, "A-TEST", mpan, serial_number, result(CURRENT), CURRENT)

  assert issues.open == {}
