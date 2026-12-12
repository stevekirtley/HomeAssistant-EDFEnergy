from datetime import datetime, timedelta
import logging
from typing import Callable, Any

from homeassistant.helpers.update_coordinator import (
  CoordinatorEntity,
)
from homeassistant.util.dt import (as_utc)
from homeassistant.helpers import issue_registry as ir


from ..utils import (
  Tariff,
  get_active_tariff,
  get_local_day_start,
  private_rates_to_target_timeframe_data
)
from ..utils.rate_information import get_min_max_average_rates
from ..utils.requests import calculate_next_refresh
from ..const import DOMAIN, EVENT_TARGET_TIMEFRAME_UPDATE_DATA_SOURCE, EVENT_TARGET_TIMEFRAME_UPDATE_DATA_SOURCE_ID, REPAIR_TARIFF_RATES_EMPTY
from ..utils.repairs import safe_repair_key

_LOGGER = logging.getLogger(__name__)

class MultiCoordinatorEntity(CoordinatorEntity):
  def __init__(self, primary_coordinator, secondary_coordinators):
    CoordinatorEntity.__init__(self, primary_coordinator)
    self._secondary_coordinators = secondary_coordinators

  async def async_added_to_hass(self) -> None:
    """When entity is added to hass."""
    await super().async_added_to_hass()
    for secondary_coordinator in self._secondary_coordinators:
      self.async_on_remove(
          secondary_coordinator.async_add_listener(
            self._handle_coordinator_update, self.coordinator_context
          )
      )

class BaseCoordinatorResult:
  last_evaluated: datetime
  last_retrieved: datetime
  next_refresh: datetime
  request_attempts: int
  refresh_rate_in_minutes: float
  last_error: Exception | None

  def __init__(self, last_evaluated: datetime, request_attempts: int, refresh_rate_in_minutes: float, last_retrieved: datetime | None = None, last_error: Exception | None = None):
    self.last_evaluated = last_evaluated
    self.last_retrieved = last_retrieved if last_retrieved is not None else last_evaluated
    self.request_attempts = request_attempts
    self.next_refresh = calculate_next_refresh(last_evaluated, request_attempts, refresh_rate_in_minutes)
    self.last_error = last_error
    _LOGGER.debug(f'last_evaluated: {last_evaluated}; last_retrieved: {last_retrieved}; request_attempts: {request_attempts}; refresh_rate_in_minutes: {refresh_rate_in_minutes}; next_refresh: {self.next_refresh}; last_error: {self.last_error}')

def has_rates_changed(old_rates: list, new_rates: list):
  if len(old_rates) != len(new_rates):
    return True
  else:
    for i in range(len(old_rates)):
      if old_rates[i] != new_rates[i]:
        return True

  return False

def __raise_rate_event(event_key: str,
                       new_rates: list,
                       old_rates: list,
                       additional_attributes: "dict[str, Any]",
                       fire_event: Callable[[str, "dict[str, Any]"], None]):
  
  if has_rates_changed(old_rates, new_rates) == False:
    _LOGGER.debug(f'Not firing event {event_key} as rates have not changed')
    return False

  min_max_average_rates = get_min_max_average_rates(new_rates)

  event_data = { "rates": new_rates, "min_rate": min_max_average_rates["min"], "max_rate": min_max_average_rates["max"], "average_rate": min_max_average_rates["average"] }
  event_data.update(additional_attributes)
  fire_event(event_key, event_data)

  return True

def __rates_to_current_previous_next_rates(now: datetime, rates: list):
  today_start = as_utc(now.replace(hour=0, minute=0, second=0, microsecond=0))
  today_end = as_utc((now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0))

  previous_rates = []
  current_rates = []
  next_rates = []

  for rate in rates:
    if (rate["start"] < today_start):
      previous_rates.append(rate)
    elif (rate["start"] >= today_end):
      next_rates.append(rate)
    else:
      current_rates.append(rate)

  return (previous_rates, current_rates, next_rates)

def raise_rate_events(current_datetime: datetime,
                      new_rates: list,
                      previous_datetime: datetime,
                      previous_rates: list,
                      additional_attributes: "dict[str, Any]",
                      fire_event: Callable[[str, "dict[str, Any]"], None],
                      previous_event_key: str,
                      current_event_key: str,
                      next_event_key: str):
  
  (old_previous_rates, old_current_rates, old_next_rates) = __rates_to_current_previous_next_rates(previous_datetime, previous_rates)
  (new_previous_rates, new_current_rates, new_next_rates) = __rates_to_current_previous_next_rates(current_datetime, new_rates)

  previous_event_raised = __raise_rate_event(previous_event_key, new_previous_rates, old_previous_rates, additional_attributes, fire_event)
  current_event_raised = __raise_rate_event(current_event_key, new_current_rates, old_current_rates, additional_attributes, fire_event)
  next_event_raised = __raise_rate_event(next_event_key, new_next_rates, old_next_rates, additional_attributes, fire_event)

  if (previous_event_raised or current_event_raised or next_event_raised):
    fire_event(EVENT_TARGET_TIMEFRAME_UPDATE_DATA_SOURCE, { 
      "data_source_id": EVENT_TARGET_TIMEFRAME_UPDATE_DATA_SOURCE_ID.format(additional_attributes["mpan"] if "mpan" in additional_attributes else additional_attributes["mprn"], additional_attributes["serial_number"]),
      "data": private_rates_to_target_timeframe_data(new_rates) 
    })

