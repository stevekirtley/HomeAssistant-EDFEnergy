"""The support card's links, read from support.json in the repository.

The file is ours, but the panel puts its contents straight into anchors, so most of
these are about what gets dropped.
"""
import json
import os
from datetime import timedelta

import pytest
from homeassistant.util.dt import utcnow

from custom_components.edfenergy_uk.const import DATA_SUPPORT_LINKS, DOMAIN, SUPPORT_LINKS_CACHE_MINUTES
from custom_components.edfenergy_uk.support import (
  MAX_LINKS,
  async_get_support_links,
  normalise_support_links,
)

REPO_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "support.json")

GOOD = {
  "version": 1,
  "title": "Show support",
  "text": "All optional.",
  "links": [
    {"name": "Buy me a coffee", "url": "https://ko-fi.com/stevekirtley", "note": "Ko-fi"},
    {"name": "Monzo", "url": "https://join.monzo.com/c/8chg56v"},
  ],
  "alert": {"text": "Use friend code {code} when signing up.", "code": "STEVE25217"},
}


class FakeHass:
  def __init__(self):
    self.data = {}


# ── the file as committed ────────────────────────────────────────────────────

def test_the_committed_file_is_readable():
  """A broken support.json would silently leave everybody on the fallback list."""
  with open(REPO_FILE) as fh:
    data = normalise_support_links(json.load(fh))

  assert data is not None
  assert len(data["links"]) >= 2
  assert all(link["url"].startswith("https://") for link in data["links"])
  assert data["alert"]["code"] == "STEVE25217"


# ── normalising ──────────────────────────────────────────────────────────────

def test_a_good_file_comes_through_whole():
  data = normalise_support_links(GOOD)

  assert data["title"] == "Show support"
  assert data["text"] == "All optional."
  assert data["links"] == [
    {"name": "Buy me a coffee", "url": "https://ko-fi.com/stevekirtley", "note": "Ko-fi"},
    {"name": "Monzo", "url": "https://join.monzo.com/c/8chg56v", "note": None},
  ]
  assert data["alert"] == {"text": "Use friend code {code} when signing up.", "code": "STEVE25217"}


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,hi", "ftp://x", "/relative", "", None, 5])
def test_anything_but_an_http_link_is_dropped(url):
  data = normalise_support_links({"links": [
    {"name": "Bad", "url": url},
    {"name": "Good", "url": "https://example.com"},
  ]})

  assert [l["name"] for l in data["links"]] == ["Good"]


def test_a_link_with_no_name_is_dropped():
  data = normalise_support_links({"links": [{"url": "https://example.com"}, {"name": "", "url": "https://example.com"},
                                            {"name": "Ok", "url": "https://example.com"}]})

  assert [l["name"] for l in data["links"]] == ["Ok"]


@pytest.mark.parametrize("payload", [None, "html", [], {}, {"links": "nope"}, {"links": []},
                                     {"links": [{"name": "x", "url": "javascript:1"}]}])
def test_a_file_with_nothing_usable_is_none_so_the_fallback_draws(payload):
  assert normalise_support_links(payload) is None


def test_the_optional_wording_is_none_when_absent():
  data = normalise_support_links({"links": [{"name": "Ok", "url": "https://example.com"}]})

  assert data["title"] is None and data["text"] is None and data["alert"] is None


def test_a_plain_string_alert_is_accepted():
  data = normalise_support_links({"links": [{"name": "Ok", "url": "https://example.com"}], "alert": "Hello"})

  assert data["alert"] == {"text": "Hello", "code": None}


def test_the_list_is_capped():
  data = normalise_support_links({"links": [
    {"name": f"L{i}", "url": "https://example.com"} for i in range(MAX_LINKS + 5)]})

  assert len(data["links"]) == MAX_LINKS


def test_long_text_is_trimmed_rather_than_refused():
  data = normalise_support_links({"links": [{"name": "x" * 500, "url": "https://example.com", "note": "n" * 500}]})

  assert len(data["links"][0]["name"]) == 80
  assert len(data["links"][0]["note"]) == 160


# ── caching ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_file_is_fetched_once_and_then_served_from_cache():
  hass, calls = FakeHass(), []

  async def fetch(_):
    calls.append(1)
    return GOOD

  now = utcnow()
  first = await async_get_support_links(hass, now, fetch)
  second = await async_get_support_links(hass, now + timedelta(minutes=SUPPORT_LINKS_CACHE_MINUTES - 1), fetch)
  third = await async_get_support_links(hass, now + timedelta(minutes=SUPPORT_LINKS_CACHE_MINUTES + 1), fetch)

  assert first == second == third
  assert len(calls) == 2


@pytest.mark.asyncio
async def test_a_failed_fetch_keeps_the_last_good_file():
  hass = FakeHass()
  answers = [GOOD, None]

  async def fetch(_):
    return answers.pop(0)

  now = utcnow()
  first = await async_get_support_links(hass, now, fetch)
  later = await async_get_support_links(hass, now + timedelta(hours=7), fetch)

  assert later == first


@pytest.mark.asyncio
async def test_a_failed_first_fetch_is_not_retried_on_every_render():
  hass, calls = FakeHass(), []

  async def fetch(_):
    calls.append(1)
    return None

  now = utcnow()
  assert await async_get_support_links(hass, now, fetch) is None
  assert await async_get_support_links(hass, now + timedelta(minutes=5), fetch) is None
  assert len(calls) == 1
  assert hass.data[DOMAIN][DATA_SUPPORT_LINKS]["data"] is None

  await async_get_support_links(hass, now + timedelta(minutes=45), fetch)
  assert len(calls) == 2
