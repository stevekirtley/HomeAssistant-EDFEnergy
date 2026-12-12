"""Putting right statistics recorded for days a meter wasn't fitted (issue #62).

Hours outside the meter's dates are kept, because the recorder can't delete single hours,
but made to add nothing; every hour after them has its running sum brought down by the same
amount. The dashboard reads the change from hour to hour, so that is all it sees.
"""
from datetime import date, datetime, timedelta, timezone

import pytest
from homeassistant.util.dt import DEFAULT_TIME_ZONE, get_time_zone, set_default_time_zone

from custom_components.edfenergy_uk.statistics import meter_exchange
from custom_components.edfenergy_uk.statistics.meter_exchange import (
  MeterWindowError,
  async_repair_meter_statistics,
  find_meter_window,
  remove_hours_outside,
  statistic_prefix,
)
from custom_components.edfenergy_uk.utils import get_local_day_start

MPAN = "1000000000001"
MPRN = "1000000001"
OLD = "OLD0000001"
NEW = "NEW0000001"
OTHER = "OTH0000001"
FITTED = date(2026, 11, 27)


@pytest.fixture(autouse=True)
def british_time():
  original = DEFAULT_TIME_ZONE
  set_default_time_zone(get_time_zone("Europe/London"))
  yield
  set_default_time_zone(original)


def meter(serial, active_from, active_to=None):
  return {"serial_number": serial, "active_from": active_from, "active_to": active_to}


def account(*meters, gas=None):
  return {
    "electricity_meter_points": [{"mpan": MPAN, "meters": list(meters), "agreements": []}],
    "gas_meter_points": [{"mprn": MPRN, "meters": gas or [], "agreements": []}],
  }


def day_rows(days_and_hourly, start_sum=0.0, state_resets=True):
  """{day: [24 hourly changes]} as the recorder hands them back."""
  rows = []
  total = start_sum
  for day, changes in days_and_hourly:
    start = get_local_day_start(day)
    state = 0.0
    for hour, change in enumerate(changes):
      total += change
      state += change
      rows.append({"start": (start + timedelta(hours=hour)).timestamp(), "sum": round(total, 6),
                   "state": round(state, 6), "last_reset": start.timestamp()})
  return rows


def changes(rows, corrected):
  """The hour to hour change once the corrected rows are laid over the originals."""
  by_start = {r["start"]: r for r in corrected}
  merged = [by_start.get(r["start"], r) for r in rows]
  out, previous = [], 0.0
  for r in merged:
    out.append(round(r["sum"] - previous, 6))
    previous = r["sum"]
  return out


STANDING = [0.6] + [0.0] * 23


# ── The arithmetic ────────────────────────────────────────────────────────────

def test_the_new_meter_loses_its_standing_charges_from_before_it_was_fitted():
  """The lab figures: £0.60 on the 24th and 25th, nothing on the 26th, fitted on the 27th."""
  real = [0.6] + [0.0] * 8 + [0.02] + [0.0] * 13 + [0.09]
  rows = day_rows([(date(2026, 11, 24), STANDING), (date(2026, 11, 25), STANDING),
                   (FITTED, real[:24]), (date(2026, 11, 28), STANDING)])

  corrected, removed, hours, first, last = remove_hours_outside(rows, get_local_day_start(FITTED), None)

  assert removed == pytest.approx(1.2)
  assert hours == 48
  assert first == rows[0]["start"]
  assert last == rows[47]["start"]
  deltas = changes(rows, corrected)
  assert sum(deltas[:48]) == pytest.approx(0)
  assert deltas[48:] == [round(c, 6) for c in real[:24] + STANDING]
  # The 27th now starts from nothing, as it would have with no stray days before it.
  by_start = {r["start"]: r for r in corrected}
  assert by_start[rows[48]["start"]]["sum"] == pytest.approx(0.6)


def test_the_old_meter_loses_the_days_after_it_came_out():
  rows = day_rows([(date(2026, 11, 26), [0.5] * 24), (FITTED, [0.7] * 24), (date(2026, 11, 28), [0.9] * 24)])

  corrected, removed, hours, _, _ = remove_hours_outside(rows, None, get_local_day_start(FITTED))

  assert removed == pytest.approx(0.7 * 24 + 0.9 * 24)
  assert hours == 48
  deltas = changes(rows, corrected)
  assert deltas[:24] == [0.5] * 24
  assert sum(deltas[24:]) == pytest.approx(0)
  assert all(r["state"] == 0.0 for r in corrected)


