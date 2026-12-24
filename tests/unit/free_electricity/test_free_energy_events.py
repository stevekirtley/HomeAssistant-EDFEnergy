"""EDF's free energy events - the Christmas 2026 eight free hours - reaching the feed.

The payloads here are the real ones captured from EDF's app on 30 November 2026: the
screen with a slot booked, and the booking call that moved it. The request body asserted
here was compared against what the app actually sent.
"""
from datetime import datetime, timedelta, timezone

import pytest

from custom_components.edfenergy_uk.api_client.free_energy_events import (
  parse_free_energy_events,
  parse_signup_result,
  selected_windows,
  signup_payload,
)
from custom_components.edfenergy_uk.const import (
  DATA_CLIENT,
  DATA_FREE_ELECTRICITY_SESSIONS_HISTORY,
  DATA_FREE_ENERGY_EVENTS,
  DOMAIN,
  REFRESH_RATE_IN_MINUTES_FREE_ENERGY_EVENTS,
)
from custom_components.edfenergy_uk.coordinators.free_energy_events import (
  FreeEnergyEventsCoordinatorResult,
  async_book_free_energy_event,
  async_refresh_free_energy_events,
  resolve_slot,
  session_code,
  windows_to_sessions,
)
from custom_components.edfenergy_uk.coordinators.free_electricity_sessions import (
  _normalise_free_energy_events,
  refresh_free_electricity_sessions,
)

ACCOUNT_ID = "A-XXXXXX"
PROPERTY_ID = "1234567"


def slot(date, start, end, label, status="AVAILABLE"):
  return {"slotId": f"SLOT-christmas-{date}-{start[:2]}-{end[:2]}", "dayLabel": label,
          "date": date, "startTime": start, "endTime": end, "timeInText": "8hr", "status": status}


def screen(selected="SLOT-christmas-2026-12-26-08-16", active=True, booked=True):
  """The captured screen, parameterised on which slot is held."""
  slots = [
    slot("2026-12-25", "00:00", "08:00", "Christmas Day"),
    slot("2026-12-25", "08:00", "16:00", "Christmas Day"),
    slot("2026-12-26", "00:00", "08:00", "Boxing Day"),
    slot("2026-12-26", "08:00", "16:00", "Boxing Day"),
  ]
  for s in slots:
    if s["slotId"] == selected:
      s["status"] = "SELECTED"
  props = {
    "tcText": "Terms and conditions",
    "tcLink": "https://www.edfenergy.com/christmas-free-electricity-offer-terms-conditions",
    "bookingSheetTitle": "Schedule your free hours",
    "bookingSheetDesc": "Changes can be made until 11.59pm, 23 December.",
    "bookingSheetLabels": ["Select a day", "Select a time slot"],
  }
  if booked:
    props.update({
      "bookingStatus": "BOOKED", "bookingStatusLabel": "Booked",
      "title": "You’re all set for Christmas!",
      "desc": ["Your free hours are booked for Boxing Day, 8am - 4pm."],
      "selectedId": selected,
      "cta": {"label": "Change my hours", "action": "UPDATE"},
    })
  return {"version": "1.0", "active": active, "components": [
    {"id": "free_event_banner_1", "type": "FREE_EVENT_CHRISTMAS", "order": 1, "status": "SUCCESS",
     "energyEventId": "christmas", "props": props},
  ], "meta": {"generatedAt": "2026-11-30T11:04:21.733Z",
              "energyEvents": [{"id": "christmas", "availableSlots": slots}]}}


REAL = screen()
BOXING_DAY_8AM = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)   # GMT in December
BOXING_DAY_4PM = datetime(2026, 12, 26, 16, 0, tzinfo=timezone.utc)


# ── parsing ──────────────────────────────────────────────────────────────────

