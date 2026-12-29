from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.const import STATE_OFF, STATE_ON

from custom_components.edfenergy_uk.api_client.free_electricity_sessions import FreeElectricitySession
from custom_components.edfenergy_uk.free_electricity import join_back_to_back_free_electricity_sessions
from custom_components.edfenergy_uk.free_electricity.free_electricity_sessions_calendar import (
  EDFEnergyFreeElectricitySessionsCalendar,
)
from custom_components.edfenergy_uk.free_electricity.sensor import (
  EDFEnergyNextFreeElectricitySessionEndSensor,
  EDFEnergyNextFreeElectricitySessionStartSensor,
)

ACCOUNT_ID = "A-12345"


def _at(day, hour, minute=0, second=0):
  return datetime(2026, 12, day, hour, minute, second, tzinfo=timezone.utc)


def _session(start, end, source="power_perks"):
  return FreeElectricitySession(f"{source}_{start:%Y%m%d%H%M}", start, end, source)


# The relay's feed for a text announcing "11pm-6am and 10pm-11pm" tonight and tomorrow: the
# overnight window is split at midnight, the evening hour stands alone.
TONIGHT_BEFORE_MIDNIGHT = _session(_at(26, 23), _at(27, 0))
TONIGHT_AFTER_MIDNIGHT = _session(_at(27, 0), _at(27, 6))
TOMORROW_EVENING = _session(_at(27, 22), _at(27, 23))
FEED = [TONIGHT_BEFORE_MIDNIGHT, TONIGHT_AFTER_MIDNIGHT, TOMORROW_EVENING]


# ── The join itself ─────────────────────────────────────────────────────────


def test_nothing_to_join():
  assert join_back_to_back_free_electricity_sessions(None) == []
  assert join_back_to_back_free_electricity_sessions([]) == []


def test_a_session_that_touches_no_other_is_returned_as_is():
  assert join_back_to_back_free_electricity_sessions([TOMORROW_EVENING]) == [TOMORROW_EVENING]


def test_a_window_split_at_midnight_is_joined_and_a_separate_hour_is_kept_apart():
  joined = join_back_to_back_free_electricity_sessions(FEED)

  assert [(s.start, s.end) for s in joined] == [(_at(26, 23), _at(27, 6)), (_at(27, 22), _at(27, 23))]
  overnight = joined[0]
  assert overnight.code == TONIGHT_BEFORE_MIDNIGHT.code
  assert overnight.source == "power_perks"
  assert overnight.duration_in_minutes == 7 * 60
  assert joined[1] is TOMORROW_EVENING


def test_order_of_the_feed_does_not_matter():
  joined = join_back_to_back_free_electricity_sessions([TOMORROW_EVENING, TONIGHT_AFTER_MIDNIGHT, TONIGHT_BEFORE_MIDNIGHT])

  assert [(s.start, s.end) for s in joined] == [(_at(26, 23), _at(27, 6)), (_at(27, 22), _at(27, 23))]
  assert joined[0].code == TONIGHT_BEFORE_MIDNIGHT.code


def test_overlapping_and_contained_sessions_become_their_union():
  sunday_saver = _session(_at(27, 7), _at(27, 23), "sunday_saver")
  inside = _session(_at(27, 9), _at(27, 14))
  running_on = _session(_at(27, 22), _at(28, 2))

  joined = join_back_to_back_free_electricity_sessions([inside, running_on, sunday_saver])

  assert len(joined) == 1
  assert (joined[0].start, joined[0].end) == (_at(27, 7), _at(28, 2))
  assert joined[0].code == sunday_saver.code


def test_sessions_from_different_sources_list_their_sources_in_time_order():
  flextras = _session(_at(27, 21), _at(27, 22), "flextras_hours")

  joined = join_back_to_back_free_electricity_sessions([TOMORROW_EVENING, flextras])

  assert (joined[0].start, joined[0].end) == (_at(27, 21), _at(27, 23))
  assert joined[0].source == "flextras_hours, power_perks"


def test_a_gap_of_a_second_keeps_sessions_apart():
  later = _session(_at(27, 6, 0, 1), _at(27, 7))

  joined = join_back_to_back_free_electricity_sessions([TONIGHT_AFTER_MIDNIGHT, later])

  assert joined == [TONIGHT_AFTER_MIDNIGHT, later]


