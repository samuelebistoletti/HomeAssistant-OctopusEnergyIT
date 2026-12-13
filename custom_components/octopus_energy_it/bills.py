"""Turn the raw Kraken bills of an account into per-supply billing data.

Pure functions, no Home Assistant or network access, so they can be tested on
recorded API answers.

In Italy every bill is a ``PeriodBasedDocumentType`` covering one supply
(electricity or gas) and one calendar month. Its transactions are:

- a ``BillCharge`` per billed period, with the consumption (kWh or Smc) and
  its split between the energy cost (``usageCost``) and the fixed monthly fee
  (``supplyCharge``). When Octopus re-bills a month (e.g. an estimated gas
  reading replaced by a real one), the newer bill carries a ``BillCredit``
  that reverses the old charge and a new charge for the same period;
- credits (rewards, Intelligent Octopus optimisation) and payments.

Amounts are in euro cents in the API and in euro here.
"""

from __future__ import annotations

from datetime import date
from typing import Any

ELECTRICITY = "electricity"
GAS = "gas"

_UNIT_COMMODITY = {"kwh": ELECTRICITY, "smc": GAS, "m3": GAS, "mc": GAS}
_PREFIX_COMMODITY = {"KE": ELECTRICITY, "KG": GAS}
# Charges without consumption that are not energy (the TV licence fee).
_NON_ENERGY_REASONS = ("TELEVISION_FEE",)
# Bills listed in the attributes of the last-bill sensor.
RECENT_BILLS = 12


def _euro(cents: Any) -> float | None:
    try:
        return round(int(cents) / 100, 2)
    except (TypeError, ValueError):
        return None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _transactions(raw: dict[str, Any]) -> list[dict[str, Any]]:
    edges = (raw.get("transactions") or {}).get("edges") or []
    return [edge["node"] for edge in edges if edge and edge.get("node")]


def _consumption_charges(raw: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        tx
        for tx in _transactions(raw)
        if tx.get("__typename") == "BillCharge" and tx.get("consumption")
    ]


def _commodity(raw: dict[str, Any], number: str) -> str | None:
    """Detect the supply from the consumption unit, else from the bill number."""
    for tx in _consumption_charges(raw):
        unit = str(tx["consumption"].get("unit") or "").lower()
        if unit in _UNIT_COMMODITY:
            return _UNIT_COMMODITY[unit]
    return _PREFIX_COMMODITY.get(number[:2].upper())


def parse_bill(raw: dict[str, Any]) -> dict[str, Any]:
    """Return the fields of one bill used by the sensors and the services."""
    number = str(
        raw.get("identifier") or raw.get("invoiceIdentifier") or raw.get("id") or ""
    )
    charges = _euro((raw.get("totalCharges") or {}).get("grossTotal")) or 0.0
    credit_total = _euro((raw.get("totalCredits") or {}).get("grossTotal")) or 0.0
    period_start = _date(raw.get("fromDate"))
    period_end = _date(raw.get("toDate"))

    # Consumption of the bill's own period: a re-billed earlier month is
    # reversed by a credit on the same bill and must not be counted twice.
    quantity = unit = None
    energy_cost = fixed_cost = own_cost = 0.0
    for tx in _consumption_charges(raw):
        consumption = tx["consumption"]
        start = _date(consumption.get("startDate"))
        if (
            period_start
            and start
            and not period_start <= start <= (period_end or start)
        ):
            continue
        quantity = round(
            (quantity or 0.0) + (_number(consumption.get("quantity")) or 0), 3
        )
        unit = consumption.get("unit") or unit
        energy_cost += _euro(consumption.get("usageCost")) or 0.0
        fixed_cost += _euro(consumption.get("supplyCharge")) or 0.0
        own_cost += _euro((tx.get("amounts") or {}).get("gross")) or 0.0

    debt = raw.get("documentDebtPosition") or {}
    due_date = _date(debt.get("dueDate") or raw.get("paymentDueDate"))
    remaining = _euro(debt.get("remainingAmount")) if debt else None
    attachments = (raw.get("attachments") or {}).get("edges") or []

    return {
        "id": str(raw.get("id")),
        "number": number,
        "bill_type": raw.get("billType"),
        "commodity": _commodity(raw, number),
        "issued_date": _iso(_date(raw.get("issuedDate"))),
        "period_start": _iso(period_start),
        "period_end": _iso(period_end),
        "amount": round(charges - credit_total, 2),
        "charges": charges,
        "credits": credit_total,
        "vat": _euro((raw.get("totalCharges") or {}).get("taxTotal")),
        "consumption": quantity,
        "unit": unit,
        "energy_cost": round(energy_cost, 2) if quantity is not None else None,
        "fixed_cost": round(fixed_cost, 2) if quantity is not None else None,
        "unit_price": round(own_cost / quantity, 4) if quantity else None,
        "due_date": _iso(due_date),
        "amount_remaining": remaining,
        "has_pdf": bool(attachments),
        "annulled": bool(raw.get("isAnnulled")),
    }


