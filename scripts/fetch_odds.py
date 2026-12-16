#!/usr/bin/env python3
"""Fetch one English Premier League odds snapshot from The Odds API v4."""

import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


api_key = os.environ.get("ODDS_API_KEY")
if not api_key:
    print("ERROR: GitHub did not provide the ODDS_API_KEY secret.")
    sys.exit(1)

query = urlencode(
    {
        "regions": "uk",
        "markets": "h2h",
        "oddsFormat": "decimal",
    }
)

url = (
    "https://api.the-odds-api.com/v4/sports/"
    f"soccer_epl/odds?{query}"
)

request = Request(
    url,
    headers={
        "x-api-key": api_key,
        "Accept": "application/json",
    },
)

try:
    with urlopen(request, timeout=30) as response:
        status_code = response.status
        response_headers = response.headers
        response_body = response.read()
except HTTPError as error:
    error_body = error.read().decode("utf-8", errors="replace")
    print(f"ERROR: The Odds API returned HTTP {error.code}.")
    print(error_body)
    sys.exit(1)
except URLError as error:
    print(f"ERROR: Could not reach The Odds API: {error.reason}")
    sys.exit(1)
except TimeoutError:
    print("ERROR: The Odds API request timed out.")
    sys.exit(1)

print(f"HTTP status: {status_code}")
print(
    "Cost of this request in credits: "
    f"{response_headers.get('x-requests-last', 'not supplied')}"
)
print(
    "Credits used in this quota period: "
    f"{response_headers.get('x-requests-used', 'not supplied')}"
)
print(
    "Credits remaining: "
    f"{response_headers.get('x-requests-remaining', 'not supplied')}"
)

try:
    response_text = response_body.decode("utf-8")
    data = json.loads(response_text)
except (UnicodeDecodeError, json.JSONDecodeError):
    print("ERROR: The API response was not valid UTF-8 JSON.")
    print(response_body.decode("utf-8", errors="replace"))
    sys.exit(1)

if not isinstance(data, list):
    print("ERROR: The API response did not have the expected list format.")
    print(json.dumps(data, indent=2, ensure_ascii=False))
    sys.exit(1)

print(f"\nEvents returned: {len(data)}")
print("Raw odds JSON:")
print(json.dumps(data, indent=2, ensure_ascii=False))
