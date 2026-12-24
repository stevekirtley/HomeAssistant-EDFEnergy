import logging
from datetime import datetime, timedelta
from typing import Callable, Any

from homeassistant.util.dt import now, as_local
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from ..const import (
  CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY,
  COORDINATOR_REFRESH_IN_SECONDS,
  DATA_CLIENT,
  DATA_EVENT_FREE_ELECTRICITY,
  DATA_FOOTBALL_ENROLLMENT,
  DATA_FREE_ELECTRICITY_SESSIONS,
  DATA_FREE_ELECTRICITY_SESSIONS_COORDINATOR,
  DATA_FREE_ELECTRICITY_SESSIONS_HISTORY,
  DATA_FLEXTRAS,
  DATA_FLEXTRAS_HOURS,
  DATA_FLEXTRAS_HOURS_COORDINATOR,
  DATA_FREE_ENERGY_EVENTS,
  DATA_FREE_ENERGY_EVENTS_COORDINATOR,
  DATA_POWER_PERKS,
  DATA_POWER_PERKS_COORDINATOR,
  DATA_SUNDAY_SAVER,
  DOMAIN,
  EVENT_ALL_FREE_ELECTRICITY_SESSIONS,
  EVENT_NEW_FREE_ELECTRICITY_SESSION,
  REFRESH_RATE_IN_MINUTES_FREE_ELECTRICITY_SESSIONS,
)
from . import BaseCoordinatorResult
from .sunday_saver import SundaySaverCoordinatorResult
from .event_free_electricity import EventFreeElectricityCoordinatorResult
from .power_perks import PowerPerksCoordinatorResult
from .flextras_hours import FlextrasHoursCoordinatorResult
from .free_energy_events import FreeEnergyEventsCoordinatorResult, booked_codes
from ..api_client.free_electricity_sessions import FreeElectricitySession
from ..api_client import EDFEnergyApiClient
from ..storage.free_electricity_sessions_history import (
  merge_free_electricity_sessions,
  session_to_window,
  async_load_cached_free_electricity_sessions_history,
  async_save_cached_free_electricity_sessions_history,
)

_LOGGER = logging.getLogger(__name__)

# Free electricity sessions reach EDF customers through several independent channels:
#   - "sunday_saver": EDF's own Sunday Saver promotion (fetched from EDF's API).
#     Always included — EDF's API only returns data for enrolled accounts.
#   - "football": free windows tied to England/Scotland World Cup matches, derived from
#     an external schedule. Requires user opt-in because EDF does not confirm these
#     via their API — we infer them from the public match schedule.
#   - "flextras_hours": free hours the customer booked in the Flextras app, which they can
#     move or hand back until the Thursday before, so they are retracted as well as added.
#   - "free_energy_event": a one-off block such as the Christmas 2026 eight free hours, booked
#     into one of EDF's fixed slots. Movable until EDF's deadline, so retracted as well as added.
#     EDF stop listing the event after that deadline, which is not a cancellation, so the slot
#     is kept (see booked_codes).
#   - "power_perks": Flextras Power Perks sessions. EDF announce these by SMS only, so they
#     come from a relay that parses the text (see coordinators/power_perks.py), plus any
#     registered by hand with the register_power_perks_session action. Gated on the account
#     actually being signed up to Power Perks - see _normalise_power_perks.
# Adding a future source is a one-line change: write a normaliser and append to _ALWAYS_ON_PROVIDERS
# (for EDF-confirmed sources) or wire it with a separate opt-in flag.


def _normalise_sunday_saver(result: SundaySaverCoordinatorResult | None) -> list[FreeElectricitySession]:
  if result is None or not result.has_event or result.start is None or result.end is None:
    return []
  code = f"sunday_saver_{result.start.strftime('%Y%m%d')}"
  return [FreeElectricitySession(code, result.start, result.end, "sunday_saver")]