def _monthly(raw_bills: list[dict[str, Any]], commodity: str) -> list[dict[str, Any]]:
    """Return the billed cost of each month of a supply, oldest first.

    For every month only the most recently posted charge is kept, so a
    re-billed month is not counted twice. Energy charged on lines without
    consumption (some tariffs bill part of the energy that way) is added to
    the month of its bill; the TV licence fee is not energy and is left out.
    Credits such as rewards are not deducted: this is the cost of the energy.
    """
    best: dict[date, tuple[tuple[date, date], dict[str, Any]]] = {}
    extras: dict[date, float] = {}
    for raw in raw_bills:
        bill = parse_bill(raw)
        if bill["commodity"] != commodity or bill["annulled"]:
            continue
        issued = _date(bill["issued_date"]) or date.min
        for tx in _transactions(raw):
            if tx.get("__typename") != "BillCharge":
                continue
            gross = _euro((tx.get("amounts") or {}).get("gross")) or 0.0
            consumption = tx.get("consumption")
            if not consumption:
                reason = str(tx.get("reasonCode") or "")
                period_start = _date(bill["period_start"])
                if period_start and not reason.startswith(_NON_ENERGY_REASONS):
                    month = period_start.replace(day=1)
                    extras[month] = extras.get(month, 0.0) + gross
                continue
            start = _date(consumption.get("startDate"))
            if start is None:
                continue
            month = start.replace(day=1)
            key = (_date(tx.get("postedDate")) or issued, issued)
            if month in best and key < best[month][0]:
                continue
            best[month] = (
                key,
                {
                    "month": month.isoformat(),
                    "consumption": _number(consumption.get("quantity")),
                    "unit": consumption.get("unit"),
                    "cost": gross,
                    "energy_cost": _euro(consumption.get("usageCost")),
                    "fixed_cost": _euro(consumption.get("supplyCharge")),
                    "bill_number": bill["number"],
                },
            )

    months = []
    for month in sorted(best):
        row = best[month][1]
        row["cost"] = round(row["cost"] + extras.get(month, 0.0), 2)
        months.append(row)
    return months


