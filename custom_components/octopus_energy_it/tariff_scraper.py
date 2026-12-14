"""Scraping utilities for the Octopus Energy Italy public tariffs page."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import logging
import re

import aiohttp

_LOGGER = logging.getLogger(__name__)

TARIFFS_PAGE_URL = "https://octopusenergy.it/le-nostre-tariffe"
_NEXT_DATA_MARKER = '<script id="__NEXT_DATA__" type="application/json">'

# The page is public and parsed on the event loop: everything read from it is
# bounded, so that a broken or altered page costs a fixed amount of work. The
# real page is about 300 kB and lists about ten products.
MAX_PAGE_BYTES = 3_000_000
MAX_BLOCK_CHARS = 60_000
MAX_PRODUCTS = 50
# Inside a tag, and between a tag and the unit of its value.
_TAG = r"[^>]{0,500}"
_VALUE = r"[^<]{0,200}?"


def _slice_html_block(
    html: str, marker: str, *, max_len: int = MAX_BLOCK_CHARS
) -> str | None:
    """Return the page from *marker* to the next PLACET offer.

    The last offer has no following one: it ends with the page content. A
    block is never longer than *max_len* characters (inline SVG paths make a
    block tens of thousands of characters long).
    """
    start = html.find(marker)
    if start == -1:
        return None
    end = html.find("PLACET ", start + len(marker))
    if end == -1:
        end = html.find("</main>", start)
    if end == -1:
        end = len(html)
    return html[start : min(end, start + max_len)]


def _after_label(block: str, label: str) -> str | None:
    """Return what follows the first *label* in *block*, whatever its case."""
    match = re.search(re.escape(label), block, re.IGNORECASE)
    return block[match.end() :] if match else None


def _extract_value(block: str, label: str, unit: str) -> str | None:
    """Return the first value in *unit* after *label*: in a ``<p>``, or in any tag.

    The label is found with a plain search and the patterns have bounded
    repeats: with ``label.*?<p[^>]*>`` a page of unclosed tags took a time
    that grew with the cube of its length.
    """
    rest = _after_label(block, label)
    if rest is None:
        return None
    value = rf"\s*({_VALUE}{re.escape(unit)})"
    match = re.search(rf"<p{_TAG}>{value}", rest, re.IGNORECASE) or re.search(
        rf">{value}", rest, re.IGNORECASE
    )
    if not match:
        return None
    return match.group(1).replace("<!-- -->", "").strip()


def _extract_values_after(block: str, label: str, unit: str) -> list[str]:
    """Return every ``<p>`` value in *unit* that follows *label*, in page order."""
    rest = _after_label(block, label)
    if rest is None:
        return []
    return [
        value.strip()
        for value in re.findall(
            rf"<p{_TAG}>\s*({_VALUE}{re.escape(unit)})", rest, re.IGNORECASE
        )
    ]


def _extract_decimal(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(r"([0-9]+(?:[.,][0-9]+)?)", text)
    return match.group(1) if match else None


def _monthly_to_annual(monthly: str | None) -> str | None:
    if not monthly:
        return None
    try:
        value = Decimal(monthly.replace(",", "."))
    except InvalidOperation:
        return None
    annual = (value * Decimal(12)).quantize(Decimal("0.01"))
    return format(annual, "f")


def _find_link(block: str, token: str) -> str | None:
    match = re.search(
        rf"href=\"([^\"]{{0,300}}{re.escape(token)}[^\"]{{0,300}})\"", block
    )
    return match.group(1) if match else None


def _extract_placet_products(html: str) -> dict[str, list[dict]]:
    products: dict[str, list[dict]] = {"electricity": [], "gas": []}
    base_url = "https://octopusenergy.it"
    placet_defs = [
        ("PLACET Fissa Domestico", "PLACET_FIXED", "PLACET_FISSA"),
        ("PLACET Variabile Domestico", "PLACET_VARIABLE", "PLACET_VARIABILE"),
    ]

    for heading, product_type, code_prefix in placet_defs:
        block = _slice_html_block(html, heading)
        if not block:
            continue
        block = block.replace("<!-- -->", "")

        # Each offer has a "Luce" card followed by a "Gas" card.
        gas_marker = re.search(r">\s*Gas\s*<", block, re.IGNORECASE)
        if gas_marker:
            electricity_block = block[: gas_marker.start()]
            gas_block = block[gas_marker.start() :]
        else:
            electricity_block = block
            gas_block = ""

        elec_comm_text = _extract_value(
            electricity_block, "Commercializzazione", "€/mese"
        )
        elec_comm_monthly = _extract_decimal(elec_comm_text)
        elec_comm_annual = _monthly_to_annual(elec_comm_monthly)

        if "Variabile" in heading:
            # The page shows both labels first and both prices after them, so
            # the prices are told apart by position: F1, then F23.
            prices = _extract_values_after(
                electricity_block, "Materia prima F1:", "€/kWh"
            )
            if len(prices) >= 2:
                f1_text, f23_text = prices[0], prices[1]
            else:
                f1_text = _extract_value(
                    electricity_block, "Materia prima F1:", "€/kWh"
                )
                f23_text = _extract_value(
                    electricity_block, "Materia prima F23:", "€/kWh"
                )
            f1_value = _extract_decimal(f1_text)
            f23_value = _extract_decimal(f23_text)
            elec_description = f"F1: {f1_text or 'n/d'}; F23: {f23_text or 'n/d'}"
            elec_params = {
                "productType": product_type,
                "annualStandingCharge": elec_comm_annual,
                "consumptionCharge": f1_value,
                "consumptionChargeF2": f23_value,
                "consumptionChargeF3": f23_value,
            }
        else:
            elec_price_text = _extract_value(
                electricity_block, "Materia prima:", "€/kWh"
            )
            elec_price = _extract_decimal(elec_price_text)
            elec_description = elec_price_text
            elec_params = {
                "productType": product_type,
                "annualStandingCharge": elec_comm_annual,
                "consumptionCharge": elec_price,
            }

        elec_link = _find_link(block, f"{code_prefix}_LUCE")
        if elec_link and elec_link.startswith("/"):
            elec_link = f"{base_url}{elec_link}"

        if elec_params.get("consumptionCharge") is not None:
            products["electricity"].append(
                {
                    "__typename": "ElectricityProductType",
                    "code": f"{code_prefix}_LUCE",
                    "displayName": f"{heading} Luce",
                    "fullName": f"{heading} Luce",
                    "description": elec_description,
                    "termsAndConditionsUrl": elec_link,
                    "params": elec_params,
                }
            )

        gas_comm_text = _extract_value(gas_block, "Commercializzazione", "€/mese")
        gas_comm_monthly = _extract_decimal(gas_comm_text)
        gas_comm_annual = _monthly_to_annual(gas_comm_monthly)
        gas_price_text = _extract_value(gas_block, "Materia prima:", "€/Smc")
        gas_price = _extract_decimal(gas_price_text)
        gas_link = _find_link(block, f"{code_prefix}_GAS")
        if gas_link and gas_link.startswith("/"):
            gas_link = f"{base_url}{gas_link}"

        if gas_price is not None:
            products["gas"].append(
                {
                    "__typename": "GasProductType",
                    "code": f"{code_prefix}_GAS",
                    "displayName": f"{heading} Gas",
                    "fullName": f"{heading} Gas",
                    "description": gas_price_text,
                    "termsAndConditionsUrl": gas_link,
                    "params": {
                        "productType": product_type,
                        "annualStandingCharge": gas_comm_annual,
                        "consumptionCharge": gas_price,
                    },
                }
            )

    return products


def _page_products(payload: object) -> list:
    """Return the product list of the page data, at most ``MAX_PRODUCTS`` long."""
    products = payload
    for key in ("props", "pageProps", "products"):
        products = products.get(key) if isinstance(products, dict) else None
    if not isinstance(products, list):
        return []
    if len(products) > MAX_PRODUCTS:
        _LOGGER.warning(
            "Public tariffs page lists %d products: only the first %d are read",
            len(products),
            MAX_PRODUCTS,
        )
    return products[:MAX_PRODUCTS]


async def fetch_public_tariffs(
    session: aiohttp.ClientSession,
) -> dict[str, list] | None:
    """Scrape the Octopus public tariffs page to mirror frontend data."""
    try:
        async with session.get(
            TARIFFS_PAGE_URL, timeout=aiohttp.ClientTimeout(total=20)
        ) as response:
            response.raise_for_status()
            # One byte over the limit is enough to know the page is too large.
            chunks: list[bytes] = []
            left = MAX_PAGE_BYTES + 1
            while left > 0 and (chunk := await response.content.read(left)):
                chunks.append(chunk)
                left -= len(chunk)
            body = b"".join(chunks)
            # get_encoding() needs a body read with read(): take the declared
            # charset, and UTF-8 (what the page is written in) without one.
            encoding = response.charset or "utf-8"
    except (TimeoutError, aiohttp.ClientError) as err:
        _LOGGER.error("Unable to fetch public tariffs page: %s", err)
        return None
    if len(body) > MAX_PAGE_BYTES:
        _LOGGER.error(
            "Public tariffs page is larger than %d bytes: not read", MAX_PAGE_BYTES
        )
        return None
    try:
        html = body.decode(encoding)
    except (LookupError, UnicodeDecodeError) as err:
        _LOGGER.error("Unable to decode public tariffs page: %s", err)
        return None

    marker_index = html.find(_NEXT_DATA_MARKER)
    if marker_index == -1:
        _LOGGER.warning("Public tariffs page did not include __NEXT_DATA__ marker")
        return None

    data_start = html.find(">", marker_index)
    if data_start == -1:
        _LOGGER.warning("Malformed __NEXT_DATA__ script in tariffs page")
        return None

    data_start += 1
    data_end = html.find("</script>", data_start)
    if data_end == -1:
        _LOGGER.warning("Unable to locate end of __NEXT_DATA__ script")
        return None

    raw = html[data_start:data_end]
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as err:
        _LOGGER.error("Unable to decode __NEXT_DATA__ payload: %s", err)
        return None

    all_products = _page_products(payload)

    electricity: list[dict] = []
    gas: list[dict] = []

    for product in all_products:
        if not isinstance(product, dict):
            continue
        typename = (product.get("__typename") or "").upper()
        if "GAS" in typename:
            gas.append(product)
        else:
            electricity.append(product)

    placet_products = _extract_placet_products(html)
    if placet_products["electricity"] or placet_products["gas"]:
        electricity.extend(placet_products["electricity"])
        gas.extend(placet_products["gas"])
        _LOGGER.debug(
            "Added %d PLACET electricity and %d PLACET gas products from tariffs page",
            len(placet_products["electricity"]),
            len(placet_products["gas"]),
        )

    _LOGGER.debug(
        "Fetched %d electricity and %d gas public products from octopusenergy.it",
        len(electricity),
        len(gas),
    )
    return {"electricity": electricity, "gas": gas}
