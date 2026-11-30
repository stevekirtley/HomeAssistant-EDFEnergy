"""The panel's "show support" card: links that can change without a release.

The card's links used to be written into the panel, which meant a changed referral or a
new link needed a release to reach anybody. Now they live in `support.json` at the root
of the repository - outside the packaged integration, so editing it is a commit and
nothing more - and the panel asks for them here. What ships in the panel is the fallback
for an install that cannot reach GitHub, or an older file it cannot read.

Fetched only when the panel is opened, never in the background, and then held for a few
hours: an install whose owner never opens the panel never contacts GitHub for this. The
file is ours, but it is still read defensively - every field is checked, only http(s)
links are kept, and anything surprising is dropped rather than shown.

support.json looks like this:

    {
      "version": 1,
      "title": "Show support for ongoing development",
      "text": "All optional, and none of it changes how the integration works.",
      "links": [
        {"name": "Buy me a coffee", "url": "https://ko-fi.com/...", "note": "Ko-fi, one off or monthly"}
      ],
      "alert": {"text": "Use friend code {code} when signing up to Fuse.", "code": "STEVE25217"}
    }

`title`, `text` and `alert` are optional and fall back to the panel's own wording.
"""
import logging

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.dt import utcnow

from .api_client import user_agent_value
from .const import (
  DATA_SUPPORT_LINKS,
  DOMAIN,
  INTEGRATION_VERSION,
  SUPPORT_LINKS_CACHE_MINUTES,
  SUPPORT_LINKS_URL,
)

_LOGGER = logging.getLogger(__name__)

MAX_LINKS = 12
MAX_TEXT = 300


def _text(value, limit=MAX_TEXT) -> str | None:
  if not isinstance(value, str):
    return None
  value = value.strip()
  return value[:limit] if value else None


def _url(value) -> str | None:
  """Only a plain http(s) link is a link. Anything else - javascript:, data:, a bare
  path - is dropped, because the panel puts this straight into an anchor."""
  text = _text(value, 500)
  if text is None:
    return None
  lowered = text.lower()
  if not (lowered.startswith("https://") or lowered.startswith("http://")):
    return None
  return text


def normalise_support_links(payload) -> dict | None:
  """The file reduced to what the card draws, or None if it is not usable at all.

  A file with no readable links is None rather than an empty card: the panel's own list
  is better than nothing, and nothing is what an empty list would draw.
  """
  if not isinstance(payload, dict):
    return None
  raw_links = payload.get("links")
  if not isinstance(raw_links, list):
    return None

  links = []
  for item in raw_links[:MAX_LINKS]:
    if not isinstance(item, dict):
      continue
    name, url = _text(item.get("name"), 80), _url(item.get("url"))
    if name is None or url is None:
      continue
    links.append({"name": name, "url": url, "note": _text(item.get("note"), 160)})
  if not links:
    return None

  alert = None
  raw_alert = payload.get("alert")
  if isinstance(raw_alert, dict):
    alert_text = _text(raw_alert.get("text"))
    if alert_text is not None:
      alert = {"text": alert_text, "code": _text(raw_alert.get("code"), 40)}
  elif isinstance(raw_alert, str) and _text(raw_alert) is not None:
    alert = {"text": _text(raw_alert), "code": None}

  return {
    "title": _text(payload.get("title"), 120),
    "text": _text(payload.get("text")),
    "links": links,
    "alert": alert,
  }


async def async_fetch_support_links(hass):
  session = async_get_clientsession(hass)
  headers = {"User-Agent": f"{user_agent_value}/{INTEGRATION_VERSION}"}
  try:
    async with session.get(SUPPORT_LINKS_URL, headers=headers,
                           timeout=aiohttp.ClientTimeout(total=15)) as response:
      if response.status != 200:
        _LOGGER.debug("Support links file returned HTTP %s", response.status)
        return None
      return await response.json(content_type=None)
  except Exception as e:
    # The panel falls back to its own list; nothing depends on this reaching anybody.
    _LOGGER.debug("Support links file unavailable (%s)", e)
    return None


async def async_get_support_links(hass, current=None, fetch=None) -> dict | None:
  """The cached links, refetched when older than the cache window.

  A cache miss is the only thing that reaches GitHub, so opening the panel repeatedly
  costs one request every few hours at most. Only a file that parsed is cached, so a
  blip does not stick around pretending the file is gone - though a failed fetch is also
  remembered briefly, so a GitHub outage is not retried on every render.
  """
  current = current or utcnow()
  store = hass.data.setdefault(DOMAIN, {})
  cached = store.get(DATA_SUPPORT_LINKS)

  if cached is not None:
    age = (current - cached["fetched_at"]).total_seconds()
    window = SUPPORT_LINKS_CACHE_MINUTES if cached["data"] is not None else 30
    if age < window * 60:
      return cached["data"]

  payload = await (fetch(hass) if fetch is not None else async_fetch_support_links(hass))
  data = normalise_support_links(payload)
  if data is None and cached is not None and cached["data"] is not None:
    # Keep what we had rather than fall back to the panel's older list.
    data = cached["data"]
  store[DATA_SUPPORT_LINKS] = {"fetched_at": current, "data": data}
  return data