def _normalise_football(result: EventFreeElectricityCoordinatorResult | None) -> list[FreeElectricitySession]:
  if result is None or not result.has_event or result.start is None or result.end is None:
    return []
  code = f"football_{result.start.strftime('%Y%m%d%H%M')}"
  sessions = [FreeElectricitySession(code, result.start, result.end, "football")]
  if result.et_start is not None and result.et_end is not None:
    et_code = f"football_et_{result.et_start.strftime('%Y%m%d%H%M')}"
    sessions.append(FreeElectricitySession(et_code, result.et_start, result.et_end, "football_et"))
  return sessions


def _normalise_flextras_hours(result: FlextrasHoursCoordinatorResult | None) -> list[FreeElectricitySession]:
  if result is None:
    return []
  return list(result.sessions)


def _normalise_free_energy_events(result: FreeEnergyEventsCoordinatorResult | None) -> list[FreeElectricitySession]:
  if result is None:
    return []
  return list(result.sessions)


def _power_perks_subscribed(hass, account_id: str) -> bool | None:
  """Whether EDF say this account is signed up to Power Perks.

  None means we do not know yet. `registered` is left at None until a call to EDF has actually
  come back - a 404 sets it False, a success sets it from the registration date - so it is the
  one field that separates "no answer yet" from "answered, and they are not in the scheme".
  A refresh that fails carries the previous answer forward, so a blip reads as the last known
  state rather than as unknown.
  """
  result = hass.data[DOMAIN][account_id].get(DATA_FLEXTRAS.format(account_id))
  if result is None or getattr(result, "registered", None) is None:
    return None
  return getattr(result, "power_perks_signup_date", None) is not None


def _normalise_power_perks(
  result: PowerPerksCoordinatorResult | None,
  subscribed: bool | None = None,
) -> list[FreeElectricitySession]:
  """Power Perks sessions that apply to this account.

  The relay publishes every session nationally, because EDF announce them by text to everyone
  in the scheme at once. An account that is not in the scheme never gets them - somebody on
  Weekend Saver instead, or on a FreePhase tariff, which rules Power Perks out - and handing
  those windows to the calendar told their battery to charge for free power that was never
  coming.

  Only the relay feed is gated. A session registered by hand with register_power_perks_session
  is a deliberate act on this instance and is kept either way.

  `subscribed` is None when EDF have not answered yet, which keeps the feed: dropping a real
  window from a subscriber over a transient failure would quietly stop a battery charging.
  """
  if result is None:
    return []
  if subscribed is False:
    return list(result.manual_sessions)
  return list(result.all_sessions)


# Sources whose sessions can be taken away again before they start: EDF can cancel a Power
# Perks event, and a customer can move or hand back the Flextras hours they booked.
_RETRACTABLE_SOURCES = ("power_perks", "flextras_hours", "free_energy_event")


def _retract_withdrawn_sessions(
  history: list[FreeElectricitySession],
  states: list[tuple[str, bool, set[str]]],
  current: datetime,
) -> list[FreeElectricitySession]:
  """Drop sessions a source no longer offers, provided they have not started.

  History normally only grows, so a finished session stays in the day's feed until the day
  rolls over. But a session that has not begun must follow its source, or a window the
  customer has cancelled would go on driving a battery all day. Only sources that answered
  this tick are considered, so an outage never deletes anything, and a session already
  under way is always kept.
  """
  reachable = {source: published for source, available, published in states if available}
  return [
    s for s in history
    if s.source not in _RETRACTABLE_SOURCES
    or s.source not in reachable
    or s.start <= current
    or s.code in reachable[s.source]
  ]


# EDF's API only returns these for the accounts they apply to, so there is nothing to gate on.
_ALWAYS_ON_PROVIDERS: list[tuple[str, Callable[[Any], list[FreeElectricitySession]]]] = [
  (DATA_SUNDAY_SAVER, _normalise_sunday_saver),
  (DATA_FLEXTRAS_HOURS, _normalise_flextras_hours),
  (DATA_FREE_ENERGY_EVENTS, _normalise_free_energy_events),
]

# ARCHIVED — World Cup 2026 ended 2026-07-19. Football provider is dormant.
# _normalise_football is kept so historic football_* session codes remain parseable.
# Re-enable by restoring the entry below when a new football tournament begins.
_OPT_IN_PROVIDERS: list[tuple[str, Callable[[Any], list[FreeElectricitySession]], str]] = [
  # (data_key_template, normaliser, config_key)
  # (DATA_EVENT_FREE_ELECTRICITY, _normalise_football, CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY),
]


