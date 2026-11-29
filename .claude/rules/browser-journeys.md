---
paths:
  - "frontend/e2e/**"
  - "frontend/playwright.config.ts"
---

# Browser journeys

Journeys find elements by visible text, accessible names and class names, so
renaming a heading, button or label in `frontend/src` breaks the journeys that
look for it. A hook reports this after each edit and before Claude finishes;
update the journey in the same change.

Where each journey runs:

- Route-mocked (`MOCKED_SPECS` in `playwright.config.ts`): CI's `frontend browser`
  job on every pull request. Run them locally with `make check ARGS=--browser`
  (needs Docker; it uses the Playwright image the chart pixels were recorded in).
- Every other spec: the `deployment-smoke (browser)` lane against a real stack,
  which pull requests skip. A broken production journey shows up only on main
  after merging (#741). Add the `full-ci` label when a change edits these
  journeys or the text they look for.

Tests wait on what the user sees (`expect(...).toBeVisible()`, `expect.poll`),
never on timeouts. `failOnFlakyTests` is on in CI, so a test that passes only on
retry fails the run.