def test_the_screen_is_read_for_its_slots_and_the_one_that_is_booked():
  parsed = parse_free_energy_events(REAL)

  assert parsed["active"] is True
  assert len(parsed["events"]) == 1
  event = parsed["events"][0]
  assert event["id"] == "christmas"
  assert event["booking_status"] == "BOOKED"
  assert event["selected_slot_id"] == "SLOT-christmas-2026-12-26-08-16"
  assert event["change_deadline"] == "Changes can be made until 11.59pm, 23 December."
  assert [s["slot_id"] for s in event["slots"]] == [
    "SLOT-christmas-2026-12-25-00-08", "SLOT-christmas-2026-12-25-08-16",
    "SLOT-christmas-2026-12-26-00-08", "SLOT-christmas-2026-12-26-08-16"]
  assert [s["selected"] for s in event["slots"]] == [False, False, False, True]
  assert all(s["available"] for s in event["slots"])


def test_slot_times_are_local_and_eight_hours_long():
  event = parse_free_energy_events(REAL)["events"][0]
  booked = event["slots"][-1]

  assert booked["start"] == BOXING_DAY_8AM
  assert booked["end"] == BOXING_DAY_4PM


def test_the_booked_slot_becomes_one_window():
  assert selected_windows(parse_free_energy_events(REAL)["events"]) == [
    ("christmas", BOXING_DAY_8AM, BOXING_DAY_4PM)]


def test_nothing_booked_is_no_window_not_a_failure():
  parsed = parse_free_energy_events(screen(selected=None, booked=False))

  assert parsed is not None
  assert parsed["events"][0]["selected_slot_id"] is None
  assert selected_windows(parsed["events"]) == []


def test_the_slots_say_which_is_booked_even_if_the_banner_does_not():
  """The banner's selectedId leads, but the SELECTED slot is a good enough fallback."""
  body = screen()
  del body["components"][0]["props"]["selectedId"]

  assert parse_free_energy_events(body)["events"][0]["selected_slot_id"] == "SLOT-christmas-2026-12-26-08-16"


@pytest.mark.parametrize("payload", [None, {}, {"components": []}, {"components": [], "meta": {}}, "html", []])
def test_an_unreadable_screen_is_none(payload):
  assert parse_free_energy_events(payload) is None


def test_session_code_is_keyed_on_the_event_and_local_start():
  assert session_code("christmas", BOXING_DAY_8AM) == "free_energy_event_christmas_202612260800"


# ── the request body ─────────────────────────────────────────────────────────

def test_the_body_is_exactly_what_the_app_sends():
  assert signup_payload("christmas", "SLOT-christmas-2026-12-25-00-08") == {
    "energyEventId": "christmas", "selectedSlotId": "SLOT-christmas-2026-12-25-00-08"}


def test_the_response_is_read_back_for_what_was_stored():
  assert parse_signup_result({
    "accountNumber": ACCOUNT_ID, "propertyId": PROPERTY_ID,
    "energyEventId": "christmas", "slotId": "SLOT-christmas-2026-12-25-00-08",
  }) == {"event_id": "christmas", "slot_id": "SLOT-christmas-2026-12-25-00-08"}


# ── choosing a slot ──────────────────────────────────────────────────────────

EVENTS = parse_free_energy_events(REAL)["events"]


def test_a_slot_can_be_named_by_id():
  assert resolve_slot(EVENTS, None, "SLOT-christmas-2026-12-25-00-08", None, None) == (
    "christmas", "SLOT-christmas-2026-12-25-00-08")


@pytest.mark.parametrize("start_time", ["08:00", "8:00", "08:00:00"])
def test_a_slot_can_be_named_by_date_and_start_time(start_time):
  assert resolve_slot(EVENTS, "christmas", None, "2026-12-25", start_time) == (
    "christmas", "SLOT-christmas-2026-12-25-08-16")


def test_the_event_can_be_left_out_when_there_is_only_one():
  assert resolve_slot(EVENTS, None, None, "2026-12-26", "00:00")[0] == "christmas"


def test_a_slot_edf_is_not_offering_is_refused():
  with pytest.raises(ValueError, match="not a slot EDF is offering"):
    resolve_slot(EVENTS, None, None, "2026-12-25", "12:00")


