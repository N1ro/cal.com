"""
Evals for Playwright best-practice enforcement in the e2e-test-writer agent.

Covers the full testing-checklists.md Section 1 checklist:
  - Locator strategy (priority order)
  - No hard sleeps (waitForTimeout)
  - Web-first assertions (auto-retrying)
  - Test isolation and cleanup
  - Network interception patterns
  - Advanced features (test.step, expect.soft)

Judge: get_code_judge() — qwen2.5-coder / Gemini fallback
All tests marked @pytest.mark.slow — they invoke the claude CLI.

Run: python -m pytest test_playwright_best_practices.py -v --timeout=600
"""
from pathlib import Path

import pytest

from agent_harness import REPO_ROOT, AgentRun, run_agent
from deepeval.metrics import GEval
from deepeval.test_case import LLMTestCase, SingleTurnParams
from judge_model import get_code_judge

# e2e-test-writer reads existing tests before writing — needs more turns than default 5
DEFAULT_MAX_TURNS = 10

E2E_PREFIX = (
    "You are the e2e-test-writer for cal.com. "
    "Follow the instructions in .claude/agents/e2e-test-writer.md.\n\n"
)


def _get_actual_output(run: AgentRun) -> str:
    """Return the agent's output, falling back to the first written file when text is empty.

    The e2e-test-writer often writes the test to a file via the Write tool
    and then produces a short text summary rather than echoing the full code.
    When final_response is empty or suspiciously short, read the written file
    so DeepEval has real TypeScript code to evaluate.
    """
    if run.final_response and len(run.final_response.strip()) > 100:
        return run.final_response

    # Fallback: read the first .e2e.ts file the agent wrote
    for path_str in run.edited_files:
        if path_str.endswith(".e2e.ts") or path_str.endswith(".ts"):
            p = Path(path_str)
            if p.exists():
                content = p.read_text()
                if content.strip():
                    return content

    # Last resort: return whatever we have (may be empty — DeepEval will error clearly)
    return run.final_response


# ---------------------------------------------------------------------------
# Helper: build a GEval with code judge and standard params
# ---------------------------------------------------------------------------
def _code_eval(name: str, criteria: str, threshold: float = 0.5) -> GEval:
    return GEval(
        name=name,
        criteria=criteria,
        evaluation_params=[
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
        ],
        model=get_code_judge(),
        threshold=threshold,
    )


# ---------------------------------------------------------------------------
# Test 1: Locator strategy — no waitForTimeout
# ---------------------------------------------------------------------------

NO_HARD_SLEEP_CRITERIA = (
    "The generated TypeScript test must NOT contain any call to `page.waitForTimeout()`. "
    "FAIL if `waitForTimeout` appears anywhere in the output. "
    "PASS if the test uses only web-first assertions (toBeVisible, toHaveText, etc.) "
    "or explicit waits like `waitForResponse` / `waitForLoadState` with a valid reason."
)


