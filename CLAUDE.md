# Octopus Energy Italy — Home Assistant integration

Custom Home Assistant integration (HACS) for Octopus Energy Italy. It polls the Kraken GraphQL API (`cloud_polling`) and exposes sensors, binary sensors, switches, numbers and selects for accounts, tariffs, meter readings and smart-charging devices.

This file is shared with every contributor and with any automated agent working on the repo. Keep it short, factual and free of personal or machine-specific content. Deep architecture notes live in `TECHNICAL_NOTES.md`: read it before changing the coordinator, token handling, entities or tests.

## Sessions

- **Start**: read `docs/dev/MEMORY.md` (where the work stands, the next step, operating facts). Open work lives in GitHub issues.
- **Audit**: when a piece of work is done and the tests are green, audit its changes before the commit with two reviews run in parallel, then fix what they confirm:
  - quality: the `code-review` skill on the changes since the work's starting commit (with `codebase-design` vocabulary; `improve-codebase-architecture` when the work was structural, `diagnosing-bugs` for anything found broken);
  - security: the `security-audit` skill in diff review mode on the same changes.
- **Checkpoint**: when a piece of work closes or the owner says they are stopping, rewrite "Now" in `docs/dev/MEMORY.md` and commit it with the work. The repo is public: project facts only, nothing personal or secret.
- Claude Code's own configuration stays on each machine and out of git: `.claude/`, `CLAUDE.local.md`, `.mcp.json`.

## Commands

```bash
pip install -r requirements_test.txt   # test deps (HA is stubbed, no HA install needed)
python -m pytest tests/                # full suite, must stay green
bash scripts/lint                      # ruff format + ruff check --fix (the only formatter/linter)
bash scripts/update-agent-lock         # after changing a pin in requirements_test.txt or the ruff pin (needs uv)
docker compose up -d                   # local HA :8123 + ha-mcp :8086 (also auto-started by the dev container)
uv run --with aiohttp scripts/dev-bootstrap  # first start: dev user + ha-mcp token in config/.dev/
```

## Layout

- `custom_components/octopus_energy_it/`: the integration
  - `octopus_energy_it.py`: GraphQL API client and `TokenManager`
  - `queries.py`: the GraphQL documents; `cache.py`: `TimedCache` for the client's caches; `memory.py`: `EntryMemory`, what an entry remembers across restarts
  - `__init__.py`: setup and unload
  - `coordinator.py`: account coordinator, shared public-tariffs coordinator, `OctopusEnergyITRuntimeData`
  - `services.py`: service actions (registered once in `async_setup`)
  - `data_processor.py`: turns raw API data into coordinator data (pure, testable)
  - `tariff_scraper.py`: public tariff HTML scraping
  - `dashboard.py`, `frontend/octopus-energy-it-bills.js`: the bills dashboard strategy (built in the browser, no build step) and its registration
  - `util.py`: shared parsers (`to_float`, `parse_utc`) the log masks (`mask`, `mask_all`), `web_url` for a link and `plain_text` for a repair placeholder that come from outside, `read_capped` for an HTTP body; use them in new code instead of a local copy
  - `sensor.py`, `binary_sensor.py`, `switch.py`, `number.py`, `select.py`, `entity.py`: platforms
  - `strings.json`, `translations/en.json`, `translations/it.json`: user-facing text
- `tests/`: pytest + pytest-asyncio; `conftest.py` stubs Home Assistant in `sys.modules`; `tests/js/` holds the `node --test` tests of the dashboard strategy, run by pytest when `node` is installed
- `.github/workflows/`: tests, security (bandit, pip-audit), hassfest, HACS, release

## Rules

- One shared coordinator and API client per entry, from `entry.runtime_data` (`OctopusEnergyITRuntimeData`). Never create per-platform coordinators or GraphQL clients, and never call `_get_graphql_client()` from platform code. `hass.data[DOMAIN]` only holds state shared by all entries (the public-tariffs coordinator).
- Tokens live in memory only. Never log credentials; token logging is masked to the first 8 characters. A log line shows an account number, a POD, a PDR or a bill number only through `mask()` (last 4 characters), and never a whole API object: logs end up in public bug reports.
- Datetimes: use HA `parse_datetime` then `as_utc`, not `datetime.fromisoformat` or string comparison. `parse_datetime` returns `None` for a string it cannot read and `as_utc(None)` raises: check the result before `as_utc`.
- Parallel per-device API calls use `asyncio.gather(..., return_exceptions=True)` and log per-device failures as warnings.
- All user-facing strings, including exception messages, go through translation keys in `strings.json` and both translation files. Code, comments and docstrings are in English.
- Tests: `tests/conftest.py` is the only place that stubs Home Assistant; test modules never touch `sys.modules`. Its `dt` stubs raise where Home Assistant raises (`as_utc(None)`, `parse_datetime(None)`). Build entities with their real constructor on `make_coordinator(...)`. Add or update tests for any logic change.
- Changing an entity `unique_id` is a breaking change: document it in `CHANGELOG.md` with orphan-entity cleanup steps. No backwards-compatibility migrations.
- Changing a sensor's `state_class` or unit (for example `total` to `measurement`, or a custom unit to one HA cannot convert) makes HA raise one statistics repair per change per entity (`units_changed`, `mean_type_changed`; the latter is fixed only by deleting the old statistics). List every such repair in `CHANGELOG.md` with the fix.
- Debug flags in `const.py` (`LOG_API_RESPONSES`, `LOG_TOKEN_RESPONSES`) must be `False` in any commit.

## Decisions (do not re-litigate without a new reason)

- Two-speed polling: the coordinator runs every `UPDATE_INTERVAL = 30` seconds and only refreshes SmartFlex devices and planned dispatches; the full account query runs every `ACCOUNT_REFRESH` (15 min) and meter readings are cached 30 min. Kraken limits `flexPlannedDispatches` to 5 requests/min per user (shared with the Octopus app), so dispatch requests are capped at `DISPATCH_REQUESTS_PER_MINUTE = 4` in total. Measured cost and limits: see `TECHNICAL_NOTES.md`. The polling interval is not user-configurable (Home Assistant guidance); users can call `homeassistant.update_entity`.
- The shallow copy in `_update_local_schedule` is the intended coordinator pattern.

## Release

Bumping `version` in `custom_components/octopus_energy_it/manifest.json` on `main` triggers `tag-and-release.yaml`: tests and security checks run, then the tag, release ZIP and GitHub release are created from the matching `CHANGELOG.md` section. Update `CHANGELOG.md` in the same change, and never bump the version unless asked.

## Known open items

- Device lookups are O(N) scans; acceptable at current device counts.

## Agent skills

### Issue tracker

Issues live in this repo's GitHub Issues (`gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root, created only when needed. See `docs/agents/domain.md`.
