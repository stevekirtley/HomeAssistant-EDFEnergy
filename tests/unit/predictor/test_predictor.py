"""Reading the Power Perks Predictor feeds.

These come from somebody else's site, so the cases lean on what happens when the feed is
not what we expect, as much as when it is.
"""
from datetime import timedelta

import pytest
from homeassistant.util.dt import utcnow

from custom_components.edfenergy_uk.const import DATA_PREDICTOR, DOMAIN, PREDICTOR_CACHE_MINUTES
from custom_components.edfenergy_uk.predictor import (
  MAX_OUTLOOK_DAYS,
  MAX_TEXT,
  apply_firm,
  async_get_predictor,
  band_for,
  parse_factors,
  parse_outlook,
  parse_scores,
  parse_tomorrow,
  soften,
)

# Shaped on the live feeds.
OUTLOOK = {
  "generated_at": "2026-10-16T07:40:03+00:00",
  "days": [{
    "date": "2026-10-17", "lead_days": 1, "level": "unlikely", "chance": 0.027,
    "min_price": 72.8,
    "summary": "Not enough surplus expected: moderate winds, around average demand.",
    "factors": {
      "wind": {"text": "Moderate winds", "avg_gw": 9.6, "trend": "down"},
      "solar": {"text": "Good sunshine", "peak_gw": 7.2, "trend": "up"},
      "demand": {"text": "Around average", "trend": "down"},
      "weather": {"text": "Sunny spells", "temp_c": 14},
    },
  }],
}

TOMORROW = {
  "date": "2026-10-17", "status": "firm", "free": False, "marginal": False,
  "windows": [], "free_hours": 0, "cheapest_hour": "12:00", "cheapest_hour_price": 123.01,
  "night_block_possible": False, "source": "N2EX day-ahead hourly auction via Nord Pool",
  "freephase": {"published": True, "slots": 46},
}
TODAY = "2026-10-16"

SCORES = {
  "summary": {"hog_scored_days": 19, "hog_correct": 19, "hog_maybe_days": 3, "hog_maybe_free": 1,
              "outlook_scored_days": 19, "outlook_correct": 19, "unscored_days": 0,
              "verdict_note": "Scored on the call the site was showing.",
              "dayahead_rule_note": "Matched every window."},
  "days": [
    {"date": "2026-12-25", "dow": "Fri", "result": "NO",
     "actual": {"free": False, "windows": [], "confirmed": False, "cheapest": 96.0},
     "verdict": {"free": False, "source": "outlook", "chance": 0.182}, "hit": True},
    {"date": "2026-12-26", "dow": "Sat", "result": "YES",
     "actual": {"free": True, "confirmed": True,
                "windows": [{"start": "23:00", "end": "06:00", "hours": 7, "start_date": "2026-12-26",
                             "end_date": "2026-12-27", "overnight": True}]},
     "verdict": {"free": None, "source": "outlook", "chance": 0.475}, "maybe": True},
    {"date": "2026-12-27", "dow": "Sun", "result": "YES",
     "actual": {"free": True, "confirmed": True, "windows": []},
     "verdict": {"free": True, "source": "dayahead"}, "hit": True},
    {"date": "2026-12-28", "dow": "Mon", "actual": None, "outlook": {}},
  ],
}


# ── The outlook ───────────────────────────────────────────────────────────────

def test_the_week_ahead_is_read():
  outlook = parse_outlook(OUTLOOK)

  assert len(outlook["days"]) == 1
  day = outlook["days"][0]
  assert day["date"] == "2026-10-17"
  assert day["band"] == "Unlikely"

def test_no_percentage_reaches_the_panel():
  # The site does not show one anywhere, and a figure here would be a second opinion on
  # somebody else's model. The day carries words only.
  day = parse_outlook(OUTLOOK)["days"][0]

  assert "chance" not in day
  assert "level" not in day

@pytest.mark.parametrize("chance,expected", [
  # The site's own thresholds, in fractions: <20%, <50%, <70%, then the top band.
  (0.0, "Unlikely"),
  (0.027, "Unlikely"),
  (0.199, "Unlikely"),
  (0.2, "Possible"),
  (0.49, "Possible"),
  (0.5, "Good chance"),
  (0.69, "Good chance"),
  (0.7, "Looks likely"),
  (1.0, "Looks likely"),
])
def test_a_chance_becomes_the_site_s_word(chance, expected):
  assert band_for({"chance": chance})["word"] == expected