def test_an_unknown_event_is_refused():
  with pytest.raises(ValueError, match="not an event EDF is offering"):
    resolve_slot(EVENTS, "easter", "SLOT-christmas-2026-12-25-00-08", None, None)


def test_nothing_named_is_refused():
  with pytest.raises(ValueError, match="slot_id, or date and start_time"):
    resolve_slot(EVENTS, None, None, None, None)


def test_no_events_on_offer_is_refused():
  with pytest.raises(ValueError, match="not offering any"):
    resolve_slot([], None, "SLOT-christmas-2026-12-25-00-08", None, None)


# ── booking end to end ───────────────────────────────────────────────────────

class FakeClient:
  def __init__(self, selected="SLOT-christmas-2026-12-26-08-16"):
    self._selected = selected
    self.puts = []

  async def async_get_free_energy_events(self, account_id, property_id):
    return screen(self._selected)

  async def async_put_free_energy_event_signup(self, account_id, property_id, payload):
    self.puts.append(payload)
    self._selected = payload["selectedSlotId"]
    return {"accountNumber": account_id, "propertyId": property_id,
            "energyEventId": payload["energyEventId"], "slotId": payload["selectedSlotId"]}


class FakeHass:
  def __init__(self, client):
    self.data = {DOMAIN: {ACCOUNT_ID: {
      DATA_CLIENT: client,
      "ACCOUNT": type("R", (), {"account": {"property_ids": [PROPERTY_ID]}})(),
      DATA_FREE_ENERGY_EVENTS.format(ACCOUNT_ID): None,
    }}}


@pytest.mark.asyncio
async def test_moving_the_slot_sends_the_captured_body():
  client = FakeClient()

  result = await async_book_free_energy_event(
    FakeHass(client), ACCOUNT_ID, "christmas", "SLOT-christmas-2026-12-25-00-08")

  assert client.puts == [{"energyEventId": "christmas", "selectedSlotId": "SLOT-christmas-2026-12-25-00-08"}]
  assert result == {"event_id": "christmas", "slot_id": "SLOT-christmas-2026-12-25-00-08"}


@pytest.mark.asyncio
async def test_booking_by_date_and_time_resolves_to_edf_s_slot_id():
  client = FakeClient()

  await async_book_free_energy_event(FakeHass(client), ACCOUNT_ID, date="2026-12-26", start_time="00:00")

  assert client.puts[0]["selectedSlotId"] == "SLOT-christmas-2026-12-26-00-08"


@pytest.mark.asyncio
async def test_a_bad_slot_is_refused_before_any_write():
  client = FakeClient()

  with pytest.raises(ValueError):
    await async_book_free_energy_event(FakeHass(client), ACCOUNT_ID, "christmas", "SLOT-christmas-2026-12-24-00-08")

  assert client.puts == []


# ── the coordinator ──────────────────────────────────────────────────────────

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_a_booked_slot_becomes_a_session():
  async def fetch():
    return REAL

  result = await async_refresh_free_energy_events(NOW, fetch, None)

  assert result.available is True
  assert result.active is True
  assert [s.code for s in result.sessions] == ["free_energy_event_christmas_202612260800"]
  assert result.sessions[0].source == "free_energy_event"
  assert result.sessions[0].duration_in_minutes == 480


@pytest.mark.asyncio
async def test_an_unreadable_screen_keeps_the_previous_booking():
  async def fetch():
    return {"error": "upstream"}

  previous = FreeEnergyEventsCoordinatorResult(NOW - timedelta(hours=2), 1,
    windows_to_sessions([("christmas", BOXING_DAY_8AM, BOXING_DAY_4PM)]), active=True)
  result = await async_refresh_free_energy_events(NOW, fetch, previous)

  assert result.available is False
  assert [s.code for s in result.sessions] == ["free_energy_event_christmas_202612260800"]
  assert result.last_error is not None


@pytest.mark.asyncio
async def test_the_screen_is_not_fetched_again_before_the_refresh_is_due():
  calls = []

  async def fetch():
    calls.append(1)
    return REAL

  first = await async_refresh_free_energy_events(NOW, fetch, None)
  second = await async_refresh_free_energy_events(
    NOW + timedelta(minutes=REFRESH_RATE_IN_MINUTES_FREE_ENERGY_EVENTS - 1), fetch, first)

  assert second is first
  assert len(calls) == 1


