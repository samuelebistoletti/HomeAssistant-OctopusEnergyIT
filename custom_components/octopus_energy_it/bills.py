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
    them; None when the API reports no payment position), ``monthly`` and
    ``comparison`` (see :func:`year_over_year`).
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
        monthly = _monthly(raw_bills or [], commodity)
        result[commodity] = {
            "latest": valid[0],
            "bills": valid,
            "recent": valid[:RECENT_BILLS],
            "amount_to_pay": round(sum(b["amount_remaining"] for b in unpaid), 2)
            if tracked
            else None,
            "due_date": min(due_dates) if due_dates else None,
            "unpaid_bills": [b["number"] for b in unpaid],
            "monthly": monthly,
            "comparison": year_over_year(monthly),
        }
    return result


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


def _month_date(row: dict[str, Any]) -> date | None:
    return _date(row.get("month"))


def _sum(rows: list[dict[str, Any]], key: str, digits: int) -> float | None:
    values = [row[key] for row in rows if row.get(key) is not None]
    return round(sum(values), digits) if values else None


def _change_pct(current: float | None, previous: float | None) -> float | None:
    if current is None or not previous:
        return None
    return round((current - previous) / previous * 100, 1)


def _variable_unit_price(rows: list[dict[str, Any]]) -> float | None:
    """Return (cost - fixed fee) / consumption over the months with consumption.

    Unlike the average price it does not grow when consumption drops (e.g.
    after installing solar panels), as the fixed fee is left out.
    """
    used = [
        row for row in rows if row.get("consumption") and row.get("cost") is not None
    ]
    quantity = sum(row["consumption"] for row in used)
    if not quantity:
        return None
    variable = sum(row["cost"] - (row.get("fixed_cost") or 0.0) for row in used)
    return round(variable / quantity, 4)


def year_over_year(monthly: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Compare the billed months of a supply with the same months a year before.

    *monthly* is the ``monthly`` list of :func:`process_bills` (one row per
    month, re-billed months already resolved). The totals cover the months
    billed this year and the same months of the previous year; the variable
    unit prices cover the same two sets of months. The year is the one of the
    latest billed month, so in January, before its bill, it is still the
    previous year. The percentage changes use only the months billed in
    both years, so a contract started mid-year or a missing month does not
    count as a drop or a rise. The last 12 months are the 12 calendar months
    up to the latest billed one (``last_12_months_count`` says how many of
    them were billed).
    """
    rows = [(month, row) for row in monthly if (month := _month_date(row))]
    if not rows:
        return None
    by_month = dict(rows)
    latest = max(by_month)
    year = latest.year

    this_year = [m for m in sorted(by_month) if m.year == year]
    compared = [m for m in this_year if m.replace(year=year - 1) in by_month]
    current = [by_month[m] for m in this_year]
    previous = [by_month[m.replace(year=year - 1)] for m in compared]

    def _common(key: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Rows of both years for the months where *key* is known in both."""
        pairs = [
            (by_month[m], by_month[m.replace(year=year - 1)])
            for m in compared
            if by_month[m].get(key) is not None
            and by_month[m.replace(year=year - 1)].get(key) is not None
        ]
        return [now for now, _ in pairs], [before for _, before in pairs]

    cost_now, cost_before = _common("cost")
    used_now, used_before = _common("consumption")
    first_of_window = date(year - 1, latest.month, 1)
    last_12 = [
        row for month, row in sorted(by_month.items()) if month > first_of_window
    ]
    unit = next((row.get("unit") for row in reversed(current) if row.get("unit")), None)

    return {
        "year": year,
        "months": [m.month for m in this_year],
        "compared_months": [m.month for m in compared],
        "unit": unit,
        "cost": _sum(current, "cost", 2),
        "consumption": _sum(current, "consumption", 3),
        "previous_year_cost": _sum(previous, "cost", 2),
        "previous_year_consumption": _sum(previous, "consumption", 3),
        "cost_change_pct": _change_pct(
            _sum(cost_now, "cost", 2), _sum(cost_before, "cost", 2)
        ),
        "consumption_change_pct": _change_pct(
            _sum(used_now, "consumption", 3), _sum(used_before, "consumption", 3)
        ),
        "variable_unit_price": _variable_unit_price(current),
        "previous_year_variable_unit_price": _variable_unit_price(previous),
        "last_12_months_cost": _sum(last_12, "cost", 2),
        "last_12_months_consumption": _sum(last_12, "consumption", 3),
        "last_12_months_count": len(last_12),
    }


def previous_year_monthly(monthly: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the billed months moved forward by one year, for comparison graphs.

    Each row of month M is booked at M + 12 months, so a statistics graph
    shows every month next to the same month of the year before. Rows that
    would land after the latest billed month are dropped: they would be
    statistics in the future.
    """
    dated = [(month, row) for row in monthly if (month := _month_date(row))]
    if not dated:
        return []
    latest = max(month for month, _ in dated)
    shifted = []
    for month, row in sorted(dated, key=lambda item: item[0]):
        moved = month.replace(year=month.year + 1)
        if moved > latest:
            continue
        shifted.append({**row, "month": moved.isoformat()})
    return shifted
