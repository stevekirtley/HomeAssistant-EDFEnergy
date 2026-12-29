# Free Electricity Sessions

Free electricity sessions reach EDF customers through several schemes - Sunday Saver, Power Perks, and one-off events such as the World Cup windows. The entities on this page are the merged view: every session, whatever its source, in one place. Each session carries a `source` of `sunday_saver`, `power_perks`, `football` or `football_et`.

Power Perks sessions come from a relay that parses EDF's announcement text, because EDF publish them nowhere else; see the `register_power_perks_session` action in [services](../services.md#power-perks) for adding one by hand.

## Next Free Electricity Session Start

`sensor.edf_energy_{{ACCOUNT_ID}}_next_free_electricity_session_start`

When the current or next free electricity session starts, from any source. While a session is in progress this is that session's start; otherwise it is the start of the next one to come. `unknown` when nothing is scheduled.

This is the sensor to build automations on when you want to prepare for a free window without caring which scheme is running it - for example, skipping an overnight paid charge when a free window starts within the next 24 hours.

Sessions that run back to back count as one window. An overnight Power Perks window published as 23:00-00:00 and 00:00-06:00 reads as 23:00 to 06:00 all night, so the end doesn't jump from midnight to 06:00 as the day rolls over. A joined window keeps the code of its first part; if its parts come from different schemes, `source` lists them in time order, separated by commas.

| Attribute | Type | Description |
|-----------|------|-------------|
| `code` | `string` | The session's unique code |
| `source` | `string` | Which scheme the session belongs to, or schemes for back-to-back sessions from more than one |
| `start` | `datetime` | When the session starts |
| `end` | `datetime` | When the session ends |
| `duration_in_minutes` | `float` | The length of the session |
| `is_active` | `boolean` | Whether the session is in progress now |

## Next Free Electricity Session End

`sensor.edf_energy_{{ACCOUNT_ID}}_next_free_electricity_session_end`

When the current or next free electricity session ends. Same selection rule and attributes as the start sensor.

## Free Electricity Session

`calendar.edf_energy_{{ACCOUNT_ID}}_free_electricity_session`

A calendar of every known session, on while one is in progress. Sessions already finished today stay on the calendar until the day rolls over.

Back-to-back sessions show as one event, the same as on the session sensors, so the calendar stays on through midnight during an overnight window instead of going off at 00:00.

## Free Electricity Now

`binary_sensor.edf_energy_{{ACCOUNT_ID}}_free_electricity_now`

On while a free electricity session is in progress, from any source. It stays on across back-to-back sessions, such as an overnight Power Perks window that is split at midnight.

## Free Electricity Session Events

`event.edf_energy_{{ACCOUNT_ID}}_free_electricity_session_events`

Fires whenever the set of sessions changes, and hourly as a heartbeat. Its `events` attribute lists today's and upcoming sessions in the same shape as the upstream Octopus Energy integration, so tools built for that, such as Predbat, work unchanged. Unlike the calendar and the session sensors it keeps back-to-back sessions apart, so an overnight window appears as its two halves either side of midnight; Predbat ignores a session that started before today's midnight. `free_electricity_windows` carries the last 60 days of history for the panel.

## Free Energy Event

`sensor.edf_energy_{{ACCOUNT_ID}}_free_energy_event`

EDF's free energy events are one-off blocks of free electricity booked into a fixed slot. The first is Christmas 2026: eight free hours, as one of four slots (midnight to 8am or 8am to 4pm, on Christmas Day or Boxing Day), bookable in the app until 11:59pm on 23 December. The booked slot is published through the sessions feed above like any other free electricity, so the calendar, the session sensors and the session events all carry it, with `free_energy_event` as the source.

The state is when the booked slot starts, or unknown if nothing is booked or no event is on offer. The slot can be booked or moved from Home Assistant with the [`book_free_energy_event`](../services.md#edfenergy_ukbook_free_energy_event) action, or from the Perks tab of the panel.

| Attribute | Type | Description |
|-----------|------|-------------|
| `active` | `boolean` | Whether EDF currently have an event on offer |
| `event_id` | `string` | EDF's id for the event (e.g. `christmas`) |
| `title` | `string` | The event's title as the app shows it |
| `booking_status` | `string` | EDF's booking status (e.g. `BOOKED`) |
| `selected_slot_id` | `string` | EDF's id for the booked slot |
| `start` | `datetime` | When the booked slot starts |
| `end` | `datetime` | When the booked slot ends |
| `change_deadline` | `string` | EDF's wording of when changes close |
| `terms_url` | `string` | The event's terms and conditions |
| `slots` | `list` | Every slot on offer, each with `slot_id`, `day_label`, `date`, `start_time`, `end_time` and `status` |
| `events` | `list` | The ids of every event on offer |

## Power Perks session feed

EDF announce Power Perks sessions by text message only — they are not in any EDF API — so the times are published as a feed that the integration checks every 15 minutes. Requests carry only the integration version; no account details are sent.

The feed is on by default. Untick **Use the Power Perks session feed** in the integration options to stop the checks. Sessions already known but not yet started are removed when you turn it off.

With the feed off, you can still add sessions yourself with the [`register_power_perks_session`](../services.md) action.