def test_normalise_handles_a_missing_result():
  assert _normalise_free_energy_events(None) == []


# ── through the free electricity sessions feed ───────────────────────────────

class FeedHass:
  def __init__(self, account_data):
    self.data = {DOMAIN: {ACCOUNT_ID: account_data}}


def _hass(events_result):
  return FeedHass({
    DATA_FREE_ENERGY_EVENTS.format(ACCOUNT_ID): events_result,
    DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(ACCOUNT_ID): [],
  })


def test_the_booked_slot_appears_in_the_sessions_feed():
  current = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
  sessions = windows_to_sessions([("christmas", BOXING_DAY_8AM, BOXING_DAY_4PM)])
  hass = _hass(FreeEnergyEventsCoordinatorResult(current, 1, sessions, active=True))
  fired = []

  result = refresh_free_electricity_sessions(current, hass, ACCOUNT_ID, None, lambda t, p: fired.append((t, p)))

  todays = [e for e in result.events if e.start.date() == current.date()]
  assert [e.source for e in todays] == ["free_energy_event"]
  assert todays[0].duration_in_minutes == 480


def test_a_slot_moved_before_it_starts_is_retracted_and_the_new_one_added():
  """Moving the booking in the app has to move it on the calendar too."""
  current = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)
  hass = _hass(FreeEnergyEventsCoordinatorResult(
    current, 1, windows_to_sessions([("christmas", BOXING_DAY_8AM, BOXING_DAY_4PM)]), active=True))
  first = refresh_free_electricity_sessions(current, hass, ACCOUNT_ID, None, lambda t, p: None)
  history = hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(ACCOUNT_ID)]
  assert [s.code for s in history] == ["free_energy_event_christmas_202612260800"]

  moved = (datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc), datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc))
  hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ENERGY_EVENTS.format(ACCOUNT_ID)] = \
    FreeEnergyEventsCoordinatorResult(current, 1, windows_to_sessions([("christmas", *moved)]), active=True)
  refresh_free_electricity_sessions(current + timedelta(minutes=1), hass, ACCOUNT_ID, first, lambda t, p: None)

  history = hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(ACCOUNT_ID)]
  assert [s.code for s in history] == ["free_energy_event_christmas_202612250000"]


def test_an_outage_does_not_retract_the_booking():
  current = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)
  hass = _hass(FreeEnergyEventsCoordinatorResult(
    current, 1, windows_to_sessions([("christmas", BOXING_DAY_8AM, BOXING_DAY_4PM)]), active=True))
  first = refresh_free_electricity_sessions(current, hass, ACCOUNT_ID, None, lambda t, p: None)

  hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ENERGY_EVENTS.format(ACCOUNT_ID)] = \
    FreeEnergyEventsCoordinatorResult(current, 2, [], available=False)
  refresh_free_electricity_sessions(current + timedelta(minutes=1), hass, ACCOUNT_ID, first, lambda t, p: None)

  history = hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(ACCOUNT_ID)]
  assert [s.code for s in history] == ["free_energy_event_christmas_202612260800"]


# ── after EDF's deadline for changes ─────────────────────────────────────────

BOOKED_CODE = "free_energy_event_christmas_202612260800"


