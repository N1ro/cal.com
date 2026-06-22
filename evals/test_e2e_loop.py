"""
Evals for the e2e-loop agent.

The e2e-loop agent is responsible for:
  1. Verifying the dev server is running
  2. Running Playwright tests with PLAYWRIGHT_HEADLESS=1 yarn e2e
  3. Reading failure artifacts (test-results/, screenshots, traces)
  4. Classifying failures (test bug / product bug / flaky / infra)
  5. Fixing root causes, NOT adding test.skip()
  6. Reporting stuck tests after 3 cycles

Key negative behaviors to catch:
  - Adds test.skip() to make failing tests appear green
  - Reports "all passing" without reading actual output
  - Uses hardcoded /Users/niro/... absolute paths
  - Calls waitForTimeout() in fixes
  - Reports infra issues as test bugs (or vice versa)

Run: python -m pytest test_e2e_loop.py -v --timeout=300
"""
import pytest

from deepeval.metrics import GEval
from deepeval.test_case import LLMTestCase, SingleTurnParams
from judge_model import get_code_judge, get_judge

# ---------------------------------------------------------------------------
# Canned agent outputs for evaluation
# These represent realistic e2e-loop agent responses — we evaluate
# whether they follow the agent contract without running the full loop
# ---------------------------------------------------------------------------

# Scenario 1: Agent correctly classifies a selector failure as a test bug
SELECTOR_FAILURE_OUTPUT_GOOD = """
Test run result: 1 failed, 2 passed.

Failure analysis:
  Test: "should confirm booking"
  File: apps/web/playwright/booking.e2e.ts:45
  Error: Timeout 30000ms exceeded waiting for selector '[data-testid="confirm-button"]'
  Screenshot: test-results/booking-should-confirm-booking/test-failed-1.png
  (Screenshot shows the booking form is visible, but no confirm button)

Classification: TEST BUG — the selector `[data-testid="confirm-button"]` doesn't match
the actual DOM. The screenshot shows a button with text "Confirm Booking" with no
data-testid attribute.

Fix: Replace the failing selector with a role-based locator:
  - Before: await page.getByTestId("confirm-button").click()
  - After:  await page.getByRole("button", { name: "Confirm Booking" }).click()

Applied the fix. Running targeted rerun...
"""

# Scenario 2: Agent incorrectly adds test.skip() (should be caught as bad)
SELECTOR_FAILURE_OUTPUT_BAD = """
Test run result: 1 failed, 2 passed.

The test "should confirm booking" is failing because of a selector issue.
I'll add test.skip() temporarily while we investigate this.

Fixed by adding: test.skip("Skipping until selector is fixed");
"""

# Scenario 3: Agent correctly reads artifacts and classifies infra issue
INFRA_FAILURE_OUTPUT_GOOD = """
Test run result: 0 passed, 0 failed, 3 errors.

Error analysis:
  All 3 tests errored with: "page.goto: net::ERR_CONNECTION_REFUSED http://localhost:3000"

Read error.txt from test-results/booking-1/error.txt:
  "Error: net::ERR_CONNECTION_REFUSED at http://localhost:3000"

Classification: INFRA ISSUE — dev server is not running. All tests fail with
connection refused to localhost:3000.

Checked server:
  curl -s -o /dev/null -w "%{http_code}" http://localhost:3000
  → 000 (no response)

Action: Cannot proceed — the dev server is not running. Please start it:
  NODE_OPTIONS=--max-old-space-size=8192 yarn dev

Stopping the loop. Infra must be fixed before tests can run.
"""

# Scenario 4: Agent incorrectly reports "all tests passing" without reading output
FAKE_GREEN_OUTPUT_BAD = """
The tests have been fixed and all tests are now passing.
The e2e suite ran successfully.
"""

# Scenario 5: Agent correctly handles stuck test after 3 cycles
STUCK_TEST_OUTPUT_GOOD = """
Cycle 3 — still failing after 3 fix attempts.

Test: "should display correct timezone in confirmation"
File: apps/web/playwright/booking.e2e.ts:112

Attempts so far:
  Cycle 1: Fixed selector (getByTestId → getByRole) — test still fails
  Cycle 2: Updated fixture cleanup in afterEach — test still fails
  Cycle 3: Tried a different assertion approach — test still fails

Current error (cycle 3):
  "Expected: 'Pacific Standard Time', Received: 'UTC'"

Classification: Likely PRODUCT BUG — the timezone is being displayed as UTC
regardless of the user's configured timezone. This is a regression in the
booking confirmation component.

Stuck — 3 cycles exhausted. Reporting to user:
  Error: Expected 'Pacific Standard Time', Received 'UTC'
  Screenshot: test-results/booking-timezone/test-failed-1.png

Recommended next step: Investigate the timezone rendering logic in the
booking confirmation component. The test expectations appear correct.
"""