def test_the_calibrated_chance_is_used_when_there_is_no_plain_one():
  # Same order of preference the site reads them in.
  assert band_for({"max_p_free_cal": 0.6})["word"] == "Good chance"
  assert band_for({"max_p_free": 0.8})["word"] == "Looks likely"
  assert band_for({"chance": 0.1, "max_p_free_cal": 0.9})["word"] == "Unlikely"

@pytest.mark.parametrize("level,expected", [
  # Without a probability the site falls back to the level, softened on the way out.
  ("likely", "Possible"),
  ("possible", "Outside chance"),
  ("unlikely", "Unlikely"),
])
def test_a_day_with_no_chance_falls_back_to_the_softened_level(level, expected):
  assert band_for({"level": level})["word"] == expected

def test_an_unknown_level_is_shown_as_given():
  # A new level from the site must appear rather than vanish, but it cannot be given a
  # colour we have not thought about.
  band = band_for({"level": "nailed on"})

  assert band["word"] == "nailed on"
  assert band["tone"] is None

def test_a_day_the_feed_said_nothing_about_claims_nothing():
  assert band_for({"date": "2026-10-17"})["word"] is None

def test_a_day_without_a_date_is_dropped():
  # The date is the only thing every row needs; without it there is nothing to label it.
  data = {"days": [{"level": "likely"}, {"date": "2026-10-18", "level": "likely"}]}

  assert [d["date"] for d in parse_outlook(data)["days"]] == ["2026-10-18"]

def test_a_feed_that_grows_is_capped():
  data = {"days": [{"date": f"2026-10-{i:02d}"} for i in range(1, 29)]}

  assert len(parse_outlook(data)["days"]) == MAX_OUTLOOK_DAYS

def test_runaway_text_is_cut_short():
  data = {"days": [{"date": "2026-10-17", "summary": "x" * 5000}]}

  assert len(parse_outlook(data)["days"][0]["summary"]) == MAX_TEXT

@pytest.mark.parametrize("data", [None, {}, {"days": "soon"}, {"days": []}, "not json", 42])
def test_a_feed_that_makes_no_sense_is_nothing(data):
  assert parse_outlook(data) is None


# ── Factors ───────────────────────────────────────────────────────────────────

def test_the_factors_keep_the_site_s_order():
  # Wind first, weather last - the same order the site reads in.
  assert [f["kind"] for f in parse_factors(OUTLOOK["days"][0]["factors"])] == \
    ["wind", "solar", "demand", "weather"]

def test_a_factor_with_no_sentence_is_skipped():
  factors = parse_factors({"wind": {"avg_gw": 9.6}, "solar": {"text": "Good sunshine"}})

  assert [f["kind"] for f in factors] == ["solar"]

def test_an_unexpected_trend_is_dropped_rather_than_drawn():
  # The trend becomes an arrow, so an unknown one would render as nothing useful.
  factors = parse_factors({"wind": {"text": "Windy", "trend": "sideways"}})

  assert factors[0]["trend"] is None

@pytest.mark.parametrize("factors", [None, [], "windy", 7])
def test_factors_that_are_not_factors_are_empty(factors):
  assert parse_factors(factors) == []


# ── Tomorrow ──────────────────────────────────────────────────────────────────

def test_tomorrow_is_read():
  tomorrow = parse_tomorrow(TOMORROW, TODAY)

  assert tomorrow["date"] == "2026-10-17"
  assert tomorrow["status"] == "firm"
  assert tomorrow["free"] == False
  assert tomorrow["cheapest_hour"] == "12:00"
  assert tomorrow["cheapest_hour_price"] == 123.01
  assert tomorrow["freephase_published"] == True
  assert tomorrow["state"] == "no"

# ── the site's reading of the call ─────────────────────────────────────

def test_a_provisional_call_is_not_yet_rather_than_no():
  # The feed leaves `free` null until EDF publish. Reading that as a no had the tab calling
  # a normal day every morning before anyone could know; the site says "not yet".
  data = {**TOMORROW, "status": "provisional", "free": None, "freephase": {"published": False},
          "message": "Not a no until they do."}
  tomorrow = parse_tomorrow(data, TODAY)

  assert tomorrow["free"] is None
  assert tomorrow["state"] == "pending"
  assert tomorrow["message"] == "Not a no until they do."

