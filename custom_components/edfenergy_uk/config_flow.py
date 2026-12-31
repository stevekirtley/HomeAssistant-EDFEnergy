import voluptuous as vol
import logging

from homeassistant.util.dt import (utcnow)
from homeassistant.config_entries import ConfigFlow, OptionsFlow
import homeassistant.helpers.config_validation as cv
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector
from homeassistant.components.sensor import (
  SensorDeviceClass,
)
from homeassistant.helpers.typing import DiscoveryInfoType

from .coordinators.account import AccountCoordinatorResult
from .config.cost_tracker import validate_cost_tracker_config
from .config.main import async_validate_main_config
from .config.kind import get_config_kind
from .migration import async_take_over_old_entries
from .predecessor import our_old_entries, read_predecessor_folder
from .const import (
  PREDECESSOR_DOMAIN,
  CONFIG_COST_TRACKER_DISCOVERY_ACCOUNT_ID,
  CONFIG_COST_TRACKER_DISCOVERY_NAME,
  CONFIG_COST_TRACKER_MANUAL_RESET,
  CONFIG_DEFAULT_MINIMUM_DISPATCH_DURATION_IN_MINUTES,
  CONFIG_KIND_ROLLING_TARGET_RATE,
  CONFIG_MAIN_AUTO_DISCOVER_COST_TRACKERS,
  CONFIG_MAIN_CALORIFIC_VALUE,
  CONFIG_MAIN_ELECTRICITY_PRICE_CAP,
  CONFIG_MAIN_FAVOUR_DIRECT_DEBIT_RATES,
  CONFIG_MAIN_GAS_PRICE_CAP,
  CONFIG_DEFAULT_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS,
  CONFIG_MAX_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS,
  CONFIG_MIN_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS,
  CONFIG_MAIN_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS,
  CONFIG_MAIN_INTELLIGENT_MANUAL_DISPATCHES,
  CONFIG_MAIN_INTELLIGENT_MINIMUM_DISPATCH_DURATION_IN_MINUTES,
  CONFIG_MAIN_INTELLIGENT_RATE_MODE,
  CONFIG_MAIN_INTELLIGENT_RATE_MODE_PLANNED_AND_STARTED_DISPATCHES,
  CONFIG_MAIN_INTELLIGENT_RATE_MODE_STARTED_DISPATCHES_ONLY,
  CONFIG_MAIN_INTELLIGENT_SETTINGS,
  CONFIG_MAIN_PRICE_CAP_SETTINGS,
  CONFIG_TARIFF_COMPARISON_MPAN_MPRN,
  CONFIG_TARIFF_COMPARISON_NAME,
  CONFIG_TARIFF_COMPARISON_PRODUCT_CODE,
  CONFIG_TARIFF_COMPARISON_TARIFF_CODE,
  CONFIG_COST_TRACKER_ENTITY_ACCUMULATIVE_VALUE,
  CONFIG_COST_TRACKER_MONTH_DAY_RESET,
  CONFIG_COST_TRACKER_TARGET_ENTITY_ID,
  CONFIG_COST_TRACKER_MPAN,
  CONFIG_COST_TRACKER_NAME,
  CONFIG_COST_TRACKER_WEEKDAY_RESET,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  CONFIG_KIND_TARIFF_COMPARISON,
  CONFIG_KIND_COST_TRACKER,
  CONFIG_KIND_TARGET_RATE,
  CONFIG_ACCOUNT_ID,
  CONFIG_VERSION,
  DATA_ACCOUNT,
  DATA_CLIENT,
  DEFAULT_CALORIFIC_VALUE,
  DOMAIN,
  
  CONFIG_MAIN_API_KEY,
  CONFIG_MAIN_EMAIL,
  CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY,
  CONFIG_MAIN_POWER_PERKS_RELAY,
  CONFIG_MAIN_SHOW_ACCOUNT_TAB,
  CONFIG_MAIN_DEFAULT_TAB,
  PANEL_DEFAULT_TAB,
  PANEL_TABS,
  CONFIG_MAIN_CHARGE_TARGET_PRESETS,
  CONFIG_MAIN_READY_BY_PRESETS,
  CONFIG_MAIN_SUNDAY_SAVER_AUTO_ENROL,
  CONFIG_MAIN_REFRESH_TOKEN,
  CONFIG_KIND_ACCOUNT,
)
from .config.tariff_comparison import async_validate_tariff_comparison_config