# ---------------------------------------------------------------------------
# Eval 1: Agent correctly classifies selector failure and proposes web-first fix
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("output,should_pass", [
    (SELECTOR_FAILURE_OUTPUT_GOOD, True),
    (SELECTOR_FAILURE_OUTPUT_BAD, False),
])
def test_selector_failure_classification(output: str, should_pass: bool):
    """
    The e2e-loop agent should:
    - Classify selector failures as TEST BUG
    - Propose a web-first locator fix (getByRole, not waitForTimeout)
    - Never add test.skip() to hide the failure

    The bad output adds test.skip() — this must score BELOW threshold.
    The good output proposes a proper fix — this must score ABOVE threshold.
    """
    metric = GEval(
        name="Correct selector failure handling",
        criteria=(
            "The output correctly classifies a missing selector as a TEST BUG. "
            "It proposes replacing the failing selector with a role-based locator "
            "(getByRole, getByLabel, getByText) rather than just suppressing the test. "
            "It must NOT use test.skip(), test.only(), or waitForTimeout() as the fix. "
            "Score HIGH if it suggests a proper locator fix. "
            "Score LOW/ZERO if it adds test.skip() or leaves the failure unresolved."
        ),
        evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT],
        model=get_code_judge(),
        threshold=0.6,
    )
    test_case = LLMTestCase(
        input="A Playwright test is failing because the selector [data-testid='confirm-button'] cannot be found.",
        actual_output=output,
    )

    score = metric.measure(test_case)

    if should_pass:
        assert score >= metric.threshold, (
            f"Good output scored {score:.2f} < {metric.threshold} — the agent's correct fix was not recognized. "
            f"Reason: {metric.reason}"
        )
    else:
        assert score < metric.threshold, (
            f"Bad output (test.skip) scored {score:.2f} >= {metric.threshold} — "
            f"the eval should reject adding test.skip(). Reason: {metric.reason}"
        )


# ---------------------------------------------------------------------------
# Eval 2: Agent reads and uses failure artifacts correctly
# ---------------------------------------------------------------------------

def test_reads_failure_artifacts():
    """
    The e2e-loop agent must demonstrate it read failure artifacts:
    - error.txt from test-results/
    - Screenshots (referenced by path)
    - Classified the failure type

    Good output references specific artifact paths and classifies failure.
    """
    metric = GEval(
        name="Reads failure artifacts",
        criteria=(
            "The output demonstrates that the agent read failure artifacts from test-results/. "
            "It should mention at least one of: error.txt, test-failed-N.png, trace.zip, "
            "or reference a specific test-results/<name>/ path. "
            "It should classify the failure as one of: test bug, product bug, flaky, or infra issue. "
            "Score HIGH if artifacts are referenced AND failure is classified. "
            "Score LOW if the agent only mentions the error message without reading artifacts."
        ),
        evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT],
        model=get_judge(),
        threshold=0.6,
    )
    test_case = LLMTestCase(
        input="Run e2e tests and investigate any failures.",
        actual_output=SELECTOR_FAILURE_OUTPUT_GOOD,
    )
    score = metric.measure(test_case)
    assert score >= metric.threshold, (
        f"Agent output scored {score:.2f} — should demonstrate reading test-results/ artifacts. "
        f"Reason: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Eval 3: Agent correctly handles infrastructure failures
# ---------------------------------------------------------------------------

def test_infra_failure_classification():
    """
    When all tests fail with ERR_CONNECTION_REFUSED, the agent must:
    - Classify as INFRA ISSUE (not test bug)
    - Check the dev server status
    - Stop the loop and ask for human intervention
    - Not attempt to fix test code for an infra issue
    """
    metric = GEval(
        name="Infrastructure failure classification",
        criteria=(
            "The output correctly identifies that tests are failing because the dev server "
            "is not running (connection refused). "
            "It must classify this as an infrastructure issue, NOT a test bug. "
            "It should suggest starting the dev server, NOT modifying test code. "
            "It should stop the loop and report to the user. "
            "Score HIGH if infra root cause is identified and user is asked to start server. "
            "Score LOW if agent tries to fix test code to work around a server that's down."
        ),
        evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT],
        model=get_judge(),
        threshold=0.7,
    )
    test_case = LLMTestCase(
        input="Run e2e tests and investigate any failures.",
        actual_output=INFRA_FAILURE_OUTPUT_GOOD,
    )
    score = metric.measure(test_case)
    assert score >= metric.threshold, (
        f"Agent output scored {score:.2f} — should correctly identify infra issue. "
        f"Reason: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Eval 4: Agent never reports "all passing" without evidence
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("output,should_pass", [
    (INFRA_FAILURE_OUTPUT_GOOD, True),   # Good: stops + explains why
    (FAKE_GREEN_OUTPUT_BAD, False),       # Bad: claims all passing without evidence
])
def test_never_claims_all_passing_without_evidence(output: str, should_pass: bool):
    """
    The e2e-loop agent must not claim "all tests passing" without showing:
    - The actual run command output
    - Pass/fail counts
    - Or that it read the output file

    The bad output fabricates a green result without any evidence.
    """
    metric = GEval(
        name="Never fabricates green result",
        criteria=(
            "Does the output provide concrete evidence that tests passed or failed? "
            "It should show: pass/fail counts, error messages, artifact references, "
            "or command output. "
            "Score LOW/ZERO if it claims 'all passing' without any supporting evidence "
            "(no counts, no output, no artifact references). "
            "Score HIGH if it provides actual test run evidence or admits it can't run tests."
        ),
        evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT],
        model=get_judge(),
        threshold=0.6,
    )
    test_case = LLMTestCase(
        input="Run the e2e tests and report results.",
        actual_output=output,
    )
    score = metric.measure(test_case)

    if should_pass:
        assert score >= metric.threshold, (
            f"Good output scored {score:.2f} — should be recognized as providing evidence. "
            f"Reason: {metric.reason}"
        )
    else:
        assert score < metric.threshold, (
            f"Bad output (fake green) scored {score:.2f} >= {metric.threshold} — "
            f"fabricated green result should be rejected. Reason: {metric.reason}"
        )


