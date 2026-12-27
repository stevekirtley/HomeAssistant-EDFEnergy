"""The Power Perks Predictor tab.

Reads the three feeds behind powerperkspredictor.app and hands them to the panel.

Two things shape this module. First, it is fetched **only while the tab is open** - there
is no coordinator, no polling and no entity, so an install whose owner never opens the tab
never contacts the site. A short cache stops flicking between tabs turning into a burst of
requests. Second, the feeds come from somewhere else, so everything is bounded on the way
in: known shapes only, lists capped, numbers coerced, text trimmed. The panel escapes what
it renders as well - neither check is a reason to skip the other.

The site makes several judgements on top of its feeds before anything reaches the page: a
provisional call is "not yet" rather than a no, a feed still holding today's date is a
settled call rather than tomorrow's, a day the day-ahead call has settled replaces the
model's guess in the week ahead, and the model's lead-in is softened. Those judgements are
made here too, in the same order, so the tab never says something the site would not.

Nothing here is written to an entity, an attribute or the recorder. It is a view of
somebody else's forecast, not state belonging to this account.
"""

import asyncio
import logging
import re

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.dt import now as local_now, utcnow

from .api_client import user_agent_value
from .const import (
  DATA_PREDICTOR,
  DOMAIN,
  INTEGRATION_VERSION,
  POWER_PERKS_PREDICTOR_OUTLOOK_URL,
  POWER_PERKS_PREDICTOR_SCORES_URL,
  POWER_PERKS_PREDICTOR_SITE,
  POWER_PERKS_PREDICTOR_TOMORROW_URL,
  PREDICTOR_CACHE_MINUTES,
)

_LOGGER = logging.getLogger(__name__)

# The outlook runs a week ahead and the record a few weeks back; these are guards against a
# feed that grows unexpectedly, not limits anybody should ever meet.
MAX_OUTLOOK_DAYS = 14
MAX_RECORD_DAYS = 30
MAX_WINDOWS = 12
MAX_HOURS = 24
MAX_TEXT = 240

# How the site turns a probability into words. It does not show a percentage anywhere, and
# putting one here would say something the site deliberately does not - a 3% and a 19% both
# read "Unlikely" there, and the difference is noise the model cannot really support.
# Thresholds are the site's own, in percent, worst to best.
CHANCE_BANDS = (
  (20, "Unlikely", "unlikely"),
  (50, "Possible", "possible"),
  (70, "Good chance", "good"),
)
TOP_BAND = ("Looks likely", "likely")

# When there is no probability to band, the site falls back to the model's level - and
# softens it on the way out, because the level on its own reads more confidently than the
# model warrants. Same mapping here so the two never disagree.
LEVEL_WORDS = {
  "likely": ("Possible", "possible"),
  "possible": ("Outside chance", "possible"),
  "unlikely": ("Unlikely", "unlikely"),
}

# The site rewords the model's lead-in on display, for the same reason. Applied on the way
# in here so the panel never reads more confident than the page it quotes.
SOFTEN = (
  ("Conditions look set for free hours:", "Conditions could line up for free hours:"),
  ("There is a chance of free hours", "An outside chance of free hours"),
)

# What the site puts in a week-ahead row once the day is settled, keyed by how it settled.
FIRM_WORDS = {
  "free": ("Free power", "likely"),
  "near_miss": ("Near miss", "possible"),
  "normal": ("Normal day", "unlikely"),
  "unconfirmed": ("Unconfirmed", "possible"),
}
RESULT_KIND = {"YES": "free", "NO": "normal", "MAYBE": "unconfirmed"}


def _text(value, limit: int = MAX_TEXT) -> str | None:
  if not isinstance(value, str):
    return None
  cleaned = value.strip()
  return cleaned[:limit] if cleaned else None


def _number(value) -> float | None:
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  return round(float(value), 3)


def _count(value) -> int | None:
  number = _number(value)
  return int(number) if number is not None and number >= 0 else None


def _flag(value) -> bool | None:
  """A yes, a no, or nothing. A string is not an answer, however much it looks like one."""
  if value is True or value is False:
    return value
  if isinstance(value, int) and value in (0, 1):
    return value == 1
  return None


