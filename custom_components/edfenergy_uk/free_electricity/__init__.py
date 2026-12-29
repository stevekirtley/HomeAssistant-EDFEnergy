from datetime import datetime

from ..api_client.free_electricity_sessions import FreeElectricitySession


def current_free_electricity_session_event(current_date: datetime, events: list[FreeElectricitySession]) -> FreeElectricitySession | None:
  if events is not None:
    for event in events:
      if event.start <= current_date and event.end >= current_date:
        return event
  return None


def get_next_free_electricity_session_event(current_date: datetime, events: list[FreeElectricitySession]) -> FreeElectricitySession | None:
  next_event = None
  if events is not None:
    for event in events:
      if event.start > current_date and (next_event is None or event.start < next_event.start):
        next_event = event
  return next_event


def join_back_to_back_free_electricity_sessions(events: list[FreeElectricitySession] | None) -> list[FreeElectricitySession]:
  """Sessions that meet or overlap, joined into one continuous window.

  The relay publishes an overnight window as two sessions either side of midnight, because
  Predbat drops a session that started before today's midnight. An automation wants the window
  as EDF announced it, though: 23:00-06:00, not a calendar that goes off at midnight and an end
  time that jumps from 00:00 to 06:00. So the calendar and the next session sensors read this
  joined list, while the session events entity keeps the split for Predbat.

  A joined window keeps the code of its first part. Its source is the parts' source, or their
  sources in time order when they differ. A session that touches no other is returned as is.
  """
  if not events:
    return []

  ordered = sorted(events, key=lambda s: (s.start, s.end))
  joined: list[FreeElectricitySession] = []
  group = [ordered[0]]
  group_end = ordered[0].end
  for session in ordered[1:]:
    if session.start <= group_end:
      group.append(session)
      group_end = max(group_end, session.end)
    else:
      joined.append(_join_group(group, group_end))
      group = [session]
      group_end = session.end
  joined.append(_join_group(group, group_end))
  return joined


def _join_group(group: list[FreeElectricitySession], end: datetime) -> FreeElectricitySession:
  if len(group) == 1:
    return group[0]
  sources = list(dict.fromkeys(s.source for s in group))
  return FreeElectricitySession(group[0].code, group[0].start, end, ", ".join(sources))


def current_or_next_free_electricity_session_event(current_date: datetime, events: list[FreeElectricitySession]) -> FreeElectricitySession | None:
  """The session in progress, or failing that the next one to start.

  This is what an automation planning around a free window wants: while a window is open it
  is the window, and otherwise it is the one to prepare for.
  """
  current = current_free_electricity_session_event(current_date, events)
  if current is not None:
    return current
  return get_next_free_electricity_session_event(current_date, events)
