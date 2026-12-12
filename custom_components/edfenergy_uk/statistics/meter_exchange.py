"""Taking a meter's statistics back to the days it was actually fitted (issue #62).

Before 21.2.1, a meter exchanged on the same meter point could be left with statistics for
days it was not on the wall:

  * the old meter was handed the new meter's readings for the days EDF listed both, because
    readings taken by meter point carry no serial number
  * the new meter was given days before it was fitted - EDF answer its consumption endpoint
    with zeros for them - and each of those days picked up a standing charge

The integration no longer writes either, but statistics already recorded stay as they are,
and the energy dashboard double counts them. This removes them.

The recorder has no way to delete individual hours of a statistic, so each hour outside the
meter's dates is kept but made to add nothing, and every hour after it has its running sum
brought down by what was taken out. That is what the dashboard reads - the change in the sum
from one hour to the next - so the days outside the dates read as nothing and the days inside
are untouched.

Nothing is written unless asked to. Without `confirm` it only reports what it would change.
"""
import logging
from datetime import date, datetime, timedelta, timezone

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData
from homeassistant.components.recorder.statistics import (
  async_add_external_statistics,
  get_metadata,
  statistics_during_period,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.dt import as_local, utc_from_timestamp

from ..const import STATISTICS_SOURCE
from ..coordinators import get_meter_active_window
from ..utils import get_local_day_start

_LOGGER = logging.getLogger(__name__)

# Statistics are read from here on. Anything earlier than the integration could have written.
_HISTORY_START = datetime(2000, 1, 1, tzinfo=timezone.utc)

# Sums are floats; anything smaller than this is rounding, not a change.
_TOLERANCE = 1e-6


class MeterWindowError(ValueError):
  """The meter's dates could not be worked out, so nothing can safely be removed."""


def statistic_prefix(is_electricity: bool, serial_number: str, mpxn: str) -> str:
  """Every statistic this integration writes for a meter starts with this, import and export alike."""
  return f"{STATISTICS_SOURCE}:{'electricity' if is_electricity else 'gas'}_{serial_number}_{mpxn}_".lower()


def find_meter_window(account_infos, mpxn: str, serial_number: str, is_electricity: bool,
                      first_day: date | None = None, last_day: date | None = None):
  """When the meter was fitted, as (start, end, how it was worked out), either end None if open.

  Days given by hand win. Otherwise the account says: a meter still listed has its own dates,
  and a meter EDF have since dropped from the point ends where its one replacement starts. With
  more than one other meter on the point it cannot be told which replaced it, so dates are
  needed.
  """
  start = get_local_day_start(first_day) if first_day is not None else None
  end = get_local_day_start(last_day + timedelta(days=1)) if last_day is not None else None
  if first_day is not None and last_day is not None:
    if last_day < first_day:
      raise MeterWindowError("last_day is before first_day")
    return (start, end, "given")

  points_key = "electricity_meter_points" if is_electricity else "gas_meter_points"
  identifier_key = "mpan" if is_electricity else "mprn"

  for account_info in account_infos or []:
    for point in (account_info or {}).get(points_key) or []:
      if point.get(identifier_key) != mpxn:
        continue

      meters = point.get("meters") or []
      if any(m.get("serial_number") == serial_number for m in meters):
        listed_start, listed_end = get_meter_active_window(account_info, mpxn, serial_number, is_electricity)
        start = start if start is not None else listed_start
        end = end if end is not None else listed_end
        source = "given" if first_day is not None or last_day is not None else "account"
        if start is None and end is None:
          raise MeterWindowError(
            "EDF give no dates for this meter. Pass first_day and/or last_day to say when it was fitted."
          )
        return (start, end, source)

      others = [m for m in meters if m.get("active_from") is not None]
      if end is None:
        if len(others) != 1:
          raise MeterWindowError(
            "This meter is no longer on your account and it can't be told which meter replaced it. "
            "Pass last_day, the last day it was fitted."
          )
        end = get_local_day_start(others[0]["active_from"])
      return (start, end, "given" if first_day is not None or last_day is not None else "replacement")

  if start is None and end is None:
    raise MeterWindowError(
      "This meter point isn't on any of your accounts. Pass first_day and/or last_day."
    )
  return (start, end, "given")


def _is_outside(row_start: float, start: datetime | None, end: datetime | None) -> bool:
  if start is not None and row_start < start.timestamp():
    return True
  if end is not None and row_start >= end.timestamp():
    return True
  return False


def remove_hours_outside(rows: list, start: datetime | None, end: datetime | None):
  """The rows to write back, and what was removed.

  `rows` are the statistic's hours as the recorder gives them, oldest first and from the very
  first, so the sum before the first row is nothing. Only rows whose values change are returned.
  """
  removed = 0.0
  hours = 0
  first = last = None
  previous_original = 0.0
  previous_corrected = 0.0
  changed = []

  for row in rows:
    original_sum = row.get("sum") or 0.0
    change = original_sum - previous_original
    previous_original = original_sum

    if _is_outside(row["start"], start, end):
      removed += change
      hours += 1
      first = row["start"] if first is None else first
      last = row["start"]
      new_sum = previous_corrected
      new_state = 0.0
    else:
      new_sum = original_sum - removed
      new_state = row.get("state")

    new_sum = round(new_sum, 6)
    previous_corrected = new_sum

    if abs(new_sum - original_sum) > _TOLERANCE or (new_state != row.get("state")):
      changed.append({
        "start": row["start"],
        "sum": new_sum,
        "state": new_state,
        "last_reset": row.get("last_reset"),
      })

  return changed, round(removed, 6), hours, first, last


def _as_datetime(timestamp):
  return utc_from_timestamp(timestamp) if timestamp is not None else None


async def async_repair_meter_statistics(hass: HomeAssistant, account_infos, serial_number: str,
                                        mpxn: str, first_day: date | None = None,
                                        last_day: date | None = None, confirm: bool = False) -> dict:
  """Report on, and with confirm remove, a meter's statistics outside the days it was fitted."""
  instance = get_instance(hass)
  metadata = await instance.async_add_executor_job(
    lambda: get_metadata(hass, statistic_source=STATISTICS_SOURCE)
  )

  is_electricity = None
  ids = []
  for candidate in (True, False):
    prefix = statistic_prefix(candidate, serial_number, mpxn)
    found = sorted(statistic_id for statistic_id in metadata if statistic_id.lower().startswith(prefix))
    if found:
      is_electricity, ids = candidate, found
      break

  if is_electricity is None:
    raise MeterWindowError(f"No statistics were found for meter {serial_number} on {mpxn}.")

  start, end, source = find_meter_window(account_infos, mpxn, serial_number, is_electricity,
                                         first_day, last_day)

  rows_by_id = await instance.async_add_executor_job(
    statistics_during_period,
    hass,
    _HISTORY_START,
    None,
    set(ids),
    "hour",
    None,
    {"sum", "state", "last_reset"},
  )

  report = []
  for statistic_id in ids:
    meta = metadata[statistic_id][1]
    rows = sorted(rows_by_id.get(statistic_id) or [], key=lambda row: row["start"])
    changed, removed, hours, first, last = remove_hours_outside(rows, start, end)

    report.append({
      "statistic_id": statistic_id,
      "unit": meta.get("unit_of_measurement"),
      "hours_removed": hours,
      "amount_removed": round(removed, 3),
      "first_hour_removed": _as_datetime(first).isoformat() if first is not None else None,
      "last_hour_removed": _as_datetime(last).isoformat() if last is not None else None,
      "hours_rewritten": len(changed),
    })

    if confirm and changed:
      async_add_external_statistics(
        hass,
        dict(meta),
        [StatisticData(
          start=_as_datetime(row["start"]),
          sum=row["sum"],
          state=row["state"],
          last_reset=_as_datetime(row["last_reset"]),
        ) for row in changed],
      )

  if confirm:
    _LOGGER.info(
      "Removed statistics outside %s to %s for meter %s/%s: %s",
      start, end, mpxn, serial_number,
      ", ".join(f"{r['statistic_id']} {r['amount_removed']} {r['unit']}" for r in report if r["hours_removed"]),
    )

  return {
    "serial_number": serial_number,
    "meter_point": mpxn,
    "fuel": "electricity" if is_electricity else "gas",
    "kept_from": as_local(start).date().isoformat() if start is not None else None,
    "kept_until": (as_local(end).date() - timedelta(days=1)).isoformat() if end is not None else None,
    "dates_from": source,
    "applied": confirm,
    "statistics": report,
  }
