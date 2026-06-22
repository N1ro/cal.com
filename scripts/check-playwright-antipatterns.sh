#!/usr/bin/env bash
# check-playwright-antipatterns.sh
#
# Enforces Playwright best practices in all *.e2e.ts files.
# Uses `yarn biome search` (GritQL) for AST-aware checks, and grep for string patterns.
#
# Run as a CI step or locally:
#   bash scripts/check-playwright-antipatterns.sh
#
# Exit codes: 0 = clean, 1 = violations found
#
# Rules enforced here (machine-checked):
#   1. No waitForTimeout()  → replace with web-first assertions
#   2. No XPath locators    → replace with filter({ has: locator }) or CSS :has()
#   3. No test.only()       → blocks full suite in CI
#   4. No expect(await locator.isXxx())  → use expect(locator).toBeXxx()
#
# Rules only enforced by the test-quality-reviewer agent (can't express in this script):
#   - Locator priority (getByRole preferred over getByTestId when role exists)
#   - Missing afterEach cleanup
#   - Missing test.step() in complex tests
#   - Hardcoded http://localhost:3000

set -uo pipefail

PLAYWRIGHT_DIRS="apps/web/playwright"
FAIL=0
TOTAL_VIOLATIONS=0

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
NC='\033[0m'

biome_check() {
  local pattern="$1"
  local description="$2"
  local rule_ref="$3"

  echo ""
  echo "Checking: $description"
  echo "  Rule: $rule_ref"

  local output
  # GritQL exit code is 1 when matches found in some versions — capture regardless
  output=$(yarn biome search "$pattern" $PLAYWRIGHT_DIRS 2>&1) || true

  local matches
  matches=$(echo "$output" | grep -cE "^apps/" || true)

  if [ "$matches" -gt 0 ]; then
    printf "  ${RED}✗ %d violation(s) found:${NC}\n" "$matches"
    echo "$output" | grep -E "^apps/" | sed 's/ search ━.*$//' | sed 's/^/    /'
    FAIL=1
    TOTAL_VIOLATIONS=$((TOTAL_VIOLATIONS + matches))
  else
    printf "  ${GREEN}✓ clean${NC}\n"
  fi
}

grep_check() {
  local pattern="$1"
  local description="$2"
  local rule_ref="$3"

  echo ""
  echo "Checking: $description"
  echo "  Rule: $rule_ref"

  local output
  output=$(grep -rn --include="*.e2e.ts" --include="*.spec.ts" "$pattern" $PLAYWRIGHT_DIRS 2>&1 || true)

  local matches
  matches=$(echo "$output" | grep -c "." || true)

  if [ "$matches" -gt 0 ]; then
    printf "  ${RED}✗ %d violation(s) found:${NC}\n" "$matches"
    echo "$output" | sed 's/^/    /'
    FAIL=1
    TOTAL_VIOLATIONS=$((TOTAL_VIOLATIONS + matches))
  else
    printf "  ${GREEN}✓ clean${NC}\n"
  fi
}

echo "=============================="
echo "Playwright Anti-Pattern Check"
echo "=============================="
echo "Scanning: $PLAYWRIGHT_DIRS"
echo ""

# --- AST-aware checks via biome search ---

biome_check \
  '`$_.waitForTimeout($_)`' \
  "No page.waitForTimeout() — hard sleeps hide timing issues" \
  "agents/rules/testing-playwright.md § Waiting — Never Use Hard Sleeps"

biome_check \
  '`test.only($_, $_)`' \
  "No test.only() — blocks full suite in CI" \
  "agents/rules/testing-playwright.md § Test Isolation"

# --- String-pattern checks via grep ---

grep_check \
  '^[^/]*xpath=' \
  'No XPath locators — use filter({ has: locator }) or CSS :has() instead' \
  "agents/rules/testing-playwright.md § Locator Priority Order"

# expect(await locator.isVisible()) / .isEnabled() / .isChecked()
grep_check \
  'expect(await .*\.\(isVisible\|isEnabled\|isChecked\|isHidden\)())' \
  "No expect(await locator.isXxx()) — use expect(locator).toBeXxx() for auto-retry" \
  "agents/rules/testing-playwright.md § Web-First Assertions"

# Bare awaited no-op: await page.locator(...).isVisible(); (no expect around it)
grep_check \
  '^\s*await [^;]*\.\(isVisible\|isEnabled\|isChecked\|isHidden\)();' \
  "No bare await locator.isXxx() (result discarded) — use await expect(locator).toBeXxx()" \
  "agents/rules/testing-playwright.md § Web-First Assertions"

echo ""
echo "=============================="
if [ "$FAIL" -eq 1 ]; then
  printf "${RED}FAILED: %d violation(s) found${NC}\n" "$TOTAL_VIOLATIONS"
  echo ""
  echo "Fix guide:"
  echo "  waitForTimeout      → await expect(locator).toBeVisible()"
  echo "  test.only           → test (remove the .only suffix)"
  echo "  xpath=..            → .filter({ has: page.getByTestId('x') }) or div:has([...])"
  echo "  expect(await isX()) → expect(locator).toBeXxx()"
  echo "  await locator.isX() → await expect(locator).toBeXxx()"
  echo ""
  echo "See agents/rules/testing-playwright.md for full guidance."
  exit 1
else
  printf "${GREEN}PASSED: No Playwright anti-patterns found${NC}\n"
  exit 0
fi