def test_a_feed_still_holding_today_is_a_settled_call():
  # Between midnight and the morning run the feed describes today, not tomorrow. The site
  # shows "come back later" and quotes today's call in the past tense.
  assert parse_tomorrow(TOMORROW, "2026-10-17")["state"] == "later"
  assert parse_tomorrow(TOMORROW, "2026-10-18")["state"] == "later"

def test_a_free_call_is_yes():
  assert parse_tomorrow({**TOMORROW, "free": True}, TODAY)["state"] == "yes"

def test_a_near_miss_is_close_and_not_a_no():
  data = {**TOMORROW, "marginal": True, "near_hours": ["09:00", "10:00"], "night_block_possible": True,
          "night_avg_price": 11.7}
  tomorrow = parse_tomorrow(data, TODAY)

  assert tomorrow["state"] == "close"
  assert tomorrow["near_hours"] == ["09:00", "10:00"]
  assert tomorrow["night_avg_price"] == 11.7

def test_a_marginal_flag_does_not_outrank_a_yes():
  assert parse_tomorrow({**TOMORROW, "free": True, "marginal": True}, TODAY)["state"] == "yes"

def test_freephase_is_only_published_when_the_feed_says_so():
  assert parse_tomorrow({**TOMORROW, "freephase": {"published": False}}, TODAY)["freephase_published"] == False
  assert parse_tomorrow({**TOMORROW, "freephase": "yes"}, TODAY)["freephase_published"] == False
  assert parse_tomorrow({**TOMORROW, "freephase": None}, TODAY)["freephase_published"] == False

def test_a_free_day_with_windows_is_read():
  data = {**TOMORROW, "free": True, "free_hours": 4,
          "windows": [{"start": "11:00", "end": "15:00", "hours": 4,
                       "start_date": "2026-10-17", "end_date": "2026-10-17",
                       "overnight": False}]}
  tomorrow = parse_tomorrow(data)

  assert tomorrow["free"] == True
  assert tomorrow["windows"] == [{"start": "11:00", "end": "15:00", "hours": 4,
                                  "start_date": "2026-10-17", "end_date": "2026-10-17",
                                  "overnight": False}]

def test_windows_given_as_plain_text_still_work():
  # Guarding the shape rather than assuming it: a string window must not become a blank row.
  tomorrow = parse_tomorrow({**TOMORROW, "windows": ["11:00-15:00"]})

  assert tomorrow["windows"] == [{"start": "11:00-15:00", "end": None, "hours": None,
                                  "start_date": None, "end_date": None,
                                  "overnight": False}]

# ── windows that cross midnight ────────────────────────────────────────

def test_an_overnight_window_keeps_the_flag_and_both_dates():
  # The 23:00 block is the common free window and most of it falls on the day after the
  # one the panel calls tomorrow. Without these fields the panel said "Tomorrow,
  # 23:00 - 06:00" while the site it reads said "overnight".
  data = {**TOMORROW, "free": True, "free_hours": 7,
          "windows": [{"start": "23:00", "end": "06:00", "hours": 7,
                       "start_date": "2026-10-17", "end_date": "2026-10-18",
                       "overnight": True}]}
  window = parse_tomorrow(data)["windows"][0]

  assert window["overnight"] == True
  assert window["start_date"] == "2026-10-17"
  assert window["end_date"] == "2026-10-18"
  assert window["hours"] == 7

def test_a_window_inside_one_day_is_not_overnight():
  data = {**TOMORROW, "windows": [{"start": "11:00", "end": "15:00",
                                   "start_date": "2026-10-17",
                                   "end_date": "2026-10-17", "overnight": False}]}

  assert parse_tomorrow(data)["windows"][0]["overnight"] == False

@pytest.mark.parametrize("value,expected", [
  (True, True),
  (1, True),       # same reading as `free` gives it - unambiguous enough to honour
  (False, False),
  ("yes", False),  # a string is not an answer, however much it looks like one
  ("true", False),
  (None, False),
  (0, False),
])
def test_overnight_is_only_overnight_when_the_feed_says_so(value, expected):
  data = {**TOMORROW, "windows": [{"start": "23:00", "end": "06:00", "overnight": value}]}

  assert parse_tomorrow(data)["windows"][0]["overnight"] == expected

def test_a_window_missing_the_new_fields_is_still_read():
  # The feed gained these fields after the panel shipped, so an older or trimmed payload
  # has to stay readable rather than drop the window.
  data = {**TOMORROW, "windows": [{"start": "23:00", "end": "06:00"}]}
  window = parse_tomorrow(data)["windows"][0]

  assert window["start"] == "23:00"
  assert window["overnight"] == False
  assert window["start_date"] is None
  assert window["hours"] is None