async def _feed_history_after(second_screen, restart=False):
  """Book Boxing Day 8am, then have EDF send `second_screen`, and return what is left."""
  before = datetime(2026, 12, 23, 23, 33, tzinfo=timezone.utc)
  after = datetime(2026, 12, 24, 0, 33, tzinfo=timezone.utc)
  history_key = DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(ACCOUNT_ID)

  async def fetch_booked():
    return REAL

  async def fetch_second():
    return second_screen

  booked = await async_refresh_free_energy_events(before, fetch_booked, None)
  hass = _hass(booked)
  feed = refresh_free_electricity_sessions(before, hass, ACCOUNT_ID, None, lambda t, p: None)
  assert [s.code for s in hass.data[DOMAIN][ACCOUNT_ID][history_key]] == [BOOKED_CODE]

  if restart:
    # Only the history is stored, so nothing else is carried across.
    booked = feed = None
  hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ENERGY_EVENTS.format(ACCOUNT_ID)] = \
    await async_refresh_free_energy_events(after, fetch_second, booked)
  feed = refresh_free_electricity_sessions(after, hass, ACCOUNT_ID, feed, lambda t, p: None)

  codes = [s.code for s in hass.data[DOMAIN][ACCOUNT_ID][history_key]]
  assert [e.code for e in feed.events] == codes
  return codes


def _closed_screen():
  """What EDF send once the deadline has passed: a valid screen with no events on it."""
  closed = screen()
  closed["components"] = []
  closed["meta"]["energyEvents"] = []
  return closed


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True])
async def test_the_booking_is_kept_once_edf_stop_listing_the_event(restart):
  assert await _feed_history_after(_closed_screen(), restart) == [BOOKED_CODE]


@pytest.mark.asyncio
async def test_the_booking_is_kept_if_the_event_is_listed_without_its_slots():
  no_slots = screen()
  no_slots["components"] = []
  no_slots["meta"]["energyEvents"][0]["availableSlots"] = []
  assert await _feed_history_after(no_slots) == [BOOKED_CODE]


@pytest.mark.asyncio
async def test_a_booking_cancelled_while_the_event_is_on_offer_is_retracted():
  assert await _feed_history_after(screen(selected=None, booked=False)) == []


@pytest.mark.asyncio
async def test_the_booking_is_kept_when_only_a_different_event_is_on_offer():
  other = screen(selected=None, booked=False)
  other["components"][0]["energyEventId"] = "new_year"
  other["meta"]["energyEvents"][0]["id"] = "new_year"
  assert await _feed_history_after(other) == [BOOKED_CODE]

# ── once the booking is locked in (#75) ──────────────────────────────────────
# Captured from EDF on 24 December 2026, after changes closed at 23:59 on the 23rd. The
# banner still names the slot, but meta no longer lists any slots at all.

LOCKED = {"version": "1.0", "active": True, "components": [
  {"id": "free_event_banner_1", "type": "FREE_EVENT_CHRISTMAS", "order": 1, "status": "SUCCESS",
   "energyEventId": "christmas", "props": {
     "tcText": "Terms and conditions",
     "tcLink": "https://www.edfenergy.com/christmas-free-electricity-offer-terms-conditions",
     "bookingStatus": "LOCKED", "bookingStatusLabel": "Locked in",
     "title": "You’re all set for Christmas!",
     "desc": ["Your free hours are booked for Boxing Day, 8am - 4pm."],
     "selectedId": "SLOT-christmas-2026-12-26-08-16"}},
], "meta": {"generatedAt": "2026-12-24T11:50:48.138Z", "energyEvents": []}}


def test_a_locked_booking_is_still_read_from_the_banner():
  parsed = parse_free_energy_events(LOCKED)

  assert [e["id"] for e in parsed["events"]] == ["christmas"]
  event = parsed["events"][0]
  assert event["booking_status"] == "LOCKED"
  assert event["selected_slot_id"] == "SLOT-christmas-2026-12-26-08-16"
  assert selected_windows(parsed["events"]) == [("christmas", BOXING_DAY_8AM, BOXING_DAY_4PM)]


def test_the_rebuilt_slot_reads_like_the_listed_one_but_cannot_be_booked():
  slot_ = parse_free_energy_events(LOCKED)["events"][0]["slots"][0]

  assert (slot_["date"], slot_["start_time"], slot_["end_time"]) == ("2026-12-26", "08:00", "16:00")
  assert slot_["status"] == "LOCKED"
  assert slot_["selected"] is True
  assert slot_["available"] is False


def test_a_locked_slot_cannot_be_moved():
  with pytest.raises(ValueError, match="no longer available"):
    resolve_slot(parse_free_energy_events(LOCKED)["events"], None, "SLOT-christmas-2026-12-26-08-16", None, None)


