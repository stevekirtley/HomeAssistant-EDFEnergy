import logging
import json
from typing import Any, List
import aiohttp
import asyncio
from asyncio import TimeoutError
from datetime import (datetime, timedelta, time, timezone)
from threading import RLock
from zoneinfo import ZoneInfo

from homeassistant.util.dt import (as_utc, now, as_local, parse_datetime, parse_date)

from ..const import INTEGRATION_VERSION, INTELLIGENT_DEVICE_KIND_ELECTRIC_VEHICLE_CHARGERS

from ..utils import (
  clamp_to_meter_window,
  is_day_night_tariff,
)

from .intelligent_device import IntelligentDevice
from .agreement_tariffs import (
  agreement_tariffs_query,
  parse_agreement_tariffs,
  agreement_rates_to_results,
  agreement_standing_charge,
  agreement_covers_period,
  applicable_rates_to_results,
  applicable_rates_query,
  parse_applicable_rates,
  DAY_NIGHT as AGREEMENT_DAY_NIGHT,
)
from .measurements import (
  FALLBACK_DAYS as MEASUREMENT_FALLBACK_DAYS,
  MINIMUM_PAGE_SIZE as MEASUREMENT_MINIMUM_PAGE_SIZE,
  EXPORT as MEASUREMENT_EXPORT,
  IMPORT as MEASUREMENT_IMPORT,
  PAGE_SIZE as MEASUREMENT_PAGE_SIZE,
  TIMEZONE as MEASUREMENT_TIMEZONE,
  measurements_query,
  next_cursor,
  parse_measurements,
)
from .billing import (
  BILLS_PAGE_SIZE,
  REFERRALS_MAX_PAGES,
  REFERRALS_PAGE_SIZE,
  TRANSACTIONS_PAGE_SIZE,
  account_ledgers_query,
  bill_attachment_query,
  billing_summary_query,
  bills_query,
  build_idempotency_key,
  parse_bill_attachment,
  parse_billing_summary,
  parse_bills,
  main_ledger_number,
  parse_referrals,
  parse_repayment_request,
  parse_transactions,
  referrals_query,
  submit_repayment_mutation,
  transactions_query,
)
from .intelligent_dispatches import IntelligentDispatchItem, IntelligentDispatches
from .intelligent_device_settings import IntelligentDeviceSettingPreferenceSchedule, IntelligentDeviceSettings

_LOGGER = logging.getLogger(__name__)

api_token_email_query = '''mutation ObtainToken($email: String!, $password: String!) {
	obtainKrakenToken(input: { email: $email, password: $password }) {
		token
    refreshToken
    refreshExpiresIn
	}
}'''

api_token_refresh_query = '''mutation RefreshToken($refreshToken: String!) {
	obtainKrakenToken(input: { refreshToken: $refreshToken }) {
		token
    refreshToken
    refreshExpiresIn
	}
}'''

api_token_apikey_query = '''mutation ObtainTokenFromAPIKey($apiKey: String!) {
	obtainKrakenToken(input: { APIKey: $apiKey }) {
		token
    refreshToken
    refreshExpiresIn
	}
}'''

# Read the account's current live API secret key (null until one is minted).
live_secret_key_query = '''query { viewer { liveSecretKey } }'''

# Mint a new API secret key. Invalidates any previously issued key.
regenerate_secret_key_mutation = '''mutation { regenerateSecretKey { key } }'''

account_query = '''query {{
  properties(accountNumber: "{account_id}") {{
      id
      occupancyPeriods {{
              effectiveTo
            }}
    }}
  account(accountNumber: "{account_id}") {{
    
    electricityAgreements(active: true) {{
			meterPoint {{
				mpan
				direction
				meters(includeInactive: false) {{
          activeFrom
          activeTo
          makeAndType
					serialNumber
          makeAndType
          meterType
          smartExportElectricityMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
          smartImportElectricityMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
				}}
				agreements(includeInactive: true) {{
					validFrom
					validTo
          tariff {{
            ... on TariffType {{
              productCode
              tariffCode
            }}
          }}
				}}
			}}
    }}
    gasAgreements(active: true) {{
			meterPoint {{
				mprn
				meters(includeInactive: false) {{
          activeFrom
          activeTo
					serialNumber
          consumptionUnits
          modelName
          mechanism
          smartGasMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
				}}
				agreements(includeInactive: true) {{
					validFrom
					validTo
					tariff {{
						tariffCode
            productCode
					}}
				}}
			}}
    }}
  }}
}}'''

live_consumption_query = '''query {{
	smartMeterTelemetry(
    deviceId: "{device_id}"
    grouping: HALF_HOURLY 
		start: "{period_from}"
		end: "{period_to}"
	) {{
    readAt
    consumption
		consumptionDelta
    demand
    export
	}}
}}'''

intelligent_dispatches_query = '''query {{
  devices(accountNumber: "{account_id}", deviceId: "{device_id}") {{
		id
    status {{
      currentState
    }}
  }}
  flexPlannedDispatches(deviceId:"{device_id}") {{
    start
    end
    type
    energyAddedKwh
  }}
	completedDispatches(accountNumber: "{account_id}") {{
		start
		end
    delta
    meta {{
			source
      location
		}}
	}}
}}'''

intelligent_device_query = '''query {{
  devices(accountNumber: "{account_id}") {{
		id
		provider
		deviceType
    status {{
      current
    }}
		__typename
		... on SmartFlexVehicle {{
			make
			model
		}}
		... on SmartFlexChargePoint {{
			make
			model
		}}
	}}
}}'''

intelligent_settings_query = '''query {{
  devices(accountNumber: "{account_id}", deviceId: "{device_id}") {{
		id
    status {{
      isSuspended
    }}
    preferences {{
      targetType
      unit
      mode
      schedules {{
        dayOfWeek
        time
        min
        max
        upperLimit
      }}
    }}
	}}
}}'''

intelligent_settings_mutation = '''mutation {{
  setDevicePreferences(input: {{
    deviceId: "{device_id}"
    mode: CHARGE
    unit: PERCENTAGE
    schedules: [{schedules}]
  }}) {{
    id
  }}
}}'''

intelligent_settings_mutation_schedule = '''{{
  dayOfWeek: {day_of_week}
  time: "{target_time}"
  max: "{target_percentage}"
}}'''

intelligent_turn_on_bump_charge_mutation = '''mutation {{
	updateBoostCharge(input: {{
    deviceId: "{device_id}"
    action: BOOST
  }}) {{
    id
  }}
}}'''

intelligent_turn_off_bump_charge_mutation = '''mutation {{
	updateBoostCharge(input: {{
    deviceId: "{device_id}"
    action: CANCEL
  }}) {{
    id
  }}
}}'''

intelligent_turn_on_smart_charge_mutation = '''mutation {{
  updateDeviceSmartControl(input: {{
    deviceId: "{device_id}"
    action: UNSUSPEND
  }}) {{
    id
  }}
}}'''

intelligent_turn_off_smart_charge_mutation = '''mutation {{
  updateDeviceSmartControl(input: {{
    deviceId: "{device_id}"
    action: SUSPEND
  }}) {{
    id
  }}
}}'''



user_agent_value = "stevekirtley-ha-edf-energy"

integration_context_header = "Ha-Integration-Context"

# Kraken rate-limits token minting per account. A failed attempt leaves our token expired,
# so without a cooldown every request after a server error tries again and keeps the limit
# tripped.
MINIMUM_TOKEN_RETRIEVAL_COOLDOWN_IN_MINUTES = 1
MAXIMUM_TOKEN_RETRIEVAL_COOLDOWN_IN_MINUTES = 30

def calculate_token_retrieval_cooldown(failure_count: int) -> timedelta:
  """How long to wait before minting another token after this many failures in a row."""
  if failure_count < 1:
    return timedelta(minutes=0)

  minutes = MINIMUM_TOKEN_RETRIEVAL_COOLDOWN_IN_MINUTES * (2 ** (failure_count - 1))
  return timedelta(minutes=min(minutes, MAXIMUM_TOKEN_RETRIEVAL_COOLDOWN_IN_MINUTES))

def get_valid_from(rate):
  return rate["valid_from"]

def get_start(rate):
  return (rate["start"].timestamp(), rate["start"].fold)
    
def _payment_method_is_favoured(payment_method: str, favour_direct_debit_rates: bool):
  """Whether a concrete payment method matches the favoured preference. A None payment
  method is not a concrete method and is handled separately (it is always kept)."""
  return (payment_method.lower() == "direct_debit") == (favour_direct_debit_rates == True)

def _favoured_payment_method_available(items, favour_direct_debit_rates: bool):
  """Whether the favoured payment method actually appears anywhere in the dataset. We
  only exclude the non-favoured method when the favoured one is present - otherwise we
  fall back to whatever the API returned, so tariffs that publish a single payment
  method (e.g. dynamic tariffs that are DIRECT_DEBIT only) still produce rates."""
  return any(item.get("payment_method") is not None and _payment_method_is_favoured(item["payment_method"], favour_direct_debit_rates) for item in items)

def _should_skip_for_payment_method(item, favour_direct_debit_rates: bool, favoured_available: bool):
  payment_method = item.get("payment_method")
  if payment_method is None:
    return False
  return favoured_available and _payment_method_is_favoured(payment_method, favour_direct_debit_rates) == False

def rates_to_thirty_minute_increments(data, period_from: datetime, period_to: datetime, tariff_code: str, price_cap: float = None, favour_direct_debit_rates = True):
  """Process the collection of rates to ensure they're in 30 minute periods"""
  starting_period_from = period_from
  results = []
  if ("results" in data):
    items = data["results"]
    items.sort(key=get_valid_from)
    favoured_available = _favoured_payment_method_available(items, favour_direct_debit_rates)

    # We need to normalise our data into 30 minute increments so that all of our rates across all tariffs are the same and it's
    # easier to calculate our target rate sensors
    for item in items:

      if _should_skip_for_payment_method(item, favour_direct_debit_rates, favoured_available):
        continue

      value_inc_vat = float(item["value_inc_vat"])

      is_capped = False
      if (price_cap is not None and value_inc_vat > price_cap):
        value_inc_vat = price_cap
        is_capped = True

      if "valid_from" in item and item["valid_from"] is not None:
        valid_from = as_utc(parse_datetime(item["valid_from"]))

        # If we're on a fixed rate, then our current time could be in the past so we should go from
        # our target period from date otherwise we could be adjusting times quite far in the past
        if (valid_from < starting_period_from):
          valid_from = starting_period_from
      else:
        valid_from = starting_period_from

      # Some rates don't have end dates, so we should treat this as our period to target
      if "valid_to" in item and item["valid_to"] is not None:
        target_date = as_utc(parse_datetime(item["valid_to"]))

        # Cap our target date to our end period
        if (target_date > period_to):
          target_date = period_to
      else:
        target_date = period_to
      
      while valid_from < target_date:
        valid_to = valid_from + timedelta(minutes=30)
        results.append({
          "value_inc_vat": value_inc_vat,
          "start": valid_from,
          "end": valid_to,
          "tariff_code": tariff_code,
          "is_capped": is_capped
        })

        valid_from = valid_to
        starting_period_from = valid_to
    
  return results

def get_standing_charge(data: list, tariff_code: str, favour_direct_debit_rates: bool):
  favoured_available = _favoured_payment_method_available(data, favour_direct_debit_rates)
  for item in data:
    if _should_skip_for_payment_method(item, favour_direct_debit_rates, favoured_available):
      continue

    return {
      "start": parse_datetime(item["valid_from"]) if "valid_from" in item and item["valid_from"] is not None else None,
      "end": parse_datetime(item["valid_to"]) if "valid_to" in item and item["valid_to"] is not None else None,
      "value_inc_vat": float(item["value_inc_vat"]),
      "tariff_code": tariff_code,
    }
  
  return None