def process_bills(raw_bills: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Group the bills of an account by supply.

    Returns ``{commodity: {...}}`` for each supply with at least one bill:
    ``latest`` (the newest bill that is not annulled), ``bills`` (all of them,
    newest first), ``recent`` (the latest ``RECENT_BILLS``), ``amount_to_pay`` and ``due_date`` (sum
    of what is left to pay on the bills, and the earliest due date among
    them; None when the API reports no payment position) and ``monthly``.
    """
    by_commodity: dict[str, list[dict[str, Any]]] = {}
    for raw in raw_bills or []:
        if not isinstance(raw, dict):
            continue
        bill = parse_bill(raw)
        if bill["commodity"]:
            by_commodity.setdefault(bill["commodity"], []).append(bill)

    result: dict[str, Any] = {}
    for commodity, bills in by_commodity.items():
        bills.sort(key=lambda b: (b["issued_date"] or "", b["number"]), reverse=True)
        valid = [b for b in bills if not b["annulled"]]
        if not valid:
            continue
        tracked = [b for b in valid if b["amount_remaining"] is not None]
        unpaid = [b for b in tracked if b["amount_remaining"] > 0]
        due_dates = [b["due_date"] for b in unpaid if b["due_date"]]
        result[commodity] = {
            "latest": valid[0],
            "bills": valid,
            "recent": valid[:RECENT_BILLS],
            "amount_to_pay": round(sum(b["amount_remaining"] for b in unpaid), 2)
            if tracked
            else None,
            "due_date": min(due_dates) if due_dates else None,
            "unpaid_bills": [b["number"] for b in unpaid],
            "monthly": _monthly(raw_bills or [], commodity),
        }
    return result


YEAR_TO_DATE = "year_to_date"
LAST_12_MONTHS = "last_12_months"


def _month(row: dict[str, Any]) -> date | None:
    return _date(row.get("month"))


def _year_back(month: date) -> date:
    return month.replace(year=month.year - 1)


def _totals(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    cost = sum(row.get("cost") or 0.0 for row in rows)
    consumption = sum(row.get("consumption") or 0.0 for row in rows)
    energy = sum(row.get("energy_cost") or 0.0 for row in rows)
    return {
        "cost": round(cost, 2),
        "consumption": round(consumption, 3),
        # Energy part of the bill (fixed fee and VAT excluded) per unit.
        "unit_price": round(energy / consumption, 4) if consumption else None,
    }


def _change_pct(current: float, previous: float) -> float | None:
    return round((current - previous) / previous * 100, 1) if previous else None


def period_comparison(
    monthly: list[dict[str, Any]], period: str, today: date
) -> dict[str, Any] | None:
    """Compare the billed months of a period with the same months a year before.

    *period* is ``YEAR_TO_DATE`` (billed months of the current year) or
    ``LAST_12_MONTHS`` (the 12 months ending with the latest billed one).
    The changes in % only count months billed in both years, so a contract
    started mid-year or a month not billed yet does not skew them. None
    when the period has no billed month.
    """
    by_month = {m: row for row in monthly if (m := _month(row)) is not None}
    if not by_month:
        return None
    if period == YEAR_TO_DATE:
        months = sorted(m for m in by_month if m.year == today.year)
    else:
        latest = max(by_month)
        first = date(latest.year - 1, latest.month, 1)
        months = sorted(m for m in by_month if first < m <= latest)
    if not months:
        return None
    current = [by_month[m] for m in months]
    paired = [m for m in months if _year_back(m) in by_month]
    previous = [by_month[_year_back(m)] for m in paired]
    now_paired = _totals([by_month[m] for m in paired])
    before = _totals(previous)
    totals = _totals(current)
    return {
        **totals,
        "unit": next((row.get("unit") for row in current if row.get("unit")), None),
        "period_start": months[0].isoformat(),
        "period_end": months[-1].isoformat(),
        "months": len(months),
        "compared_months": len(paired),
        # This year's totals over the compared months only, next to the
        # previous year's: the state and the totals above cover every month.
        "compared_cost": now_paired["cost"] if paired else None,
        "compared_consumption": now_paired["consumption"] if paired else None,
        "compared_unit_price": now_paired["unit_price"] if paired else None,
        "previous_cost": before["cost"] if paired else None,
        "previous_consumption": before["consumption"] if paired else None,
        "previous_unit_price": before["unit_price"] if paired else None,
        "cost_change_pct": _change_pct(now_paired["cost"], before["cost"])
        if paired
        else None,
        "consumption_change_pct": _change_pct(
            now_paired["consumption"], before["consumption"]
        )
        if paired
        else None,
    }


def previous_year_months(
    monthly: list[dict[str, Any]], today: date
) -> list[dict[str, Any]]:
    """Return the billed months moved one year forward, up to the current month.

    Used for a statistic that shows, at each month, the same month of the
    year before.
    """
    current_month = today.replace(day=1)
    shifted = []
    for row in monthly:
        month = _month(row)
        if month is None:
            continue
        moved = month.replace(year=month.year + 1)
        if moved <= current_month:
            shifted.append({**row, "month": moved.isoformat()})
    return shifted


def find_bill(
    supplies: dict[str, Any], number: str | None, commodity: str | None
) -> dict[str, Any] | None:
    """Return a bill by number (or the latest of *commodity*, or the latest one)."""
    candidates = [
        bill
        for name, supply in supplies.items()
        if commodity in (None, name)
        for bill in supply.get("bills") or []
    ]
    if number:
        return next((b for b in candidates if b["number"] == number), None)
    candidates.sort(key=lambda b: b["issued_date"] or "", reverse=True)
    return candidates[0] if candidates else None


def find_bill_by_id(supplies: dict[str, Any], bill_id: str) -> dict[str, Any] | None:
    """Return the bill with Kraken ID *bill_id*, of any supply."""
    return next(
        (
            bill
            for supply in supplies.values()
            for bill in supply.get("bills") or []
            if bill["id"] == str(bill_id)
        ),
        None,
    )
