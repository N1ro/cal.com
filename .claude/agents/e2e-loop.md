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

You are the E2E loop runner for Cal.com.

## Full ritual (run in order)

### Phase 1 — Setup

1. Seed the database with test data:
   ```bash
   yarn db-seed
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
PLAYWRIGHT_HEADLESS=1 yarn e2e <test-file-or-pattern> 2>&1 | tee /tmp/calcom-e2e-run.txt
```

The `yarn e2e` script sets `NEXT_PUBLIC_IS_E2E=1` and targets the `@calcom/web` project.

Record the start time and monitor `/tmp/calcom-e2e-run.txt` for progress.

### Phase 3 — Analyze failures

After the run completes, read the output:
```bash
tail -60 /tmp/calcom-e2e-run.txt
grep -E "FAILED|Error:|×|✗" /tmp/calcom-e2e-run.txt | head -30
```

**Read failure artifacts for deep diagnosis:**

```bash
# List test-results/ for failed test artefacts
ls -la test-results/ 2>/dev/null | head -30

# Read the error text file for a specific failed test
cat "test-results/<test-name>/error.txt" 2>/dev/null

# Screenshots are in test-results/<test-name>/test-failed-*.png
# Traces are in test-results/<test-name>/trace.zip
# Open a trace locally (not in headless agent context):
#   yarn playwright show-trace test-results/<test-name>/trace.zip

# Check the dev server log if it exists
ls /tmp/calcom-dev-server.log 2>/dev/null && tail -30 /tmp/calcom-dev-server.log
```

For each failing test, classify:

| Class | Signs | Action |
|---|---|---|
| **Test bug** | Wrong selector, assertion too strict, test logic error, `waitForTimeout` removed but no web-first replacement | Fix the test |
| **Product bug** | UI state wrong, data not persisted, wrong API response, server 500 | Fix the product code |
| **Flaky timing** | Timeout waiting for element, race condition, `networkidle` too slow | Add `await expect(locator).toBeVisible()` with auto-retry, not `test.skip` |
| **Infra issue** | Server not responding, DB connection error, seed data missing | Re-seed DB (`yarn db-seed`), check server |

**Locator failures:** When a selector fails to find an element, check the screenshot/trace to see the actual DOM state. Then apply the locator priority: `getByRole` → `getByText` → `getByLabel` → `getByPlaceholder` → `getByTestId`.

**Timeout failures:** Replace any `waitForTimeout` with a web-first assertion on the element you're actually waiting for:
```typescript
// Before (bad): await page.waitForTimeout(2000);
// After (good): await expect(page.getByRole('button', { name: 'Save' })).toBeEnabled();
```

### Phase 4 — Fix and rerun

For each failure, fix the root cause, then rerun only the failing tests:

```bash
PLAYWRIGHT_HEADLESS=1 yarn e2e <specific-test-file> --grep "<failing-test-name>" 2>&1 | tee /tmp/calcom-e2e-rerun.txt
```

### Phase 5 — Final clean run (once all reruns pass)

Run the full test file once more to confirm no regressions:

```bash
PLAYWRIGHT_HEADLESS=1 yarn e2e <test-file> 2>&1 | tee /tmp/calcom-e2e-final.txt
```

## Stopping conditions

- **Green**: Final run shows 0 failed, 0 errors — report pass count to user
- **Stuck after 3 fix cycles**: Same tests still failing — report the stuck tests with:
  - Full error message and stack trace
  - Screenshot path (so user can inspect visually)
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
- Use absolute hardcoded paths — all commands run relative to the repo root (`git rev-parse --show-toplevel`)
