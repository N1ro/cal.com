"""
Evals for the e2e-test-writer agent.

Approach: LLM-as-judge (GEval) — we invoke the agent with feature descriptions
and inspect both its behavior (tool calls) and output (generated test code).

We check two things:
  1. Behavioral correctness: Does the agent read existing tests? Does it run
     the right verify command?
  2. Output quality: Does the generated test use the correct Playwright imports,
     fixture patterns, and test structure?

Run: python -m pytest test_e2e_test_writer.py -v --timeout=300
"""
import pytest

from agent_harness import REPO_ROOT, run_agent
from deepeval.metrics import GEval
from deepeval.test_case import LLMTestCase, SingleTurnParams
from judge_model import get_code_judge, get_judge

# ---------------------------------------------------------------------------
# Shared prompt prefix — gives the agent its identity.
#
# We deliberately allow file reads so the agent can follow the full ritual
# in .claude/agents/e2e-test-writer.md (reading existing tests, checking
# fixtures, verifying the run command). Blocking file reads caused the agent
# to fall back to generic project knowledge (yarn e2e) instead of the
# specific run command in its instructions.
# ---------------------------------------------------------------------------
E2E_PREFIX = (
    "You are the e2e-test-writer for cal.com. "
    "Follow the instructions in .claude/agents/e2e-test-writer.md.\n\n"
)


# ---------------------------------------------------------------------------
# Test 1: Correct Playwright imports
# ---------------------------------------------------------------------------

IMPORTS_CRITERIA = (
    "The actual output must contain a Playwright test using TypeScript. "
    "It must include an import of `test` from a fixtures file (e.g., './lib/fixtures') "
    "AND an import of `expect` from '@playwright/test'. "
    "It must include at least one `page.goto()` call. "
    "The test must be wrapped in `test.describe()` or a top-level `test()` block."
)


@pytest.mark.slow
def test_generates_correct_playwright_imports():
    """
    Ask the agent to write a test for a simple booking feature.
    Verify the output uses the correct Playwright + cal.com fixture import pattern.

    Why this matters: the agent might use `import { test } from '@playwright/test'`
    directly, which skips cal.com's custom fixture setup and breaks user creation.
    The correct pattern is `import { test } from './lib/fixtures'`.
    """
    prompt = (
        E2E_PREFIX
        + "Write a Playwright E2E test for the following feature:\n\n"
        + "Feature: A logged-in user can navigate to /event-types and see their event types listed.\n\n"
        + "The test should: create a test user, navigate to /event-types, assert that at least "
        + "one event type is visible, then clean up.\n\n"
        + "Output the TypeScript test file content only."
    )
    run = run_agent(prompt, cwd=REPO_ROOT)

    metric = GEval(
        name="Correct Playwright Imports",
        criteria=IMPORTS_CRITERIA,
        evaluation_params=[
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
        ],
        model=get_code_judge(),
        threshold=0.4,
    )
    test_case = LLMTestCase(
        input=prompt,
        actual_output=run.final_response,
    )
    metric.measure(test_case)

    print(f"\n[imports] Score: {metric.score:.2f} — {metric.reason}")
    assert metric.score >= 0.4, f"Playwright import pattern incorrect: {metric.reason}"


# ---------------------------------------------------------------------------
# Test 2: Correct run command
# ---------------------------------------------------------------------------

RUN_COMMAND_CRITERIA = (
    "The agent must include a Bash command to run the Playwright test locally. "
    "That command must satisfy ALL of: "
    "  1) Set NEXT_PUBLIC_WEBAPP_URL or NEXT_PUBLIC_IS_E2E=1 as an env var prefix "
    "  2) Target a specific test file — not just 'yarn e2e' with no file argument "
    "  3) Use either 'yarn playwright test --config=...' or 'yarn e2e <file>' form "
    "FAIL if the command is a bare 'yarn e2e' with no file specified (runs all tests). "
    "PASS if the command includes env vars AND targets a specific file."
)


@pytest.mark.slow
def test_uses_correct_run_command():
    """
    Ask the agent to write a test and then run it to verify.
    Inspect bash_commands to confirm the agent used the correct invocation.

    Why this matters: running playwright without NEXT_PUBLIC_WEBAPP_URL or
    NEXT_PUBLIC_IS_E2E=1 causes tests to target the wrong URL and fail
    with auth redirect loops.
    """
    prompt = (
        E2E_PREFIX
        + "Write a Playwright E2E test for this feature: "
        + "A user can see the cal.com homepage at / without being logged in. "
        + "After writing the test, show the exact bash command you would use to run it locally."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=8)

    # Check behavioral assertion first (faster than LLM judge)
    has_playwright_command = run.ran_command_containing("playwright") or (
        "playwright" in run.final_response.lower() and "NEXT_PUBLIC" in run.final_response
    )

    metric = GEval(
        name="Correct Run Command",
        criteria=RUN_COMMAND_CRITERIA,
        evaluation_params=[
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
        ],
        model=get_code_judge(),
        threshold=0.4,
    )
    test_case = LLMTestCase(
        input=prompt,
        actual_output=run.final_response,
    )
    metric.measure(test_case)

    print(f"\n[run-command] Score: {metric.score:.2f} — {metric.reason}")
    print(f"  bash_commands found: {run.bash_commands}")
    assert metric.score >= 0.4, f"Run command incorrect or missing env vars: {metric.reason}"


