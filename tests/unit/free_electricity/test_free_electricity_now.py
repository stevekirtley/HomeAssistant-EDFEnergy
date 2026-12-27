from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from custom_components.edfenergy_uk.api_client.free_electricity_sessions import FreeElectricitySession
from custom_components.edfenergy_uk.sunday_saver.binary_sensor import EDFEnergySundaySaverFreeElectricity

ACCOUNT_ID = "A-12345"
MODULE = "custom_components.edfenergy_uk.sunday_saver.binary_sensor"

# Power Perks split at midnight, the way the feed publishes an overnight window.
START = datetime(2026, 12, 26, 23, 0, tzinfo=timezone.utc)
MIDNIGHT = datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)
END = datetime(2026, 12, 27, 6, 0, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)


def _session(start, end, source="power_perks"):
  return FreeElectricitySession(f"{source}_{start:%Y%m%d%H%M}", start, end, source)


OVERNIGHT = [_session(START, MIDNIGHT), _session(MIDNIGHT, END)]


class Harness:
  """The sensor on a clock the test controls, firing point-in-time triggers as time passes."""

  def __init__(self, at, sessions, sunday_saver=None, has_sessions_coordinator=True):
    self.now = at
    self.pending = []
    self.writes = []
    self.hass = MagicMock()
    self.hass.states.get.return_value = None
    self.sessions_coordinator = None
    if has_sessions_coordinator:
      self.sessions_coordinator = MagicMock()
      self.sessions_coordinator.data = None if sessions is None else SimpleNamespace(events=sessions)
    self.sunday_saver_coordinator = MagicMock()
    self.sunday_saver_coordinator.data = sunday_saver
    self.entity = EDFEnergySundaySaverFreeElectricity(
      self.hass, self.sunday_saver_coordinator, self.sessions_coordinator, ACCOUNT_ID
    )
    self.entity.hass = self.hass
    self.entity.async_write_ha_state = lambda: self.writes.append((self.now, self.entity.is_on))

  def track(self, _hass, action, when):
    item = (when, action)
    self.pending.append(item)

    def cancel():
      if item in self.pending:
        self.pending.remove(item)
    return cancel

  async def add(self):
    await self.entity.async_added_to_hass()
    return self

  def advance(self, to):
    while True:
      due = sorted((i for i in self.pending if i[0] <= to), key=lambda i: i[0])
      if not due:
        break
      self.pending.remove(due[0])
      self.now = due[0][0]
      due[0][1](self.now)
    self.now = to

  def publish_sessions(self, sessions):
    self.sessions_coordinator.data = SimpleNamespace(events=sessions)
    self.sessions_coordinator.async_add_listener.call_args.args[0]()


@pytest.fixture
def harness():
  patches = []

  async def _create(*args, **kwargs):
    h = Harness(*args, **kwargs)
    for name, value in (
      ("ha_now", lambda: h.now),
      ("async_track_point_in_time", h.track),
      ("async_track_time_change", MagicMock()),
      ("async_track_state_change_event", MagicMock()),
    ):
      p = patch(f"{MODULE}.{name}", value)
      p.start()
      patches.append(p)
    return await h.add()

  yield _create
  for p in patches:
    p.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["power_perks", "flextras_hours", "free_energy_event", "sunday_saver"])
async def test_on_during_a_session_from_any_source(harness, source):
  h = await harness(START - SECOND, [_session(START, END, source)])
  assert h.entity.is_on is False

  h.advance(START)
  assert h.entity.is_on is True

  h.advance(END - SECOND)
  assert h.entity.is_on is True

  h.advance(END)
  assert h.entity.is_on is False
  assert h.writes[-2:] == [(START, True), (END, False)]


@pytest.mark.asyncio
async def test_stays_on_across_back_to_back_sessions(harness):
  h = await harness(START - SECOND, OVERNIGHT)

  h.advance(END + SECOND)

  assert [w for w in h.writes if w[0] >= START] == [(START, True), (END, False)]


@pytest.mark.asyncio
async def test_on_when_added_part_way_through_a_session(harness):
  h = await harness(MIDNIGHT + timedelta(hours=1), OVERNIGHT)
  assert h.entity.is_on is True

  h.advance(END)
  assert h.entity.is_on is False


@pytest.mark.asyncio
async def test_follows_sessions_published_after_it_was_added(harness):
  h = await harness(START - timedelta(hours=1), None)
  assert h.pending == []

  h.publish_sessions(OVERNIGHT)
  assert h.entity.is_on is False
  h.advance(START)
  assert h.entity.is_on is True


@pytest.mark.asyncio
async def test_does_not_turn_on_for_a_session_withdrawn_before_it_starts(harness):
  h = await harness(START - timedelta(hours=1), OVERNIGHT)

  h.publish_sessions([])
  h.advance(END)

  assert h.entity.is_on is False
  assert all(is_on is False for _, is_on in h.writes)


@pytest.mark.asyncio
async def test_unchanged_sessions_do_not_write_state(harness):
  h = await harness(START + SECOND, OVERNIGHT)
  writes = len(h.writes)

  h.publish_sessions(OVERNIGHT)

  assert len(h.writes) == writes
  assert len(h.pending) == 1


@pytest.mark.asyncio
async def test_stays_on_when_sunday_saver_ends_inside_another_session(harness):
  sunday_saver = SimpleNamespace(has_event=True, start=START, end=MIDNIGHT)
  h = await harness(START - SECOND, [_session(START, END)], sunday_saver=sunday_saver)

  h.advance(MIDNIGHT)

  assert h.entity.is_on is True
  assert all(is_on for at, is_on in h.writes if at >= START)


@pytest.mark.asyncio
async def test_sunday_saver_still_works_without_the_sessions_coordinator(harness):
  sunday_saver = SimpleNamespace(has_event=True, start=START, end=END)
  h = await harness(START - SECOND, None, sunday_saver=sunday_saver, has_sessions_coordinator=False)

  h.advance(START)
  assert h.entity.is_on is True

  h.advance(END)
  assert h.entity.is_on is False


@pytest.mark.asyncio
async def test_stops_listening_when_removed(harness):
  h = await harness(START - SECOND, OVERNIGHT)
  remove_listener = h.sessions_coordinator.async_add_listener.return_value

  await h.entity.async_will_remove_from_hass()

  remove_listener.assert_called_once()
  assert h.pending == []