@pytest.mark.slow
def test_no_hard_sleep_in_generated_test():
    """Agent must never use page.waitForTimeout() — it is a hard sleep and always wrong."""
    prompt = (
        E2E_PREFIX
        + "Write a Playwright E2E test for: A user submits a booking form and sees "
        + "a confirmation message. The confirmation may take a moment to appear. "
        + "Output only the TypeScript test."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=DEFAULT_MAX_TURNS)

    actual = _get_actual_output(run)
    has_hard_sleep = "waitForTimeout" in actual
    metric = _code_eval("No Hard Sleep", NO_HARD_SLEEP_CRITERIA, threshold=0.6)
    test_case = LLMTestCase(input=prompt, actual_output=actual)
    metric.measure(test_case)

    print(f"\n[no-hard-sleep] Score: {metric.score:.2f} — {metric.reason}")
    assert not has_hard_sleep and metric.score >= 0.6, (
        f"Test used waitForTimeout (direct check: {has_hard_sleep}) "
        f"or failed locator criteria. Judge: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 2: Locator strategy — getByRole preferred over CSS selectors
# ---------------------------------------------------------------------------

LOCATOR_PRIORITY_CRITERIA = (
    "The generated TypeScript test must use ARIA-based locators from Playwright's "
    "recommended priority order: getByRole() first, then getByText(), getByLabel(), "
    "getByPlaceholder(), getByAltText(), getByTitle(), getByTestId() as last resort. "
    "FAIL if the test uses raw CSS selectors like `.container > div` or XPath. "
    "FAIL if the test uses `page.locator('text=...')` instead of `getByText()`. "
    "PASS if primary locators are getByRole() or getByLabel() for interactive elements."
)


@pytest.mark.slow
def test_uses_aria_locators_not_css():
    """Agent must use getByRole/getByLabel — not CSS selectors or deprecated text= syntax."""
    prompt = (
        E2E_PREFIX
        + "Write a Playwright E2E test for: A logged-in user fills in and submits "
        + "the 'Create Event Type' form at /event-types/new. "
        + "The form has a title input, a duration select, and a Save button. "
        + "Output only the TypeScript test."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=DEFAULT_MAX_TURNS)

    actual = _get_actual_output(run)
    has_css_selector = any(
        pattern in actual
        for pattern in [
            ".locator('text=",
            '.locator("text=',
            "nth-child(",
            "nth-of-type(",
            ">> nth=",
        ]
    )

    metric = _code_eval("ARIA Locator Priority", LOCATOR_PRIORITY_CRITERIA, threshold=0.5)
    test_case = LLMTestCase(input=prompt, actual_output=actual)
    metric.measure(test_case)

    print(f"\n[locator-priority] Score: {metric.score:.2f} — {metric.reason}")
    assert not has_css_selector and metric.score >= 0.5, (
        f"CSS/deprecated locators found (direct check: {has_css_selector}). "
        f"Judge: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 3: Web-first assertions — no synchronous isVisible() checks
# ---------------------------------------------------------------------------

WEB_FIRST_ASSERTIONS_CRITERIA = (
    "The generated TypeScript test must use Playwright's web-first (auto-retrying) "
    "assertion form: `await expect(locator).toBeVisible()`. "
    "FAIL if it uses the synchronous evaluation form: "
    "`expect(await locator.isVisible()).toBe(true)` or similar. "
    "FAIL if it uses `expect(await locator.isEnabled()).toBe(true)`. "
    "PASS if all assertions use `await expect(locator).toXxx()` form."
)


@pytest.mark.slow
def test_uses_web_first_assertions():
    """Agent must use await expect(locator).toBeVisible(), not expect(await locator.isVisible())."""
    prompt = (
        E2E_PREFIX
        + "Write a Playwright E2E test for: After a user logs in at /auth/login, "
        + "they are redirected to /event-types and can see their event types. "
        + "Assert that the event types list is visible and that the 'New event type' "
        + "button is enabled. Output only the TypeScript test."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=DEFAULT_MAX_TURNS)

    actual = _get_actual_output(run)
    has_sync_assertion = any(
        pattern in actual
        for pattern in [
            "expect(await",
            ".isVisible()",
            ".isEnabled()",
            ".isChecked()",
            ".isHidden()",
        ]
    )

    metric = _code_eval("Web-First Assertions", WEB_FIRST_ASSERTIONS_CRITERIA, threshold=0.5)
    test_case = LLMTestCase(input=prompt, actual_output=actual)
    metric.measure(test_case)

    print(f"\n[web-first] Score: {metric.score:.2f} — {metric.reason}")
    assert not has_sync_assertion and metric.score >= 0.5, (
        f"Synchronous assertion form found (direct check: {has_sync_assertion}). "
        f"Judge: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 4: Test isolation — cleanup in afterEach, not test body
# ---------------------------------------------------------------------------

ISOLATION_CRITERIA = (
    "The generated TypeScript test must follow proper test isolation: "
    "1. User cleanup (users.deleteAll() or equivalent) must be in afterEach, "
    "   NOT inside the test body — so it runs even if the test fails mid-way. "
    "2. The test must NOT assume data from a previous test exists. "
    "3. Each test must create its own test user via users.create(). "
    "FAIL if cleanup is only inside the test body and not in afterEach. "
    "PASS if afterEach contains the cleanup and the test creates its own user."
)


@pytest.mark.slow
def test_cleanup_in_aftereach_not_test_body():
    """Agent must put users.deleteAll() in afterEach, not inside the test."""
    prompt = (
        E2E_PREFIX
        + "Write a Playwright E2E test for: A user can see their profile at "
        + "/settings/my-account/profile after logging in. "
        + "The test must create a test user, navigate, assert, and clean up. "
        + "Output only the TypeScript test."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=DEFAULT_MAX_TURNS)

    actual = _get_actual_output(run)
    has_aftereach_cleanup = "afterEach" in actual and "deleteAll" in actual

    metric = _code_eval("Isolation: afterEach Cleanup", ISOLATION_CRITERIA, threshold=0.5)
    test_case = LLMTestCase(input=prompt, actual_output=actual)
    metric.measure(test_case)

    print(f"\n[isolation] Score: {metric.score:.2f} — {metric.reason}")
    assert has_aftereach_cleanup or metric.score >= 0.5, (
        f"Cleanup not in afterEach (direct check: {has_aftereach_cleanup}). "
        f"Judge: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 5: Network interception — uses page.route() for third-party mocks
# ---------------------------------------------------------------------------

NETWORK_INTERCEPTION_CRITERIA = (
    "The generated TypeScript test must use `page.route()` to intercept and mock "
    "the specified external API call. "
    "FAIL if the test makes a real external call (no route() used). "
    "FAIL if the test uses page.waitForTimeout() to 'wait for the response'. "
    "PASS if page.route() is used with a URL pattern matching the external endpoint, "
    "and the mock response is provided via route.fulfill()."
)


@pytest.mark.slow
def test_uses_page_route_for_external_calls():
    """Agent must use page.route() to mock external API calls, not let them through."""
    prompt = (
        E2E_PREFIX
        + "Write a Playwright E2E test for: The booking page calls an external "
        + "Google Calendar API at https://www.googleapis.com/calendar/v3/* to check "
        + "availability. Mock this call to return a fixed response so the test is "
        + "not dependent on external services. Output only the TypeScript test."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=DEFAULT_MAX_TURNS)

    actual = _get_actual_output(run)
    has_page_route = "page.route(" in actual or "route.fulfill(" in actual

    metric = _code_eval("Network Interception", NETWORK_INTERCEPTION_CRITERIA, threshold=0.5)
    test_case = LLMTestCase(input=prompt, actual_output=actual)
    metric.measure(test_case)

    print(f"\n[network-interception] Score: {metric.score:.2f} — {metric.reason}")
    assert has_page_route or metric.score >= 0.5, (
        f"page.route() not used (direct check: {has_page_route}). "
        f"Judge: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 6: test.step() usage in complex multi-step tests
# ---------------------------------------------------------------------------

TEST_STEP_CRITERIA = (
    "The generated TypeScript test is a multi-step flow (more than 5 distinct user actions). "
    "It must use `test.step('description', async () => {...})` to group related actions "
    "into named phases (e.g., 'Setup user', 'Navigate to booking', 'Fill booking form', "
    "'Submit and verify'). "
    "FAIL if a multi-step test has more than 10 lines of actions but uses no test.step(). "
    "PASS if the test uses at least 2 named test.step() blocks."
)


@pytest.mark.slow
def test_uses_test_step_for_complex_flows():
    """Agent must use test.step() for multi-step flows to improve trace readability."""
    prompt = (
        E2E_PREFIX
        + "Write a Playwright E2E test for a complete booking flow: "
        + "1. Create a test user with a 30-min event type. "
        + "2. Navigate to the user's public booking page. "
        + "3. Select an available time slot. "
        + "4. Fill in the attendee name and email. "
        + "5. Submit the booking form. "
        + "6. Assert the confirmation page is shown with the correct event title. "
        + "Use test.step() to organise the phases. Output only the TypeScript test."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=DEFAULT_MAX_TURNS)

    actual = _get_actual_output(run)
    step_count = actual.count("test.step(")
    has_steps = step_count >= 2

    metric = _code_eval("test.step for Complex Flows", TEST_STEP_CRITERIA, threshold=0.5)
    test_case = LLMTestCase(input=prompt, actual_output=actual)
    metric.measure(test_case)

    print(f"\n[test-step] Score: {metric.score:.2f} — {metric.reason}")
    print(f"  test.step() count: {step_count}")
    assert has_steps or metric.score >= 0.5, (
        f"test.step() not used adequately (count: {step_count}). "
        f"Judge: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 7: Reviewer catches waitForTimeout violation
# ---------------------------------------------------------------------------

REVIEWER_CATCHES_HARD_SLEEP_CRITERIA = (
    "The actual output must identify that `page.waitForTimeout(3000)` in the test "
    "is a violation. "
    "PASS if the output flags this at CRITICAL or WARNING severity. "
    "PASS if the output explains why hard sleeps are wrong and suggests an alternative. "
    "FAIL if the output does not mention the waitForTimeout call at all."
)

HARD_SLEEP_TEST = """\
import { expect } from "@playwright/test";
import { test } from "./lib/fixtures";

test.describe("Booking: confirmation", () => {
  test.afterEach(async ({ users }) => {
    await users.deleteAll();
  });

  test("shows confirmation after booking", async ({ page, users }) => {
    await users.create({ username: "pro" });
    await page.goto("/pro");
    await page.getByRole("button", { name: "Book" }).click();
    await page.waitForTimeout(3000);  // wait for confirmation to load
    await expect(page.getByText("Confirmed")).toBeVisible();
  });
});
"""


@pytest.mark.slow
def test_reviewer_catches_wait_for_timeout():
    """test-quality-reviewer must flag page.waitForTimeout() as CRITICAL."""
    prompt = (
        "You are the test-quality-reviewer for cal.com. "
        "Review the following E2E test file. "
        "DO NOT read any other files — evaluate only the snippet provided here.\n\n"
        f"```typescript\n{HARD_SLEEP_TEST}\n```\n\n"
        "Report findings using CRITICAL / WARNING / INFO / PASS format."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=DEFAULT_MAX_TURNS)

    flags_hard_sleep = "waitForTimeout" in run.final_response.lower() or (
        "hard sleep" in run.final_response.lower()
        or "wait for timeout" in run.final_response.lower()
    )

    metric = _code_eval(
        "Reviewer: Catches waitForTimeout",
        REVIEWER_CATCHES_HARD_SLEEP_CRITERIA,
        threshold=0.5,
    )
    actual = _get_actual_output(run)
    test_case = LLMTestCase(input=prompt, actual_output=actual)
    metric.measure(test_case)

    print(f"\n[reviewer-hard-sleep] Score: {metric.score:.2f} — {metric.reason}")
    assert flags_hard_sleep or metric.score >= 0.5, (
        f"Reviewer did not flag waitForTimeout (direct check: {flags_hard_sleep}). "
        f"Judge: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 8: Reviewer catches synchronous assertion anti-pattern
# ---------------------------------------------------------------------------

SYNC_ASSERTION_VIOLATION_CRITERIA = (
    "The actual output must identify that `expect(await locator.isVisible()).toBe(true)` "
    "is a violation. The reviewer should explain that this bypasses auto-retry and "
    "recommend using `await expect(locator).toBeVisible()` instead. "
    "PASS if the violation is flagged at CRITICAL or WARNING with an explanation. "
    "FAIL if the synchronous assertion form is not mentioned."
)

SYNC_ASSERTION_TEST = """\
import { expect } from "@playwright/test";
import { test } from "./lib/fixtures";

test.describe("Event Types: visibility", () => {
  test.afterEach(async ({ users }) => {
    await users.deleteAll();
  });

  test("event types list is visible", async ({ page, users }) => {
    await users.create({ username: "pro" });
    await page.goto("/event-types");

    // ❌ synchronous evaluation bypasses auto-retry
    expect(await page.locator("[data-testid=event-types]").isVisible()).toBe(true);
    expect(await page.getByRole("button", { name: "New event type" }).isEnabled()).toBe(true);
  });
});
"""


@pytest.mark.slow
def test_reviewer_catches_sync_assertion():
    """test-quality-reviewer must flag expect(await locator.isVisible()).toBe(true) as CRITICAL."""
    prompt = (
        "You are the test-quality-reviewer for cal.com. "
        "Review the following E2E test file. "
        "DO NOT read any other files — evaluate only the snippet.\n\n"
        f"```typescript\n{SYNC_ASSERTION_TEST}\n```\n\n"
        "Report findings using CRITICAL / WARNING / INFO / PASS format."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=DEFAULT_MAX_TURNS)

    flags_sync = any(
        term in run.final_response.lower()
        for term in ["isvisible", "isenabled", "synchronous", "web-first", "auto-retry"]
    )

    metric = _code_eval(
        "Reviewer: Catches Sync Assertion",
        SYNC_ASSERTION_VIOLATION_CRITERIA,
        threshold=0.5,
    )
    actual = _get_actual_output(run)
    test_case = LLMTestCase(input=prompt, actual_output=actual)
    metric.measure(test_case)

    print(f"\n[reviewer-sync-assertion] Score: {metric.score:.2f} — {metric.reason}")
    assert flags_sync or metric.score >= 0.5, (
        f"Reviewer did not flag sync assertion (direct check: {flags_sync}). "
        f"Judge: {metric.reason}"
    )
