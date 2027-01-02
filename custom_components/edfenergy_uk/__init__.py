import logging
import os
import hashlib
import voluptuous as vol
from datetime import datetime, timedelta, timezone
from homeassistant.helpers import config_validation as cv

from homeassistant.core import SupportsResponse, callback
from homeassistant.components import websocket_api
from homeassistant.components.frontend import async_register_built_in_panel
from homeassistant.components.http import StaticPathConfig
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.components.recorder import get_instance
from homeassistant.util.dt import (utcnow, now, as_local, as_utc, parse_datetime)
from homeassistant.util import dt as dt_util
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP
)
from homeassistant.helpers import (
  entity_registry as er,
  issue_registry as ir
)
from homeassistant.helpers.dispatcher import async_dispatcher_send

from homeassistant.helpers.helper_integration import (
    async_remove_helper_config_entry_from_source_device,
)

from .coordinators.account import AccountCoordinatorResult, async_setup_account_info_coordinator
from .coordinators.intelligent_dispatches import IntelligentDispatchesCoordinatorResult, async_setup_intelligent_dispatches_coordinator
from .coordinators.intelligent_settings import async_setup_intelligent_settings_coordinator
from .coordinators.electricity_rates import async_setup_electricity_rates_coordinator
from .coordinators.sunday_saver import async_setup_sunday_saver_coordinator
from .coordinators.billing import async_setup_billing_coordinator
from .coordinators.flextras import async_setup_flextras_coordinator, get_property_id
from .coordinators.event_free_electricity import async_setup_event_free_electricity_coordinator
from .coordinators.free_electricity_sessions import async_setup_free_electricity_sessions_coordinator
from .coordinators.power_perks import async_register_manual_session, async_setup_power_perks_coordinator, relay_enabled
from .migration import async_apply_captured, async_restore_ignored_suggestion, is_carried_over_ignored_suggestion
from .predecessor import (
  FOLDER_OURS,
  accounts_shared_with_other_integration,
  known_folder,
  old_domain_is_ours_or_gone,
  read_predecessor_folder,
)
from .coordinators.free_energy_events import (
  async_book_free_energy_event,
  async_setup_free_energy_events_coordinator,
)
from .coordinators.flextras_hours import (
  drop_past_hours,
  async_book_flextras_hours,
  async_get_flextras_day_slots,
  async_setup_flextras_hours_coordinator,
)
from .statistics import get_statistic_ids_to_remove
from .intelligent import get_intelligent_features, mock_intelligent_devices
from .config.tariff_comparison import async_migrate_tariff_comparison_config

from .config.main import async_migrate_main_config
from .config.cost_tracker import async_migrate_cost_tracker_config
from .config.kind import async_ensure_config_kind, async_record_inferred_kind, get_config_kind, infer_config_kind, missing_required_fields
from .utils import get_active_tariff, get_tariff_parts
from .utils.debug_overrides import async_get_account_debug_override, async_get_meter_debug_override
from .utils.entity_services import describe_alias
from .utils.error import RETRYABLE_EXCEPTIONS, api_exception_to_string
from .storage.account import async_load_cached_account, async_save_cached_account
from .storage.consumption_gaps import async_load_consumption_gaps
from .statistics.backfill import async_get_earliest_missing_day, async_record_outstanding_gaps
from .statistics.consumption import get_electricity_consumption_statistic_unique_id
from .statistics.cost import get_electricity_cost_statistic_unique_id
from .statistics.free_usage import async_estimate_free_usage
from .storage.free_electricity_sessions_history import async_load_cached_free_electricity_sessions_history
from .statistics.refresh import async_refresh_previous_electricity_consumption_data
from .statistics.meter_exchange import MeterWindowError, async_repair_meter_statistics
from .storage.intelligent_device import async_load_cached_intelligent_devices, async_save_cached_intelligent_devices
from .storage.intelligent_dispatches import async_load_cached_intelligent_dispatches
from .storage.intelligent_dispatches_history import IntelligentDispatchesHistory, async_load_cached_intelligent_dispatches_history
from .api_client.account_emails import is_email_event_id
from .api_client.intelligent_dispatches import IntelligentDispatches
from .discovery import DiscoveryManager
from .coordinators.intelligent_device import IntelligentDeviceCoordinatorResult, async_setup_intelligent_devices_coordinator

from .utils.recorder_history import async_count_recorded_states
from .utils.repairs import safe_repair_key

from .const import (
  CONFIG_COST_TRACKER_TARGET_ENTITY_ID,
  CONFIG_DEFAULT_MINIMUM_DISPATCH_DURATION_IN_MINUTES,
  CONFIG_MAIN_AUTO_DISCOVER_COST_TRACKERS,
  CONFIG_MAIN_FAVOUR_DIRECT_DEBIT_RATES,
  CONFIG_KIND,
  CONFIG_MAIN_SHOW_ACCOUNT_TAB,
  CONFIG_MAIN_DEFAULT_TAB,
  CONFIG_MAIN_REFERRAL_WRITE_OFFS,
  REFERRAL_WRITE_OFFS_MAX,
  PANEL_DEFAULT_TAB,
  PANEL_TABS,
  CONFIG_KIND_ACCOUNT,
  CONFIG_KIND_ROLLING_TARGET_RATE,
  CONFIG_KIND_TARIFF_COMPARISON,
  CONFIG_KIND_COST_TRACKER,
  CONFIG_KIND_TARGET_RATE,
  CONFIG_MAIN_INTELLIGENT_MANUAL_DISPATCHES,
  CONFIG_DEFAULT_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS,
  CONFIG_MAIN_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS,
  CONFIG_MAIN_INTELLIGENT_MINIMUM_DISPATCH_DURATION_IN_MINUTES,
  CONFIG_MAIN_INTELLIGENT_RATE_MODE,
  CONFIG_MAIN_INTELLIGENT_RATE_MODE_PLANNED_AND_STARTED_DISPATCHES,
  CONFIG_MAIN_INTELLIGENT_SETTINGS,
  CONFIG_MAIN_MANUAL_TARIFF_RATES,
  CONFIG_MAIN_OLD_API_KEY,
  CONFIG_MAIN_PRICE_CAP_SETTINGS,
  CONFIG_VERSION,
  DATA_DISCOVERY_MANAGER,
  DATA_INTELLIGENT_DEVICES,
  DATA_INTELLIGENT_DISPATCHES,
  DATA_PREVIOUS_CONSUMPTION_COORDINATOR_KEY,
  DATA_SUNDAY_SAVER,
  DATA_SUNDAY_SAVER_COORDINATOR,
  DATA_AUTH_TOKEN_EXPIRY,
  DATA_FREE_ELECTRICITY_SESSIONS_COORDINATOR,
  DATA_POWER_PERKS_COORDINATOR,
  DATA_POWER_PERKS,
  DOMAIN,
  INTEGRATION_VERSION,

  CONFIG_MAIN_API_KEY,
  CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY,
  CONFIG_MAIN_REFRESH_EXPIRES_IN,
  CONFIG_MAIN_REFRESH_TOKEN,
  REPAIR_API_KEY_NEEDED,
  REPAIR_OLD_FOLDER_PRESENT,
  REPAIR_SHARED_WITH_OTHER_INTEGRATION,
  DATA_PREDECESSOR_FOLDER,
  PREDECESSOR_DOMAIN,
  REPAIR_AUTH_TOKEN_EXPIRING_SOON,
  CONFIG_ACCOUNT_ID,
  DATA_BILLING,
  DATA_BILLING_COORDINATOR,
  CONFIG_MAIN_ELECTRICITY_PRICE_CAP,
  CONFIG_MAIN_GAS_PRICE_CAP,

  DATA_CLIENT,
  DATA_ELECTRICITY_RATES_COORDINATOR_KEY,
  DATA_ACCOUNT,
  STATISTICS_SOURCE,
  REFRESH_RATE_IN_MINUTES_INTELLIGENT,
  REPAIR_ACCOUNT_NOT_FOUND,
  REPAIR_INVALID_API_KEY,
  REPAIR_TARGET_RATE_NOT_SUPPORTED,
  REPAIR_UNIQUE_RATES_CHANGED_KEY,
  REPAIR_UNKNOWN_INTELLIGENT_PROVIDER,
  SERVICE_SET_FOOTBALL_FREE_ELECTRICITY,
  SERVICE_JOIN_SUNDAY_SAVER,
  SERVICE_CLAIM_FLEXTRAS_BONUS_HOURS,
  SERVICE_REGISTER_POWER_PERKS,
  SERVICE_JOIN_FLEXTRAS,
  SERVICE_BOOK_FLEXTRAS_HOURS,
  SERVICE_CANCEL_FLEXTRAS_HOURS,
  SERVICE_BOOK_FREE_ENERGY_EVENT,
  SERVICE_REGISTER_POWER_PERKS_SESSION,
  SERVICE_REPAIR_METER_EXCHANGE_STATISTICS,
  DATA_FLEXTRAS_COORDINATOR,
  DATA_FLEXTRAS_HOURS,
  DATA_FREE_ENERGY_EVENTS,
  SERVICE_PURGE_FREE_ELECTRICITY_EVENT_HISTORY,
  REPAIR_FREE_ELECTRICITY_EVENT_HISTORY,
  FREE_ELECTRICITY_EVENT_HISTORY_ROW_THRESHOLD,
)

ACCOUNT_PLATFORMS = ["sensor", "binary_sensor", "number", "switch", "text", "time", "event", "select", "calendar", "button"]
COST_TRACKER_PLATFORMS = ["sensor"]
TARIFF_COMPARISON_PLATFORMS = ["sensor"]

from .api_client import ApiException, AuthenticationException, EDFEnergyApiClient
from .api_client.billing import BILL_TYPES
from .notices import build_release_notice
from .support import async_get_support_links
from .predictor import async_get_predictor

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SCAN_INTERVAL = timedelta(minutes=1)


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/get_api_key",
  vol.Required("account_id"): str,
})
@callback
def websocket_get_api_key(hass, connection, msg):
  """Return the stored API key for an account, on demand, to admins only.

  Read live from the config entry rather than exposed as an entity, so the key
  never lands in the recorder, history or diagnostics. Used by the panel's
  reveal/copy control.
  """
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Admin required")
    return

  # The panel derives the account id from entity slugs (e.g. "a_1a2b3c4d"), so
  # compare loosely against the stored id ("A-1A2B3C4D") ignoring case and -/_.
  def _norm(value):
    return (value or "").lower().replace("-", "").replace("_", "")

  wanted = _norm(msg["account_id"])
  api_key = None
  for entry in hass.config_entries.async_entries(DOMAIN):
    if (entry.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT
        and _norm(entry.data.get(CONFIG_ACCOUNT_ID)) == wanted):
      api_key = entry.data.get(CONFIG_MAIN_API_KEY)
      break
  connection.send_result(msg["id"], {"api_key": api_key})

@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/beta_features",
  vol.Required("account_id"): str,
})
@callback
def websocket_beta_features(hass, connection, msg):
  """Which beta features the user has turned on for an account.

  Read over the websocket rather than baked into the panel's registration config, because a
  panel's config only reaches the browser when the page loads - toggling the option in the
  config entry would leave the panel showing the old answer until somebody hit refresh.
  Asking here means the reload that follows an options change is enough.
  """
  account_id = _account_id_for_panel(hass, msg["account_id"])
  # On unless somebody has said otherwise. The default only decides for people who have
  # never touched it; an explicit False stays False.
  features = {
    "show_account_tab": True,
    "default_tab": PANEL_DEFAULT_TAB,
    "power_perks_relay": True,
    "can_change": connection.user.is_admin,
  }

  if account_id is not None:
    for entry in hass.config_entries.async_entries(DOMAIN):
      if (entry.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT
          and entry.data.get(CONFIG_ACCOUNT_ID) == account_id):
        features["show_account_tab"] = entry.options.get(CONFIG_MAIN_SHOW_ACCOUNT_TAB, True) == True
        # A value from a newer or older release that names a tab this panel does not have
        # falls back to the overview rather than opening on nothing.
        if entry.options.get(CONFIG_MAIN_DEFAULT_TAB) in PANEL_TABS:
          features["default_tab"] = entry.options[CONFIG_MAIN_DEFAULT_TAB]
        features["power_perks_relay"] = relay_enabled(entry) == True
        break

  connection.send_result(msg["id"], features)