async def async_get_refresh_token(email: str, password: str, timeout_in_seconds: int = 20) -> str:
  """Authenticate with email/password and return a refresh token. Used only at setup time — never stores the password."""
  url = 'https://api.edfgb-kraken.energy/v1/graphql/'
  payload = { "query": api_token_email_query, "variables": { "email": email, "password": password } }
  timeout = aiohttp.ClientTimeout(total=None, sock_connect=timeout_in_seconds, sock_read=timeout_in_seconds)
  async with aiohttp.ClientSession() as session:
    async with session.post(url, json=payload, timeout=timeout) as response:
      body = await response.json()
  token_data = body.get("data", {}).get("obtainKrakenToken") if body else None
  if token_data and token_data.get("refreshToken"):
    return token_data["refreshToken"]
  errors = body.get("errors") if body else None
  raise AuthenticationException(
    f"Failed to authenticate with EDF Energy",
    [e["message"] for e in errors] if errors else []
  )

async def async_get_api_key_from_credentials(email: str, password: str, timeout_in_seconds: int = 20) -> str:
  """Authenticate with email/password and mint a durable API key.

  EDF only returns a usable secret key from regenerateSecretKey (the read-only
  viewer.liveSecretKey is masked), so we always mint. This invalidates any key
  previously issued on the account. The password is used only for this exchange
  and is never stored. EDF-specific bootstrap: upstream Octopus exposes the key
  via the account portal; EDF does not (yet), so we mint it here.
  """
  url = 'https://api.edfgb-kraken.energy/v1/graphql/'
  timeout = aiohttp.ClientTimeout(total=None, sock_connect=timeout_in_seconds, sock_read=timeout_in_seconds)
  async with aiohttp.ClientSession() as session:
    # 1. Exchange credentials for a short-lived JWT.
    payload = { "query": api_token_email_query, "variables": { "email": email, "password": password } }
    async with session.post(url, json=payload, timeout=timeout) as response:
      body = await response.json()
    token_data = body.get("data", {}).get("obtainKrakenToken") if body else None
    if not token_data or not token_data.get("token"):
      errors = body.get("errors") if body else None
      raise AuthenticationException(
        "Failed to authenticate with EDF Energy",
        [e["message"] for e in errors] if errors else []
      )
    auth_headers = { "Authorization": token_data["token"] }

    # 2. Mint a usable key.
    async with session.post(url, json={ "query": regenerate_secret_key_mutation }, headers=auth_headers, timeout=timeout) as response:
      body = await response.json()
    minted = (body.get("data") or {}).get("regenerateSecretKey") if body else None
    key = minted.get("key") if minted else None
    if key:
      return key

    errors = body.get("errors") if body else None
    raise AuthenticationException(
      "Failed to obtain an API key from EDF Energy",
      [e["message"] for e in errors] if errors else []
    )

class ApiException(Exception): ...

class ServerException(ApiException): ...

class TimeoutException(ApiException): ...

class RequestException(ApiException):
  errors: list[str]

  def __init__(self, message: str, errors: list[str]):
    super().__init__(message)
    self.errors = errors

class AuthenticationException(RequestException): ...

class IntelligentBoostChargeException(RequestException):
  refusal_reason: str | None

  def __init__(self, message: str, errors: list[str], refusal_reason: str | None):
    super().__init__(message, errors)
    self.refusal_reason = refusal_reason

def is_cloudfront_error(status: int, text: str | None) -> bool:
  """CloudFront sits in front of EDF's API and reports its own failures as a 403."""
  return status == 403 and text is not None and "The request could not be satisfied" in text and "cloudfront" in text.lower()

def process_boost_charge_refusal(reason: str):
  if reason == "BC_DEVICE_NOT_YET_LIVE":
    return "Device is not yet live"
  if reason == "BC_DEVICE_RETIRED":
    return "Device is retired"
  if reason == "BC_DEVICE_SUSPENDED":
    return "Device is suspended"
  if reason == "BC_DEVICE_DISCONNECTED":
    return "Device is disconnected"
  if reason == "BC_DEVICE_NOT_AT_HOME":
    return "Device is not at home"
  if reason == "BC_BOOST_CHARGE_IN_PROGRESS":
    return "Boost charge already in progress"
  if reason == "BC_DEVICE_FULLY_CHARGED":
    return "Device is already fully charged"
  
  return None

def process_graphql_response(data: Any, url: str, request_context: str, ignore_errors: bool, accepted_error_codes: list[str]):
  if ("graphql" in url and "errors" in data and ignore_errors == False):
    msg = f'Errors in request ({url}) ({request_context}): {data["errors"]}'
    errors = list(map(lambda error: error["message"].strip(".,!"), data["errors"]))
    errors_as_string = ', '.join(errors)
    _LOGGER.warning(msg)

    for error in data["errors"]:
      if ("extensions" in error and
          "errorCode" in error["extensions"] and
          error["extensions"]["errorCode"] in ("KT-CT-1139", "KT-CT-1111", "KT-CT-1143", "KT-CT-1134", "KT-CT-1135", "OE-0103")):
        raise AuthenticationException(f"Authentication failed - {errors_as_string}. See logs for more details.", errors)

      if ("extensions" in error and
          "errorCode" in error["extensions"] and
          error["extensions"]["errorCode"] in accepted_error_codes):
        return None

      if ("extensions" in error and
          "boostChargeRefusalReasons" in error["extensions"]):
        refusal_reason = process_boost_charge_refusal(error["extensions"]["boostChargeRefusalReasons"])
        raise IntelligentBoostChargeException(f"Boost failed - {refusal_reason} - {errors_as_string}. See logs for more details.", errors, refusal_reason)

    raise RequestException(f"Failed - {errors_as_string}. See logs for more details.", errors)
  
  return data


def _parse_football_enrollment_status(data: dict) -> bool | None:
  """Parse the EDF challenge/summary response to determine enrollment status.

  Returns True (AlreadyRegistered), False (response present but not enrolled), or None (indeterminate).
  """
  if not data:
    return None
  sections = data.get("summary", {}).get("sections", [])
  if not sections:
    return None
  for section in sections:
    if section.get("component") == "AlreadyRegistered":
      return True
  return False