@pytest.mark.parametrize("value,expected", [
  (True, True),
  (1, True),       # unambiguous, and reading it as "not free" would hide a free day
  (False, False),
  (0, False),
  (None, None),    # the feed's "not yet" - neither a yes nor a no
  ("no", None),    # a string is not an answer, and "no" is especially not a yes
  ("true", None),
])
def test_free_is_a_yes_a_no_or_nothing(value, expected):
  assert parse_tomorrow({**TOMORROW, "free": value}, TODAY)["free"] == expected

@pytest.mark.parametrize("data", [None, {}, {"status": "firm"}, "nope"])
def test_tomorrow_without_a_date_is_nothing(data):
  assert parse_tomorrow(data) is None


# ── The record ────────────────────────────────────────────────────────────────

def test_the_record_is_read():
  scores = parse_scores(SCORES)

  # The site's headline is the hog's tally, not the outlook's own.
  assert scores["correct"] == 19
  assert scores["scored_days"] == 19
  assert scores["maybe_days"] == 3
  assert scores["maybe_free"] == 1
  assert scores["note"] == "Scored on the call the site was showing."
  assert len(scores["days"]) == 4

def test_each_day_carries_the_site_s_mark():
  days = {d["date"]: d for d in parse_scores(SCORES)["days"]}

  assert days["2026-12-25"]["mark"] == "Correct"
  assert days["2026-12-25"]["called"] == "not free"
  assert days["2026-12-25"]["free"] == False
  # A day the outlook only called possible is neither right nor wrong on the site.
  assert days["2026-12-26"]["mark"] == "Called possible"
  assert days["2026-12-26"]["called"] == "possible"
  assert days["2026-12-26"]["windows"][0]["overnight"] == True
  assert days["2026-12-27"]["source"] == "dayahead"
  # A day still ahead has nothing to say yet, and must not be read as a no.
  assert days["2026-12-28"]["result"] is None
  assert days["2026-12-28"]["free"] is None
  assert days["2026-12-28"]["mark"] is None

def test_an_unconfirmed_free_day_is_a_maybe_not_a_yes():
  data = {**SCORES, "days": [{"date": "2026-10-10", "result": "MAYBE", "unverified": True,
                              "actual": {"free": True, "confirmed": False}}]}
  day = parse_scores(data)["days"][0]

  assert day["result"] == "MAYBE"
  assert day["mark"] == "Not scored"

def test_an_older_feed_with_only_the_outlook_tally_still_reads():
  data = {"summary": {"outlook_scored_days": 11, "outlook_correct": 10, "dayahead_rule_note": "Old note."}}
  scores = parse_scores(data)

  assert (scores["correct"], scores["scored_days"]) == (10, 11)
  assert scores["note"] == "Old note."


# ── The week ahead once a day is settled ──────────────────────────────────────

def _outlook(*dates):
  return parse_outlook({"days": [{"date": d, "chance": 0.9, "summary": "Conditions look set for free hours: windy."}
                                 for d in dates]})

def test_the_firm_call_replaces_the_model_s_guess_for_its_day():
  tomorrow = parse_tomorrow({**TOMORROW, "free": True,
                             "windows": [{"start": "23:00", "end": "06:00", "overnight": True}]}, TODAY)
  outlook = apply_firm(_outlook("2026-10-17", "2026-10-18"), tomorrow, None)

  assert outlook["days"][0]["firm"]["word"] == "Free power"
  assert outlook["days"][0]["firm"]["published"] == True
  assert outlook["days"][0]["firm"]["windows"][0]["overnight"] == True
  assert outlook["days"][1]["firm"] is None
  # The model's words are still there underneath, as on the site.
  assert outlook["days"][1]["band"] == "Looks likely"

@pytest.mark.parametrize("free,marginal,expected", [
  (True, False, "Free power"),
  (False, True, "Near miss"),
  (False, False, "Normal day"),
])
def test_a_settled_day_reads_as_the_site_s_row(free, marginal, expected):
  tomorrow = parse_tomorrow({**TOMORROW, "free": free, "marginal": marginal}, TODAY)

  assert apply_firm(_outlook("2026-10-17"), tomorrow, None)["days"][0]["firm"]["word"] == expected