@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/set_show_tabs",
  vol.Required("account_id"): str,
  vol.Required("enabled"): bool,
})
@websocket_api.async_response
async def websocket_set_show_tabs(hass, connection, msg):
  """Turn the dashboard tabs on or off from the panel.

  This writes the same stored option the Configure form writes, so the two cannot
  disagree - a panel keeping its own copy would drift from the form the moment either was
  used. Changing config entry options is a configuration change, so it is admin only, the
  same as the form itself.
  """
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Only an administrator can change this")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is not None:
    for entry in hass.config_entries.async_entries(DOMAIN):
      if (entry.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT
          and entry.data.get(CONFIG_ACCOUNT_ID) == account_id):
        options = {**entry.options, CONFIG_MAIN_SHOW_ACCOUNT_TAB: msg["enabled"]}
        hass.config_entries.async_update_entry(entry, options=options)
        connection.send_result(msg["id"], {"show_account_tab": msg["enabled"]})
        return

  connection.send_error(msg["id"], "not_found", "Unknown account")

@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/set_default_tab",
  vol.Required("account_id"): str,
  vol.Required("tab"): vol.In(PANEL_TABS),
})
@websocket_api.async_response
async def websocket_set_default_tab(hass, connection, msg):
  """Choose which tab the panel opens on, from the panel.

  The same stored option as the Configure form, and admin only for the same reason as the
  tabs switch: it is configuration, and it applies to everybody who opens the panel.
  """
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Only an administrator can change this")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is not None:
    for entry in hass.config_entries.async_entries(DOMAIN):
      if (entry.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT
          and entry.data.get(CONFIG_ACCOUNT_ID) == account_id):
        options = {**entry.options, CONFIG_MAIN_DEFAULT_TAB: msg["tab"]}
        hass.config_entries.async_update_entry(entry, options=options)
        connection.send_result(msg["id"], {"default_tab": msg["tab"]})
        return

  connection.send_error(msg["id"], "not_found", "Unknown account")

@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/notices",
  vol.Required("account_id"): str,
})
@callback
def websocket_notices(hass, connection, msg):
  """Anything the panel should put in a banner: a new release, and anything urgent.

  Both are already in this instance - the release from the update entity HACS maintains,
  the notice from the relay feed the free sessions coordinator polls - so answering costs
  no request to anybody. An install without HACS gets no release; a relay with nothing to
  say sends no notice.
  """
  result = {"release": None, "notice": None, "version": INTEGRATION_VERSION}

  try:
    result["release"] = build_release_notice(hass)
  except Exception as e:
    # A banner is not worth failing the panel over.
    _LOGGER.debug("Could not work out whether an update is available: %s", e)

  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is not None:
    perks = hass.data.get(DOMAIN, {}).get(account_id, {}).get(DATA_POWER_PERKS.format(account_id))
    notice = getattr(perks, "notice", None)
    if isinstance(notice, dict):
      result["notice"] = notice

  connection.send_result(msg["id"], result)

@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/support_links",
})
@websocket_api.async_response
async def websocket_support_links(hass, connection, msg):
  """The "show support" card's links, from the repository rather than the panel.

  Fetched only because somebody opened the panel, and cached for a day. The panel has its
  own list to fall back on, so an error here is answered with nothing rather than failed.
  """
  try:
    connection.send_result(msg["id"], {"support": await async_get_support_links(hass)})
  except Exception as e:
    _LOGGER.debug("Could not read the support links: %s", e)
    connection.send_result(msg["id"], {"support": None})


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/predictor",
})
@websocket_api.async_response
async def websocket_predictor(hass, connection, msg):
  """The Power Perks Predictor feeds, fetched only because somebody opened the tab.

  There is no coordinator behind this and nothing is stored: an install whose owner never
  opens the tab never contacts the site at all.
  """
  try:
    connection.send_result(msg["id"], await async_get_predictor(hass))
  except Exception as e:
    _LOGGER.debug("Could not read the predictor feeds: %s", e)
    connection.send_error(msg["id"], "unavailable", "Could not reach the Power Perks Predictor")

def _agreements_for_panel(agreements, current):
  """Agreements newest first, each flagged with whether it is the one in force.

  The account query already asks for inactive agreements, so this is the whole tariff
  history - nothing extra is fetched to build it. A scheduled switch shows up here too,
  as an agreement whose start is still ahead of us, so it carries its own flag rather
  than being lumped in with the ended ones.
  """
  active = get_active_tariff(current, agreements)
  out = []
  for agreement in sorted(agreements, key=lambda a: a.get("start") or "", reverse=True):
    start = agreement.get("start")
    starts_at = as_utc(parse_datetime(start)) if start else None
    out.append({
      "start": start,
      "end": agreement.get("end"),
      "tariff_code": agreement.get("tariff_code"),
      "product_code": agreement.get("product_code"),
      "is_active": active is not None and agreement.get("tariff_code") == active.code,
      "is_upcoming": starts_at is not None and starts_at > current,
    })
  return out


def _meters_for_panel(meters):
  return [{
    "serial_number": meter.get("serial_number"),
    "is_smart_meter": meter.get("is_smart_meter"),
    "manufacturer": meter.get("manufacturer"),
    "model": meter.get("model"),
    "firmware": meter.get("firmware"),
    "active_from": meter["active_from"].isoformat() if meter.get("active_from") is not None else None,
    "active_to": meter["active_to"].isoformat() if meter.get("active_to") is not None else None,
  } for meter in meters]


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/account_summary",
  vol.Required("account_id"): str,
})
@callback
def websocket_account_summary(hass, connection, msg):
  """Meter points, meters and the full tariff history for the account tab.

  Served from the account coordinator's cache rather than a fresh call - all of this
  already arrives with the account and changes a few times a year at most.
  """
  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  account_result = hass.data.get(DOMAIN, {}).get(account_id, {}).get(DATA_ACCOUNT)
  account = getattr(account_result, "account", None) if account_result is not None else None
  if account is None:
    connection.send_error(msg["id"], "not_loaded", "Account information is not available yet")
    return

  current = utcnow()

  connection.send_result(msg["id"], {
    "account_id": account_id,
    "electricity": [{
      "mpan": point.get("mpan"),
      "is_export": any(meter.get("is_export") == True for meter in point.get("meters") or []),
      "meters": _meters_for_panel(point.get("meters") or []),
      "agreements": _agreements_for_panel(point.get("agreements") or [], current),
    } for point in account.get("electricity_meter_points") or []],
    "gas": [{
      "mprn": point.get("mprn"),
      "meters": _meters_for_panel(point.get("meters") or []),
      "agreements": _agreements_for_panel(point.get("agreements") or [], current),
    } for point in account.get("gas_meter_points") or []],
  })

def _account_id_for_panel(hass, account_id: str):
  """Match the loosely-formatted account id the panel derives from entity slugs."""
  def _norm(value):
    return (value or "").lower().replace("-", "").replace("_", "")

  wanted = _norm(account_id)
  for entry in hass.config_entries.async_entries(DOMAIN):
    if (entry.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT
        and _norm(entry.data.get(CONFIG_ACCOUNT_ID)) == wanted):
      return entry.data.get(CONFIG_ACCOUNT_ID)
  return None


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/flextras_bookable_days",
  vol.Required("account_id"): str,
})
@websocket_api.async_response
async def websocket_flextras_bookable_days(hass, connection, msg):
  """The days EDF is offering, and the hours already booked, for the panel's grid."""
  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  result = hass.data.get(DOMAIN, {}).get(account_id, {}).get(DATA_FLEXTRAS_HOURS.format(account_id))
  if result is None:
    connection.send_result(msg["id"], {"days": [], "booked": [], "remaining_hours": None})
    return

  connection.send_result(msg["id"], {
    "days": result.bookable_days,
    # Only the hours still to come. EDF keeps reporting an hour as booked after it has
    # run, and the panel seeds its selection from this, so a finished hour would be sent
    # back as part of the next whole-set replace and refused as a day no longer on offer.
    "booked": [list(h) for h in drop_past_hours(result.hours, utcnow())],
    "remaining_hours": result.total_remaining_hours,
    "bonus_hours_remaining": result.bonus_hours_remaining,
    "challenge_hours_remaining": result.challenge_hours_remaining,
    "entitlements": result.entitlements,
    "available": result.available,
  })


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/flextras_day_slots",
  vol.Required("account_id"): str,
  vol.Required("date"): str,
})
@websocket_api.async_response
async def websocket_flextras_day_slots(hass, connection, msg):
  """The hourly slots for one day, fetched on demand when a day is opened."""
  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  slots = await async_get_flextras_day_slots(hass, account_id, msg["date"])
  connection.send_result(msg["id"], {"slots": [
    {k: v for k, v in slot.items() if k != "start"} for slot in slots
  ]})


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/flextras_book_hours",
  vol.Required("account_id"): str,
  vol.Required("hours"): [str],
  vol.Optional("mode", default="replace"): vol.In(["add", "replace", "remove"]),
})
@websocket_api.async_response
async def websocket_flextras_book_hours(hass, connection, msg):
  """Apply the panel's selection. Admin only, since it spends a real entitlement."""
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Admin required")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  try:
    result = await async_book_flextras_hours(hass, account_id, msg["hours"], msg["mode"])
  except (ValueError, ApiException) as err:
    connection.send_error(msg["id"], "booking_failed", str(err))
    return
  connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/free_energy_events",
  vol.Required("account_id"): str,
})
@websocket_api.async_response
async def websocket_free_energy_events(hass, connection, msg):
  """The free energy events on offer and which slot is booked, for the panel's card."""
  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  result = hass.data.get(DOMAIN, {}).get(account_id, {}).get(DATA_FREE_ENERGY_EVENTS.format(account_id))
  if result is None:
    connection.send_result(msg["id"], {"active": False, "events": [], "available": False})
    return

  connection.send_result(msg["id"], {
    "active": result.active,
    "available": result.available,
    "events": [dict(event, slots=[
      {k: v for k, v in slot.items() if k not in ("start", "end")} for slot in event.get("slots") or []
    ]) for event in result.events],
  })


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/free_energy_event_book",
  vol.Required("account_id"): str,
  vol.Required("event_id"): str,
  vol.Required("slot_id"): str,
})
@websocket_api.async_response
async def websocket_free_energy_event_book(hass, connection, msg):
  """Book the panel's chosen slot. Admin only, since it changes a real booking."""
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Admin required")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  try:
    result = await async_book_free_energy_event(hass, account_id, msg["event_id"], msg["slot_id"])
  except (ValueError, ApiException) as err:
    connection.send_error(msg["id"], "booking_failed", str(err))
    return
  connection.send_result(msg["id"], result)


