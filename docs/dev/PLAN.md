# Plan: refactor, security audit, open bugs

Written on 2026-12-13 after the bug hunt and the architecture review. The work is split so that each session can
start with an empty context: every step has its own issue with the full detail, and ends with a commit and a
checkpoint. Delete this file when the last session is done.

## Rules for every session

- Start: read `docs/dev/MEMORY.md`, this file and the issue of the step. Read `TECHNICAL_NOTES.md` before touching
  the coordinator, the token handling, the entities or the tests.
- Audit each step before its commit, as `CLAUDE.md` "Sessions" says.
- One step is one commit on `main` with `Fixes #N`, then push and wait for green CI.
- After each step: update "Progress" below and "Now" in `docs/dev/MEMORY.md`, in the same commit or the next one.
- If the context is getting full, stop at the end of a step, not in the middle of one.
- Do not label these issues `ready-for-agent`: that label starts the Claude GitHub agent, which would duplicate
  the work.
- Never change an entity `unique_id`, a translation key, a `state_class` or a unit. Before and after a step that
  touches entities, compare the list of `unique_id`s and translation keys.
- Follow current Home Assistant integration patterns (`entry.runtime_data`, `CoordinatorEntity`, translated
  errors, `dt_util` for datetimes). When unsure, check the developer documentation.
- Use the vocabulary of the `codebase-design` skill: module, interface, depth, seam, locality, leverage.
- No version bump. User-visible changes go under `[Unreleased]` in `CHANGELOG.md`; a pure refactor needs no entry.

Commands on a machine without a Python environment:

```bash
uv run --no-project --python 3.13 --with-requirements requirements_test.txt python -m pytest tests/ -q
uvx ruff format . && uvx ruff check . --fix
```

## Session 1: refactor (all six candidates of the review, plus the cleanups)

The order matters: the test seam first, because the later steps use it; the largest step last.

| Step | Issue | What | Size |
| --- | --- | --- | --- |
| 1 | #61 | One stub seam for the tests; `dt` stubs behave like Home Assistant | tests only, about 500 lines |
| 2 | #62 | Small mechanical cleanups | small |
| 3 | #60 | One source for the product valid at a time and for the dispatch plan | about 150 lines |
| 4 | #59 | One device lookup and one optimistic-state mixin | about 250 lines |
| 5 | #57 | Make the data processor pure | about 500 lines moved, 60 tests adapted |
| 6 | #58 | One request seam that returns data or raises, one cache helper | about 600 lines |
| 7 | #56 | One base for the account sensors | about 1,000 lines |

Notes:

- Steps 5, 6 and 7 are each large enough to fill a session. If session 1 stops early, the next session continues
  from the first step not ticked in "Progress".
- Step 7 starts by pinning today's behaviour: one parametrised test over every account sensor (state and
  availability), committed before any class is touched.
- Step 5 must keep every key of the account data: check the diagnostics output before and after.
- Step 6 must keep each deliberate fallback: last dispatches on a rate limit, bills retried after 30 minutes,
  partial bill errors tolerated, last devices kept when the devices query fails.
- After the last step, test live in the dev stack (`docker compose up -d`): every entity present with the same
  entity ID, no new repair, no error in the log, the switches and the ready-by select working on the owner's car
  (restore target 100 %, ready by 04:00, smart charging on).

## Session 2: security audit (#63)

Run it after the refactor, on the final code. The owner's approvals and the way to start the reviewers are in the
issue. Open one issue per confirmed finding, fix with tests, and keep the audit files outside the repository.

## Session 3: open bugs (#52, #53, #54, #55, #74)

These need the owner's decisions first; ask them at the start of the session.

- #52 Register consumption lost (pair on the cursor day, non-overlapping window): changes the statistics cursor.
- #53 A corrected day keeps its first value: possibly a deliberate trade-off.
- #54 A month billed in two lines: needs a real bill with that shape.
- #55 Suspicions without a failing test: pick the ones worth proving.
- #74 Empty or failed readings, bills and sessions are asked again every 30 seconds: found by the audit, no
  decision needed, only a fix with tests.

## Session 4: release 1.4.0

Collect the beta feedback, merge `[Unreleased]` into the 1.4.0 section of `CHANGELOG.md`, bump the version only
when the owner asks.

## Progress

- [x] Bug hunt fixes: #49, #50, #51 (2026-12-13)
- [x] Step 1, #61 (2026-12-13)
- [x] Step 2, #62 (2026-12-14)
- [x] Step 3, #60 (2026-12-14)
- [x] Step 4, #59 (2026-12-14)
- [x] Step 5, #57 (2026-12-14)
- [x] Step 6, #58 (2026-12-14)
- [x] Step 7, #56 (2026-12-14)
- [x] Security audit, #63: fixes #64 to #72, and the fork check of #73 (2026-12-14). #73 stays open for the
  owner's decisions; #74 (a bug, not a security one) joins session 3
- [x] Open bugs (2026-12-14): #74, #52, #53 and #55 fixed; #54 closed without a fix (no real bill with that
  shape)
- [ ] Release 1.4.0
