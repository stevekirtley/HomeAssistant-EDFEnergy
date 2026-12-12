"""The preset buttons themselves. See intelligent/presets.py for why they exist.

Named to be found in the Home Assistant app's entity picker, where they sit among every
entity in the house: each starts with EDF and says which setting it changes, and is still
short enough for a car screen tile.
"""
import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import generate_entity_id

from .base import EDFEnergyIntelligentSensor
from .presets import charge_target_preset_unique_id, ready_by_preset_unique_id
from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class _PresetButton(ButtonEntity, EDFEnergyIntelligentSensor):
  """Sets another of the device's entities, by way of that entity's own action.

  Going through the entity rather than the API keeps one path for every change: the same
  checks, the same mocking, and the entity's state moves straight away.
  """

  _target_domain: str
  _target_suffix: str
  _service: str

  def __init__(self, hass: HomeAssistant, device, unique_id: str, name: str, icon: str):
    EDFEnergyIntelligentSensor.__init__(self, device)
    self._attr_unique_id = unique_id
    self._attr_name = name
    self._attr_icon = icon
    self.entity_id = generate_entity_id("button.{}", unique_id, hass=hass)

  def _target_entity_id(self) -> str:
    target = er.async_get(self.hass).async_get_entity_id(
      self._target_domain, DOMAIN, f"edf_energy_{self._device.id}_{self._target_suffix}"
    )
    if target is None:
      raise HomeAssistantError(f"The {self._target_domain} this preset sets isn't available")
    return target

  def _service_data(self) -> dict:
    raise NotImplementedError

  async def async_press(self) -> None:
    await self.hass.services.async_call(
      self._target_domain, self._service,
      {"entity_id": self._target_entity_id(), **self._service_data()},
      blocking=True,
    )


class EDFEnergyIntelligentChargeTargetPreset(_PresetButton):
  _target_domain = "number"
  _target_suffix = "intelligent_charge_target"
  _service = "set_value"

  def __init__(self, hass: HomeAssistant, device, value: int):
    self._value = value
    super().__init__(hass, device, charge_target_preset_unique_id(device.id, value),
                     f"EDF Charge Target {value}%", "mdi:battery-charging")

  def _service_data(self) -> dict:
    return {"value": self._value}


class EDFEnergyIntelligentReadyByPreset(_PresetButton):
  _target_domain = "select"
  _target_suffix = "intelligent_target_time"
  _service = "select_option"

  def __init__(self, hass: HomeAssistant, device, value: str):
    self._value = value
    super().__init__(hass, device, ready_by_preset_unique_id(device.id, value),
                     f"EDF Ready By {value}", "mdi:clock-check-outline")

  def _service_data(self) -> dict:
    return {"option": self._value}