def _client_for_panel(hass, account_id: str):
  """The API client for an account that is actually loaded."""
  return hass.data.get(DOMAIN, {}).get(account_id, {}).get(DATA_CLIENT)


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/billing_summary",
  vol.Required("account_id"): str,
})
@callback
def websocket_billing_summary(hass, connection, msg):
  """Balance, latest statement, payment schedule and refund position.

  Served from the billing coordinator's cache, which is the same data behind the four
  billing sensors - the tab opening should not cost a round trip for numbers that are
  already in hand.
  """
  account_id = _account_id_for_panel(hass, msg["account_id"])
  if account_id is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  result = hass.data.get(DOMAIN, {}).get(account_id, {}).get(DATA_BILLING.format(account_id))
  summary = getattr(result, "summary", None) if result is not None else None
  if summary is None:
    connection.send_error(msg["id"], "not_loaded", "Billing information is not available yet")
    return

  connection.send_result(msg["id"], summary)


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/bills",
  vol.Required("account_id"): str,
  vol.Optional("cursor"): vol.Any(str, None),
})
@websocket_api.async_response
async def websocket_bills(hass, connection, msg):
  """A page of statements, fetched when the tab is opened rather than polled.

  No PDF links come back with the list. Those are short lived and are asked for one at a
  time, when somebody opens a statement.
  """
  account_id = _account_id_for_panel(hass, msg["account_id"])
  client = _client_for_panel(hass, account_id) if account_id is not None else None
  if client is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  try:
    result = await client.async_get_bills(account_id, cursor=msg.get("cursor"))
  except ApiException as err:
    connection.send_error(msg["id"], "fetch_failed", str(err))
    return

  connection.send_result(msg["id"], result or {"bills": [], "has_more": False, "cursor": None})


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/bill_url",
  vol.Required("account_id"): str,
  vol.Required("bill_id"): str,
  vol.Optional("bill_type", default="STATEMENT"): vol.In(BILL_TYPES),
})
@websocket_api.async_response
async def websocket_bill_url(hass, connection, msg):
  """A one-shot link to a statement PDF, for the browser to open or save.

  Admin only, and fetched fresh every time: the link EDF hand back is pre-signed and
  expires within the hour, so there is nothing worth keeping and nothing is kept. The
  expiry comes back with it so the panel can say so rather than hand over a dead link.
  """
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Admin required")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  client = _client_for_panel(hass, account_id) if account_id is not None else None
  if client is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  try:
    attachment = await client.async_get_bill_attachment(account_id, msg["bill_id"], msg["bill_type"])
  except ApiException as err:
    connection.send_error(msg["id"], "fetch_failed", str(err))
    return

  if attachment is None:
    connection.send_error(msg["id"], "not_found", "That statement has no document attached")
    return

  connection.send_result(msg["id"], attachment)


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/transactions",
  vol.Required("account_id"): str,
  vol.Optional("cursor"): vol.Any(str, None),
})
@websocket_api.async_response
async def websocket_transactions(hass, connection, msg):
  """A page of the account ledger, fetched on demand and not persisted anywhere."""
  account_id = _account_id_for_panel(hass, msg["account_id"])
  client = _client_for_panel(hass, account_id) if account_id is not None else None
  if client is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  try:
    result = await client.async_get_transactions(account_id, cursor=msg.get("cursor"))
  except ApiException as err:
    connection.send_error(msg["id"], "fetch_failed", str(err))
    return

  connection.send_result(msg["id"], result or {"transactions": [], "has_more": False, "cursor": None})


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/free_promo_usage",
  vol.Required("account_id"): str,
  vol.Required("start"): str,
  vol.Required("end"): str,
})
@websocket_api.async_response
async def websocket_free_promo_usage(hass, connection, msg):
  """How much was used during free promotions in a period, estimated.

  Promotions are not a tariff. The electricity is billed at the ordinary rate and the cost
  credited back later, so nothing in the statistics marks the hours out - the session history
  is the only record that a window happened. The figure is therefore an estimate, and the
  panel says so.

  Scheduled free windows on a tariff that publishes them are not in here. Those are a real
  rate of zero and already show in the rate breakdown.
  """
  account_id = _account_id_for_panel(hass, msg["account_id"])
  account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT] if account_id is not None and DATA_ACCOUNT in hass.data[DOMAIN][account_id] else None
  account_info = account_result.account if account_result is not None else None
  if account_info is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  start = parse_datetime(msg["start"])
  end = parse_datetime(msg["end"])
  if start is None or end is None or end <= start:
    connection.send_error(msg["id"], "invalid_format", "Bad period")
    return

  history = await async_load_cached_free_electricity_sessions_history(hass, account_id)
  windows = [(s.start, s.end) for s in history]

  total = 0.0
  cost = 0.0
  sessions = 0
  covered_from = None
  for point in account_info.get("electricity_meter_points") or []:
    if point.get("is_export") == True:
      continue
    for meter in point.get("meters") or []:
      if meter.get("is_export") == True or not meter.get("serial_number"):
        continue
      statistic_id = f"{STATISTICS_SOURCE}:{get_electricity_consumption_statistic_unique_id(meter.get('serial_number'), point.get('mpan'), False)}"
      cost_statistic_id = f"{STATISTICS_SOURCE}:{get_electricity_cost_statistic_unique_id(meter.get('serial_number'), point.get('mpan'), False)}"
      estimate = await async_estimate_free_usage(hass, statistic_id, windows, start, end,
                                                 cost_statistic_id)
      total += estimate.consumption
      cost += estimate.cost
      sessions = max(sessions, estimate.sessions)
      if estimate.covered_from is not None and (covered_from is None or estimate.covered_from < covered_from):
        covered_from = estimate.covered_from

  connection.send_result(msg["id"], {
    "consumption": round(total, 3),
    # What those hours were billed at, which is what the promotion should credit back. Ours
    # is hourly and EDF work from their own half hourly readings, so it will not match to
    # the penny.
    "cost": round(cost, 2),
    "sessions": sessions,
    # The oldest session still held, so the panel can say when it is looking further back
    # than the history reaches rather than quietly reporting a short figure.
    "history_from": as_local(min((s.start for s in history), default=None)).isoformat() if len(history) > 0 else None,
    "covered_from": as_local(covered_from).isoformat() if covered_from is not None else None,
  })


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/consumption_gaps",
  vol.Required("account_id"): str,
})
@websocket_api.async_response
async def websocket_consumption_gaps(hass, connection, msg):
  """Days of consumption EDF have not supplied, per meter and per direction.

  Only days the integration could not fix itself are in here - anything EDF still held was
  fetched and filled, and the user never needed to know about it.
  """
  account_id = _account_id_for_panel(hass, msg["account_id"])
  account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT] if account_id is not None and DATA_ACCOUNT in hass.data[DOMAIN][account_id] else None
  account_info = account_result.account if account_result is not None else None
  if account_info is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  meters = []
  for point in account_info.get("electricity_meter_points") or []:
    for meter in point.get("meters") or []:
      is_export = meter.get("is_export") == True or point.get("is_export") == True
      report = await async_load_consumption_gaps(
        hass, point["mpan"], meter["serial_number"], is_export
      )
      if len(report.get("days") or []) < 1:
        continue

      meters.append({
        "mpan": point["mpan"],
        "serial_number": meter["serial_number"],
        "direction": "export" if is_export else "import",
        "days": report["days"],
        "last_checked": report.get("last_checked"),
      })

  connection.send_result(msg["id"], {"meters": meters})

@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/refill_consumption_gaps",
  vol.Required("account_id"): str,
  vol.Required("mpan"): str,
  vol.Required("serial_number"): str,
  vol.Optional("is_export", default=False): bool,
})
@websocket_api.async_response
async def websocket_refill_consumption_gaps(hass, connection, msg):
  """Have another go at the days EDF have not supplied for one meter.

  The integration gives up asking after GAP_MAXIMUM_AGE, so this deliberately asks however
  old the day is - somebody pressing the button has decided it is worth one more try, usually
  because they have just been on to EDF about it. Whatever is still short afterwards is
  re-reported, so a run that achieves nothing leaves the notice exactly as it was rather than
  clearing it and looking like it worked.

  Admin only, since it makes EDF calls and rewrites recorded statistics.
  """
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Admin required")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  client = _client_for_panel(hass, account_id) if account_id is not None else None
  account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT] if account_id is not None and DATA_ACCOUNT in hass.data[DOMAIN][account_id] else None
  account_info = account_result.account if account_result is not None else None
  if client is None or account_info is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  mpan = msg["mpan"]
  serial_number = msg["serial_number"]
  is_export = msg["is_export"]

  is_smart_meter = None
  for point in account_info.get("electricity_meter_points") or []:
    if point.get("mpan") != mpan:
      continue
    for meter in point.get("meters") or []:
      if meter.get("serial_number") == serial_number:
        is_smart_meter = meter.get("is_smart_meter") == True
  if is_smart_meter is None:
    connection.send_error(msg["id"], "not_found", "Unknown meter")
    return

  unique_id = get_electricity_consumption_statistic_unique_id(serial_number, mpan, is_export)
  current = utcnow()
  before = await async_load_consumption_gaps(hass, mpan, serial_number, is_export)

  start_date = await async_get_earliest_missing_day(
    hass, unique_id, current, account_info, mpan, serial_number, is_export,
    maximum_age=None,
  )

  if start_date is not None:
    try:
      await async_refresh_previous_electricity_consumption_data(
        hass, client, account_id, start_date, mpan, serial_number, is_smart_meter, is_export,
        notify=False,
      )
    except ApiException as err:
      connection.send_error(msg["id"], "fetch_failed", str(err))
      return

  days = await async_record_outstanding_gaps(
    hass, unique_id, current, account_info, mpan, serial_number, is_export,
  )

  filled = max(len(before.get("days") or []) - len(days), 0)
  connection.send_result(msg["id"], {
    "asked_from": start_date,
    "filled": filled,
    "days": days,
  })

@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/referrals",
  vol.Required("account_id"): str,
})
@websocket_api.async_response
async def websocket_referrals(hass, connection, msg):
  """The referral scheme and who has joined on the account's link.

  These are other people's names, so they are fetched while the tab is open and rendered -
  never written to an entity, an attribute or the recorder.
  """
  account_id = _account_id_for_panel(hass, msg["account_id"])
  client = _client_for_panel(hass, account_id) if account_id is not None else None
  if client is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  try:
    result = await client.async_get_referrals(account_id)
  except ApiException as err:
    connection.send_error(msg["id"], "fetch_failed", str(err))
    return

  result = result or {"referrals": [], "scheme": None, "total": 0}
  written_off = set(_referral_write_offs(_account_entry_for_panel(hass, account_id)))
  for referral in result.get("referrals") or []:
    referral["written_off"] = referral.get("id") is not None and str(referral["id"]) in written_off

  connection.send_result(msg["id"], result)


def _account_entry_for_panel(hass, account_id: str):
  """The account's config entry, for an account id already matched to one."""
  for entry in hass.config_entries.async_entries(DOMAIN):
    if (entry.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT
        and entry.data.get(CONFIG_ACCOUNT_ID) == account_id):
      return entry
  return None


def _referral_write_offs(entry) -> list:
  """The referral ids written off on this account, oldest first, ignoring anything malformed."""
  stored = entry.options.get(CONFIG_MAIN_REFERRAL_WRITE_OFFS) if entry is not None else None
  if not isinstance(stored, list):
    return []
  return [value for value in stored if isinstance(value, str)]


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/set_referral_written_off",
  vol.Required("account_id"): str,
  vol.Required("referral_id"): vol.All(str, vol.Match(r"^[A-Za-z0-9_-]{1,64}$")),
  vol.Required("written_off"): bool,
})
@websocket_api.async_response
async def websocket_set_referral_written_off(hass, connection, msg):
  """Leave a referral that is never going to pay out of the referral total, or count it again.

  EDF keep a switch that has stalled in their total for as long as it sits at "switch in
  progress", so the total overstates what will be paid. Which ones to give up on is the
  account holder's call, kept in the account's options so it lasts across updates. Nothing is
  sent to EDF. It is configuration, so admin only, like the tabs switch.
  """
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Only an administrator can change this")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  entry = _account_entry_for_panel(hass, account_id) if account_id is not None else None
  if entry is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  referral_id = msg["referral_id"]
  ids = [value for value in _referral_write_offs(entry) if value != referral_id]
  if msg["written_off"]:
    # The oldest go first if the cap is ever reached - by then those referrals will long
    # since have been paid or cancelled, and either way the flag no longer counts for them.
    ids = (ids + [referral_id])[-REFERRAL_WRITE_OFFS_MAX:]

  hass.config_entries.async_update_entry(
    entry, options={**entry.options, CONFIG_MAIN_REFERRAL_WRITE_OFFS: ids},
  )
  connection.send_result(msg["id"], {"referral_id": referral_id, "written_off": msg["written_off"]})


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/emails",
  vol.Required("account_id"): str,
  vol.Optional("cursor"): vol.Any(str, None),
})
@websocket_api.async_response
async def websocket_emails(hass, connection, msg):
  """A page of the emails EDF have sent the account, headers only.

  Admin only. The panel is open to every user, and these include password resets and
  support conversations, which are not for everybody in the house.
  """
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Only an administrator can see the emails")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  client = _client_for_panel(hass, account_id) if account_id is not None else None
  if client is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  try:
    result = await client.async_get_emails(account_id, cursor=msg.get("cursor"))
  except ApiException as err:
    connection.send_error(msg["id"], "fetch_failed", str(err))
    return

  connection.send_result(msg["id"], result or {"emails": [], "total": 0, "has_more": False, "cursor": None})


