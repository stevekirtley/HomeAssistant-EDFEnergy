"""Estimated import unit price after free electricity credits."""
from datetime import datetime

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.dt import as_utc, utcnow

from .base import EDFEnergyElectricitySensor
from ..utils.conversions import pence_to_pounds_pence_accurate


def effective_rate_at(current: datetime, rates, events):
  """Return the price and the interval over which this estimate applies, in UTC."""
  slot = next((r for r in rates if as_utc(r["start"]) <= current < as_utc(r["end"])), None)
  if slot is None:
    return None, {}

  # The rates coordinator already accounts for caps and smart dispatches.
  price = pence_to_pounds_pence_accurate(slot["value_inc_vat"])
  start, end = as_utc(slot["start"]), as_utc(slot["end"])
  sources = set()
  for event in events:
    left, right = as_utc(event.start), as_utc(event.end)
    if left <= current < right:
      sources.add(event.source)
    # A promotion can start or finish partway through a tariff slot.
    for boundary in (left, right):
      if boundary <= current:
        start = max(start, boundary)
      else:
        end = min(end, boundary)

  return (0 if sources else price), {
    "current_rate": price,
    "start": start,
    "end": end,
    "is_intelligent_adjusted": slot.get("is_intelligent_adjusted", False),
    "free_session_sources": sorted(sources),
  }


class EDFEnergyElectricityEffectiveRate(CoordinatorEntity, EDFEnergyElectricitySensor, SensorEntity):
  """Estimate the current import rate without changing the billed tariff."""

  _attr_native_unit_of_measurement = "GBP/kWh"
  _attr_icon = "mdi:currency-gbp"

  def __init__(self, hass, coordinator, sessions, meter, point):
    CoordinatorEntity.__init__(self, coordinator)
    EDFEnergyElectricitySensor.__init__(self, hass, meter, point)
    self._sessions = sessions
    self._cancel_timer = None

  @property
  def unique_id(self):
    return f"edf_energy_electricity_{self._serial_number}_{self._mpan}_effective_rate"

  @property
  def name(self):
    return f"Effective Rate Electricity ({self._serial_number} {self._mpan})"

  async def async_added_to_hass(self):
    await super().async_added_to_hass()
    self.async_on_remove(self._sessions.async_add_listener(self._handle_coordinator_update))
    self.async_on_remove(self._clear_timer)
    self._handle_coordinator_update()

  @callback
  def _clear_timer(self):
    if self._cancel_timer is not None:
      self._cancel_timer()
      self._cancel_timer = None

  @callback
  def _handle_coordinator_update(self):
    self._clear_timer()
    rates = self.coordinator.data
    sessions = self._sessions.data
    value, attributes = None, {}
    if rates is not None and sessions is not None and self._sessions.last_update_success:
      value, attributes = effective_rate_at(utcnow(), rates.rates or [], sessions.events)
    self._attr_native_value = value
    self._attr_extra_state_attributes = {**self._attributes, **attributes}
    if attributes:
      self._cancel_timer = async_track_point_in_utc_time(self.hass, self._boundary, attributes["end"])
    super()._handle_coordinator_update()

  @callback
  def _boundary(self, _now):
    self._cancel_timer = None
    self._handle_coordinator_update()
