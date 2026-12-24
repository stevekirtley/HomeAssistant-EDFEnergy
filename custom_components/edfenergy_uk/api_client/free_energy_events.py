"""EDF's free energy events: a one-off block of free electricity booked into a fixed slot.

The first of these is Christmas 2026 - eight free hours, taken as one of four fixed slots
(midnight to 8am or 8am to 4pm, on Christmas Day or Boxing Day). It is a separate scheme
from the Flextras hours, with its own API under `energy-events`, and a simpler shape: one
event, one chosen slot, no entitlement to spend.

As with Flextras, EDF serve the result as a server-driven UI screen with the text the app
shows, but `meta.energyEvents` alongside it carries the machine-readable slots, and that
is what is read here. The event id (`christmas`) and the slot ids are EDF's own and are
passed back untouched when booking.

Slot times are local (Europe/London), as they are for Flextras hours, and are converted
to UTC instants here so the rest of the integration never has to think about it.
"""
from datetime import datetime, timedelta
import re
from zoneinfo import ZoneInfo

from homeassistant.util.dt import as_utc

UK_TZ = ZoneInfo("Europe/London")


def _slot_datetime(date_str, time_str) -> datetime | None:
  """A slot's date and wall-clock time as a UTC instant."""
  if not isinstance(date_str, str) or not isinstance(time_str, str):
    return None
  try:
    naive = datetime.strptime(f"{date_str} {time_str[:5]}", "%Y-%m-%d %H:%M")
  except ValueError:
    return None
  return as_utc(naive.replace(tzinfo=UK_TZ))


def _parse_slot(slot) -> dict | None:
  if not isinstance(slot, dict):
    return None
  start = _slot_datetime(slot.get("date"), slot.get("startTime"))
  end = _slot_datetime(slot.get("date"), slot.get("endTime"))
  if start is None or end is None or not isinstance(slot.get("slotId"), str):
    return None
  if end <= start:
    # "00:00" to "00:00" would be a whole day; nothing EDF has offered looks like that,
    # so treat a slot that does not run forwards as unreadable rather than guess.
    return None
  status = slot.get("status")
  return {
    "slot_id": slot["slotId"],
    "day_label": slot.get("dayLabel"),
    "date": slot["date"],
    "start_time": slot["startTime"][:5],
    "end_time": slot["endTime"][:5],
    "status": status,
    "selected": status == "SELECTED",
    "available": status in ("AVAILABLE", "SELECTED"),
    "start": start,
    "end": end,
  }


# EDF's slot ids spell the slot out: SLOT-<event>-<yyyy>-<mm>-<dd>-<start hour>-<end hour>.
_SLOT_ID = re.compile(r"^SLOT-.+-(\d{4}-\d{2}-\d{2})-(\d{2})-(\d{2})$")


def _slot_from_id(slot_id, status) -> dict | None:
  """The booked slot rebuilt from its id, for a screen that no longer lists the slots.

  Once the booking window closes EDF lock the booking in and stop listing the slots
  (meta.energyEvents comes back empty), but the banner still names the slot booked. An
  end hour of 00 is midnight at the end of the day; anything else that does not run
  forwards is unreadable rather than guessed at.
  """
  match = _SLOT_ID.match(slot_id) if isinstance(slot_id, str) else None
  if match is None:
    return None
  date, start_hour, end_hour = match.groups()
  start = _slot_datetime(date, f"{start_hour}:00")
  if start is None:
    return None
  if end_hour == "00":
    end = as_utc((datetime.strptime(date, "%Y-%m-%d") + timedelta(days=1)).replace(tzinfo=UK_TZ))
  else:
    end = _slot_datetime(date, f"{end_hour}:00")
  if end is None or end <= start:
    return None
  return {
    "slot_id": slot_id,
    "day_label": None,
    "date": date,
    "start_time": f"{start_hour}:00",
    "end_time": f"{end_hour}:00",
    "status": status,
    "selected": True,
    # A locked booking cannot be moved, so it is not offered as a slot to book.
    "available": False,
    "start": start,
    "end": end,
  }