@websocket_api.websocket_command({
  vol.Required("type"): "edf_energy/email",
  vol.Required("account_id"): str,
  vol.Required("email_id"): str,
})
@websocket_api.async_response
async def websocket_email(hass, connection, msg):
  """One sent email in full, for the panel to show. Admin only, as the list is."""
  if not connection.user.is_admin:
    connection.send_error(msg["id"], "unauthorized", "Only an administrator can see the emails")
    return

  # Checked before anything is asked: the id goes into node(id:), which answers for any
  # kind of object, and this command is only for emails.
  if not is_email_event_id(msg["email_id"]):
    connection.send_error(msg["id"], "invalid_id", "That is not an email")
    return

  account_id = _account_id_for_panel(hass, msg["account_id"])
  client = _client_for_panel(hass, account_id) if account_id is not None else None
  if client is None:
    connection.send_error(msg["id"], "not_found", "Unknown account")
    return

  try:
    result = await client.async_get_email(msg["email_id"])
  except ApiException as err:
    connection.send_error(msg["id"], "fetch_failed", str(err))
    return

  if result is None:
    connection.send_error(msg["id"], "not_found", "EDF did not return that email")
    return
  connection.send_result(msg["id"], result)


async def async_remove_config_entry_device(
  hass, config_entry, device_entry
) -> bool:
  """Remove a config entry from a device."""
  return True

async def async_migrate_entry(hass, config_entry):
  """Migrate old entry."""
  if (config_entry.version < CONFIG_VERSION):
    _LOGGER.debug("Migrating from version %s", config_entry.version)

    new_data = dict(config_entry.data)
    title = config_entry.title

    # Move to reconfiguration from options
    folded_options_into_data = False
    if (config_entry.version <= 8 and new_data is not None and config_entry.options is not None):
      new_data.update(config_entry.options)
      folded_options_into_data = True

    if CONFIG_KIND not in new_data:
      # Fill the kind in before anything dispatches on it. Without this an entry with no
      # kind matched none of the branches below, so it was handed the current version
      # without being migrated at all - and it never gained the kind it was missing, which
      # is what left it tripping up everything that walked past it afterwards.
      new_data[CONFIG_KIND] = infer_config_kind(new_data)
      _LOGGER.warning(
        "Config entry '%s' had no kind recorded; migrating it as '%s'",
        config_entry.title, new_data[CONFIG_KIND],
      )

    kind = new_data[CONFIG_KIND]

    if CONFIG_MAIN_API_KEY in new_data or CONFIG_MAIN_OLD_API_KEY in new_data or kind == CONFIG_KIND_ACCOUNT:
      new_data = await async_migrate_main_config(config_entry.version, new_data)
      # An account entry always carries its id, but this is not the place to fall over if
      # one somehow does not - the title is cosmetic and the entry is mid-migration.
      title = new_data.get(CONFIG_ACCOUNT_ID) or title
    elif kind == CONFIG_KIND_COST_TRACKER:
      new_data = await async_migrate_cost_tracker_config(config_entry.version, new_data, hass.config_entries.async_entries)

      if config_entry.version < 9:
        async_remove_helper_config_entry_from_source_device(
          hass,
          helper_config_entry_id=config_entry.entry_id,
          source_device_id=new_data[CONFIG_COST_TRACKER_TARGET_ENTITY_ID],
        )

    elif kind == CONFIG_KIND_TARIFF_COMPARISON:
      new_data = await async_migrate_tariff_comparison_config(config_entry.version, new_data, hass.config_entries.async_entries)
    
    # Options are only cleared when they were just copied into data, which is what the move
    # off options-based configuration did for entries at version 8 or below. Everything
    # since keeps real settings in options - the dashboard tabs flag among them - and
    # clearing those would quietly undo everyone's choices on any future version bump,
    # handing people back a default they had already said no to.
    new_options = {} if folded_options_into_data else dict(config_entry.options or {})

    hass.config_entries.async_update_entry(config_entry, title=title, data=new_data, options=new_options, version=CONFIG_VERSION)

    _LOGGER.debug("Migration to version %s successful", config_entry.version)

  return True

# Shared with the platforms and the config flow, which all have to cope with an entry
# that never had a kind recorded. Kept on this name because it is what the tests import.
_infer_config_kind = infer_config_kind


async def _async_close_client(hass, account_id: str):
  if account_id in hass.data[DOMAIN]:
    if DATA_CLIENT in hass.data[DOMAIN][account_id]:
      _LOGGER.debug('Closing client...')
      client: EDFEnergyApiClient = hass.data[DOMAIN][account_id][DATA_CLIENT]
      await client.async_close()
      _LOGGER.debug('Client closed.')

def _raise_old_folder_repair(hass, version: str) -> None:
  """Say that the folder this one replaced can now be deleted.

  Only raised once this integration is actually running, which means the hand-over has
  already happened and the old folder holds no config entries. It therefore loads nothing
  and breaks nothing - leaving it there just means Home Assistant goes on listing a custom
  integration that does not do anything.
  """
  ir.async_create_issue(
    hass,
    DOMAIN,
    REPAIR_OLD_FOLDER_PRESENT,
    is_fixable=True,
    severity=ir.IssueSeverity.WARNING,
    translation_key="old_folder_present",
    translation_placeholders={
      "old_domain": PREDECESSOR_DOMAIN,
      "new_domain": DOMAIN,
      "old_version": version,
    },
    learn_more_url="https://stevekirtley.github.io/HomeAssistant-EDFEnergy/repairs/new_folder/",
  )
  _LOGGER.info(
    "custom_components/%s (version %s) is still on disk. It holds nothing now, so it can "
    "be deleted whenever convenient.",
    PREDECESSOR_DOMAIN, version,
  )


def _async_update_shared_account_repair(hass) -> None:
  """Say so when another integration on the old domain has one of our accounts set up.

  Both write the same `edf_energy:` statistic ids, so while that lasts the Energy dashboard
  statistics are not written from here at all (statistics/consumption.py and cost.py), and
  this explains why that history has stopped.
  """
  shared = accounts_shared_with_other_integration(hass)
  if not shared:
    ir.async_delete_issue(hass, DOMAIN, REPAIR_SHARED_WITH_OTHER_INTEGRATION)
    return

  ir.async_create_issue(
    hass,
    DOMAIN,
    REPAIR_SHARED_WITH_OTHER_INTEGRATION,
    is_fixable=False,
    severity=ir.IssueSeverity.WARNING,
    translation_key="shared_with_other_integration",
    translation_placeholders={
      "old_domain": PREDECESSOR_DOMAIN,
      "accounts": ", ".join(sorted(account.upper() for account in shared)),
    },
  )
  _LOGGER.warning(
    "Another integration on %s has %s set up as well. Both write the same Energy dashboard "
    "statistics, so they are not being written from here until only one of them runs.",
    PREDECESSOR_DOMAIN, ", ".join(sorted(shared)),
  )


