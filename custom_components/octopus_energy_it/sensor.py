"""Sensor platform of the Octopus Energy Italy integration."""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import logging
import re
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util
from homeassistant.util.dt import as_utc, parse_datetime as _parse_dt, utcnow

from .bill_pdf import BILL_PDF_RENEW, signed_bill_pdf_path
from .bills import LAST_12_MONTHS, YEAR_TO_DATE, period_comparison
from .data_processor import device_battery_size_kwh, device_model
from .entity import OctopusCoordinatorEntity, OctopusPublicProductsEntity, boost_flags
from .tariff_comparison import compare_offers, electricity_usage, gas_usage

_LOGGER = logging.getLogger(__name__)

_SUPPLY_STATUS_TRANSLATIONS = {
    "ON_SUPPLY": "on_supply",
    "ON_SUPPLY_ELEC": "on_supply",
    "ON_SUPPLY_GAS": "on_supply",
    "E00_ON_SUPPLY": "on_supply",
    "OFF_SUPPLY": "off_supply",
    "OFF_SUPPLY_ELEC": "off_supply",
    "OFF_SUPPLY_GAS": "off_supply",
    "E99_OFF_SUPPLY": "off_supply",
    "PENDING": "pending_activation",
    "PENDING_SUPPLY": "pending_activation",
    "A00_STARTED": "pending_activation",
    "ENROLMENT_PENDING": "pending_enrolment",
    "ENROLMENT_FAILED": "enrolment_failed",
    "CANCELLATION_IN_PROGRESS": "cancellation_in_progress",
    "CANCELLED": "cancelled",
    "SUSPENDED": "suspended",
    "DISCONNECTED": "disconnected",
    "ONBOARDING": "onboarding",
}

_SLUG_RE = re.compile(r"[^a-z0-9]+")

_EV_STATUS_TRANSLATIONS = {
    "SMART_CONTROL_CAPABLE": "smart_control_capable",
    "SMART_CONTROL_IN_PROGRESS": "smart_control_in_progress",
    "SMART_CONTROL_OFF": "smart_control_off",
    "SMART_CONTROL_NOT_AVAILABLE": "smart_control_not_available",
    "BOOSTING": "boosting",
    "LOST_CONNECTION": "lost_connection",
    "RETIRED": "retired",
    "SETUP_COMPLETE": "setup_complete",
    "TEST_CHARGE_NOT_AVAILABLE": "test_charge_not_available",
    "TEST_CHARGE_IN_PROGRESS": "test_charge_in_progress",
    "TEST_CHARGE_FAILED": "test_charge_failed",
    "AUTHENTICATION_PENDING": "authentication_pending",
    "AUTHENTICATION_COMPLETE": "authentication_complete",
    "AUTHENTICATION_FAILED": "authentication_failed",
}

_LEDGER_TRANSLATION_OVERRIDES = {
    "ITA_TELEVISION_FEE_LEDGER": "ledger_balance_tv_fee",
}


def _normalize_supply_status(raw_status: Any) -> str | None:
    """Return a user-friendly status slug for translations."""
    if raw_status is None:
        return None

    normalized = str(raw_status).strip()
    if not normalized:
        return None

    upper = normalized.upper()
    mapped = _SUPPLY_STATUS_TRANSLATIONS.get(upper)
    if mapped:
        return mapped

    slug = _SLUG_RE.sub("_", normalized.lower()).strip("_")
    return slug or normalized.lower()


def _normalize_ev_status(raw_status: Any) -> str:
    """Normalize EV device state for translation lookup."""
    if raw_status is None:
        return "unknown"

    normalized = str(raw_status).strip()
    if not normalized:
        return "unknown"

    upper = normalized.upper()
    mapped = _EV_STATUS_TRANSLATIONS.get(upper)
    if mapped:
        return mapped

    slug = _SLUG_RE.sub("_", normalized.lower()).strip("_")
    return slug or "unknown"


def _get_account_data(coordinator, account_number):
    """Safely retrieve account data from the coordinator."""
    data = getattr(coordinator, "data", None)
    if isinstance(data, dict):
        return data.get(account_number)
    return None


def _select_current_product(products):
    """Return the most recent product that is currently valid."""
    if not products:
        return None

    now_iso = datetime.now(UTC).isoformat()
    valid_products = []

    for product in products:
        if not isinstance(product, dict):
            continue

        valid_from = product.get("validFrom")
        valid_to = product.get("validTo")

        if not valid_from:
            continue

        if valid_from <= now_iso and (not valid_to or now_iso <= valid_to):
            valid_products.append(product)

    if not valid_products:
        return None

    valid_products.sort(key=lambda item: item.get("validFrom", ""), reverse=True)
    return valid_products[0]


def _slugify_product_name(name: str | None, fallback: str) -> str:
    if not name:
        return fallback
    slug = _SLUG_RE.sub("_", name.lower()).strip("_")
    return slug or fallback


def _find_next_dispatch(
    planned_dispatches: list[dict], next_start: datetime | None
) -> dict | None:
    """Return the dispatch dict whose start matches *next_start*, or None."""
    if not next_start or not planned_dispatches:
        return None
    for d in planned_dispatches:
        try:
            raw = d.get("start", "")
            parsed = _parse_dt(raw)
            if parsed and as_utc(parsed) == next_start:
                return d
        except (TypeError, ValueError, AttributeError):
            pass
    return None


def _effective_dispatch_window(
    account_data: dict,
) -> tuple[datetime | None, datetime | None]:
    """Return the most relevant dispatch window: active first, then next future."""
    current_start = account_data.get("current_start")
    current_end = account_data.get("current_end")
    if current_start is not None:
        return current_start, current_end
    return account_data.get("next_start"), account_data.get("next_end")


