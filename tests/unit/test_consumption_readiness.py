from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.edfenergy_uk.diagnostics_entities import consumption_readiness
from custom_components.edfenergy_uk.diagnostics_entities.consumption_readiness import (
  EDFEnergyElectricityConsumptionReadiness,
  EDFEnergyGasConsumptionReadiness,
  get_consumption_readiness,
)


NOW = datetime(2027, 1, 3, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize(("latest", "error", "expected"), [
  (None, None, "waiting_for_data"),
  (NOW - timedelta(hours=47, minutes=59), None, "current"),
  (NOW - timedelta(hours=48), None, "stale"),
  (NOW - timedelta(days=3), None, "stale"),
  (NOW + timedelta(hours=1), None, "current"),
  (NOW - timedelta(hours=1), RuntimeError("offline"), "api_error"),
  (None, RuntimeError("offline"), "api_error"),
])
def test_readiness_distinguishes_no_readings_stale_and_errors(latest, error, expected):
  assert get_consumption_readiness(latest, NOW, error) == expected


def sensor(kind):
  cls = EDFEnergyElectricityConsumptionReadiness if kind == "electricity" else EDFEnergyGasConsumptionReadiness
  entity = cls.__new__(cls)
  entity._attributes = {}
  entity._serial_number = "SERIAL"
  entity._mpan = "MPAN"
  entity._mprn = "MPRN"
  entity._export_id_addition = "_export" if kind == "electricity" else ""
  entity._export_name_addition = "Export " if kind == "electricity" else ""
  entity.coordinator = SimpleNamespace(data=None)
  entity.async_write_ha_state = lambda: None
  return entity


@pytest.mark.parametrize(("kind", "unique"), [
  ("electricity", "edf_energy_electricity_SERIAL_MPAN_export_consumption_readiness"),
  ("gas", "edf_energy_gas_SERIAL_MPRN_consumption_readiness"),
])
def test_sensors_have_distinct_ids_and_initial_waiting_state(kind, unique):
  entity = sensor(kind)
  entity._handle_coordinator_update()
  assert entity.unique_id == unique
  assert entity.native_value == "waiting_for_data"
  assert entity.extra_state_attributes["latest_reading"] is None
  assert entity.extra_state_attributes["stale_after_hours"] == 48


@pytest.mark.parametrize(("kind", "expected"), [
  ("electricity", "sensor.edf_energy_electricity_serial_mpan_consumption_readiness"),
  ("gas", "sensor.edf_energy_gas_serial_mprn_consumption_readiness"),
])
def test_constructors_generate_ids_from_meter_fields(kind, expected):
  hass = SimpleNamespace(states=SimpleNamespace(async_available=lambda entity_id: True))
  meter = {"serial_number": "SERIAL", "is_smart_meter": True, "is_export": False,
           "manufacturer": "Test", "model": "Meter", "firmware": None}
  coordinator = SimpleNamespace(data=None)
  if kind == "electricity":
    entity = EDFEnergyElectricityConsumptionReadiness(hass, coordinator, meter, {"mpan": "MPAN"})
  else:
    entity = EDFEnergyGasConsumptionReadiness(hass, coordinator, meter, {"mprn": "MPRN"})
  assert entity.entity_id == expected
  assert entity.native_value == "waiting_for_data"
  assert entity.entity_registry_enabled_default is True


def test_sensor_exposes_partial_day_reading_and_keeps_poll_time_separate(monkeypatch):
  monkeypatch.setattr(consumption_readiness, "utcnow", lambda: NOW)
  entity = sensor("electricity")
  latest = NOW - timedelta(hours=25, minutes=30)
  checked = NOW - timedelta(minutes=2)
  entity.coordinator.data = SimpleNamespace(latest_consumption_timestamp=latest,
                                            last_evaluated=checked, last_error=None)
  entity._handle_coordinator_update()
  assert entity.native_value == "current"
  assert entity.extra_state_attributes["latest_reading"] == latest
  assert entity.extra_state_attributes["last_checked"] == checked
  assert entity.extra_state_attributes["reading_age_hours"] == 25.5


def test_sensor_keeps_cached_timestamp_but_reports_api_error(monkeypatch):
  monkeypatch.setattr(consumption_readiness, "utcnow", lambda: NOW)
  entity = sensor("gas")
  latest = NOW - timedelta(days=3)
  entity.coordinator.data = SimpleNamespace(latest_consumption_timestamp=latest,
                                            last_evaluated=NOW, last_error=RuntimeError("offline"))
  entity._handle_coordinator_update()
  assert entity.native_value == "api_error"
  assert entity.extra_state_attributes["latest_reading"] == latest
  assert entity.extra_state_attributes["last_error"] is not None