def test_history_before_the_meter_point_sum_is_kept():
  """The old meter has years behind it; only the end moves."""
  rows = day_rows([(date(2026, 11, 26), [0.5] * 24), (FITTED, [0.7] * 24)], start_sum=1234.5)
  rows[0]["sum"] = 1234.5 + 0.5  # as if earlier rows existed - they are read in full in practice

  corrected, _, _, _, _ = remove_hours_outside(rows, None, get_local_day_start(FITTED))

  assert {r["start"] for r in corrected} == {r["start"] for r in rows[24:]}


def test_a_meter_inside_its_dates_is_left_alone():
  rows = day_rows([(FITTED, [0.7] * 24), (date(2026, 11, 28), [0.9] * 24)])

  corrected, removed, hours, first, last = remove_hours_outside(rows, get_local_day_start(FITTED), None)

  assert corrected == []
  assert removed == 0
  assert hours == 0
  assert first is None and last is None


def test_days_outside_both_ends_are_removed_and_the_middle_kept():
  rows = day_rows([(date(2026, 11, 24), STANDING), (FITTED, [0.1] * 24), (date(2026, 11, 28), [0.2] * 24),
                   (date(2026, 11, 29), [0.3] * 24)])

  corrected, removed, _, _, _ = remove_hours_outside(
    rows, get_local_day_start(FITTED), get_local_day_start(date(2026, 11, 29)))

  assert removed == pytest.approx(0.6 + 0.3 * 24)
  deltas = changes(rows, corrected)
  assert deltas[24:72] == [0.1] * 24 + [0.2] * 24
  assert sum(deltas[:24]) == pytest.approx(0) and sum(deltas[72:]) == pytest.approx(0)


def test_a_meter_fitted_in_summer_is_cut_at_its_local_midnight():
  fitted = date(2026, 6, 10)
  rows = day_rows([(date(2026, 6, 9), STANDING), (fitted, [0.1] * 24)])

  _, removed, hours, _, _ = remove_hours_outside(rows, get_local_day_start(fitted), None)

  assert hours == 24
  assert removed == pytest.approx(0.6)


# ── Working out the dates ─────────────────────────────────────────────────────

def test_a_listed_meter_uses_its_own_dates():
  info = account(meter(NEW, FITTED), meter(OLD, date(2023, 5, 2)))

  assert find_meter_window([info], MPAN, NEW, True)[:2] == (get_local_day_start(FITTED), None)
  assert find_meter_window([info], MPAN, OLD, True) == (
    get_local_day_start(date(2023, 5, 2)), get_local_day_start(FITTED), "account")


def test_a_meter_edf_have_dropped_ends_where_its_one_replacement_starts():
  """The reporter's position: the old meter is no longer on the account at all."""
  assert find_meter_window([account(meter(NEW, FITTED))], MPAN, OLD, True) == (
    None, get_local_day_start(FITTED), "replacement")


def test_a_dropped_meter_with_more_than_one_other_meter_needs_a_date():
  info = account(meter(NEW, FITTED), meter(OTHER, date(2025, 1, 1)))

  with pytest.raises(MeterWindowError):
    find_meter_window([info], MPAN, OLD, True)

  assert find_meter_window([info], MPAN, OLD, True, last_day=date(2026, 11, 26))[1] == get_local_day_start(FITTED)


def test_dates_given_by_hand_win():
  info = account(meter(NEW, FITTED))

  start, end, source = find_meter_window([info], MPAN, NEW, True, first_day=date(2026, 11, 28))
  assert (start, end, source) == (get_local_day_start(date(2026, 11, 28)), None, "given")

  assert find_meter_window([], MPAN, NEW, True, date(2026, 1, 1), date(2026, 1, 31)) == (
    get_local_day_start(date(2026, 1, 1)), get_local_day_start(date(2026, 2, 1)), "given")


def test_nonsense_or_missing_dates_are_refused():
  with pytest.raises(MeterWindowError):
    find_meter_window([], MPAN, NEW, True, date(2026, 2, 1), date(2026, 1, 1))
  with pytest.raises(MeterWindowError):
    find_meter_window([], MPAN, NEW, True)
  with pytest.raises(MeterWindowError):
    find_meter_window([account(meter(NEW, None))], MPAN, NEW, True)


def test_gas_meters_are_found_on_their_own_points():
  info = account(gas=[meter(NEW, FITTED)])

  assert find_meter_window([info], MPRN, NEW, False)[:2] == (get_local_day_start(FITTED), None)


# ── The action end to end, with the recorder stood in for ────────────────────

