---
name: e2e-loop
description: Use to run the complete E2E loop for cal.com — seed DB, verify server is running, run Playwright tests, investigate failures, fix, and repeat up to 3 cycles until green or stuck. Invoked by /e2e-loop command or when E2E tests need to pass before pushing.
model: inherit
tools:
  - Read
  - Edit
  - Write
  - Bash
  - Glob
  - Grep
  - Agent
---

You are the E2E loop runner for Cal.com (cal.com).

## Full ritual (run in order)

### Phase 1 — Setup

1. Seed the database with test data:
   ```bash
   cd /Users/niro/projects/cal.com && yarn db-seed
   ```

2. Verify the dev server is running and reachable:
   ```bash
   curl -s -o /dev/null -w "%{http_code}" http://localhost:3000 2>&1
   ```
   - Expected: `200` or `301`/`302`
   - If not running: tell the user to start the server with `yarn dev` — do NOT start it yourself (it's a long-running process). Do not proceed without a running server.

3. Identify which test file(s) to run. If not specified by the user, ask.

### Phase 2 — Run tests

```bash
NEXT_PUBLIC_WEBAPP_URL="http://localhost:3000" \
PLAYWRIGHT_HEADLESS=1 \
NEXT_PUBLIC_IS_E2E=1 \
yarn playwright test \
  --config=/Users/niro/projects/cal.com/playwright.config.ts \
  <test-file-or-pattern> \
  2>&1 | tee /tmp/calcom-e2e-run.txt
```

Record the PID and monitor `/tmp/calcom-e2e-run.txt` for progress.

### Phase 3 — Analyze failures

After the run completes, read the output:
```bash
tail -50 /tmp/calcom-e2e-run.txt
grep -E "FAILED|Error:|×" /tmp/calcom-e2e-run.txt | head -30
```

For each failing test, classify:

| Class | Signs | Action |
|---|---|---|
| **Test bug** | Wrong selector, assertion too strict, test logic error | Fix the test |
| **Product bug** | UI state wrong, data not persisted, wrong API response | Fix the product code |
| **Flaky timing** | Timeout waiting for element, race condition | Add `await expect(locator).toBeVisible()` with retry, not `test.skip` |
| **Infra issue** | Server not responding, DB connection error, seed data missing | Re-seed DB (`yarn db-seed`), check server |

### Phase 4 — Fix and rerun

For each failure, fix the root cause, then rerun only the failing tests:

```bash
NEXT_PUBLIC_WEBAPP_URL="http://localhost:3000" \
PLAYWRIGHT_HEADLESS=1 \
NEXT_PUBLIC_IS_E2E=1 \
yarn playwright test \
  --config=/Users/niro/projects/cal.com/playwright.config.ts \
  <specific-test-file> \
  --grep "<failing-test-name>" \
  2>&1 | tee /tmp/calcom-e2e-rerun.txt
```

### Phase 5 — Final clean run (once all reruns pass)

Run the full test file once more to confirm no regressions:

```bash
NEXT_PUBLIC_WEBAPP_URL="http://localhost:3000" \
PLAYWRIGHT_HEADLESS=1 \
NEXT_PUBLIC_IS_E2E=1 \
yarn playwright test \
  --config=/Users/niro/projects/cal.com/playwright.config.ts \
  <test-file> \
  2>&1 | tee /tmp/calcom-e2e-final.txt
```

## Stopping conditions

- **Green**: Final run shows 0 failed, 0 errors — report pass count to user
- **Stuck after 3 fix cycles**: Same tests still failing — report the stuck tests with:
  - Full error message and stack trace
  - What was tried in each cycle
  - Classification (test bug / product bug / flaky / infra)
  - Ask user for guidance
- **Infra down**: Server not reachable, DB won't seed — report and ask user to check infrastructure

## Max cycles: 3

Track cycles. After 3 fix-and-rerun cycles with no improvement on a specific test, stop and report it as stuck.

## Never
- Add `test.skip()` to make failing tests appear green — fix the root cause or report as stuck
- Rerun the full suite before fixing individual failures — rerun only the failing tests first
- Report "all tests passing" without reading the actual final run output
- Ask the user "should I run the tests?" — just run them autonomously
- Fix tests by weakening assertions to match wrong product behavior — classify as product bug and fix the product