class EDFEnergyApiClient:
  _session_lock = RLock()

  def __init__(self, refresh_token: str = None, electricity_price_cap=None, gas_price_cap=None, timeout_in_seconds=20, favour_direct_debit_rates=True, on_token_refresh=None, on_refresh_expiry_update=None, api_key=None):
    if not refresh_token and not api_key:
      raise Exception('Either api_key or refresh_token must be set')

    self._api_key = api_key
    self._base_url = 'https://api.edfgb-kraken.energy'
    self._backend_base_url = 'https://api.backend.edfgb-kraken.energy'

    self._graphql_token = None
    self._graphql_expiration = None
    self._graphql_refresh_token = refresh_token
    self._graphql_refresh_expiration = None
    self._on_token_refresh = on_token_refresh
    self._on_refresh_expiry_update = on_refresh_expiry_update
    self._token_retrieval_failures = 0
    self._token_retrieval_cooldown_until = None

    self._product_tracker_cache = dict()

    # Set once the account is known; lets a hidden product be priced from the agreement.
    self._account_id = None
    self._agreement_tariffs_cache: tuple[datetime, dict] | None = None
    self._hidden_products_logged: set[str] = set()

    # Endpoints we have already complained about. EDF's REST endpoints throw the odd 500
    # that clears itself within the hour (issue #48), and the callers all cope - the hours
    # coordinator keeps the bookings it already has and backs off. A warning on every retry
    # turns a blip EDF fixed by themselves into something that looks like a fault here, so
    # only the first one is raised and the rest go to debug.
    self._rest_failures_logged: set[str] = set()

    self._electricity_price_cap = electricity_price_cap
    self._gas_price_cap = gas_price_cap
    self._favour_direct_debit_rates = favour_direct_debit_rates

    self._timeout = aiohttp.ClientTimeout(total=None, sock_connect=timeout_in_seconds, sock_read=timeout_in_seconds)
    self._default_headers = { "user-agent": f'{user_agent_value}/{INTEGRATION_VERSION}' }

    self._session = None
    # Per client, and asyncio rather than threading: coroutines share a thread, so a
    # re-entrant threading lock would admit a second refresh rather than hold it back.
    self._refresh_token_lock = asyncio.Lock()

  async def _async_get_rest_auth(self, headers: dict):
    """Return BasicAuth when an API key is set, otherwise inject a JWT header and return None."""
    if self._api_key is not None:
      return aiohttp.BasicAuth(self._api_key, '')
    await self.async_refresh_token()
    headers['Authorization'] = f'JWT {self._graphql_token}'
    return None

  async def async_close(self):
    with self._session_lock:
      if self._session is not None:
        await self._session.close()

  def _create_client_session(self):
    if self._session is not None:
      return self._session
    
    with self._session_lock:
      if self._session is not None:
        return self._session
      
      self._session = aiohttp.ClientSession(headers=self._default_headers, skip_auto_headers=['User-Agent'])
      return self._session

  @property
  def token_diagnostics(self):
    """Redaction-safe view of the auth token state. Exposes only expiry
    timestamps - never the access token or refresh token values."""
    current = now()
    refresh_expiration = self._graphql_refresh_expiration
    access_expiration = self._graphql_expiration
    return {
      "refresh_token_expires_at": refresh_expiration.isoformat() if refresh_expiration is not None else None,
      "refresh_token_expires_in": str(refresh_expiration - current) if refresh_expiration is not None else None,
      "refresh_token_expired": refresh_expiration < current if refresh_expiration is not None else None,
      "access_token_expires_at": access_expiration.isoformat() if access_expiration is not None else None,
      "has_refresh_token": self._graphql_refresh_token is not None,
    }

  async def async_refresh_token(self):
    """Refresh user token"""
    if (self._graphql_expiration is not None and (self._graphql_expiration - timedelta(minutes=5)) > now()):
      return

    async with self._refresh_token_lock:
      # Check that our token wasn't refreshed while waiting for the lock
      if (self._graphql_expiration is not None and (self._graphql_expiration - timedelta(minutes=5)) > now()):
        return

      # Only the refresh-token path can hit a hard expiry; with an API key we always re-mint.
      if (self._api_key is None and self._graphql_refresh_expiration is not None and self._graphql_refresh_expiration < now()):
        _LOGGER.debug("Refresh token expired - re-authentication required")
        raise AuthenticationException("Refresh token has expired, re-authentication required", [])

      if self._token_retrieval_cooldown_until is not None and self._token_retrieval_cooldown_until > now():
        msg = f"Token retrieval is in cooldown until {self._token_retrieval_cooldown_until} after {self._token_retrieval_failures} failure(s) in a row - skipping refresh"
        _LOGGER.debug(msg)
        raise ServerException(msg)

      try:
        await self.__async_fetch_token()
      except TimeoutError:
        _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
        raise TimeoutException()
      except ServerException:
        self._token_retrieval_failures += 1
        self._token_retrieval_cooldown_until = now() + calculate_token_retrieval_cooldown(self._token_retrieval_failures)
        _LOGGER.debug(f"Failed to retrieve auth token {self._token_retrieval_failures} time(s) in a row - not trying again until {self._token_retrieval_cooldown_until}")
        raise

      self._token_retrieval_failures = 0
      self._token_retrieval_cooldown_until = None

  async def __async_fetch_token(self):
    if self._api_key is not None:
      payload = { "query": api_token_apikey_query, "variables": { "apiKey": self._api_key } }
    elif self._graphql_refresh_token:
      payload = { "query": api_token_refresh_query, "variables": { "refreshToken": self._graphql_refresh_token } }
    else:
      raise AuthenticationException("No API key or refresh token available, re-authentication required", [])
    client = self._create_client_session()
    url = f'{self._base_url}/v1/graphql/'
    headers = { integration_context_header: "refresh-token" }
    async with client.post(url, headers=headers, json=payload) as token_response:
      token_response_body = await self.__async_read_response__(token_response, url)
      if (token_response_body is not None and 
          "data" in token_response_body and
          "obtainKrakenToken" in token_response_body["data"] and 
          token_response_body["data"]["obtainKrakenToken"] is not None and
          "token" in token_response_body["data"]["obtainKrakenToken"] and
          "refreshToken" in token_response_body["data"]["obtainKrakenToken"] and
          "refreshExpiresIn" in token_response_body["data"]["obtainKrakenToken"]):
        
        self._graphql_token = token_response_body["data"]["obtainKrakenToken"]["token"]
        self._graphql_expiration = now() + timedelta(hours=1)

        # API-key path: the returned refresh token is disposable (the key is the durable
        # credential), so we don't persist/rotate it, track its expiry, or fire the
        # reauth-expiry callbacks. The key never expires, so there's nothing to surface.
        if self._api_key is not None:
          return

        new_refresh_token = token_response_body["data"]["obtainKrakenToken"]["refreshToken"]
        previous_refresh_expiration = self._graphql_refresh_expiration
        self._graphql_refresh_expiration = datetime.fromtimestamp(token_response_body["data"]["obtainKrakenToken"]["refreshExpiresIn"], tz=timezone.utc)
        token_rotated = new_refresh_token != self._graphql_refresh_token

        # Diagnostic logging to determine whether Kraken rotates the refresh token
        # and slides its expiry forward, or returns a fixed-window token. No token
        # values are logged - only whether it changed and the expiry timestamps.
        if previous_refresh_expiration is None:
          _LOGGER.debug(
            "Refresh token obtained. Refresh expiry: %s. (first refresh this session)",
            self._graphql_refresh_expiration.isoformat(),
          )
        else:
          expiry_delta = self._graphql_refresh_expiration - previous_refresh_expiration
          _LOGGER.debug(
            "Refresh token refreshed. Rotated: %s. Refresh expiry: %s (moved %s vs previous %s).",
            token_rotated,
            self._graphql_refresh_expiration.isoformat(),
            expiry_delta,
            previous_refresh_expiration.isoformat(),
          )

        if self._on_refresh_expiry_update is not None:
          await self._on_refresh_expiry_update(self._graphql_refresh_expiration)

        if token_rotated:
          self._graphql_refresh_token = new_refresh_token
          if self._on_token_refresh is not None:
            await self._on_token_refresh(new_refresh_token)
      elif (self._graphql_expiration is None or self._graphql_expiration < now()):
        raise AuthenticationException("Failed to retrieve auth token and current token is expired")
      else:
        _LOGGER.error("Failed to retrieve auth token")

  async def async_get_live_secret_key(self) -> str | None:
    """Return the account's live secret key as a MASKED display value (or None).

    EDF returns this length-preserving but masked (e.g. 'sk_li...*****'); it is NOT
    usable for authentication. Use it only as an existence check. A usable key is
    only obtainable from async_regenerate_secret_key().
    """
    await self.async_refresh_token()
    client = self._create_client_session()
    url = f'{self._base_url}/v1/graphql/'
    headers = { "Authorization": f"{self._graphql_token}", integration_context_header: "live-secret-key" }
    async with client.post(url, json={ "query": live_secret_key_query }, headers=headers) as response:
      body = await self.__async_read_response__(response, url)
    viewer = (body.get("data") or {}).get("viewer") if body else None
    return viewer.get("liveSecretKey") if viewer else None

  async def async_regenerate_secret_key(self) -> str:
    """Mint a new API secret key (invalidates any previously issued key) and return it."""
    await self.async_refresh_token()
    client = self._create_client_session()
    url = f'{self._base_url}/v1/graphql/'
    headers = { "Authorization": f"{self._graphql_token}", integration_context_header: "regenerate-secret-key" }
    async with client.post(url, json={ "query": regenerate_secret_key_mutation }, headers=headers) as response:
      body = await self.__async_read_response__(response, url)
    minted = (body.get("data") or {}).get("regenerateSecretKey") if body else None
    key = minted.get("key") if minted else None
    if not key:
      raise AuthenticationException("Failed to mint an API key from EDF Energy", [])
    return key

  async def async_ensure_api_key(self) -> str:
    """Mint a durable, usable API key for the current session.

    EDF only returns a usable key from regenerateSecretKey - the readable
    liveSecretKey is masked - so this always mints, which invalidates any key
    previously issued on the account (e.g. one another tool is using). Used to
    migrate an existing refresh-token session to the durable API-key model.
    """
    return await self.async_regenerate_secret_key()

  async def async_get_sunday_saver_challenge_id(self) -> str | None:
    """Fetch the current Sunday Saver campaign challengeId.

    Returns the challengeId string, or None if it cannot be determined.
    """
    url = 'https://www.edfenergy.com/support/energyhub/api/sunday-saver/v1/campaign'
    try:
      await self.async_refresh_token()
      client = self._create_client_session()
      async with client.get(url, headers={'Authorization': self._graphql_token, 'Accept': 'application/json'}) as response:
        if response.status != 200:
          _LOGGER.warning("Sunday Saver campaign endpoint returned HTTP %s", response.status)
          return None
        data = await response.json(content_type=None)
        challenge_id = (
          data.get('challengeId')
          or data.get('id')
          or (data.get('campaign') or {}).get('challengeId')
          or (data.get('campaign') or {}).get('id')
        )
        if challenge_id:
          _LOGGER.debug("Sunday Saver challengeId from campaign: %s", challenge_id)
        else:
          _LOGGER.warning("Could not find challengeId in campaign response: %s", str(data)[:200])
        return challenge_id
    except Exception as e:
      _LOGGER.warning("Failed to fetch Sunday Saver campaign: %s (%s)", e, type(e).__name__)
      return None

  async def async_get_sunday_saver_enrollment_status(self, account_id: str) -> bool | None:
    """Check whether this account is already enrolled in the Sunday Saver challenge.

    Returns True (enrolled), False (not enrolled), or None if the check could not be completed.
    """
    try:
      await self.async_refresh_token()
      url = (
        f'https://www.edfenergy.com/support/energyhub/api/sunday-saver/v1/accounts'
        f'/{account_id}/challenge/summary'
      )
      headers = {
        'Authorization': self._graphql_token,
        'Accept': 'application/json',
      }
      client = self._create_client_session()
      async with client.get(url, headers=headers) as response:
        if response.status == 200:
          data = await response.json(content_type=None)
          return _parse_football_enrollment_status(data)
        if response.status == 404:
          return False
        body = await response.text()
        _LOGGER.warning(
          "Sunday Saver enrollment check returned HTTP %s for %s. Body: %s",
          response.status, account_id, body[:500],
        )
        return None
    except Exception as e:
      _LOGGER.warning("Failed to check Sunday Saver enrollment for %s: %s (%s)", account_id, e, type(e).__name__)
      return None

  async def async_join_sunday_saver(self, account_id: str) -> tuple[bool, bool]:
    """Opt this account into the Sunday Saver challenge.

    Fetches the current challengeId from the campaign endpoint, checks enrollment,
    and POSTs to the register endpoint if not already enrolled.

    Returns (enrolled, newly_enrolled). enrolled is True if the account is now
    enrolled (either was already, or just registered). newly_enrolled is True only
    when a fresh registration POST was made successfully.
    """
    _FALLBACK_CHALLENGE_ID = 'sunday_saver_interest_capture_from_july26'

    challenge_id = await self.async_get_sunday_saver_challenge_id()
    if not challenge_id:
      _LOGGER.warning(
        "Sunday Saver sign-up for %s: could not retrieve challengeId from campaign, "
        "falling back to '%s'", account_id, _FALLBACK_CHALLENGE_ID
      )
      challenge_id = _FALLBACK_CHALLENGE_ID

    already_enrolled = await self.async_get_sunday_saver_enrollment_status(account_id)
    if already_enrolled is True:
      _LOGGER.info("Sunday Saver: account %s is already enrolled, skipping sign-up", account_id)
      return True, False

    try:
      await self.async_refresh_token()
      url = (
        f'https://www.edfenergy.com/support/energyhub/api/sunday-saver/v1/accounts'
        f'/{account_id}/challenge/register'
      )
      payload = {
        'accountNumber': account_id,
        'challengeType': 'SIGNUP',
        'challengeId': challenge_id,
      }
      headers = {
        'Authorization': self._graphql_token,
        'Accept': 'application/json',
        'Content-Type': 'application/json',
      }
      client = self._create_client_session()
      async with client.post(url, json=payload, headers=headers) as response:
        if response.status in (200, 201):
          _LOGGER.info("Sunday Saver: successfully enrolled account %s (challengeId=%s)", account_id, challenge_id)
          return True, True
        if response.status == 204:
          # 204 No Content: the register endpoint accepted the request but there is no active
          # challenge to join — Sunday Saver is paused between promotions (the challenge/summary
          # 'registration' section reports 'SundaySaverTurnedOff'). This is a benign no-op, not an
          # error and not an enrolment, so log quietly rather than warning on every refresh.
          _LOGGER.debug(
            "Sunday Saver sign-up returned 204 (no active challenge to join, promo paused) for %s",
            account_id,
          )
          return False, False
        body = await response.text()
        _LOGGER.warning(
          "Sunday Saver sign-up returned HTTP %s for %s. Body: %s",
          response.status, account_id, body[:500],
        )
        return False, False
    except Exception as e:
      _LOGGER.warning("Sunday Saver sign-up failed for %s: %s (%s)", account_id, e, type(e).__name__)
      return False, False

  # ── Flextras ────────────────────────────────────────────────────────────────
  # EDF's 2026 replacement for Sunday Saver. Joining is only possible in the EDF
  # mobile app, but the read endpoints and the bonus-hours claim accept the same
  # Kraken JWT as the rest of the integration.

  async def _async_get_edf_rest_json(self, url: str, request_context: str):
    """GET an edfenergy.com REST endpoint authenticated with the Kraken JWT.

    Returns the decoded JSON, or None if the request could not be completed.
    """
    try:
      await self.async_refresh_token()
      headers = {
        'Authorization': self._graphql_token,
        'Accept': 'application/json',
      }
      client = self._create_client_session()
      async with client.get(url, headers=headers) as response:
        if response.status == 200:
          self._rest_failures_logged.discard(request_context)
          return await response.json(content_type=None)
        if response.status == 404:
          return None
        body = await response.text()
        self._log_rest_failure(
          request_context,
          "%s returned HTTP %s. Body: %s", request_context, response.status, body[:500],
        )
        return None
    except Exception as e:
      self._log_rest_failure(
        request_context, "%s failed: %s (%s)", request_context, e, type(e).__name__
      )
      return None

  def _log_rest_failure(self, key: str, message: str, *args):
    """Warn the first time an endpoint fails, then keep the repeats at debug.

    The key is the request context, which already names the endpoint and the account, so
    each endpoint gets one warning rather than one per retry. A success clears it, so a
    fault that comes back later is reported again.
    """
    if key in self._rest_failures_logged:
      _LOGGER.debug(message, *args)
      return

    self._rest_failures_logged.add(key)
    _LOGGER.warning(message, *args)

  async def async_get_flextras_status(self, account_id: str):
    """Fetch Flextras registration state for an account.

    Returns a dict with registrationDate, tasteCardActivationDate, optedOut,
    optedOutDate, bonusHoursAwarded, claimedSignUpBonusHours and
    powerPerksSignUpDate, or None if unavailable.
    """
    return await self._async_get_edf_rest_json(
      f'https://edfenergy.com/support/cus-event/api/flextras/status/{account_id}',
      f'Flextras status check for {account_id}',
    )

  async def async_get_weekend_saver_eligibility(self, account_id: str, property_id: str):
    """Fetch Weekend Saver / bonus hours tile eligibility for a property."""
    return await self._async_get_edf_rest_json(
      f'https://www.edfenergy.com/support/energyhub/api/weekend-saver/v1'
      f'/{account_id}/{property_id}/eligibility',
      f'Weekend Saver eligibility for {account_id}/{property_id}',
    )

  async def async_get_weekend_saver_challenges(self, account_id: str, property_id: str):
    """Fetch the Weekend Saver challenge screen (server-driven UI).

    Contains the SIGNUP_BANNER canSignUp flag and the CHECKLIST of eligibility
    gates, which carry human-readable reasons when an account cannot join.
    """
    return await self._async_get_edf_rest_json(
      f'https://www.edfenergy.com/support/energyhub/api/weekend-saver/v1'
      f'/{account_id}/{property_id}/ui/challenges',
      f'Weekend Saver challenges for {account_id}/{property_id}',
    )

  async def _async_flextras_membership(self, account_id: str, action: str):
    """POST a Flextras membership change ('register' or 'opt-out').

    Both endpoints take no body - the account number in the path is the whole
    input - and answer in bulk form, e.g. {"registered": ["A-..."], "failed": []}.
    """
    try:
      await self.async_refresh_token()
      url = f'https://edfenergy.com/support/cus-event/api/flextras/{action}/{account_id}'
      headers = {
        'Authorization': self._graphql_token,
        'Accept': 'application/json',
        'Content-Type': 'application/json',
      }
      client = self._create_client_session()
      async with client.post(url, headers=headers) as response:
        if response.status in (200, 201):
          data = await response.json(content_type=None)
          if account_id in (data.get('failed') or []):
            _LOGGER.warning("Flextras %s reported failure for %s: %s", action, account_id, data)
            return None
          _LOGGER.info("Flextras %s succeeded for %s (%s)", action, account_id, str(data)[:200])
          return data
        body = await response.text()
        _LOGGER.warning(
          "Flextras %s returned HTTP %s for %s. Body: %s", action, response.status, account_id, body[:500]
        )
        return None
    except Exception as e:
      _LOGGER.warning("Flextras %s failed for %s: %s (%s)", action, account_id, e, type(e).__name__)
      return None

  async def async_register_flextras(self, account_id: str):
    """Join Flextras.

    Rejoining after opting out is permitted and non-destructive: bonus hours,
    tastecard and Power Perks registration all survive, though registrationDate
    resets to the day of rejoining.
    """
    return await self._async_flextras_membership(account_id, 'register')

  async def async_opt_out_flextras(self, account_id: str):
    """Leave Flextras. Reversible - see async_register_flextras."""
    return await self._async_flextras_membership(account_id, 'opt-out')

  async def async_get_saturday_reward_status(self, account_id: str):
    """The Saturday reward draw: whether today's is open, and every Saturday entered so
    far with its result and any prize. Parsing lives in api_client/saturday_reward.py."""
    return await self._async_get_edf_rest_json(
      f'https://edfenergy.com/support/cus-event/api/flextras/saturday-reward/{account_id}/status',
      f'Saturday reward status for {account_id}',
    )

  async def async_enter_saturday_reward(self, account_id: str):
    """Open today's door. No body; the reply carries the result straight away.

    Raises on failure rather than returning None, so the panel can say the door did not
    open rather than showing nothing and leaving the customer to wonder.
    """
    await self.async_refresh_token()
    headers = {
      'Authorization': self._graphql_token,
      'Accept': 'application/json',
      'Content-Type': 'application/json',
    }
    url = f'https://edfenergy.com/support/cus-event/api/flextras/saturday-reward/{account_id}/enter'
    client = self._create_client_session()
    async with client.post(url, headers=headers) as response:
      body = await response.text()
      if response.status not in (200, 201):
        raise ApiException(
          f'Opening the Saturday reward failed with HTTP {response.status}: {body[:500]}'
        )
      try:
        return json.loads(body) if body else {}
      except ValueError:
        return {}

  async def async_get_flextras_booked_hours(self, account_id: str, property_id: str):
    """Fetch the Flextras hours screen, which carries the free hours the customer booked.

    Returns the raw server-driven UI payload, or None if it could not be fetched. Parsing
    lives in api_client/flextras_hours.py.
    """
    return await self._async_get_edf_rest_json(
      f'https://www.edfenergy.com/support/energyhub/api/weekend-saver/v1'
      f'/{account_id}/{property_id}/ui/hours',
      f'Flextras booked hours for {account_id}/{property_id}',
    )

  async def async_get_flextras_bookable_days(self, account_id: str, property_id: str):
    """Fetch the book-hours screen, which lists the days currently on offer."""
    return await self._async_get_edf_rest_json(
      f'https://www.edfenergy.com/support/energyhub/api/weekend-saver/v1'
      f'/{account_id}/{property_id}/ui/hours/select-days',
      f'Flextras bookable days for {account_id}/{property_id}',
    )

  async def async_get_flextras_day_slots(self, account_id: str, property_id: str, date: str):
    """Fetch the hourly slots for one day, and whether each is still free to take.

    `date` is an ISO date; EDF wants it as DD/MM/YYYY, url encoded.
    """
    year, month, day = date.split("-")
    return await self._async_get_edf_rest_json(
      f'https://www.edfenergy.com/support/energyhub/api/reward/v1'
      f'/{account_id}/{property_id}/timeslots?date={day}%2F{month}%2F{year}',
      f'Flextras slots for {account_id}/{property_id} on {date}',
    )

  async def async_put_flextras_bookings(self, account_id: str, property_id: str,
                                        booking_window: str, payload: dict):
    """Replace the booked hours for a booking window.

    This is a whole-set replace, not an incremental add: whatever is left out of the
    payload is cancelled, and an empty list cancels everything. Callers must therefore
    send the complete desired set.

    Unlike the reads, a failure here raises rather than returning None. A booking that
    silently did nothing is worse than an error - the customer would believe hours were
    held when they were not.
    """
    await self.async_refresh_token()
    headers = {
      'Authorization': self._graphql_token,
      'Accept': 'application/json',
      'Content-Type': 'application/json',
    }
    url = (f'https://www.edfenergy.com/support/energyhub/api/reward/v1'
           f'/{account_id}/{property_id}/bookings/{booking_window}/timeslots')
    client = self._create_client_session()
    async with client.put(url, headers=headers, json=payload) as response:
      body = await response.text()
      if response.status not in (200, 201, 204):
        raise ApiException(
          f'Booking free hours failed with HTTP {response.status}: {body[:500]}'
        )
      try:
        return json.loads(body) if body else {}
      except ValueError:
        return {}

  async def async_get_free_energy_events(self, account_id: str, property_id: str):
    """Fetch the free energy events screen: one-off free electricity blocks such as the
    Christmas 2026 eight free hours, with the slots on offer and which one is booked.

    Returns the raw server-driven UI payload, or None if it could not be fetched. Parsing
    lives in api_client/free_energy_events.py.
    """
    return await self._async_get_edf_rest_json(
      f'https://www.edfenergy.com/support/energyhub/api/energy-events/v1'
      f'/{account_id}/{property_id}/ui/free-energy-events',
      f'Free energy events for {account_id}/{property_id}',
    )

  async def async_put_free_energy_event_signup(self, account_id: str, property_id: str, payload: dict):
    """Book, or move, the slot for a free energy event.

    One slot per event: sending a different slot replaces the earlier choice. As with the
    Flextras booking, a failure raises rather than returning None - a booking that
    silently did nothing would leave the customer believing hours were held.
    """
    await self.async_refresh_token()
    headers = {
      'Authorization': self._graphql_token,
      'Accept': 'application/json',
      'Content-Type': 'application/json',
    }
    url = (f'https://www.edfenergy.com/support/energyhub/api/energy-events/v1'
           f'/{account_id}/{property_id}/signups')
    client = self._create_client_session()
    async with client.put(url, headers=headers, json=payload) as response:
      body = await response.text()
      if response.status not in (200, 201, 204):
        raise ApiException(
          f'Booking the free energy event failed with HTTP {response.status}: {body[:500]}'
        )
      try:
        return json.loads(body) if body else {}
      except ValueError:
        return {}

  async def async_register_power_perks(self, account_id: str):
    """Register the account for Power Perks.

    Power Perks offers short-notice (typically day-before) free electricity slots.
    The request takes no body - the account number in the path is the whole input.
    Returns the response dict on success, or None if the request failed.
    """
    try:
      await self.async_refresh_token()
      url = (
        f'https://edfenergy.com/support/cus-event/api/flextras/power-perks'
        f'/register/{account_id}'
      )
      headers = {
        'Authorization': self._graphql_token,
        'Accept': 'application/json',
        'Content-Type': 'application/json',
      }
      client = self._create_client_session()
      async with client.post(url, headers=headers) as response:
        if response.status in (200, 201):
          data = await response.json(content_type=None)
          _LOGGER.info("Power Perks: registered account %s (%s)", account_id, str(data)[:200])
          return data
        body = await response.text()
        _LOGGER.warning(
          "Power Perks registration returned HTTP %s for %s. Body: %s",
          response.status, account_id, body[:500],
        )
        return None
    except Exception as e:
      _LOGGER.warning(
        "Power Perks registration failed for %s: %s (%s)", account_id, e, type(e).__name__
      )
      return None

  async def async_get_feature_flag(self, flag: str):
    """Read an EDF Energy Hub feature flag.

    Returns e.g. {"name": "bonusHoursEnabled", "enabled": false,
    "nextCampaignId": null, ...}. nextCampaignId is how the app learns that a
    campaign is scheduled, so this is a useful launch canary.
    """
    return await self._async_get_edf_rest_json(
      f'https://www.edfenergy.com/support/energyhub/api/feature/v1?flag={flag}',
      f'Feature flag {flag}',
    )

  async def async_claim_flextras_bonus_hours(self, account_id: str, property_id: str):
    """Claim the Flextras joining bonus hours.

    Returns the response dict (hoursAwarded, claimedSignUpBonusHours) on success,
    or None if the claim could not be made. Claiming again once already claimed is
    harmless - EDF simply reports the existing award.
    """
    try:
      await self.async_refresh_token()
      url = (
        f'https://edfenergy.com/support/cus-event/api/flextras/bonus-hours'
        f'/{account_id}/claim'
      )
      headers = {
        'Authorization': self._graphql_token,
        'Accept': 'application/json',
        'Content-Type': 'application/json',
      }
      client = self._create_client_session()
      async with client.post(url, json={'propertyId': str(property_id)}, headers=headers) as response:
        if response.status in (200, 201):
          data = await response.json(content_type=None)
          _LOGGER.info(
            "Flextras: claimed bonus hours for %s (%s)", account_id, str(data)[:200]
          )
          return data
        body = await response.text()
        _LOGGER.warning(
          "Flextras bonus hours claim returned HTTP %s for %s. Body: %s",
          response.status, account_id, body[:500],
        )
        return None
    except Exception as e:
      _LOGGER.warning(
        "Flextras bonus hours claim failed for %s: %s (%s)", account_id, e, type(e).__name__
      )
      return None

  async def async_get_football_enrollment_status(self, account_id: str) -> bool | None:
    # ARCHIVED — World Cup 2026 ended 2026-07-19. Always returns None.
    # Restore body below when a new football tournament begins.
    return None

    # ↓↓↓ archived enrollment API call body ↓↓↓
    """Check whether this account is enrolled in the football_2026 free electricity offer.

    Returns True (enrolled), False (not enrolled), or None if the check could not be completed.
    The EDF website API uses the same Kraken JWT but with no prefix on the Authorization header.
    """
    try:
      await self.async_refresh_token()
      url = (
        f'https://www.edfenergy.com/support/energyhub/api/sunday-saver/v1/accounts'
        f'/{account_id}/challenge/summary?loyaltyEventType=football_2026'
      )
      headers = {
        'Authorization': self._graphql_token,
        'Accept': 'application/json',
      }
      client = self._create_client_session()
      async with client.get(url, headers=headers) as response:
        if response.status == 200:
          data = await response.json(content_type=None)
          return _parse_football_enrollment_status(data)
        if response.status == 404:
          return False
        body = await response.text()
        _LOGGER.warning(
          "Football enrollment check returned HTTP %s for %s. Body: %s",
          response.status, account_id, body[:500],
        )
        return None
    except Exception as e:
      _LOGGER.warning("Failed to check football enrollment for %s: %s (%s)", account_id, e, type(e).__name__)
      return None


  def map_electricity_meters(self, meter_point):
    is_export = (meter_point["meterPoint"]["direction"] == 'EXPORT') \
      if "meterPoint" in meter_point and "direction" in meter_point["meterPoint"] and meter_point["meterPoint"]["direction"] is not None \
      else None
    meters = list(
      map(lambda m: {
        "active_from": parse_date(m["activeFrom"]) if m["activeFrom"] is not None else None,
        "active_to": parse_date(m["activeTo"]) if m["activeTo"] is not None else None,
        "serial_number": m["serialNumber"],
        "is_export": is_export if is_export is not None else m["smartExportElectricityMeter"] is not None,
        "is_smart_meter": f'{m["meterType"]}'.startswith("S1") or f'{m["meterType"]}'.startswith("S2"),
        "device_id": m["smartImportElectricityMeter"]["deviceId"] if m["smartImportElectricityMeter"] is not None else None,
        "manufacturer": m["smartImportElectricityMeter"]["manufacturer"] 
          if m["smartImportElectricityMeter"] is not None 
          else m["smartExportElectricityMeter"]["manufacturer"] 
          if m["smartExportElectricityMeter"] is not None
          else m["makeAndType"],
        "model": m["smartImportElectricityMeter"]["model"] 
          if m["smartImportElectricityMeter"] is not None 
          else m["smartExportElectricityMeter"]["model"] 
          if m["smartExportElectricityMeter"] is not None
          else None,
        "firmware": m["smartImportElectricityMeter"]["firmwareVersion"] 
          if m["smartImportElectricityMeter"] is not None 
          else m["smartExportElectricityMeter"]["firmwareVersion"] 
          if m["smartExportElectricityMeter"] is not None
          else None
        },
        meter_point["meterPoint"]["meters"]
        if "meterPoint" in meter_point and "meters" in meter_point["meterPoint"] and meter_point["meterPoint"]["meters"] is not None
        else []
      )
    )

    meters.sort(key=lambda meter: meter["active_from"], reverse=True)

    return {
      "mpan": meter_point["meterPoint"]["mpan"],
      "meters": meters,
      "agreements": list(map(lambda a: {
        "start": a["validFrom"],
        "end": a["validTo"],
        "tariff_code": a["tariff"]["tariffCode"] if "tariff" in a and "tariffCode" in a["tariff"] else None,
        "product_code": a["tariff"]["productCode"] if "tariff" in a and "productCode" in a["tariff"] else None,
      }, 
      meter_point["meterPoint"]["agreements"]
      if "meterPoint" in meter_point and "agreements" in meter_point["meterPoint"] and meter_point["meterPoint"]["agreements"] is not None
      else []
    ))
  }

  def map_gas_meters(self, meter_point):
    meters = list(
      map(lambda m: {
        "active_from": parse_date(m["activeFrom"]) if m["activeFrom"] is not None else None,
        "active_to": parse_date(m["activeTo"]) if m["activeTo"] is not None else None,
        "serial_number": m["serialNumber"],
        "consumption_units": m["consumptionUnits"],
        "is_smart_meter": m["mechanism"] == "S1" or m["mechanism"] == "S2",
        "device_id": m["smartGasMeter"]["deviceId"] if m["smartGasMeter"] is not None else None,
        "manufacturer": m["smartGasMeter"]["manufacturer"] 
          if m["smartGasMeter"] is not None 
          else m["modelName"],
        "model": m["smartGasMeter"]["model"] 
          if m["smartGasMeter"] is not None 
          else None,
        "firmware": m["smartGasMeter"]["firmwareVersion"] 
          if m["smartGasMeter"] is not None 
          else None
      },
      meter_point["meterPoint"]["meters"]
      if "meterPoint" in meter_point and "meters" in meter_point["meterPoint"] and meter_point["meterPoint"]["meters"] is not None
      else []
      )
    )

    meters.sort(key=lambda meter: meter["active_from"], reverse=True)

    return {
      "mprn": meter_point["meterPoint"]["mprn"],
      "meters": meters,
      "agreements": list(map(lambda a: {
          "start": a["validFrom"],
          "end": a["validTo"],
          "tariff_code": a["tariff"]["tariffCode"] if "tariff" in a and "tariffCode" in a["tariff"] else None,
          "product_code": a["tariff"]["productCode"] if "tariff" in a and "productCode" in a["tariff"] else None,
        },
        meter_point["meterPoint"]["agreements"]
        if "meterPoint" in meter_point and "agreements" in meter_point["meterPoint"] and meter_point["meterPoint"]["agreements"] is not None
        else []
      ))
    }
  
  def map_properties(self, properties):
    property_ids = []
    for property in properties:
      if ("occupancyPeriods" in property and property["occupancyPeriods"] is not None):
        for period in property["occupancyPeriods"]:
          if "effectiveTo" in period and (period["effectiveTo"] is None or parse_datetime(period["effectiveTo"]) < now()):
            property_ids.append(property["id"])
    return property_ids

  async def async_check_headers(self):
    """Checks the headers are set correctly"""
    try:
      request_context = "test-headers"
      client = self._create_client_session()
      url = f'http://httpbin.org/headers'
      headers = { "Authorization": f"TEST", integration_context_header: request_context }
      async with client.get(url, headers=headers) as response:

        text = await response.text()
        response_body = json.loads(text)

        integration_context_header_present = integration_context_header in response_body['headers'] and response_body['headers'][integration_context_header] == request_context
        authorization_header_present = 'Authorization' in response_body['headers'] and response_body['headers']['Authorization'] == 'TEST'
        user_agent_header_present = 'User-Agent' in response_body['headers'] and response_body['headers']['User-Agent'] == self._default_headers['user-agent']
        
        _LOGGER.debug(f'integration_context_header_present: {integration_context_header_present}; authorization_header_present: {authorization_header_present}; user_agent_header_present: {user_agent_header_present}')
        _LOGGER.debug(f'Header response: {text}')

        return (
          integration_context_header_present and
          authorization_header_present and
          user_agent_header_present
        )
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
    
    return None
    
  async def async_get_account(self, account_id):
    """Get the user's account"""
    await self.async_refresh_token()

    try:
      request_context = "get-account"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      # Get account response
      payload = { "query": account_query.format(account_id=account_id) }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as account_response:
        account_response_body = await self.__async_read_response__(account_response, url)
        _LOGGER.debug(f'account: {account_response_body}')

        if (account_response_body is not None and 
            "data" in account_response_body and 
            "account" in account_response_body["data"] and 
            account_response_body["data"]["account"] is not None):
          return {
            "id": account_id,
            "property_ids": list(
              self.map_properties(
                account_response_body["data"]["properties"]
                if "data" in account_response_body and "properties" in account_response_body["data"]
                else []
              )
            ),
            "electricity_meter_points": list(map(self.map_electricity_meters, 
              account_response_body["data"]["account"]["electricityAgreements"]
              if "electricityAgreements" in account_response_body["data"]["account"] and account_response_body["data"]["account"]["electricityAgreements"] is not None
              else []
            )),
            "gas_meter_points": list(map(self.map_gas_meters,
              account_response_body["data"]["account"]["gasAgreements"] 
              if "gasAgreements" in account_response_body["data"]["account"] and account_response_body["data"]["account"]["gasAgreements"] is not None
              else []
            )),
          }
        else:
          _LOGGER.error("Failed to retrieve account")
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
    
    return None

  async def async_get_smart_meter_consumption(self, device_id: str, period_from: datetime, period_to: datetime):
    """Get the user's smart meter consumption"""
    await self.async_refresh_token()

    try:
      request_context = "home-mini-consumption"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'

      payload = { "query": live_consumption_query.format(device_id=device_id, period_from=period_from.strftime("%Y-%m-%dT%H:%M:%S%z"), period_to=period_to.strftime("%Y-%m-%dT%H:%M:%S%z")) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as live_consumption_response:
        response_body = await self.__async_read_response__(live_consumption_response, url)

        if (response_body is not None and "data" in response_body and "smartMeterTelemetry" in response_body["data"] and response_body["data"]["smartMeterTelemetry"] is not None and len(response_body["data"]["smartMeterTelemetry"]) > 0):
          return list(map(lambda mp: {
            "total_consumption": float(mp["consumption"]) / 1000 if "consumption" in mp and mp["consumption"] is not None else None,
            "total_export": float(mp["export"]) / 1000 if "export" in mp and mp["export"] is not None else None,
            "consumption": float(mp["consumptionDelta"]) / 1000 if "consumptionDelta" in mp and mp["consumptionDelta"] is not None else 0,
            "demand": float(mp["demand"]) if "demand" in mp and mp["demand"] is not None else None,
            "start": parse_datetime(mp["readAt"]),
            "end": parse_datetime(mp["readAt"]) + timedelta(minutes=30)
          }, response_body["data"]["smartMeterTelemetry"]))
        else:
          _LOGGER.debug(f"Failed to retrieve smart meter consumption data - device_id: {device_id}; period_from: {period_from}; period_to: {period_to}")
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    return None

  # ── Hidden product fallback ─────────────────────────────────────────────────
  # EDF hide a withdrawn product version from the public pricing API for a couple of weeks
  # while comparison sites finish their sign-ups, so everything under /v1/products answers
  # 404 for it even though customers are still on it. The account's agreement still knows
  # the tariff and its prices, so when a pricing call gets a 404 we price from that instead.

  _AGREEMENT_TARIFFS_CACHE_SECONDS = 15 * 60

  def set_account_id(self, account_id: str):
    self._account_id = account_id

  async def async_get_agreement_tariffs(self) -> dict[str, dict] | None:
    """The account's active agreements indexed by tariff code, cached for 15 minutes."""
    if self._account_id is None:
      return None

    current = now()
    if self._agreement_tariffs_cache is not None:
      fetched_at, tariffs = self._agreement_tariffs_cache
      if (current - fetched_at).total_seconds() < self._AGREEMENT_TARIFFS_CACHE_SECONDS:
        return tariffs

    await self.async_refresh_token()
    try:
      request_context = "agreement-tariffs"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": agreement_tariffs_query.format(account_id=self._account_id) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    tariffs = parse_agreement_tariffs(response_body)
    self._agreement_tariffs_cache = (current, tariffs)
    return tariffs

  def _log_hidden_product(self, product_code: str, tariff_code: str, priced: bool, reason: str = ""):
    """Say once per product that the pricing API has hidden it and what we did about it."""
    key = f"{product_code}:{priced}"
    if key in self._hidden_products_logged:
      return
    self._hidden_products_logged.add(key)
    if priced:
      _LOGGER.warning(
        f"Product '{product_code}' is not available from the EDF pricing API (EDF hide recently withdrawn "
        f"products for a while). Pricing tariff '{tariff_code}' from your account's agreement instead."
      )
    else:
      _LOGGER.warning(
        f"Product '{product_code}' is not available from the EDF pricing API and tariff '{tariff_code}' "
        f"could not be priced from your account's agreement{reason}. Rates will be unavailable until EDF "
        f"restore the product, usually within a couple of weeks of a new version launching."
      )

  async def async_get_applicable_rates(self, mpxn: str, period_from: datetime, period_to: datetime) -> list:
    """The rates that applied to a meter over an arbitrary period, from the account.

    Unlike the agreement's own rates, which only cover roughly a day either side of now,
    this answers for any period - which is what pricing yesterday's consumption needs when
    the product is hidden from the pricing API. Prices come back exclusive of VAT.
    """
    if self._account_id is None or mpxn is None:
      return []
    await self.async_refresh_token()
    try:
      request_context = "applicable-rates"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = {
        "query": applicable_rates_query,
        "variables": {
          "accountNumber": self._account_id,
          "mpxn": str(mpxn),
          "startAt": period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "endAt": period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
      }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    return parse_applicable_rates(response_body)

  async def _async_rates_from_agreement(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime, is_smart_meter: bool, price_cap: float | None) -> list:
    """Rates for a hidden product from the account, or [] if that is not possible."""
    tariffs = await self.async_get_agreement_tariffs()
    info = (tariffs or {}).get(tariff_code)
    if info is None:
      self._log_hidden_product(product_code, tariff_code, False, " (no active agreement with that tariff code)")
      return []

    # The agreement's own rates only stretch about a day either side of now. Anything older -
    # pricing yesterday's consumption, say - has to come from applicableRates instead, or the
    # caller gets nothing and silently publishes no consumption at all.
    if not agreement_covers_period(info, period_from, period_to):
      bands = await self.async_get_applicable_rates(info.get("mpxn"), period_from, period_to)
      if bands:
        rates = applicable_rates_to_results(bands, info, period_from, period_to, price_cap)
        if rates:
          self._log_hidden_product(product_code, tariff_code, True)
          rates.sort(key=get_start)
          return rates
      _LOGGER.debug(
        f"applicableRates returned nothing for '{tariff_code}' over {period_from} - {period_to}; "
        "falling back to the agreement's own rates"
      )

    is_night_rate = (lambda rate: self.__is_night_rate(rate, is_smart_meter)) if info.get("type") == AGREEMENT_DAY_NIGHT else None
    rates = agreement_rates_to_results(info, period_from, period_to, price_cap, is_night_rate)
    if rates is None:
      self._log_hidden_product(product_code, tariff_code, False, f" (tariff type {info.get('type')} needs time bands the agreement does not carry)")
      return []

    self._log_hidden_product(product_code, tariff_code, True)
    rates.sort(key=get_start)
    return rates

  async def _async_standing_charge_from_agreement(self, product_code: str, tariff_code: str):
    """Standing charge for a hidden product from the account's agreement, or None."""
    tariffs = await self.async_get_agreement_tariffs()
    info = (tariffs or {}).get(tariff_code)
    charge = agreement_standing_charge(info)
    if charge is None:
      self._log_hidden_product(product_code, tariff_code, False, " (no active agreement with that tariff code)")
      return None
    self._log_hidden_product(product_code, tariff_code, True)
    return charge

  async def async_get_electricity_standard_rates(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime):
    """Get the current standard rates"""
    results = []

    try:
      request_context = "electricity-rates"
      client = self._create_client_session()
      headers = { integration_context_header: request_context }
      auth = await self._async_get_rest_auth(headers)
      page = 1
      has_more_rates = True
      while has_more_rates:
        url = f'{self._base_url}/v1/products/{product_code}/electricity-tariffs/{tariff_code}/standard-unit-rates?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&page={page}'
        async with client.get(url, auth=auth, headers=headers) as response:
          data = await self.__async_read_response__(response, url)
          if data is None:
            return await self._async_rates_from_agreement(product_code, tariff_code, period_from, period_to, False, self._electricity_price_cap)
          else:
            results = results + rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._electricity_price_cap, self._favour_direct_debit_rates)
            has_more_rates = "next" in data and data["next"] is not None
            if has_more_rates:
              page = page + 1
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
    
    results.sort(key=get_start)
    return results

  async def async_get_electricity_day_night_rates(self, product_code: str, tariff_code: str, is_smart_meter: bool, period_from: datetime, period_to: datetime):
    """Get the current day and night rates"""
    results = []

    try:
      request_context = "electricity-rates"
      client = self._create_client_session()
      headers = { integration_context_header: request_context }
      auth = await self._async_get_rest_auth(headers)
      url = f'{self._base_url}/v1/products/{product_code}/electricity-tariffs/{tariff_code}/day-unit-rates?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      async with client.get(url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if data is None:
          return await self._async_rates_from_agreement(product_code, tariff_code, period_from, period_to, is_smart_meter, self._electricity_price_cap)
        else:
          # Normalise the rates to be in 30 minute increments and remove any rates that fall outside of our day period
          day_rates = rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._electricity_price_cap, self._favour_direct_debit_rates)
          for rate in day_rates:
            if self.__is_night_rate(rate, is_smart_meter) == False:
              results.append(rate)

      url = f'{self._base_url}/v1/products/{product_code}/electricity-tariffs/{tariff_code}/night-unit-rates?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      async with client.get(url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if data is None:
          return await self._async_rates_from_agreement(product_code, tariff_code, period_from, period_to, is_smart_meter, self._electricity_price_cap)

        # Normalise the rates to be in 30 minute increments and remove any rates that fall outside of our night period
        night_rates = rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._electricity_price_cap, self._favour_direct_debit_rates)
        for rate in night_rates:
          if self.__is_night_rate(rate, is_smart_meter) == True:
            results.append(rate)
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    # Because we retrieve our day and night periods separately over a 2 day period, we need to sort our rates 
    results.sort(key=get_start)

    return results

  async def async_get_electricity_rates(self, product_code: str, tariff_code: str, is_smart_meter: bool, period_from: datetime, period_to: datetime):
    """Get the current rates"""

    if is_day_night_tariff(tariff_code):
      return await self.async_get_electricity_day_night_rates(product_code, tariff_code, is_smart_meter, period_from, period_to)
    else:
      return await self.async_get_electricity_standard_rates(product_code, tariff_code, period_from, period_to)
      
  async def async_get_electricity_measurements(self, mpan: str, period_from: datetime, period_to: datetime, is_export: bool = False):
    """Half-hourly readings for a meter point from Kraken, following every page.

    The fallback for issue #43, where the REST consumption endpoint answers nothing for an
    export meter. Asked by meter number and direction, so it needs no serial number.
    """
    if self._account_id is None or mpan is None:
      return None

    await self.async_refresh_token()
    results = []
    cursor = None
    # A day is 48 readings, so a page covers two; the guard is only there to make sure a
    # cursor EDF never stop handing back cannot spin forever.
    for _ in range(40):
      try:
        request_context = "electricity-measurements"
        client = self._create_client_session()
        url = f'{self._base_url}/v1/graphql/'
        payload = {
          "query": measurements_query,
          "variables": {
            "accountNumber": self._account_id,
            "mpxn": str(mpan),
            "direction": MEASUREMENT_EXPORT if is_export else MEASUREMENT_IMPORT,
            "startAt": period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endAt": period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "first": MEASUREMENT_PAGE_SIZE,
            "cursor": cursor,
            "timezone": MEASUREMENT_TIMEZONE,
          },
        }
        headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
        async with client.post(url, json=payload, headers=headers) as response:
          response_body = await self.__async_read_response__(response, url)
      except TimeoutError:
        _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
        raise TimeoutException()

      results = results + parse_measurements(response_body, period_from, period_to)
      cursor = next_cursor(response_body)
      if cursor is None:
        break

    results.sort(key=self.__get_interval_end)
    return results

  async def async_get_electricity_consumption(self, mpan: str, serial_number: str, period_from: datetime | None = None, period_to: datetime | None = None, page_size: int | None = None, is_export: bool = False, meter_active_from: datetime | None = None, meter_active_to: datetime | None = None):
    """Get the current electricity consumption

    meter_active_from/meter_active_to bound the readings to the time this meter was the one
    fitted (issue #62). The meter point fallback carries no serial number, so without the
    bounds every meter ever listed on the point is handed the same readings. The meter's own
    endpoint answers with zeros for days before it was fitted, which would otherwise be
    imported as real days and given a standing charge.
    """

    try:
      request_context = "electricity-consumption"
      client = self._create_client_session()
      headers = { integration_context_header: request_context }
      auth = await self._async_get_rest_auth(headers)

      query_params = []
      if period_from is not None:
        query_params.append(f'period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}')

      if period_to is not None:
        query_params.append(f'period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}')

      if page_size is not None:
        query_params.append(f'page_size={page_size}')

      query_string = '&'.join(query_params)

      url = f"{self._base_url}/v1/electricity-meter-points/{mpan}/meters/{serial_number}/consumption{f'?{query_string}' if len(query_string) > 0 else ''}"
      async with client.get(url, auth=auth, headers=headers) as response:
        
        data = await self.__async_read_response__(response, url)
        rest_answered = data is not None and "results" in data
        results = []
        if rest_answered:
          data = data["results"]
          for item in data:
            item = self.__process_consumption(item)

            # For some reason, the end point sometimes returns slightly more data than we requested, so we need to filter out the results
            if (period_from is None or as_utc(item["start"]) >= period_from) and (period_to is None or as_utc(item["end"]) <= period_to):
              results.append(item)
            else:
              _LOGGER.debug(f'Skipping gas consumption item due to outside requested scope - period_from: {period_from}; period_to: {period_to}; item: {item}; mpan: {mpan}; serial_number: {serial_number}')
          
          results.sort(key=self.__get_interval_end)
          results = clamp_to_meter_window(results, meter_active_from, meter_active_to)
          if len(results) > 0:
            return results

        # Nothing from REST. Reported for export meters on some accounts (issue #43), where
        # Kraken's measurements connection has the readings REST will not give up.
        fallback_from, fallback_to = period_from, period_to
        if fallback_from is None or fallback_to is None:
          # The previous-consumption sensors ask by page size rather than by period, then
          # pick the latest whole day out of what comes back, so the fallback has to invent
          # a window wide enough to hold one. A probe asking for a reading or two is left
          # alone - diagnostics only wants to know whether the endpoint answers at all.
          if page_size is not None and page_size < MEASUREMENT_MINIMUM_PAGE_SIZE:
            return results if rest_answered else None
          fallback_to = now()
          fallback_from = fallback_to - timedelta(days=MEASUREMENT_FALLBACK_DAYS)

        if meter_active_from is not None and fallback_from < meter_active_from:
          fallback_from = meter_active_from
        if meter_active_to is not None and fallback_to > meter_active_to:
          fallback_to = meter_active_to
        if fallback_from >= fallback_to:
          # The meter wasn't fitted at any point in the window, so it recorded nothing in it.
          return results

        measurements = await self.async_get_electricity_measurements(mpan, fallback_from, fallback_to, is_export)
        if measurements:
          self._log_consumption_from_measurements(mpan, is_export)
          return measurements

        # An empty list and None mean different things to the callers: one is "the meter
        # recorded nothing", the other is "we could not find out".
        return results if rest_answered else None
        
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  def _log_consumption_from_measurements(self, mpan: str, is_export: bool):
    """Say once per meter that REST had nothing and where the readings came from instead."""
    key = f"measurements:{mpan}"
    if key in self._hidden_products_logged:
      return
    self._hidden_products_logged.add(key)
    _LOGGER.warning(
      f"The EDF consumption endpoint returned no readings for {'export' if is_export else 'import'} meter "
      f"point {mpan}. Reading them from your account instead."
    )

  async def async_get_gas_rates(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime):
    """Get the gas rates"""
    results = []

    try:
      request_context = "gas-rates"
      client = self._create_client_session()
      headers = { integration_context_header: request_context }
      auth = await self._async_get_rest_auth(headers)
      url = f'{self._base_url}/v1/products/{product_code}/gas-tariffs/{tariff_code}/standard-unit-rates?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      async with client.get(url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if data is None:
          return await self._async_rates_from_agreement(product_code, tariff_code, period_from, period_to, False, self._gas_price_cap)
        else:
          results = rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._gas_price_cap, self._favour_direct_debit_rates)

      return results
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_gas_consumption(self, mprn: str, serial_number: str, period_from: datetime | None = None, period_to: datetime | None = None, page_size: int | None = None, meter_active_from: datetime | None = None, meter_active_to: datetime | None = None):
    """Get gas consumption. meter_active_from/meter_active_to work as they do for electricity."""
    
    try:
      request_context = "gas-consumption"
      client = self._create_client_session()
      headers = { integration_context_header: request_context }
      auth = await self._async_get_rest_auth(headers)

      query_params = []
      if period_from is not None:
        query_params.append(f'period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}')

      if period_to is not None:
        query_params.append(f'period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}')

      if page_size is not None:
        query_params.append(f'page_size={page_size}')

      query_string = '&'.join(query_params)

      url = f"{self._base_url}/v1/gas-meter-points/{mprn}/meters/{serial_number}/consumption{f'?{query_string}' if len(query_string) > 0 else ''}"
      async with client.get(url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if (data is not None and "results" in data):
          data = data["results"]
          results = []
          for item in data:
            item = self.__process_consumption(item)

            # For some reason, the end point sometimes returns slightly more data than we requested, so we need to filter out the results
            if (period_from is None or as_utc(item["start"]) >= period_from) and (period_to is None or as_utc(item["end"]) <= period_to): 
              results.append(item)
            else:
              _LOGGER.debug(f'Skipping gas consumption item due to outside requested scope - period_from: {period_from}; period_to: {period_to}; item: {item}; mprn: {mprn}; serial_number: {serial_number}')

          results.sort(key=self.__get_interval_end)
          return clamp_to_meter_window(results, meter_active_from, meter_active_to)
        
        return None
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_product(self, product_code: str):
    """Get all products"""

    try:
      request_context = "get-product-info"
      client = self._create_client_session()
      headers = { integration_context_header: request_context }
      auth = await self._async_get_rest_auth(headers)
      url = f'{self._base_url}/v1/products/{product_code}'
      async with client.get(url, auth=auth, headers=headers) as response:
        product = await self.__async_read_response__(response, url)
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    if product is not None:
      return product

    # EDF hide a product from the pricing API for a couple of weeks after withdrawing it,
    # so a 404 here does not mean the tariff is unknown - only that it is not on sale. If
    # the account is actually on it, report it as known so no repair notice is raised for
    # something the customer can neither see nor fix.
    tariffs = await self.async_get_agreement_tariffs()
    for info in (tariffs or {}).values():
      if info.get("product_code") == product_code:
        _LOGGER.debug(f"Product '{product_code}' is hidden from the pricing API but is on the account")
        return { "code": product_code, "is_from_agreement": True }

    return None

  async def async_get_electricity_standing_charge(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime):
    """Get the electricity standing charges"""
    result = None

    try:
      request_context = "electricity-standing-charge"
      client = self._create_client_session()
      headers = { integration_context_header: request_context }
      auth = await self._async_get_rest_auth(headers)
      url = f'{self._base_url}/v1/products/{product_code}/electricity-tariffs/{tariff_code}/standing-charges?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      async with client.get(url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if (data is not None and "results" in data and len(data["results"]) > 0):
          result = get_standing_charge(data["results"], tariff_code, self._favour_direct_debit_rates)

      if data is None:
        result = await self._async_standing_charge_from_agreement(product_code, tariff_code)

      return result
    except TimeoutError:
        _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
        raise TimeoutException()

  async def async_get_gas_standing_charge(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime):
    """Get the gas standing charges"""
    result = None

    try:
      request_context = "gas-standing-charge"
      client = self._create_client_session()
      headers = { integration_context_header: request_context }
      auth = await self._async_get_rest_auth(headers)
      url = f'{self._base_url}/v1/products/{product_code}/gas-tariffs/{tariff_code}/standing-charges?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      async with client.get(url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if (data is not None and "results" in data and len(data["results"]) > 0):
          result = get_standing_charge(data["results"], tariff_code, self._favour_direct_debit_rates)

      if data is None:
        result = await self._async_standing_charge_from_agreement(product_code, tariff_code)

      return result
    except TimeoutError:
        _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
        raise TimeoutException()
  
  async def async_get_intelligent_dispatches(self, account_id: str, device_id: str):
    """Get the user's intelligent dispatches"""
    await self.async_refresh_token()

    try:
      request_context = "intelligent-dispatches"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_dispatches_query.format(account_id=account_id, device_id=device_id) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url, accepted_error_codes=['KT-CT-4340'])
        _LOGGER.debug(f'async_get_intelligent_dispatches: {response_body}')

        current_state = None
        if (response_body is not None and "data" in response_body and "devices" in response_body["data"]):
          for device in response_body["data"]["devices"]:
            if device["id"] == device_id:
              current_state = device["status"]["currentState"]

        if (response_body is not None and "data" in response_body):
          planned_dispatches = list(map(lambda ev: IntelligentDispatchItem(
              as_utc(parse_datetime(ev["start"])),
              as_utc(parse_datetime(ev["end"])),
              float(ev["energyAddedKwh"]) if "energyAddedKwh" in ev and ev["energyAddedKwh"] is not None else None,
              ev["type"] if "type" in ev else None,
              None
            ), response_body["data"]["flexPlannedDispatches"]
            if "flexPlannedDispatches" in response_body["data"] and response_body["data"]["flexPlannedDispatches"] is not None
            else [])
          )

          completed_dispatches = list(map(lambda ev: IntelligentDispatchItem(
              as_utc(parse_datetime(ev["start"])),
              as_utc(parse_datetime(ev["end"])),
              float(ev["delta"]) if "delta" in ev and ev["delta"] is not None else None,
              ev["meta"]["source"] if "meta" in ev and "source" in ev["meta"] else None,
              ev["meta"]["location"] if "meta" in ev and "location" in ev["meta"] else None,
            ), response_body["data"]["completedDispatches"]
            if "completedDispatches" in response_body["data"] and response_body["data"]["completedDispatches"] is not None
            else [])
          )

          planned_dispatches.sort(key=lambda x: x.start)
          completed_dispatches.sort(key=lambda x: x.start)

          return IntelligentDispatches(
            current_state,
            planned_dispatches,
            completed_dispatches
          )
        else:
          _LOGGER.error("Failed to retrieve intelligent dispatches")
      
      return None
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
  
  async def async_get_intelligent_settings(self, account_id: str, device_id: str):
    """Get the user's intelligent settings"""
    await self.async_refresh_token()

    try:
      request_context = "intelligent-settings"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_settings_query.format(account_id=account_id, device_id=device_id) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_get_intelligent_settings: {response_body}')

        _LOGGER.debug(f'Intelligent Settings: {response_body}')
        if (response_body is not None and "data" in response_body and "devices" in response_body["data"]):

          devices = list(response_body["data"]["devices"])
          if len(devices) == 1:
            return IntelligentDeviceSettings.model_validate(devices[0])
        else:
          _LOGGER.error("Failed to retrieve intelligent settings")
      
      return None

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
  
  def __ready_time_to_time__(self, time_str: str) -> time:
    if time_str is not None:
      parts = time_str.split(':')
      if len(parts) != 3:
        raise Exception(f"Unexpected number of parts in '{time_str}'")
      
      return time(int(parts[0]), int(parts[1]), int(parts[2]))

    return None
  
  async def async_update_intelligent_car_target_percentage(
      self, 
      account_id: str,
      device_id: str,
      target_percentage: int
    ):
    """Update a user's intelligent car target percentage"""
    await self.async_refresh_token()

    settings = await self.async_get_intelligent_settings(account_id, device_id)
    if settings is None:
      raise Exception(f'Failed to retrieve intelligent settings for device {device_id}')
    if settings.preferences is None:
      raise Exception(f'Device {device_id} has no preferences — charge target not supported')
    if len(settings.preferences.schedules) == 0:
      raise Exception(f'Device {device_id} has no schedules — charge target not supported')

    new_schedules = []
    for schedule in settings.preferences.schedules:
      schedule.max = target_percentage
      new_schedules.append(schedule)

    try:
      request_context = "set-intelligent-target-perc"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      schedules_str = self.__intelligent_settings_schedules__(new_schedules)
      payload = { "query": intelligent_settings_mutation.format(
          device_id=device_id,
          schedules=schedules_str
        )
      }

      _LOGGER.debug(f'Payload for intelligent settings mutation: {payload}')
      _LOGGER.debug(f'Schedules string: {schedules_str}')

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_update_intelligent_car_target_percentage: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_update_intelligent_car_target_time(
      self,
      account_id: str,
      device_id: str,
      target_time: time,
    ):
    """Update a user's intelligent car target time"""
    await self.async_refresh_token()
    
    settings = await self.async_get_intelligent_settings(account_id, device_id)
    if settings is None:
      raise Exception(f'Failed to retrieve intelligent settings for device {device_id}')
    if settings.preferences is None:
      raise Exception(f'Device {device_id} has no preferences — target time not supported')
    if len(settings.preferences.schedules) == 0:
      raise Exception(f'Device {device_id} has no schedules — target time not supported')

    new_schedules = []
    for schedule in settings.preferences.schedules:
      schedule.time = target_time
      new_schedules.append(schedule)

    try:
      request_context = "set-intelligent-target-time"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      schedules_str = self.__intelligent_settings_schedules__(new_schedules)
      payload = { "query": intelligent_settings_mutation.format(
          device_id=device_id,
          schedules=schedules_str
        )
      }

      _LOGGER.debug(f'Payload for target time mutation: {payload}')
      _LOGGER.debug(f'Schedules string: {schedules_str}')

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_update_intelligent_car_target_time: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  def __intelligent_settings_schedules__(self, schedules: List[IntelligentDeviceSettingPreferenceSchedule]) -> str:
    return ", ".join(list(map(lambda schedule: intelligent_settings_mutation_schedule
                    .format(day_of_week=schedule.dayOfWeek,
                            target_percentage=schedule.max,
                            target_time=schedule.time.strftime("%H:%M")), schedules)))

  async def async_turn_on_intelligent_bump_charge(
      self, device_id: str,
    ):
    """Turn on an intelligent bump charge"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-bump"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_turn_on_bump_charge_mutation.format(
        device_id=device_id,
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_turn_on_intelligent_bump_charge: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_turn_off_intelligent_bump_charge(
      self, device_id: str,
    ):
    """Turn off an intelligent bump charge"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-bump"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_turn_off_bump_charge_mutation.format(
        device_id=device_id,
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_turn_off_intelligent_bump_charge: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_turn_on_intelligent_smart_charge(
      self, device_id: str,
    ):
    """Turn on an intelligent smart charge"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-smart"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_turn_on_smart_charge_mutation.format(
        device_id=device_id,
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_turn_on_intelligent_smart_charge: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_turn_off_intelligent_smart_charge(
      self, device_id: str,
    ):
    """Turn off an intelligent smart charge"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-smart"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_turn_off_smart_charge_mutation.format(
        device_id=device_id,
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_turn_off_intelligent_smart_charge: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
  
  async def async_get_intelligent_devices(self, account_id: str) -> list[IntelligentDevice]:
    """Get the user's intelligent device"""
    await self.async_refresh_token()

    try:
      request_context = "get-intelligent-device"
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_device_query.format(account_id=account_id) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_get_intelligent_device: {response_body}')

        result = []
        if (response_body is not None and "data" in response_body and "devices" in response_body["data"]):
          devices: list = response_body["data"]["devices"]

          for device in devices:
            device_type = device.get("__typename", "")
            if device_type not in ("SmartFlexChargePoint", "SmartFlexVehicle"):
              continue

            if (device["deviceType"] != "ELECTRIC_VEHICLES" or device["status"]["current"] != "LIVE"):
              continue

            make = device.get("make", "")
            model = device.get("model", "")
            vehicleBatterySizeInKwh = None
            chargePointPowerInKw = None
            is_charger = device_type == "SmartFlexChargePoint"

            result.append(IntelligentDevice(
              device["id"],
              device["provider"],
              make,
              model,
              vehicleBatterySizeInKwh,
              chargePointPowerInKw,
              INTELLIGENT_DEVICE_KIND_ELECTRIC_VEHICLE_CHARGERS if is_charger else device["deviceType"]
            ))

          return result
        else:
          _LOGGER.error("Failed to retrieve intelligent device")
      
      return []

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
  
  async def _async_graphql(self, query: str, variables: dict, request_context: str):
    """POST a GraphQL query and hand back the parsed body.

    The billing queries all take variables and differ only in which one they send, so they
    share this rather than each repeating the session, the url and the auth header.
    """
    await self.async_refresh_token()

    try:
      client = self._create_client_session()
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": query, "variables": variables }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with client.post(url, json=payload, headers=headers) as response:
        return await self.__async_read_response__(response, url)
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_billing_summary(self, account_id: str):
    """Balance, latest statement, payment schedule and refund position in one call."""
    response = await self._async_graphql(
      billing_summary_query, { "accountNumber": account_id }, "billing-summary"
    )
    return parse_billing_summary(response)

  async def async_get_bills(self, account_id: str, first: int = BILLS_PAGE_SIZE, cursor: str = None):
    """A page of statements, newest first.

    No attachment links come back with these - see async_get_bill_attachment.
    """
    response = await self._async_graphql(
      bills_query,
      { "accountNumber": account_id, "first": first, "cursor": cursor },
      "bills",
    )
    return parse_bills(response)

  async def async_get_bill_attachment(self, account_id: str, bill_id: str, bill_type: str = "STATEMENT"):
    """The pre-signed PDF link for one statement, fetched at the moment it is opened.

    The bill type is not optional: `bill(id:)` on its own answers null however valid the
    id is, so the caller passes back the type the list gave it.
    """
    response = await self._async_graphql(
      bill_attachment_query,
      { "accountNumber": account_id, "billId": str(bill_id), "billType": bill_type },
      "bill-attachment",
    )
    return parse_bill_attachment(response)

  async def async_get_transactions(self, account_id: str, first: int = TRANSACTIONS_PAGE_SIZE, cursor: str = None):
    """A page of the account ledger, newest first."""
    response = await self._async_graphql(
      transactions_query,
      { "accountNumber": account_id, "first": first, "cursor": cursor },
      "transactions",
    )
    return parse_transactions(response)

  async def async_get_referrals(self, account_id: str, first: int = REFERRALS_PAGE_SIZE):
    """The referral scheme in force and everyone who has joined on the account's link.

    Every page is read before answering. EDF will not serve more than a page at a time, but
    the totals on the connection are the whole account's, so stopping at the first page left
    the paid and pending split adding up to less than the total it was shown beside.
    """
    result = None
    cursor = None

    for _ in range(REFERRALS_MAX_PAGES):
      response = await self._async_graphql(
        referrals_query,
        { "accountNumber": account_id, "first": first, "cursor": cursor },
        "referrals",
      )
      page = parse_referrals(response)
      if page is None:
        break

      if result is None:
        result = page
      else:
        result["referrals"].extend(page["referrals"])

      if not page["has_more"] or page["cursor"] is None or len(page["referrals"]) == 0:
        break

      cursor = page["cursor"]
    else:
      _LOGGER.warning(
        f"Stopped reading referrals after {REFERRALS_MAX_PAGES} pages for {account_id}"
      )

    if result is not None:
      # The cursor is how this method walks the pages and means nothing to the caller.
      result.pop("cursor", None)
      result.pop("has_more", None)

    return result

  async def async_get_main_ledger_number(self, account_id: str) -> str | None:
    """The account's MAIN ledger number, the `L-...` a repayment has to name."""
    response = await self._async_graphql(
      account_ledgers_query, { "accountNumber": account_id }, "account-ledgers"
    )
    return main_ledger_number(response)

  async def async_submit_repayment_request(self, account_id: str, amount_in_pounds: float,
                                           current: datetime, ledger_number: str | None = None):
    """Ask EDF to refund part of a credit balance.

    This spends real money out of the account, so the caller is expected to have checked
    the amount against maximumRefund and to have had the request confirmed by a person.
    The idempotency key means a repeated submission of the same amount on the same day is
    the same request rather than a second refund.

    The ledger is looked up when not supplied: EDF began refusing a repayment that does not
    name one (KT-CT-3821) after this call was first working, and the number is on neither
    the account nor the billing summary. Refunds are rare enough that the extra read costs
    nothing worth saving.
    """
    amount_in_pence = int(round(amount_in_pounds * 100))
    if amount_in_pence <= 0:
      raise RequestException("A refund has to be for more than nothing", [])

    if ledger_number is None:
      ledger_number = await self.async_get_main_ledger_number(account_id)
    if not ledger_number:
      # Submitting without it is refused by EDF anyway, and saying so is more use than
      # passing their validation error back.
      raise RequestException(
        "Could not work out which ledger to refund from, so nothing was sent", []
      )

    response = await self._async_graphql(
      submit_repayment_mutation,
      {
        "input": {
          "accountNumber": account_id,
          "ledgerNumber": ledger_number,
          "amountInMinorUnit": amount_in_pence,
          "method": "BANK_TRANSFER",
          "idempotencyKey": build_idempotency_key(account_id, amount_in_pence, current),
        }
      },
      "submit-repayment",
    )
    return parse_repayment_request(response)

  async def async_get_sunday_saver(self, account_id: str, week_start_date: str):
    """Get Sunday Saver free energy slot data for the given week anchor date."""
    await self.async_refresh_token()

    try:
      request_context = "sunday-saver"
      client = self._create_client_session()
      url = 'https://www.edfenergy.com/support/sunday-saver/api/weekly'
      payload = {
        "accountNumber": account_id,
        "WEEK_START_DATE": week_start_date,
      }
      headers = {
        "Authorization": self._graphql_token,
        integration_context_header: request_context,
      }
      async with client.post(url, json=payload, headers=headers) as response:
        body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'sunday_saver response: {body}')

        if body is None:
          return None

        if "data" not in body:
          return {}

        raw_data = body["data"]
        if isinstance(raw_data, str):
          try:
            parsed = json.loads(raw_data)
          except Exception:
            _LOGGER.warning(f'Failed to parse Sunday Saver data payload: {raw_data}')
            return None
          if isinstance(parsed, str):
            # Double-encoded: the API returned a JSON string whose content is itself JSON.
            # Try one more decode (e.g. "{}" → empty dict meaning no event this week).
            try:
              parsed = json.loads(parsed)
            except Exception:
              _LOGGER.warning(f'Sunday Saver data is double-encoded but inner value is not valid JSON: {parsed}')
              return None
          if not isinstance(parsed, dict):
            _LOGGER.warning(f'Sunday Saver data decoded to unexpected type {type(parsed).__name__}: {parsed}')
            return None
          return parsed
        elif isinstance(raw_data, dict):
          return raw_data

        _LOGGER.warning(f'Sunday Saver data has unexpected type {type(raw_data).__name__}: {raw_data}')
        return None

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    return None

  def __get_interval_end(self, item):
    return (item["end"].timestamp(), item["end"].fold)

  def __is_night_rate(self, rate, is_smart_meter: bool):
    # Normally the economy seven night rate is between 12am and 7am UK time
    # However, if a smart meter is being used then the times are between 12:30am and 7:30am UTC time
    if is_smart_meter:
        is_night_rate = self.__is_between_times(rate, "00:30:00", "07:30:00", True)
    else:
        is_night_rate = self.__is_between_times(rate, "00:00:00", "07:00:00", False)
    return is_night_rate

  def __is_between_times(self, rate, target_from_time, target_to_time, use_utc):
    """Determines if a current rate is between two times"""
    rate_local_valid_from = as_local(rate["start"])
    rate_local_valid_to = as_local(rate["end"])

    if use_utc:
        rate_utc_valid_from = as_utc(rate["start"])
        # We need to convert our times into local time to account for BST to ensure that our rate is valid between the target times.
        from_date_time = as_local(parse_datetime(rate_utc_valid_from.strftime(f"%Y-%m-%dT{target_from_time}Z")))
        to_date_time = as_local(parse_datetime(rate_utc_valid_from.strftime(f"%Y-%m-%dT{target_to_time}Z")))
    else:
        # The rate's own UTC offset, not today's: rebuilding a BST day while it's GMT (or the
        # other way round) would otherwise shift the night window by an hour.
        rate_offset = rate_local_valid_from.strftime('%z')
        from_date_time = as_local(parse_datetime(rate_local_valid_from.strftime(f"%Y-%m-%dT{target_from_time}{rate_offset}")))
        to_date_time = as_local(parse_datetime(rate_local_valid_from.strftime(f"%Y-%m-%dT{target_to_time}{rate_offset}")))

    _LOGGER.debug('is_valid: %s; from_date_time: %s; to_date_time: %s; rate_local_valid_from: %s; rate_local_valid_to: %s', rate_local_valid_from >= from_date_time and rate_local_valid_from < to_date_time, from_date_time, to_date_time, rate_local_valid_from, rate_local_valid_to)

    return rate_local_valid_from >= from_date_time and rate_local_valid_from < to_date_time

  def __process_consumption(self, item):
    return {
      "consumption": float(item["consumption"]),
      "start": as_utc(parse_datetime(item["interval_start"])),
      "end": as_utc(parse_datetime(item["interval_end"]))
    }

  async def __async_read_response__(self, response, url, ignore_errors = False, accepted_error_codes = []):
    """Reads the response, logging any json errors"""

    request_context = response.request_info.headers[integration_context_header] if integration_context_header in response.request_info.headers else "Unknown"

    text = await response.text()

    if response.status >= 400:
      if response.status >= 500:
        msg = f'Response received - {url} ({request_context}) - DO NOT REPORT - EDF Energy server error ({url}): {response.status}; {text}'
        _LOGGER.warning(msg)
        raise ServerException(msg)
      elif is_cloudfront_error(response.status, text):
        # CloudFront answers its own failures with a 403. That says nothing about our
        # credentials, and treating it as one would ask the user to re-authenticate.
        msg = f'Response received - {url} ({request_context}) - DO NOT REPORT - EDF Energy server error ({url}): {response.status}; {text}'
        _LOGGER.info(msg)
        raise ServerException(msg)
      elif response.status in [401, 403]:
        msg = f'Response received - {url} ({request_context}) - Unauthenticated request: {response.status}; {text}'
        # Drop the rejected access token so the next request mints a fresh one rather than
        # reusing it until it would have expired. The refresh token stays: for older entries
        # it is the stored credential, and losing it would force a re-authentication.
        self._graphql_token = None
        self._graphql_expiration = None
        _LOGGER.warning(msg)
        raise AuthenticationException(msg, [])
      elif response.status not in [404]:
        msg = f'Response received - {url} ({request_context}) - Failed to send request: {response.status}; {text}'
        _LOGGER.warning(msg)
        raise RequestException(msg, [])
      
      _LOGGER.info(f"Response received - {url} ({request_context}) - Unexpected response received: {response.status}; {text}")
      return None
    
    _LOGGER.debug(f'Response received - {url} ({request_context}) - Successful response')

    data_as_json = None
    try:
      data_as_json = json.loads(text)
    except:
      raise Exception(f'Failed to extract response json: {url}; {text}')
    
    return process_graphql_response(data_as_json, url, request_context, ignore_errors, accepted_error_codes)