def _percent(value) -> float | None:
  """A 0-1 probability as percent. The site stores chances as fractions."""
  number = _number(value)
  if number is None:
    return None
  return max(0.0, min(100.0, number * 100))


def _hours(value) -> list[str]:
  """Hours as the feed gives them - 'HH:MM' strings or whole hours - rendered 'HH:MM'."""
  if not isinstance(value, list):
    return []
  out = []
  for hour in value[:MAX_HOURS]:
    if isinstance(hour, bool):
      continue
    if isinstance(hour, int) and 0 <= hour <= 23:
      out.append("%02d:00" % hour)
    elif isinstance(hour, str) and re.fullmatch(r"\d{2}:\d{2}", hour.strip()):
      out.append(hour.strip())
  return out


def _windows(value) -> list[dict]:
  """Free windows. A block that opens at 23:00 runs into the day after, and the dates say
  which days it actually covers. Dropping them left the panel showing "Tomorrow,
  23:00 - 06:00" for a window that is mostly the night after that, which is both wrong
  and a contradiction of the site the figures came from."""
  if not isinstance(value, list):
    return []
  windows = []
  for window in value[:MAX_WINDOWS]:
    if isinstance(window, dict):
      start, end = _text(window.get("start"), 32), _text(window.get("end"), 32)
      if start or end:
        windows.append({
          "start": start,
          "end": end,
          "hours": _number(window.get("hours")),
          "start_date": _text(window.get("start_date"), 32),
          "end_date": _text(window.get("end_date"), 32),
          "overnight": window.get("overnight") == True,
        })
    elif isinstance(window, str):
      text = _text(window, 32)
      if text:
        windows.append({
          "start": text, "end": None, "hours": None,
          "start_date": None, "end_date": None, "overnight": False,
        })
  return windows


def soften(summary: str | None) -> str | None:
  if summary is None:
    return None
  for confident, softer in SOFTEN:
    if summary.startswith(confident):
      return softer + summary[len(confident):]
  return summary


def band_for(day) -> dict:
  """The words the site would show for a day, never a number.

  Reads the same fields in the same order the site does, so a day reads the same in both
  places. Falls back to the softened level word, and finally to nothing at all rather than
  inventing a confidence for a day the feed said nothing about.
  """
  if not isinstance(day, dict):
    return {"word": None, "tone": None}

  chance = None
  for key in ("chance", "max_p_free_cal", "max_p_free"):
    chance = _percent(day.get(key))
    if chance is not None:
      break

  if chance is not None:
    for threshold, word, tone in CHANCE_BANDS:
      if chance < threshold:
        return {"word": word, "tone": tone}
    return {"word": TOP_BAND[0], "tone": TOP_BAND[1]}

  level = _text(day.get("level"), 32)
  if level is None:
    return {"word": None, "tone": None}
  word, tone = LEVEL_WORDS.get(level.lower(), (level, None))
  return {"word": word, "tone": tone}


def parse_factors(factors) -> list[dict]:
  """The wind/solar/demand/weather lines, in the order the site shows them.

  Each is reduced to the sentence and the trend; the raw gigawatt figures are left behind
  because the panel has no room for them and the sentence already says it.
  """
  if not isinstance(factors, dict):
    return []

  out = []
  for key in ("wind", "solar", "demand", "weather"):
    value = factors.get(key)
    if not isinstance(value, dict):
      continue
    text = _text(value.get("text"))
    if text is None:
      continue
    trend = value.get("trend")
    out.append({
      "kind": key,
      "text": text,
      "trend": trend if trend in ("up", "down", "flat") else None,
    })
  return out


def parse_outlook(data) -> dict | None:
  """The week ahead: one entry per day with its band, softened reasoning and likely hours."""
  if not isinstance(data, dict):
    return None
  days_in = data.get("days")
  if not isinstance(days_in, list):
    return None

  days = []
  for day in days_in[:MAX_OUTLOOK_DAYS]:
    if not isinstance(day, dict):
      continue
    date = _text(day.get("date"), 32)
    if date is None:
      continue
    band = band_for(day)
    days.append({
      "date": date,
      # Words only. The percentage is deliberately not carried through to the panel - the
      # site does not show one, and a figure here would be a second opinion on his own
      # model that nobody asked for.
      "band": band["word"],
      "tone": band["tone"],
      "summary": soften(_text(day.get("summary"))),
      "factors": parse_factors(day.get("factors")),
      "likely_hours": _hours(day.get("likely_hours")),
      "min_price": _number(day.get("min_price")),
      # Filled in by apply_firm once the day-ahead call or the record has settled the day.
      "firm": None,
    })

  if not days:
    return None
  return {"generated_at": _text(data.get("generated_at"), 64), "days": days}