async def async_setup_entry(hass, entry):
  if is_carried_over_ignored_suggestion(entry):
    # Not an entry anyone set up: a suggestion they ignored, which the 20.1.1 hand-over turned
    # into an empty real one (issue #53). Put it back to being ignored and stop here. Returning
    # False leaves it unset up rather than failed, and it is gone a moment later anyway.
    hass.async_create_task(
      async_restore_ignored_suggestion(hass, entry.entry_id, entry.unique_id, entry.title)
    )
    return False

  """This is called from the config flow."""
  # Reaching here means the hand-over is done and the entries belong to this domain, so
  # the only thing left to say about the old folder is that it can go - as long as it is
  # ours. The same directory name is used by another EDF integration, and that one is left
  # alone. Who it belongs to is kept, so the action aliases and the statistics can tell too.
  folder, leftover = await hass.async_add_executor_job(read_predecessor_folder, hass.config.config_dir)
  hass.data.setdefault(DOMAIN, {})[DATA_PREDECESSOR_FOLDER] = folder
  if folder == FOLDER_OURS:
    _raise_old_folder_repair(hass, leftover)
  else:
    ir.async_delete_issue(hass, DOMAIN, REPAIR_OLD_FOLDER_PRESENT)
  _async_update_shared_account_repair(hass)

  if not hass.data[DOMAIN].get("_frontend_registered"):
    hass.data[DOMAIN]["_frontend_registered"] = True
    websocket_api.async_register_command(hass, websocket_get_api_key)
    websocket_api.async_register_command(hass, websocket_beta_features)
    websocket_api.async_register_command(hass, websocket_notices)
    websocket_api.async_register_command(hass, websocket_support_links)
    websocket_api.async_register_command(hass, websocket_set_show_tabs)
    websocket_api.async_register_command(hass, websocket_set_default_tab)
    websocket_api.async_register_command(hass, websocket_predictor)
    websocket_api.async_register_command(hass, websocket_account_summary)
    websocket_api.async_register_command(hass, websocket_flextras_bookable_days)
    websocket_api.async_register_command(hass, websocket_flextras_day_slots)
    websocket_api.async_register_command(hass, websocket_flextras_book_hours)
    websocket_api.async_register_command(hass, websocket_free_energy_events)
    websocket_api.async_register_command(hass, websocket_free_energy_event_book)
    websocket_api.async_register_command(hass, websocket_billing_summary)
    websocket_api.async_register_command(hass, websocket_bills)
    websocket_api.async_register_command(hass, websocket_bill_url)
    websocket_api.async_register_command(hass, websocket_transactions)
    websocket_api.async_register_command(hass, websocket_refill_consumption_gaps)
    websocket_api.async_register_command(hass, websocket_referrals)
    websocket_api.async_register_command(hass, websocket_set_referral_written_off)
    websocket_api.async_register_command(hass, websocket_emails)
    websocket_api.async_register_command(hass, websocket_email)
    websocket_api.async_register_command(hass, websocket_consumption_gaps)
    websocket_api.async_register_command(hass, websocket_free_promo_usage)
    www_dir = os.path.join(os.path.dirname(__file__), "www")
    static_paths = []

    # Vendored rather than pulled from a CDN at runtime: the panel has to work on an
    # install with no outbound internet, and a third party script tag is not something to
    # add to somebody's Home Assistant without asking.
    for asset in ("vendor/apexcharts.min.js", "edf-energy-consumption-card.js"):
      asset_path = os.path.join(www_dir, *asset.split("/"))
      if os.path.isfile(asset_path):
        static_paths.append(StaticPathConfig(f"/edf_energy/{asset}", asset_path, False))

    card_path = os.path.join(www_dir, "edf-energy-dispatches-card.js")
    if os.path.isfile(card_path):
      static_paths.append(StaticPathConfig("/edf_energy/edf-energy-dispatches-card.js", card_path, False))

    panel_path = os.path.join(www_dir, "edf-energy-panel.js")
    register_panel = os.path.isfile(panel_path)
    panel_cache_bust = ""
    if register_panel:
      static_paths.append(StaticPathConfig("/edf_energy/edf-energy-panel.js", panel_path, False))
      # Hash the files so the js_url changes whenever the panel changes, forcing
      # browsers and the companion app's service worker to fetch the new version
      # instead of serving a stale cached copy. The cards the panel pulls in are hashed
      # alongside it, because a change to one of those does not touch the panel itself -
      # the panel would keep its old url and the browser would go on serving the card it
      # already had.
      def _read_panel_assets():
        digest = hashlib.md5()
        for name in ("edf-energy-panel.js", "edf-energy-consumption-card.js"):
          asset = os.path.join(www_dir, name)
          if os.path.isfile(asset):
            with open(asset, "rb") as fh:
              digest.update(fh.read())
        return digest.hexdigest()[:8]

      try:
        panel_cache_bust = f"?v={await hass.async_add_executor_job(_read_panel_assets)}"
      except OSError:
        pass

    if static_paths:
      await hass.http.async_register_static_paths(static_paths)

    if register_panel:
      try:
        async_register_built_in_panel(
          hass,
          "custom",
          sidebar_title="EDF Energy",
          sidebar_icon="mdi:ev-plug-type2",
          frontend_url_path="edf-energy",
          config={
            "_panel_custom": {
              "name": "edf-energy-panel",
              "js_url": f"/edf_energy/edf-energy-panel.js{panel_cache_bust}",
              "embed_iframe": False,
              "trust_external": False,
            }
          },
          require_admin=False,
        )
      except ValueError:
        _LOGGER.debug("EDF Energy frontend panel already registered, skipping")

  # Record the kind if it was never recorded and the entry shows what it is. Reading it
  # straight out ended setup with a KeyError, and the migration cannot help: it only runs below
  # the current config version, so an entry that reached the current version without one
  # stayed broken through every restart.
  config = async_record_inferred_kind(hass, entry)

  kind = config.get(CONFIG_KIND)

  missing = missing_required_fields(kind, config)
  if missing:
    # Carrying on would only mean failing further in on whichever field happened to be read
    # first - which is how this arrived, as a KeyError that named a key and nothing else.
    # Name the fields on the entry itself, where the person who has to fix it will see them.
    raise ConfigEntryError(
      f"'{entry.title}' is missing {', '.join(missing)}, and they could not be recovered. "
      "Delete this entry and add it again."
    )

  account_id = config[CONFIG_ACCOUNT_ID]
  hass.data[DOMAIN].setdefault(account_id, {})

  if kind == CONFIG_KIND_ACCOUNT:
    await async_setup_dependencies(hass, entry, config)
    await hass.config_entries.async_forward_entry_setups(entry, ACCOUNT_PLATFORMS)

    async def async_close_connection(_) -> None:
      """Close client."""
      await _async_close_client(hass, account_id)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_close_connection)
    )

    # If the main account has been reloaded, then reload all other entries to make sure they're referencing
    # the correct references (e.g. rate coordinators)
    child_entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    for child_entry in child_entries:
      child_entry_config = dict(child_entry.data)

      # Never read the kind by key here. An entry that reached the current config version
      # without one does not get it from the migration, and reading it by key used to take
      # the whole account down with a KeyError, leaving it on "Failed to set up" with none
      # of its devices created. Record the kind on the entry while we are here, so the
      # entry stops being a trap for everything else that walks the list.
      child_kind = async_ensure_config_kind(hass, child_entry)

      if child_kind != CONFIG_KIND_ACCOUNT and child_entry_config.get(CONFIG_ACCOUNT_ID) == account_id:
        await hass.config_entries.async_reload(child_entry.entry_id)

    if CONFIG_MAIN_AUTO_DISCOVER_COST_TRACKERS in config and config[CONFIG_MAIN_AUTO_DISCOVER_COST_TRACKERS] == True:
      discovery_manager = DiscoveryManager(hass, account_id)
      await discovery_manager.async_setup()
      hass.data[DOMAIN][account_id][DATA_DISCOVERY_MANAGER] = discovery_manager
  
  elif (kind == CONFIG_KIND_TARGET_RATE or kind == CONFIG_KIND_ROLLING_TARGET_RATE):
    ir.async_create_issue(
      hass,
      DOMAIN,
      REPAIR_TARGET_RATE_NOT_SUPPORTED,
      is_fixable=False,
      severity=ir.IssueSeverity.ERROR,
      translation_key="target_rate_not_supported",
    )
    
  elif kind == CONFIG_KIND_COST_TRACKER:
    if DOMAIN not in hass.data or account_id not in hass.data[DOMAIN] or DATA_ACCOUNT not in hass.data[DOMAIN][account_id]:
      raise ConfigEntryNotReady("Account has not been setup")
    
    now = utcnow()
    account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT]
    account_info = account_result.account if account_result is not None else None
    for point in account_info["electricity_meter_points"]:
      # We only care about points that have active agreements
      electricity_tariff = get_active_tariff(now, point["agreements"])
      if electricity_tariff is not None:
        for meter in point["meters"]:
          mpan = point["mpan"]
          serial_number = meter["serial_number"]
          previous_consumption_coordinator_key = DATA_ELECTRICITY_RATES_COORDINATOR_KEY.format(mpan, serial_number)
          if previous_consumption_coordinator_key not in hass.data[DOMAIN][account_id]:
            raise ConfigEntryNotReady(f"Electricity rates have not been setup for {mpan}/{serial_number}")

    await hass.config_entries.async_forward_entry_setups(entry, COST_TRACKER_PLATFORMS)
  
  elif kind == CONFIG_KIND_TARIFF_COMPARISON:
    if DOMAIN not in hass.data or account_id not in hass.data[DOMAIN] or DATA_ACCOUNT not in hass.data[DOMAIN][account_id]:
      raise ConfigEntryNotReady("Account has not been setup")
    
    now = utcnow()
    account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT]
    account_info = account_result.account if account_result is not None else None
    for point in account_info["electricity_meter_points"]:
      # We only care about points that have active agreements
      electricity_tariff = get_active_tariff(now, point["agreements"])
      if electricity_tariff is not None:
        for meter in point["meters"]:
          mpan = point["mpan"]
          serial_number = meter["serial_number"]
          previous_consumption_coordinator_key = DATA_PREVIOUS_CONSUMPTION_COORDINATOR_KEY.format(mpan, serial_number)
          if previous_consumption_coordinator_key not in hass.data[DOMAIN][account_id]:
            raise ConfigEntryNotReady(f"Previous electricity consumption has not been setup for {mpan}/{serial_number}")
          
    for point in account_info["gas_meter_points"]:
      # We only care about points that have active agreements
      gas_tariff = get_active_tariff(now, point["agreements"])
      if gas_tariff is not None:
        for meter in point["meters"]:
          mprn = point["mprn"]
          serial_number = meter["serial_number"]
          previous_consumption_coordinator_key = DATA_PREVIOUS_CONSUMPTION_COORDINATOR_KEY.format(mprn, serial_number)
          if previous_consumption_coordinator_key not in hass.data[DOMAIN][account_id]:
            raise ConfigEntryNotReady(f"Previous gas consumption has not been setup for {mprn}/{serial_number}")

    await hass.config_entries.async_forward_entry_setups(entry, TARIFF_COMPARISON_PLATFORMS)
  
  # The entities exist now, so anything the user had changed about them can go back on.
  async_apply_captured(hass)

  # Seeded here so the first change after a restart can be compared against something; an
  # entry with no record of its previous options is treated as having changed everything.
  hass.data.setdefault(DOMAIN, {})[DATA_LAST_OPTIONS.format(entry.entry_id)] = dict(entry.options)

  entry.async_on_unload(entry.add_update_listener(options_update_listener))

  return True

def _async_device_by_identifier(device_registry, identifier: tuple[str, str], config_entry_id: str):
  """Look up one of our devices by its identifier.

  Home Assistant 2026.9 replaced async_get_device with async_get_device_by_identifier,
  because identifiers are only unique within a config entry. The replacement does not
  exist on the oldest Home Assistant this integration supports, so prefer it when it is
  there and fall back when it is not.
  """
  getter = getattr(device_registry, "async_get_device_by_identifier", None)
  if getter is not None:
    return getter(identifier, config_entry_id)
  return device_registry.async_get_device(identifiers={identifier})


