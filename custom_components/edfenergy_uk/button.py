import logging

from .flextras import async_remove_ineligible_entity
from .flextras.button import (
  EDFEnergyFlextrasRegisterPowerPerks,
  EDFEnergyFlextrasClaimBonusHours,
  EDFEnergyFlextrasJoin,
)

from homeassistant.helpers import entity_registry as er

from .intelligent import get_intelligent_features
from .intelligent.presets import is_preset_unique_id, parse_charge_target_presets, parse_ready_by_presets
from .intelligent.preset_buttons import EDFEnergyIntelligentChargeTargetPreset, EDFEnergyIntelligentReadyByPreset
from .const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  CONFIG_MAIN_CHARGE_TARGET_PRESETS,
  CONFIG_MAIN_READY_BY_PRESETS,
  DATA_CLIENT,
  DATA_FLEXTRAS_COORDINATOR,
  DATA_INTELLIGENT_DEVICES,
  DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, entry, async_add_entities):
  """Setup buttons based on our entry"""
  config = dict(entry.data)

  if CONFIG_KIND in config and config[CONFIG_KIND] == CONFIG_KIND_ACCOUNT:
    account_id = config[CONFIG_ACCOUNT_ID]
    coordinator = hass.data[DOMAIN][account_id].get(DATA_FLEXTRAS_COORDINATOR.format(account_id))
    client = hass.data[DOMAIN][account_id].get(DATA_CLIENT)

    if coordinator is not None and client is not None:
      entities = [
        EDFEnergyFlextrasJoin(hass, coordinator, client, account_id),
        EDFEnergyFlextrasClaimBonusHours(hass, coordinator, client, account_id),
      ]

      # No Power Perks button for tariffs that cannot join (e.g. FreePhase, where
      # free electricity events are already part of the tariff).
      result = coordinator.data
      if result is None or not result.power_perks_excluded:
        entities.insert(0, EDFEnergyFlextrasRegisterPowerPerks(hass, coordinator, client, account_id))
      else:
        async_remove_ineligible_entity(
          hass, "button", f"edf_energy_{account_id}_flextras_register_power_perks"
        )

      async_add_entities(entities, True)

    async_add_entities(_preset_buttons(hass, entry, account_id))

  return True


def _parse_or_nothing(parse, text, what):
  """The options form checks these, so a bad value here means one set some other way."""
  try:
    return parse(text)
  except ValueError as err:
    _LOGGER.warning("Ignoring the %s presets: %s", what, err)
    return []


def _preset_buttons(hass, entry, account_id) -> list:
  """A button for each smart charging preset in the options, for CarPlay and Android Auto.

  Buttons for presets taken out of the options are removed from the entity registry as well,
  rather than left behind as unavailable entities.
  """
  targets = _parse_or_nothing(parse_charge_target_presets, entry.options.get(CONFIG_MAIN_CHARGE_TARGET_PRESETS), "charge target")
  times = _parse_or_nothing(parse_ready_by_presets, entry.options.get(CONFIG_MAIN_READY_BY_PRESETS), "ready-by")

  intelligent_result = hass.data[DOMAIN][account_id].get(DATA_INTELLIGENT_DEVICES)
  devices = (intelligent_result.devices or []) if intelligent_result is not None else []

  entities = []
  for device in devices:
    features = get_intelligent_features(device.provider)
    if features.charge_limit_supported:
      entities.extend(EDFEnergyIntelligentChargeTargetPreset(hass, device, value) for value in targets)
    if features.ready_time_supported:
      entities.extend(EDFEnergyIntelligentReadyByPreset(hass, device, value) for value in times)

  wanted = {entity.unique_id for entity in entities}
  registry = er.async_get(hass)
  for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
    if (registered.domain == "button" and is_preset_unique_id(registered.unique_id)
        and registered.unique_id not in wanted):
      registry.async_remove(registered.entity_id)

  return entities