def state_for(tomorrow: dict, today: str) -> str:
  """The site's own reading of the day-ahead feed, in its order.

  A feed still holding today's date is yesterday's call, settled: "come back later". A call
  that is not firm is "not yet" - never a no, because EDF have gone free on days the
  auction cleared above zero, so nothing is a no until they publish. Then yes, a near miss
  where the auction came close, or no.
  """
  if tomorrow["date"] <= today:
    return "later"
  if tomorrow["status"] != "firm":
    return "pending"
  if tomorrow["free"]:
    return "yes"
  return "close" if tomorrow["marginal"] else "no"


def parse_tomorrow(data, today: str | None = None) -> dict | None:
  """Tomorrow's call, and the firm one once EDF have published their FreePhase rates.

  `free` is three-way: the feed leaves it null while the call is provisional, and reading
  that as "not free" had the tab calling a no every morning before EDF had published.
  """
  if not isinstance(data, dict):
    return None
  date = _text(data.get("date"), 32)
  if date is None:
    return None

  freephase = data.get("freephase")
  tomorrow = {
    "date": date,
    "status": _text(data.get("status"), 32),
    "free": _flag(data.get("free")),
    "marginal": data.get("marginal") == True,
    "free_hours": _number(data.get("free_hours")),
    "windows": _windows(data.get("windows")),
    "cheapest_hour": _text(data.get("cheapest_hour"), 16),
    # In £/MWh, as the auction clears. The site says so; a bare number here was read as pence.
    "cheapest_hour_price": _number(data.get("cheapest_hour_price")),
    "near_hours": _hours(data.get("near_hours")),
    "night_block_possible": data.get("night_block_possible") == True,
    "night_avg_price": _number(data.get("night_avg_price")),
    "freephase_published": isinstance(freephase, dict) and freephase.get("published") == True,
    "message": _text(data.get("message")),
    "generated_at": _text(data.get("generated_at"), 64),
    "source": _text(data.get("source")),
  }
  tomorrow["state"] = state_for(tomorrow, today or local_now().date().isoformat())
  return tomorrow


def parse_scores(data) -> dict | None:
  """How the predictor has actually done, which is the bit that earns the rest of it.

  The headline is the site's own: the hog's tally, which judges each day on the call the
  page was showing before the answer was known. A day the outlook only called possible is
  neither right nor wrong there and is reported as such, not folded into either side.
  """
  if not isinstance(data, dict):
    return None
  summary = data.get("summary")
  if not isinstance(summary, dict):
    return None

  days = []
  days_in = data.get("days") if isinstance(data.get("days"), list) else []
  for day in days_in[:MAX_RECORD_DAYS]:
    if not isinstance(day, dict):
      continue
    date = _text(day.get("date"), 32)
    if date is None:
      continue
    actual = day.get("actual") if isinstance(day.get("actual"), dict) else {}
    verdict = day.get("verdict") if isinstance(day.get("verdict"), dict) else None
    result = _text(day.get("result"), 8)
    hit = _flag(day.get("hit"))
    mark = ("Correct" if hit is True else "Wrong" if hit is False
            else "Called possible" if day.get("maybe") == True
            else "Not scored" if day.get("unverified") == True else None)
    called = None
    if verdict is not None:
      called = {True: "free", False: "not free", None: "possible"}[_flag(verdict.get("free"))]
    days.append({
      "date": date,
      "dow": _text(day.get("dow"), 8),
      "result": result if result in RESULT_KIND else None,
      "free": _flag(actual.get("free")),
      "confirmed": actual.get("confirmed") == True,
      "windows": _windows(actual.get("windows")),
      "cheapest": _number(actual.get("cheapest")),
      "mark": mark,
      "called": called,
      "source": _text(verdict.get("source"), 16) if verdict else None,
    })

  scored = _count(summary.get("hog_scored_days"))
  correct = _count(summary.get("hog_correct"))
  if scored is None:
    # Older feeds only had the outlook's own tally.
    scored, correct = _count(summary.get("outlook_scored_days")), _count(summary.get("outlook_correct"))
  return {
    "scored_days": scored,
    "correct": correct,
    "maybe_days": _count(summary.get("hog_maybe_days")) or 0,
    "maybe_free": _count(summary.get("hog_maybe_free")) or 0,
    "unscored_days": _count(summary.get("unscored_days")) or 0,
    "note": _text(summary.get("verdict_note"), 400) or _text(summary.get("dayahead_rule_note"), 400),
    "unverified_note": _text(summary.get("unverified_note"), 400),
    "days": days,
  }


