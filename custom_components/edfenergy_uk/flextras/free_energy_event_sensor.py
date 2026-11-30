"""The slot booked for a free energy event, and the slots on offer.

The sessions feed already says when the free electricity is coming. This says what EDF
hold for the event itself - which slot is booked, what else was on offer, and the change
deadline - so a dashboard can show the booking and an automation can move it with the
book_free_energy_event action.
"""
import logging

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ..coordinators.free_energy_events import FreeEnergyEventsCoordinatorResult
from ..utils.attributes import dict_to_typed_dict

_LOGGER = logging.getLogger(__name__)


def _compact_slot(slot: dict) -> dict:
  return {
    "slot_id": slot.get("slot_id"),
    "day_label": slot.get("day_label"),
    "date": slot.get("date"),
    "start_time": slot.get("start_time"),
    "end_time": slot.get("end_time"),
    "status": slot.get("status"),
  }


class EDFEnergyFreeEnergyEvent(CoordinatorEntity, SensorEntity):
  """When the booked free energy event slot starts, with the event's detail as attributes."""

  def __init__(self, hass: HomeAssistant, coordinator, account_id: str):
    CoordinatorEntity.__init__(self, coordinator)
    self._account_id = account_id
    self._state = None
    self._attributes = {"account_id": account_id}
    self.entity_id = generate_entity_id("sensor.{}", self.unique_id, hass=hass)

  @property
  def unique_id(self):
    return f"edf_energy_{self._account_id}_free_energy_event"

  @property
  def name(self):
    return f"Free Energy Event ({self._account_id})"

  @property
  def icon(self):
    return "mdi:gift-outline"

  @property
  def device_class(self):
    return SensorDeviceClass.TIMESTAMP

  @property
  def native_value(self):
    return self._state

  @property
  def extra_state_attributes(self):
    return self._attributes

  async def async_added_to_hass(self) -> None:
    await super().async_added_to_hass()
    self._handle_coordinator_update()

  @callback
  def _handle_coordinator_update(self) -> None:
    result: FreeEnergyEventsCoordinatorResult = self.coordinator.data if self.coordinator is not None else None
    if result is not None:
      # One event at a time is all EDF have run so far. The first with a booking leads;
      # every event is still listed in the attributes.
      booked = result.sessions[0] if result.sessions else None
      self._state = booked.start if booked is not None else None
      event = next((e for e in result.events if e.get("selected_slot_id")), None) \
        or (result.events[0] if result.events else None)
      self._attributes = dict_to_typed_dict({
        "account_id": self._account_id,
        "active": result.active,
        "event_id": event.get("id") if event else None,
        "title": event.get("title") if event else None,
        "booking_status": event.get("booking_status") if event else None,
        "selected_slot_id": event.get("selected_slot_id") if event else None,
        "start": booked.start if booked is not None else None,
        "end": booked.end if booked is not None else None,
        "change_deadline": event.get("change_deadline") if event else None,
        "terms_url": event.get("terms_url") if event else None,
        "slots": [_compact_slot(s) for s in (event.get("slots") if event else []) or []],
        "events": [e.get("id") for e in result.events],
      })
      # No "last retrieved" here, for the same reason as the Flextras hours sensor: a
      # value that moves every refresh writes a recorder row whether anything changed or not.

    super()._handle_coordinator_update()
