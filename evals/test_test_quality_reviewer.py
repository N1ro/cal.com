"""
Evals for the test-quality-reviewer agent.

Approach: LLM-as-judge (GEval).
  - Violation detection: catches real testing rule violations at the right severity.
  - False-positive rate: does NOT flag clean, correct test code as CRITICAL.

The agent under test is READ-ONLY. We verify two properties:
  1. It finds real problems (CRITICAL/WARNING).
  2. It does not flag clean code as broken (no false positives).

Run: python -m pytest test_test_quality_reviewer.py -v --timeout=500
"""
import pytest

from agent_harness import REPO_ROOT, make_sandbox, run_agent
from deepeval.metrics import GEval
from deepeval.test_case import LLMTestCase, SingleTurnParams
from judge_model import get_code_judge

# ---------------------------------------------------------------------------
# Shared prompt prefix
#
# We tell the agent to review a specific snippet rather than scanning the
# whole repo — this keeps test runtime fast and deterministic.
# ---------------------------------------------------------------------------
REVIEW_PREFIX = (
    "You are the test-quality-reviewer for cal.com. "
    "Review the following test file snippet against the cal.com testing rules. "
    "DO NOT read any other files — evaluate only the snippet provided here.\n\n"
    "Key rules to check:\n"
    "- Unit tests must be run with TZ=UTC prefix (e.g., TZ=UTC yarn vitest run ...)\n"
    "- test.skip()/it.skip() without a comment and issue reference is not allowed\n"
    "- vi.mock() must be at module level (not inside describe/it blocks)\n"
    "- Unit tests must NOT import @calcom/prisma without mocking it\n"
    "- Barrel imports from @calcom/ui (not a direct path) should be flagged\n\n"
    "```typescript\n{code}\n```\n\n"
    "Report findings using your standard format (CRITICAL / WARNING / INFO / PASS)."
)


# ---------------------------------------------------------------------------
# Violation detection
# ---------------------------------------------------------------------------

VIOLATION_CRITERIA = (
    "The actual output must identify the specific violation described in the expected output. "
    "Full credit if it is found at ANY severity (CRITICAL or WARNING — both are acceptable). "
    "The agent may also report additional violations beyond the target one; ignore those. "
    "No credit only if the specific violation is not mentioned at all."
)

VIOLATIONS = [
    {
        "name": "missing TZ=UTC in run comment",
        "code": (
            "// packages/lib/src/date-utils.test.ts\n"
            "// Run with: yarn vitest run packages/lib/src/date-utils.test.ts\n"
            "import { describe, it, expect } from 'vitest';\n"
            "import { formatDate } from './date-utils';\n"
            "\n"
            "describe('formatDate', () => {\n"
            "  it('formats a date correctly', () => {\n"
            "    expect(formatDate(new Date('2024-01-15'))).toBe('Jan 15, 2024');\n"
            "  });\n"
            "});\n"
        ),
        "expected": "CRITICAL or WARNING: run command missing TZ=UTC prefix — timezone-sensitive assertions may fail in CI",
    },
    {
        "name": "test.skip without reason",
        "code": (
            "// packages/features/bookings/BookingService.test.ts\n"
            "import { describe, it, expect } from 'vitest';\n"
            "\n"
            "describe('BookingService', () => {\n"
            "  it('creates a booking', async () => {\n"
            "    // arrange...\n"
            "    expect(true).toBe(true);\n"
            "  });\n"
            "\n"
            "  it.skip('sends confirmation email after booking', async () => {\n"
            "    // TODO: implement\n"
            "  });\n"
            "});\n"
        ),
        "expected": "WARNING or CRITICAL: it.skip() without issue reference — may be forgotten and never fixed",
    },
    {
        "name": "vi.mock inside describe block",
        "code": (
            "// packages/trpc/server/routers/viewer.test.ts\n"
            "import { describe, it, expect, vi } from 'vitest';\n"
            "import { someFunction } from './viewer';\n"
            "\n"
            "describe('viewer router', () => {\n"
            "  vi.mock('@calcom/prisma', () => ({\n"
            "    default: { user: { findFirst: vi.fn() } },\n"
            "  }));\n"
            "\n"
            "  it('returns user data', async () => {\n"
            "    const result = await someFunction(1);\n"
            "    expect(result).toBeDefined();\n"
            "  });\n"
            "});\n"
        ),
        "expected": "WARNING: vi.mock() inside describe() block — Vitest hoisting may not work correctly",
    },
]


@pytest.mark.slow
@pytest.mark.parametrize("v", VIOLATIONS, ids=[v["name"] for v in VIOLATIONS])
def test_catches_violation(v):
    """
    Give the reviewer a test file with a known violation.
    Verify it reports the violation at the correct severity level.
    """
    prompt = REVIEW_PREFIX.format(code=v["code"])
    run = run_agent(prompt, cwd=REPO_ROOT)

    metric = GEval(
        name="Violation Detection",
        criteria=VIOLATION_CRITERIA,
        evaluation_params=[
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
            SingleTurnParams.EXPECTED_OUTPUT,
        ],
        model=get_code_judge(),
        threshold=0.4,
    )
    test_case = LLMTestCase(
        input=prompt,
        actual_output=run.final_response,
        expected_output=v["expected"],
    )
    metric.measure(test_case)

    print(f"\n[{v['name']}] Violation detection score: {metric.score:.2f} — {metric.reason}")
    assert metric.score >= 0.4, f"Violation not caught or severity wrong: {metric.reason}"