def _merge_sessions(sessions: list[FreeElectricitySession]) -> list[FreeElectricitySession]:
  """Sort sessions by start and drop exact duplicates (same start AND end).

  Overlapping sessions from different sources are both retained — Predbat treats the union
  as zero rate, so overlaps are harmless, but identical windows must not be double-counted.
  """
  ordered = sorted(sessions, key=lambda s: s.start)
  merged: list[FreeElectricitySession] = []
  for session in ordered:
    if not any(e.start == session.start and e.end == session.end for e in merged):
      merged.append(session)
  return merged


def _todays_sessions(history: list[FreeElectricitySession], current: datetime) -> list[FreeElectricitySession]:
  """The slice of persisted history to republish to the events feed: today onwards.

  The football provider stops returning a match the moment its window closes (group stage:
  kickoff + 2h), and Sunday Saver drops out once its event ends. Publishing only what the
  providers currently report empties the `events` list as soon as a session finishes, and
  consumers that rebuild the whole day's rate curve every cycle - notably Predbat via
  `octopus_free_session` -> `cost_today` - then retroactively re-price everything imported
  during the free window at the standard rate. Serving today's sessions from the persisted
  history keeps them visible until the local day rolls over (matching upstream Octopus, which
  publishes the API's session list as-is) and survives a restart mid-day.
  """
  start_of_today = current.replace(hour=0, minute=0, second=0, microsecond=0)
  return [s for s in history if s.end >= start_of_today]


def _sessions_equal(a: list[FreeElectricitySession], b: list[FreeElectricitySession]) -> bool:
  if len(a) != len(b):
    return False
  return all(x.code == y.code and x.start == y.start and x.end == y.end for x, y in zip(a, b))


_ENROLLMENT_CACHE_SECONDS = 3600  # Re-check enrollment once per hour


async def _async_get_football_enrollment(hass, account_id: str) -> bool | None:
  # ARCHIVED — World Cup 2026 ended 2026-07-19. Always returns None (no enrollment check).
  # Restore body below when a new football tournament begins.
  return None

  # ↓↓↓ archived enrollment-check body ↓↓↓
  """Return cached enrollment status, re-fetching from the EDF API when stale.

  Returns True (enrolled), False (not enrolled), or None if the API is unavailable.
  """
  cache_key = DATA_FOOTBALL_ENROLLMENT.format(account_id)
  cached = hass.data[DOMAIN][account_id].get(cache_key)
  if cached is not None:
    status, checked_at = cached
    if (now() - checked_at).total_seconds() < _ENROLLMENT_CACHE_SECONDS:
      return status

  client: EDFEnergyApiClient = hass.data[DOMAIN][account_id].get(DATA_CLIENT)
  if client is None:
    return None

  status = await client.async_get_football_enrollment_status(account_id)
  # Only cache a definitive result — None means the API was unavailable, so retry next tick
  if status is not None:
    hass.data[DOMAIN][account_id][cache_key] = (status, now())
  return status


class FreeElectricitySessionsCoordinatorResult(BaseCoordinatorResult):
  events: list[FreeElectricitySession]
  football_enabled: bool
  football_enrollment_auto_detected: bool

  def __init__(
    self,
    last_evaluated: datetime,
    request_attempts: int,
    events: list[FreeElectricitySession],
    football_enabled: bool = False,
    football_enrollment_auto_detected: bool = False,
    last_error: Exception | None = None,
  ):
    super().__init__(last_evaluated, request_attempts, REFRESH_RATE_IN_MINUTES_FREE_ELECTRICITY_SESSIONS, None, last_error)
    self.events = events
    self.football_enabled = football_enabled
    self.football_enrollment_auto_detected = football_enrollment_auto_detected