def test_a_provisional_call_settles_nothing():
  tomorrow = parse_tomorrow({**TOMORROW, "status": "provisional", "free": None}, TODAY)

  assert apply_firm(_outlook("2026-10-17"), tomorrow, None)["days"][0]["firm"] is None

def test_the_record_settles_a_day_the_call_has_moved_on_from():
  outlook = apply_firm(_outlook("2026-12-26", "2026-12-28"), None, parse_scores(SCORES))

  assert outlook["days"][0]["firm"]["word"] == "Free power"
  assert outlook["days"][1]["firm"] is None

def test_the_firm_call_outranks_the_record():
  tomorrow = parse_tomorrow({**TOMORROW, "date": "2026-12-26", "free": False}, "2026-12-25")
  outlook = apply_firm(_outlook("2026-12-26"), tomorrow, parse_scores(SCORES))

  assert outlook["days"][0]["firm"]["word"] == "Normal day"

def test_no_outlook_is_left_alone():
  assert apply_firm(None, parse_tomorrow(TOMORROW, TODAY), None) is None


# ── The model's words ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("given,expected", [
  ("Conditions look set for free hours: strong winds.", "Conditions could line up for free hours: strong winds."),
  ("There is a chance of free hours if the wind holds.", "An outside chance of free hours if the wind holds."),
  ("Not enough surplus expected.", "Not enough surplus expected."),
  (None, None),
])
def test_the_lead_in_is_softened_as_the_site_softens_it(given, expected):
  assert soften(given) == expected

def test_the_outlook_carries_the_softened_summary_and_the_likely_hours():
  data = {"days": [{"date": "2026-12-27", "chance": 0.8, "likely_hours": [4, 5, 23, "bad", 31, True],
                    "summary": "Conditions look set for free hours: strong winds."}]}
  day = parse_outlook(data)["days"][0]

  assert day["summary"].startswith("Conditions could line up")
  assert day["likely_hours"] == ["04:00", "05:00", "23:00"]

@pytest.mark.parametrize("data", [None, {}, {"summary": "good"}, "nope"])
def test_a_record_without_a_summary_is_nothing(data):
  assert parse_scores(data) is None


# ── Caching ───────────────────────────────────────────────────────────────────

class StubHass:
  def __init__(self):
    self.data = {}

@pytest.mark.asyncio
async def test_the_site_is_asked_once_within_the_cache_window(monkeypatch):
  # Flicking between tabs must not turn into a burst of requests at somebody else's site.
  calls = []
  async def fake_fetch(hass):
    calls.append(1)
    return {"outlook": parse_outlook(OUTLOOK), "tomorrow": None, "scores": None, "site": "s"}
  monkeypatch.setattr("custom_components.edfenergy_uk.predictor.async_fetch_predictor", fake_fetch)
  hass = StubHass()
  now = utcnow()

  first = await async_get_predictor(hass, now)
  second = await async_get_predictor(hass, now + timedelta(minutes=PREDICTOR_CACHE_MINUTES - 1))

  assert len(calls) == 1
  assert first["cached"] == False
  assert second["cached"] == True

@pytest.mark.asyncio
async def test_the_site_is_asked_again_once_the_cache_is_stale(monkeypatch):
  calls = []
  async def fake_fetch(hass):
    calls.append(1)
    return {"outlook": parse_outlook(OUTLOOK), "tomorrow": None, "scores": None, "site": "s"}
  monkeypatch.setattr("custom_components.edfenergy_uk.predictor.async_fetch_predictor", fake_fetch)
  hass = StubHass()
  now = utcnow()

  await async_get_predictor(hass, now)
  await async_get_predictor(hass, now + timedelta(minutes=PREDICTOR_CACHE_MINUTES + 1))

  assert len(calls) == 2

@pytest.mark.asyncio
async def test_a_failed_fetch_is_not_cached(monkeypatch):
  # Otherwise one blip would have the tab insisting the site is down for a quarter of an hour.
  calls = []
  async def fake_fetch(hass):
    calls.append(1)
    return {"outlook": None, "tomorrow": None, "scores": None, "site": "s"}
  monkeypatch.setattr("custom_components.edfenergy_uk.predictor.async_fetch_predictor", fake_fetch)
  hass = StubHass()
  now = utcnow()

  await async_get_predictor(hass, now)
  await async_get_predictor(hass, now + timedelta(seconds=1))

  assert len(calls) == 2
  assert hass.data.get(DOMAIN, {}).get(DATA_PREDICTOR) is None