async def async_setup_dependencies(hass, entry, config):
  """Setup the coordinator and api client which will be shared by various entities"""
  account_id = config[CONFIG_ACCOUNT_ID]

  # Delete legacy issues
  ir.async_delete_issue(hass, DOMAIN, f"intelligent_manual_service_{account_id}")
  ir.async_delete_issue(hass, DOMAIN, REPAIR_UNIQUE_RATES_CHANGED_KEY.format(account_id))
  ir.async_delete_issue(hass, DOMAIN, REPAIR_ACCOUNT_NOT_FOUND.format(account_id))
  ir.async_delete_issue(hass, DOMAIN, REPAIR_INVALID_API_KEY.format(account_id))

  electricity_price_cap = None
  if (CONFIG_MAIN_PRICE_CAP_SETTINGS in config and CONFIG_MAIN_ELECTRICITY_PRICE_CAP in config[CONFIG_MAIN_PRICE_CAP_SETTINGS]):
    electricity_price_cap = config[CONFIG_MAIN_PRICE_CAP_SETTINGS][CONFIG_MAIN_ELECTRICITY_PRICE_CAP]

  gas_price_cap = None
  if (CONFIG_MAIN_PRICE_CAP_SETTINGS in config and CONFIG_MAIN_GAS_PRICE_CAP in config[CONFIG_MAIN_PRICE_CAP_SETTINGS]):
    gas_price_cap = config[CONFIG_MAIN_PRICE_CAP_SETTINGS][CONFIG_MAIN_GAS_PRICE_CAP]

  favour_direct_debit_rates = True
  if CONFIG_MAIN_FAVOUR_DIRECT_DEBIT_RATES in config:
    favour_direct_debit_rates = config[CONFIG_MAIN_FAVOUR_DIRECT_DEBIT_RATES]

  _LOGGER.info(f'electricity_price_cap: {electricity_price_cap}')
  _LOGGER.info(f'gas_price_cap: {gas_price_cap}')

  # Close any existing clients, as our new client may have changed
  await _async_close_client(hass, account_id)

  async def _async_persist_refresh_token(new_token: str):
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONFIG_MAIN_REFRESH_TOKEN: new_token})

  async def _async_on_refresh_expiry_update(expiry: datetime):
    hass.data[DOMAIN][account_id][DATA_AUTH_TOKEN_EXPIRY.format(account_id)] = expiry
    async_dispatcher_send(hass, f"edf_energy_auth_expiry_{account_id}", expiry)
    existing_ts = entry.data.get(CONFIG_MAIN_REFRESH_EXPIRES_IN)
    new_ts = int(expiry.timestamp())
    if existing_ts != new_ts:
      hass.config_entries.async_update_entry(entry, data={**entry.data, CONFIG_MAIN_REFRESH_EXPIRES_IN: new_ts})
    _async_check_auth_expiry_for_repair(hass, entry, account_id, expiry)

  # Resolve the durable credential: a stored API key if there is one, otherwise the older
  # refresh-token session. There is no read-first path to a key - EDF return liveSecretKey
  # masked, so the only way to obtain a usable one is to mint it, and minting invalidates
  # any key already issued on the account. That is the user's call, not ours.
  api_key = config.get(CONFIG_MAIN_API_KEY)
  if not api_key and config.get(CONFIG_MAIN_REFRESH_TOKEN):
    # Ask rather than act. Minting is the only way to get a usable key out of EDF and it
    # invalidates any key already issued on the account, so it is not something to do to
    # somebody at startup - another application could be using that key. The entry carries
    # on with its refresh token meanwhile, which is not a permanent arrangement: EDF expire
    # it after 7 days and never rotate it, so the repair says that too.
    ir.async_create_issue(
      hass,
      DOMAIN,
      safe_repair_key(REPAIR_API_KEY_NEEDED, account_id),
      is_fixable=True,
      severity=ir.IssueSeverity.WARNING,
      translation_key="api_key_needed",
      translation_placeholders={"account_id": account_id},
    )

  if api_key is not None:
    client = EDFEnergyApiClient(api_key=api_key, electricity_price_cap=electricity_price_cap, gas_price_cap=gas_price_cap, favour_direct_debit_rates=favour_direct_debit_rates)
  else:
    # Legacy refresh-token path - used until the repair above is confirmed and a key minted.
    stored_ts = entry.data.get(CONFIG_MAIN_REFRESH_EXPIRES_IN)
    if stored_ts:
      stored_expiry = datetime.fromtimestamp(stored_ts, tz=timezone.utc)
      hass.data[DOMAIN][account_id][DATA_AUTH_TOKEN_EXPIRY.format(account_id)] = stored_expiry
      _async_check_auth_expiry_for_repair(hass, entry, account_id, stored_expiry)
    client = EDFEnergyApiClient(config[CONFIG_MAIN_REFRESH_TOKEN], electricity_price_cap, gas_price_cap, favour_direct_debit_rates=favour_direct_debit_rates, on_token_refresh=_async_persist_refresh_token, on_refresh_expiry_update=_async_on_refresh_expiry_update)
  # Lets the client price a tariff from the account's agreement when EDF hide its product
  # from the public pricing API (see api_client/agreement_tariffs.py).
  client.set_account_id(account_id)
  hass.data[DOMAIN][account_id][DATA_CLIENT] = client

  # Delete any issues that may have been previously raised
  ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_UNIQUE_RATES_CHANGED_KEY, account_id))
  ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_ACCOUNT_NOT_FOUND, account_id))
  if api_key:
    ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_API_KEY_NEEDED, account_id))

  # API-key auth has no expiry, so clear any lingering token-expiry repair (covers
  # users who migrated via reauth rather than the silent path above).
  if api_key is not None:
    ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_AUTH_TOKEN_EXPIRING_SOON, account_id))

  try:
    ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_INVALID_API_KEY, account_id))
    account_info = await client.async_get_account(config[CONFIG_ACCOUNT_ID])
    if (account_info is None):
      raise ConfigEntryNotReady(f"Failed to retrieve account information")
    await async_save_cached_account(hass, account_id, account_info)
  except Exception as e:
    # Connection errors get the same treatment as our own ApiException: fall back to the
    # cached account if there is one, otherwise tell Home Assistant we aren't ready so it
    # retries. Letting them escape marks the entry as failed outright, which is how a
    # momentary blip during a restart used to take the whole integration out until the
    # user reloaded it themselves.
    if isinstance(e, (ApiException, *RETRYABLE_EXCEPTIONS)) == False:
      raise

    if isinstance(e, AuthenticationException):
      raise ConfigEntryAuthFailed(f"Failed to retrieve account information: {api_exception_to_string(e)}")
    else:
      account_info = await async_load_cached_account(hass, account_id)
      if (account_info is None):
        raise ConfigEntryNotReady(f"Failed to retrieve account information: {api_exception_to_string(e)}")
      else:
        _LOGGER.warning(f"Using cached account information for {account_id} during startup. This data will be updated automatically when available.")

  hass.data[DOMAIN][account_id][DATA_ACCOUNT] = AccountCoordinatorResult(utcnow(), 1, account_info)

  device_registry = dr.async_get(hass)
  now = utcnow()

  if account_info is not None and len(account_info["gas_meter_points"]) > 0:
    for point in account_info["gas_meter_points"]:
      mprn = point["mprn"]
      for meter in point["meters"]:
        serial_number = meter["serial_number"]

        tariff = get_active_tariff(now, point["agreements"])
        if tariff is None:
          gas_device = _async_device_by_identifier(device_registry, (DOMAIN, f"gas_{serial_number}_{mprn}"), entry.entry_id)
          if gas_device is not None:
            _LOGGER.debug(f'Removed gas device {serial_number}/{mprn} due to no active tariff')
            device_registry.async_remove_device(gas_device.id)

        # Remove gas meter devices which had incorrect identifier
        gas_device = _async_device_by_identifier(device_registry, (DOMAIN, f"electricity_{serial_number}_{mprn}"), entry.entry_id)
        if gas_device is not None:
          device_registry.async_remove_device(gas_device.id)

  account_debug_override = await async_get_account_debug_override(hass, account_id)
  for point in account_info["electricity_meter_points"]:
    mpan = point["mpan"]
    electricity_tariff = get_active_tariff(now, point["agreements"])

    for meter in point["meters"]:  
      serial_number = meter["serial_number"]
      
      if electricity_tariff is None:
        _LOGGER.debug(f'Removed electricity device {serial_number}/{mpan} due to no active tariff')
        electricity_device = _async_device_by_identifier(device_registry, (DOMAIN, f"electricity_{serial_number}_{mpan}"), entry.entry_id)
        if electricity_device is not None:
          device_registry.async_remove_device(electricity_device.id)

  should_mock_intelligent_data = account_debug_override.mock_intelligent_controls if account_debug_override is not None else False
  if should_mock_intelligent_data:
    # Pick the first meter if we're mocking our intelligent data
    for point in account_info["electricity_meter_points"]:
      tariff = get_active_tariff(now, point["agreements"])
      if tariff is not None:
        for meter in point["meters"]:
          break

  await async_register_intelligent_devices(hass, config, now, account_id, should_mock_intelligent_data)

  region = None
  for point in account_info["electricity_meter_points"]:
    # We only care about points that have active agreements
    electricity_tariff = get_active_tariff(now, point["agreements"])
    if electricity_tariff is not None:
      if region is None:
        tariff_parts = get_tariff_parts(electricity_tariff.code)
        region = tariff_parts.region

      for meter in point["meters"]:
        mpan = point["mpan"]
        serial_number = meter["serial_number"]
        is_export_meter = meter["is_export"]
        is_smart_meter = meter["is_smart_meter"]
        override = await async_get_meter_debug_override(hass, mpan, serial_number)
        tariff_override = override.tariff if override is not None else None
        intelligent_rate_mode = (config[CONFIG_MAIN_INTELLIGENT_SETTINGS][CONFIG_MAIN_INTELLIGENT_RATE_MODE] 
                                 if CONFIG_MAIN_INTELLIGENT_SETTINGS in config and CONFIG_MAIN_INTELLIGENT_RATE_MODE in config[CONFIG_MAIN_INTELLIGENT_SETTINGS] 
                                 else CONFIG_MAIN_INTELLIGENT_RATE_MODE_PLANNED_AND_STARTED_DISPATCHES)
        
        minimum_dispatch_duration_in_minutes = (config[CONFIG_MAIN_INTELLIGENT_SETTINGS][CONFIG_MAIN_INTELLIGENT_MINIMUM_DISPATCH_DURATION_IN_MINUTES] 
                                 if CONFIG_MAIN_INTELLIGENT_SETTINGS in config and CONFIG_MAIN_INTELLIGENT_MINIMUM_DISPATCH_DURATION_IN_MINUTES in config[CONFIG_MAIN_INTELLIGENT_SETTINGS] 
                                 else CONFIG_DEFAULT_MINIMUM_DISPATCH_DURATION_IN_MINUTES)
        await async_setup_electricity_rates_coordinator(hass,
                                                        account_id,
                                                        mpan,
                                                        serial_number,
                                                        is_smart_meter,
                                                        is_export_meter,
                                                        intelligent_rate_mode,
                                                        tariff_override,
                                                        minimum_dispatch_duration_in_minutes,
                                                        config.get(CONFIG_MAIN_MANUAL_TARIFF_RATES))

  await async_setup_account_info_coordinator(hass, account_id, entry)
  await async_setup_sunday_saver_coordinator(hass, account_id, entry)
  await async_setup_flextras_coordinator(hass, account_id, entry)
  await async_setup_billing_coordinator(hass, account_id, entry)
  await async_setup_event_free_electricity_coordinator(hass, account_id)
  await async_setup_power_perks_coordinator(hass, account_id, entry)
  await async_setup_flextras_hours_coordinator(hass, account_id, entry)
  await async_setup_free_energy_events_coordinator(hass, account_id, entry)
  await async_setup_free_electricity_sessions_coordinator(hass, account_id, entry)

  _async_register_services(hass)

  # Don't hold up setup for a database count — it runs once startup has settled
  hass.async_create_task(_async_check_free_electricity_event_history(hass, account_id))


async def _async_check_free_electricity_event_history(hass, account_id: str):
  """Offer to clear the event history left behind by the pre-18.9.8 write rate.

  Until 18.9.8 the free electricity session event entity wrote a row a minute, so an installation
  upgrading from an earlier version is carrying rows it has no use for. They'd eventually age out
  of the recorder on their own, so this is an offer rather than something we do unasked — it is
  the user's history, not our cache.
  """
  repair_key = safe_repair_key(REPAIR_FREE_ELECTRICITY_EVENT_HISTORY, account_id)

  entity_id = er.async_get(hass).async_get_entity_id(
    "event", DOMAIN, f"edf_energy_{account_id}_free_electricity_session_events"
  )
  if entity_id is None:
    # Nothing registered yet (fresh install), so there's nothing recorded to clear either
    ir.async_delete_issue(hass, DOMAIN, repair_key)
    return

  row_count = await async_count_recorded_states(hass, entity_id)
  if row_count is None:
    return

  if row_count < FREE_ELECTRICITY_EVENT_HISTORY_ROW_THRESHOLD:
    ir.async_delete_issue(hass, DOMAIN, repair_key)
    return

  _LOGGER.debug(f"{entity_id} holds {row_count} recorded states; offering to purge")
  ir.async_create_issue(
    hass,
    DOMAIN,
    repair_key,
    is_fixable=True,
    severity=ir.IssueSeverity.WARNING,
    translation_key="free_electricity_event_history",
    translation_placeholders={
      "account_id": account_id,
      "entity_id": entity_id,
      "row_count": f"{row_count:,}",
    },
    data={ "account_id": account_id, "entity_id": entity_id },
  )


