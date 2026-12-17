#!/usr/bin/env python3
"""Scan fresh, pre-match EPL odds for theoretical arbitrage candidates."""

import json
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SPORT_KEY = "soccer_epl"
REGION = "uk"
MARKET = "h2h"
MAX_ODDS_AGE_SECONDS = 15 * 60
OUTCOME_ROLES = ("home", "draw", "away")


def parse_timestamp(value):
    """Parse an ISO timestamp from the API and return it in UTC."""
    if not isinstance(value, str) or not value.strip():
        return None

    timestamp_text = value.strip()
    if timestamp_text.endswith("Z"):
        timestamp_text = timestamp_text[:-1] + "+00:00"

    try:
        parsed = datetime.fromisoformat(timestamp_text)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc)


def quote_age_seconds(timestamp, now):
    """Return a usable quote age, or None if the timestamp is too old or odd."""
    age = (now - timestamp).total_seconds()

    if age > MAX_ODDS_AGE_SECONDS:
        return None

    # Treat a timestamp over five minutes in the future as invalid.
    if age < -300:
        return None

    return max(0.0, age)


def normalized_name(value):
    if value is None:
        return ""
    return " ".join(str(value).split()).casefold()


def role_for_outcome(outcome_name, home_team, away_team):
    name = normalized_name(outcome_name)

    if name == normalized_name(home_team):
        return "home"
    if name == normalized_name(away_team):
        return "away"
    if name == "draw":
        return "draw"

    return None


def parse_decimal_price(value):
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None

    if not price.is_finite() or price <= Decimal("1"):
        return None

    return price


def best_fresh_quotes(event, now):
    """Find the best fresh h2h price for each of the three soccer outcomes."""
    home_team = event.get("home_team")
    away_team = event.get("away_team")

    if not isinstance(home_team, str) or not isinstance(away_team, str):
        return None
    if not home_team.strip() or not away_team.strip():
        return None

    best = {}

    bookmakers = event.get("bookmakers")
    if not isinstance(bookmakers, list):
        return None

    for bookmaker in bookmakers:
        if not isinstance(bookmaker, dict):
            continue

        bookmaker_title = (
            bookmaker.get("title")
            or bookmaker.get("key")
            or "Unknown bookmaker"
        )

        markets = bookmaker.get("markets")
        if not isinstance(markets, list):
            continue

        for market in markets:
            if not isinstance(market, dict) or market.get("key") != MARKET:
                continue

            updated_at = parse_timestamp(
                market.get("last_update") or bookmaker.get("last_update")
            )
            if updated_at is None:
                continue

            age_seconds = quote_age_seconds(updated_at, now)
            if age_seconds is None:
                continue

            outcomes = market.get("outcomes")
            if not isinstance(outcomes, list):
                continue

            market_quotes = {}

            for outcome in outcomes:
                if not isinstance(outcome, dict):
                    continue

                role = role_for_outcome(
                    outcome.get("name"),
                    home_team,
                    away_team,
                )
                price = parse_decimal_price(outcome.get("price"))

                if role is None or price is None:
                    continue

                quote = {
                    "price": price,
                    "bookmaker": str(bookmaker_title),
                    "last_update": updated_at,
                    "age_seconds": age_seconds,
                }

                previous = market_quotes.get(role)
                if previous is None or price > previous["price"]:
                    market_quotes[role] = quote

            # Only compare a bookmaker's complete home/draw/away market.
            if not all(role in market_quotes for role in OUTCOME_ROLES):
                continue

            for role in OUTCOME_ROLES:
                quote = market_quotes[role]
                previous = best.get(role)

                if previous is None or quote["price"] > previous["price"]:
                    best[role] = quote

    if all(role in best for role in OUTCOME_ROLES):
        return best

    return None


