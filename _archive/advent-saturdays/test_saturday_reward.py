"""The Saturday reward (advent calendar) draw: reading the status and the enter reply."""
from custom_components.edfenergy_uk.api_client.saturday_reward import (
  parse_saturday_entry,
  parse_saturday_reward_status,
)

PRIZE = {
  "name": "Your free coffee",
  "code": "TESTCODE1",
  "supplier": "Somewhere",
  "expiresOn": "2027-01-31",
  "imageUrl": "https://example.com/prize.png",
  "redemptionInstructions": "Show the code at the till.",
}


def status(today_open=True, saturdays=None, date="2026-12-12"):
  return {
    "today": {"date": date, "opensAt": "00:00", "closesAt": "23:59", "open": today_open},
    "saturdays": saturdays or [],
  }


def test_an_open_saturday_not_yet_entered_can_be_entered():
  result = parse_saturday_reward_status(status(saturdays=[
    {"date": "2026-12-05", "result": "lost", "enteredAt": "2026-12-05T00:59:40Z"},
  ]))

  assert result["can_enter"] is True
  assert result["today_entry"] is None
  assert result["wins"] == 0
  assert result["entries"][0]["won"] is False


def test_open_stays_true_after_entering_so_the_list_decides():
  result = parse_saturday_reward_status(status(saturdays=[
    {"date": "2026-12-12", "result": "won", "enteredAt": "2026-12-12T07:57:18Z", "reward": PRIZE},
    {"date": "2026-12-05", "result": "lost", "enteredAt": "2026-12-05T00:59:40Z"},
  ]))

  assert result["today"]["open"] is True
  assert result["can_enter"] is False
  assert result["today_entry"]["won"] is True
  assert result["today_entry"]["reward"]["code"] == "TESTCODE1"
  assert result["today_entry"]["reward"]["instructions"] == "Show the code at the till."
  assert result["wins"] == 1


def test_a_closed_day_cannot_be_entered():
  result = parse_saturday_reward_status(status(today_open=False, date="2026-12-14"))

  assert result["can_enter"] is False


def test_entries_are_newest_first():
  result = parse_saturday_reward_status(status(saturdays=[
    {"date": "2026-12-05", "result": "lost"},
    {"date": "2026-12-12", "result": "lost"},
  ]))

  assert [e["date"] for e in result["entries"]] == ["2026-12-12", "2026-12-05"]


def test_nothing_readable_is_none():
  assert parse_saturday_reward_status(None) is None
  assert parse_saturday_reward_status("nope") is None


def test_a_losing_enter_reply():
  entry = parse_saturday_entry({"date": "2026-12-12", "result": "lost", "enteredAt": "2026-12-12T08:00:00Z"})

  assert entry["won"] is False
  assert entry["reward"] is None


def test_a_reply_without_a_date_is_unreadable():
  assert parse_saturday_entry({"result": "won"}) is None
  assert parse_saturday_entry(None) is None
