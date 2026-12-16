# Octopus Energy Italy Integration — Technical Notes

## Architecture Overview

### API References

- Official documentation: [Octopus Energy Italy developer portal](https://developer.oeit-kraken.energy/)
- GraphQL endpoint: `https://api.oeit-kraken.energy/v1/graphql/` — accessed via a small in-tree `aiohttp`-based client (`_GraphQLClient` in `octopus_energy_it.py`); the integration declares no external `requirements` in `manifest.json`. Each config entry gets a dedicated `aiohttp` session, created in `async_setup_entry` with `async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())` (the config flow validates the credentials on one of the same kind): Home Assistant's shared session kept Kraken's AWS load-balancer stickiness cookies (`AWSALB`, `AWSALBTG`), which pinned the client to one backend and caused 403s until a restart. The public-tariffs coordinator still scrapes the website with the shared session. The client applies a 30 s timeout and retries once on transport errors; a plain HTTP 4xx other than 429 is not retried, and a refused login waits `LOGIN_BLOCKED_COOLDOWN` (5 minutes) before the next attempt
- Schema: `tests/fixtures/oeit_graphql_schema.json` (refresh with `uv run --with graphql-core scripts/update-graphql-schema`). `tests/test_graphql_schema.py` validates every query and mutation against it and fails on deprecated fields, except those listed in `_ALLOWED_DEPRECATED`. Kraken hides `email`/`password` of `ObtainJSONWebTokenInput` from introspection, although the API accepts them

### Key Files

| File | Role |
|------|------|
| `octopus_energy_it.py` | GraphQL API client — authentication, token refresh, all API calls |
| `queries.py` | The GraphQL documents the client sends (validated against the schema by `tests/test_graphql_schema.py`) |
| `cache.py` | `TimedCache`: values fresh for a time and kept past it for when a refresh fails |
| `memory.py` | `EntryMemory`: what an entry remembers across restarts (register of each statistic, bills announced) |
| `__init__.py` | Integration setup and unload, `CONFIG_SCHEMA`, service registration in `async_setup` |
| `coordinator.py` | `OctopusEnergyITDataUpdateCoordinator`, shared public-tariffs coordinator, `OctopusEnergyITRuntimeData` |
| `services.py` | Service actions (device preferences, boost, gas reading, bill PDF) |
| `bills.py` | Pure processing of the raw bills into per-supply data (latest bill, amount to pay, monthly billed usage) |
| `bill_pdf.py` | HTTP view behind the signed `pdf_url` link: redirects to a valid Octopus PDF URL |
| `event.py` | `new_bill` event entity |
| `dashboard.py` | Serves `frontend/octopus-energy-it-bills.js` and has the frontend load it |
| `frontend/octopus-energy-it-bills.js` | The bills dashboard strategy `custom:octopus-energy-it-bills`, run in the browser |
| `entity.py` | Base entity classes (`OctopusCoordinatorEntity`, `OctopusPublicProductsEntity`), mixins (`OctopusDeviceScheduleMixin`, `OctopusPendingStateMixin`) and the device helpers (`find_device`, …) |
| `config_flow.py` | User credential validation and config flow |
| `sensor.py` | Prices, balances, meter readings, dispatch info, public tariffs |
| `switch.py` | Device suspension + boost charge switches |
| `binary_sensor.py` | Active dispatch window detection |
| `number.py` | SmartFlex charge target percentage (10–100%) |
| `select.py` | SmartFlex ready-by time selector |
| `const.py` | Domain, update intervals, token constants, debug flags |
| `util.py` | Shared parsers: `to_float`, `parse_utc` |

### Data Flow

```
ConfigEntry (email + password)
    → OctopusEnergyITDataUpdateCoordinator (coordinator.py), for each account:
        → OctopusEnergyIT.fetch_account_bundle (octopus_energy_it.py): the raw bundle
        → process_api_data(bundle, account_number, now) (data_processor.py): the account data
    → All platforms (sensor, switch, binary_sensor, number, select)
```

The client fetches, caches and hands over what Kraken returned: `fetch_account_bundle` gives `account` (agreements flattened to plain lists), `devices` (with their charging sessions), `dispatches` (device id → planned dispatches), `bills`, `electricity_measurements`, `electricity_daily`, `gas_readings` and `fetched_at`. It only looks at the account to know which POD and PDR to request the readings for.

`data_processor.py` is the one module that shapes the account data, and it is pure: no network, no clock, the bundle is not changed. `process_api_data` is synchronous and takes the current time; `product_entries` (one entry per agreement), `planned_dispatches`, `dispatch_plan` and `product_valid_at` live next to it. Electricity and gas go through the same functions (`first_supply_point`, `_supply_data`, `_current_product_data`), keyed by the commodity. Its tests use plain dicts; `tests/test_account_pipeline.py` runs a whole account from raw GraphQL responses and compares the result with `tests/fixtures/account_data_snapshot.json`, which is also what the diagnostics download contains.

### Requests and caches in the client

Requests go through three layers in `octopus_energy_it.py`:

- `_execute_graphql` is the transport and authentication seam: token, one retry on a network error, one retry after `KT-CT-1124`. It returns the raw answer, or None. Below it, `_GraphQLClient._post` follows no redirect (the body can hold the credentials or the refresh token) and reads an answer up to `MAX_ANSWER_BYTES` with `util.read_capped`: both cases are transport errors. Login and token refresh use it directly, and tests patch it.
- `_request(query, variables)` returns the `data` of the answer or raises: `OctopusEnergyITConnectionError` when there is no answer, `OctopusEnergyITRequestError` (with the Kraken `code` and the `errors`) when the answer carries errors. `_request_partial` returns `(data, errors)` for the four readers that accept data that came with errors (accounts list, account query, bills, bill PDF). An answer with neither data nor errors counts as no answer. `_mutate(query, variables, field)` returns the object of a mutation or raises.
- Each fetch method is "variables in, parsed nodes out" and decides its own fallback:

| Reader | When the request fails |
|--------|------------------------|
| `fetch_all_data` | the last known account, devices and dispatches (`_last_known`) for `ACCOUNT_OUTAGE_GRACE` (5 min) after the last answer, then None (the coordinator skips the account); never while the credentials are rejected. A failed `devices` field keeps the last devices; without an account in the answer the cached one is used |
| `fetch_flex_planned_dispatches` | the last plan of the device (rate limit of 5 requests a minute) |
| `fetch_bills` | the cached bills, asked again after `READINGS_REFRESH` (30 min) and not a whole `BILLS_REFRESH` (after `RETRY_AFTER_FAILURE` while no bill was read yet); a single malformed bill (null node plus an error) does not lose the others |
| `fetch_charging_sessions` | the cached sessions, asked again after `RETRY_AFTER_FAILURE` (5 min) |
| `fetch_electricity_daily` | the days already read; an incomplete first history gives no days (the statistics would skip the missing part for good) and is read again after `RETRY_AFTER_FAILURE` |
| readings (`fetch_electricity_measurements`, `fetch_gas_meter_readings`) | the cached readings (an empty list if none), asked again after `RETRY_AFTER_FAILURE`; a supply without readings (an empty list of edges, not a null field) is an answer like any other, cached `READINGS_REFRESH`; a gas self-reading that was accepted makes the readings due at once |
| mutations (`set_device_preferences`, `change_device_suspension`, `update_boost_charge`) | log the Kraken message (and code, or the boost refusal reasons) and return False/None; the entity or service raises the translated error |
| `submit_gas_self_reading`, `fetch_bill_attachment` | the typed error reaches the service, which maps the code to a translated message |

The account, readings, daily consumption, charging sessions, bills and bill PDF links are kept in a `TimedCache` each (`cache.py`): `fresh(key)` while the value is younger than the cache's time, `last(key)` whatever its age, `keep_for(key, seconds)` to set when a failed refresh is tried again, also for a key that has no value yet, and `due(key)` to know whether it is time to ask. None of these readers repeats a failed or empty request at every 30-second poll (a failed full account query still is: `fetch_all_data` above). The planned dispatches are throttled instead (`_dispatches_requested_at`, by the per-minute budget, also after a failure) and the devices have no time limit (`_last_devices`). Sizes that an answer decides have a limit: `MAX_DEVICES` devices per account, with the per-device state (dispatches, request times, charging sessions) dropped when no account names the device any more (`_known_devices`, `TimedCache.forget_all_but`); `MAX_PLANNED_DISPATCHES` per device; `MAX_DISPATCHES` entries in the dispatch history (when full, nothing new is recorded until old entries are dropped), which ignores and drops a dispatch ending more than `MAX_AHEAD` from now; `MAX_SESSION` for a charging session spread over its hours (a longer one is booked on its last week); `MAX_SERIES` statistic cursors and `MAX_LOST_DEVICES` lost-connection times.

### Coordinator Data Structure

```python
coordinator.data = {
    "account_number": {
        # raw
        "account": {...},  # with its ledgers and properties
        "devices": [...],
        "planned_dispatches": [...],
        "products": [...],
        "gas_products": [...],
        # derived
        "electricity_balance": 0.0,
        "gas_balance": 0.0,
        "electricity_pod": "...",
        "gas_pdr": "...",
        "electricity_supply_point": {...},
        "gas_supply_point": {...},
        "current_electricity_product": {...},
        "current_gas_product": {...},
        "electricity_contract_start": "...",
        "gas_contract_end": "...",
        "electricity_last_reading": {...},
        "electricity_readings": [...],
        "gas_last_reading": {...},
        "gas_readings": [...],
        "electricity_daily": [...],
        "current_start": datetime,
        "current_end": datetime,
        "next_start": datetime,
        "next_end": datetime,
        "dispatch_window": {
            "start": datetime,
            "end": datetime,
            "energy_kwh": ...,
            "type": ...,
        },
        "dispatch_slots": [
            {
                "start": "...",
                "end": "...",
                "energy_kwh": ...,
                "type": ...,
                "is_active": bool,
            }
        ],
        "bills": {"electricity": {...}, "gas": {...}},
        "last_updated": {
            "account": datetime,
            "readings": ...,
            "bills": ...,
            "charging_sessions": ...,
        },
        # … and one flat key per sensor value, see process_api_data
    }
}
```

The full list of keys is whatever `process_api_data` (`data_processor.py`) sets; the diagnostics download shows them all for a real account.

All top-level keys use **snake_case**. A planned dispatch is `{"start", "end", "deltaKwh", "type", "meta": {"deviceId"}}`; a product entry has `code`, `name`, `displayName`, `description`, `validFrom`, `validTo`, `agreementId`, `termsAndConditionsUrl`, `params` and `pricing` (electricity also `productType` and `isTimeOfUse`).

---

## Implementation Details

### Coordinator Access

All platforms must use this pattern:

```python
runtime = entry.runtime_data  # OctopusEnergyITRuntimeData
coordinator = runtime.coordinator
api = runtime.api
```

Never create per-platform coordinators or separate GraphQL clients. The coordinator and API client are single shared instances stored in `entry.runtime_data`. `hass.data[DOMAIN]` only keeps what all config entries share: the public-tariffs coordinator, its cache and retry handle, and `public_owner` (the entry that owns the single public-tariffs device).

Service actions are registered once in `async_setup` (`services.py`) and resolve the target device across all loaded entries, so they work with several Octopus logins.

Authentication failures raise `ConfigEntryAuthFailed` (setup or coordinator), which starts the reauth flow; network failures during setup raise `ConfigEntryNotReady`.

### Token Management

The `TokenManager` class in `octopus_energy_it.py` handles the full token lifecycle:

- Automatic refresh when less than 5 minutes remain before expiry
- Fallback to a fixed 50-minute interval if the token is not a decodable JWT
- Tokens are stored **in memory only** — never persisted to disk or config entry
- Never call `_get_graphql_client()` directly from platform code — always use the public API methods (e.g. `api.update_boost_charge()`) which handle automatic token refresh

### Accounts and login

`_async_account_numbers` (`__init__.py`) asks for the accounts of the login at every setup and adds the new ones after those stored in the entry, up to `MAX_ACCOUNTS`. The stored ones are never dropped at setup and keep their order (the device of one that the login no longer names can be deleted by the user: `async_remove_config_entry_device` asks the login again, takes the account out of the entry and reloads it; an answer without accounts, or no answer, removes nothing): the first account carries the public tariff sensors, and the first one with a smart device the two per-login numbers (their `unique_id` holds its number). A number that does not look like one is ignored. `login()` tries the refresh token, then the password. A refresh that Kraken rate limits (`KT-CT-1199`) keeps the token and does not send the password; a login attempt without an answer, or rate limited, gives up at once instead of retrying inside the login lock. All three wait `LOGIN_RETRY_WAIT` before the next login; a plain HTTP 4xx waits `LOGIN_BLOCKED_COOLDOWN`. Only another error code of the login is retried with backoff, up to `LOGIN_RETRIES`.

### Register statistics

`StatisticsImporter.async_import` books the consumption between two cumulative readings on the local day of the earlier one (`period_rows`): electricity (`electricity_consumption`, and `electricity_cost` until the daily data has written it once) and gas. The series continues from the last reading it used, not from a day: `Cursor.value` is that reading's register, read back after a restart from the `state` of the last row, and `Cursor.read_at` its time while Home Assistant runs. So a pair that starts on the day of the last row adds to that row (the only row ever written again), and what the register gained while the readings were not polled (only the latest 10 are read) is booked on the day of the last reading used, or after a restart, when that day is not known, on the day after the last row. After a restart the reading is found among the polled ones by its value. A gain above `MAX_DAILY` for each day between two readings is not booked (a wrong reading would otherwise be the base of the next difference, and a statistic cannot be taken back); `readings_to_points` leaves out a reading that is not a finite number or is dated in the future. The cost series stores the cost as its state: after a restart it takes the register of the consumption series when both stopped on the same day, else it continues from the day after its last row, as every series did before. The electricity series follows the register of the latest reading (`electricity_register_series`); when that changes between two imports nothing is booked across the change. The register of the last row written is kept in the entry memory (below), so a change while Home Assistant was off is seen too; a series written before that memory existed has none: its first import takes the register as unchanged and remembers it. The cost series does not take the consumption series' reading when that series' register has just changed.

### Entry memory

`EntryMemory` (`memory.py`) is one `Store` per entry (`octopus_energy_it.<entry id>.memory`) for small facts Home Assistant keeps nowhere else, in a section per owner: `registers` (statistic id to the register of its last row, written by `StatisticsImporter.async_import` together with the rows), `daily_costs` (the cost statistics written from the daily consumption, see below) and `bills` (account number to the ids of the bills the new-bill event has announced). It is loaded in `async_setup_entry` before the first refresh, saved `SAVE_DELAY` after a change, at once when the entry is unloaded, as the dispatch history is (a save left waiting would write the file again after its removal, and a reload would not read it) and deleted with the entry. A section holds at most `MAX_KEYS` keys. The new-bill event entity fires for every bill whose id is not remembered; an entity without a memory yet starts, once, from the issue date of its last event (restored with its state).

### Charging statistics

`StatisticsImporter.async_import_charging` (`statistics.py`) books each device's finished sessions as hourly external statistics: smart kWh, boost kWh and, for single-rate tariffs, the estimated saving (smart kWh × energy price × discount). A session's energy is spread over the hours it lasted; a session counts as new when its last hour is after the stored cursor, and any share falling on an already stored hour moves to the next free one. The discount (%) is kept in the entry options (`CONF_SMART_CHARGING_DISCOUNT`, default 30) and set by a `number` entity; there is no update listener, so changing it does not reload the entry.

### Daily consumption per band

`fetch_electricity_daily` reads `measurements` with `DAY_INTERVAL` (one node per local day, `metaData.statistics` holding F1/F2/F3 kWh that add up to `value`). The first successful call per run reads the whole history in pages of 366 days (an empty one is read whole again); later calls only the last 14 days, merged by `startAt` (days are published about two days late and can be corrected). `StatisticsImporter.async_import_daily` writes one daily series per band and the `electricity_cost` series: each day's band kWh × the band price of the product valid at the day's start (`band_prices`; a single-rate product prices every band the same). Indexed products (`productType` containing `VARIABLE`) are skipped: their `consumptionCharge` is the spread over PUN. Without daily data the cost falls back to register readings × the flat price, until the daily data has written the series once. A row made from readings holds the cost of every day until the next reading, so the first time the daily data has a cost the series is computed again whole from the stored rows (`_daily_rows(whole=True)`; a stored day without a price keeps its cost, so a row of several days on such a day still overlaps the priced days after it) and, once the recorder gives back the rows written (it only queues them, and drops the queue if Home Assistant stops too early), its statistic id is kept in the entry memory (`daily_costs`). From then on the fallback is not used: a history that cannot be read after a restart is waited for. The daily series are the only ones whose latest rows are written again: the importer keeps (`_tails`) the `(start, sum)` of the rows of the last `DAILY_REWRITE` (15 days; read once from the recorder with `statistics_during_period` after a restart) and `rewritten_rows` computes them again from the days Octopus gives now. The first row of that tail is the fixed point; from the first row that differs, or is new (a day published late), every row to the end is written, since each later `sum` depends on it. A stored row whose day has no amount any more keeps what it added. After that, rows older than the tail are never touched. A day that cannot be a statistic (not on the hour, before 2000, in the future) or an amount that is not a finite number is left out.

### Offer comparison

`tariff_comparison.py` (pure) re-prices usage with the public offers: electricity from `electricity_daily` (latest 365 days, per band), gas from the billed `monthly` series (latest 12 months, as Smc). Cost = Σ band kWh × band price (a missing F2/F3 price falls back to F1) + annual standing charge × days / 365. Offers with `productType` containing `VARIABLE` are skipped. `OctopusOfferComparisonSensor` is an account-coordinator entity that also reads `runtime.public_products_coordinator.data`; it does not listen to that coordinator, the 30 s account updates refresh it.

### Dispatch plan and current product

`data_processor.dispatch_plan(dispatches, now)` is the only place that decides which planned dispatch is in progress and which comes next. `process_api_data` stores its result at every coordinator update (every 30 s); the dispatching binary sensor (`current_start` set), the next-dispatch sensors (`dispatch_window`: the dispatch in progress, else the next one) and the planned-dispatches sensor (`dispatch_slots`) only read it. Entity states are written at the end of the same update, so a state follows the plan by the rest of that update (statistics import, other accounts). A state written between two updates (`async_set_updated_data` after a preference change) shows the plan of the last update: at most one poll old.

`data_processor.product_valid_at(products, moment)` is the only "product valid at a time" rule (`validFrom` inclusive, `validTo` exclusive, latest start wins). The current tariff uses it with now, the cost statistics (`statistics.band_prices`) with each day's start.

### Dispatch history

`flexPlannedDispatches` returns only dispatches still planned. `DispatchHistory` (`dispatch_history.py`) keeps them per entry in a `Store` (`.storage/octopus_energy_it.<entry_id>.dispatches`), keyed by device and start; end, energy and type follow the latest plan, `first_seen`/`last_seen` record when a dispatch was in the plan. Dispatches older than 7 days (by end) are pruned. The coordinator records the whole plan (`planned_dispatches(bundle["dispatches"])`); `process_api_data` leaves out the dispatches shorter than the `min_dispatch_minutes` option, so every dispatch sensor sees the filtered plan. Saves are delayed 60 s and happen only on real changes (`last_seen` alone does not trigger one, so it is approximate across restarts). `async_remove_entry` deletes the file.

### Bills

`fetch_bills` reads `account.bills` (newest first); `bills.process_bills` groups them by supply (from the consumption unit, else the `KE-`/`KG-` number prefix). Italian bills are `PeriodBasedDocumentType`, one per supply and month. A bill's `amount` is charges minus credits; `amount_remaining`/`due_date` come from `documentDebtPosition`. A re-billed month appears as a `BillCredit` (`REVERSED_ACCOUNT_CHARGE`) plus a new `BillCharge` for the old period on a later bill: the bill's own consumption only counts charges inside its period, and the monthly series keeps the most recently posted charge per month. `TELEVISION_FEE*` charges are not energy. `StatisticsImporter.async_import_bills` rewrites the monthly billed series whole, only when its rows changed. `bills.period_comparison` (year to date by today's year; last 12 months ending with the latest billed month) pairs each month with the same month a year before and computes the % changes on pairs only; `unit_price` is Σ`energy_cost` / Σ`consumption` (net `usageCost`, so VAT and fixed fee excluded). The `_previous_year` series are the monthly rows moved forward a year and cut at the current month, so no future statistics are written.

The PDF URL (`attachments.temporaryUrl`; the bill-level `temporaryUrl` is deprecated) expires after about an hour, so the last-bill sensor exposes `pdf_url`, a path to `OctopusBillPdfView` signed with `async_sign_path` for 24 h and re-signed every 12 h (not at every state write, which would change the attribute every 30 s). The view looks the bill up in the coordinator data and redirects to the URL that `fetch_bill_attachment` returns. The client passes on only an https URL with a host (`util.web_url`) and reuses its answer for `BILL_PDF_REUSE` (10 min), a link only when it is valid for 20 min more: the signed path needs no login, so a GET must not always become a Kraken request. The `get_bill_pdf` action reads the same cache, so its link can have 10 to 60 minutes left (`expires_at` says how long). `recent_bills` and `pdf_url` are unrecorded attributes.

### Bills dashboard strategy

The bills dashboard is a dashboard strategy (`ll-strategy-dashboard-octopus-energy-it-bills`): plain JavaScript in `frontend/octopus-energy-it-bills.js`, without a build step or a dependency, that returns a dashboard of standard cards. `dashboard.async_register_dashboard` (called once from `async_setup`) registers the file as a static path and adds it with `frontend.add_extra_js_url`, so no dashboard resource is needed; the URL carries a digest of the content, so a browser never keeps an older module. The file is public like every frontend module and holds no account data; like any module added this way, its URL in the login page tells an unauthenticated visitor that the integration is installed and which build of the module it has.

`billsDashboard(config, hass)` is pure. It finds the bill sensors in `hass.entities` by platform and translation key (never by entity ID, which depends on the language and on renames), groups them by device, and takes the account number from the device identifier; the statistic IDs follow `statistics._object_id` (`objectId` in the module). A supply needs its last-bill sensor; the amount-to-pay and spending sensors are optional and their cards are left out without them. One `sections` view per account, a column per supply. The texts are Italian or, for any other language, English, both in the module (`TEXT`): the Home Assistant translation files do not reach a strategy. Every entity ID, and every text placed inside a Jinja string literal, goes through `quoted`; the other texts are constants placed in the Markdown around the Jinja code.

The module registers itself in `window.customStrategies`, which lists it in the "new dashboard" dialog from Home Assistant 2026.5 (with the name in the language of the page, since `hass` does not exist yet at load time); before that it works from YAML. `noEditor` is set, so the edit button of the dashboard goes straight to "Take control". `tests/js/` tests the generated configuration with `node --test`; `tests/test_dashboard.py` runs those tests when `node` is installed, tests the registration, and checks that the translation keys, periods and statistics the module names exist on the Python side. The JavaScript tests also check every attribute the templates read against the sensor snapshot (`tests/fixtures/account_sensors_snapshot.json`), and load the module once with stand-ins for the browser globals to test the element and the dialog entry. They do not render the Jinja templates: after a change to them, render the cards in the dev stack, in strict mode as the frontend does (`render_template` over the websocket with `strict: true`; `/api/template` is not strict and hides the error).

The Markdown card renders in strict mode, where reading a missing attribute is an error. A bill sensor without data (just after a start, or a supply without bills yet) has none of its attributes, so every condition in the templates asks with `a.get('name')`, and "paid" is shown only when the amount-to-pay state is a number.

### Localization and Entities

All entities expose `_attr_translation_key`. Translation files are at `translations/it.json` and `translations/en.json`. The helper functions `_normalize_supply_status` and `_normalize_ev_status` convert raw Kraken backend states into human-readable slugs.

### Account sensors

Coordinator entities read their account through `OctopusCoordinatorEntity.account` (None while the coordinator has no data for it). In `sensor.py` the sensors that show one value of the account derive from `_AccountSensor`, which owns:

- the `unique_id`: `octopus_<account>_<_suffix>`, the suffix written literally in each class (some are irregular: `electricity_contract_expiry_days` reads the key `electricity_contract_days_until_expiry`);
- the state: `_value(account)`, called only with account data that is not empty; by default the account key `_required`;
- one availability rule: the last update succeeded, the account is in the coordinator data and `_has_data(account)` holds. By default that means the key `_required` has a value; with `_needs_value` it means the sensor has a state (prices, reading dates, dispatch window); the balances are available with any account data and show 0 for a ledger the account does not have.

Electricity and gas share one class per kind of sensor (`_BalanceSensor`, `_StandingChargeSensor`, `_ContractDateSensor`, `_ContractExpiryDaysSensor`, `_MeterStatusSensor`, `_ProductInfoSensor`, `_LastReadingDateSensor`, `_ReadingSensor`); the public classes only set the class-level `_attr_*`, the suffix and the keys they read. The bill, offer-comparison, last-charging-session and "last updated" sensors derive from `OctopusCoordinatorEntity` directly: they stay available (with an unknown state) when their data is missing.

`tests/test_sensor_pin.py` pins the state, availability, attributes, class attributes and `unique_id` of every account sensor, and the list of sensors the platform creates, against `tests/fixtures/account_sensors_snapshot.json`: over the test account, the same account damaged one key at a time, no data, a failed update and values that must be parsed.

### Switch: Unique ID and Availability

Switch entities include `<device_id>` in their `unique_id` to correctly support multiple devices (e.g. two EVs) on the same account:

- `{DOMAIN}_{account_number}_{device_id}_ev_charge_smart_control`
- `{DOMAIN}_{account_number}_{device_id}_boost_charge`

The boost switch is only created for devices with `deviceType` in `["ELECTRIC_VEHICLES", "CHARGE_POINTS"]`, and is only available when the device is `LIVE` with `SMART_CONTROL_CAPABLE`, a `BOOST` state, or currently `BOOST_CHARGING`.

### Device lookup and optimistic switch state

`entity.find_device(coordinator, account_number, device_id)` is the only "device X of account Y" lookup: the switches, the number, the select, the last-charging-session sensor and the service actions use it. It returns `None` for a missing account, a missing or malformed device list and a device that left the account.

Both switches (smart control, boost) share `OctopusPendingStateMixin`: after a command the switch shows the requested state until the device data confirms it or `PENDING_STATE_TIMEOUT` (5 minutes) passes; a refused command clears it at once and raises a translated error. The service actions walk the loaded entries through `services._loaded_runtimes`.

### Device Schedule Mixin (number.py, select.py)

Shared logic for accessing and updating a SmartFlex device schedule lives in `OctopusDeviceScheduleMixin` (`entity.py`). It provides:

- `_current_device()` — retrieves the device dict from the coordinator
- `_current_schedule()` — first schedule entry from the `preferences` dict
- `_schedule_setting()` — schedule limits from `preferenceSetting`
- `_current_target_percentage()` / `_current_target_time()` — current values
- `_update_local_schedule()` — updates local coordinator data after a mutation, keeping the UI consistent between polls

Do not duplicate this logic in `number.py` or `select.py`.

### Public Tariffs and Retry

The scraper in `tariff_scraper.py` (driven by the coordinator in `coordinator.py`) reads `https://octopusenergy.it/le-nostre-tariffe` every hour, extracting `__NEXT_DATA__` JSON and PLACET offers from the HTML.

The page is parsed on the event loop, so everything read from it is bounded: the body up to `MAX_PAGE_BYTES` (3 MB, read in chunks; a larger page counts as a failed read), a PLACET block up to `MAX_BLOCK_CHARS`, the product list up to `MAX_PRODUCTS`, and the patterns have bounded repeats. Keep a new pattern bounded (`_TAG`, `_VALUE`) and find labels with a plain search, not with `label.*?`.

The retry mechanism uses `hass.async_call_later()` (a reliable one-shot timer). **Do not** modify `coordinator.update_interval` at runtime — the change has no effect on the coordinator's already-scheduled polling.

When scraping fails:
1. If a cache exists, it is returned with a warning — sensors retain their previous value
2. A retry is scheduled after 5 minutes (`PUBLIC_PRODUCTS_RETRY_DELAY = 300`)
3. On the next successful retry, the cache is updated and the retry cancelled

`public_products_retry_unsub` is cancelled in `async_unload_entry` to prevent orphaned callbacks.

A single public device exists per HA instance (tracked via `hass.data[DOMAIN]["public_owner"]`), regardless of how many config entries are loaded.

### Main Coordinator Error Handling

When all accounts fail to fetch data, the coordinator raises `UpdateFailed` (rather than returning stale data with a green status). This sets `last_update_success=False` and surfaces the repair in the HA UI.

```python
if not all_accounts_data:
    raise UpdateFailed("Failed to fetch data for any account")
```

Accounts that fail individually are logged but do not block the fetch for other accounts.

---

## Debug Flags (const.py)

Set temporarily during debugging:

```python
LOG_API_RESPONSES = True  # logs full GraphQL responses
LOG_TOKEN_RESPONSES = True  # logs login and token refresh operations
```

Debug logging via `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.octopus_energy_it: debug
    custom_components.octopus_energy_it.octopus_energy_it: debug
    custom_components.octopus_energy_it.switch: debug
```

---

## Tests

### Structure

Tests live in `tests/` and do not require a real Home Assistant installation — all HA dependencies are stubbed in `tests/conftest.py`.

`conftest.py` holds the Home Assistant stubs and the shared `make_coordinator` builder. There is one test module per integration module (`test_api_client.py`, `test_coordinator.py`, `test_data_processor.py`, `test_sensor.py`, `test_switch.py`, `test_select.py`, `test_bills.py`, `test_statistics.py`, …), plus:

- `test_regressions_*.py`: one test per defect found, each docstring describing the defect before the fix;
- `test_graphql_schema.py`: every query and mutation validated against the saved Kraken schema;
- `test_api_budget.py`: the polling cost and rate-limit budget;
- `test_entity_icons.py`, `test_sensor_classes.py`: checks over every entity class;
- `test_dashboard.py` and `tests/js/`: the bills dashboard strategy (the JavaScript tests need `node`, and are skipped without it);
- `test_account_pipeline.py`, `test_sensor_pin.py`: snapshots of the whole account data and of what every account sensor reports (regenerate with `UPDATE_SNAPSHOT=1` after a deliberate change and review the diff).

### Running Tests

```bash
pip install -r requirements_test.txt
python -m pytest tests/
python -m pytest tests/ -v                   # verbose
python -m pytest tests/test_sensor.py -v    # single file
```

### Stub Infrastructure

`conftest.py` installs stubs into `sys.modules` before any integration module is imported; it is the only place that does, and test modules import from `homeassistant` and the integration directly. The `homeassistant.util.dt` stubs raise where Home Assistant raises (`parse_datetime(None)`, `as_utc(None)`) and read a naive datetime as local time (Europe/Rome). The critical pattern:

```python
# custom_components must be registered as a package (with __path__)
# otherwise sub-imports fail with "not a package"
_oeit = types.ModuleType("custom_components.octopus_energy_it")
_oeit.__path__ = [_oeit_path]
_oeit.__package__ = "custom_components.octopus_energy_it"
sys.modules["custom_components.octopus_energy_it"] = _oeit
```

`const.py` has no HA dependencies and is loaded directly from disk — no stub is required for it.

### Critical Coverage Areas

Tests explicitly cover:

1. **Switch unique_id correctness** — two devices of the same type produce distinct IDs
2. **Dispatch window logic** — `dispatch_plan()` with active, future, past and unreadable dispatches
3. **Meter reading rounding** — 3 decimal places for `electricity_last_daily_reading` and `electricity_last_reading`
4. **Public tariff retry** — cache fallback, retry scheduling, cancellation on success
5. **Token management** — JWT decode, fixed-interval fallback, expiry, validity

---

## Security

- Tokens are stored **in memory only**, never persisted
- Email and password are read from the config entry and never logged; a failed login is logged by its Kraken code, not by its message
- Account numbers, PODs, PDRs and bill numbers reach the log only through `util.mask` (last 4 characters), and the coordinator name holds the masked account number; whole API objects are logged by type or field names
- `submit_gas_reading` and `get_bill_pdf` act on the contract and are registered with `async_register_admin_service`: a user calls them only as an administrator, an automation always can. The charger actions stay open to every user, who can already change the charger through its entities. The signed `pdf_url` attribute of the bill sensors is still readable by every user who can see the entity: restricting it is the owner's decision
- A text of an API answer shown by the frontend is not trusted: a repair placeholder (device name, account number) goes through `util.plain_text` (one line, 40 characters, Markdown punctuation escaped), and a link (`terms_url`, the bill PDF redirect) through `util.web_url`
- All API communication uses HTTPS (official Kraken endpoint)

---

## Breaking Changes

When an entity `unique_id` is changed, document it in `CHANGELOG.md` with instructions for removing orphaned entities from the HA Entity Registry. Do not add migration entries for backwards compatibility — prefer an explicit breaking change with clear user instructions.

---

## Polling and API budget

Kraken limits every account user in two ways (live values from `rateLimitInfo`, also shown in the diagnostics download):

- **Points allowance per hour**: 50,000 by default, scaled with the number of supply points (200,000 measured on an account with electricity and gas).
- **Per-field limits**, shared with the Octopus app because they apply to the same login, for example `flexPlannedDispatches` 5/min, `Property.measurements` 20/min, `completedDispatches` 300/h, `obtainKrakenToken` 3/min.

The integration polls at two speeds:

| Data | Refresh | Where |
|---|---|---|
| SmartFlex devices (status, preferences, capabilities) | every 30 s (`UPDATE_INTERVAL`) | `DEVICES_QUERY` |
| Planned dispatches | every 30 s, max 4 requests/min in total across all accounts of the login (`DISPATCH_REQUESTS_PER_MINUTE`) | `fetch_flex_planned_dispatches(min_interval=...)` |
| Account, balances, tariffs, contracts | every 15 min (`ACCOUNT_REFRESH`), cached otherwise | `COMPREHENSIVE_QUERY` |
| Electricity and gas readings | cached 30 min (`READINGS_REFRESH`) | `fetch_electricity_measurements`, `fetch_gas_meter_readings` |
| Bills (last bill and amount-to-pay sensors, new-bill event, billed statistics) | cached 6 h (`BILLS_REFRESH`), whole history in pages of 20; on an error the cached bills are kept and retried after 30 min | `fetch_bills` |
| Daily consumption per band (F1/F2/F3 and cost statistics) | cached 30 min (`READINGS_REFRESH`): the last 14 days; the first fetch per run reads the whole history in pages of 366 days | `fetch_electricity_daily` |
| Charging sessions (last session sensor, charging statistics) | cached 15 min: the latest `CHARGING_SESSION_RECENT` (10); the first fetch per device and run reads the whole history in pages of 50 (max 10) | `fetch_charging_sessions` |

If the full query fails, the last account data is reused; if planned dispatches are rate-limited, the last plan is kept.

---

## Kraken quirks

- **Charging sessions**: `chargingSessions(before:, after:)` take a **DateTime**, not a cursor; page back with `before: <start of the oldest session>`. `cost` is `null` and `stateOfChargeChange` is unreliable (often `null`, sometimes negative) on Italian accounts, and smart sessions are split at the ready-by time.

- **Bills**: `openingBalance`/`closingBalance` on `PeriodBasedDocumentType` can fail with `KT-CT-7899` and null the whole bill, so they are not requested. `account.overdueBalance` fails the same way on Italian accounts, and `billingOptions.nextBillingDate` is null.
- **Measurements**: `measurements` with `DAY_INTERVAL` returns daily kWh split by band (`metaData.statistics[].label` F1/F2/F3); `HOUR_INTERVAL`, `FIFTEEN_MIN_INTERVAL` and `RAW_INTERVAL` answer `KT-CT-4710` "Unsupported aggregation interval".
- **Boost end time**: `updateBoostCharge` refuses an `endTime` that is not on :00 or :30, so `round_up_to_half_hour` rounds it up (`octopus_energy_it.py`).
- **Rate-limited dispatches**: past 5 `flexPlannedDispatches` requests per minute Kraken answers `KT-CT-1199`; the integration caps itself at 4/min and keeps the last plan (see "Polling and API budget").

## Dev stack

`scripts/dev-bootstrap` sets the core config to IT / it / Europe/Rome / EUR. Without it entity names come out in English and HA raises a country repair.