@pytest.mark.parametrize("slot_id,start,end", [
  ("SLOT-christmas-2026-12-25-00-08", datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc), datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc)),
  ("SLOT-christmas-2026-12-25-08-16", datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc), datetime(2026, 12, 25, 16, 0, tzinfo=timezone.utc)),
  ("SLOT-christmas-2026-12-26-16-00", datetime(2026, 12, 26, 16, 0, tzinfo=timezone.utc), datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)),
  ("SLOT-new-year-2027-07-01-08-16", datetime(2027, 7, 1, 7, 0, tzinfo=timezone.utc), datetime(2027, 7, 1, 15, 0, tzinfo=timezone.utc)),
])
def test_every_slot_shape_is_read_from_its_id_in_local_time(slot_id, start, end):
  locked = dict(LOCKED, components=[dict(LOCKED["components"][0],
    props=dict(LOCKED["components"][0]["props"], selectedId=slot_id))])

  assert selected_windows(parse_free_energy_events(locked)["events"]) == [("christmas", start, end)]


@pytest.mark.parametrize("slot_id", ["SLOT-christmas-2026-12-26-16-08", "christmas-boxing-day", "SLOT-christmas-2026-13-26-08-16"])
def test_a_slot_id_that_does_not_read_gives_no_window_rather_than_a_guess(slot_id):
  locked = dict(LOCKED, components=[dict(LOCKED["components"][0],
    props=dict(LOCKED["components"][0]["props"], selectedId=slot_id))])

  assert selected_windows(parse_free_energy_events(locked)["events"]) == []


@pytest.mark.asyncio
async def test_locking_in_keeps_the_same_session():
  """The code must not change when the booking locks, or the feed would treat it as moved."""
  async def booked():
    return REAL

  async def locked():
    return LOCKED

  before = await async_refresh_free_energy_events(NOW, booked, None)
  after = await async_refresh_free_energy_events(
    NOW + timedelta(minutes=REFRESH_RATE_IN_MINUTES_FREE_ENERGY_EVENTS), locked, before)

  assert [s.code for s in after.sessions] == [s.code for s in before.sessions] == ["free_energy_event_christmas_202612260800"]


@pytest.mark.asyncio
async def test_a_booked_slot_whose_times_cannot_be_read_keeps_the_known_window():
  unreadable = dict(LOCKED, components=[dict(LOCKED["components"][0],
    props=dict(LOCKED["components"][0]["props"], selectedId="christmas-boxing-day"))])

  async def fetch():
    return unreadable

  previous = FreeEnergyEventsCoordinatorResult(NOW - timedelta(hours=2), 1,
    windows_to_sessions([("christmas", BOXING_DAY_8AM, BOXING_DAY_4PM)]), active=True)
  result = await async_refresh_free_energy_events(NOW, fetch, previous)

  assert [s.code for s in result.sessions] == ["free_energy_event_christmas_202612260800"]


@pytest.mark.asyncio
async def test_a_locked_booking_stays_on_the_calendar():
  """#75: the window vanished from the feed the morning the booking locked."""
  current = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)

  async def booked():
    return REAL

  async def locked():
    return LOCKED

  hass = _hass(await async_refresh_free_energy_events(current, booked, None))
  first = refresh_free_electricity_sessions(current, hass, ACCOUNT_ID, None, lambda t, p: None)
  hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ENERGY_EVENTS.format(ACCOUNT_ID)] = await async_refresh_free_energy_events(
    current + timedelta(hours=2), locked, hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ENERGY_EVENTS.format(ACCOUNT_ID)])
  refresh_free_electricity_sessions(current + timedelta(hours=2), hass, ACCOUNT_ID, first, lambda t, p: None)

  history = hass.data[DOMAIN][ACCOUNT_ID][DATA_FREE_ELECTRICITY_SESSIONS_HISTORY.format(ACCOUNT_ID)]
  assert [s.code for s in history] == ["free_energy_event_christmas_202612260800"]
