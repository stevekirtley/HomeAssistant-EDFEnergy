"""One-tap smart charging presets: buttons that set the charge target or the ready-by time.

Made for CarPlay and Android Auto. The Home Assistant app can only put buttons, scripts,
scenes and simple switches on a car's screen, and neither the charge target (a number) nor
the ready-by time (a select) is one of those, so neither could be changed from the car.
Each preset is a button that sets one of them to a fixed value.

Off unless asked for: the presets come from two text fields in the integration's options,
both empty to begin with, and a button exists for each value listed there.
"""
import re

# The charger's own limits - the same ones the charge target entity enforces.
CHARGE_TARGET_MIN = 10
CHARGE_TARGET_MAX = 100
CHARGE_TARGET_STEP = 1

# Enough to choose from without the car's screen turning into a wall of buttons.
MAX_PRESETS = 6


def ready_by_options() -> list[str]:
  """The times EDF accept for ready-by, as the ready-by select offers them: 04:00 to 11:00."""
  options = []
  minutes = 4 * 60
  while minutes <= 11 * 60:
    options.append(f"{minutes // 60:02}:{minutes % 60:02}")
    minutes += 30
  return options


def _split(text: str | None) -> list[str]:
  return [part for part in re.split(r"[,\s]+", (text or "").strip()) if part]


def parse_charge_target_presets(text: str | None) -> list[int]:
  """'60, 80, 100' as [60, 80, 100]. Raises ValueError, with a message to show, if any won't do."""
  values = []
  for part in _split(text):
    cleaned = part.rstrip("%")
    if not re.fullmatch(r"\d+", cleaned):
      raise ValueError(f"'{part}' isn't a whole percentage")
    value = int(cleaned)
    if value < CHARGE_TARGET_MIN or value > CHARGE_TARGET_MAX:
      raise ValueError(f"{value}% is outside {CHARGE_TARGET_MIN}% to {CHARGE_TARGET_MAX}%")
    if value % CHARGE_TARGET_STEP != 0:
      raise ValueError(f"{value}% isn't a multiple of {CHARGE_TARGET_STEP}%")
    if value not in values:
      values.append(value)

  if len(values) > MAX_PRESETS:
    raise ValueError(f"Choose up to {MAX_PRESETS} charge targets")
  return sorted(values)


def parse_ready_by_presets(text: str | None) -> list[str]:
  """'6:00, 07:30' as ['06:00', '07:30']. Raises ValueError, with a message to show, if any won't do."""
  allowed = ready_by_options()
  values = []
  for part in _split(text):
    match = re.fullmatch(r"(\d{1,2})(?::?(\d{2}))?", part)
    if match is None:
      raise ValueError(f"'{part}' isn't a time - use HH:MM, such as 07:00")
    value = f"{int(match.group(1)):02}:{match.group(2) or '00'}"
    if value not in allowed:
      raise ValueError(f"{value} isn't a ready-by time EDF accept - choose from {allowed[0]} to {allowed[-1]} on the hour or half hour")
    if value not in values:
      values.append(value)

  if len(values) > MAX_PRESETS:
    raise ValueError(f"Choose up to {MAX_PRESETS} ready-by times")
  return sorted(values)


def charge_target_preset_unique_id(device_id: str, value: int) -> str:
  return f"edf_energy_{device_id}_intelligent_charge_target_preset_{value}"


def ready_by_preset_unique_id(device_id: str, value: str) -> str:
  return f"edf_energy_{device_id}_intelligent_ready_by_preset_{value.replace(':', '')}"


def is_preset_unique_id(unique_id: str) -> bool:
  return "_intelligent_charge_target_preset_" in unique_id or "_intelligent_ready_by_preset_" in unique_id