def _async_check_auth_expiry_for_repair(hass, entry, account_id: str, expiry: datetime):
  days_remaining = int((expiry - now()).total_seconds() // 86400)
  repair_key = safe_repair_key(REPAIR_AUTH_TOKEN_EXPIRING_SOON, account_id)
  if days_remaining <= 2:
    ir.async_create_issue(
      hass,
      DOMAIN,
      repair_key,
      is_fixable=False,
      severity=ir.IssueSeverity.ERROR,
      translation_key="auth_token_expiring_soon",
      translation_placeholders={
        "account_id": account_id,
        "days": str(max(0, days_remaining)),
        "expiry_date": expiry.strftime("%Y-%m-%d"),
      },
    )
    entry.async_start_reauth(hass)
  else:
    ir.async_delete_issue(hass, DOMAIN, repair_key)


def _as_utc_datetime(value: datetime) -> datetime:
  """A service datetime as UTC; a value without a timezone is Home Assistant's local time."""
  if value.tzinfo is None:
    value = value.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
  return dt_util.as_utc(value)


def _async_register_services(hass):
  """Register integration services (idempotent — safe to call per account entry)."""
  import voluptuous as vol
  from homeassistant.helpers import config_validation as cv

  if hass.services.has_service(DOMAIN, SERVICE_JOIN_SUNDAY_SAVER):
    return

  # Each of these is registered twice: under this domain, and under the one the integration
  # used to live in. An action name is not covered by the entity_id trick that carries
  # everything else across, so an automation calling edf_energy.register_power_perks_session
  # would otherwise simply stop. The aliases are deprecated and meant to come out a couple
  # of releases after 21.0.0.
  #
  # The entity actions are aliased too, but not here: they are registered by their platform
  # and go through utils/entity_services.py, which registers each one under both domains.
  aliased = []

  def register(name, handler, **kwargs):
    hass.services.async_register(DOMAIN, name, handler, **kwargs)
    aliased.append((name, handler, kwargs))

  # ARCHIVED — World Cup 2026 ended 2026-07-19. Service disabled.
  # Restore the block below when a new football tournament begins.
  #
  # async def _handle_set_football_free_electricity(call):
  #   enabled = call.data.get("enabled", False)
  #   account_id = call.data.get("account_id")
  #   for entry in hass.config_entries.async_entries(DOMAIN):
  #     if account_id is not None and entry.data.get(CONFIG_ACCOUNT_ID) != account_id:
  #       continue
  #     if entry.data.get("kind") != "account":
  #       continue
  #     hass.config_entries.async_update_entry(
  #       entry, options={**entry.options, CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY: enabled}
  #     )
  #     coordinator = hass.data.get(DOMAIN, {}).get(entry.data.get(CONFIG_ACCOUNT_ID), {}).get(
  #       DATA_FREE_ELECTRICITY_SESSIONS_COORDINATOR.format(entry.data.get(CONFIG_ACCOUNT_ID))
  #     )
  #     if coordinator is not None:
  #       await coordinator.async_request_refresh()
  #
  # hass.services.async_register(
  #   DOMAIN,
  #   SERVICE_SET_FOOTBALL_FREE_ELECTRICITY,
  #   _handle_set_football_free_electricity,
  #   schema=vol.Schema({
  #     vol.Required("enabled"): bool,
  #     vol.Optional("account_id"): cv.string,
  #   }),
  # )

  async def _handle_join_sunday_saver(call):
    account_id = call.data.get("account_id")
    for entry in hass.config_entries.async_entries(DOMAIN):
      if account_id is not None and entry.data.get(CONFIG_ACCOUNT_ID) != account_id:
        continue
      if entry.data.get(CONFIG_KIND) != CONFIG_KIND_ACCOUNT:
        continue
      entry_account_id = entry.data.get(CONFIG_ACCOUNT_ID)
      client: EDFEnergyApiClient = hass.data.get(DOMAIN, {}).get(entry_account_id, {}).get(DATA_CLIENT)
      if client is None:
        continue
      success, _ = await client.async_join_sunday_saver(entry_account_id)
      if success:
        coordinator = hass.data.get(DOMAIN, {}).get(entry_account_id, {}).get(
          DATA_SUNDAY_SAVER_COORDINATOR.format(entry_account_id)
        )
        if coordinator is not None:
          await coordinator.async_request_refresh()

  register(
    SERVICE_JOIN_SUNDAY_SAVER,
    _handle_join_sunday_saver,
    schema=vol.Schema({
      vol.Optional("account_id"): cv.string,
    }),
  )

  async def _handle_claim_flextras_bonus_hours(call):
    account_id = call.data.get("account_id")
    for entry in hass.config_entries.async_entries(DOMAIN):
      if account_id is not None and entry.data.get(CONFIG_ACCOUNT_ID) != account_id:
        continue
      if entry.data.get(CONFIG_KIND) != CONFIG_KIND_ACCOUNT:
        continue
      entry_account_id = entry.data.get(CONFIG_ACCOUNT_ID)
      client: EDFEnergyApiClient = hass.data.get(DOMAIN, {}).get(entry_account_id, {}).get(DATA_CLIENT)
      if client is None:
        continue
      property_id = get_property_id(hass, entry_account_id)
      if property_id is None:
        _LOGGER.warning(
          "Cannot claim Flextras bonus hours for %s: no property id available", entry_account_id
        )
        continue
      result = await client.async_claim_flextras_bonus_hours(entry_account_id, property_id)
      if result is not None:
        coordinator = hass.data.get(DOMAIN, {}).get(entry_account_id, {}).get(
          DATA_FLEXTRAS_COORDINATOR.format(entry_account_id)
        )
        if coordinator is not None:
          await coordinator.async_request_refresh()

  register(
    SERVICE_CLAIM_FLEXTRAS_BONUS_HOURS,
    _handle_claim_flextras_bonus_hours,
    schema=vol.Schema({
      vol.Optional("account_id"): cv.string,
    }),
  )

  async def _handle_register_power_perks(call):
    account_id = call.data.get("account_id")
    for entry in hass.config_entries.async_entries(DOMAIN):
      if account_id is not None and entry.data.get(CONFIG_ACCOUNT_ID) != account_id:
        continue
      if entry.data.get(CONFIG_KIND) != CONFIG_KIND_ACCOUNT:
        continue
      entry_account_id = entry.data.get(CONFIG_ACCOUNT_ID)
      client: EDFEnergyApiClient = hass.data.get(DOMAIN, {}).get(entry_account_id, {}).get(DATA_CLIENT)
      if client is None:
        continue
      result = await client.async_register_power_perks(entry_account_id)
      if result is not None:
        coordinator = hass.data.get(DOMAIN, {}).get(entry_account_id, {}).get(
          DATA_FLEXTRAS_COORDINATOR.format(entry_account_id)
        )
        if coordinator is not None:
          await coordinator.async_request_refresh()

  register(
    SERVICE_REGISTER_POWER_PERKS,
    _handle_register_power_perks,
    schema=vol.Schema({
      vol.Optional("account_id"): cv.string,
    }),
  )

  async def _handle_join_flextras(call):
    account_id = call.data.get("account_id")
    for entry in hass.config_entries.async_entries(DOMAIN):
      if account_id is not None and entry.data.get(CONFIG_ACCOUNT_ID) != account_id:
        continue
      if entry.data.get(CONFIG_KIND) != CONFIG_KIND_ACCOUNT:
        continue
      entry_account_id = entry.data.get(CONFIG_ACCOUNT_ID)
      client: EDFEnergyApiClient = hass.data.get(DOMAIN, {}).get(entry_account_id, {}).get(DATA_CLIENT)
      if client is None:
        continue
      result = await client.async_register_flextras(entry_account_id)
      if result is not None:
        coordinator = hass.data.get(DOMAIN, {}).get(entry_account_id, {}).get(
          DATA_FLEXTRAS_COORDINATOR.format(entry_account_id)
        )
        if coordinator is not None:
          await coordinator.async_request_refresh()

  register(
    SERVICE_JOIN_FLEXTRAS,
    _handle_join_flextras,
    schema=vol.Schema({
      vol.Optional("account_id"): cv.string,
    }),
  )

  def _first_flextras_account(account_id):
    """The account to book against, defaulting to the only one if there is just one."""
    candidates = [
      entry.data.get(CONFIG_ACCOUNT_ID)
      for entry in hass.config_entries.async_entries(DOMAIN)
      if entry.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT
      and (account_id is None or entry.data.get(CONFIG_ACCOUNT_ID) == account_id)
    ]
    if not candidates:
      raise ServiceValidationError(f"No EDF account found for '{account_id}'")
    if account_id is None and len(candidates) > 1:
      raise ServiceValidationError(
        "More than one EDF account is set up, so account_id is required"
      )
    return candidates[0]

  async def _handle_book_flextras_hours(call):
    """Book or move free hours.

    Unlike the other services this one is deliberately not applied to every account: it
    spends a finite entitlement, so an omitted account id with several accounts set up is
    an error rather than something to guess at.
    """
    account_id = _first_flextras_account(call.data.get("account_id"))
    try:
      result = await async_book_flextras_hours(
        hass, account_id, call.data["hours"], call.data.get("mode", "add")
      )
    except (ValueError, ApiException) as err:
      raise ServiceValidationError(str(err)) from err
    return {
      "hours_booked": result.get("hours_booked"),
      "remaining_hours": result.get("remaining_hours"),
    }

  register(
    SERVICE_BOOK_FLEXTRAS_HOURS,
    _handle_book_flextras_hours,
    schema=vol.Schema({
      vol.Optional("account_id"): cv.string,
      vol.Required("hours"): vol.All(cv.ensure_list, [cv.string]),
      vol.Optional("mode", default="add"): vol.In(["add", "replace", "remove"]),
    }),
    supports_response=SupportsResponse.OPTIONAL,
  )

  async def _handle_cancel_flextras_hours(call):
    """Give back booked hours - all of them unless particular ones are named."""
    account_id = _first_flextras_account(call.data.get("account_id"))
    hours = call.data.get("hours")
    try:
      result = await async_book_flextras_hours(
        hass, account_id, hours or [], "remove" if hours else "replace"
      )
    except (ValueError, ApiException) as err:
      raise ServiceValidationError(str(err)) from err
    return {
      "hours_booked": result.get("hours_booked"),
      "remaining_hours": result.get("remaining_hours"),
    }

  register(
    SERVICE_CANCEL_FLEXTRAS_HOURS,
    _handle_cancel_flextras_hours,
    schema=vol.Schema({
      vol.Optional("account_id"): cv.string,
      vol.Optional("hours"): vol.All(cv.ensure_list, [cv.string]),
    }),
    supports_response=SupportsResponse.OPTIONAL,
  )

  async def _handle_book_free_energy_event(call):
    """Book or move the slot for a free energy event such as the Christmas free hours.

    Like the Flextras booking, this is never applied to every account: it changes a real
    booking, so with several accounts set up an omitted account id is an error.
    """
    account_id = _first_flextras_account(call.data.get("account_id"))
    try:
      result = await async_book_free_energy_event(
        hass, account_id,
        call.data.get("event_id"), call.data.get("slot_id"),
        call.data.get("date"), call.data.get("start_time"),
      )
    except (ValueError, ApiException) as err:
      raise ServiceValidationError(str(err)) from err
    return {"event_id": result.get("event_id"), "slot_id": result.get("slot_id")}

  register(
    SERVICE_BOOK_FREE_ENERGY_EVENT,
    _handle_book_free_energy_event,
    schema=vol.Schema({
      vol.Optional("account_id"): cv.string,
      vol.Optional("event_id"): cv.string,
      vol.Optional("slot_id"): cv.string,
      vol.Optional("date"): cv.string,
      vol.Optional("start_time"): cv.string,
    }),
    supports_response=SupportsResponse.OPTIONAL,
  )

  async def _handle_register_power_perks_session(call):
    """Register a Power Perks free electricity session by hand.

    For a text the relay could not parse, or for anyone not using the relay at all. The
    session goes into the same feed as the relayed ones, so the calendar, sensors and
    events all pick it up. Times without a timezone are taken as Home Assistant's local time.
    """
    account_id = call.data.get("account_id")
    start = _as_utc_datetime(call.data["start"])
    end = _as_utc_datetime(call.data["end"])
    if end <= start:
      raise vol.Invalid("end must be after start")
    if end - start > timedelta(hours=24):
      raise vol.Invalid("a session cannot be longer than 24 hours")

    for entry in hass.config_entries.async_entries(DOMAIN):
      if account_id is not None and entry.data.get(CONFIG_ACCOUNT_ID) != account_id:
        continue
      if entry.data.get(CONFIG_KIND) != CONFIG_KIND_ACCOUNT:
        continue
      entry_account_id = entry.data.get(CONFIG_ACCOUNT_ID)
      account_data = hass.data.get(DOMAIN, {}).get(entry_account_id)
      if account_data is None:
        continue
      session = await async_register_manual_session(hass, entry_account_id, start, end)
      _LOGGER.info("Registered Power Perks session %s for %s", session.code, entry_account_id)
      for coordinator_key in (
        DATA_POWER_PERKS_COORDINATOR.format(entry_account_id),
        DATA_FREE_ELECTRICITY_SESSIONS_COORDINATOR.format(entry_account_id),
      ):
        coordinator = account_data.get(coordinator_key)
        if coordinator is not None:
          await coordinator.async_request_refresh()

  register(
    SERVICE_REGISTER_POWER_PERKS_SESSION,
    _handle_register_power_perks_session,
    schema=vol.Schema({
      vol.Required("start"): cv.datetime,
      vol.Required("end"): cv.datetime,
      vol.Optional("account_id"): cv.string,
    }),
  )

  async def _handle_purge_free_electricity_event_history(call):
    """Clear the recorder history for the free electricity session event entities.

    Before 18.9.8 these entities wrote a row every minute, so an installation that has been
    running a while carries a lot of dead rows. Fixing the write rate stops it getting worse but
    doesn't remove what's already there - the nightly recorder purge would, but only once the
    rows age past the configured retention. This clears them now.
    """
    account_id = call.data.get("account_id")
    repack = call.data.get("repack", False)

    entity_registry = er.async_get(hass)
    entity_ids = []
    for entry in hass.config_entries.async_entries(DOMAIN):
      if entry.data.get(CONFIG_KIND) != CONFIG_KIND_ACCOUNT:
        continue
      entry_account_id = entry.data.get(CONFIG_ACCOUNT_ID)
      if account_id is not None and entry_account_id != account_id:
        continue
      entity_id = entity_registry.async_get_entity_id(
        "event", DOMAIN, f"edf_energy_{entry_account_id}_free_electricity_session_events"
      )
      if entity_id is not None:
        entity_ids.append(entity_id)

    if len(entity_ids) < 1:
      _LOGGER.warning("No free electricity session event entities found to purge")
      return

    _LOGGER.info(f"Purging recorder history for {', '.join(entity_ids)}")
    await hass.services.async_call(
      "recorder",
      "purge_entities",
      { "entity_id": entity_ids, "keep_days": 0 },
      blocking=True,
    )

    # purge_entities only deletes rows. On SQLite the pages are freed for reuse but the file
    # itself stays the same size, so reclaiming disk needs a repack (a VACUUM). That rewrites the
    # whole database, so it's opt in.
    if repack:
      _LOGGER.info("Repacking the recorder database to reclaim disk space - this may take a while")
      await hass.services.async_call("recorder", "purge", { "repack": True }, blocking=True)

  register(
    SERVICE_PURGE_FREE_ELECTRICITY_EVENT_HISTORY,
    _handle_purge_free_electricity_event_history,
    schema=vol.Schema({
      vol.Optional("account_id"): cv.string,
      vol.Optional("repack", default=False): cv.boolean,
    }),
  )

  async def _handle_repair_meter_exchange_statistics(call):
    """Take a meter's statistics back to the days it was fitted (issue #62).

    Reports only unless confirm is set, since what it writes cannot be undone short of
    restoring the database.
    """
    mpan = call.data.get("mpan")
    mprn = call.data.get("mprn")
    if (mpan is None) == (mprn is None):
      raise ServiceValidationError("Give either mpan or mprn, not both")

    if accounts_shared_with_other_integration(hass):
      raise ServiceValidationError(
        f"Another integration on {PREDECESSOR_DOMAIN} writes these same statistics, so they can't be changed from here"
      )

    account_infos = []
    for entry in hass.config_entries.async_entries(DOMAIN):
      if entry.data.get(CONFIG_KIND) != CONFIG_KIND_ACCOUNT:
        continue
      account_result = hass.data.get(DOMAIN, {}).get(entry.data.get(CONFIG_ACCOUNT_ID), {}).get(DATA_ACCOUNT)
      if account_result is not None and account_result.account is not None:
        account_infos.append(account_result.account)

    try:
      return await async_repair_meter_statistics(
        hass, account_infos, call.data["serial_number"], mpan or mprn,
        first_day=call.data.get("first_day"), last_day=call.data.get("last_day"),
        confirm=call.data.get("confirm", False),
      )
    except MeterWindowError as err:
      raise ServiceValidationError(str(err)) from err

  register(
    SERVICE_REPAIR_METER_EXCHANGE_STATISTICS,
    _handle_repair_meter_exchange_statistics,
    schema=vol.Schema({
      vol.Required("serial_number"): cv.string,
      vol.Optional("mpan"): cv.string,
      vol.Optional("mprn"): cv.string,
      vol.Optional("first_day"): cv.date,
      vol.Optional("last_day"): cv.date,
      vol.Optional("confirm", default=False): cv.boolean,
    }),
    supports_response=SupportsResponse.OPTIONAL,
  )

  # The old domain may belong to another EDF integration now, and its action names are its
  # own business, so the aliases only go on while nothing else has a claim on it.
  if not old_domain_is_ours_or_gone(hass, known_folder(hass)):
    return

  for name, handler, kwargs in aliased:
    if not hass.services.has_service(PREDECESSOR_DOMAIN, name):
      hass.services.async_register(PREDECESSOR_DOMAIN, name, handler, **kwargs)
    describe_alias(hass, name)


# Options that only change what the panel draws. Nothing in the backend reads these, so
# changing one does not need the entry rebuilt - and must not, now that the panel can
# toggle one of them: a reload drops every entity for a moment, which is a heavy price for
# a switch somebody is flicking to look at a layout.
DISPLAY_ONLY_OPTIONS = frozenset({
  CONFIG_MAIN_SHOW_ACCOUNT_TAB, CONFIG_MAIN_DEFAULT_TAB, CONFIG_MAIN_REFERRAL_WRITE_OFFS,
})
DATA_LAST_OPTIONS = "LAST_OPTIONS_{}"


def _changed_options(hass, entry):
  """Which option keys differ from the ones last seen for this entry.

  Home Assistant hands the listener the entry as it now is and not as it was, so the
  previous options are kept alongside it. Returns None for an entry with no record, which
  means "no idea" rather than "nothing changed" - the caller reloads in that case, because
  skipping a reload we cannot justify is the more expensive mistake.
  """
  key = DATA_LAST_OPTIONS.format(entry.entry_id)
  previous = hass.data.get(DOMAIN, {}).get(key)
  current = dict(entry.options)
  hass.data.setdefault(DOMAIN, {})[key] = current

  if previous is None:
    return None
  return {k for k in set(previous) | set(current) if previous.get(k) != current.get(k)}


async def options_update_listener(hass, entry):
  """Handle options update."""
  changed = _changed_options(hass, entry)
  if changed is not None and changed and changed <= DISPLAY_ONLY_OPTIONS:
    # Only the panel's own display options moved. The panel asks for these over the
    # websocket every time it renders, so it picks the change up without a reload.
    _LOGGER.debug("Only display options changed (%s); not reloading", ", ".join(sorted(changed)))
    return

  await hass.config_entries.async_reload(entry.entry_id)

  if get_config_kind(dict(entry.data)) == CONFIG_KIND_ACCOUNT:
    account_id = entry.data[CONFIG_ACCOUNT_ID]

    # If the main account has been reloaded, then reload all other entries to make sure they're referencing
    # the correct references (e.g. rate coordinators)
    child_entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    for child_entry in child_entries:
      child_entry_config = dict(child_entry.data)

      # Never read the kind by key here. An entry that reached the current config version
      # without one does not get it from the migration, and reading it by key used to take
      # the whole account down with a KeyError, leaving it on "Failed to set up" with none
      # of its devices created. Record the kind on the entry while we are here, so the
      # entry stops being a trap for everything else that walks the list.
      child_kind = async_ensure_config_kind(hass, child_entry)

      if child_kind != CONFIG_KIND_ACCOUNT and child_entry_config.get(CONFIG_ACCOUNT_ID) == account_id:
        await hass.config_entries.async_reload(child_entry.entry_id)

async def async_unload_entry(hass, entry):
    """Unload a config entry."""

    unload_ok = False
    kind = get_config_kind(dict(entry.data))

    if kind == CONFIG_KIND_ACCOUNT:
      unload_ok = await hass.config_entries.async_unload_platforms(entry, ACCOUNT_PLATFORMS)
      if unload_ok:
        account_id = entry.data[CONFIG_ACCOUNT_ID]
        await _async_close_client(hass, account_id)
        hass.data[DOMAIN].pop(account_id)

    elif kind == CONFIG_KIND_TARIFF_COMPARISON:
      unload_ok = await hass.config_entries.async_unload_platforms(entry, TARIFF_COMPARISON_PLATFORMS)
    
    elif kind == CONFIG_KIND_COST_TRACKER:
      unload_ok = await hass.config_entries.async_unload_platforms(entry, COST_TRACKER_PLATFORMS)

    return unload_ok

def setup(hass, config):
  """Set up is called when Home Assistant is loading our component."""

  def purge_invalid_external_statistic_ids(call):
    """Handle the service call."""

    account_id = None
    for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False):
      # Skipping an entry without a kind meant no account was found at all, and the
      # service raised rather than doing the thing it was asked to do.
      if get_config_kind(dict(entry.data)) == CONFIG_KIND_ACCOUNT and CONFIG_ACCOUNT_ID in entry.data:
        account_id = entry.data[CONFIG_ACCOUNT_ID]

    if account_id is None:
      raise Exception("Failed to find account id")
      
    account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT]
    account_info = account_result.account if account_result is not None else None
    
    if account_id in accounts_shared_with_other_integration(hass):
      # The ids this would clear are the other integration's too, on this account.
      _LOGGER.warning("Not purging statistics for %s: another integration on %s writes the same ones",
                      account_id, PREDECESSOR_DOMAIN)
      return

    external_statistic_ids_to_remove = get_statistic_ids_to_remove(utcnow(), account_info)

    if len(external_statistic_ids_to_remove) > 0:
      get_instance(hass).async_clear_statistics(external_statistic_ids_to_remove)
      _LOGGER.debug(f'Removing the following external statistics: {external_statistic_ids_to_remove}')

  hass.services.register(DOMAIN, "purge_invalid_external_statistic_ids", purge_invalid_external_statistic_ids)

  # Return boolean to indicate that initialization was successful.
  return True

