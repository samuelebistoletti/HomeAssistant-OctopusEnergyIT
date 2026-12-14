"""Open the PDF of a bill from a plain link.

Octopus generates the PDF URL at each request and it expires after about an
hour, so it cannot sit in an entity attribute. The last-bill sensor exposes a
link to this view instead, signed by Home Assistant: it works without a login
(e.g. in a new browser tab or the companion app's external browser) until the
signature expires, and the view redirects to an Octopus URL that is still
valid (the client reuses one for a few minutes).
"""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
import logging

from aiohttp import web
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .bills import find_bill_by_id
from .const import DOMAIN
from .octopus_energy_it import OctopusEnergyITError
from .util import mask

_LOGGER = logging.getLogger(__name__)

BILL_PDF_PATH = f"/api/{DOMAIN}/bill_pdf/{{entry_id}}/{{account_number}}/{{bill_id}}"
# A signed link is valid this long, and the sensor signs a new one after
# BILL_PDF_RENEW, so a link read from the attributes always has hours left.
BILL_PDF_LINK_LIFETIME = timedelta(days=1)
BILL_PDF_RENEW = timedelta(hours=12)


@callback
def signed_bill_pdf_path(
    hass: HomeAssistant, entry_id: str, account_number: str, bill_id: str
) -> str:
    """Return a signed, time-limited path that opens the PDF of a bill."""
    return async_sign_path(
        hass,
        BILL_PDF_PATH.format(
            entry_id=entry_id, account_number=account_number, bill_id=bill_id
        ),
        BILL_PDF_LINK_LIFETIME,
        use_content_user=True,
    )


class OctopusBillPdfView(HomeAssistantView):
    """Redirect to a valid Octopus URL of a bill PDF."""

    url = BILL_PDF_PATH
    name = f"api:{DOMAIN}:bill_pdf"
    requires_auth = True  # a signed path counts as authentication

    async def get(
        self, request: web.Request, entry_id: str, account_number: str, bill_id: str
    ) -> web.StreamResponse:
        """Look the bill up and redirect to its PDF."""
        hass = request.app[KEY_HASS]
        entry = hass.config_entries.async_get_entry(entry_id)
        if (
            entry is None
            or entry.domain != DOMAIN
            or entry.state is not ConfigEntryState.LOADED
        ):
            return self.json_message("Unknown entry", HTTPStatus.NOT_FOUND)
        runtime = entry.runtime_data
        account = (runtime.coordinator.data or {}).get(account_number) or {}
        bill = find_bill_by_id(account.get("bills") or {}, bill_id)
        if bill is None:
            return self.json_message("Unknown bill", HTTPStatus.NOT_FOUND)
        try:
            attachment = await runtime.api.fetch_bill_attachment(
                account_number, bill["id"], bill.get("bill_type")
            )
        except OctopusEnergyITError as err:
            _LOGGER.warning(
                "Could not read the PDF of bill %s: %s", mask(bill["number"]), err
            )
            return self.json_message(
                "Octopus did not return the PDF", HTTPStatus.BAD_GATEWAY
            )
        if not attachment:
            return self.json_message("The bill has no PDF", HTTPStatus.NOT_FOUND)
        raise web.HTTPFound(attachment["url"])