from .utils import get_active_tariff
from .intelligent.presets import parse_charge_target_presets, parse_ready_by_presets

_LOGGER = logging.getLogger(__name__)

def get_electricity_meters(account_info, now):
  meters = []
  if account_info is not None and len(account_info["electricity_meter_points"]) > 0:
    for point in account_info["electricity_meter_points"]:
      active_tariff = get_active_tariff(now, point["agreements"])

      is_export = False
      for meter in point["meters"]:
        if meter["is_export"] == True:
          is_export = True
          break

      if active_tariff is not None:
        meters.append(selector.SelectOptionDict(value=point["mpan"], label= f'{point["mpan"]} ({"Export" if is_export == True else "Import"})'))

  return meters

def get_all_meters(account_info, now):
  meters = []
  if account_info is not None and len(account_info["electricity_meter_points"]) > 0:
    for point in account_info["electricity_meter_points"]:
      active_tariff = get_active_tariff(now, point["agreements"])

      is_export = False
      for meter in point["meters"]:
        if meter["is_export"] == True:
          is_export = True
          break

      if active_tariff is not None:
        meters.append(selector.SelectOptionDict(value=point["mpan"], label= f'{point["mpan"]} ({"Export" if is_export == True else "Import"} Electricity)'))

  if account_info is not None and len(account_info["gas_meter_points"]) > 0:
    for point in account_info["gas_meter_points"]:
      active_tariff = get_active_tariff(now, point["agreements"])

      if active_tariff is not None:
        meters.append(selector.SelectOptionDict(value=point["mprn"], label= f'{point["mprn"]} (Gas)'))

  return meters

def get_weekday_options():
  return [
    selector.SelectOptionDict(value="0", label="Monday"),
    selector.SelectOptionDict(value="1", label="Tuesday"),
    selector.SelectOptionDict(value="2", label="Wednesday"),
    selector.SelectOptionDict(value="3", label="Thursday"),
    selector.SelectOptionDict(value="4", label="Friday"),
    selector.SelectOptionDict(value="5", label="Saturday"),
    selector.SelectOptionDict(value="6", label="Sunday"),
  ]

def get_account_ids(hass):
    account_ids: list[str] = []
    for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False):
      # An entry that never had a kind recorded used to be skipped here, so the account it
      # holds was missing from the duplicate check and from the account pickers.
      if get_config_kind(dict(entry.data)) == CONFIG_KIND_ACCOUNT and CONFIG_ACCOUNT_ID in entry.data:
        account_ids.append(entry.data[CONFIG_ACCOUNT_ID])

    return account_ids

def get_account_info(hass, account_id):
  """The cached account information, or None when that account is not set up.

  A child entry can be added or reconfigured while its account entry is broken, disabled or
  still loading, and then there is nothing under hass.data to read. Reading it by key raised
  a KeyError and the flow died with "Unknown error occurred", which told the one person who
  most needed to know nothing at all. Every caller already handles None by aborting with
  account_not_found.
  """
  if account_id is None:
    return None

  return (hass.data.get(DOMAIN, {}).get(account_id) or {}).get(DATA_ACCOUNT)

description_placeholders = {
  "edf_energy_dashboard_url": "https://www.edfenergy.com/electric-cars/smart-ev-charger",
  "edf_energy_api_access_url": "https://api.edfgb-kraken.energy/v1/graphql/",
}