def get_electricity_meter_tariff(current: datetime, account_info, target_mpan: str, target_serial_number: str):
  if len(account_info["electricity_meter_points"]) > 0:
    for point in account_info["electricity_meter_points"]:
      active_tariff = get_active_tariff(current, point["agreements"])
      # The type of meter (ie smart vs dumb) can change the tariff behaviour, so we
      # have to enumerate the different meters being used for each tariff as well.
      for meter in point["meters"]:
        if active_tariff is not None and point["mpan"] == target_mpan and meter["serial_number"] == target_serial_number:
          return active_tariff
           
  return None

def is_meter_in_account(account_info, target_mpxn: str, target_serial_number: str, is_electricity: bool) -> bool:
  """Whether EDF still list this meter against the account.

  EDF drop a meter from the account once it has been taken out, but the coordinators set up
  for it keep running until the integration is reloaded (issue #62).
  """
  if account_info is None:
    return False

  points_key = "electricity_meter_points" if is_electricity else "gas_meter_points"
  identifier_key = "mpan" if is_electricity else "mprn"
  for point in account_info.get(points_key) or []:
    if point.get(identifier_key) != target_mpxn:
      continue
    for meter in point.get("meters") or []:
      if meter.get("serial_number") == target_serial_number:
        return True

  return False

def get_meter_active_window(account_info, target_mpxn: str, target_serial_number: str, is_electricity: bool) -> tuple[datetime | None, datetime | None]:
  """When this meter was the one on its meter point, as UTC datetimes, either end None if open.

  The start is local midnight on the day it was fitted and the end, which is exclusive, is
  local midnight on the day the next meter on the point was fitted, or the day after its
  activeTo if EDF give one and no successor is listed.

  Readings taken by meter point rather than by meter carry no serial number, so after a meter
  exchange both the old and the new meter would be handed the same readings (issue #62). EDF
  also answer a meter's own consumption endpoint with zero readings for days before it was
  fitted, which left a standing charge on every one of those days.
  """
  if account_info is None:
    return (None, None)

  points_key = "electricity_meter_points" if is_electricity else "gas_meter_points"
  identifier_key = "mpan" if is_electricity else "mprn"
  for point in account_info.get(points_key) or []:
    if point.get(identifier_key) != target_mpxn:
      continue

    meters = point.get("meters") or []
    target = next((m for m in meters if m.get("serial_number") == target_serial_number), None)
    if target is None:
      continue

    active_from = target.get("active_from")
    start = get_local_day_start(active_from) if active_from is not None else None

    end = None
    if target.get("active_to") is not None:
      end = get_local_day_start(target["active_to"] + timedelta(days=1))

    if active_from is not None:
      for meter in meters:
        other_from = meter.get("active_from")
        if meter is target or other_from is None or other_from <= active_from:
          continue
        successor_start = get_local_day_start(other_from)
        if end is None or successor_start < end:
          end = successor_start

    return (start, end)

  return (None, None)

def get_electricity_meter_active_window(account_info, target_mpan: str, target_serial_number: str) -> tuple[datetime | None, datetime | None]:
  """get_meter_active_window for an electricity meter."""
  return get_meter_active_window(account_info, target_mpan, target_serial_number, True)

def get_gas_meter_active_window(account_info, target_mprn: str, target_serial_number: str) -> tuple[datetime | None, datetime | None]:
  """get_meter_active_window for a gas meter."""
  return get_meter_active_window(account_info, target_mprn, target_serial_number, False)

def get_gas_meter_tariff(current: datetime, account_info, target_mprn: str, target_serial_number: str):
  if len(account_info["gas_meter_points"]) > 0:
    for point in account_info["gas_meter_points"]:
      active_tariff = get_active_tariff(current, point["agreements"])
      for meter in point["meters"]:
        if active_tariff is not None and point["mprn"] == target_mprn and meter["serial_number"] == target_serial_number:
           return active_tariff
           
  return None

def combine_rates(old_rates: list | None, new_rates: list | None, period_from: datetime, period_to: datetime):
  if new_rates is None:
    return None
  
  combined_rates = []
  combined_rates.extend(new_rates)

  if old_rates is not None:
    for rate in old_rates:
      if rate["start"] >= period_from and rate["end"] <= period_to:
        is_present = False
        for existing_rate in combined_rates:
          if existing_rate["start"] == rate["start"]:
            is_present = True
            break

        if is_present == False:
          combined_rates.append(rate)

    combined_rates.sort(key=lambda x: x["start"])

  return combined_rates

def raise_rates_empty(hass, account_id: str, tariff: Tariff, mprn_mpan: str, serial_number: str, is_electricity: bool, is_export: bool = False):
  from ..intelligent import is_intelligent_product
  is_fixable = is_electricity and (is_intelligent_product(tariff.product) or is_export)
  if is_export:
    translation_key = "tariff_rates_empty_fixable_export"
  elif is_fixable:
    translation_key = "tariff_rates_empty_fixable"
  else:
    translation_key = "tariff_rates_empty"
  ir.async_create_issue(
    hass,
    DOMAIN,
    safe_repair_key(REPAIR_TARIFF_RATES_EMPTY, account_id, tariff.code),
    is_fixable=is_fixable,
    severity=ir.IssueSeverity.WARNING,
    learn_more_url="https://stevekirtley.github.io/HomeAssistant-EDFEnergy/repairs/tariff_rates_empty/",
    translation_key=translation_key,
    translation_placeholders={ "account_id": account_id, "product_code": tariff.product, "tariff_code": tariff.code, "mprn_mpan": mprn_mpan, "serial_number": serial_number, "meter_type": "electricity" if is_electricity else "gas", "is_export": str(is_export) },
    data={ "account_id": account_id, "tariff_code": tariff.code, "is_export": str(is_export) },
  )

def clear_rates_empty(hass, account_id: str, tariff: Tariff):
  ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_TARIFF_RATES_EMPTY, account_id, tariff.code))