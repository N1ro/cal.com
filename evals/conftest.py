"""
Pytest config for DeepEval agent evals.

Requirements:
- claude CLI installed and authenticated
- Ollama running locally (default, free), OR GOOGLE_API_KEY set for Gemini fallback

Judge provider (JUDGE_PROVIDER env):
  auto   (default) — Ollama first, then Gemini cheapest-first if Ollama fails
  ollama           — Ollama only
  gemini           — Gemini only (requires GOOGLE_API_KEY)

Run: cd evals && python -m pytest -v --timeout=600
"""
import os
import subprocess
import sys
from pathlib import Path

# region Setup — telemetry opt-out and sys.path
# ---------------------------------------------------------------------------
# DeepEval by default phones home to Confident AI (their hosted platform)
# every time you run a test. We don't want that — we run fully local.
# Setting this env var BEFORE the deepeval import disables all telemetry.
#
# Must be set before any `import deepeval` statement anywhere — that's why
# it's at module level here in conftest.py, which pytest loads first.
# ---------------------------------------------------------------------------
os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
# Disable DeepEval's 180s internal asyncio timeout per task — Ollama on complex
# prompts (long eval criteria + long agent output) can exceed this legitimately.
os.environ.setdefault("DEEPEVAL_DISABLE_TIMEOUTS", "YES")

# Make agent_harness.py and judge_model.py importable from test files.
# They live in the same directory as conftest.py (evals/).
# sys.path.insert(0, ...) = prepend to the module search path so our local
# modules take priority over any installed packages with the same name.
# Java equivalent: adding to the classpath. TS equivalent: paths in tsconfig.
sys.path.insert(0, str(Path(__file__).parent))

import pytest
# endregion


# region pytest hooks — what runs before/after the test session
# ---------------------------------------------------------------------------
# pytest_configure: called once before collection. We use it to register
# the @pytest.mark.slow marker so pytest doesn't warn about unknown marks.
#
# pytest_sessionstart: called once before any test runs. We use it as a
# pre-flight check — fail loudly and immediately if the environment isn't
# ready, rather than having tests fail with cryptic errors.
#
# These are pytest "plugin hooks" — if you define a function with the right
# name in conftest.py, pytest automatically calls it at the right lifecycle
# moment. Similar to Jest's globalSetup / beforeAll at suite level.
# ---------------------------------------------------------------------------
def pytest_configure(config):
    # Register the custom marker so `pytest -m slow` works correctly
    config.addinivalue_line("markers", "slow: real agent + LLM judge calls (~30-120s each)")


def pytest_sessionstart(session):
    # Check 1: claude CLI must be installed and authenticated
    result = subprocess.run(["claude", "--version"], capture_output=True, text=True)
    if result.returncode != 0:
        print("\nERROR: claude CLI not found or not authenticated.", file=sys.stderr)
        pytest.exit("claude CLI unavailable — run: claude --version", returncode=1)

    # Check 2: validate judge provider configuration
    # Default is "auto": Ollama first, Gemini fallback chain if Ollama fails.
    # This means the suite always works as long as at least one provider is available.
    provider = os.getenv("JUDGE_PROVIDER", "auto").lower()
    import requests as _req

    if provider == "gemini":
        if not os.getenv("GOOGLE_API_KEY"):
            print("\nERROR: GOOGLE_API_KEY not set. Required when JUDGE_PROVIDER=gemini.", file=sys.stderr)
            pytest.exit("GOOGLE_API_KEY required for Gemini judge", returncode=1)

    elif provider == "ollama":
        try:
            _req.get("http://localhost:11434", timeout=3)
        except Exception:
            print("\nERROR: Ollama not reachable. Start it: ollama serve", file=sys.stderr)
            print("Or use: JUDGE_PROVIDER=auto (Gemini fallback) or JUDGE_PROVIDER=gemini", file=sys.stderr)
            pytest.exit("Ollama unavailable — run: ollama serve", returncode=1)

    else:  # auto (default)
        ollama_up = True
        try:
            _req.get("http://localhost:11434", timeout=3)
        except Exception:
            ollama_up = False

        has_key = bool(os.getenv("GOOGLE_API_KEY"))

        if not ollama_up and not has_key:
            print("\nERROR: Ollama is down and GOOGLE_API_KEY is not set.", file=sys.stderr)
            print("  Start Ollama:   ollama serve", file=sys.stderr)
            print("  Or set:         export GOOGLE_API_KEY=...", file=sys.stderr)
            pytest.exit("No judge provider available", returncode=1)

        if not ollama_up:
            print("\n[judge] Ollama unavailable — will use Gemini fallback chain.", file=sys.stderr)
        if not has_key:
            print("\n[judge] GOOGLE_API_KEY not set — Gemini fallback disabled.", file=sys.stderr)
# endregion