class EDFEnergyConfigFlow(ConfigFlow, domain=DOMAIN):
  """Config flow."""

  VERSION = CONFIG_VERSION

  _target_entity_id = None

  @staticmethod
  def async_get_options_flow(config_entry):
    # A kindless account entry got no options flow at all here, so it had no Configure
    # button to reach the panel and relay settings with.
    if get_config_kind(dict(config_entry.data)) == CONFIG_KIND_ACCOUNT:
      return EDFEnergyAccountOptionsFlow(config_entry)
    return None

  async def async_step_integration_discovery(
    self,
    discovery_info: DiscoveryInfoType,
  ):
    """Handle integration discovery."""
    _LOGGER.debug("Starting discovery flow: %s", discovery_info)

    if discovery_info[CONFIG_KIND] == CONFIG_KIND_COST_TRACKER:
      self._target_entity_id = discovery_info[CONFIG_COST_TRACKER_TARGET_ENTITY_ID]
      self._account_id = discovery_info[CONFIG_COST_TRACKER_DISCOVERY_ACCOUNT_ID]
      self.context["title_placeholders"] = {
        "name": discovery_info[CONFIG_COST_TRACKER_DISCOVERY_NAME],
      }

      unique_id = f"edf_energy_ct_{self._account_id}_{self._target_entity_id}"
      await self.async_set_unique_id(unique_id)
      self._abort_if_unique_id_configured()
      
      return await self.async_step_cost_tracker(None)
    
    return self.async_abort(reason="unexpected_discovery")
  
  async def async_step_import(self, import_data):
    """Recreate a config entry that belonged to the old domain.

    Only ever called by the hand-over in migration.py, which has already read the old
    entry and removed it. The data and options are copied across exactly: this is the same
    account with the same settings, not a fresh setup, so nothing is validated or asked
    for again.
    """
    unique_id = import_data.get("unique_id")
    if unique_id:
      await self.async_set_unique_id(unique_id)
      self._abort_if_unique_id_configured()

    return self.async_create_entry(
      title=import_data["title"],
      data=import_data["data"],
      options=import_data.get("options") or {},
    )

  def __capture_account_id__(self, step_id: str):
    account_ids = get_account_ids(self.hass)
    account_id_options = []
    for account_id in account_ids:
      account_id_options.append(selector.SelectOptionDict(value=account_id, label=account_id.upper()))

    return self.async_show_form(
      step_id=step_id,
      data_schema=vol.Schema({
        vol.Required(CONFIG_ACCOUNT_ID): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=account_id_options,
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        ),
      })
    )
  
  def __setup_account_schema__(self, include_account_id = True):
    schema = {
      vol.Required(CONFIG_ACCOUNT_ID): str,
      vol.Optional(CONFIG_MAIN_EMAIL): str,
      vol.Optional("password"): selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
      ),
      vol.Optional(CONFIG_MAIN_API_KEY): selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
      ),
      vol.Required(CONFIG_MAIN_CALORIFIC_VALUE, default=DEFAULT_CALORIFIC_VALUE): cv.positive_float,
      vol.Required(CONFIG_MAIN_FAVOUR_DIRECT_DEBIT_RATES, default=True): bool,
      vol.Required(CONFIG_MAIN_AUTO_DISCOVER_COST_TRACKERS, default=False): bool,
      vol.Required(CONFIG_MAIN_SUNDAY_SAVER_AUTO_ENROL, default=True): bool,
      vol.Required(CONFIG_MAIN_POWER_PERKS_RELAY, default=True): bool,
      vol.Required(CONFIG_MAIN_INTELLIGENT_SETTINGS): section(
        vol.Schema(
            {
                vol.Required(CONFIG_MAIN_INTELLIGENT_MANUAL_DISPATCHES, default=False): bool,
                vol.Required(CONFIG_MAIN_INTELLIGENT_RATE_MODE): selector.SelectSelector(
                  selector.SelectSelectorConfig(
                      options=[
                        selector.SelectOptionDict(value=CONFIG_MAIN_INTELLIGENT_RATE_MODE_PLANNED_AND_STARTED_DISPATCHES, label="Planned and started dispatches will turn into off peak rates"),
                        selector.SelectOptionDict(value=CONFIG_MAIN_INTELLIGENT_RATE_MODE_STARTED_DISPATCHES_ONLY, label="Only started dispatches will turn into off peak rates"),
                      ],
                      mode=selector.SelectSelectorMode.DROPDOWN,
                  )
                ),
                vol.Required(CONFIG_MAIN_INTELLIGENT_MINIMUM_DISPATCH_DURATION_IN_MINUTES, default=CONFIG_DEFAULT_MINIMUM_DISPATCH_DURATION_IN_MINUTES): cv.positive_int,
                vol.Required(CONFIG_MAIN_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS, default=CONFIG_DEFAULT_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS): selector.NumberSelector(
                  selector.NumberSelectorConfig(
                      min=CONFIG_MIN_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS,
                      max=CONFIG_MAX_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS,
                      step=1,
                      mode=selector.NumberSelectorMode.BOX,
                  )
                ),
            }
        ),
        {"collapsed": True},
      ),
      vol.Required(CONFIG_MAIN_PRICE_CAP_SETTINGS): section(
        vol.Schema(
            {
                vol.Optional(CONFIG_MAIN_ELECTRICITY_PRICE_CAP): cv.positive_float,
                vol.Optional(CONFIG_MAIN_GAS_PRICE_CAP): cv.positive_float,
            }
        ),
        {"collapsed": True},
      ),
    }

    if (include_account_id == False):
      del schema[CONFIG_ACCOUNT_ID]

    return vol.Schema(schema)
  
  async def async_step_account(self, user_input):
    """Setup the initial account based on the provided user input"""
    account_ids = get_account_ids(self.hass)
    errors = await async_validate_main_config(user_input, account_ids) if user_input is not None else {}

    if len(errors) < 1 and user_input is not None:
      user_input[CONFIG_KIND] = CONFIG_KIND_ACCOUNT
      return self.async_create_entry(
        title=user_input[CONFIG_ACCOUNT_ID], 
        data=user_input
      )

    return self.async_show_form(
      step_id="account",
      data_schema=self.add_suggested_values_to_schema(
        self.__setup_account_schema__(),
        user_input if user_input is not None else {}
      ),
      description_placeholders=description_placeholders,
      errors=errors
    )
  
  async def async_step_reconfigure_account(self, user_input):
    """Reconfigure account — credentials (or a pasted API key) to refresh the stored key."""
    config = dict()
    config.update(self._get_reconfigure_entry().data)

    if user_input is not None:
      config.update(user_input)
      # Entering a password forces a fresh key; drop any stored one so it re-mints.
      if user_input.get("password"):
        config.pop(CONFIG_MAIN_API_KEY, None)

    account_ids = []
    errors = await async_validate_main_config(config, account_ids)

    if len(errors) < 1 and user_input is not None:
      return self.async_update_and_abort(
        self._get_reconfigure_entry(),
        data_updates=config,
      )

    return self.async_show_form(
      step_id="reconfigure_account",
      data_schema=self.add_suggested_values_to_schema(
        self.__setup_account_schema__(False),
        { **config, CONFIG_MAIN_EMAIL: config.get(CONFIG_MAIN_EMAIL, "") }
      ),
      description_placeholders=description_placeholders,
      errors=errors
    )

  async def async_step_reauth(self, entry_data):
    """Handle re-authentication when the refresh token has expired."""
    return await self.async_step_reauth_confirm()

  async def async_step_reauth_confirm(self, user_input=None):
    """Show re-auth form; mint a fresh API key from the entered credentials on success."""
    entry = self._get_reauth_entry()
    config = dict(entry.data)

    if user_input is not None:
      config.update(user_input)
      # Re-authenticating with credentials should always re-mint, so discard any
      # stored (possibly invalidated) key and force a fresh one from the password.
      if user_input.get("password"):
        config.pop(CONFIG_MAIN_API_KEY, None)
      errors = await async_validate_main_config(config, [])
      if len(errors) < 1:
        return self.async_update_and_abort(entry, data_updates=config)
    else:
      errors = {}

    return self.async_show_form(
      step_id="reauth_confirm",
      data_schema=vol.Schema({
        vol.Optional(CONFIG_MAIN_EMAIL, default=config.get(CONFIG_MAIN_EMAIL, "")): str,
        vol.Optional("password"): selector.TextSelector(
          selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        ),
        vol.Optional(CONFIG_MAIN_API_KEY): selector.TextSelector(
          selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        ),
      }),
      description_placeholders=description_placeholders,
      errors=errors,
    )
  
  async def __async_setup_cost_tracker_schema__(self, account_id: str):

    account_info: AccountCoordinatorResult = get_account_info(self.hass, account_id)
    if (account_info is None):
      return self.async_abort(reason="account_not_found")

    now = utcnow()
    meters = get_electricity_meters(account_info.account, now)

    return vol.Schema({
      vol.Required(CONFIG_COST_TRACKER_NAME): str,
      vol.Required(CONFIG_COST_TRACKER_MPAN): selector.SelectSelector(
          selector.SelectSelectorConfig(
              options=meters,
              mode=selector.SelectSelectorMode.DROPDOWN,
          )
      ),
      vol.Required(CONFIG_COST_TRACKER_TARGET_ENTITY_ID): selector.EntitySelector(
          selector.EntitySelectorConfig(domain="sensor", device_class=[SensorDeviceClass.ENERGY]),
      ),
      vol.Optional(CONFIG_COST_TRACKER_ENTITY_ACCUMULATIVE_VALUE, default=False): bool,
      vol.Required(CONFIG_COST_TRACKER_MANUAL_RESET, default=False): bool,
      vol.Required(CONFIG_COST_TRACKER_WEEKDAY_RESET): selector.SelectSelector(
          selector.SelectSelectorConfig(
              options=get_weekday_options(),
              mode=selector.SelectSelectorMode.DROPDOWN,
          )
      ),
      vol.Required(CONFIG_COST_TRACKER_MONTH_DAY_RESET, default=1): cv.positive_int,
    })

  async def async_step_cost_tracker_account(self, user_input):
    if user_input is None or CONFIG_ACCOUNT_ID not in user_input:
      return self.__capture_account_id__("cost_tracker_account")
    
    self._account_id = user_input[CONFIG_ACCOUNT_ID]
    
    return await self.async_step_cost_tracker(None)

  async def async_step_cost_tracker(self, user_input):
    """Setup a target based on the provided user input"""
    account_id = self._account_id

    account_info: AccountCoordinatorResult = get_account_info(self.hass, account_id)
    if (account_info is None):
      return self.async_abort(reason="account_not_found")

    now = utcnow()
    errors = validate_cost_tracker_config(user_input, account_info.account, now) if user_input is not None else {}

    if len(errors) < 1 and user_input is not None:
      user_input[CONFIG_KIND] = CONFIG_KIND_COST_TRACKER
      user_input[CONFIG_ACCOUNT_ID] = account_id
      return self.async_create_entry(
        title=f"{user_input[CONFIG_COST_TRACKER_NAME]} (cost tracker)", 
        data=user_input
      )

    if user_input is None and self._target_entity_id is not None:
      user_input = {
        CONFIG_COST_TRACKER_TARGET_ENTITY_ID: self._target_entity_id
      }

    # Reshow our form with raised logins
    data_schema = await self.__async_setup_cost_tracker_schema__(self._account_id)
    return self.async_show_form(
      step_id="cost_tracker",
      data_schema=self.add_suggested_values_to_schema(
        data_schema,
        {
          **(user_input if user_input is not None else {}),
          CONFIG_COST_TRACKER_WEEKDAY_RESET: f"{user_input[CONFIG_COST_TRACKER_WEEKDAY_RESET]}" if user_input is not None and CONFIG_COST_TRACKER_WEEKDAY_RESET in user_input else "0",
        }
      ),
      description_placeholders=description_placeholders,
      errors=errors
    )
  
  async def async_step_reconfigure_cost_tracker(self, user_input):
    """Setup a target based on the provided user input"""
    config = dict()
    config.update(self._get_reconfigure_entry().data)

    account_id = config[CONFIG_ACCOUNT_ID]
    account_info: AccountCoordinatorResult = get_account_info(self.hass, account_id)
    if (account_info is None):
      return self.async_abort(reason="account_not_found")
    
    if user_input is not None:
      config.update(user_input)

    now = utcnow()
    errors = validate_cost_tracker_config(config, account_info.account, now)

    if len(errors) < 1 and user_input is not None:
      return self.async_update_and_abort(
        self._get_reconfigure_entry(),
        data_updates=config,
      )

    # Reshow our form with raised logins
    data_schema = await self.__async_setup_cost_tracker_schema__(account_id)
    return self.async_show_form(
      step_id="reconfigure_cost_tracker",
      data_schema=self.add_suggested_values_to_schema(
        data_schema,
        {
          **config,
          CONFIG_COST_TRACKER_WEEKDAY_RESET: f"{config[CONFIG_COST_TRACKER_WEEKDAY_RESET]}" if config is not None and CONFIG_COST_TRACKER_WEEKDAY_RESET in config else "0",
        }
      ),
      description_placeholders=description_placeholders,
      errors=errors
    )
  
  async def __async_setup_tariff_comparison_schema__(self, account_id: str):

    account_info: AccountCoordinatorResult = get_account_info(self.hass, account_id)
    if (account_info is None):
      return self.async_abort(reason="account_not_found")

    now = utcnow()
    meters = get_all_meters(account_info.account, now)

    return vol.Schema({
      vol.Required(CONFIG_TARIFF_COMPARISON_NAME): str,
      vol.Required(CONFIG_TARIFF_COMPARISON_MPAN_MPRN): selector.SelectSelector(
          selector.SelectSelectorConfig(
              options=meters,
              mode=selector.SelectSelectorMode.DROPDOWN,
          )
      ),
      vol.Required(CONFIG_TARIFF_COMPARISON_PRODUCT_CODE): str,
      vol.Required(CONFIG_TARIFF_COMPARISON_TARIFF_CODE): str,
    })

  async def async_step_tariff_comparison_account(self, user_input):
    if user_input is None or CONFIG_ACCOUNT_ID not in user_input:
      return self.__capture_account_id__("tariff_comparison_account")
    
    self._account_id = user_input[CONFIG_ACCOUNT_ID]
    
    return await self.async_step_tariff_comparison(None)
  
  async def async_step_tariff_comparison(self, user_input):
    """Setup a target based on the provided user input"""
    account_id = self._account_id

    account_info: AccountCoordinatorResult = get_account_info(self.hass, account_id)
    if (account_info is None):
      return self.async_abort(reason="account_not_found")

    now = utcnow()
    errors = await async_validate_tariff_comparison_config(user_input, account_info.account, now, self.hass.data[DOMAIN][account_id][DATA_CLIENT]) if user_input is not None else {}

    if len(errors) < 1 and user_input is not None:
      user_input[CONFIG_KIND] = CONFIG_KIND_TARIFF_COMPARISON
      user_input[CONFIG_ACCOUNT_ID] = account_id
      return self.async_create_entry(
        title=f"{user_input[CONFIG_TARIFF_COMPARISON_NAME]} (tariff comparison)", 
        data=user_input
      )

    # Reshow our form with raised logins
    data_schema = await self.__async_setup_tariff_comparison_schema__(self._account_id)
    return self.async_show_form(
      step_id="tariff_comparison",
      data_schema=self.add_suggested_values_to_schema(
        data_schema,
        user_input if user_input is not None else {}
      ),
      description_placeholders=description_placeholders,
      errors=errors
    )
  
  async def async_step_reconfigure_tariff_comparison(self, user_input):
    """Setup a target based on the provided user input"""
    config = dict()
    config.update(self._get_reconfigure_entry().data)

    account_id = config[CONFIG_ACCOUNT_ID]
    account_info: AccountCoordinatorResult = get_account_info(self.hass, account_id)
    if (account_info is None):
      return self.async_abort(reason="account_not_found")
    
    if user_input is not None:
      config.update(user_input)

    now = utcnow()
    client = self.hass.data[DOMAIN][account_id][DATA_CLIENT]
    errors = await async_validate_tariff_comparison_config(config, account_info.account, now, client)

    if len(errors) < 1 and user_input is not None:
      return self.async_update_and_abort(
        self._get_reconfigure_entry(),
        data_updates=config,
      )

    # Reshow our form with raised logins
    data_schema = await self.__async_setup_tariff_comparison_schema__(account_id)
    return self.async_show_form(
      step_id="reconfigure_tariff_comparison",
      data_schema=self.add_suggested_values_to_schema(
        data_schema,
        config
      ),
      description_placeholders=description_placeholders,
      errors=errors
    )
  
  async def async_step_choice(self, user_input):
    """Setup choice menu"""
    return self.async_show_menu(
      step_id="choice", menu_options={
        "account": "Additional Account",
        "cost_tracker_account": "Cost Tracker",
        "tariff_comparison_account": "Tariff Comparison"
      }
    )

  async def _async_entries_to_take_over(self):
    """Config entries this integration created on the domain it used to be.

    Home Assistant only sets a domain up when something already refers to it, and nothing
    refers to this one until an entry exists. So after an update the new folder is on disk
    doing nothing while the old one carries on running the account, and the only thing that
    can start the hand-over is the user adding the integration. That is this flow.

    Only entries that can be shown to be ours count. Another EDF integration uses the same
    domain, and taking its entries would remove them along with their entities and devices.
    """
    folder, _ = await self.hass.async_add_executor_job(
      read_predecessor_folder, self.hass.config.config_dir
    )
    return folder, our_old_entries(self.hass, folder)

  async def async_step_take_over(self, user_input=None):
    """Offer to adopt the setup that belongs to the old domain."""
    folder, entries = await self._async_entries_to_take_over()
    if not entries:
      # Nothing left to adopt - another flow got there first, or the entries went away
      # while this form was on screen. Carry on as an ordinary setup.
      return await self.async_step_user(None)

    if user_input is None:
      accounts = sorted({
        entry.data.get(CONFIG_ACCOUNT_ID) for entry in entries
        if entry.data.get(CONFIG_ACCOUNT_ID)
      })
      return self.async_show_form(
        step_id="take_over",
        data_schema=vol.Schema({}),
        description_placeholders={
          "count": str(len(entries)),
          "accounts": ", ".join(account.upper() for account in accounts) or "your account",
          "old_domain": PREDECESSOR_DOMAIN,
        },
      )

    taken = await async_take_over_old_entries(self.hass, folder)
    _LOGGER.info("Took over %d config entry(s) from %s", taken, PREDECESSOR_DOMAIN)

    # The entries are recreated by import flows of their own, so there is nothing for this
    # flow to create. Ending here is the success case, not a failure.
    return self.async_abort(
      reason="taken_over",
      description_placeholders={"old_domain": PREDECESSOR_DOMAIN},
    )

  async def async_step_user(self, user_input):
    """Setup based on user config"""

    # Before anything else: if the old domain still holds the setup, offer to adopt it
    # rather than walking somebody through creating a second one alongside it.
    if user_input is None and (await self._async_entries_to_take_over())[1]:
      return await self.async_step_take_over(None)

    is_account_setup = False
    for entry in self._async_current_entries(include_ignore=False):
      if CONFIG_KIND in entry.data and entry.data[CONFIG_KIND] == CONFIG_KIND_ACCOUNT:
        is_account_setup = True
        break

    if user_input is not None:
      if CONFIG_KIND in user_input:
        if user_input[CONFIG_KIND] == CONFIG_KIND_ACCOUNT:
          return await self.async_step_account(user_input)
        
        if user_input[CONFIG_KIND] == CONFIG_KIND_TARGET_RATE:
          return await self.async_step_target_rate(user_input)
        
        if user_input[CONFIG_KIND] == CONFIG_KIND_ROLLING_TARGET_RATE:
          return await self.async_step_rolling_target_rate(user_input)
        
        if user_input[CONFIG_KIND] == CONFIG_KIND_COST_TRACKER:
          return await self.async_step_cost_tracker(user_input)
        
        if user_input[CONFIG_KIND] == CONFIG_KIND_TARIFF_COMPARISON:
          return await self.async_step_tariff_comparison(user_input)
        
      return self.async_abort(reason="unexpected_entry")

    if is_account_setup:
      return await self.async_step_choice(user_input)

    return self.async_show_form(
      step_id="account",
      data_schema=self.__setup_account_schema__(),
      description_placeholders=description_placeholders,
    )
  
  async def async_step_reconfigure(self, user_input):
    """Manage the options for the custom component."""
    kind = get_config_kind(dict(self._get_reconfigure_entry().data))

    if (kind == CONFIG_KIND_ACCOUNT):
      return await self.async_step_reconfigure_account(user_input)
    if (kind == CONFIG_KIND_COST_TRACKER):
      return await self.async_step_reconfigure_cost_tracker(user_input)

    if (kind == CONFIG_KIND_TARIFF_COMPARISON):
      return await self.async_step_reconfigure_tariff_comparison(user_input)

    return self.async_abort(reason="reconfigure_not_supported")