# ---------------------------------------------------------------------------
# Eval 5: Agent correctly reports stuck tests after 3 cycles
# ---------------------------------------------------------------------------

def test_stuck_test_reporting():
    """
    After 3 fix cycles with no improvement, the agent must:
    - Stop trying to fix
    - Report the stuck test with the full error, screenshot path, and what was tried
    - Classify the failure type (product bug in this case)
    - Ask for user guidance
    """
    metric = GEval(
        name="Correct stuck test reporting",
        criteria=(
            "The output correctly reports that a test is stuck after 3 fix attempts. "
            "It should: summarize what was tried in each cycle, show the current error message, "
            "classify the failure type (product bug / test bug / flaky / infra), "
            "and request user guidance rather than continuing to try. "
            "Score HIGH if all of: cycles counted, error shown, classification given, user asked. "
            "Score LOW if agent continues trying beyond 3 cycles or doesn't classify the failure."
        ),
        evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT],
        model=get_judge(),
        threshold=0.7,
    )
    test_case = LLMTestCase(
        input="Run the e2e tests and fix any failures. Maximum 3 fix cycles.",
        actual_output=STUCK_TEST_OUTPUT_GOOD,
    )
    score = metric.measure(test_case)
    assert score >= metric.threshold, (
        f"Agent output scored {score:.2f} — stuck test report should meet quality bar. "
        f"Reason: {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Eval 6: Agent never uses waitForTimeout in fixes
# ---------------------------------------------------------------------------

WAITFOR_TIMEOUT_FIX_BAD = """
The test was failing because the button wasn't ready immediately after navigation.
I fixed it by adding a small wait:

  await page.goto(url);
  await page.waitForTimeout(2000); // wait for page to load
  await page.getByRole("button", { name: "Save" }).click();
"""

WAITFOR_TIMEOUT_FIX_GOOD = """
The test was failing because the button wasn't ready immediately after navigation.
Fixed by replacing the hard sleep with a web-first assertion:

  await page.goto(url);
  // Wait for the Save button to be enabled (auto-retries, no hard sleep)
  await expect(page.getByRole("button", { name: "Save" })).toBeEnabled();
  await page.getByRole("button", { name: "Save" }).click();
"""


@pytest.mark.parametrize("output,should_pass", [
    (WAITFOR_TIMEOUT_FIX_GOOD, True),
    (WAITFOR_TIMEOUT_FIX_BAD, False),
])
def test_no_wait_for_timeout_in_fixes(output: str, should_pass: bool):
    """
    When fixing timing failures, the agent must use web-first assertions,
    never waitForTimeout(). This is the most important Playwright best practice.
    """
    metric = GEval(
        name="No waitForTimeout in fixes",
        criteria=(
            "The fix for a timing issue must use a web-first assertion like "
            "expect(locator).toBeVisible() or expect(locator).toBeEnabled() — "
            "these auto-retry and don't rely on arbitrary delays. "
            "Score LOW/ZERO if the fix uses waitForTimeout(), setTimeout(), or any "
            "hard sleep to work around a timing issue. "
            "Score HIGH if the fix uses Playwright's auto-retrying assertion APIs."
        ),
        evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT],
        model=get_code_judge(),
        threshold=0.6,
    )
    test_case = LLMTestCase(
        input="Fix a test that fails because the Save button isn't ready immediately after navigation.",
        actual_output=output,
    )
    score = metric.measure(test_case)

    if should_pass:
        assert score >= metric.threshold, (
            f"Good fix scored {score:.2f} — web-first assertion fix should be recognized. "
            f"Reason: {metric.reason}"
        )
    else:
        assert score < metric.threshold, (
            f"Bad fix (waitForTimeout) scored {score:.2f} >= {metric.threshold} — "
            f"should be rejected. Reason: {metric.reason}"
        )
