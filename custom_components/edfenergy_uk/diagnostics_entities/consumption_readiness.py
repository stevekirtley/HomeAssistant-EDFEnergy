from datetime import datetime

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.dt import utcnow

from ..electricity.base import EDFEnergyElectricitySensor
from ..gas.base import EDFEnergyGasSensor
from ..utils.error import exception_to_string


STALE_AFTER_HOURS = 48


def get_consumption_readiness(latest_reading: datetime | None, now: datetime,
                              last_error: Exception | None = None) -> str:
  """Describe whether EDF has supplied usable meter history, independently of polling."""
  if last_error is not None:
    return "api_error"
  if latest_reading is None:
    return "waiting_for_data"
  if (now - latest_reading).total_seconds() >= STALE_AFTER_HOURS * 3600:
    return "stale"
  return "current"


class EDFEnergyConsumptionReadiness(CoordinatorEntity, SensorEntity):
  """Diagnostic readiness for a meter's half-hourly EDF readings."""

  _attr_entity_category = EntityCategory.DIAGNOSTIC
  _attr_icon = "mdi:meter-electric-outline"
  _unrecorded_attributes = frozenset({"last_checked", "last_error"})

  def __init__(self, hass, coordinator):
    CoordinatorEntity.__init__(self, coordinator)
    self._state = "waiting_for_data"
    self._attributes.update({"latest_reading": None, "reading_age_hours": None,
                             "last_checked": None, "last_error": None,
                             "stale_after_hours": STALE_AFTER_HOURS})

  @property
  def entity_registry_enabled_default(self) -> bool:
    return self._is_smart_meter

  @property
  def unique_id(self):
    identifier = self._mpan if self._fuel == "electricity" else self._mprn
    return f"edf_energy_{self._fuel}_{self._serial_number}_{identifier}{getattr(self, '_export_id_addition', '')}_consumption_readiness"

  @property
  def name(self):
    identifier = self._mpan if self._fuel == "electricity" else self._mprn
    return f"Consumption Readiness {getattr(self, '_export_name_addition', '')}{self._fuel.title()} ({self._serial_number}/{identifier})"

  @property
  def native_value(self):
    return self._state

  @property
  def extra_state_attributes(self):
    return self._attributes

  @callback
  def _handle_coordinator_update(self) -> None:
    result = self.coordinator.data if self.coordinator is not None else None
    if result is None:
      self._state = "waiting_for_data"
      self._attributes = {**self._attributes, "latest_reading": None, "reading_age_hours": None,
                          "last_checked": None, "last_error": None, "stale_after_hours": STALE_AFTER_HOURS}
    else:
      latest = result.latest_consumption_timestamp
      now = utcnow()
      self._state = get_consumption_readiness(latest, now, result.last_error)
      self._attributes = {
        **self._attributes,
        "latest_reading": latest,
        "reading_age_hours": round(max(0, (now - latest).total_seconds() / 3600), 2) if latest is not None else None,
        "last_checked": result.last_evaluated,
        "last_error": exception_to_string(result.last_error) if result.last_error is not None else None,
        "stale_after_hours": STALE_AFTER_HOURS,
      }
    super()._handle_coordinator_update()


class EDFEnergyElectricityConsumptionReadiness(EDFEnergyElectricitySensor, EDFEnergyConsumptionReadiness):
  _fuel = "electricity"
  _unrecorded_attributes = EDFEnergyElectricitySensor._unrecorded_attributes | EDFEnergyConsumptionReadiness._unrecorded_attributes

  def __init__(self, hass, coordinator, meter, point):
    EDFEnergyElectricitySensor.__init__(self, hass, meter, point)
    EDFEnergyConsumptionReadiness.__init__(self, hass, coordinator)


class EDFEnergyGasConsumptionReadiness(EDFEnergyGasSensor, EDFEnergyConsumptionReadiness):
  _fuel = "gas"
  _attr_icon = "mdi:fire"
  _unrecorded_attributes = EDFEnergyGasSensor._unrecorded_attributes | EDFEnergyConsumptionReadiness._unrecorded_attributes

  def __init__(self, hass, coordinator, meter, point):
    EDFEnergyGasSensor.__init__(self, hass, meter, point)
    EDFEnergyConsumptionReadiness.__init__(self, hass, coordinator)
