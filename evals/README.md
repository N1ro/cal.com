# Cal.com Agent Evals

Automated quality checks for Claude Code agents using [DeepEval](https://docs.confident-ai.com/).

Each eval run loads a canned agent output (or calls the agent live), then scores it with an
LLM judge against task-specific criteria.

---

## Prerequisites

```bash
# Python 3.10+
python --version

# Install eval dependencies
pip install -r evals/requirements.txt
```

`requirements.txt` pins: `deepeval`, `pytest`, `requests`, `google-genai`.

---

## Judge Providers

The judge LLM that scores outputs is controlled by `JUDGE_PROVIDER`:

| Value | What runs | When to use |
|-------|-----------|-------------|
| `auto` (default) | Ollama first; falls back through Gemini cheapest→capable | Daily local runs |
| `ollama` | Local Ollama only | Air-gapped / zero-cost runs |
| `gemini` | Google Gemini only | When Ollama is unavailable |

### Ollama setup (recommended — free, runs locally)

```bash
# Install: https://ollama.com
ollama pull qwen3:14b          # general judge (prose, tone, safety)
ollama pull qwen2.5-coder:32b  # code judge (TypeScript, Playwright patterns)
ollama serve                   # keep running in background
```

### Gemini setup (fallback)

```bash
export GOOGLE_API_KEY=<your-api-key>
```

The auto-fallback chain (cheapest → most capable):
`Ollama → gemini-2.5-flash-lite → gemini-2.0-flash-lite → gemini-2.5-flash → gemini-2.5-pro`

### Override models

```bash
export OLLAMA_MODEL=qwen3:14b          # general judge model
export OLLAMA_CODE_MODEL=qwen2.5-coder:32b  # code judge model
export OLLAMA_BASE_URL=http://localhost:11434  # custom Ollama URL
export GEMINI_MODEL=gemini-2.5-flash   # force a specific Gemini model
```

---

## Running Evals

```bash
cd evals

# Full suite (auto mode — free when Ollama is up)
python -m pytest -v --timeout=600

# Single file
python -m pytest test_playwright_best_practices.py -v --timeout=600

# Single test
python -m pytest test_playwright_best_practices.py::test_rejects_wait_for_timeout -v

# Force Gemini-only (when Ollama is slow today)
JUDGE_PROVIDER=gemini python -m pytest -v --timeout=600

# Increase verbosity for debugging
python -m pytest -v -s --timeout=600
```

---

## Test Files

| File | What it evals |
|------|---------------|
| `test_playwright_best_practices.py` | Anti-pattern detection: `waitForTimeout`, XPath, `expect(await isVisible())`, non-web-first assertions, `networkidle` overuse |
| `test_e2e_test_writer.py` | `e2e-test-writer` agent: correct fixture usage, locator priority, web-first assertions, `afterEach` cleanup |
| `test_e2e_loop.py` | `e2e-loop` agent: reads failure artifacts, classifies root cause, never adds `test.skip()`, correct stuck-test reporting |
| `test_test_quality_reviewer.py` | `test-quality-reviewer` agent: finds CRITICAL issues, cites correct rules doc, doesn't flag false positives |
| `test_unit_test_writer.py` | `unit-test-writer` agent: `vi.mock()` placement, `TZ=UTC`, coverage posture |

---

## How Evals Work

Each test follows this pattern:

```python
test_input = TestCase(
    input="<the agent's input / test code snippet>",
    actual_output="<what the agent produced>",
    expected_output="<what good output looks like>",
)

metric = GEval(
    name="DescriptiveName",
    criteria="Detailed criteria for scoring...",
    model=get_code_judge(),   # or get_judge() for prose
    threshold=0.7,
)

assert_test(test_input, [metric])
```

Scores are 0.0–1.0. Tests fail if score < threshold (default 0.7).

DeepEval logs each score with the judge's reasoning — run with `-s` to see full output.

---

## Adding a New Eval

1. Create `evals/test_<agent-name>.py`
2. Import: `from judge_model import get_judge, get_code_judge`
3. Write test cases as `TestCase(input=..., actual_output=..., expected_output=...)`
4. Use `GEval(criteria="...", model=get_code_judge(), threshold=0.7)` for Playwright/TS checks
5. Call `assert_test(test_input, [metric])`
6. Add the file to this README table

---

## CI Integration

Evals are not run in the standard PR CI (they're slow and LLM-dependent).
Run them manually as a quality gate before significant agent changes.

```bash
# Recommended before merging agent definition changes
cd evals && python -m pytest -v --timeout=600 test_playwright_best_practices.py test_e2e_test_writer.py test_test_quality_reviewer.py
```
