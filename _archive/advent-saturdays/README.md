# Advent Saturdays (archived)

EDF ran a Saturday prize draw through December 2026. It was called Advent Saturdays in the
app: one door to open each Saturday, and each door was an instant draw. The panel's Perks
tab showed the door, opened it, and listed any prizes with their codes.

It was added in 21.2.0 (commit 951bb8e5) and taken out on 31 December 2026 once the draws
had finished. The code is kept here because EDF are likely to run something similar again,
and the API calls took some working out.

Nothing in this folder ships with the integration or runs in CI: HACS only installs
`custom_components/edfenergy_uk`, and CI only runs `tests/unit` and `tests/integration`.

## The API

Both calls go to EDF's REST side, with the same Kraken token as the GraphQL calls:

```
GET  https://edfenergy.com/support/cus-event/api/flextras/saturday-reward/{account}/status
POST https://edfenergy.com/support/cus-event/api/flextras/saturday-reward/{account}/enter   (empty body)
```

- **status** gives today's draw (`today.date`, `opensAt`, `closesAt`, `open`) and every
  Saturday entered so far. A win carries the whole prize: name, code, supplier, expiry,
  image and how to redeem it. `today.open` stays true after the door has been opened, so
  "already opened" is read from today's date appearing in the list.
- **enter** answers straight away with the result. There's nothing to book or choose.
- Once the promotion ended, status answered 404. The panel treated that as "no card".

A prize code is as good as the prize to whoever reads it, so none of this was ever written
to an entity, an attribute or the recorder. It was fetched while the Perks tab was open.

## What's here

| File | Where it came from | Where it goes back |
|---|---|---|
| `saturday_reward.py` | `custom_components/edfenergy_uk/api_client/saturday_reward.py` | Same place, unchanged |
| `test_saturday_reward.py` | `tests/unit/api_client/test_saturday_reward.py` | Same place, unchanged |
| `api_client_methods.py.txt` | Two methods on `EDFEnergyApiClient` in `api_client/__init__.py` | Back into the class, before `async_get_flextras_booked_hours` |
| `websocket_handlers.py.txt` | The `edf_energy/saturday_reward` and `edf_energy/saturday_reward_enter` commands in `__init__.py` | Back into `__init__.py`, plus the import and the two `async_register_command` lines noted at the top of the file |
| `panel.js.txt` | The card, its loader and its listeners in `www/edf-energy-panel.js` | The four places listed in the file |
| `panel.css.txt` | The card's styles from the panel's `STYLES` string | Back into `STYLES`, before the Power Perks Predictor styles |

The `.txt` files are snippets rather than modules, so nothing tries to import or lint them.

## Bringing it back

1. Check the API first: status should answer 200 with a `today` block for the new promotion.
   The paths may have moved, and the prize fields may have changed shape.
2. Move the two `.py` files back and paste the snippets into place.
3. Run `python3 -m pytest tests/unit` and look at the Perks tab with a live draw.
4. Opening a door uses up the account's one go for the day, so the enter command is admin
   only. Keep it that way.
