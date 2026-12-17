"""Effective prices use the live rates and the account's merged session feed."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.edfenergy_uk.api_client.free_electricity_sessions import FreeElectricitySession
from custom_components.edfenergy_uk.electricity import effective_rate as module
from custom_components.edfenergy_uk.electricity.effective_rate import effective_rate_at

START = datetime(2026, 12, 25, 8, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)
SLOT = {"start": START, "end": START + 30 * MINUTE, "value_inc_vat": 36.46}
EVENT = FreeElectricitySession("a", START + 5 * MINUTE, START + 20 * MINUTE, "free_energy_event")


@pytest.mark.parametrize("minute,price,left,right", [
  (0, 0.3646, 0, 5), (5, 0, 5, 20), (19, 0, 5, 20), (20, 0.3646, 20, 30),
])
def test_session_boundaries(minute, price, left, right):
  value, attrs = effective_rate_at(START + minute * MINUTE, [SLOT], [EVENT])
  assert value == price
  assert attrs["current_rate"] == 0.3646
  assert attrs["start"] == START + left * MINUTE
  assert attrs["end"] == START + right * MINUTE
  assert attrs["free_session_sources"] == (["free_energy_event"] if not price else [])


@pytest.mark.parametrize("price,adjusted", [(0, False), (6.66, False), (6.66, True), (-1, False)])
def test_tariff_and_dispatch_prices(price, adjusted):
  slot = dict(SLOT, value_inc_vat=price, is_intelligent_adjusted=adjusted)
  value, attrs = effective_rate_at(START, [slot], [])
  assert value == round(price / 100, 6)
  assert attrs["is_intelligent_adjusted"] == adjusted
  assert attrs["free_session_sources"] == []


def test_overlapping_sessions_do_not_double_credit_a_dispatch():
  slot = dict(SLOT, value_inc_vat=6.66, is_intelligent_adjusted=True)
  other = FreeElectricitySession("b", START, SLOT["end"], "power_perks")
  value, attrs = effective_rate_at(EVENT.start, [slot], [other, EVENT])
  assert value == 0
  assert attrs["free_session_sources"] == ["free_energy_event", "power_perks"]
  assert attrs["current_rate"] == 0.0666
  assert attrs["is_intelligent_adjusted"]
  assert slot["value_inc_vat"] == 6.66


def test_missing_or_expired_rate_is_unknown_even_during_a_promotion():
  assert effective_rate_at(EVENT.start, [], [EVENT]) == (None, {})
  assert effective_rate_at(SLOT["end"], [SLOT], []) == (None, {})


@pytest.mark.asyncio
async def test_session_changes_reschedule_and_cleanup(monkeypatch):
  monkeypatch.setattr(module, "utcnow", lambda: EVENT.start)
  timer = Mock()
  monkeypatch.setattr(module, "async_track_point_in_utc_time", timer)
  monkeypatch.setattr("custom_components.edfenergy_uk.electricity.base.generate_entity_id", Mock(return_value="sensor.test"))
  rates = Mock(data=SimpleNamespace(rates=[SLOT]), last_update_success=True)
  sessions = Mock(data=SimpleNamespace(events=[EVENT]), last_update_success=True)
  meter = dict(serial_number="test", is_export=False, is_smart_meter=True, manufacturer="", model="", firmware="")
  sensor = module.EDFEnergyElectricityEffectiveRate(Mock(), rates, sessions, meter, {"mpan": "123"})
  sensor.hass = Mock()
  monkeypatch.setattr(sensor, "async_write_ha_state", Mock())
  await sensor.async_added_to_hass()
  assert sensor.native_value == 0
  assert timer.call_args.args[-1] == EVENT.end
  sessions.data.events = []
  sessions.async_add_listener.call_args.args[0]()
  timer.return_value.assert_called_once()
  assert sensor.native_value == 0.3646
  assert timer.call_args.args[-1] == SLOT["end"]
  sessions.last_update_success = False
  sessions.async_add_listener.call_args.args[0]()
  assert sensor.native_value is None
  assert "end" not in sensor.extra_state_attributes
  sensor._call_on_remove_callbacks()
  sessions.async_add_listener.return_value.assert_called_once()
  rates.async_add_listener.return_value.assert_called_once()