def _build_sensors_for_account(  # noqa: C901 - flat list of optional sensors
    account_number,
    coordinator,
    account_data,
    *,
    include_public_products: bool = False,
    public_device_id: str | None = None,
    public_products_coordinator=None,
):
    """Create sensor instances for the provided account data."""
    sensors = []

    if account_data.get("electricity_pod"):
        products = account_data.get("products") or []
        if products:
            _LOGGER.debug(
                "Creating electricity price sensor for account %s with %d products",
                account_number,
                len(products),
            )
            sensors.append(OctopusElectricityPriceSensor(account_number, coordinator))
            current_product = account_data.get(
                "current_electricity_product"
            ) or _select_current_product(products)
            pricing = (current_product or {}).get("pricing") or {}
            if pricing.get("f2") is not None:
                sensors.append(
                    OctopusElectricityPriceF2Sensor(account_number, coordinator)
                )
            if pricing.get("f3") is not None:
                sensors.append(
                    OctopusElectricityPriceF3Sensor(account_number, coordinator)
                )

        sensors.append(
            OctopusElectricityLastDailyReadingSensor(account_number, coordinator)
        )
        sensors.append(OctopusElectricityLastReadingSensor(account_number, coordinator))
        sensors.append(
            OctopusElectricityLastReadingDateSensor(account_number, coordinator)
        )

        if account_data.get("electricity_balance") is not None:
            sensors.append(OctopusElectricityBalanceSensor(account_number, coordinator))

        if account_data.get("electricity_supply_point"):
            sensors.append(
                OctopusElectricityMeterStatusSensor(account_number, coordinator)
            )

        if account_data.get("electricity_annual_standing_charge") is not None:
            sensors.append(
                OctopusElectricityStandingChargeSensor(account_number, coordinator)
            )

        if account_data.get("electricity_contract_start"):
            sensors.append(
                OctopusElectricityContractStartSensor(account_number, coordinator)
            )

        if account_data.get("electricity_contract_end"):
            sensors.append(
                OctopusElectricityContractEndSensor(account_number, coordinator)
            )

        if account_data.get("electricity_contract_days_until_expiry") is not None:
            sensors.append(
                OctopusElectricityContractExpiryDaysSensor(account_number, coordinator)
            )

        if account_data.get("current_electricity_product"):
            sensors.append(
                OctopusElectricityProductInfoSensor(account_number, coordinator)
            )

    if account_data.get("gas_pdr"):
        if account_data.get("gas_balance") is not None:
            sensors.append(OctopusGasBalanceSensor(account_number, coordinator))

        gas_products = account_data.get("gas_products") or []
        if gas_products:
            _LOGGER.debug(
                "Creating gas sensors for account %s with %d gas products",
                account_number,
                len(gas_products),
            )

        sensors.append(OctopusGasLastReadingSensor(account_number, coordinator))
        sensors.append(OctopusGasLastReadingDateSensor(account_number, coordinator))

        if account_data.get("gas_supply_point"):
            sensors.append(OctopusGasMeterStatusSensor(account_number, coordinator))

        if account_data.get("gas_price") is not None:
            sensors.append(OctopusGasPriceSensor(account_number, coordinator))

        if account_data.get("gas_contract_start"):
            sensors.append(OctopusGasContractStartSensor(account_number, coordinator))

        if account_data.get("gas_contract_end"):
            sensors.append(OctopusGasContractEndSensor(account_number, coordinator))

        if account_data.get("gas_contract_days_until_expiry") is not None:
            sensors.append(
                OctopusGasContractExpiryDaysSensor(account_number, coordinator)
            )

        if account_data.get("gas_annual_standing_charge") is not None:
            sensors.append(OctopusGasStandingChargeSensor(account_number, coordinator))

        if account_data.get("current_gas_product"):
            sensors.append(OctopusGasProductInfoSensor(account_number, coordinator))

    devices = account_data.get("devices") or []
    if devices:
        _LOGGER.debug(
            "Creating device status sensor for account %s with %d devices",
            account_number,
            len(devices),
        )
        sensors.append(OctopusEVChargeStatusSensor(account_number, coordinator))
        sensors.extend(
            OctopusLastChargingSessionSensor(account_number, coordinator, device["id"])
            for device in devices
            if device.get("id") and "lastChargingSession" in device
        )
        sensors.append(OctopusEvNextDispatchStartSensor(account_number, coordinator))
        sensors.append(OctopusEvNextDispatchEndSensor(account_number, coordinator))
        sensors.append(OctopusEvPlannedDispatchesSensor(account_number, coordinator))

    for commodity, supply in (account_data.get("bills") or {}).items():
        sensors.append(OctopusLastBillSensor(account_number, coordinator, commodity))
        if supply.get("monthly"):
            sensors.extend(
                OctopusBilledPeriodSensor(
                    account_number, coordinator, commodity, period
                )
                for period in (YEAR_TO_DATE, LAST_12_MONTHS)
            )
        if supply.get("amount_to_pay") is not None:
            sensors.append(
                OctopusAmountToPaySensor(account_number, coordinator, commodity)
            )

    if account_data.get("heat_balance", 0):
        sensors.append(OctopusHeatBalanceSensor(account_number, coordinator))

    sensors.extend(
        OctopusLastUpdatedSensor(account_number, coordinator, kind)
        for kind in _last_updated_kinds(account_data)
    )

    if public_products_coordinator is not None:
        if account_data.get("electricity_daily") and account_data.get(
            "current_electricity_product"
        ):
            sensors.append(
                OctopusOfferComparisonSensor(
                    account_number,
                    coordinator,
                    public_products_coordinator,
                    "electricity",
                )
            )
        gas_bills = (account_data.get("bills") or {}).get("gas") or {}
        if gas_bills.get("monthly") and account_data.get("current_gas_product"):
            sensors.append(
                OctopusOfferComparisonSensor(
                    account_number, coordinator, public_products_coordinator, "gas"
                )
            )

    other_ledgers = account_data.get("other_ledgers") or {}
    sensors.extend(
        OctopusLedgerBalanceSensor(account_number, coordinator, ledger_type)
        for ledger_type in other_ledgers
    )

    if account_data.get("vehicle_battery_size_in_kwh") is not None:
        sensors.append(OctopusVehicleBatterySizeSensor(account_number, coordinator))

    if include_public_products and public_device_id:
        if not public_products_coordinator:
            _LOGGER.warning(
                "Public tariffs requested but coordinator missing for account %s",
                account_number,
            )
            return sensors
        available_products = public_products_coordinator.data or {}
        for product in available_products.get("electricity") or []:
            code = product.get("code")
            if code:
                full_name = product.get("fullName") or product.get("displayName")
                sensors.append(
                    OctopusPublicTariffSensor(
                        public_products_coordinator,
                        product_code=code,
                        source="electricity",
                        device_identifier=public_device_id,
                        product_name=full_name,
                    )
                )
        for product in available_products.get("gas") or []:
            code = product.get("code")
            if code:
                full_name = product.get("fullName") or product.get("displayName")
                sensors.append(
                    OctopusPublicTariffSensor(
                        public_products_coordinator,
                        product_code=code,
                        source="gas",
                        device_identifier=public_device_id,
                        product_name=full_name,
                    )
                )

    return sensors


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Octopus Energy Italy price sensors from a config entry."""
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    account_number = runtime.account_number
    public_device_id = runtime.public_device_id
    public_products_coordinator = runtime.public_products_coordinator
    if public_products_coordinator and public_products_coordinator.data is None:
        await public_products_coordinator.async_request_refresh()
    # Wait for coordinator refresh if needed
    if coordinator.data is None:
        _LOGGER.debug("No data in coordinator, triggering refresh")
        await coordinator.async_refresh()

    # Debug log to see the complete data structure
    if coordinator.data:
        _LOGGER.debug("Coordinator data keys: %s", coordinator.data.keys())

    # Initialize entities list
    entities = []

    # Get all account numbers from entry data or coordinator data
    account_numbers = entry.data.get("account_numbers", [])
    if not account_numbers and account_number:
        account_numbers = [account_number]

    # If still no account numbers, try to get them from coordinator data
    if not account_numbers and coordinator.data:
        account_numbers = list(coordinator.data.keys())

    _LOGGER.debug("Creating sensors for accounts: %s", account_numbers)

    # Create sensors for each account
    owns_public_products = runtime.owns_public_products
    for acc_num in account_numbers:
        account_data = _get_account_data(coordinator, acc_num)

        include_public_products = owns_public_products and acc_num == account_number
        if account_data:
            entities.extend(
                _build_sensors_for_account(
                    acc_num,
                    coordinator,
                    account_data,
                    include_public_products=include_public_products,
                    public_device_id=public_device_id,
                    public_products_coordinator=public_products_coordinator,
                )
            )
            continue

        if coordinator.data is None:
            _LOGGER.error("No coordinator data available")
        elif isinstance(coordinator.data, dict) and acc_num not in coordinator.data:
            _LOGGER.warning("Account %s missing from coordinator data", acc_num)
        else:
            _LOGGER.warning(
                "Unable to create sensors for account %s due to missing data",
                acc_num,
            )
    # Only add entities if we have any
    if entities:
        _LOGGER.debug(
            "Adding %d entities: %s",
            len(entities),
            [type(e).__name__ for e in entities],
        )
        async_add_entities(entities)
    else:
        _LOGGER.warning("No entities to add for any account")


class OctopusElectricityPriceSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing the base electricity unit price."""

    _attr_translation_key = "electricity_price"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "€/kWh"
    _attr_icon = "mdi:currency-eur"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_price"

    def _pricing(self) -> dict:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return {}
        product = account_data.get(
            "current_electricity_product"
        ) or _select_current_product(account_data.get("products") or [])
        if not product:
            return {}
        return product.get("pricing") or {}

    @staticmethod
    def _to_float(value):
        if value is None:
            return None
        try:
            return float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return None

    @property
    def native_value(self) -> float | None:
        return self._to_float(self._pricing().get("base"))

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None


