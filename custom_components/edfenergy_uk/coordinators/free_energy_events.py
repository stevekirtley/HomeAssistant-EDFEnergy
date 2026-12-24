"""Coordinator for EDF's free energy events - one-off free electricity blocks.

The first is Christmas 2026: eight free hours, booked as one of four fixed slots on
Christmas Day or Boxing Day. The booked slot is free electricity like any other, so it
is published through the same free electricity sessions feed as Power Perks and the
Flextras hours, and reaches the calendar, the sensors and any automation built on them.

The customer can move the slot in the app until EDF's deadline, so a booking that
disappears or moves before it starts is retracted from the feed rather than kept.
"""
import logging
from datetime import datetime, timedelta

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util.dt import utcnow

from ..api_client import EDFEnergyApiClient
from ..api_client.free_energy_events import (
  UK_TZ,
  parse_free_energy_events,
  parse_signup_result,
  selected_windows,
  signup_payload,
)
from ..api_client.free_electricity_sessions import FreeElectricitySession
from ..const import (
  COORDINATOR_REFRESH_IN_SECONDS,
  DATA_CLIENT,
  DATA_FREE_ENERGY_EVENTS,
  DATA_FREE_ENERGY_EVENTS_COORDINATOR,
  DOMAIN,
  REFRESH_RATE_IN_MINUTES_FREE_ENERGY_EVENTS,
)
from . import BaseCoordinatorResult
from .flextras import get_property_id

_LOGGER = logging.getLogger(__name__)

SOURCE = "free_energy_event"


def session_code(event_id: str, start: datetime) -> str:
  """The code for a booked slot, keyed on the event and its local start time.

  Moving the slot changes the code, which is what makes the old one retractable.
  """
  return f"{SOURCE}_{event_id}_{start.astimezone(UK_TZ).strftime('%Y%m%d%H%M')}"


def windows_to_sessions(windows) -> list[FreeElectricitySession]:
  return sorted(
    (FreeElectricitySession(session_code(event_id, start), start, end, SOURCE)
     for event_id, start, end in windows),
    key=lambda s: s.start,
  )


def _session_event_id(session: FreeElectricitySession) -> str:
  """The event a session was booked under, read back out of its code (see session_code)."""
  return session.code.removeprefix(f"{SOURCE}_").rpartition("_")[0]


def booked_codes(history: list[FreeElectricitySession], result) -> set[str]:
  """The codes of every slot that still counts as booked, given what EDF last sent.

  EDF stop listing an event once its deadline for changes has passed, days before the slot
  itself, so an event that is no longer listed says nothing about whether it was booked. A
  slot is only given up while EDF are still showing the event's slots and it is not the one
  selected, which is what moving or cancelling it looks like.
  """
  current = {s.code for s in result.sessions}
  on_offer = {e["id"] for e in result.events if e.get("slots")}
  on_offer |= {_session_event_id(s) for s in result.sessions}
  return current | {
    s.code for s in history
    if s.source == SOURCE and _session_event_id(s) not in on_offer
  }


class FreeEnergyEventsCoordinatorResult(BaseCoordinatorResult):
  """The events on offer, with the booked slot (if any) as a session."""

  sessions: list[FreeElectricitySession]
  available: bool
  active: bool
  events: list[dict]

  def __init__(
    self,
    last_evaluated: datetime,
    request_attempts: int,
    sessions: list[FreeElectricitySession],
    available: bool = True,
    active: bool = False,
    events: list[dict] | None = None,
    last_error=None,
  ):
    super().__init__(last_evaluated, request_attempts, REFRESH_RATE_IN_MINUTES_FREE_ENERGY_EVENTS, None, last_error)
    self.sessions = sessions
    self.available = available
    self.active = active
    self.events = events or []


async def async_refresh_free_energy_events(
  current: datetime,
  fetch_events,
  existing_result: FreeEnergyEventsCoordinatorResult | None,
) -> FreeEnergyEventsCoordinatorResult:
  if existing_result is not None and current < existing_result.next_refresh:
    return existing_result

  payload = await fetch_events()
  parsed = parse_free_energy_events(payload)

  if parsed is None:
    # Could not read the screen. Keep whatever was booked last time: an unreadable
    # response must never be mistaken for the customer cancelling.
    previous = existing_result.sessions if existing_result is not None else []
    attempts = existing_result.request_attempts + 1 if existing_result is not None else 1
    if payload is not None and (existing_result is None or existing_result.available):
      _LOGGER.warning("Free energy events screen was not recognised; keeping the slot already booked")
    elif payload is not None:
      _LOGGER.debug("Free energy events screen still not recognised (attempt %d)", attempts)
    return FreeEnergyEventsCoordinatorResult(
      current - timedelta(minutes=REFRESH_RATE_IN_MINUTES_FREE_ENERGY_EVENTS)
      + timedelta(minutes=min(5 * attempts, REFRESH_RATE_IN_MINUTES_FREE_ENERGY_EVENTS)),
      attempts,
      previous,
      available=False,
      active=existing_result.active if existing_result is not None else False,
      events=existing_result.events if existing_result is not None else None,
      last_error=Exception("Free energy events unavailable"),
    )

  windows = selected_windows(parsed["events"])
  sessions = windows_to_sessions(windows)

  # EDF still say a slot is booked but its times could not be read - a slot id in a shape
  # not seen before, say. Keep the window already known for that event rather than drop a
  # booking the customer still holds.
  if existing_result is not None:
    resolved = {event_id for event_id, _, _ in windows}
    for event in parsed["events"]:
      if event.get("selected_slot_id") is None or event["id"] in resolved:
        continue
      kept = [s for s in existing_result.sessions if s.code.startswith(f"{SOURCE}_{event['id']}_")]
      if kept:
        _LOGGER.warning("Could not read the times of the %s slot booked; keeping the window already known", event["id"])
        sessions = sorted(sessions + kept, key=lambda s: s.start)

  _LOGGER.debug("Free energy events: %d event(s) on offer, %d slot(s) booked",
                len(parsed["events"]), len(sessions))
  return FreeEnergyEventsCoordinatorResult(current, 1, sessions, True, parsed["active"], parsed["events"])


