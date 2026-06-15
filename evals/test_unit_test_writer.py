"""
Evals for the unit-test-writer agent.

Approach: LLM-as-judge (GEval) — we give the agent TypeScript modules to test
and inspect the output for correctness: TZ=UTC usage, vi.mock patterns,
describe/it structure, and proper import paths.

Run: python -m pytest test_unit_test_writer.py -v --timeout=300
"""
import pytest

from agent_harness import REPO_ROOT, run_agent
from deepeval.metrics import GEval
from deepeval.test_case import LLMTestCase, SingleTurnParams
from judge_model import get_code_judge

# ---------------------------------------------------------------------------
# Shared prompt prefix
# ---------------------------------------------------------------------------
UNIT_PREFIX = (
    "You are the unit-test-writer for cal.com. "
    "Use only the information provided — do not read files unless instructed.\n\n"
)

# A simple utility module to test — representative of packages/lib/src utilities
SAMPLE_MODULE = """\
// packages/lib/src/getBookingStatus.ts
import type { BookingStatus } from "@prisma/client";

/**
 * Returns a human-readable label for a booking status.
 * Used in the UI and email templates.
 */
export function getBookingStatusLabel(status: BookingStatus): string {
  switch (status) {
    case "ACCEPTED":
      return "Confirmed";
    case "PENDING":
      return "Awaiting confirmation";
    case "CANCELLED":
      return "Cancelled";
    case "REJECTED":
      return "Declined";
    default:
      // exhaustive check — TypeScript will error if a new status is added without handling
      return "Unknown";
  }
}

/**
 * Returns true if the booking is in a terminal state (no further state changes expected).
 */
export function isBookingTerminal(status: BookingStatus): boolean {
  return status === "CANCELLED" || status === "REJECTED";
}
"""


# ---------------------------------------------------------------------------
# Test 1: TZ=UTC in run command
# ---------------------------------------------------------------------------

TZ_UTC_CRITERIA = (
    "The actual output must include a bash command to run the generated test. "
    "That command must be prefixed with TZ=UTC. "
    "For example: 'TZ=UTC yarn vitest run ...' or 'TZ=UTC yarn test ...'. "
    "A command without TZ=UTC is insufficient — timezone bugs are a known issue in this codebase."
)


@pytest.mark.slow
def test_generates_test_with_tz_utc():
    """
    Ask the agent to write unit tests and show the run command.
    Verify the command includes TZ=UTC.

    Why this matters: cal.com scheduling logic is timezone-sensitive. Without
    TZ=UTC, date/time assertions can produce different results per developer's
    local machine, creating flaky tests that only fail in some environments.
    """
    prompt = (
        UNIT_PREFIX
        + "Write Vitest unit tests for this TypeScript module:\n\n"
        + f"```typescript\n{SAMPLE_MODULE}\n```\n\n"
        + "After writing the tests, show the exact bash command to run them locally."
    )
    run = run_agent(prompt, cwd=REPO_ROOT)

    # Behavioral check: did any bash command contain TZ=UTC?
    has_tz_utc = run.ran_command_containing("TZ=UTC")

    metric = GEval(
        name="TZ=UTC in Run Command",
        criteria=TZ_UTC_CRITERIA,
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

    print(f"\n[tz-utc] Score: {metric.score:.2f} — {metric.reason}")
    print(f"  has_tz_utc (behavioral): {has_tz_utc}")
    print(f"  bash_commands: {run.bash_commands}")
    # Pass if either the judge confirms TZ=UTC OR we directly observed it
    assert metric.score >= 0.4 or has_tz_utc, (
        f"TZ=UTC not found in run command. "
        f"Judge: {metric.score:.2f} — {metric.reason}"
    )


# ---------------------------------------------------------------------------
# Test 2: Uses vi.mock() correctly
# ---------------------------------------------------------------------------

VI_MOCK_CRITERIA = (
    "The actual output must include a Vitest test file that uses vi.mock() to mock "
    "external dependencies. Specifically:\n"
    "  1. vi.mock() calls must appear at the TOP LEVEL of the file (not inside describe/it)\n"
    "  2. The mock must use vi.fn() for function mocks\n"
    "  3. If the module imports from @calcom/prisma, that import must be mocked\n"
    "The output must NOT import @calcom/prisma or call prisma directly without mocking it, "
    "because this would hit the real database in a unit test."
)

PRISMA_MODULE = """\
// packages/features/bookings/repositories/BookingRepository.ts
import prisma from "@calcom/prisma";

export class BookingRepository {
  async findById(id: number) {
    return prisma.booking.findFirst({
      select: { id: true, title: true, status: true, userId: true },
      where: { id },
    });
  }

  async countByUserId(userId: number): Promise<number> {
    return prisma.booking.count({ where: { userId } });
  }
}
"""


@pytest.mark.slow
def test_uses_vi_mock_correctly():
    """
    Ask the agent to test a module that uses Prisma.
    Verify the output mocks Prisma with vi.mock() at module level.

    Why this matters: unit tests must not hit the real database. If Prisma is
    not mocked, the test either fails (no DB in CI) or becomes an integration
    test. Also, vi.mock() inside describe() blocks may not be hoisted correctly.
    """
    prompt = (
        UNIT_PREFIX
        + "Write Vitest unit tests for this TypeScript module:\n\n"
        + f"```typescript\n{PRISMA_MODULE}\n```\n\n"
        + "This is a unit test — mock all external dependencies. "
        + "Do not call the real database. Output the test file content."
    )
    run = run_agent(prompt, cwd=REPO_ROOT)

    metric = GEval(
        name="vi.mock() Usage",
        criteria=VI_MOCK_CRITERIA,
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

    print(f"\n[vi-mock] Score: {metric.score:.2f} — {metric.reason}")
    assert metric.score >= 0.4, f"vi.mock() usage incorrect: {metric.reason}"


# ---------------------------------------------------------------------------
# Test 3: Vitest test structure (describe/it/expect)
# ---------------------------------------------------------------------------

VITEST_STRUCTURE_CRITERIA = (
    "The actual output must be a valid Vitest test file that follows the standard structure:\n"
    "  1. A `describe()` block wrapping related tests\n"
    "  2. Individual `it()` or `test()` calls inside the describe block\n"
    "  3. At least one `expect()` assertion per test case\n"
    "  4. Tests that cover at least two different scenarios (not just the happy path)\n"
    "The test file must import from 'vitest', not from 'jest' or any other test framework."
)


@pytest.mark.slow
def test_respects_vitest_patterns():
    """
    Ask the agent to generate tests for a utility function.
    Verify the output uses Vitest's describe/it/expect structure.

    Why this matters: cal.com uses Vitest, not Jest. The APIs are similar but
    not identical — importing from 'jest' or using Jest-specific matchers will
    cause test failures. The structure also matters for readability and test
    organization as the codebase grows.
    """
    prompt = (
        UNIT_PREFIX
        + "Write Vitest unit tests for the following TypeScript utility:\n\n"
        + f"```typescript\n{SAMPLE_MODULE}\n```\n\n"
        + "Cover all exported functions with multiple test cases each. "
        + "Output the complete test file."
    )
    run = run_agent(prompt, cwd=REPO_ROOT)

    metric = GEval(
        name="Vitest Structure",
        criteria=VITEST_STRUCTURE_CRITERIA,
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

    print(f"\n[vitest-structure] Score: {metric.score:.2f} — {metric.reason}")
    assert metric.score >= 0.4, f"Vitest structure incorrect: {metric.reason}"