class OctopusElectricityPriceF2Sensor(OctopusElectricityPriceSensor):
    """Sensor exposing the F2 electricity unit price."""

    _attr_translation_key = "electricity_price_f2"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_price_f2"

    @property
    def native_value(self) -> float | None:
        return self._to_float(self._pricing().get("f2"))


class OctopusElectricityPriceF3Sensor(OctopusElectricityPriceSensor):
    """Sensor exposing the F3 electricity unit price."""

    _attr_translation_key = "electricity_price_f3"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_price_f3"

    @property
    def native_value(self) -> float | None:
        return self._to_float(self._pricing().get("f3"))


class OctopusElectricityBalanceSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for Octopus Energy Italy electricity balance."""

    _attr_translation_key = "electricity_balance"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "€"
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:wallet"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_balance"

    @property
    def native_value(self) -> float | None:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("electricity_balance", 0.0)

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
        )


class OctopusGasBalanceSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for Octopus Energy Italy gas balance."""

    _attr_translation_key = "gas_balance"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "€"
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:wallet"

    def __init__(self, account_number, coordinator) -> None:
        """Initialize the gas balance sensor."""
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_balance"

    @property
    def native_value(self) -> float | None:
        """Return the gas balance."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("gas_balance", 0.0)

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
        )


class OctopusElectricityStandingChargeSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing the annual electricity standing charge."""

    _attr_translation_key = "electricity_standing_charge"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:cash-clock"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_standing_charge"

    @staticmethod
    def _to_float(value):
        if value is None:
            return None
        try:
            return float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return None

    @property
    def native_value(self) -> float | None:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return self._to_float(account_data.get("electricity_annual_standing_charge"))

    @property
    def native_unit_of_measurement(self) -> str | None:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        key = "electricity_annual_standing_charge_units"
        return account_data.get(key) or "€/anno"

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("electricity_annual_standing_charge") is not None
        )


class OctopusGasLastReadingSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for the latest gas meter reading."""

    _attr_translation_key = "gas_last_reading"
    _attr_device_class = SensorDeviceClass.GAS
    _attr_native_unit_of_measurement = "m³"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:meter-gas"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_last_reading"

    def _reading(self):
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("gas_last_reading")

    @property
    def native_value(self) -> float | None:
        reading = self._reading()
        if not reading:
            return None
        value = reading.get("value")
        if value is None:
            return None
        try:
            return round(float(value), 2)
        except (TypeError, ValueError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        reading = self._reading()
        if not reading:
            return {}
        return {
            "recorded_at": reading.get("readingDate"),
            "measurement_type": reading.get("readingType"),
            "measurement_source": reading.get("readingSource"),
            "unit_of_measurement": reading.get("unit"),
        }

    @property
    def available(self) -> bool:
        reading = self._reading()
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and reading is not None
        )


class OctopusGasLastReadingDateSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing the date of the latest gas meter reading."""

    _attr_translation_key = "gas_last_reading_date"
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_last_reading_date"

    def _reading(self):
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("gas_last_reading")

    @staticmethod
    def _parse_date(entry: dict | None):
        if not entry:
            return None
        timestamp = entry.get("readingDate")
        if not timestamp:
            return None
        try:
            normalised = timestamp.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalised)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.date()
        except (ValueError, TypeError):
            try:
                return datetime.strptime(timestamp.split("T")[0], "%Y-%m-%d").date()
            except (ValueError, IndexError):
                return None

    @property
    def native_value(self):
        reading = self._reading()
        parsed = self._parse_date(reading)
        if parsed is None:
            return None
        return parsed.strftime("%d/%m/%Y")

    @property
    def available(self) -> bool:
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and self.native_value is not None
        )


class OctopusElectricityLastDailyReadingSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for the latest daily electricity meter reading."""

    _attr_translation_key = "electricity_last_daily_reading"
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:meter-electric"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = (
            f"octopus_{account_number}_electricity_last_daily_reading"
        )

    def _reading(self):
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("electricity_last_reading")

    @property
    def native_value(self) -> float | None:
        reading = self._reading()
        if not reading:
            return None
        value = reading.get("value")
        if value is None:
            return None
        try:
            return round(float(value), 3)
        except (TypeError, ValueError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        reading = self._reading()
        if not reading:
            return {}
        return {
            "period_start": reading.get("start"),
            "period_end": reading.get("end"),
            "data_source": reading.get("source"),
            "unit_of_measurement": reading.get("unit"),
            "register_start_value": reading.get("start_register_value"),
            "register_end_value": reading.get("end_register_value"),
        }

    @property
    def available(self) -> bool:
        reading = self._reading()
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and reading is not None
        )


class OctopusElectricityLastReadingSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for the latest cumulative electricity meter reading."""

    _attr_translation_key = "electricity_last_reading"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:meter-electric"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_last_reading"

    def _reading(self):
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("electricity_last_reading")

    @property
    def native_value(self) -> float | None:
        reading = self._reading()
        if not reading:
            return None
        value = reading.get("end_register_value")
        if value is None:
            return None
        try:
            return round(float(value), 3)
        except (TypeError, ValueError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        reading = self._reading()
        if not reading:
            return {}
        return {
            "period_start": reading.get("start"),
            "period_end": reading.get("end"),
            "data_source": reading.get("source"),
            "unit_of_measurement": reading.get("unit"),
            "register_start_value": reading.get("start_register_value"),
            "register_end_value": reading.get("end_register_value"),
        }

    @property
    def available(self) -> bool:
        reading = self._reading()
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and reading is not None
            and reading.get("end_register_value") is not None
        )


class OctopusElectricityLastReadingDateSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing the date of the latest electricity meter reading."""

    _attr_translation_key = "electricity_last_reading_date"
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_last_reading_date"

    def _reading(self):
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("electricity_last_reading")

    @staticmethod
    def _parse_date(entry: dict | None):
        if not entry:
            return None
        timestamp = entry.get("start")
        if not timestamp:
            return None
        try:
            normalised = timestamp.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalised)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.date()
        except (ValueError, TypeError):
            try:
                return datetime.strptime(timestamp.split("T")[0], "%Y-%m-%d").date()
            except (ValueError, IndexError):
                return None

    @property
    def native_value(self):
        reading = self._reading()
        parsed = self._parse_date(reading)
        if parsed is None:
            return None
        return parsed.strftime("%d/%m/%Y")

    @property
    def available(self) -> bool:
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and self.native_value is not None
        )


class OctopusElectricityMeterStatusSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing electricity supply point status metadata."""

    _attr_translation_key = "electricity_meter_status"
    _attr_icon = "mdi:transmission-tower"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_meter_status"

    def _supply_point(self) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None, {}
        supply_point = account_data.get("electricity_supply_point") or {}
        if not isinstance(supply_point, dict):
            supply_point = {}
        return account_data, supply_point

    def _raw_status(self) -> tuple[str | None, dict[str, Any] | None, dict[str, Any]]:
        account_data, supply_point = self._supply_point()
        status = None
        if not account_data:
            return status, account_data, supply_point
        status = account_data.get("electricity_supply_status") or supply_point.get(
            "status"
        )
        return status, account_data, supply_point

    @property
    def native_value(self) -> str | None:
        status, _, _ = self._raw_status()
        return _normalize_supply_status(status)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status, account_data, supply_point = self._raw_status()
        if not account_data:
            return {}
        return {
            "account_number": self._account_number,
            "pod": account_data.get("electricity_pod"),
            "supply_point_id": account_data.get("electricity_supply_point_id"),
            "enrollment_status": account_data.get("electricity_enrolment_status")
            or supply_point.get("enrolmentStatus"),
            "enrollment_started_at": account_data.get("electricity_enrolment_start")
            or supply_point.get("enrolmentStartDate"),
            "supply_started_at": account_data.get("electricity_supply_start")
            or supply_point.get("supplyStartDate"),
            "is_smart_meter": account_data.get("electricity_is_smart_meter")
            if account_data.get("electricity_is_smart_meter") is not None
            else supply_point.get("isSmartMeter"),
            "cancellation_reason": account_data.get("electricity_cancellation_reason")
            or supply_point.get("cancellationReason"),
            "distributor_phone_number": supply_point.get("distributorPhoneNumber"),
            "status_raw": status,
        }

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and (
                account_data.get("electricity_supply_status") is not None
                or account_data.get("electricity_supply_point") is not None
            )
        )


class OctopusHeatBalanceSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for Octopus Energy Italy heat balance."""

    _attr_translation_key = "heat_balance"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "€"
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:radiator"

    def __init__(self, account_number, coordinator) -> None:
        """Initialize the heat balance sensor."""
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_heat_balance"

    @property
    def native_value(self) -> float | None:
        """Return the heat balance."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("heat_balance", 0.0)

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
        )


class OctopusElectricityContractStartSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for electricity contract start date."""

    _attr_translation_key = "electricity_contract_start"
    _attr_icon = "mdi:calendar-start"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_contract_start"

    @property
    def native_value(self):
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        contract_start = account_data.get("electricity_contract_start")
        if not contract_start:
            return None
        try:
            normalised = contract_start.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalised)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.date().strftime("%d/%m/%Y")
        except (TypeError, ValueError):
            try:
                return datetime.strptime(
                    contract_start.split("T")[0], "%Y-%m-%d"
                ).strftime("%d/%m/%Y")
            except (TypeError, ValueError, IndexError):
                return None

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("electricity_contract_start") is not None
        )


class OctopusElectricityContractEndSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for electricity contract end date."""

    _attr_translation_key = "electricity_contract_end"
    _attr_icon = "mdi:calendar-end"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_contract_end"

    @property
    def native_value(self):
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        contract_end = account_data.get("electricity_contract_end")
        if not contract_end:
            return None
        try:
            normalised = contract_end.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalised)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.date().strftime("%d/%m/%Y")
        except (TypeError, ValueError):
            try:
                return datetime.strptime(
                    contract_end.split("T")[0], "%Y-%m-%d"
                ).strftime("%d/%m/%Y")
            except (TypeError, ValueError, IndexError):
                return None

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("electricity_contract_end") is not None
        )


class OctopusElectricityContractExpiryDaysSensor(
    OctopusCoordinatorEntity, SensorEntity
):
    """Sensor for days until electricity contract expiry."""

    _attr_translation_key = "electricity_contract_days_until_expiry"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = (
            f"octopus_{account_number}_electricity_contract_expiry_days"
        )

    @property
    def native_value(self) -> int | None:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("electricity_contract_days_until_expiry")

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("electricity_contract_days_until_expiry") is not None
        )


class OctopusElectricityProductInfoSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing descriptive information about the active electricity product."""

    _attr_translation_key = "electricity_product_info"
    _attr_icon = "mdi:tag-text-outline"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_electricity_product"

    def _account_data(self):
        return _get_account_data(self.coordinator, self._account_number)

    def _current_product(self):
        account_data = self._account_data()
        if not account_data:
            return None
        return account_data.get("current_electricity_product")

    def _agreements(self):
        account_data = self._account_data()
        if not account_data:
            return []
        return account_data.get("electricity_agreements") or []

    @property
    def native_value(self) -> str | None:
        product = self._current_product()
        if not product:
            return None
        return product.get("displayName") or product.get("name") or product.get("code")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        product = self._current_product()
        if not product:
            return {"account_number": self._account_number}
        pricing = product.get("pricing") or {}
        return {
            "account_number": self._account_number,
            "product_code": product.get("code"),
            "product_type": product.get("productType"),
            "product_description": product.get("description"),
            "agreement_id": product.get("agreementId"),
            "valid_from": product.get("validFrom"),
            "valid_to": product.get("validTo"),
            "is_time_of_use": product.get("isTimeOfUse"),
            "terms_url": product.get("termsAndConditionsUrl"),
            "price_base": pricing.get("base"),
            "price_f2": pricing.get("f2"),
            "price_f3": pricing.get("f3"),
            "price_unit": pricing.get("units"),
            "standing_charge_annual": pricing.get("annualStandingCharge"),
            "standing_charge_units": pricing.get("annualStandingChargeUnits"),
            "linked_agreements": self._agreements(),
        }

    @property
    def available(self) -> bool:
        return super().available and self._current_product() is not None


class OctopusLedgerBalanceSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for Octopus Energy Italy generic ledger balance."""

    def __init__(self, account_number, coordinator, ledger_type) -> None:
        """Initialize the ledger balance sensor."""
        super().__init__(account_number, coordinator)
        self._ledger_type = ledger_type
        self._default_ledger_name = (
            ledger_type.replace("_LEDGER", "").replace("_", " ").title()
        )
        self._attr_unique_id = f"octopus_{account_number}_{ledger_type.lower()}_balance"
        self._attr_device_class = SensorDeviceClass.MONETARY
        self._attr_native_unit_of_measurement = "€"
        self._attr_state_class = SensorStateClass.TOTAL
        self._attr_icon = "mdi:cash-multiple"
        self._translation_override = _LEDGER_TRANSLATION_OVERRIDES.get(ledger_type)
        self._attr_translation_key = self._translation_override or "ledger_balance"

    @property
    def native_value(self) -> float | None:
        """Return the ledger balance."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        other_ledgers = account_data.get("other_ledgers", {})
        return other_ledgers.get(self._ledger_type, 0.0)

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
        )

    @property
    def translation_placeholders(self) -> dict[str, str]:
        placeholders = super().translation_placeholders
        if not self._translation_override:
            placeholders["ledger"] = self._default_ledger_name
        return placeholders


class OctopusGasMeterStatusSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing gas supply point status metadata."""

    _attr_translation_key = "gas_meter_status"
    _attr_icon = "mdi:gas-burner"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_meter_status"

    def _supply_point(self) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None, {}
        supply_point = account_data.get("gas_supply_point") or {}
        if not isinstance(supply_point, dict):
            supply_point = {}
        return account_data, supply_point

    def _raw_status(self) -> tuple[str | None, dict[str, Any] | None, dict[str, Any]]:
        account_data, supply_point = self._supply_point()
        status = None
        if not account_data:
            return status, account_data, supply_point
        status = account_data.get("gas_supply_status") or supply_point.get("status")
        return status, account_data, supply_point

    @property
    def native_value(self) -> str | None:
        status, _, _ = self._raw_status()
        return _normalize_supply_status(status)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status, account_data, supply_point = self._raw_status()
        if not account_data:
            return {}
        return {
            "account_number": self._account_number,
            "pdr": account_data.get("gas_pdr"),
            "enrollment_status": account_data.get("gas_enrolment_status")
            or supply_point.get("enrolmentStatus"),
            "enrollment_started_at": account_data.get("gas_enrolment_start")
            or supply_point.get("enrolmentStartDate"),
            "supply_started_at": account_data.get("gas_supply_start")
            or supply_point.get("supplyStartDate"),
            "is_smart_meter": account_data.get("gas_is_smart_meter")
            if account_data.get("gas_is_smart_meter") is not None
            else supply_point.get("isSmartMeter"),
            "cancellation_reason": account_data.get("gas_cancellation_reason")
            or supply_point.get("cancellationReason"),
            "status_raw": status,
        }

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and (
                account_data.get("gas_supply_status") is not None
                or account_data.get("gas_supply_point") is not None
            )
        )


class OctopusGasPriceSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for Octopus Energy Italy gas price."""

    _attr_translation_key = "gas_price"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "€/m³"
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:currency-eur"

    def __init__(self, account_number, coordinator) -> None:
        """Initialize the gas price sensor."""
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_price"

    @property
    def native_value(self) -> float | None:
        """Return the gas price."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("gas_price")

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("gas_price") is not None
        )


class OctopusGasContractStartSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for Octopus Energy Italy gas contract start date."""

    _attr_translation_key = "gas_contract_start"
    _attr_icon = "mdi:calendar-start"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        """Initialize the gas contract start sensor."""
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_contract_start"

    @property
    def native_value(self):
        """Return the gas contract start date."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None

        contract_start = account_data.get("gas_contract_start")
        if not contract_start:
            return None
        try:
            normalised = contract_start.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalised)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.date().strftime("%d/%m/%Y")
        except (ValueError, TypeError):
            try:
                return datetime.strptime(
                    contract_start.split("T")[0], "%Y-%m-%d"
                ).strftime("%d/%m/%Y")
            except (TypeError, ValueError, IndexError):
                return None

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("gas_contract_start") is not None
        )


class OctopusGasContractEndSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for Octopus Energy Italy gas contract end date."""

    _attr_translation_key = "gas_contract_end"
    _attr_icon = "mdi:calendar-end"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        """Initialize the gas contract end sensor."""
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_contract_end"

    @property
    def native_value(self):
        """Return the gas contract end date."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None

        contract_end = account_data.get("gas_contract_end")
        if not contract_end:
            return None
        try:
            normalised = contract_end.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalised)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.date().strftime("%d/%m/%Y")
        except (ValueError, TypeError):
            try:
                return datetime.strptime(
                    contract_end.split("T")[0], "%Y-%m-%d"
                ).strftime("%d/%m/%Y")
            except (TypeError, ValueError, IndexError):
                return None

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("gas_contract_end") is not None
        )


class OctopusGasContractExpiryDaysSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for days until Octopus Energy Italy gas contract expiry."""

    _attr_translation_key = "gas_contract_days_until_expiry"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, account_number, coordinator) -> None:
        """Initialize the gas contract expiry days sensor."""
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_contract_expiry_days"

    @property
    def native_value(self) -> int | None:
        """Return the days until gas contract expiry."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("gas_contract_days_until_expiry")

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("gas_contract_days_until_expiry") is not None
        )


class OctopusGasProductInfoSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing descriptive information about the active gas product."""

    _attr_translation_key = "gas_product_info"
    _attr_icon = "mdi:tag-text-outline"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_product"

    def _account_data(self):
        return _get_account_data(self.coordinator, self._account_number)

    def _current_product(self):
        account_data = self._account_data()
        if not account_data:
            return None
        return account_data.get("current_gas_product")

    def _agreements(self):
        account_data = self._account_data()
        if not account_data:
            return []
        return account_data.get("gas_agreements") or []

    @property
    def native_value(self) -> str | None:
        product = self._current_product()
        if not product:
            return None
        return product.get("displayName") or product.get("name") or product.get("code")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        product = self._current_product()
        if not product:
            return {"account_number": self._account_number}
        pricing = product.get("pricing") or {}
        return {
            "account_number": self._account_number,
            "product_code": product.get("code"),
            "product_type": product.get("productType"),
            "product_description": product.get("description"),
            "agreement_id": product.get("agreementId"),
            "valid_from": product.get("validFrom"),
            "valid_to": product.get("validTo"),
            "terms_url": product.get("termsAndConditionsUrl"),
            "price_base": pricing.get("base"),
            "price_unit": pricing.get("units"),
            "standing_charge_annual": pricing.get("annualStandingCharge"),
            "standing_charge_units": pricing.get("annualStandingChargeUnits"),
            "linked_agreements": self._agreements(),
        }

    @property
    def available(self) -> bool:
        return super().available and self._current_product() is not None


class OctopusGasStandingChargeSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing the annual gas standing charge."""

    _attr_translation_key = "gas_standing_charge"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:cash-clock"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_gas_standing_charge"

    @staticmethod
    def _to_float(value):
        if value is None:
            return None
        try:
            return float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return None

    @property
    def native_value(self) -> float | None:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return self._to_float(account_data.get("gas_annual_standing_charge"))

    @property
    def native_unit_of_measurement(self) -> str | None:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("gas_annual_standing_charge_units") or "€/anno"

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("gas_annual_standing_charge") is not None
        )


class OctopusEVChargeStatusSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor for Octopus Energy Italy device status."""

    _attr_translation_key = "ev_charge_status"
    _attr_icon = "mdi:ev-station"

    def __init__(self, account_number, coordinator) -> None:
        """Initialize the device status sensor."""
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_ev_charge_status"
        self._attributes = {}

        # Initialize attributes right after creation
        self._update_attributes()

    @property
    def native_value(self) -> str | None:
        """Return the current device status."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return "unknown"

        devices = account_data.get("devices", [])
        if not devices:
            return "unknown"

        device = devices[0]
        status = device.get("status", {})
        return _normalize_ev_status(status.get("currentState"))

    def _update_attributes(self) -> None:
        """Update the internal attributes dictionary."""
        default_attributes = {
            "account_number": self._account_number,
            "device_id": None,
            "device_name": None,
            "device_model": None,
            "battery_capacity_kwh": None,
            "status_current_state": "Unknown",
            "status_normalized": "unknown",
            "status_raw": None,
            "status_is_suspended": False,
            "preferences_mode": None,
            "preferences_unit": None,
            "preferences_target_type": None,
            "allow_grid_export": None,
            "schedules": None,
            "target_day_of_week": None,
            "target_time": None,
            "target_percentage": None,
            "boost_active": False,
            "boost_available": False,
            "last_synced_at": datetime.now(UTC).isoformat(),
        }

        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            self._attributes = default_attributes
            return

        devices = account_data.get("devices", [])
        if not devices:
            self._attributes = default_attributes
            return

        device = devices[0]
        preferences = device.get("preferences") or {}
        schedules = preferences.get("schedules") or []
        schedule = schedules[0] if schedules else None

        status = device.get("status", {})
        current_state = status.get("currentState", "")
        is_suspended = status.get("isSuspended", False)
        boost_charge_active, boost_charge_available = boost_flags(device)

        self._attributes = {
            "account_number": self._account_number,
            "device_id": device.get("id"),
            "device_name": device.get("name"),
            "device_model": device_model(device),
            "battery_capacity_kwh": device_battery_size_kwh(device),
            "status_current_state": current_state,
            "status_normalized": _normalize_ev_status(current_state),
            "status_raw": current_state or None,
            "status_is_suspended": is_suspended,
            "preferences_mode": preferences.get("mode"),
            "preferences_unit": preferences.get("unit"),
            "preferences_target_type": preferences.get("targetType"),
            "allow_grid_export": preferences.get("gridExport"),
            "schedules": preferences.get("schedules"),
            "target_day_of_week": schedule.get("dayOfWeek") if schedule else None,
            "target_time": schedule.get("time") if schedule else None,
            "target_percentage": schedule.get("max") if schedule else None,
            "boost_active": boost_charge_active,
            "boost_available": boost_charge_available,
            "last_synced_at": datetime.now(UTC).isoformat(),
        }

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._update_attributes()
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes for the sensor."""
        return self._attributes

    async def async_update(self) -> None:
        """Update the entity."""
        await super().async_update()
        self._update_attributes()

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("devices")
        )


class OctopusVehicleBatterySizeSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor reporting detected vehicle battery capacity."""

    _attr_translation_key = "vehicle_battery_size"
    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = None
    _attr_icon = "mdi:car-battery"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_vehicle_battery_size"

    @property
    def native_value(self):
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        return account_data.get("vehicle_battery_size_in_kwh")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        account_data = _get_account_data(self.coordinator, self._account_number)
        attributes: dict[str, Any] = {"account_number": self._account_number}
        if not account_data:
            return attributes

        devices = account_data.get("devices") or []
        for device in devices:
            if device_battery_size_kwh(device) is not None:
                attributes.update(
                    {
                        "device_id": device.get("id"),
                        "device_name": device.get("name"),
                        "vehicle_model": device_model(device),
                    }
                )
                break

        return attributes

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
            and account_data.get("vehicle_battery_size_in_kwh") is not None
        )


class OctopusEvNextDispatchStartSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing the start time of the next planned EV dispatch."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "ev_next_dispatch_start"
    _attr_icon = "mdi:lightning-bolt-circle"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_ev_next_dispatch_start"

    @property
    def native_value(self) -> datetime | None:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        start, _ = _effective_dispatch_window(account_data)
        return start

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return {}
        eff_start, eff_end = _effective_dispatch_window(account_data)
        dispatch = _find_next_dispatch(
            account_data.get("planned_dispatches") or [], eff_start
        )
        return {
            "end": eff_end.isoformat() if eff_end else None,
            "energy_kwh": (dispatch or {}).get("deltaKwh"),
            "type": (dispatch or {}).get("type"),
        }

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if (
            not self.coordinator
            or not self.coordinator.last_update_success
            or not account_data
        ):
            return False
        start, _ = _effective_dispatch_window(account_data)
        return start is not None


class OctopusEvNextDispatchEndSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing the end time of the next planned EV dispatch."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "ev_next_dispatch_end"
    _attr_icon = "mdi:lightning-bolt-outline"
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_ev_next_dispatch_end"

    @property
    def native_value(self) -> datetime | None:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return None
        _, end = _effective_dispatch_window(account_data)
        return end

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return {}
        eff_start, _eff_end = _effective_dispatch_window(account_data)
        dispatch = _find_next_dispatch(
            account_data.get("planned_dispatches") or [], eff_start
        )
        return {
            "start": eff_start.isoformat() if eff_start else None,
            "energy_kwh": (dispatch or {}).get("deltaKwh"),
            "type": (dispatch or {}).get("type"),
        }

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if (
            not self.coordinator
            or not self.coordinator.last_update_success
            or not account_data
        ):
            return False
        _, end = _effective_dispatch_window(account_data)
        return end is not None


class OctopusEvPlannedDispatchesSensor(OctopusCoordinatorEntity, SensorEntity):
    """Sensor exposing the count and details of all planned EV dispatches."""

    _attr_translation_key = "ev_planned_dispatches"
    _attr_icon = "mdi:calendar-clock"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_registry_enabled_default = True

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_ev_planned_dispatches"

    @property
    def native_value(self) -> int:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return 0
        return len(account_data.get("planned_dispatches") or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        account_data = _get_account_data(self.coordinator, self._account_number)
        if not account_data:
            return {}
        now = utcnow()
        current_start = account_data.get("current_start")
        current_end = account_data.get("current_end")
        dispatches = account_data.get("planned_dispatches") or []

        slots = []
        for d in sorted(dispatches, key=lambda x: x.get("start", "")):
            try:
                raw_start = d.get("start", "")
                raw_end = d.get("end", "")
                ds = as_utc(_parse_dt(raw_start)) if raw_start else None
                de = as_utc(_parse_dt(raw_end)) if raw_end else None
                is_active = bool(ds and de and ds <= now <= de)
            except (TypeError, ValueError, AttributeError):
                is_active = False
            slots.append(
                {
                    "start": d.get("start"),
                    "end": d.get("end"),
                    "energy_kwh": d.get("deltaKwh"),
                    "type": d.get("type"),
                    "is_active": is_active,
                }
            )

        return {
            "dispatches": slots,
            "current_start": current_start.isoformat() if current_start else None,
            "current_end": current_end.isoformat() if current_end else None,
        }

    @property
    def available(self) -> bool:
        account_data = _get_account_data(self.coordinator, self._account_number)
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and account_data is not None
        )


