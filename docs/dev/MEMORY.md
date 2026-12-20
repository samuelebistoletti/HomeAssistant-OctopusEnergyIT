# Working memory

Where the work stands, the next step and the operating facts no other file states. Short, factual, public: no
personal data, credentials, account numbers or machine paths. "Now" is rewritten at every checkpoint (`CLAUDE.md`
"Sessions").

## Now (2026-12-20)

- Feedback on 1.4.0, in `[Unreleased]`:
  - #91 (database grown before 1.4.0): answered, waiting for the reporter's version. The fix is the one of 1.4.0;
    old rows leave with the recorder retention or with `recorder.purge_entities` and a repack (README,
    "Risoluzione problemi"). Tried on a real Home Assistant. The owner decided against an automatic purge.
  - #90 (offer comparison): the calculation is right; the costs now come with their prices (`current_price`,
    `price` in `offers`). An offer on sale has the name of an older contract and another price. PLACET fixed
    offers stay in the comparison (owner's decision); their prices are the published ones (gas 3,50 €/Smc).
  - #88 (German): a draft translation is in pull request #92 (branch `german-translation`, draft): `de.json` and
    the `de` texts of the bills dashboard, which now picks its language by code. The reporter was asked to check
    it. Before the merge: his corrections, then the two reviews (quality, security), not run on that branch yet;
    the dashboard was not opened in a Home Assistant set to German.
  - Next, one at a time: #86 (ask from the last day read when it is older than 14 days), then #85, #89 and #82
    (need a probe in the dev stack), #87, #81.
  - #90 and #91 stay open until the reporters answer or the next release.
- A test with a fixed date fails when the date gets older than a retention (`dispatch_history.RETENTION`, 7 days):
  use dates relative to now there.
- **1.4.0** (2026-12-16) is the stable release: the code of 1.4.0b4, with the four beta sections of the CHANGELOG
  merged and rewritten against 1.3.0 (fixes of things born in the beta are left out). `[Unreleased]` is empty.
  Next: #85, #86, #82, #81, #87, and the feedback on 1.4.0.
- **1.4.0b4** (beta, 2026-12-16) is 1.4.0b3 plus the fix of **#83**: the cost statistic is written whole once when it passes from the readings
  to the daily consumption. It also reached updates from 1.3.0, which wrote that series from the readings. The mark
  in the entry memory is set only when the recorder gives the rows back. Tested on a real recorder in an offline
  container (readings every 1, 5, 10 and 30 days, a restart, a missing history) and on the owner's HA: the
  series starts with the daily data (2024-12), each month is kWh x the price of its contract, and the three months
  of an indexed offer have no cost, as intended.
  Limits left: with a Home Assistant time zone other than Italy's the old rows do not match the days and stay (#85);
  if the daily reads fail for more than 14 days in one run, the days in between are not added (#86).
- A charger linked again gets a new device ID from Octopus, with its recent sessions repeated under it: new charging
  series start and the old ones stop (#87). Never add the two up.
- **1.4.0b3** (beta, 2026-12-15) is a GitHub pre-release: 1.4.0b2 plus the bills dashboard shipped as a
  dashboard strategy (#84, `custom:octopus-energy-it-bills`; `dashboard.py` and
  `frontend/octopus-energy-it-bills.js`), which replaced the example file `docs/dashboard-bollette.yaml`.
- Dashboard strategy, operating facts:
  - the Markdown card renders templates in strict mode: check a template change over the websocket with
    `render_template` and `strict: true` (`/api/template` is not strict and hides missing-attribute errors),
    with real data and with an entity that has none of the attributes;
  - the JavaScript tests run from pytest and need `node`; in CI a missing `node` fails the test;
  - the Italian frontend calls dashboards "plance" (Impostazioni → Plance).
- **1.4.0b2** (beta, 2026-12-14) has everything done since 1.4.0b1. Since
  1.4.0b1 (which ran in the owner's production HA), in 1.4.0b2:
  - the #37 fix;
  - **bills**, inspired by `ha-octopus-bollette` but built on the shared coordinator: last-bill and amount-to-pay
    sensors per supply, a `new_bill` event, monthly billed consumption and cost statistics, a signed `pdf_url` per
    bill and the `get_bill_pdf` action;
  - the example dashboard `docs/dashboard-bollette.yaml` (replaced by the strategy in 1.4.0b3).
- PDF links in Markdown cards must be HTML `<a ... target="_blank">`: the frontend routes plain same-origin links
  inside the dashboard.
- Also on `main` since then, all closed:
  - #39 mutation failure shape;
  - #40 "last updated" sensors and distributor phone;
  - #41 daily F1/F2/F3 statistics and per-day cost (indexed tariffs get no cost: their API price is the PUN spread);
  - #42 offer comparison;
  - #43 dispatch history, `get_dispatch_history`, minimum dispatch duration;
  - #44 year-over-year sensors and `_previous_year` statistics.

  All verified live in the dev stack. The owner dropped the cost tracker.
- Later on 2026-12-13, also on `main`:
  - every entity has an icon, and a test checks each entity class. `mdi:calendar-compare` does not exist in MDI:
    check a new icon name against `/static/mdi/iconList.json` of the dev HA;
  - the bills dashboard was redesigned (summary, latest bill, year-over-year tables, charts, history; Italian
    formats) and approved by the owner. The spending sensors gained `compared_cost`, `compared_consumption` and
    `compared_unit_price`. "Spesa" is the bill charges before credits, so it differs from the bill amount;
  - the dev stack runs the `stable` HA image with `pull_policy: always`.
  - The Claude GitHub agent's duplicate PRs #45-#48 were closed and their branches deleted: do not let it pick up
    issues that are being done locally.
- Headless Chrome screenshots squeeze `statistics-graph` cards into a narrow strip; in a real browser they render
  fine.
- Live facts:
  - `DAY_INTERVAL` history starts at the supply start (2024-12) and runs about 2 days late.
  - A single page can hold 1000 days.
- The owner's charger has smart charging on (target 100 %, ready by 04:00). Kraken plans dispatches only while the car
  is plugged in.
- Gas readings limit, not filed: `period_rows` books a whole monthly period at the earlier reading's day. The billed
  statistics already give the right month.
- Kraken deprecated the OCPP onboarding API (removal from 2027-01-23): do not build on it.
- Later still on 2026-12-13, a bug hunt and an architecture review:
  - 19 defects fixed with regression tests (`tests/test_regressions_*.py`): #49 API client and coordinator, #50
    PLACET scraping and statistics, #51 platforms. Tested live with session 1 (below).
  - #52 to #55 were left for the owner's decisions and closed in session 3 (below).
  - Refactors planned as #56 to #62, security audit as #63.
  - The "intentional" comment on the PLACET gas regex was a typo that tests had pinned: a comment that explains
    why a feature never works deserves a check against the live page.
  - This machine has no Python environment: run the tests and the linter through `uv` ("Operating
    facts").
- Session 1 (the refactor, #56 to #62) is done, every step audited and green in CI.
- Session 3, the open bugs, is done on 2026-12-14.
  - #74: no reader repeats a failed or empty request at every poll (`TimedCache.due`, `keep_for` also for a key
    without a value, `RETRY_AFTER_FAILURE`). A first daily history read in part gives no days: the statistics
    continue from their latest day, so part of a history would leave the rest out for good.
  - #52: the register statistics continue from the last reading used (`Cursor.value`, read back from the `state`
    of the last row). The owner's meter has one register (no `registerId` in the answers).
  - #53: the daily series write their last 15 days again when Octopus corrects them or publishes a day late.
    Checked live before the fix: the 14 days read again matched what was stored, so how often Kraken corrects a
    day is still not known.
  - #54 closed without a fix: 47 real bills (32 electricity, 15 gas), each with one consumption charge per month.
    Seen on the way, not filed: the first gas bill (period of one day, 30 September) has no consumption in the
    last-bill data while the monthly series gives its month 6 Smc.
  - #55: of 21 suspicions 9 were fixed, 2 were already fixed, 2 are not bugs and 4 are negligible; the comment on
    the issue lists each.
  - The stored accounts of an entry are never dropped or reordered (the first one carries the public tariff
    sensors, the first with a smart device the two per-login numbers, whose `unique_id` holds its number).
  - Live test in the dev stack after the last push: the 59 entities kept their entity IDs, `unique_id`s, units
    and classes; only the five names of the smart device changed (device name at the end); no repair, no error of
    the integration in the log; the daily and register statistics have no new or changed row. No command was
    sent to the car and no gas reading.
  - Review habit, again: commit locally, reviewers in the background (quality, security diff review), fix with
    `git commit --fixup` and `git rebase --autosquash`, then push. A reviewer's probe file can sit in `tests/`
    while it works: check `git status` before `git add -A`.
  - After the session the owner decided the points left open, each with its issue, done the same day:
    #75 (the register of each statistic is kept in `EntryMemory`, `memory.py`, a `Store` per entry), #76 (a rate
    limited login gives up and waits a minute), #77 (the device of an account that left the login can be
    deleted; the login is asked again at that moment), #78 (gas price not 0 without a price), #79 (last
    electricity reading date is the last reading's), #80 (the new-bill event remembers the bill ids in the same
    memory). Live test: same 59 entities, the reading date moved by one reading, the memory holds the 47 bills
    and no event fired.
  - Still open: #81 (entities created only if their data was there at the first refresh; after 1.4.0, owner's
    decision), #82 (first gas bill without consumption in the last-bill data).
  - #73 (agent workflows) done: the agent jobs install from `requirements_agent.lock` with hashes
    (`scripts/update-agent-lock`); the agent has read-only git, commits and pushes with the action's own
    scripts, and runs in `acceptEdits` mode, where a command outside the list is refused; the "Protect release
    tags" ruleset forbids moving or deleting a `v*` tag (creation is allowed, admins bypass). The new list was
    not tried in a live run of the agent: check the first run after it.
  - #73, what stays open by nature: the tools list is not a boundary (the agent can edit the tests it runs),
    and the agent's token is the Claude GitHub App's, with write access. With it the agent can still create a
    new `v*` tag or a release, and open and merge a pull request ("Protect main" asks for a pull request but
    for no approval). Closing these is a repository setting for the owner: one required approval on
    "Protect main", immutable releases. The review plugin is not pinned to a commit (the action accepts no ref
    in the marketplace URL; a checkout at a commit passed as a local path was not tried).