def calculate_arbitrage(quotes, total_stake):
    """Calculate the surebet formula and a cent-rounded stake split."""
    inverse_probabilities = {
        role: Decimal("1") / quotes[role]["price"]
        for role in OUTCOME_ROLES
    }

    inverse_sum = sum(inverse_probabilities.values(), Decimal("0"))

    if inverse_sum >= Decimal("1"):
        return None

    profit_percent = (
        (Decimal("1") / inverse_sum) - Decimal("1")
    ) * Decimal("100")

    total_cents = int(total_stake * Decimal("100"))

    raw_cents = {
        role: (
            Decimal(total_cents)
            * inverse_probabilities[role]
            / inverse_sum
        )
        for role in OUTCOME_ROLES
    }

    allocated_cents = {
        role: int(
            raw_cents[role].to_integral_value(rounding=ROUND_FLOOR)
        )
        for role in OUTCOME_ROLES
    }

    cents_left = total_cents - sum(allocated_cents.values())

    roles_by_remainder = sorted(
        OUTCOME_ROLES,
        key=lambda role: (
            raw_cents[role] - Decimal(allocated_cents[role])
        ),
        reverse=True,
    )

    for role in roles_by_remainder[:cents_left]:
        allocated_cents[role] += 1

    stakes = {
        role: Decimal(allocated_cents[role]) / Decimal("100")
        for role in OUTCOME_ROLES
    }

    # A split with a zero-cent leg cannot cover every outcome.
    if all(stakes[role] > Decimal("0") for role in OUTCOME_ROLES):
        returns = {
            role: stakes[role] * quotes[role]["price"]
            for role in OUTCOME_ROLES
        }
        worst_case_return = min(returns.values())
        rounded_profit = worst_case_return - total_stake
    else:
        stakes = None
        worst_case_return = None
        rounded_profit = None

    return {
        "inverse_sum": inverse_sum,
        "profit_percent": profit_percent,
        "stakes": stakes,
        "worst_case_return": worst_case_return,
        "rounded_profit": rounded_profit,
    }


def parse_total_stake(raw_value):
    try:
        stake = Decimal(raw_value)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Enter the total stake as a positive number.") from None

    if not stake.is_finite():
        raise ValueError("Enter the total stake as a positive number.")

    try:
        stake = stake.quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
    except InvalidOperation:
        raise ValueError("The total stake is too large or invalid.") from None

    if stake <= Decimal("0"):
        raise ValueError("Enter a total stake greater than zero.")

    return stake


def calculator_self_test():
    """Check the calculation with a synthetic example before using API credits."""
    sample_quotes = {
        "home": {"price": Decimal("2.10")},
        "draw": {"price": Decimal("3.80")},
        "away": {"price": Decimal("4.20")},
    }

    result = calculate_arbitrage(sample_quotes, Decimal("100.00"))

    if result is None:
        raise RuntimeError("The synthetic calculator test did not find its expected example.")

    if not (
        Decimal("2.30")
        < result["profit_percent"]
        < Decimal("2.32")
    ):
        raise RuntimeError("The synthetic calculator test returned an unexpected profit.")

    if result["stakes"] is None:
        raise RuntimeError("The synthetic calculator test did not produce a stake split.")

    if sum(result["stakes"].values(), Decimal("0")) != Decimal("100.00"):
        raise RuntimeError("The synthetic stake split does not add up to the total.")

    if result["rounded_profit"] is None or result["rounded_profit"] <= Decimal("0"):
        raise RuntimeError("The synthetic rounded stake split did not remain profitable.")

    print("Calculator self-test: PASS (synthetic example only)")