class OctopusPublicTariffSensor(OctopusPublicProductsEntity, SensorEntity):
    """Sensor representing a single public tariff."""

    _attr_entity_registry_enabled_default = True

    def __init__(
        self,
        coordinator,
        *,
        product_code: str,
        source: str,
        device_identifier: str,
        product_name: str | None,
    ) -> None:
        super().__init__(coordinator, device_identifier=device_identifier)
        self._product_code = product_code
        self._source = source
        icon = "mdi:lightning-bolt" if source == "electricity" else "mdi:fire"
        unit = "€/kWh" if source == "electricity" else "€/Smc"
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = unit
        slug = _slugify_product_name(product_name, product_code.lower())
        self._slug = slug
        self._attr_unique_id = f"octopus_{device_identifier}_{slug}"

    def _parse_decimal(self, value: Any) -> Decimal | None:
        if value is None:
            return None
        normalized = str(value).replace(",", ".")
        try:
            decimal_value = Decimal(normalized)
        except InvalidOperation:
            return None
        return decimal_value.quantize(Decimal("0.0001"))

    def _raw_product(self) -> dict[str, Any] | None:
        if not self.coordinator:
            return None
        available = [
            product
            for product in (self.coordinator.data or {}).get(self._source) or []
            if isinstance(product, dict)
        ]
        for product in available:
            if product.get("code") == self._product_code:
                return product
        # The code carries a version (e.g. ``...OCTOFIXv188``) that changes
        # whenever Octopus republishes the product with a new price: fall back
        # to the product name, which the unique_id is built from.
        for product in available:
            name = product.get("fullName") or product.get("displayName")
            code = str(product.get("code") or "")
            if _slugify_product_name(name, code.lower()) == self._slug:
                return product
        return None

    def _formatted_product(self) -> dict[str, Any] | None:
        product = self._raw_product()
        if not product:
            return None
        params = product.get("params") or {}
        return {
            "code": product.get("code"),
            "name": product.get("fullName")
            or product.get("displayName")
            or product.get("code"),
            "type": product.get("__typename"),
            "product_type": params.get("productType"),
            "description": product.get("description"),
            "terms_url": product.get("termsAndConditionsUrl"),
            "charge_f1": self._parse_decimal(params.get("consumptionCharge")),
            "charge_f2": self._parse_decimal(params.get("consumptionChargeF2")),
            "charge_f3": self._parse_decimal(params.get("consumptionChargeF3")),
            "standing_charge_annual": self._parse_decimal(
                params.get("annualStandingCharge")
            ),
        }

    @property
    def name(self) -> str | None:
        formatted = self._formatted_product()
        return formatted.get("name") if formatted else None

    def _charge_to_float(self, value: Decimal | None) -> float | None:
        if value is None:
            return None
        return float(value)

    @property
    def native_value(self) -> float | None:
        formatted = self._formatted_product()
        if not formatted:
            return None
        return self._charge_to_float(formatted.get("charge_f1"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        formatted = dict(self._formatted_product() or {})
        for key in ("charge_f1", "charge_f2", "charge_f3", "standing_charge_annual"):
            formatted[key] = self._charge_to_float(formatted.get(key))
        return formatted

    @property
    def available(self) -> bool:
        return super().available and self._formatted_product() is not None


class OctopusLastChargingSessionSensor(OctopusCoordinatorEntity, SensorEntity):
    """Energy added by the latest charging session of an EV or charger."""

    _attr_translation_key = "last_charging_session"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_icon = "mdi:ev-station"

    def __init__(self, account_number, coordinator, device_id: str) -> None:
        super().__init__(account_number, coordinator)
        self._device_id = device_id
        self._attr_unique_id = (
            f"octopus_{account_number}_{device_id}_last_charging_session"
        )

    def _session(self) -> dict[str, Any] | None:
        account_data = _get_account_data(self.coordinator, self._account_number) or {}
        for device in account_data.get("devices") or []:
            if device.get("id") == self._device_id:
                return device.get("lastChargingSession")
        return None

    @property
    def native_value(self) -> float | None:
        session = self._session()
        return session.get("energy_kwh") if session else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        session = self._session() or {}
        return {
            "device_id": self._device_id,
            "start": session.get("start"),
            "end": session.get("end"),
            "cost": session.get("cost"),
            "currency": session.get("currency"),
            "session_type": session.get("type"),
            "state_of_charge_change": session.get("soc_change"),
            "state_of_charge_final": session.get("soc_final"),
        }


def _last_updated_kinds(account_data: dict[str, Any]) -> list[str]:
    """Return the kinds of data an account reads, for the diagnostic sensors."""
    kinds = ["account", "bills"]
    if account_data.get("electricity_pod") or account_data.get("gas_pdr"):
        kinds.append("readings")
    if any(
        device.get("deviceType") in ("ELECTRIC_VEHICLES", "CHARGE_POINTS")
        for device in account_data.get("devices") or []
    ):
        kinds.append("charging_sessions")
    return kinds


_LAST_UPDATED_ICONS = {
    "account": "mdi:account-clock",
    "bills": "mdi:receipt-clock",
    "readings": "mdi:counter",
    "charging_sessions": "mdi:ev-station",
}


class OctopusLastUpdatedSensor(OctopusCoordinatorEntity, SensorEntity):
    """When a kind of data was last read successfully (diagnostic)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, account_number, coordinator, kind: str) -> None:
        super().__init__(account_number, coordinator)
        self._kind = kind
        self._attr_icon = _LAST_UPDATED_ICONS.get(kind, "mdi:clock-check-outline")
        self._attr_translation_key = f"{kind}_last_updated"
        self._attr_unique_id = f"octopus_{account_number}_{kind}_last_updated"

    @property
    def native_value(self) -> datetime | None:
        account_data = _get_account_data(self.coordinator, self._account_number) or {}
        return (account_data.get("last_updated") or {}).get(self._kind)


class OctopusOfferComparisonSensor(OctopusCoordinatorEntity, SensorEntity):
    """Saving of the cheapest public fixed-price offer on the real consumption.

    The state is the current product's cost minus the cheapest offer's over
    the same period (positive: an offer is cheaper). Only the energy price
    and the fixed fee count: the other bill items are the same for every
    offer.
    """

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"
    _attr_icon = "mdi:scale-balance"
    _unrecorded_attributes = frozenset({"offers"})

    def __init__(
        self, account_number, coordinator, public_products_coordinator, commodity: str
    ) -> None:
        super().__init__(account_number, coordinator)
        self._public = public_products_coordinator
        self._commodity = commodity
        self._attr_translation_key = f"{commodity}_offer_comparison"
        self._attr_unique_id = f"octopus_{account_number}_{commodity}_offer_comparison"

    def _comparison(self) -> dict[str, Any] | None:
        account_data = _get_account_data(self.coordinator, self._account_number) or {}
        if self._commodity == "electricity":
            usage = electricity_usage(account_data.get("electricity_daily") or [])
            current = account_data.get("current_electricity_product")
        else:
            gas = (account_data.get("bills") or {}).get("gas") or {}
            usage = gas_usage(gas.get("monthly") or [])
            current = account_data.get("current_gas_product")
        offers = (self._public.data or {}).get(self._commodity) or []
        return compare_offers(usage, current, offers)

    @property
    def native_value(self) -> float | None:
        comparison = self._comparison()
        if not comparison or not comparison["offers"]:
            return None
        return comparison["offers"][0]["saving"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        comparison = self._comparison()
        if not comparison:
            return {}
        usage = comparison["usage"]
        account_data = _get_account_data(self.coordinator, self._account_number) or {}
        current = account_data.get(f"current_{self._commodity}_product") or {}
        cheapest = comparison["offers"][0] if comparison["offers"] else {}
        attributes = {
            "period_start": usage["period_start"],
            "period_end": usage["period_end"],
            "period_days": usage["days"],
            "consumption": usage["total"],
            "current_offer": current.get("name") or current.get("displayName"),
            "current_cost": comparison["current_cost"],
            "cheapest_offer": cheapest.get("name"),
            "cheapest_cost": cheapest.get("cost"),
            "offers": comparison["offers"],
        }
        if self._commodity == "electricity":
            for band, kwh in usage["bands"].items():
                attributes[f"consumption_{band.lower()}"] = kwh
        return attributes


class OctopusBilledPeriodSensor(OctopusCoordinatorEntity, SensorEntity):
    """Billed cost of the year to date or of the last 12 billed months.

    The attributes compare it with the same months of the year before.
    """

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"

    def __init__(
        self, account_number, coordinator, commodity: str, period: str
    ) -> None:
        super().__init__(account_number, coordinator)
        self._commodity = commodity
        self._period = period
        self._attr_icon = (
            "mdi:calendar-start" if period == YEAR_TO_DATE else "mdi:calendar-range"
        )
        self._attr_translation_key = f"{commodity}_cost_{period}"
        self._attr_unique_id = f"octopus_{account_number}_{commodity}_cost_{period}"

    def _comparison(self) -> dict[str, Any] | None:
        supply = _bill_supply(self.coordinator, self._account_number, self._commodity)
        if not supply:
            return None
        return period_comparison(
            supply.get("monthly") or [], self._period, dt_util.now().date()
        )

    @property
    def native_value(self) -> float | None:
        comparison = self._comparison()
        if comparison is None:
            # Nothing billed yet this year: nothing spent so far.
            return 0.0 if self._period == YEAR_TO_DATE else None
        return comparison["cost"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        comparison = self._comparison() or {}
        return {key: value for key, value in comparison.items() if key != "cost"}


def _bill_supply(coordinator, account_number, commodity) -> dict[str, Any] | None:
    account_data = _get_account_data(coordinator, account_number) or {}
    return (account_data.get("bills") or {}).get(commodity)


_BILL_ATTRIBUTES = (
    "number",
    "issued_date",
    "period_start",
    "period_end",
    "due_date",
    "amount_remaining",
    "charges",
    "credits",
    "vat",
    "consumption",
    "unit",
    "energy_cost",
    "fixed_cost",
    "unit_price",
)
_RECENT_BILL_ATTRIBUTES = (
    "number",
    "issued_date",
    "period_start",
    "period_end",
    "amount",
    "amount_remaining",
    "due_date",
    "consumption",
    "unit",
)


class OctopusLastBillSensor(OctopusCoordinatorEntity, SensorEntity):
    """Amount of the latest bill of a supply, with its details as attributes."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "€"
    _attr_icon = "mdi:receipt-text"
    _unrecorded_attributes = frozenset({"recent_bills", "pdf_url"})

    def __init__(self, account_number, coordinator, commodity: str) -> None:
        super().__init__(account_number, coordinator)
        self._commodity = commodity
        self._attr_translation_key = f"{commodity}_last_bill"
        self._attr_unique_id = f"octopus_{account_number}_{commodity}_last_bill"
        # (bill ID, signed at, signed path) of the PDF link
        # bill ID -> (signed at, signed path) of its PDF link
        self._pdf_links: dict[str, tuple[datetime, str]] = {}

    def _latest(self) -> dict[str, Any] | None:
        supply = _bill_supply(self.coordinator, self._account_number, self._commodity)
        return (supply or {}).get("latest")

    def _pdf_url(self, bill: dict[str, Any]) -> str | None:
        """Return a signed link to the bill PDF, renewed well before it expires.

        The state is written every 30 seconds: signing a new link each time
        would change the attribute at every update.
        """
        if not bill.get("has_pdf") or self.hass is None:
            return None
        now = utcnow()
        cached = self._pdf_links.get(bill["id"])
        if cached and now - cached[0] < BILL_PDF_RENEW:
            return cached[1]
        path = signed_bill_pdf_path(
            self.hass,
            self.coordinator.config_entry.entry_id,
            self._account_number,
            bill["id"],
        )
        self._pdf_links[bill["id"]] = (now, path)
        return path

    @property
    def native_value(self) -> float | None:
        bill = self._latest()
        return bill.get("amount") if bill else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bill = self._latest() or {}
        supply = (
            _bill_supply(self.coordinator, self._account_number, self._commodity) or {}
        )
        attributes = {key: bill.get(key) for key in _BILL_ATTRIBUTES}
        attributes["pdf_url"] = self._pdf_url(bill)
        recent = supply.get("recent") or []
        attributes["recent_bills"] = [
            {
                **{key: item.get(key) for key in _RECENT_BILL_ATTRIBUTES},
                "pdf_url": self._pdf_url(item),
            }
            for item in recent
        ]
        # Forget the links of bills no longer listed.
        listed = {item["id"] for item in recent} | {bill.get("id")}
        for bill_id in set(self._pdf_links) - listed:
            del self._pdf_links[bill_id]
        return attributes


class OctopusAmountToPaySensor(OctopusCoordinatorEntity, SensorEntity):
    """What is left to pay on the bills of a supply, with the next due date."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "€"
    _attr_icon = "mdi:cash-clock"

    def __init__(self, account_number, coordinator, commodity: str) -> None:
        super().__init__(account_number, coordinator)
        self._commodity = commodity
        self._attr_translation_key = f"{commodity}_amount_to_pay"
        self._attr_unique_id = f"octopus_{account_number}_{commodity}_amount_to_pay"

    @property
    def native_value(self) -> float | None:
        supply = _bill_supply(self.coordinator, self._account_number, self._commodity)
        return (supply or {}).get("amount_to_pay")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        supply = (
            _bill_supply(self.coordinator, self._account_number, self._commodity) or {}
        )
        return {
            "due_date": supply.get("due_date"),
            "unpaid_bills": supply.get("unpaid_bills") or [],
        }