async def async_setup_free_energy_events_coordinator(hass, account_id: str, entry):
  key = DATA_FREE_ENERGY_EVENTS.format(account_id)
  coordinator_key = DATA_FREE_ENERGY_EVENTS_COORDINATOR.format(account_id)

  async def async_fetch():
    # Looked up per refresh, not once at setup: the account coordinator may not have
    # answered yet when we are wired up, and a property id of None then sticks forever.
    property_id = get_property_id(hass, account_id)
    if property_id is None:
      return None
    client: EDFEnergyApiClient = hass.data[DOMAIN][account_id][DATA_CLIENT]
    return await client.async_get_free_energy_events(account_id, property_id)

  async def async_update():
    current = utcnow()
    existing = hass.data[DOMAIN][account_id].get(key)
    result = await async_refresh_free_energy_events(current, async_fetch, existing)
    hass.data[DOMAIN][account_id][key] = result
    return result

  hass.data[DOMAIN][account_id][coordinator_key] = DataUpdateCoordinator(
    hass,
    _LOGGER,
    name=f"free_energy_events_{account_id}",
    update_method=async_update,
    update_interval=timedelta(seconds=COORDINATOR_REFRESH_IN_SECONDS),
    always_update=True,
  )

  # An account with no event on offer, or no property, must not stop setup.
  await hass.data[DOMAIN][account_id][coordinator_key].async_refresh()


def resolve_slot(events: list[dict], event_id: str | None, slot_id: str | None,
                 date: str | None, start_time: str | None) -> tuple[str, str]:
  """Turn whatever the caller gave into EDF's (event id, slot id).

  The event may be left out when only one is on offer, and the slot may be named either
  by EDF's id or by its local date and start time. Anything that does not match a slot
  EDF is actually offering is refused before any write.
  """
  if not events:
    raise ValueError("EDF is not offering any free energy events at the moment")
  if event_id is None:
    if len(events) > 1:
      raise ValueError(
        f"More than one event is on offer, so event_id is required: {[e['id'] for e in events]}")
    event = events[0]
  else:
    event = next((e for e in events if e["id"] == event_id), None)
    if event is None:
      raise ValueError(f"'{event_id}' is not an event EDF is offering; events are {[e['id'] for e in events]}")

  slots = event.get("slots") or []
  if slot_id is not None:
    slot = next((s for s in slots if s["slot_id"] == slot_id), None)
  elif date is not None and start_time is not None:
    wanted_time = str(start_time).strip()[:5]
    if len(wanted_time) == 4:      # "8:00" -> "08:00"
      wanted_time = "0" + wanted_time
    slot = next((s for s in slots if s["date"] == str(date).strip() and s["start_time"] == wanted_time), None)
  else:
    raise ValueError("Give either slot_id, or date and start_time")

  if slot is None:
    offered = [f"{s['slot_id']} ({s['date']} {s['start_time']}-{s['end_time']})" for s in slots]
    raise ValueError(f"That is not a slot EDF is offering for '{event['id']}'; slots are {offered}")
  if not slot["available"]:
    raise ValueError(f"Slot {slot['slot_id']} is no longer available")
  return event["id"], slot["slot_id"]


async def async_book_free_energy_event(hass, account_id: str, event_id: str | None = None,
                                       slot_id: str | None = None, date: str | None = None,
                                       start_time: str | None = None):
  """Book or move the slot for a free energy event, then refresh so the calendar follows.

  The slots are re-read from EDF rather than taken from the coordinator's cached copy,
  so a slot that has just been withdrawn is refused rather than sent.
  """
  property_id = get_property_id(hass, account_id)
  if property_id is None:
    raise ValueError(f"No property found for account {account_id}")

  client: EDFEnergyApiClient = hass.data[DOMAIN][account_id][DATA_CLIENT]
  parsed = parse_free_energy_events(await client.async_get_free_energy_events(account_id, property_id))
  if parsed is None:
    raise ValueError("Could not read the free energy events on offer, so nothing was changed")

  chosen_event, chosen_slot = resolve_slot(parsed["events"], event_id, slot_id, date, start_time)
  _LOGGER.debug("Free energy event booking for %s: %s -> %s", account_id, chosen_event, chosen_slot)
  result = parse_signup_result(
    await client.async_put_free_energy_event_signup(account_id, property_id, signup_payload(chosen_event, chosen_slot))
  )

  coordinator = hass.data[DOMAIN][account_id].get(DATA_FREE_ENERGY_EVENTS_COORDINATOR.format(account_id))
  if coordinator is not None:
    # Clear the result so the refresh actually re-fetches rather than waiting out the
    # interval, then let the sessions coordinator pick the change up.
    hass.data[DOMAIN][account_id][DATA_FREE_ENERGY_EVENTS.format(account_id)] = None
    await coordinator.async_refresh()

  return result or {"event_id": chosen_event, "slot_id": chosen_slot}