def parse_free_energy_events(response_body) -> dict | None:
  """The events on offer, each with its slots and which one (if any) is booked.

  Returns {"active": bool, "events": [{"id", "title", "description", "booking_status",
  "booking_status_label", "selected_slot_id", "change_deadline", "terms_url",
  "slots": [...]}]}, or None if the payload is not that screen at all. The caller treats
  None as "ask again later" rather than "nothing is booked", so a bad response never
  silently drops a booking from the calendar.
  """
  if not isinstance(response_body, dict):
    return None
  components = response_body.get("components")
  meta = response_body.get("meta")
  if not isinstance(components, list) or not isinstance(meta, dict):
    return None
  raw_events = meta.get("energyEvents")
  if not isinstance(raw_events, list):
    return None

  # The screen text lives on the component, the slots in meta, joined on the event id.
  banners = {}
  for component in components:
    if not isinstance(component, dict) or not isinstance(component.get("props"), dict):
      continue
    event_id = component.get("energyEventId")
    if isinstance(event_id, str):
      banners[event_id] = component["props"]

  # An event normally comes with its slots in meta. Once the booking is locked in EDF
  # drop it from meta and only the banner is left, so the banner alone has to do.
  raw_by_id = {}
  for raw in raw_events:
    if isinstance(raw, dict) and isinstance(raw.get("id"), str):
      raw_by_id.setdefault(raw["id"], raw)
  for event_id in banners:
    raw_by_id.setdefault(event_id, {"id": event_id})

  events = []
  for raw in raw_by_id.values():
    slots = [s for s in (_parse_slot(slot) for slot in raw.get("availableSlots") or []) if s is not None]
    props = banners.get(raw["id"], {})
    selected = next((s["slot_id"] for s in slots if s["selected"]), None)
    # EDF's own view of the booking wins over what the slots say, with the slots as
    # the fallback for a screen whose banner has nothing to say.
    selected_slot_id = props.get("selectedId") or selected
    if selected_slot_id is not None and all(s["slot_id"] != selected_slot_id for s in slots):
      rebuilt = _slot_from_id(selected_slot_id, props.get("bookingStatus") or "SELECTED")
      if rebuilt is not None:
        slots.append(rebuilt)
    slots.sort(key=lambda s: s["start"])
    description = props.get("desc")
    events.append({
      "id": raw["id"],
      "title": props.get("title"),
      "description": " ".join(description) if isinstance(description, list) else description,
      "booking_status": props.get("bookingStatus"),
      "booking_status_label": props.get("bookingStatusLabel"),
      "selected_slot_id": selected_slot_id,
      "change_deadline": props.get("bookingSheetDesc"),
      "terms_url": props.get("tcLink"),
      "slots": slots,
    })

  return {"active": response_body.get("active") is True, "events": events}


def selected_windows(events) -> list[tuple[str, datetime, datetime]]:
  """(event id, start, end) for every event with a slot booked."""
  windows = []
  for event in events or []:
    chosen = event.get("selected_slot_id")
    if chosen is None:
      continue
    slot = next((s for s in event.get("slots") or [] if s["slot_id"] == chosen), None)
    if slot is not None:
      windows.append((event["id"], slot["start"], slot["end"]))
  return windows


def signup_payload(event_id: str, slot_id: str) -> dict:
  """The PUT body, exactly as the app sends it."""
  return {"energyEventId": event_id, "selectedSlotId": slot_id}


def parse_signup_result(response_body) -> dict | None:
  """What EDF confirmed it stored, after a signup PUT."""
  if not isinstance(response_body, dict) or not isinstance(response_body.get("slotId"), str):
    return None
  return {"event_id": response_body.get("energyEventId"), "slot_id": response_body["slotId"]}
