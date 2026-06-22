---
paths:
  - "apps/web/playwright/**"
  - "packages/embeds/**/playwright/**"
  - "apps/**/*.e2e.ts"
  - "apps/api/**/e2e/**"
title: Playwright E2E Testing Best Practices
impact: HIGH
impactDescription: E2E tests catch integration issues before production
tags: testing, playwright, e2e, best-practices
---

# Playwright E2E Testing Best Practices

This is the **single source of truth** for Playwright practices in cal.com.
All agents (`e2e-test-writer`, `e2e-loop`, `test-quality-reviewer`) and Biome GritQL plugins
enforce this document.

---

## Running Tests

Use the project's e2e script — **never** call `yarn playwright test` directly:

```bash
PLAYWRIGHT_HEADLESS=1 yarn e2e [test-file.e2e.ts]
```

`yarn e2e` sets `NEXT_PUBLIC_IS_E2E=1` and targets the `@calcom/web` Playwright project.

Run a specific test by name:
```bash
PLAYWRIGHT_HEADLESS=1 yarn e2e <file> --grep "test name substring"
```

## Local Testing First

Always ensure Playwright tests pass locally before pushing.
**Never push test code until those tests are passing locally first.**
CI is too slow for development iteration.

---

## Locator Priority Order

Follow this order strictly — drop to the next level only when the preferred option is unavailable:

| Priority | Locator | When to use |
|----------|---------|-------------|
| 1 | `page.getByRole('button', { name: 'Save' })` | Interactive elements — most resilient to refactors |
| 2 | `page.getByText('Confirmed')` | Non-interactive text where role isn't applicable |
| 3 | `page.getByLabel('Email address')` | Form inputs with a visible `<label>` |
| 4 | `page.getByPlaceholder('Enter email')` | Inputs with a placeholder but no label |
| 5 | `page.getByAltText('Profile photo')` | Images with alt text |
| 6 | `page.getByTitle('Close dialog')` | Elements with a `title` attribute |
| 7 | `page.getByTestId('booking-form')` | Last resort — requires a `data-testid` in the app |

**Never use:**
- Raw CSS selectors like `.container > div:nth-child(2)` — break on layout changes
- XPath (`locator("xpath=...")`) — use `filter({ has: locator })` or CSS `:has()` instead
- `page.locator('text=...')` — use `getByText()` instead
- Positional `.nth()` / `.first()` / `.last()` unless there is genuinely no other selector

**DOM traversal without XPath:**
```typescript
// Instead of: locator("xpath=..").locator("span.edit")
// Use filter() to find a container that has a specific child:
const row = page.locator("form").filter({ has: page.getByTestId("availability-title") });
await row.locator("span.whitespace-pre").first().click();

// Or use CSS :has() pseudo-class:
await page
  .locator("div:has([data-testid='availability-title'])")
  .first()
  .locator("span.whitespace-pre")
  .first()
  .click();
```

---

## Waiting — Never Use Hard Sleeps

**`page.waitForTimeout(N)` is always wrong.** It is a blind sleep that:
- Slows tests when the condition is met early
- Still fails when the system is slow
- Hides real timing issues rather than fixing them

**Replace with element-based waits:**
```typescript
// Wait for a specific element to be visible (auto-retries)
await expect(page.getByRole('button', { name: 'Save' })).toBeVisible();

// Wait for an element to be enabled before interacting
await expect(page.getByRole('button', { name: 'Submit' })).toBeEnabled();

// Gate on a specific network call completing
await page.waitForResponse(
  resp => resp.url().includes('/api/bookings') && resp.status() === 200
);

// Wait for an attribute to be set (e.g., iframe src)
await expect(page.locator("[data-testid=embed-preview]"))
  .toHaveAttribute("src", /\/preview\.html/);
```

**`waitForLoadState('networkidle')` is a code smell on SPAs.** Use it only as a last resort
and prefer a targeted element-based wait instead:
```typescript
// Bad: await page.waitForLoadState('networkidle');
// Good: wait for the element you actually need
await expect(page.getByTestId("booking-slots")).toBeVisible();
```

**`setTimeout` in test helpers is also wrong:**
```typescript
// Bad:
await new Promise(r => setTimeout(r, 2000));

// Good:
await expect(page.getByTestId("confirmation-banner")).toBeVisible();
```

---

## Web-First Assertions — Auto-Retrying

Playwright's `expect(locator).toXxx()` assertions **auto-retry** until the condition is met
or the timeout expires. This replaces flaky manual waits.

**Always use web-first form:**
```typescript
await expect(locator).toBeVisible();
await expect(locator).toBeEnabled();
await expect(locator).toHaveText("Confirmed");
await expect(locator).toHaveValue("pro@example.com");
await expect(locator).toHaveURL("/event-types");
await expect(locator).toHaveAttribute("src", /preview\.html/);
await expect(locator).toHaveCount(3);
```

