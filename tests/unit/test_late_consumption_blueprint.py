from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from jinja2.nativetypes import NativeEnvironment


NOW = datetime(2027, 1, 3, 12, tzinfo=timezone.utc)
ENTITY = "sensor.edf_previous_consumption"


class BlueprintLoader(yaml.SafeLoader):
  pass


BlueprintLoader.add_constructor("!input", lambda loader, node: loader.construct_scalar(node))


@pytest.fixture
def blueprint():
  path = Path(__file__).parents[2] / "_docs" / "blueprints" / "edf_energy_late_consumption_data.yaml"
  return yaml.load(path.read_text(), Loader=BlueprintLoader)


def evaluate(blueprint, *, latest=None, charges=None, baseline=None, switch=None,
             alert=48, grace=48):
  def as_datetime(value):
    if isinstance(value, datetime):
      return value
    return datetime.fromisoformat(value) if value else None

  env = NativeEnvironment()
  context = {
    "now": lambda: NOW,
    "as_datetime": as_datetime,
    "state_attr": lambda entity, key: {"latest_consumption_timestamp": latest, "charges": charges}.get(key),
    "states": {ENTITY: SimpleNamespace(last_updated=baseline)} if baseline else {},
    "previous_accumulative_consumption_entity": ENTITY,
    "alert_hours": alert,
    "initial_grace_hours": grace,
    "switch_over_at": switch,
    "energy_source": "Electricity",
  }
  for key, template in blueprint["variables"].items():
    context[key] = env.from_string(template).render(**context)
  triggered = env.from_string(blueprint["trigger"][0]["value_template"]).render(**context)
  return triggered, context


def test_no_readings_before_grace_do_not_alert(blueprint):
  triggered, _ = evaluate(blueprint, switch=(NOW - timedelta(hours=47)).isoformat())
  assert triggered is False


def test_no_readings_alert_at_grace_and_keep_switch_time_over_restarts(blueprint):
  triggered, context = evaluate(blueprint, switch=(NOW - timedelta(hours=48)).isoformat(),
                                baseline=NOW - timedelta(minutes=5))
  assert triggered is True
  assert "no readings" in str(context["message"]) or "not arrived" in str(context["message"])


def test_no_readings_use_entity_timestamp_if_switch_time_not_provided(blueprint):
  triggered, _ = evaluate(blueprint, baseline=NOW - timedelta(days=3))
  assert triggered is True


def test_no_readings_and_no_baseline_do_not_alert(blueprint):
  triggered, _ = evaluate(blueprint)
  assert triggered is False


def test_stale_readings_across_midnight_use_total_seconds(blueprint):
  triggered, context = evaluate(blueprint, latest=NOW - timedelta(hours=49))
  assert triggered is True
  assert context["hours_since"] == 49


def test_recent_partial_day_reading_takes_precedence_over_charges(blueprint):
  triggered, context = evaluate(blueprint, latest=NOW - timedelta(hours=3),
                                charges=[{"end": NOW - timedelta(days=3)}])
  assert triggered is False
  assert context["hours_since"] == 3


def test_legacy_charge_fallback_and_custom_alert_hours(blueprint):
  triggered, context = evaluate(blueprint, charges=[{"end": NOW - timedelta(hours=25)}],
                                alert=24)
  assert triggered is True
  assert context["hours_since"] == 25
