"""The "Bills" dashboard strategy, served to the Home Assistant frontend.

The dashboard itself is built in the browser by
``frontend/octopus-energy-it-bills.js``. This module only makes that file
reachable and asks the frontend to load it, so the strategy
``custom:octopus-energy-it-bills`` exists as soon as the integration is
installed, without a dashboard resource to add by hand.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

STRATEGY_FILE = Path(__file__).parent / "frontend" / "octopus-energy-it-bills.js"
STRATEGY_URL = f"/{DOMAIN}/frontend/{STRATEGY_FILE.name}"


def _digest() -> str:
    return hashlib.sha256(STRATEGY_FILE.read_bytes()).hexdigest()[:12]


async def async_register_dashboard(hass: HomeAssistant) -> None:
    """Serve the strategy module and have the frontend load it.

    The file is public like every frontend module: it holds no account data.
    The URL carries a digest of the content, so a browser never keeps the
    module of an older version.
    """
    digest = await hass.async_add_executor_job(_digest)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STRATEGY_URL, str(STRATEGY_FILE), True)]
    )
    add_extra_js_url(hass, f"{STRATEGY_URL}?v={digest}")
