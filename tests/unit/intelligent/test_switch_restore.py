"""Smart charge and boost charge switches after a restart (issue #63).

The last state comes back as the string "on" or "off", and is_on handed that straight
to Home Assistant, so a switch that was off came back reporting on.
"""
import pytest

from homeassistant.core import State
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.edfenergy_uk.intelligent.bump_charge import EDFEnergyIntelligentBumpCharge
from custom_components.edfenergy_uk.intelligent.smart_charge import EDFEnergyIntelligentSmartCharge

SWITCHES = [
  (EDFEnergyIntelligentBumpCharge, "switch.edf_energy_test_intelligent_bump_charge"),
  (EDFEnergyIntelligentSmartCharge, "switch.edf_energy_test_intelligent_smart_charge"),
]

async def restore(monkeypatch, switch_class, entity_id, last_state):
  async def no_op(self):
    return None
  monkeypatch.setattr(CoordinatorEntity, "async_added_to_hass", no_op)

  switch = switch_class.__new__(switch_class)
  switch._state = False
  switch._attributes = {}

  async def get_last_state():
    return State(entity_id, last_state) if last_state is not None else None
  switch.async_get_last_state = get_last_state

  await switch.async_added_to_hass()
  return switch

@pytest.mark.asyncio
@pytest.mark.parametrize("switch_class,entity_id", SWITCHES)
@pytest.mark.parametrize("last_state,expected", [
  ("off", False),
  ("on", True),
  ("unavailable", False),
  ("unknown", False),
  (None, False),
])
async def test_restored_state_is_a_boolean_matching_the_last_state(monkeypatch, switch_class, entity_id, last_state, expected):
  switch = await restore(monkeypatch, switch_class, entity_id, last_state)

  assert switch.is_on is expected
