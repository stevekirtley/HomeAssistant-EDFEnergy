
import logging
import re
from datetime import datetime, timedelta

from homeassistant.util.dt import (as_local, as_utc, parse_datetime, start_of_local_day)

from ..const import (
  KNOWN_OFF_PEAK_WINDOWS,
  REGEX_TARIFF_PARTS,
)
from ..utils.conversions import pence_to_pounds_pence_accurate
from .rate_information import get_current_rate_information

_LOGGER = logging.getLogger(__name__)

class TariffParts:
  energy: str
  rate: str
  product_code: str
  region: str

  def __init__(self, energy: str, rate: str, product_code: str, region: str):
    self.energy = energy
    self.rate = rate
    self.product_code = product_code
    self.region = region

def get_tariff_parts(tariff_code: str) -> TariffParts:
  matches = re.search(REGEX_TARIFF_PARTS, tariff_code)
  if matches is None:
    return None
  
  # If our energy or rate isn't extracted, then assume is electricity and "single" rate as that's 
  # where our experimental tariffs are
  energy = matches.groupdict()["energy"] or "E"
  rate = matches.groupdict()["rate"] or "1R"
  product_code =matches.groupdict()["product_code"]
  region = matches.groupdict()["region"]

  return TariffParts(energy, rate, product_code, region)

class Tariff:
  product: str
  code: str

  def __init__(self, product: str, code: str):
    self.product = product
    self.code = code

def is_day_night_tariff(tariff_code: str) -> bool:
  tariff_parts = get_tariff_parts(tariff_code)
  return tariff_parts is not None and "2" in tariff_parts.rate

def get_active_tariff(utcnow: datetime, agreements):
  latest_agreement = None
  latest_valid_from = None

  # Find our latest agreement
  for agreement in agreements:
    if agreement["tariff_code"] is None:
      continue

    valid_from = as_utc(parse_datetime(agreement["start"]))

    if utcnow >= valid_from and (latest_valid_from is None or valid_from > latest_valid_from):

      latest_valid_to = None
      if "end" in agreement and agreement["end"] is not None:
        latest_valid_to = as_utc(parse_datetime(agreement["end"]))

      if latest_valid_to is None or latest_valid_to >= utcnow:
        latest_agreement = agreement
        latest_valid_from = valid_from

  if latest_agreement is not None:
    return Tariff(latest_agreement["product_code"], latest_agreement["tariff_code"])
  
  return None

def get_off_peak_cost(current: datetime, rates: list):
  # Need to use as local to ensure we get the correct from/to periods relative to our local time
  today_start = as_utc(as_local(current).replace(hour=0, minute=0, second=0, microsecond=0))
  today_end = today_start + timedelta(days=1)
  off_peak_cost = None

  rate_charges = {}
  if rates is not None:
    for rate in rates:
      if rate["start"] >= today_start and rate["end"] <= today_end:
        value = rate["value_inc_vat"]
        rate_charges[value] = (rate_charges[value] if value in rate_charges else value)
        if off_peak_cost is None or off_peak_cost > rate["value_inc_vat"]:
          off_peak_cost = rate["value_inc_vat"]

  return off_peak_cost if len(rate_charges) == 2 or len(rate_charges) == 3 else None