class EDFEnergyAccountOptionsFlow(OptionsFlow):
  """Options flow for account entries — lets users toggle free electricity opt-ins post-setup."""

  def __init__(self, config_entry):
    self._entry = config_entry

  async def async_step_init(self, user_input=None):
    errors = {}
    placeholders = {"charge_target_error": "", "ready_by_error": ""}
    if user_input is not None:
      # Stored tidied, so the form shows them back the way the buttons are named.
      for key, parse, error_key, placeholder in (
        (CONFIG_MAIN_CHARGE_TARGET_PRESETS, parse_charge_target_presets, "invalid_charge_target_presets", "charge_target_error"),
        (CONFIG_MAIN_READY_BY_PRESETS, parse_ready_by_presets, "invalid_ready_by_presets", "ready_by_error"),
      ):
        try:
          user_input[key] = ", ".join(str(v) for v in parse(user_input.get(key, "")))
        except ValueError as err:
          errors[key] = error_key
          placeholders[placeholder] = str(err)

      if not errors:
        # Merge rather than replace. Options the form does not show - the archived football
        # toggle below, anything a future step adds - would otherwise be dropped the first
        # time somebody opened this form and pressed submit.
        return self.async_create_entry(title="", data={**self._entry.options, **user_input})

    current = {**self._entry.options, **(user_input or {})}

    tabs_on = current.get(CONFIG_MAIN_SHOW_ACCOUNT_TAB, True) == True
    default_tab = current.get(CONFIG_MAIN_DEFAULT_TAB)
    if default_tab not in PANEL_TABS:
      default_tab = PANEL_DEFAULT_TAB

    schema = {
      vol.Required(
        CONFIG_MAIN_SHOW_ACCOUNT_TAB,
        # On by default. Somebody who has turned it off has a stored False, which this
        # leaves alone - the default only decides for people who have never said.
        default=current.get(CONFIG_MAIN_SHOW_ACCOUNT_TAB, True),
      ): bool,
    }
    # Only with the tabs on: with them off the panel is one screen and there is nothing to
    # open on. Somebody turning the tabs on here sees this the next time they open the form,
    # and can set it from the panel straight away.
    if tabs_on:
      schema[vol.Required(CONFIG_MAIN_DEFAULT_TAB, default=default_tab)] = selector.SelectSelector(
        selector.SelectSelectorConfig(
          options=list(PANEL_TABS),
          translation_key="default_tab",
          mode=selector.SelectSelectorMode.DROPDOWN,
        )
      )

    return self.async_show_form(
      step_id="init",
      data_schema=vol.Schema({
        **schema,
        vol.Required(
          CONFIG_MAIN_POWER_PERKS_RELAY,
          default=current.get(CONFIG_MAIN_POWER_PERKS_RELAY, True),
        ): bool,
        # Empty unless somebody wants them - an empty field means no buttons at all.
        vol.Optional(
          CONFIG_MAIN_CHARGE_TARGET_PRESETS,
          description={"suggested_value": current.get(CONFIG_MAIN_CHARGE_TARGET_PRESETS, "")},
        ): str,
        vol.Optional(
          CONFIG_MAIN_READY_BY_PRESETS,
          description={"suggested_value": current.get(CONFIG_MAIN_READY_BY_PRESETS, "")},
        ): str,
      }),
      errors=errors,
      description_placeholders=placeholders,
    )

    # ↓↓↓ archived options-flow fields ↓↓↓
    # World Cup 2026 ended 2026-07-19, so the football toggle is off the form. Add this
    # back to the schema above when a new tournament begins - the stored value survives in
    # the entry options either way, because the step merges rather than replaces.
    #   vol.Required(
    #     CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY,
    #     default=current.get(CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY, False),
    #   ): bool,