def fetch_odds(api_key):
    query = urlencode(
        {
            "regions": REGION,
            "markets": MARKET,
            "oddsFormat": "decimal",
        }
    )

    url = (
        "https://api.the-odds-api.com/v4/sports/"
        f"{SPORT_KEY}/odds?{query}"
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
        print(f"ERROR: The Odds API returned HTTP {error.code}.")

        try:
            error_payload = json.loads(
                error.read().decode("utf-8", errors="replace")
            )
            if isinstance(error_payload, dict):
                message = error_payload.get("message") or error_payload.get("error")
                if isinstance(message, str) and message:
                    print(f"API message: {message}")
        except json.JSONDecodeError:
            pass

        raise SystemExit(1)
    except URLError as error:
        print(f"ERROR: Could not reach The Odds API: {error.reason}")
        raise SystemExit(1)
    except TimeoutError:
        print("ERROR: The Odds API request timed out.")
        raise SystemExit(1)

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
        data = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        print("ERROR: The API response was not valid UTF-8 JSON.")
        raise SystemExit(1)

    if not isinstance(data, list):
        print("ERROR: The API response did not have the expected list format.")
        raise SystemExit(1)

    return data


def print_opportunity(number, candidate, total_stake):
    event = candidate["event"]
    quotes = candidate["quotes"]
    calculation = candidate["calculation"]

    home_team = event["home_team"]
    away_team = event["away_team"]
    start_time = candidate["start_time"]

    outcome_labels = {
        "home": home_team,
        "draw": "Draw",
        "away": away_team,
    }

    print()
    print(f"--- Candidate {number}: {home_team} vs {away_team} ---")
    print(f"Starts: {start_time.strftime('%Y-%m-%d %H:%M UTC')}")
    print(
        "Combined implied probability "
        f"(sum of 1/odds): {calculation['inverse_sum'] * 100:.4f}%"
    )
    print(
        "Theoretical profit percentage before rounding or fees: "
        f"{calculation['profit_percent']:.2f}%"
    )
    print(f"Total stake entered: {total_stake:,.2f} units")

    for role in OUTCOME_ROLES:
        quote = quotes[role]
        implied_percent = (
            Decimal("1") / quote["price"]
        ) * Decimal("100")

        if calculation["stakes"] is None:
            stake_text = "no cent-rounded stake available"
        else:
            stake_text = (
                f"{calculation['stakes'][role]:,.2f} units"
            )

        updated_text = quote["last_update"].strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )
        age_minutes = quote["age_seconds"] / 60.0

        print(
            f"  {outcome_labels[role]} | {quote['bookmaker']} | "
            f"odds {quote['price']:.3f} | "
            f"implied {implied_percent:.2f}% | "
            f"stake {stake_text} | "
            f"updated {updated_text} ({age_minutes:.1f} min old)"
        )

    if calculation["stakes"] is None:
        print(
            "Stake warning: the entered total is too small to allocate "
            "at least 0.01 units to every outcome."
        )
    else:
        print(
            "Worst-case return using the cent-rounded split: "
            f"{calculation['worst_case_return']:,.2f} units"
        )
        print(
            "Estimated result after cent rounding, before fees: "
            f"{calculation['rounded_profit']:,.2f} units"
        )

        if calculation["rounded_profit"] <= Decimal("0"):
            print(
                "WARNING: cent rounding removes the positive margin "
                "for this stake amount."
            )


def main():
    api_key = os.environ.get("ODDS_API_KEY", "").strip()
    if not api_key:
        print("ERROR: GitHub did not provide the ODDS_API_KEY secret.")
        return 1

    raw_stake = os.environ.get("TOTAL_STAKE", "100.00")
    try:
        total_stake = parse_total_stake(raw_stake)
    except ValueError as error:
        print(f"ERROR: {error}")
        return 1

    try:
        calculator_self_test()
    except RuntimeError as error:
        print(f"ERROR: {error}")
        return 1

    events = fetch_odds(api_key)

    now = datetime.now(timezone.utc)
    pre_match_event_count = 0
    complete_fresh_event_count = 0
    candidates = []

    for event in events:
        if not isinstance(event, dict):
            continue

        start_time = parse_timestamp(event.get("commence_time"))
        if start_time is None or start_time <= now:
            continue

        pre_match_event_count += 1

        quotes = best_fresh_quotes(event, now)
        if quotes is None:
            continue

        complete_fresh_event_count += 1

        calculation = calculate_arbitrage(quotes, total_stake)
        if calculation is None:
            continue

        candidates.append(
            {
                "event": event,
                "start_time": start_time,
                "quotes": quotes,
                "calculation": calculation,
            }
        )

    candidates.sort(
        key=lambda item: item["calculation"]["profit_percent"],
        reverse=True,
    )

    print(f"\nEvents returned: {len(events)}")
    print(
        "Screen: pre-match events only; h2h quotes must have a source "
        "update time within the last 15 minutes."
    )
    print(f"Pre-match events: {pre_match_event_count}")
    print(
        "Events with fresh, complete home/draw/away prices: "
        f"{complete_fresh_event_count}"
    )
    print(
        "Mathematical surebet candidates "
        f"(sum of 1/odds < 1): {len(candidates)}"
    )

    if not candidates:
        print(
            "No surebet candidates passed this scan. That is a normal "
            "result and does not mean the API request failed."
        )
        return 0

    for number, candidate in enumerate(candidates, start=1):
        print_opportunity(number, candidate, total_stake)

    print()
    print(
        "Reminder: these are theoretical calculations from a snapshot, "
        "not a guarantee that the odds remain available or that a bet "
        "will be accepted."
    )

    return 0


if __name__ == "__main__":
    sys.exit(main())