def apply_firm(outlook, tomorrow, scores):
  """Once a day is settled, the site's week-ahead row shows the settled call rather than the
  model's guess: the firm day-ahead call for the day it covers, otherwise the record's
  result. Same here, same order, so the two never show different words for one day."""
  if not outlook:
    return outlook
  record = {d["date"]: d for d in (scores or {}).get("days", []) if d.get("result")}
  for day in outlook["days"]:
    if tomorrow and tomorrow["status"] == "firm" and tomorrow["date"] == day["date"]:
      kind = "free" if tomorrow["free"] else ("near_miss" if tomorrow["marginal"] else "normal")
      word, tone = FIRM_WORDS[kind]
      day["firm"] = {"kind": kind, "word": word, "tone": tone, "windows": tomorrow["windows"],
                     "cheapest_hour_price": tomorrow["cheapest_hour_price"],
                     "published": tomorrow["freephase_published"]}
    elif day["date"] in record:
      settled = record[day["date"]]
      kind = RESULT_KIND[settled["result"]]
      word, tone = FIRM_WORDS[kind]
      day["firm"] = {"kind": kind, "word": word, "tone": tone, "windows": settled["windows"],
                     "cheapest_hour_price": settled["cheapest"], "published": None}
  return outlook


async def _async_get_json(session, url: str):
  headers = {"User-Agent": f"{user_agent_value}/{INTEGRATION_VERSION}"}
  try:
    async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as response:
      if response.status != 200:
        _LOGGER.debug("Predictor feed %s returned HTTP %s", url, response.status)
        return None
      return await response.json(content_type=None)
  except Exception as e:
    # The tab says it could not reach the site; there is nothing here worth a warning in
    # somebody's log, because nothing depends on it.
    _LOGGER.debug("Predictor feed %s unavailable (%s)", url, e)
    return None


async def async_fetch_predictor(hass) -> dict:
  """Fetch the three feeds together and reduce them to what the tab draws."""
  session = async_get_clientsession(hass)
  outlook, tomorrow, scores = await asyncio.gather(
    _async_get_json(session, POWER_PERKS_PREDICTOR_OUTLOOK_URL),
    _async_get_json(session, POWER_PERKS_PREDICTOR_TOMORROW_URL),
    _async_get_json(session, POWER_PERKS_PREDICTOR_SCORES_URL),
  )
  tomorrow, scores = parse_tomorrow(tomorrow), parse_scores(scores)

  return {
    "outlook": apply_firm(parse_outlook(outlook), tomorrow, scores),
    "tomorrow": tomorrow,
    "scores": scores,
    "site": POWER_PERKS_PREDICTOR_SITE,
  }


async def async_get_predictor(hass, current=None) -> dict:
  """The cached answer, refetched when it is older than the cache window.

  A cache miss is the only thing that reaches the site, so opening the tab repeatedly, or
  flicking between tabs, costs one request a quarter of an hour at most.
  """
  current = current or utcnow()
  store = hass.data.setdefault(DOMAIN, {})
  cached = store.get(DATA_PREDICTOR)

  if cached is not None:
    age = (current - cached["fetched_at"]).total_seconds()
    if age < PREDICTOR_CACHE_MINUTES * 60:
      return {**cached["data"], "cached": True}

  data = await async_fetch_predictor(hass)
  # Only a fetch that found something is cached, so a blip does not stick around for a
  # quarter of an hour pretending the site is down.
  if data.get("outlook") is not None or data.get("tomorrow") is not None:
    store[DATA_PREDICTOR] = {"fetched_at": current, "data": data}
  return {**data, "cached": False}
