"""EDF's Saturday reward: the advent calendar run through December 2026.

Each Saturday there is one door to open. Opening it is an instant draw - the reply says
there and then whether it won, and if it did, what the prize is and the code to claim it
with. There is nothing to book and nothing to choose.

Two calls under the Flextras part of `cus-event`:

  GET  flextras/saturday-reward/{account}/status
  POST flextras/saturday-reward/{account}/enter    (no body)

The status lists every Saturday entered so far, wins carrying the full prize, so it is
the whole of the app's "My prizes" screen. `today.open` says whether today's draw is
running at all; it stays true after the door has been opened, so whether it has been
opened is read from today's date turning up in the list.
"""


def _parse_reward(reward) -> dict | None:
  if not isinstance(reward, dict):
    return None
  return {
    "name": reward.get("name"),
    "code": reward.get("code"),
    "supplier": reward.get("supplier"),
    "expires_on": reward.get("expiresOn"),
    "image_url": reward.get("imageUrl"),
    "instructions": reward.get("redemptionInstructions"),
  }


def parse_saturday_entry(entry) -> dict | None:
  """One Saturday's result, from either the status list or the enter reply."""
  if not isinstance(entry, dict) or not isinstance(entry.get("date"), str):
    return None
  result = entry.get("result")
  reward = _parse_reward(entry.get("reward"))
  return {
    "date": entry["date"],
    "result": result,
    # A win is a win if EDF say so; a prize turning up without the word is treated the
    # same, since the prize is the part anybody cares about.
    "won": result == "won" or reward is not None,
    "entered_at": entry.get("enteredAt"),
    "reward": reward,
  }


def parse_saturday_reward_status(data) -> dict | None:
  """The status reply, shaped for the panel. None when there is nothing readable."""
  if not isinstance(data, dict):
    return None

  today = data.get("today") if isinstance(data.get("today"), dict) else None
  entries = [e for e in (parse_saturday_entry(x) for x in data.get("saturdays") or []) if e]
  entries.sort(key=lambda e: e["date"], reverse=True)

  today_date = today.get("date") if today else None
  today_entry = next((e for e in entries if e["date"] == today_date), None) if today_date else None
  is_open = bool(today and today.get("open") is True)

  return {
    "today": {
      "date": today_date,
      "open": is_open,
      "opens_at": today.get("opensAt") if today else None,
      "closes_at": today.get("closesAt") if today else None,
    } if today else None,
    # The one thing the panel's button hangs on.
    "can_enter": is_open and today_entry is None,
    "today_entry": today_entry,
    "entries": entries,
    "wins": sum(1 for e in entries if e["won"]),
  }
