# Working memory

Where the work stands, the next step and the operating facts no other file states. Short, factual, public: no
personal data, credentials, account numbers or machine paths. "Now" is rewritten at every checkpoint (`CLAUDE.md`
"Sessions").

## Now (2026-12-13)

- **1.4.0b1** (beta) is a GitHub pre-release and runs in the owner's production HA. Since then on `main`, under
  `[Unreleased]` in the CHANGELOG: the #37 fix (the device link repair follows `status.currentState`; `isEligible` only
  picks the advice). #38 was answered and closed (the ledger balance sign is now documented in the README). Merge
  `[Unreleased]` into the 1.4.0 section at release.
- Gas booking limit, not yet filed: gas readings are monthly, and `period_rows` books the whole period at the earlier
  reading's day (the Sep 30 -> Oct 31 period lands on Sep 30). Fix idea: spread each period over its days. Bills
  carry exact consumption periods and could solve this too. Ask the owner before opening the issue.
- Kraken deprecated the OCPP onboarding API (`ocppDetails`, `ocppConnection`, `ocppAuthentication`; removal from
  2027-01-23): do not build on it.
- Next step: bills support, inspired by the external `ha-octopus-bollette` integration (same data, own design): a slow
  bills refresh in the coordinator, a last-bill sensor, an amount-to-pay sensor with due date, billed cost statistics,
  a PDF link through `attachments`, a new-bill event. Open an issue first.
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