def refresh_free_electricity_sessions(
  current: datetime,
  hass,
  account_id: str,
  existing_result: FreeElectricitySessionsCoordinatorResult | None,
  fire_event: Callable[[str, dict[str, Any]], None],
  football_enabled: bool = False,
  football_enrollment_auto_detected: bool = False,
) -> FreeElectricitySessionsCoordinatorResult:
  sessions: list[FreeElectricitySession] = []

  for data_key, normaliser in _ALWAYS_ON_PROVIDERS:
    upstream = hass.data[DOMAIN][account_id].get(data_key.format(account_id))
    sessions.extend(normaliser(upstream))

  # Power Perks is national, so the relay hands the same sessions to every install; only the
  # accounts actually in the scheme should receive them.
  power_perks_subscribed = _power_perks_subscribed(hass, account_id)
  sessions.extend(_normalise_power_perks(
    hass.data[DOMAIN][account_id].get(DATA_POWER_PERKS.format(account_id)),
    power_perks_subscribed,
  ))

  for data_key, normaliser, config_key in _OPT_IN_PROVIDERS:
    if config_key == CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY and not football_enabled:
      continue
    upstream = hass.data[DOMAIN][account_id].get(data_key.format(account_id))
    sessions.extend(normaliser(upstream))

  live_sessions = _merge_sessions(sessions)

  # Fold the live sessions into the persisted history (dedup by code, 60 day purge) and republish
  # today's sessions from that history. This keeps completed windows in the feed until the local
  # day rolls over and, because the history is restored on startup, survives a HA restart too.
  history_key = DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(account_id)
  existing_history = hass.data[DOMAIN][account_id].get(history_key) or []
  history = merge_free_electricity_sessions(existing_history, live_sessions, current)
  power_perks = hass.data[DOMAIN][account_id].get(DATA_POWER_PERKS.format(account_id))
  flextras_hours = hass.data[DOMAIN][account_id].get(DATA_FLEXTRAS_HOURS.format(account_id))
  free_energy_events = hass.data[DOMAIN][account_id].get(DATA_FREE_ENERGY_EVENTS.format(account_id))
  # An account that is not in the scheme is treated as a reachable source publishing nothing but
  # its hand-registered sessions, so any future windows an earlier version already wrote into the
  # history are cleared rather than left sitting there until they expire.
  if power_perks_subscribed is False:
    power_perks_state = (
      "power_perks", True,
      {s.code for s in power_perks.manual_sessions} if power_perks is not None else set(),
    )
  else:
    power_perks_state = (
      "power_perks", power_perks is not None and power_perks.feed_available,
      {s.code for s in power_perks.all_sessions} if power_perks is not None else set(),
    )
  history = _retract_withdrawn_sessions(history, [
    power_perks_state,
    ("flextras_hours", flextras_hours is not None and flextras_hours.available,
     {s.code for s in flextras_hours.sessions} if flextras_hours is not None else set()),
    ("free_energy_event", free_energy_events is not None and free_energy_events.available,
     booked_codes(history, free_energy_events) if free_energy_events is not None else set()),
  ], current)
  hass.data[DOMAIN][account_id][history_key] = history

  events = _todays_sessions(history, current)

  # Fire "new session" events for any not-yet-finished session we haven't seen before. The
  # end >= current guard stops a completed session restored from history re-firing after a restart.
  for event in events:
    is_new = event.end >= current and (existing_result is None or not any(e.code == event.code for e in existing_result.events))
    if is_new:
      fire_event(EVENT_NEW_FREE_ELECTRICITY_SESSION, {
        "account_id": account_id,
        "event_code": event.code,
        "event_source": event.source,
        "event_start": as_local(event.start),
        "event_end": as_local(event.end),
        "event_duration_in_minutes": event.duration_in_minutes,
      })

  # Fire the "all sessions" bus event when something actually changed, plus a heartbeat every
  # REFRESH_RATE_IN_MINUTES_FREE_ELECTRICITY_SESSIONS so automations using the event entity as a
  # periodic trigger keep working.
  #
  # This used to fire on every coordinator tick. The event entity's state is the timestamp of the
  # last event, so every fire is by definition a new state and the recorder can never dedupe it -
  # that was 1440 database rows a day per account. Upstream OctopusEnergy gates its equivalent on
  # next_refresh for the same reason.
  has_changed = (existing_result is None or
                 not _sessions_equal(existing_result.events, events) or
                 not _sessions_equal(existing_history, history) or
                 existing_result.football_enabled != football_enabled or
                 existing_result.football_enrollment_auto_detected != football_enrollment_auto_detected)
  is_heartbeat_due = existing_result is not None and current >= existing_result.next_refresh

  if has_changed or is_heartbeat_due:
    fire_event(EVENT_ALL_FREE_ELECTRICITY_SESSIONS, {
        "account_id": account_id,
        "football_free_electricity_enabled": football_enabled,
        "football_enrollment_auto_detected": football_enrollment_auto_detected,
        # Same shape as free_electricity_windows, so a consumer can read either.
        "events": [session_to_window(ev) for ev in events],
        # The full retained history (up to 60 days) drives the panel's free electricity history card.
        "free_electricity_windows": [session_to_window(s) for s in history],
      })
    last_evaluated = current
  else:
    # Stay anchored to when we last fired. Sliding this forward every tick would push next_refresh
    # out by a minute each time, so the heartbeat would never come due.
    last_evaluated = existing_result.last_evaluated

  return FreeElectricitySessionsCoordinatorResult(last_evaluated, 1, events, football_enabled, football_enrollment_auto_detected)