def test_the_feed_itself_is_left_alone():
  feed = list(FEED)

  join_back_to_back_free_electricity_sessions(feed)

  assert feed == FEED
  assert (TONIGHT_BEFORE_MIDNIGHT.start, TONIGHT_BEFORE_MIDNIGHT.end) == (_at(26, 23), _at(27, 0))


# ── The entities that read it ───────────────────────────────────────────────


def _coordinator(sessions):
  coordinator = MagicMock()
  coordinator.data = SimpleNamespace(events=sessions)
  return coordinator


def _entity(cls, sessions):
  entity = cls(MagicMock(), _coordinator(sessions), ACCOUNT_ID)
  entity.async_write_ha_state = lambda: None
  return entity


@pytest.fixture
def clock():
  state = {"now": _at(26, 12)}
  with patch("custom_components.edfenergy_uk.free_electricity.sensor.ha_now", lambda: state["now"]), \
      patch("custom_components.edfenergy_uk.free_electricity.free_electricity_sessions_calendar.utcnow", lambda: state["now"]), \
      patch("homeassistant.util.dt.now", lambda time_zone=None: state["now"]):
    yield state


@pytest.mark.parametrize("now", [_at(26, 22), _at(26, 23, 30), _at(27, 0, 0, 30), _at(27, 5, 59)])
def test_the_end_sensor_reads_six_all_night(clock, now):
  clock["now"] = now
  end = _entity(EDFEnergyNextFreeElectricitySessionEndSensor, FEED)
  start = _entity(EDFEnergyNextFreeElectricitySessionStartSensor, FEED)

  end._handle_coordinator_update()
  start._handle_coordinator_update()

  assert end.native_value == _at(27, 6)
  assert start.native_value == _at(26, 23)
  assert end.extra_state_attributes["code"] == TONIGHT_BEFORE_MIDNIGHT.code
  assert end.extra_state_attributes["duration_in_minutes"] == 7 * 60
  assert end.extra_state_attributes["is_active"] is (now >= _at(26, 23))


def test_the_sensors_move_on_to_the_evening_hour_once_the_night_is_over(clock):
  clock["now"] = _at(27, 6, 0, 1)
  end = _entity(EDFEnergyNextFreeElectricitySessionEndSensor, FEED)

  end._handle_coordinator_update()

  assert end.native_value == _at(27, 23)
  assert end.extra_state_attributes["start"] == _at(27, 22)
  assert end.extra_state_attributes["is_active"] is False


def test_the_calendar_stays_on_through_midnight_without_a_refresh(clock):
  # Home Assistant re-reads the calendar's state at the end of its current event, using the
  # event worked out at the last refresh. With the halves apart that event ended at 00:00 and
  # the calendar read off until the next refresh found the second half.
  clock["now"] = _at(26, 23, 59, 30)
  calendar = _entity(EDFEnergyFreeElectricitySessionsCalendar, FEED)
  calendar._handle_coordinator_update()

  for now in (_at(27, 0), _at(27, 0, 0, 30), _at(27, 5, 59, 59)):
    clock["now"] = now
    assert calendar.state == STATE_ON

  clock["now"] = _at(27, 6)
  assert calendar.state == STATE_OFF
  assert (calendar.event.start, calendar.event.end) == (_at(26, 23), _at(27, 6))
  assert calendar.event.uid == TONIGHT_BEFORE_MIDNIGHT.code


@pytest.mark.asyncio
async def test_the_calendar_lists_the_night_as_one_event(clock):
  calendar = _entity(EDFEnergyFreeElectricitySessionsCalendar, FEED)
  calendar._handle_coordinator_update()

  events = await calendar.async_get_events(MagicMock(), _at(26, 0), _at(28, 0))

  assert [(e.start, e.end) for e in events] == [(_at(26, 23), _at(27, 6)), (_at(27, 22), _at(27, 23))]

  # A view of only the small hours still finds the joined event.
  events = await calendar.async_get_events(MagicMock(), _at(27, 1), _at(27, 2))
  assert [(e.start, e.end) for e in events] == [(_at(26, 23), _at(27, 6))]
