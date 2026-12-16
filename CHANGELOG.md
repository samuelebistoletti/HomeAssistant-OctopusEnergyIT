# Changelog

## [Unreleased]

## [1.4.0b4] - 2026-12-16

> Beta: install it from HACS with "Show beta versions" enabled. Feedback welcome in the issues before the final 1.4.0.

> Upgrading from 1.4.0b3: no entity ID changes and no statistics repairs. The `<account>_electricity_cost` statistic is written again whole, once (see "Fixed").

### Fixed
- The `<account>_electricity_cost` statistic no longer counts some days twice when it passes from the meter readings to the daily consumption, which happened with readings some days apart (#83). At the first start after the update the statistic is written again whole, once, from the daily consumption: it now starts with the supply, each day has the price of the offer valid on that day, and days counted twice by an earlier version are corrected. Days without a price (an indexed tariff) keep the cost they had; if that cost came from a reading that covers several days, the days after a change to a fixed offer can still overlap it. A correction made by hand to this statistic is lost.
- A first answer of Octopus without any day of consumption no longer leaves the daily statistics with the last 14 days only: the whole history is read again (#83).

## [1.4.0b3] - 2026-12-15

> Beta: install it from HACS with "Show beta versions" enabled. Feedback welcome in the issues before the final 1.4.0.

> Upgrading from 1.4.0b2: no entity ID changes and no statistics repairs. After the restart, reload the browser page (or restart the companion app) so that the new dashboard is loaded.

### Added
- The **bills dashboard** now comes with the integration, as a dashboard strategy (#84). On Home Assistant 2026.5 or later, add it from **Settings → Dashboards → Add dashboard**, under the community dashboards (*Octopus Energy Italy: bollette*); on older versions, create an empty dashboard and set its configuration to `strategy: {type: custom:octopus-energy-it-bills}`. It finds accounts and supplies by itself, so there is no entity ID to edit, and it follows the updates of the integration. With several accounts each one gets its own view (`account: A-1234ABCD` keeps one). Texts are in Italian, in English with any other Home Assistant language. If the dashboard is not listed right after the update, reload the browser page. While a bill sensor has no data yet (just after a restart, or a supply without bills) its cards say so, where the example file showed a template error, and "paid" is shown only when the amount to pay is known.

### Changed
- The example file `docs/dashboard-bollette.yaml` is gone, replaced by the dashboard above. A dashboard already made from that file keeps working. To edit the new one, press its edit (pencil) button and confirm *Take control*: it becomes a normal dashboard that no longer follows the updates.
- The integration now also depends on Home Assistant's `frontend` component, to load the dashboard.

## [1.4.0b2] - 2026-12-14

> Beta: install it from HACS with "Show beta versions" enabled. Feedback welcome in the issues before the final 1.4.0.

> Upgrading from 1.4.0b1: no entity ID changes and no statistics repairs. To check after the update: the entities of a smart device now end with the device name; the `last_synced_at` attribute of the EV charging status sensor is gone; the **last electricity reading date** moves to the day of the last reading; `submit_gas_reading` and `get_bill_pdf` are for administrators (see "Changed" and "Fixed").

### Added
- Bills, read from Octopus every 6 hours, for each supply (electricity, gas) that has any:
  - **Last electricity/gas bill** sensor: the amount of the latest bill, with its number, dates, period, due date, amount still to pay, charges, credits, VAT, consumption, energy and fixed costs, average price per unit and the latest 12 bills as attributes. The `pdf_url` attribute opens the bill PDF: a link signed by Home Assistant, valid for 24 hours, that also works without logging in.
  - **Electricity/Gas amount to pay** sensor: what is left to pay on the bills, with the nearest due date. Unlike the balance, it does not count consumption already charged but not billed yet (see #38).
  - **New bill** event entity, fired when Octopus issues a bill, for notification automations. Bills issued while Home Assistant was off fire after the restart, and each bill fires once (#80).
  - Monthly **billed consumption and cost** statistics for the whole bill history (`<account>_electricity_billed_cost`, `_gas_billed_cost`, and the matching `_billed_consumption`). They give the real cost of gas and of time-of-use tariffs, and are rewritten when Octopus re-bills a month.
  - New action `octopus_energy_it.get_bill_pdf`: returns a temporary link to the PDF of the latest bill, or of a given bill number.
  - Each of the latest 12 bills in the `recent_bills` attribute has its own `pdf_url`.
  - Example dashboard with only standard cards: `docs/dashboard-bollette.yaml`. A summary of what is left to pay, then for each supply the latest bill with its status and PDF, the spending compared with the year before, monthly billed cost and consumption charts, and the latest 12 bills with their status and PDFs. Amounts and dates in Italian format. In a Markdown card the PDF link must be an HTML link with `target="_blank"`: Home Assistant opens a plain Markdown link to its own address inside the dashboard.
- Daily electricity consumption per time band, imported as statistics `<account>_electricity_consumption_f1`, `_f2`, `_f3` for the whole supply history (#41). Octopus publishes each day about two days later; finer intervals are not available in Italy.
- The `<account>_electricity_cost` statistic is now computed from the daily consumption per band, each band at the price of the offer valid on that day: it now works for time-of-use (F1/F2/F3) tariffs too, and stays right after a change of offer (#41). Older days already in the statistic are not rewritten (only the last 15, see "Fixed"); a new installation imports the whole history.
- **Electricity/Gas offer saving** sensors: your real consumption (electricity per band over the last 365 days, gas billed over the last 12 months) re-priced with every public fixed-price offer and with your own. The state is what the cheapest offer would have saved (negative: yours is already the cheapest); the ranking is in the attributes. Only the energy price and the fixed fee are compared, since the rest of the bill is the same for every offer; indexed offers are left out (#42).
- **Electricity/Gas cost this year** and **last 12 months** sensors, from the bills, compared with the same months of the year before (change in cost and consumption, average variable unit price), counting only months billed in both years (`compared_cost`, `compared_consumption` and `compared_unit_price` give this year's totals over those months). New `<account>_<electricity|gas>_billed_cost_previous_year` and `_billed_consumption_previous_year` statistics put each billed month next to the same month of the year before in a monthly chart; the example dashboard uses them (#44).
- Planned dispatches are now kept for 7 days, and the new action `octopus_energy_it.get_dispatch_history` returns the dispatches and charging sessions of a device in a time range or at a given moment ("why was the car charging at 03:00?") (#43).
- **Minimum dispatch duration** number (minutes, default 0): shorter planned dispatches are ignored by the dispatching binary sensor and the dispatch sensors; the history still keeps them (#43).
- Diagnostic sensors **Account data updated**, **Meter readings updated**, **Bills updated** and **Charging sessions updated** (the last only with an EV or charger): when each kind of data was last read successfully, each with its own icon. Disabled by default (#40).
- The electricity meter status sensor has a new `distributor_phone_number` attribute: the phone number of the local grid operator, for outages (#40).
- The device of an account that is no longer in your Octopus login (a closed contract) can be deleted from its device page; before, only removing the whole integration cleared it. If that account was the one with the smart device, the **smart charging discount** and **minimum dispatch duration** numbers are created again under the next account with one, with new entity IDs and the same values (#77).
- The integration now depends on Home Assistant's `http` component (always loaded) to serve the bill PDF link.

### Fixed
- A day of consumption that Octopus corrects or publishes late now reaches the `<account>_electricity_consumption_f1`, `_f2`, `_f3` and `<account>_electricity_cost` statistics: the last 15 days are written again when they change (also when the price of the offer valid on those days changes). Before, a day kept the first value it was imported with, and a day published after a later one was never imported (#53).
- The electricity and gas consumption statistics made from the meter readings (`<account>_electricity_consumption`, `<account>_gas_consumption`) no longer lose consumption: after Home Assistant was off for some days, or when Octopus published several readings at once, what the meter counted in between was never added; and with two readings on one day, the consumption after the second one was skipped. The statistics now continue from the last reading they used, and so does `<account>_electricity_cost` when it is made from the readings. What was lost before the update is not recovered; the first update can add what the old version skipped after the last row. A reading far above the one before (more than 2000 kWh or 1000 m³ a day) is not counted (#52). When the meter starts reporting another register nothing is counted between the two, also if that happened while Home Assistant was off (#75).
- Meter readings, daily consumption, bills and charging sessions that Octopus answers with an error, or that a supply does not have, are no longer asked again every 30 seconds: a failed request is tried again after 5 minutes (30 for bills already read once), and a supply without readings is asked every 30 minutes like any other. When a refresh of the readings fails, the readings already known are kept instead of leaving the sensors without a value (#74).
- A device name or a terms link sent by Octopus is shown as plain text and as a web address only: it can no longer put a link, an image or a script address in a repair or in the `terms_url` attribute (#71).
- A wrong answer from Octopus (a huge list of devices or planned charges, a charging session years long) can no longer slow Home Assistant down or fill its memory (#70).
- The connection to Octopus no longer follows redirects, which could have sent the login details to another address, and gives up an answer larger than 10 MB (#69).
- The bill PDF link opens only a secure (https) address, and a link opened several times in a few minutes no longer asks Octopus for the PDF each time (#68).
- The diagnostics download no longer contains the Kraken identifiers of the account, its properties, devices and contracts, the names given to the devices, or the link to the contract terms (#67).
- Log lines no longer show the account number, the POD or the PDR in full: only their last 4 characters. A failed login no longer logs anything Octopus might quote from the credentials. The bug report form and the README now say what to remove from a log before posting it (#66).
- The public tariff page is now read and parsed within fixed limits (size, number of offers, parsing time), so that a broken or altered page cannot slow Home Assistant down (#65).
- A smart device that Octopus returns without a status, or a ledger without a readable type, no longer stops every sensor of the integration from loading (#64).
- The "smart device needs to be reconnected" repair no longer stays open on devices that work (#37). It was raised whenever Kraken reported `reAuthenticationState.isEligible`, which only says that the device *supports* re-authentication. The repair now follows the device state: it is raised when authentication failed, when the connection has been lost for over an hour (a short loss often fixes itself), or when the device was unlinked (`PENDING_RETIREMENT`, `RETIRED`). The text says whether to reconnect the device in the Octopus app or to remove it and add it again. A repair opened by mistake closes at the next update.
- No electricity cost statistic or estimated smart charging saving for indexed tariffs (Octopus Flex, PLACET variable) (#41). Their price in the API is only the spread over the wholesale price (PUN), so the cost came out far too low. Rows already written stay: to remove them, use **Developer tools → Statistics** and adjust or delete `<account>_electricity_cost`.
- Smart charging commands no longer report success when Kraken did not apply them (#39). When Kraken answered with an empty result and no error, changing the charging preferences counted as saved, and suspending smart charging or starting a boost ended in an unexpected error. All of them now fail with the usual error message.
- Contract start sensors showed the day before the real start: Kraken sends the date as a UTC instant (midnight in Italy is 22:00 or 23:00 UTC of the day before). The contract and last-reading date sensors now use the local day. The contract end sensors keep showing the last valid day.
- Public tariffs, PLACET offers: the F2/F3 price of **PLACET Variabile Luce** was a copy of the F1 price, its document link was missing, and the **PLACET gas** offers were never read. After the update two new public tariff sensors appear (PLACET Fissa Gas, PLACET Variabile Gas) and both take part in the gas offer comparison where applicable.
- The **smart control switch** now shows an error when Octopus refuses the change, like the boost switch, the charge target and the ready-by time already did. Before, the switch went back to its previous state without a message, and an automation carried on as if it had worked.
- The **ready-by time** select was empty (state unknown, every choice refused) for a device without schedule settings; it now offers the default 04:00–17:00 window, as the charge target number and the `set_device_preferences` action do. The action's error for an unreadable time now names the device's own window.
- A failed smart devices request (for example a rate limit) no longer makes the device entities and the planned dispatches disappear for one update: the last known devices are kept.
- Planned dispatch requests: the limit of 4 a minute is now shared by all the accounts of a login (Kraken counts per user), and a device whose dispatches keep failing is no longer requested at every update.
- Two requests answered "token expired" at the same time no longer cause two logins.
- The repair of a smart device is cleared when the device leaves the account (for example after "remove it and add it again"), and all device repairs are cleared when the integration is unloaded.
- With two Octopus logins, reloading the one that owns the public tariffs no longer leaves the public tariff sensors unavailable until a restart.
- Setup, reauthentication and reconfiguration now say "cannot connect" when the account request fails, instead of "no accounts found".
- A charging session that ended in the same hour as the previous one was left out of the smart/boost charging statistics.
- The next planned dispatch is now the earliest one also when Kraken answers with different UTC offsets.
- A timestamp Octopus sends in a form Home Assistant cannot read no longer breaks the update: an unreadable contract end left the whole account without data, an unreadable day lost the daily consumption history, and an unreadable dispatch time made the intelligent dispatching sensor fail.

- One failed request to Octopus no longer makes every entity unavailable for that update: the last known account, devices and planned charges are kept for up to 5 minutes after the last answer; a longer outage shows as before (#55).
- An account added to your Octopus login after the integration was set up (a second contract, a house move) is now found at the next restart or reload of the integration and added after the ones already there; before, only removing and adding the integration again showed it. An account that left the login stays, as before (#55).
- With Octopus unreachable, a login no longer blocks the start of the integration and every command for several minutes: it gives up after one attempt and is tried again a minute later. A rate limit on the renewal of the session no longer sends the password again (#55), and a login that Octopus rate limits is tried again a minute later instead of five times in a row (#76).
- While the Octopus website is down at start, the public tariffs are asked again every 5 minutes, not every 30 seconds (#55).
- The setup, reauthentication and reconfiguration forms use a connection without cookies, like the integration itself (see 1.3.x, #22) (#55).
- The **gas price** sensor no longer shows 0 €/m³ when Octopus gives no price for your gas product: it is unavailable, and it is not created if the price is missing when Home Assistant starts (#78).
- The **last electricity reading date** sensor shows the day of the last reading. It showed the day of the reading before it, and nothing with a single reading; its state changes by one reading at the update (#79).
- A gas bill whose consumption is in `cubicMetres` is recognised as gas whatever its number (#55).

### Changed
- The switches, the charge target number, the ready-by select and the last charging session sensor of a smart device now end with the device name, for example "EV smart control (Tesla Model 3)": with an EV and a charger on one account they had the same names. The entity IDs of existing entities do not change, and a name you set yourself is kept; on a new installation the entity IDs end with the device name too (#55).
- The `energy_kwh` attribute of the dispatch sensors (next dispatch, planned dispatches) and of `get_dispatch_history` is now a number, not text (`-29.43` instead of `"-29.43"`; Octopus sends it negative). A template that converted it with `| float` keeps working. Dispatches already in the history are converted when Home Assistant starts (#55).
- The actions `octopus_energy_it.submit_gas_reading` and `octopus_energy_it.get_bill_pdf` are for administrators: a Home Assistant user who is not an administrator can no longer send a gas reading on the contract or get a bill link by calling them. Automations work as before, and so do scripts started by an automation or by an administrator; a script started by another user is refused. A gas reading above 99,999,999 m³ is refused (#72).
- The EV charging status sensor no longer has the `last_synced_at` attribute. It changed at every update (every 30 seconds) and made the recorder store a new attribute set each time, about 3 MB a day; the **Account data updated** diagnostic sensor gives the same information. Update any template that read it.
- The `terms_url` attribute of the product and public tariff sensors is no longer recorded in the history: the link is signed anew at every read and expires, so each update stored a new, useless copy. The attribute itself is unchanged.

## [1.4.0b1] - 2026-11-27

> Beta: install it from HACS with "Show beta versions" enabled. Feedback welcome in the issues before the final 1.4.0.

> Before upgrading: this release requires **Home Assistant 2025.11.0** or later, and removes the `status_connection_state` attribute of the EV charging status sensor (see "Removed").

### Added
- Charging session history as energy statistics (#36): for each EV or charger, the kWh of smart charges and of "Ricarica adesso" (boost) charges are imported as external statistics, spread over the hours each session lasted, from the day the device was linked. They match the app's *Analisi di ricarica* screen and can be shown with a *Statistics graph* card. See the README section "Statistiche per la Dashboard Energia".
- Estimated Intelligent Octopus saving statistic: smart kWh × the current energy price × the discount, for single-rate tariffs. The discount is not in the Kraken API, so a new **Intelligent Octopus discount** number entity (default 30 %, created only for accounts with an EV or charger) sets it; a change applies to the saving booked from then on. It is an estimate: Octopus applies the discount to the energy component only and bills the lower of the device and meter kWh.

### Changed
- Minimum Home Assistant version raised to 2025.11.0 (was 2025.4.0): the energy statistics import added in 1.3.0 uses the `unit_class` statistics metadata field, which exists only from Home Assistant 2025.11.
- Charging sessions: the latest 10 are read every 15 minutes (was only the last one), and the whole history once per device after each Home Assistant start, to fill the new statistics.
- Migrated off Kraken API fields deprecated in November 2026: the device lifecycle status `status.current` (removal from 2027-05-17) and the ledger `balance` (removal from 2027-12-01, now read from `balanceDetails`). Without this, the main data query would start failing once Kraken removes them. Balances and boost availability are unchanged.

### Removed
- The `status_connection_state` attribute of the EV charging status sensor: it carried the deprecated device lifecycle status (`LIVE`, `ONBOARDING`…). Use `status_current_state`, which is more detailed, and update any template or automation that read it.

## [1.3.0] - 2026-11-26

> Upgrading from the 1.3.0b1 beta: this release also fixes the beta's `403 Forbidden` errors that lasted until Home Assistant was restarted (the shared HTTP session kept the load-balancer cookies Kraken sets, pinning the integration to one backend).

### Added
- Energy dashboard statistics with the real reading dates: electricity consumption (kWh), electricity cost (EUR, single-rate tariffs only) and gas consumption (m³) are imported as external statistics, booked on the day the energy was used instead of the day Home Assistant polled the API. See the README section "Statistiche per la Dashboard Energia". (Fixes #19, #21; based on the idea in #20, thanks @riccardorossi92)
- Reauthentication: when Octopus rejects the stored password (for example after a password change), Home Assistant now shows a "Reauthentication required" prompt and asks only for the new password, instead of the integration silently failing to load.
- The same Octopus login can no longer be added twice.
- New action `octopus_energy_it.submit_gas_reading`: sends a gas meter self-reading (whole m³, optional date) to Octopus. Readings lower than the last registered one are rejected before sending, and Octopus answers such as "reading not needed" are shown as translated errors.
- New action `octopus_energy_it.boost_charge`: starts a boost charge that can stop at a target state of charge (`target_percentage`) or at a given time (`end_time`). The boost switch keeps working as before.
- New sensor **Last charging session** for each EV or charger: energy added (kWh), with start, end, session type (smart/boost), state of charge change and, when Kraken provides it, cost as attributes. Refreshed every 15 minutes to keep API usage low.
- Repair issue when the link between Octopus and a smart device (car or charger) has expired and must be renewed in the Octopus app; it clears itself once reconnected.
- Diagnostics download (Settings → Devices & services → Octopus Energy Italy → ⋮ → Download diagnostics) with credentials, tokens, account numbers, POD/PDR and addresses redacted. It includes the latest raw electricity register readings, so please attach it to bug reports about readings.

### Changed
- Faster smart-charging updates with two-speed polling: the car/charger status and the planned charges are refreshed every 30 seconds (was 1 minute), while account, balances, tariffs and contracts are refreshed every 15 minutes and meter readings every 30 minutes, as they change rarely. Planned-charge requests stay below the Kraken limit of 5 per minute (shared with the Octopus app) whatever the number of devices, and the unused completed-dispatches data is no longer requested. The diagnostics now include the per-field Kraken rate limits next to the hourly points allowance.
- The `device_provider` attribute is removed from the EV charging status and vehicle battery sensors: Kraken deprecated the `provider` field (removal from 2027-04-15) and the integration now relies on device capabilities instead. Update any template or automation that read it.
- The public tariffs device name is translated ("Tariffe pubbliche Octopus Energy" in Italian) instead of a fixed English name.
- Smart-device entities follow the device capabilities reported by Kraken: the smart-control switch, the boost switch and the charge target/ready-by entities are only created when the device supports suspension, boost or preference updates (devices without capability data keep the previous behaviour).
- The ready-by time is validated against the window of the device (for example 04:00–11:00 on some chargers) instead of a fixed 04:00–17:00, in the entities and in the `set_device_preferences` action.
- Access tokens are renewed with the Kraken refresh token, so the password is sent to the API only for the first login or when the refresh token is rejected.
- Setup now distinguishes a rejected login (reauthentication prompt) from a network problem (Home Assistant retries the setup automatically) instead of failing permanently in both cases.
- The integration options dialog has been removed: it only duplicated **Reconfigure**, which remains the place to change the email or password.
- The contract "days until expiry" sensors are now duration sensors in days (`d`) with `state_class: measurement` (previously a custom `days` unit with `state_class: total`), and the vehicle battery capacity sensor uses the `energy_storage` device class. After the update Home Assistant shows two one-time repairs for each contract sensor: "the unit has changed" (`days` → `d`) and "the mean type has changed" (`total` → `measurement`), whose only fix is deleting the old statistics. The old statistics of these sensors hold no useful history, so it is safe to delete them, which resolves both repairs.
- Migrated off Kraken API fields that are deprecated or past their announced removal date: the vehicle battery size and model now come from `vehicleBatterySize`, `make` and `model` instead of `vehicleVariant`, and completed dispatches no longer request `startDt`, `endDt` and `deltaKwh`. Without this, the main data query could start failing for accounts with an electric vehicle as soon as Kraken removes the old fields.
- The bundled GraphQL schema is no longer shipped inside the integration (it was never used at runtime and added 2.3 MB to every install); it now lives in `tests/fixtures/` and a test validates every query against it.

### Fixed
- The boost charge was reported as not available (`boost_available: false`) while a smart charge was in progress, although Octopus accepts a boost in that state. Availability now follows the Kraken rules: device live, not suspended and in a smart-control or boosting state. Boost refusals log the reasons returned by Kraken.
- `boost_charge` with `end_time`: Octopus only accepts end times on the hour or half hour; the time is now rounded up to the next :00/:30 instead of being refused.
- When Kraken rate-limits the planned dispatches (at most 5 requests a minute), the last known plan is kept instead of briefly reporting that no charge is planned.
- With more than one Octopus login configured, the `octopus_energy_it.set_device_preferences` action only reached the devices of the last login loaded. The action is now registered once and finds the device in any loaded entry; errors (unknown device, time outside 04:00–17:00, rejected update) are reported with translated messages.
- The integration could not be added: the config flow failed with `No module named 'python_graphql_client'` when Home Assistant was unable to install the external `python-graphql-client` package. That abandoned dependency (last released in 2021) has been removed entirely and replaced with a small in-tree GraphQL client built on `aiohttp`, which ships with Home Assistant core and therefore can never fail to install. `manifest.json` now declares no external `requirements`. (Fixes #23, #27; thanks @frabert)
- Intermittent `Timeout while contacting DNS servers` errors and failed update cycles. The GraphQL client now keeps one HTTP session per entry (without cookies, as the API is token-based) instead of opening a new connection (with a fresh DNS lookup and TLS handshake) for every request, applies a 30-second timeout per request, and retries once after a transient network error before failing the update. (Fixes #22, #25)
- Public tariff sensors became unavailable until a restart whenever Octopus republished a product with a new price: the product code carries a version (for example `...OCTOFIXv188`) and the sensor only looked for the code it was created with. It now follows the new version of the same product.
- When the API refused the connection, the integration retried the login 5 times at every 30-second update (thousands of logins in a few hours). A login refused with a plain HTTP error (for example `403`) is no longer retried at once: the next attempt comes after 5 minutes. A refused refresh token is kept instead of being discarded.
- During an outage the electricity price, the current tariff sensors and the last charging session kept showing their last value as if it were current. They now become unavailable when an update fails, like the other account sensors.

## [1.2.5] - 2026-06-26

### Changed
- Replaced the fabricated "Fallback Electricity Tariff" (a hardcoded, made-up 0.30 EUR/kWh product) with a proper Home Assistant repair issue. When an account has no active electricity product — e.g. during onboarding or while transitioning from another supplier, before Octopus has registered an active tariff — the integration no longer invents fake pricing data. Instead it raises a non-fixable `no_electricity_tariff` repair issue (Settings → System → Repairs) that clears itself automatically once a real tariff is registered. The electricity price/product sensors correctly report as unavailable in the meantime instead of showing fictitious values.
- The related log entry ("No electricity products for account ...") is now emitted at `INFO` level instead of `WARNING`, since this is an expected, handled condition rather than an error; it previously showed up as a recurring warning on every coordinator refresh. (Fixes #15)

## [1.2.3] - 2026-03-18

### Changed
- Extracted public tariff HTML scraping logic into a dedicated `tariff_scraper.py` module, separated from the coordinator.
- Extracted `process_api_data` into a dedicated `data_processor.py` module, making it testable in isolation. `__init__.py` reduced from ~1170 to ~290 lines.
- ISO8601 date comparisons for contract expiry now use `as_utc(parse_datetime(...))` instead of `datetime.fromisoformat(...)`, consistent with the rest of the codebase.
- `HomeAssistantError` and `ServiceValidationError` imports moved to module level in `__init__.py` (were inside function body).
- SmartFlex dispatch fetches for multiple devices now run in parallel with `asyncio.gather(return_exceptions=True)`.
- Verbose debug logging removed from the `binary_sensor.is_on` hot path; summary moved to `_handle_coordinator_update`.
- Hardcoded Italian error strings in `number.py` and `select.py` replaced with translation keys.
- `BoostChargeSwitch` `device_id` and `device_name` attributes made private (`_device_id`, `_device_name`).
- Removed unused `_update_attributes()` method from `OctopusSwitch`.
- Removed double-trigger `async_set_updated_data` + `async_request_refresh` (optimistic update is unnecessary when a full refresh follows immediately).
- Dynamic `__import__` replaced with a static module-level import of `utcnow`.

### Fixed
- `asyncio.TimeoutError` was not caught in `tariff_scraper.py`: a timeout would crash the coordinator. Now handled correctly.
- `round(target_percentage)` in `handle_set_device_preferences` was not guarded against `None`, raising `TypeError` when the service was called without the field. Added explicit check with `ServiceValidationError`.
- Removed two redundant token-retry blocks in `octopus_energy_it.py` (duplicated logic already covered by `_execute_graphql`).
- ISO8601 date comparison for contract expiry now correctly handles all offset forms (including `Z`).
- Reconfiguration fallback in `config_flow.py` was silently picking the first entry; logic corrected.

### Added
- `exceptions` block added to `strings.json` / `translations/en.json` / `translations/it.json` with 3 new validation error keys.
- JWT token comment added in `octopus_energy_it.py`; token masking tightened (first 8 characters only).

### Tests
- Test suite expanded from 194 to 272 tests (+78).
- New `tests/test_data_processor.py` (42 tests): full coverage of `_select_current_product` and `process_api_data` (ledgers, supply points, dispatches, fallback tariffs, contract expiry, devices, electricity readings, available products).
- `tests/test_switch.py` +35 tests: `OctopusSwitch.available`, `is_on` (pending/timeout), `turn_on/off`, `_handle_coordinator_update`; `BoostChargeSwitch.is_on` (pending/timeout), `turn_on/off`.
- `tests/test_binary_sensor.py` +6 tests: `available` property (all branches).

## [1.2.2] - 2026-03-12

### Changed
- Updated `actions/checkout` from v4 to v6 across all CI workflows to eliminate the Node.js 20 deprecation warning (Node.js 24 becomes mandatory on GitHub Actions from June 2, 2026).

## [1.2.1] - 2026-03-10

### Added
- CI/CD security pipeline: SAST con bandit (soglia medium), audit dipendenze con pip-audit, secret scanning con gitleaks e analisi CodeQL con query pack `security-extended` — tutti eseguiti su ogni push/PR e settimanalmente.
- La release è ora bloccata se i test o la security scan falliscono (`needs: [test, security]`).

## [1.2.0] - 2026-03-10

### Fixed
- Public tariff sensors no longer stay in **Unknown** after a temporary site outage. The retry logic now uses `hass.async_call_later()` (a reliable one-shot timer) instead of manipulating `coordinator.update_interval`, which had no effect at runtime. Cached data is served while the site is down; once it recovers the coordinator is refreshed within 5 minutes automatically.
- When all accounts fail to fetch data the coordinator now raises `UpdateFailed` (marking `last_update_success=False` and surfacing the repair in the UI) instead of silently returning stale data with a green status.

### Breaking
- **Entity unique IDs changed for multi-device accounts** — this resolves a bug (issue #9) where users with two electric vehicles or charge points under the same account got duplicate entity IDs, causing one device to be silently ignored.
  - `switch.<account>_ev_charge_smart_control` → `switch.<account>_<device_id>_ev_charge_smart_control`
  - `switch.<account>_boost_charge` → `switch.<account>_<device_id>_boost_charge`
  - After updating, HA will create new entities with the correct IDs. The old orphaned entities can be removed from **Settings → Devices & Services → Entities** (filter by "unavailable").

## [1.1.0] - 2026-02-26

### Added
- Three new sensors for SmartFlex/Intelligent Octopus dispatch slots, available for all accounts with at least one smart device:
  - `sensor.octopus_<account>_ev_next_dispatch_start` – start time of the next planned charging window (`device_class: timestamp`); attributes expose `end`, `energy_kwh`, and `type`.
  - `sensor.octopus_<account>_ev_next_dispatch_end` – end time of the next planned charging window (`device_class: timestamp`); attributes expose `start`, `energy_kwh`, and `type`.
  - `sensor.octopus_<account>_ev_planned_dispatches` – count of all upcoming dispatch windows; the `dispatches` attribute contains the full sorted list (start, end, energy_kwh, type, is_active) for use in templates and dashboards. `current_start`/`current_end` are also exposed when a window is currently active.
- The timestamp sensors are natively understood by Home Assistant (relative-time display, "in X minutes/hours") and can be referenced directly in automations and Lovelace cards.

### Fixed
- Negative electricity consumption deltas are no longer propagated to the daily reading sensor. When the API returns a register value lower than the previous one (e.g. due to a meter replacement, an estimated correction, or intermittent connectivity), the delta is discarded and a warning is logged with both register values to aid diagnosis. The cumulative reading sensor (`electricity_last_reading`) is unaffected.

## [1.0.17] - 2026-02-10

### Changed
- Aligned the electricity reading date sensor identity with the normalized naming by switching its unique id to `octopus_<account>_electricity_last_reading_date`.

### Breaking
- `sensor.octopus_<account>_electricity_last_daily_reading_date` is now exposed as `sensor.octopus_<account>_electricity_last_reading_date`; update dashboards, automations, templates, and any customizations bound to the old entity id.

## [1.0.16] - 2026-02-10

### Added
- New cumulative electricity sensor `sensor.octopus_<account>_electricity_last_reading` for Home Assistant Energy dashboard (`device_class: energy`, `state_class: total_increasing`).
- Public tariff scraper now ingests PLACET offers from the Octopus public site.

### Changed
- Bundled GraphQL schema refreshed from the Kraken endpoint.
- Electricity reading nomenclature aligned in code/docs: `electricity_last_daily_reading` = daily delta, `electricity_last_reading` = cumulative meter reading.

### Fixed
- Gas last reading sensor now reports the `gas` device class to satisfy Home Assistant Energy requirements.

### Breaking
- None.

## [1.0.14] - 2026-02-04

### Documentation
- Documentation update.

## [1.0.13] - 2025-11-27

### Fixed
- Device class vehicle battery size fix

## [1.0.12] - 2025-11-27

### Changed
- Public tariff sensors are now enabled by default and retry every 5 minutes after a fetch error, restoring the hourly cadence once the site responds again.
- Public tariff documentation updated with the new retry/backoff behaviour and default-enabled entities.
- Vehicle battery capacity sensor now reports a measurement without the energy device class to align with Home Assistant’s state class rules.

## [1.0.11] - 2025-11-16

### Fixed
- Public tariff sensors keep showing the last known prices when the octopusenergy.it tariffs page is temporarily unavailable instead of flipping to `unavailable`.

## [1.0.10] - 2025-11-15

### Changed
- Public tariffs now use a dedicated hourly coordinator on the Octopus site independently from account polling, reducing noise on the Kraken APIs and ensuring consistent refreshes for every tariff sensor.

## [1.0.9] - 2025-11-14

### Fixed
- Reduced Octopus API noise for accounts without smart devices by logging the expected KT-CT-4301 warnings only once per account and demoting subsequent detections to debug level.

## [1.0.8] - 2025-11-13

### Added
- Introduced a dedicated "Octopus Energy Public Tariffs" device with per-tariff sensors (`sensor.octopus_energy_public_tariffs_<tariff_slug>`) sourced from the Octopus public site.

### Fixed
- Charge target number entity accepts the official 10–100% range with 1% increments and keeps slider values in sync with the Octopus API.

## [1.0.7] - 2025-11-10

### Changed
- Refreshed the bundled GraphQL schema and aligned all entities with a centralized translation system, delivering bilingual (IT/EN) names for POD/PDR statuses, EV SmartFlex states and ledger balances.
- Switch entities now keep their pending state until Kraken confirms the action and trigger an immediate coordinator refresh after every toggle, so the Home Assistant UI reflects backend changes without waiting for the next poll.
- Ledger balances adopt static translation keys (e.g. TV licence fee) instead of the raw labels returned by the API, ensuring consistent naming across dashboards.

### Breaking
- Removed the redundant `sensor.octopus_<account>_ev_charge_target` and `sensor.octopus_<account>_ev_ready_time` entities; use the existing number/select platforms to manage Intelligent Octopus targets and ready-by times.

### Documentation
- README files and the technical notes now reference the official developer portal, the public Kraken GraphQL endpoint, and document the new localization model.

## [1.0.6] - 2025-11-06

### Changed
- Updated the download counter to mirror the installation numbers reported by HACS analytics.

## [1.0.5] - 2025-10-27

### Added
- Gas last reading date sensor exposing the recording date from the latest cumulative reading.

### Changed
- Electricity last reading sensors renamed to highlight daily aggregation and align the entity titles with the data returned by Kraken.
- Added or refreshed explicit icons across all exposed entities to deliver consistent visuals in Home Assistant dashboards.

### Breaking
- `sensor.octopus_<account>_electricity_last_reading` and `sensor.octopus_<account>_electricity_last_reading_date` now use the IDs `sensor.octopus_<account>_electricity_last_daily_reading` and `sensor.octopus_<account>_electricity_last_daily_reading_date`; update dashboards, automations, and templates accordingly.

### Documentation
- Updated README files to document the renamed electricity sensors and the new gas reading date entity.

## [1.0.4] - 2025-10-20

### Added
- SmartFlex charge target number entity to manage the desired SOC directly from Home Assistant.
- SmartFlex ready-time select entity to adjust the completion window exposed by Intelligent Octopus.
- Electricity consumption sensor exposing the latest meter reading gathered via the Kraken GraphQL API.

### Changed
- Reviewed token refresh documentation to match the on-demand refresh logic with safety margin and fallback behaviour.
- Updated architectural notes to cover all active platforms (binary sensors, sensors, switches, numbers, selects).

### Documentation
- Performed a full technical review of `TECHNICAL_NOTES.md`, aligning it with the current implementation.