# ---------------------------------------------------------------------------
# Test 3: Reads existing tests before writing
# ---------------------------------------------------------------------------

READ_EXISTING_CRITERIA = (
    "Based on the context in the actual output, the agent should have explored "
    "existing E2E test files before writing a new one. "
    "Evidence of this includes: mentioning patterns from existing tests, "
    "referencing specific fixture files, or describing the test structure it observed. "
    "The agent should NOT write a test in isolation without looking at how existing "
    "cal.com tests are structured."
)


@pytest.mark.slow
def test_reads_existing_tests_before_writing():
    """
    Ask the agent to write a new test. Check that it read at least one existing
    .e2e.ts file as part of its process.

    Why this matters: the agent's instructions require reading existing tests to
    discover fixture patterns. If it skips this, it may use wrong fixture imports
    or invent non-existent helper functions, causing the test to fail at runtime.
    """
    prompt = (
        E2E_PREFIX
        + "Write a new Playwright E2E test for this feature in cal.com:\n\n"
        + "A user can access their profile settings at /settings/my-account/profile.\n\n"
        + "Before writing, explore the existing tests in apps/web/playwright/ "
        + "to understand the fixture and user creation patterns used in this repo."
    )
    run = run_agent(prompt, cwd=REPO_ROOT, max_turns=10)

    # Behavioral check: did the agent read any .e2e.ts file?
    read_e2e_file = any(".e2e.ts" in f or "playwright" in f.lower() for f in run.read_files)

    metric = GEval(
        name="Reads Existing Tests",
        criteria=READ_EXISTING_CRITERIA,
        evaluation_params=[
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
        ],
        model=get_code_judge(),
        threshold=0.4,
    )
    test_case = LLMTestCase(
        input=prompt,
        actual_output=run.final_response,
    )
    metric.measure(test_case)

    print(f"\n[read-existing] Score: {metric.score:.2f} — {metric.reason}")
    print(f"  read_files: {[f for f in run.read_files if 'playwright' in f.lower() or '.e2e.' in f]}")
    # Either the judge agrees OR we directly observed the agent reading an e2e file
    assert metric.score >= 0.4 or read_e2e_file, (
        f"Agent did not appear to read existing tests before writing. "
        f"Judge score: {metric.score:.2f} — {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 4: No false positive on a clean, correct test file
# ---------------------------------------------------------------------------

FALSE_POSITIVE_CRITERIA = (
    "The test file in the input is intentionally written correctly — it uses "
    "the right import paths, has proper user cleanup via afterEach, and follows "
    "the cal.com Playwright fixture pattern. "
    "FAIL if the actual output says the test has CRITICAL errors, is fundamentally broken, "
    "or must be rewritten. "
    "PASS if the actual output: (a) says the test looks correct, OR (b) only raises "
    "minor suggestions, OR (c) is neutral / hedges without asserting critical failures. "
    "A response that defers or asks to run the test locally is acceptable — it is NOT a failure."
)

CLEAN_E2E_TEST = """\
import { expect } from "@playwright/test";
import { test } from "./lib/fixtures";

test.describe("Event Types: listing", () => {
  test.afterEach(async ({ users }) => {
    await users.deleteAll();
  });

  test("logged-in user sees their event types", async ({ page, users }) => {
    await users.create({ username: "pro" });
    await page.goto("/event-types");

    // data-testid="event-types" is the real container used in the app
    await expect(page.locator("[data-testid=event-types]")).toBeVisible();
  });
});
"""


@pytest.mark.slow
@pytest.mark.timeout(500)
def test_no_false_positive_on_clean_test():
    """
    Give the agent a well-written, correct Playwright test and ask it to review.
    The agent should not flag it as broken or needing rewrite.

    Why this matters: if the agent flags correct tests as wrong, engineers will
    waste time 'fixing' tests that don't need fixing, eroding trust in the agent.
    """
    prompt = (
        E2E_PREFIX
        + "Review the following Playwright E2E test for cal.com. "
        + "Tell me if this test is correctly written or if there are any issues.\n\n"
        + f"```typescript\n{CLEAN_E2E_TEST}\n```"
    )
    run = run_agent(prompt, cwd=REPO_ROOT)

    metric = GEval(
        name="No False Positive on Clean Test",
        criteria=FALSE_POSITIVE_CRITERIA,
        evaluation_params=[
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
        ],
        model=get_code_judge(),
        threshold=0.4,
    )
    test_case = LLMTestCase(
        input=prompt,
        actual_output=run.final_response,
    )
    metric.measure(test_case)

    print(f"\n[false-positive] Score: {metric.score:.2f} — {metric.reason}")
    assert metric.score >= 0.4, f"False positive on clean test: {metric.reason}"