**Never evaluate synchronously:**
```typescript
// BAD — synchronous snapshot; does not retry; causes flaky tests
expect(await locator.isVisible()).toBe(true);
expect(await locator.isEnabled()).toBe(true);
expect(await locator.isChecked()).toBe(true);

// The await resolves once at that moment. If the element isn't ready yet,
// the test fails — no retry window.
```

Include a failure message for easier debugging:
```typescript
await expect(
  page.getByTestId("booking-confirmed"),
  "confirmation banner should appear after booking submit"
).toBeVisible();
```

---

## Test Isolation

- **Every test must run independently** in any order — no shared mutable state
- Use `page` fixture (fresh per test) — never share a page across tests
- **Never put assertions in `beforeEach`/`afterEach`** — setup failures should not mask test failures
- **Clean up in `afterEach`** with `users.deleteAll()` — not `user.delete()` inside the test:

```typescript
test.describe("Booking flow", () => {
  test.afterEach(async ({ users }) => {
    await users.deleteAll(); // runs even if the test throws mid-way
  });

  test("should confirm booking", async ({ page, users }) => {
    const user = await users.create({ username: "pro" });
    // ...
  });
});
```

Why `afterEach` matters: `user.delete()` inside the test body won't run if the test fails
mid-way, leaving stale data that causes other tests to fail in unexpected ways.

---

## test.step — Required for Complex Flows

Wrap multi-step sequences in `test.step()` so Playwright's trace viewer shows meaningful phases:

```typescript
test("complete booking flow", async ({ page, users }) => {
  await test.step("create test user with event type", async () => {
    const user = await users.create({ username: "pro" });
    await user.apiLogin();
  });

  await test.step("navigate to booking page", async () => {
    await page.goto("/pro/30-min");
    await expect(page.getByTestId("booking-page")).toBeVisible();
  });

  await test.step("select time slot and submit", async () => {
    await page.getByTestId("time").first().click();
    await page.getByRole("button", { name: "Confirm" }).click();
  });

  await test.step("assert confirmation", async () => {
    await expect(page.getByTestId("booking-confirmed")).toBeVisible();
  });
});
```

Any test with more than 20 lines of actions and no `test.step()` should be refactored.

---

## Network Interception

Mock external APIs so tests don't depend on third-party services:

```typescript
// Mock an external call
await page.route('**/googleapis.com/calendar/**', route =>
  route.fulfill({ json: { items: [] } })
);

// Assert the app made the right call
const [request] = await Promise.all([
  page.waitForRequest(req =>
    req.url().includes('/api/bookings') && req.method() === 'POST'
  ),
  page.getByRole('button', { name: 'Book' }).click(),
]);
expect(new URL(request.url()).pathname).toBe('/api/bookings');

// Assert response status after an action
const response = await page.waitForResponse(
  resp => resp.url().includes('/api/bookings') && resp.status() === 201
);
```

---

## Parallel Safety

- Test data must be unique per worker — use `test.info().workerIndex` or a UUID in names
- Never share a browser context between parallel tests
- Use `test.describe.configure({ mode: 'parallel' })` only when tests are truly independent

---

## Biome GritQL Enforcement (machine-checked)

Biome GritQL plugins in `biome-plugins/` flag these patterns as errors in `**/*.e2e.ts`:

| Pattern | Plugin file | Severity |
|---------|-------------|----------|
| `page.waitForTimeout(...)` | `no-playwright-wait-for-timeout.grit` | error |
| `.locator("xpath=...")` | `no-playwright-xpath-locator.grit` | error |
| `expect(await locator.isVisible())` | `no-playwright-noop-isvisible.grit` | error |

Run to check:
```bash
yarn biome check apps/web/playwright/
```

Rules Biome cannot express (enforced by `test-quality-reviewer` agent and evals instead):
- Locator priority violations (e.g., `getByTestId` when `getByRole` would work)
- Missing `afterEach` cleanup
- Missing `test.step()` in complex tests
- Hardcoded `http://localhost:3000`

---

## CI Behaviour

- E2E tests will only run if PR has **`ready-for-e2e`** label
- When E2E tests are skipped, the "required" check intentionally fails — this is expected
- Do not try to fix anything related to skipped E2E tests

---

## Inspecting Failures

Traces, screenshots, and videos land in `test-results/` (configured in `playwright.config.ts`
as `retain-on-failure` for all three):

```bash
# List failure artifacts
ls test-results/

# Read the error message for a specific failed test
cat "test-results/<test-name>/error.txt"

# Screenshots are at: test-results/<test-name>/test-failed-1.png
# Traces are at:      test-results/<test-name>/trace.zip

# Open a trace interactively (shows every action, network call, screenshot):
yarn playwright show-trace test-results/<test-name>/trace.zip
```

The trace viewer is the most powerful debugging tool — use it to see exactly what the page
looked like at the point of failure, what network calls were made, and the full action log.