- Session 2, the security audit (#63), was done on 2026-12-14.
  - The audit read the whole integration, the workflows and the dependencies (no known advisory): no critical
    finding. Its files, with the full report and the baseline for the next diff reviews, are kept by the owner
    outside the repository. The threat model the audit used is a draft the owner has not read yet.
  - Fixed, one commit and one issue each, with tests in `tests/test_regressions_audit.py`: #64 a null device
    status or ledger type stopped the sensors; #65 bounds on the public tariff page; #66 identifiers and
    credentials in the log; #67 diagnostics redaction; #68 the bill PDF redirect and its cache; #69 no redirect
    and a size cap in the API client; #70 limits on what an answer can make the integration do or keep; #71 API
    text in repairs and the terms link; #72 `submit_gas_reading` and `get_bill_pdf` are for administrators.
  - #73 (the Claude agent workflows) is open: the `mention` job now refuses a pull request from a fork; the
    rest needs the owner's decisions (a job that runs the agent without the write token, hashed test
    dependencies, a pinned review plugin).
  - Left to the owner, written in `TECHNICAL_NOTES.md` "Security": the signed `pdf_url` attribute of the bill
    sensors can be read by every user who sees the entity; the redirect of the PDF view goes to any https host
    the API names. Not written there yet: the Kraken `errors` of a failed request (other than the login) and
    the device ids are still logged whole; a Kraken error text could quote a request variable such as the
    account number. Logging only the error codes would lose detail in bug reports.
  - Rules that came out of it, now in `CLAUDE.md`: identifiers reach the log only through `util.mask`, a link
    from outside goes through `util.web_url`, a repair placeholder through `util.plain_text`, an HTTP body
    through `util.read_capped`. A statistic's name and id both hold the account number.
  - Live test in the dev stack after the fixes: 59 entities, none unavailable, no error of the integration in
    the log, no account number, POD or PDR in the log or in the diagnostics download, `get_bill_pdf` and the
    signed PDF link working. Nothing was changed on the car and no gas reading was sent.
  - Review habit that worked: commit locally, three reviewers in the background on the commit (standards,
    spec, security diff review), fix by amending, then push.
  - Live test in the dev stack on 2026-12-14, after the last step: the 57 entities kept their entity IDs,
    `unique_id`s, units and classes; no repair, no error or warning of the integration in the log. The ready-by
    select, the target number, the smart control switch and the boost switch worked on the car, and its settings
    were restored. `get_dispatch_history`, `get_bill_pdf`, diagnostics and a refused ready-by time answered as
    expected. Seen from the bug-hunt fixes: the contract start dates moved to the local day, `last_synced_at` is
    gone from the charge-status sensor, and the two PLACET gas tariff sensors now exist.
  - A boost makes Kraken drop the dispatch plan: the next-dispatch sensors are unavailable for a few minutes
    until it plans again.
  - Step 1 (#61): `tests/conftest.py` is the only stub seam and its `dt` stubs raise like Home Assistant. That
    exposed three paths that passed an unparseable timestamp to `as_utc` (fixed, `tests/test_regressions_datetimes.py`).
  - Step 2 (#62): `util.py` holds the shared `to_float` and `parse_utc` (some inline parsing remains in
    `statistics.py` and `services.py`); the target percentage is clamped only in the client.
  - Step 3 (#60): `dispatch_plan` and `product_valid_at` (`data_processor.py`) are the single sources; the
    dispatch entities read `current_start`, `dispatch_window` and `dispatch_slots` from the account data.
  - Step 4 (#59): `entity.find_device` is the one device lookup and `OctopusPendingStateMixin` the one
    optimistic-state machine of the two switches.
  - Step 5 (#57): the client's `fetch_account_bundle` gathers the raw data of an account and the pure,
    synchronous `process_api_data(bundle, account_number, now)` shapes it. `tests/test_account_pipeline.py` pins
    the whole account data against a snapshot (regenerate with `UPDATE_SNAPSHOT=1`). A gas product without a
    price still gives `gas_price` 0, as before: decide whether it should be unknown.
  - Step 6 (#58): the client's readers use `_request` (data or a typed error with the Kraken code) above
    `_execute_graphql`, and `TimedCache` (`cache.py`); the queries are in `queries.py`. Mutations still return
    False/None on failure, so the user still sees a generic error: surfacing the Kraken code needs new
    translated messages. The three pagination loops and the double check of the ready-by window (translated in
    the service, last guard in the client) were left as they are.
  - Step 7 (#56): entities read their account through `OctopusCoordinatorEntity.account`; the account sensors
    derive from `_AccountSensor` (`sensor.py`), which owns the `unique_id`, the state lookup and the one
    availability rule, and electricity and gas share one class per kind of sensor. `tests/test_sensor_pin.py`
    pins every account sensor against a snapshot (regenerate with `UPDATE_SNAPSHOT=1`).
- Read-only API probe on a real IT account (2026-12-13):
  - `account.bills` returns every bill (`PeriodBasedDocumentType`, `billType: STATEMENT`, identifiers `KE-`/`KG-`).
    It includes `attachments` (PDF), totals in cents, transactions whose `BillCharge.consumption` carries
    kWh/Smc, `usageCost` and `supplyCharge`, and `documentDebtPosition{dueDate, remainingAmount}`.
  - A ledger's `balanceDetails` equals minus `amountOwedByCustomerDetails`. It includes posted charges not billed yet.
  - `measurements` with `DAY_INTERVAL` returns daily kWh split into F1/F2/F3 (`metaData.statistics[].label`).
    `HOUR_INTERVAL`, `FIFTEEN_MIN_INTERVAL` and `RAW_INTERVAL` answer KT-CT-4710 "Unsupported aggregation
    interval", and `statistics.costInclTax` is empty.
  - `overdueBalance` fails with KT-CT-7899, `billingOptions.nextBillingDate` is null, and
    `activeProductSwitchOffers` is empty.

## Operating facts

- Commits go straight to `main` after the owner has seen a preview; no feature branches (the owner bypasses the
  "Protect main" ruleset; the Claude GitHub agent works through PRs).
- Dev stack: `docker compose up -d` (HA :8123, ha-mcp :8086); the dev login and ha-mcp token are in `config/.dev/`
  (gitignored).
- Live tests run against the owner's real Octopus account. Never send a real gas self-reading. Tests on the owner's car
  are allowed; afterwards restore its settings (target 100 %, ready by 04:00, smart charging on).
- Without a Python environment:
  `uv run --no-project --python 3.13 --with-requirements requirements_test.txt python -m pytest tests/ -q` and
  `uvx ruff format . && uvx ruff check . --fix`.
- Do not label an issue that is being done locally `ready-for-agent`: that label starts the Claude GitHub agent.
