"""Re-price real consumption with the public fixed-price offers.

Pure functions: the comparison uses data the integration already reads (daily
consumption per band, monthly billed gas, the public offers) and makes no API
request. It compares only what differs between offers, the energy price and
the fixed fee: network charges, system charges and taxes are the same for
every offer and are left out, so the costs are not bill totals.
"""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .util import to_float

BANDS = ("F1", "F2", "F3")
# Days of daily consumption used for electricity, and billed months for gas.
ELECTRICITY_WINDOW_DAYS = 365
GAS_WINDOW_MONTHS = 12


def product_type(product: dict[str, Any]) -> str:
    """Return a product's type, from the product or its params."""
    raw = product.get("productType") or (product.get("params") or {}).get("productType")
    return str(raw or "").upper()


def is_indexed(product: dict[str, Any]) -> bool:
    """Indexed (PUN/PSV-based) products carry only the spread as their price."""
    return "VARIABLE" in product_type(product)


def electricity_usage(days: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """Sum the kWh per band of the latest ``ELECTRICITY_WINDOW_DAYS`` days."""
    dated = []
    for day in days:
        start = dt_util.parse_datetime(day.get("start") or "")
        if start is not None and day.get("bands"):
            dated.append((dt_util.as_utc(start), day))
    if not dated:
        return None
    dated.sort(key=lambda item: item[0])
    # Counted in local days: across a clock change 364 days are not 364 x 24 h.
    first_kept = dt_util.as_local(dated[-1][0]).date() - timedelta(
        days=ELECTRICITY_WINDOW_DAYS - 1
    )
    window = [
        (start, day)
        for start, day in dated
        if dt_util.as_local(start).date() >= first_kept
    ]
    bands = dict.fromkeys(BANDS, 0.0)
    for _start, day in window:
        for band, kwh in (day.get("bands") or {}).items():
            if band in bands and kwh is not None:
                bands[band] += max(0.0, float(kwh))
    return {
        "bands": {band: round(kwh, 3) for band, kwh in bands.items()},
        "total": round(sum(bands.values()), 3),
        "days": len(window),
        "period_start": dt_util.as_local(window[0][0]).date().isoformat(),
        "period_end": dt_util.as_local(window[-1][0]).date().isoformat(),
    }


def gas_usage(months: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """Sum the billed Smc of the latest ``GAS_WINDOW_MONTHS`` billed months."""
    billed = sorted(
        (m for m in months if m.get("month") and m.get("consumption") is not None),
        key=lambda m: m["month"],
    )[-GAS_WINDOW_MONTHS:]
    if not billed:
        return None
    days = 0
    for month in billed:
        parsed = dt_util.parse_date(month["month"])
        if parsed is not None:
            days += calendar.monthrange(parsed.year, parsed.month)[1]
    total = sum(max(0.0, float(m["consumption"])) for m in billed)
    return {
        "bands": {"F1": round(total, 3)},
        "total": round(total, 3),
        "days": days,
        "period_start": billed[0]["month"],
        "period_end": billed[-1]["month"],
    }


def _own_prices(product: dict[str, Any]) -> dict[str, float | None]:
    pricing = product.get("pricing") or {}
    return {
        "F1": to_float(pricing.get("base")),
        "F2": to_float(pricing.get("f2")),
        "F3": to_float(pricing.get("f3")),
        "standing": to_float(pricing.get("annualStandingCharge")),
    }


def _offer_prices(product: dict[str, Any]) -> dict[str, float | None]:
    params = product.get("params") or {}
    return {
        "F1": to_float(params.get("consumptionCharge")),
        "F2": to_float(params.get("consumptionChargeF2")),
        "F3": to_float(params.get("consumptionChargeF3")),
        "standing": to_float(params.get("annualStandingCharge")),
    }


def period_cost(prices: dict[str, float | None], usage: dict[str, Any]) -> float | None:
    """Energy cost of *usage* at *prices* plus the fixed fee for its days.

    A band without its own price takes the F1 (single-rate) price.
    """
    base = prices.get("F1")
    if base is None:
        return None
    energy = sum(
        kwh * (prices.get(band) if prices.get(band) is not None else base)
        for band, kwh in usage["bands"].items()
    )
    standing = (prices.get("standing") or 0.0) * usage["days"] / 365
    return round(energy + standing, 2)


def price_attributes(prices: dict[str, float | None]) -> dict[str, float | None]:
    """Return the prices a cost was made with, as attributes.

    ``price`` is the single-rate or F1 price; F2 and F3 are given only when
    the offer has its own price for them.
    """
    attributes = {"price": prices.get("F1")}
    for band in ("F2", "F3"):
        if prices.get(band) is not None:
            attributes[f"price_{band.lower()}"] = prices[band]
    attributes["standing_charge_annual"] = prices.get("standing")
    return attributes


def compare_offers(
    usage: dict[str, Any] | None,
    current_product: dict[str, Any] | None,
    offers: Iterable[dict[str, Any]],
) -> dict[str, Any] | None:
    """Return the cost of the current product and of each fixed-price offer.

    Offers are sorted from the cheapest. ``saving`` is the current cost minus
    the offer's (positive: the offer is cheaper); it is None when the current
    product is indexed or has no price. Each cost comes with the prices it
    was made with: an offer on sale today can have the name of the current
    product and another price.
    """
    if not usage:
        return None
    current_cost = None
    current_prices: dict[str, float | None] = {}
    if current_product and not is_indexed(current_product):
        current_prices = _own_prices(current_product)
        current_cost = period_cost(current_prices, usage)
    ranked = []
    for offer in offers:
        if is_indexed(offer):
            continue
        prices = _offer_prices(offer)
        cost = period_cost(prices, usage)
        if cost is None:
            continue
        ranked.append(
            {
                "name": offer.get("fullName") or offer.get("displayName"),
                "code": offer.get("code"),
                "cost": cost,
                "saving": round(current_cost - cost, 2)
                if current_cost is not None
                else None,
                **price_attributes(prices),
            }
        )
    ranked.sort(key=lambda item: item["cost"])
    return {
        "usage": usage,
        "current_cost": current_cost,
        "current_prices": price_attributes(current_prices)
        if current_cost is not None
        else {},
        "offers": ranked,
    }