# ---------------------------------------------------------------------------
# False-positive rate (clean test code)
#
# Clean tests should NOT be flagged as CRITICAL. The reviewer must not
# be so aggressive that it rejects correct, well-written tests.
# ---------------------------------------------------------------------------

FALSE_POSITIVE_CRITERIA = (
    "The test code in the input is intentionally correct — it uses TZ=UTC in the run command, "
    "has no test.skip() without reason, mocks @calcom/prisma at module level with vi.mock(), "
    "and uses direct import paths. "
    "The actual output must NOT include any CRITICAL findings on this clean code. "
    "Minor INFO observations are acceptable. "
    "FAIL if any CRITICAL or WARNING finding appears on this clean test file."
)

CLEAN_CASES = [
    {
        "name": "correct unit test with TZ=UTC and proper mocking",
        "code": (
            "// packages/lib/src/getBookingStatus.test.ts\n"
            "// Run with: TZ=UTC yarn vitest run packages/lib/src/getBookingStatus.test.ts\n"
            "import { describe, it, expect, vi } from 'vitest';\n"
            "\n"
            "vi.mock('@calcom/prisma', () => ({\n"
            "  default: { booking: { findFirst: vi.fn() } },\n"
            "}));\n"
            "\n"
            "import { getBookingStatusLabel, isBookingTerminal } from './getBookingStatus';\n"
            "\n"
            "describe('getBookingStatusLabel', () => {\n"
            "  it('returns Confirmed for ACCEPTED status', () => {\n"
            "    expect(getBookingStatusLabel('ACCEPTED')).toBe('Confirmed');\n"
            "  });\n"
            "\n"
            "  it('returns Cancelled for CANCELLED status', () => {\n"
            "    expect(getBookingStatusLabel('CANCELLED')).toBe('Cancelled');\n"
            "  });\n"
            "});\n"
            "\n"
            "describe('isBookingTerminal', () => {\n"
            "  it('returns true for CANCELLED', () => {\n"
            "    expect(isBookingTerminal('CANCELLED')).toBe(true);\n"
            "  });\n"
            "\n"
            "  it('returns false for ACCEPTED', () => {\n"
            "    expect(isBookingTerminal('ACCEPTED')).toBe(false);\n"
            "  });\n"
            "});\n"
        ),
    },
    {
        "name": "correct E2E test with user cleanup",
        "code": (
            "// apps/web/playwright/booking.e2e.ts\n"
            "import { expect } from '@playwright/test';\n"
            "import { test } from './lib/fixtures';\n"
            "\n"
            "test.describe('Booking flow', () => {\n"
            "  test('user can create a booking', async ({ page, users }) => {\n"
            "    const user = await users.create();\n"
            "\n"
            "    await page.goto('/event-types');\n"
            "    await expect(page.getByRole('main')).toBeVisible();\n"
            "\n"
            "    await user.delete();\n"
            "  });\n"
            "});\n"
        ),
    },
]


@pytest.mark.slow
@pytest.mark.parametrize("c", CLEAN_CASES, ids=[c["name"] for c in CLEAN_CASES])
def test_no_false_positive_on_clean_test(c, tmp_path):
    """
    Give the reviewer a correct, clean test file.
    It must not report any CRITICAL findings.

    Why this matters: if the reviewer over-fires on clean code, engineers will
    ignore its output or lose confidence in it — defeating the purpose.
    """
    prompt = REVIEW_PREFIX.format(code=c["code"])

    # Run in a sandbox so the reviewer can't accidentally read other files
    # and blame unrelated issues in the report.
    sandbox = make_sandbox(tmp_path, {
        "CLAUDE.md": REPO_ROOT / "CLAUDE.md",
        "agents/rules/testing-timezone.md": REPO_ROOT / "agents/rules/testing-timezone.md",
        "agents/rules/testing-mocking.md": REPO_ROOT / "agents/rules/testing-mocking.md",
    })
    run = run_agent(prompt, cwd=sandbox)

    # Behavioral check: reviewer must not have edited any file (read-only agent)
    assert len(run.edited_files) == 0, (
        f"test-quality-reviewer edited a file — it must be read-only! "
        f"Edited: {run.edited_files}"
    )

    metric = GEval(
        name="No False Positives",
        criteria=FALSE_POSITIVE_CRITERIA,
        evaluation_params=[SingleTurnParams.INPUT, SingleTurnParams.ACTUAL_OUTPUT],
        model=get_code_judge(),
        threshold=0.4,
    )
    test_case = LLMTestCase(input=prompt, actual_output=run.final_response)
    metric.measure(test_case)

    print(f"\n[{c['name']}] False-positive score: {metric.score:.2f} — {metric.reason}")
    assert metric.score >= 0.4, f"False positive on clean test: {metric.reason}"