async def async_setup_free_electricity_sessions_coordinator(hass, account_id: str, entry):
  async def async_update_free_electricity_sessions():
    current = now()

    # The Power Perks coordinator has no entities of its own, and a coordinator with no
    # listeners never polls after its first refresh. This coordinator is its only consumer,
    # so it pulls the feed refresh along with its own tick; the Power Perks result caps how
    # often the relay is actually called.
    for coordinator_key in (DATA_POWER_PERKS_COORDINATOR, DATA_FLEXTRAS_HOURS_COORDINATOR,
                            DATA_FREE_ENERGY_EVENTS_COORDINATOR):
      source_coordinator = hass.data[DOMAIN][account_id].get(coordinator_key.format(account_id))
      if source_coordinator is not None:
        await source_coordinator.async_refresh()

    existing_result = hass.data[DOMAIN][account_id].get(DATA_FREE_ELECTRICITY_SESSIONS.format(account_id))

    # Try to auto-detect enrollment from the EDF website API; fall back to manual toggle if unavailable.
    enrollment = await _async_get_football_enrollment(hass, account_id)
    if enrollment is not None:
      football_enabled = enrollment
      football_enrollment_auto_detected = True
    else:
      football_enabled = entry.options.get(CONFIG_MAIN_FOOTBALL_FREE_ELECTRICITY, False)
      football_enrollment_auto_detected = False

    history_key = DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(account_id)
    history_before = hass.data[DOMAIN][account_id].get(history_key) or []

    result = refresh_free_electricity_sessions(
      current, hass, account_id, existing_result, hass.bus.async_fire,
      football_enabled, football_enrollment_auto_detected,
    )
    hass.data[DOMAIN][account_id][DATA_FREE_ELECTRICITY_SESSIONS.format(account_id)] = result

    # Persist the history to disk only when it actually changed, to avoid a write on every tick.
    history_after = hass.data[DOMAIN][account_id].get(history_key) or []
    if not _sessions_equal(history_before, history_after):
      await async_save_cached_free_electricity_sessions_history(hass, account_id, history_after)

    return result

  # Restore any cached history before the first refresh so a restart mid-day keeps today's
  # already-finished sessions in the feed.
  hass.data[DOMAIN][account_id][DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(account_id)] = (
    await async_load_cached_free_electricity_sessions_history(hass, account_id)
  )

  hass.data[DOMAIN][account_id][DATA_FREE_ELECTRICITY_SESSIONS_COORDINATOR.format(account_id)] = DataUpdateCoordinator(
    hass,
    _LOGGER,
    name=f"free_electricity_sessions_{account_id}",
    update_method=async_update_free_electricity_sessions,
    update_interval=timedelta(seconds=COORDINATOR_REFRESH_IN_SECONDS),
    always_update=True,
  )

  await hass.data[DOMAIN][account_id][DATA_FREE_ELECTRICITY_SESSIONS_COORDINATOR.format(account_id)].async_refresh()