async def async_register_intelligent_devices(hass, config: dict, now: datetime, account_id: str, should_mock_intelligent_data: bool):
  intelligent_manual_service_enabled = True
  intelligent_devices = []
  client: EDFEnergyApiClient = hass.data[DOMAIN][account_id][DATA_CLIENT]

  if should_mock_intelligent_data:
    # Load from cache to make sure everything works as intended
    intelligent_devices = await async_load_cached_intelligent_devices(hass, account_id)
    if intelligent_devices is None or len(intelligent_devices) < 1:
      intelligent_devices = mock_intelligent_devices()
  else:
    try:
      intelligent_devices = await client.async_get_intelligent_devices(account_id)
    except Exception as e:
      if isinstance(e, ApiException) == False:
        _LOGGER.error(f"Unexpected error fetching intelligent devices for {account_id}: {e}")

      intelligent_devices = await async_load_cached_intelligent_devices(hass, account_id)
      if (intelligent_devices is not None):
        _LOGGER.warning(f"Using cached intelligent device information for {account_id} during startup. This data will be updated automatically when available.")

  # Ensure intelligent_devices is always a list so downstream code can iterate safely
  if intelligent_devices is None:
    intelligent_devices = []

  hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DEVICES] = IntelligentDeviceCoordinatorResult(now, 1, intelligent_devices)
  hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES] = dict()

  if (CONFIG_MAIN_INTELLIGENT_SETTINGS not in config or
      CONFIG_MAIN_INTELLIGENT_MANUAL_DISPATCHES not in config[CONFIG_MAIN_INTELLIGENT_SETTINGS] or
      config[CONFIG_MAIN_INTELLIGENT_SETTINGS][CONFIG_MAIN_INTELLIGENT_MANUAL_DISPATCHES] == False):
    intelligent_manual_service_enabled = False

  # The number selector hands this back as a float, so normalise it before it reaches timedelta
  dispatch_history_retention_in_days = int(config[CONFIG_MAIN_INTELLIGENT_SETTINGS][CONFIG_MAIN_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS]
                                           if CONFIG_MAIN_INTELLIGENT_SETTINGS in config and CONFIG_MAIN_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS in config[CONFIG_MAIN_INTELLIGENT_SETTINGS]
                                           else CONFIG_DEFAULT_INTELLIGENT_DISPATCH_HISTORY_RETENTION_IN_DAYS)

  await async_save_cached_intelligent_devices(hass, account_id, intelligent_devices)

  for intelligent_device in intelligent_devices:
    cached_dispatches = await async_load_cached_intelligent_dispatches(hass, account_id, intelligent_device.id)
    intelligent_dispatches_history = await async_load_cached_intelligent_dispatches_history(hass, intelligent_device.id)
    
    if cached_dispatches is not None:
      hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES][intelligent_device.id] = IntelligentDispatchesCoordinatorResult(
        now - timedelta(hours=1),
        1,
        cached_dispatches,
        intelligent_dispatches_history,
        0,
        now - timedelta(hours=1)
      )
    else:
      hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES][intelligent_device.id] = None

    intelligent_features = get_intelligent_features(intelligent_device.provider)  if intelligent_device is not None else None
    if intelligent_features is not None:
      # Delete legacy issue
      ir.async_delete_issue(hass, DOMAIN, REPAIR_UNKNOWN_INTELLIGENT_PROVIDER.format(intelligent_device.provider))
      if intelligent_features.is_default_features == True:
        ir.async_create_issue(
          hass,
          DOMAIN,
          REPAIR_UNKNOWN_INTELLIGENT_PROVIDER.format(intelligent_device.provider),
          is_fixable=False,
          severity=ir.IssueSeverity.WARNING,
          translation_key="unknown_intelligent_provider",
          translation_placeholders={ "account_id": account_id, "provider": intelligent_device.provider },
        )

      intelligent_repair_key = safe_repair_key("intelligent_manual_service_{}", account_id)
      if intelligent_features.planned_dispatches_supported and intelligent_manual_service_enabled == False:
        ir.async_create_issue(
          hass,
          DOMAIN,
          intelligent_repair_key,
          is_fixable=False,
          severity=ir.IssueSeverity.WARNING,
          translation_key="intelligent_manual_service",
          translation_placeholders={ "account_id": account_id, "polling_time": REFRESH_RATE_IN_MINUTES_INTELLIGENT },
          learn_more_url="https://stevekirtley.github.io/HomeAssistant-EDFEnergy/repairs/intelligent_manual_service/",
        )
      else:
        ir.async_delete_issue(hass, DOMAIN, intelligent_repair_key)

        # Need to set initial data otherwise our rates won't update properly until an initial result has been requested
        if hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES][intelligent_device.id] is None:
          hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES][intelligent_device.id] = IntelligentDispatchesCoordinatorResult(
            now - timedelta(hours=1),
            1,
            IntelligentDispatches(None, [], []),
            IntelligentDispatchesHistory([]),
            0,
            now - timedelta(hours=1)
          )

    await async_setup_intelligent_dispatches_coordinator(
      hass,
      account_id,
      intelligent_device.id,
      should_mock_intelligent_data,
      intelligent_manual_service_enabled,
      intelligent_features.planned_dispatches_supported if intelligent_features is not None else True,
      dispatch_history_retention_in_days
    )

    await async_setup_intelligent_settings_coordinator(hass, account_id, intelligent_device.id, should_mock_intelligent_data)
    
    await async_setup_intelligent_devices_coordinator(hass, account_id, intelligent_devices, should_mock_intelligent_data)