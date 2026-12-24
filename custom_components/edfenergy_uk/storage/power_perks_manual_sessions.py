"""Power Perks sessions registered by hand, kept across restarts and reloads.

They used to be held in memory only (#74). The sessions history on disk still had one after a
restart, but nothing vouched for it any more, so the feed took it for a session the relay had
withdrawn and dropped it before it began. In the history a hand-registered session looks just
like a relayed one - same source, same code - so the list has to be kept on its own.

Only sessions still to finish are worth keeping: once one has started the history holds it
whatever the feed says, so finished ones are dropped rather than left to pile up.
"""
import logging
from datetime import datetime

from homeassistant.helpers import storage

from ..api_client.free_electricity_sessions import FreeElectricitySession
from .free_electricity_sessions_history import session_from_dict, session_to_dict

_LOGGER = logging.getLogger(__name__)


def _store(hass, account_id: str):
  return storage.Store(hass, "1", f"edf_energy.power_perks_manual_sessions_{account_id}")


def unfinished(sessions: list[FreeElectricitySession], current: datetime) -> list[FreeElectricitySession]:
  return sorted((s for s in sessions if s.end > current), key=lambda s: s.start)


async def async_load_manual_sessions(hass, account_id: str, current: datetime) -> list[FreeElectricitySession]:
  try:
    data = await _store(hass, account_id).async_load()
  except Exception as err:
    _LOGGER.warning("Could not read the hand-registered Power Perks sessions for %s: %s", account_id, err)
    return []
  sessions = []
  for item in (data or {}).get("sessions", []):
    try:
      sessions.append(session_from_dict(item))
    except (KeyError, TypeError, ValueError):
      continue
  return unfinished([s for s in sessions if s.start is not None and s.end is not None], current)


async def async_save_manual_sessions(hass, account_id: str, sessions: list[FreeElectricitySession]):
  await _store(hass, account_id).async_save({"sessions": [session_to_dict(s) for s in sessions]})