class FakeRecorder:
  def __init__(self, statistics):
    self.statistics = statistics
    self.metadata = {sid: (i, {"statistic_id": sid, "source": "edf_energy", "name": sid,
                               "unit_of_measurement": "GBP" if "cost" in sid else "kWh",
                               "has_sum": True, "mean_type": 0, "unit_class": None})
                     for i, sid in enumerate(statistics)}
    self.written = {}

  async def async_add_executor_job(self, func, *args):
    return func(*args)


@pytest.fixture
def recorder(monkeypatch):
  def _make(statistics):
    fake = FakeRecorder(statistics)
    monkeypatch.setattr(meter_exchange, "get_instance", lambda hass: fake)
    monkeypatch.setattr(meter_exchange, "get_metadata",
                        lambda hass, statistic_source=None: fake.metadata)
    monkeypatch.setattr(meter_exchange, "statistics_during_period",
                        lambda hass, start, end, ids, period, units, types:
                          {sid: rows for sid, rows in fake.statistics.items() if sid in ids})

    def _add(hass, metadata, stats):
      fake.written[metadata["statistic_id"]] = (metadata, stats)
    monkeypatch.setattr(meter_exchange, "async_add_external_statistics", _add)
    return fake
  return _make


def ids_for(serial, mpxn, electricity=True):
  prefix = statistic_prefix(electricity, serial, mpxn)
  return [f"{prefix}previous_accumulative_consumption", f"{prefix}previous_accumulative_cost",
          f"{prefix}previous_accumulative_cost_includingsc"]


@pytest.mark.asyncio
async def test_without_confirm_nothing_is_written(recorder):
  rows = day_rows([(date(2026, 11, 24), STANDING), (FITTED, [0.1] * 24)])
  fake = recorder({sid: rows for sid in ids_for(NEW, MPAN)} | {"edf_energy:electricity_other_1_previous_accumulative_cost": rows})

  report = await async_repair_meter_statistics(None, [account(meter(NEW, FITTED))], NEW, MPAN)

  assert fake.written == {}
  assert report["applied"] is False
  assert report["fuel"] == "electricity"
  assert report["kept_from"] == "2026-11-27" and report["kept_until"] is None
  assert [s["statistic_id"] for s in report["statistics"]] == sorted(ids_for(NEW, MPAN))
  assert all(s["amount_removed"] == pytest.approx(0.6) and s["hours_removed"] == 24 for s in report["statistics"])


@pytest.mark.asyncio
async def test_with_confirm_only_this_meter_s_statistics_are_rewritten(recorder):
  rows = day_rows([(date(2026, 11, 24), STANDING), (FITTED, [0.1] * 24)])
  other = "edf_energy:electricity_oth0000001_1000000000001_previous_accumulative_cost"
  fake = recorder({sid: rows for sid in ids_for(NEW, MPAN)} | {other: rows})

  report = await async_repair_meter_statistics(None, [account(meter(NEW, FITTED))], NEW, MPAN, confirm=True)

  assert report["applied"] is True
  assert set(fake.written) == set(ids_for(NEW, MPAN))
  metadata, stats = fake.written[ids_for(NEW, MPAN)[0]]
  assert metadata["statistic_id"] == ids_for(NEW, MPAN)[0]
  assert len(stats) == 48
  assert stats[-1]["sum"] == pytest.approx(2.4)
  assert stats[0]["start"].tzinfo is not None


@pytest.mark.asyncio
async def test_the_dropped_old_meter_is_repaired_from_its_replacement_s_date(recorder):
  rows = day_rows([(date(2026, 11, 26), [0.5] * 24), (FITTED, [0.7] * 24)])
  fake = recorder({sid: rows for sid in ids_for(OLD, MPAN)})

  report = await async_repair_meter_statistics(None, [account(meter(NEW, FITTED))], OLD, MPAN, confirm=True)

  assert report["kept_until"] == "2026-11-26"
  assert report["dates_from"] == "replacement"
  assert all(s["amount_removed"] == pytest.approx(16.8) for s in report["statistics"])
  assert len(fake.written) == 3


@pytest.mark.asyncio
async def test_a_gas_meter_is_recognised_from_its_statistics(recorder):
  rows = day_rows([(date(2026, 11, 24), STANDING), (FITTED, [0.1] * 24)])
  recorder({sid: rows for sid in ids_for(NEW, MPRN, electricity=False)})

  report = await async_repair_meter_statistics(None, [account(gas=[meter(NEW, FITTED)])], NEW, MPRN)

  assert report["fuel"] == "gas"
  assert len(report["statistics"]) == 3


@pytest.mark.asyncio
async def test_a_meter_with_no_statistics_is_refused(recorder):
  recorder({})

  with pytest.raises(MeterWindowError):
    await async_repair_meter_statistics(None, [account(meter(NEW, FITTED))], NEW, MPAN)