def get_expected_slots_in_day(local_start: datetime) -> int:
  """How many half hours the local day holding `local_start` is made of.

  Forty eight on almost every day, but forty six and fifty on the two days a year the clocks
  change. A day that is not the length we assume gets discarded and never asked for again, so
  assuming forty eight left a permanent hole in the statistics every October and March.
  """
  day = local_start.date() if isinstance(local_start, datetime) else local_start
  # Both ends have to be taken to UTC before they are subtracted. Two datetimes sharing a
  # time zone are subtracted on the wall clock, so the day the clocks change comes back as
  # twenty four hours and the whole point of this is lost.
  day_start = as_utc(start_of_local_day(day))
  next_day_start = as_utc(start_of_local_day(day + timedelta(days=1)))
  return int((next_day_start - day_start).total_seconds() // 1800)

def get_local_day_start(day) -> datetime:
  """Midnight local time for `day`, as UTC.

  A day of consumption is a local day, not a twenty four hour block starting at midnight UTC.
  Through British Summer Time the two are an hour apart, and on the day the clocks go back the
  local day is twenty five hours long - so stepping in days from midnight UTC asks EDF for an
  hour less than the day holds, and the first hour of it is never imported.
  """
  date = day.date() if isinstance(day, datetime) else day
  return as_utc(start_of_local_day(date))

def get_expected_hours_in_day(local_start: datetime) -> int:
  """The same thing for hourly statistics, which is how consumption is recorded."""
  return get_expected_slots_in_day(local_start) // 2

def is_off_peak(current: datetime, rates):
  off_peak_value = get_off_peak_cost(current, rates)

  rate_information = get_current_rate_information(rates, current)

  return (off_peak_value is not None and 
          rate_information is not None and 
          rate_information["current_rate"]["is_intelligent_adjusted"] == False and 
          pence_to_pounds_pence_accurate(off_peak_value) == rate_information["current_rate"]["value_inc_vat"])

def get_known_off_peak_end(tariff_code: str, start: datetime):
  """For tariffs with a fixed off-peak window (see KNOWN_OFF_PEAK_WINDOWS), return the
  datetime the window finishes for a window beginning at `start`. This is used as a fallback
  end time when the API data has been truncated before the following day's off-peak rates
  have been published, which would otherwise leave the window showing a too-early end time
  until the next day's rates arrive."""
  if tariff_code is None:
    return None

  for key, window in KNOWN_OFF_PEAK_WINDOWS.items():
    if key in tariff_code:
      (end_hour, end_minute) = window["end"]
      local_start = as_local(start)
      candidate = local_start.replace(hour=end_hour, minute=end_minute, second=0, microsecond=0)
      # The window can span midnight, so the end may fall on the following day
      if candidate <= local_start:
        candidate = candidate + timedelta(days=1)
      return as_utc(candidate)

  return None

class OffPeakTime:
  start: datetime
  end: datetime

  def __init__(self, start, end):
    self.start = start
    self.end = end

  def to_dict(self):
    return {
      "start": self.start,
      "end": self.end
    }

def get_off_peak_times(current: datetime, rates: list, include_intelligent_adjusted = False):
  off_peak_value = get_off_peak_cost(current, rates)
  times: list[OffPeakTime] = []

  if rates is not None:
    start = None
    rates_length = len(rates)
    for rate_index in range(rates_length):
      rate = rates[rate_index]
      # A dispatch can be cheaper than peak without being the day's lowest price.
      # Its explicit adjustment also survives a partial day with only one price.
      if rate.get("is_intelligent_adjusted", False):
        is_off = include_intelligent_adjusted
      else:
        is_off = off_peak_value is not None and rate["value_inc_vat"] == off_peak_value
      if is_off:
        if start is None:
          start = rate["start"]
      elif start is not None:
        end = rates[rate_index - 1]["end"]
        if end > current:
          times.append(OffPeakTime(start, end))
        start = None
    
    if start is not None:
      # The off-peak run reaches the end of the available data, so the window may be truncated
      # because the next day's rates haven't been published yet. Fall back to the known window
      # end for tariffs where it's fixed, but never bring the end earlier than the data shows.
      end = rates[-1]["end"]
      known_end = get_known_off_peak_end(rates[-1].get("tariff_code"), start)
      # A dispatch ending at the data boundary must not inherit the overnight end.
      if not rates[-1].get("is_intelligent_adjusted", False) and known_end is not None and known_end > end:
        end = known_end
      if end > current:
        times.append(OffPeakTime(start, end))
  else:
    _LOGGER.debug(f"Unable to determine off-peak times for current time '{current}' as rates were null")

  return times

def get_off_peak_windows_from_rates(rates: list) -> list:
  """Extract all off-peak windows from rates across every day present in the data.

  Unlike get_off_peak_times(), this includes windows that have already ended and
  splits contiguous off-peak runs at standard/intelligent-adjusted boundaries so
  each window can be labelled independently.

  Returns a list of dicts with keys: start, end, is_intelligent_adjusted.
  """
  if not rates:
    return []

  # Group rate slots by local date so we can determine the off-peak value per day
  daily_rates: dict = {}
  for rate in rates:
    date_key = as_local(rate["start"]).date()
    daily_rates.setdefault(date_key, []).append(rate)

  windows = []
  for date_key in sorted(daily_rates.keys()):
    day_rates = sorted(daily_rates[date_key], key=lambda r: r["start"])
    unique_values = {r["value_inc_vat"] for r in day_rates}
    off_peak_value = min(unique_values) if len(unique_values) >= 2 else None

    w_start = None
    w_intelligent = False

    for i, rate in enumerate(day_rates):
      is_int = rate.get("is_intelligent_adjusted", False)
      is_off = is_int or (off_peak_value is not None and rate["value_inc_vat"] == off_peak_value)

      if is_off:
        if w_start is None:
          w_start = rate["start"]
          w_intelligent = is_int
        elif is_int != w_intelligent:
          # Transition between standard and intelligent-adjusted within off-peak — split here
          windows.append({"start": w_start, "end": rate["start"], "is_intelligent_adjusted": w_intelligent})
          w_start = rate["start"]
          w_intelligent = is_int
      else:
        if w_start is not None:
          windows.append({"start": w_start, "end": rate["start"], "is_intelligent_adjusted": w_intelligent})
          w_start = None

    if w_start is not None:
      windows.append({"start": w_start, "end": day_rates[-1]["end"], "is_intelligent_adjusted": w_intelligent})

  return windows

def private_rates_to_public_rates(rates: list):
  if rates is None:
    return None

  new_rates = []

  for rate in rates:
    new_rate = {
      "start": as_local(rate["start"]),
      "end": as_local(rate["end"]),
      "value_inc_vat": pence_to_pounds_pence_accurate(rate["value_inc_vat"])
    }

    if "is_capped" in rate:
      new_rate["is_capped"] = rate["is_capped"]
      
    if "is_intelligent_adjusted" in rate:
      new_rate["is_intelligent_adjusted"] = rate["is_intelligent_adjusted"]

    new_rates.append(new_rate)

  return new_rates

def private_rates_to_target_timeframe_data(rates: list):
  new_rates = []

  for rate in rates:
    metadata = {}
    if "is_capped" in rate:
      metadata["is_capped"] = rate["is_capped"]
      
    if "is_intelligent_adjusted" in rate:
      metadata["is_intelligent_adjusted"] = rate["is_intelligent_adjusted"]

    new_rate = {
      "start": as_local(rate["start"]),
      "end": as_local(rate["end"]),
      "value": rate["value_inc_vat"],
      "metadata": metadata
    }

    new_rates.append(new_rate)

  return new_rates

def clamp_to_meter_window(items, meter_active_from: datetime | None, meter_active_to: datetime | None):
  """Drop the readings that fall outside the time the meter was fitted."""
  if items is None or (meter_active_from is None and meter_active_to is None):
    return items
  return [item for item in items
          if (meter_active_from is None or as_utc(item["start"]) >= meter_active_from)
          and (meter_active_to is None or as_utc(item["end"]) <= meter_active_to)]
