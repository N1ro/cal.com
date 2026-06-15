"""
Provider-selectable LLM judge for DeepEval metrics.

Two judge types are exposed:
  get_judge()        — general judge (qwen3:14b / Gemini) for prose, tone, safety evals
  get_code_judge()   — code-specialist judge (qwen2.5-coder / Gemini) for TypeScript,
                       Playwright patterns, locator strategy, import correctness

Control via environment:
  JUDGE_PROVIDER=auto          (default) — Ollama first, then Gemini cheapest-to-capable
  JUDGE_PROVIDER=ollama        — Ollama only (fails if Ollama is down)
  JUDGE_PROVIDER=gemini        — Gemini only (requires GOOGLE_API_KEY)

  OLLAMA_MODEL=qwen3:14b           (default for get_judge())
  OLLAMA_CODE_MODEL=qwen2.5-coder:32b  (default for get_code_judge())
  OLLAMA_BASE_URL=http://localhost:11434 (optional)

  GEMINI_MODEL=...             (only used when JUDGE_PROVIDER=gemini, default: gemini-2.5-flash-lite)

Auto fallback chain (cheapest → most capable):
  Ollama → gemini-2.5-flash-lite → gemini-2.0-flash-lite → gemini-2.5-flash → gemini-3.5-flash

Usage:
  from judge_model import get_judge, get_code_judge

  # For Playwright/TypeScript code quality evals:
  metric = GEval(..., model=get_code_judge())

  # For prose, tone, safety evals:
  metric = GEval(..., model=get_judge())

Run the full suite (auto mode — free when Ollama is up):
  python -m pytest -v --timeout=600

Force Gemini-only (e.g. Ollama is slow today):
  JUDGE_PROVIDER=gemini python -m pytest -v --timeout=600
"""
import asyncio
import os

from deepeval.models import DeepEvalBaseLLM


# region DeepEvalBaseLLM — the abstract class we must implement
# ---------------------------------------------------------------------------
# DeepEval needs a judge LLM to score agent outputs against criteria.
# It doesn't know about Gemini or Ollama — it just calls a standard interface:
#
#   abstract class DeepEvalBaseLLM:
#     abstract load_model() -> Any          # return a client/handle
#     abstract generate(prompt) -> str      # synchronous call
#     abstract a_generate(prompt) -> str    # async call (awaitable)
#     abstract get_model_name() -> str      # for logging/display
#
# This is exactly the Java abstract class / TypeScript abstract class pattern.
# We subclass it twice — once for Gemini, once for Ollama — and swap them
# via the get_judge() factory at the bottom.
#
# IMPORTANT: super().__init__(model_name) calls self.load_model() internally.
# So all instance attributes (_model_name, _api_key) MUST be set BEFORE
# calling super().__init__(). Wrong order → AttributeError in load_model().
# This is the same issue as calling a Java super() constructor that invokes
# an overridden method before the subclass fields are initialized.
# ---------------------------------------------------------------------------
# endregion


# region GeminiJudge — wraps Google Gemini API via google-genai SDK
# ---------------------------------------------------------------------------
# We use the NEW google-genai SDK (from google import genai), not the
# deprecated google-generativeai package. The API is:
#
#   client = genai.Client(api_key="...")
#   response = client.models.generate_content(model="gemini-2.0-flash", contents="...")
#   text = response.text
#
# TypeScript equivalent:
#   import { GoogleGenerativeAI } from "@google/generative-ai"
#   const client = new GoogleGenerativeAI(apiKey)
#   const model = client.getGenerativeModel({ model: "gemini-2.0-flash" })
#   const result = await model.generateContent(prompt)
#   const text = result.response.text()
# ---------------------------------------------------------------------------
class GeminiJudge(DeepEvalBaseLLM):
    def __init__(self, model_name: str = "gemini-2.0-flash"):
        self._model_name = model_name
        self._api_key = os.environ["GOOGLE_API_KEY"]  # fails fast if key missing
        super().__init__(model_name)  # calls self.load_model() — attrs must exist first

    def load_model(self):
        from google import genai
        return genai.Client(api_key=self._api_key)
        # self.model is set to the return value by DeepEvalBaseLLM.__init__

    def generate(self, prompt: str) -> str:
        import re
        import time

        # Retry up to 3 times on rate-limit (429). The API tells us how long to wait.
        for attempt in range(3):
            try:
                response = self.model.models.generate_content(
                    model=self._model_name, contents=prompt
                )
                return response.text
            except Exception as e:
                if "429" not in str(e) and "RESOURCE_EXHAUSTED" not in str(e):
                    raise
                if attempt == 2:
                    raise
                match = re.search(r"retry in (\d+)", str(e))
                delay = int(match.group(1)) + 5 if match else 65
                print(f"\n[judge] Rate limited — waiting {delay}s before retry {attempt + 1}/2...")
                time.sleep(delay)
        raise RuntimeError("unreachable")

    async def a_generate(self, prompt: str) -> str:
        # Gemini SDK is sync-only, so we run it on a thread pool to avoid
        # blocking the event loop. run_in_executor = Java's ExecutorService.submit()
        return await asyncio.get_running_loop().run_in_executor(None, self.generate, prompt)

    def get_model_name(self) -> str:
        return self._model_name
# endregion


# region OllamaJudge — wraps local Ollama via HTTP REST API
# ---------------------------------------------------------------------------
# Ollama exposes a simple REST API at localhost:11434.
# The generate endpoint:
#   POST /api/generate
#   {"model": "llama3.2", "prompt": "...", "stream": false}
#   → {"response": "the model's answer", ...}
#
# stream: false makes it wait for the full response before returning,
# rather than streaming tokens one by one.
#
# This is fully free and local — no API key needed. Useful when you're
# running out of Gemini quota or working offline.
#
# TypeScript equivalent:
#   const resp = await fetch("http://localhost:11434/api/generate", {
#     method: "POST",
#     body: JSON.stringify({ model, prompt, stream: false })
#   })
#   const data = await resp.json()
#   return data.response
# ---------------------------------------------------------------------------
class OllamaJudge(DeepEvalBaseLLM):
    def __init__(
        self,
        model_name: str = "llama3.2",
        base_url: str = "http://localhost:11434",
    ):
        self._model_name = model_name
        self._base_url = base_url.rstrip("/")
        super().__init__(model_name)

    def load_model(self):
        return self._model_name  # no client needed — we call HTTP directly in generate()

    def generate(self, prompt: str) -> str:
        import requests  # local import: only needed when actually using Ollama

        resp = requests.post(
            f"{self._base_url}/api/generate",
            json={"model": self._model_name, "prompt": prompt, "stream": False},
            timeout=600,  # 10 min — complex eval prompts can be slow on larger models
        )
        resp.raise_for_status()  # throw if HTTP 4xx/5xx (like Java's checkResponseCode)
        return resp.json()["response"]

    async def a_generate(self, prompt: str) -> str:
        return await asyncio.get_running_loop().run_in_executor(None, self.generate, prompt)

    def get_model_name(self) -> str:
        return f"ollama/{self._model_name}"
# endregion


# region FallbackJudge — Ollama first, then Gemini cheapest-to-capable
# ---------------------------------------------------------------------------
# This is the Chain of Responsibility pattern: each "handler" tries to answer,
# and passes to the next if it can't (Ollama down → rate-limited lite → etc.).
#
# Java equivalent:
#   class FallbackJudge implements Judge {
#     public String generate(String prompt) {
#       try { return ollama.generate(prompt); } catch (Exception e) { /* fall through */ }
#       for (GeminiJudge g : geminiChain) {
#         try { return g.generate(prompt); } catch (RateLimitException e) { continue; }
#       }
#       throw new RuntimeException("All providers exhausted");
#     }
#   }
#
# TypeScript equivalent:
#   async function generate(prompt: string): Promise<string> {
#     try { return await ollama.generate(prompt); } catch {}
#     for (const g of geminiChain) {
#       try { return await g.generate(prompt); } catch (e) {
#         if (!isRateLimit(e)) throw e;
#       }
#     }
#     throw new Error("All providers exhausted");
#   }
#
# Fallback order (cheapest → most capable):
#   Ollama → gemini-2.5-flash-lite → gemini-2.0-flash-lite
#          → gemini-2.5-flash → gemini-3.5-flash
# ---------------------------------------------------------------------------
class FallbackJudge(DeepEvalBaseLLM):
    GEMINI_CHAIN = [
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash-lite",
        "gemini-2.5-flash",
        "gemini-3.5-flash",
    ]

    def __init__(
        self,
        ollama_model: str = "qwen3:14b",
        ollama_url: str = "http://localhost:11434",
        judge_name: str = "fallback-judge",
    ):
        self._ollama_model = ollama_model
        self._ollama_url = ollama_url.rstrip("/")
        self._api_key = os.getenv("GOOGLE_API_KEY", "")
        super().__init__(judge_name)

    def load_model(self):
        return None  # no single client; providers are instantiated on demand

    def generate(self, prompt: str) -> str:
        import re
        import time

        import requests

        # 1. Try Ollama first (free, unlimited)
        try:
            resp = requests.post(
                f"{self._ollama_url}/api/generate",
                json={"model": self._ollama_model, "prompt": prompt, "stream": False},
                timeout=600,
            )
            resp.raise_for_status()
            return resp.json()["response"]
        except Exception as e:
            print(f"\n[judge] Ollama failed ({type(e).__name__}), trying Gemini fallback chain...")

        # 2. Cascade through Gemini models cheapest-first
        if not self._api_key:
            raise RuntimeError(
                "Ollama failed and GOOGLE_API_KEY is not set — no fallback available. "
                "Start Ollama (ollama serve) or set GOOGLE_API_KEY."
            )

        from google import genai
        client = genai.Client(api_key=self._api_key)

        for model in self.GEMINI_CHAIN:
            for attempt in range(3):
                try:
                    response = client.models.generate_content(model=model, contents=prompt)
                    print(f"\n[judge] Answered by {model}")
                    return response.text
                except Exception as e:
                    if "429" not in str(e) and "RESOURCE_EXHAUSTED" not in str(e):
                        raise  # real error — don't swallow it
                    if attempt == 2:
                        print(f"\n[judge] {model} rate-limited after 3 attempts, trying next model...")
                        break
                    match = re.search(r"retry in (\d+)", str(e))
                    delay = int(match.group(1)) + 5 if match else 65
                    print(f"\n[judge] {model} rate-limited — waiting {delay}s (attempt {attempt + 1}/3)...")
                    time.sleep(delay)

        raise RuntimeError("All Gemini fallback models exhausted")

    async def a_generate(self, prompt: str) -> str:
        return await asyncio.get_running_loop().run_in_executor(None, self.generate, prompt)

    def get_model_name(self) -> str:
        return f"auto(ollama/{self._ollama_model} → gemini-chain)"
# endregion


# region get_judge() — factory function that picks the right judge at runtime
# ---------------------------------------------------------------------------
# Three modes:
#   auto   (default) → FallbackJudge: Ollama first, Gemini chain if it fails
#   ollama           → OllamaJudge only (useful when you know Ollama is healthy)
#   gemini           → GeminiJudge only (useful when Ollama is unavailable)
#
# This is the Factory pattern — the same interface (DeepEvalBaseLLM), different
# implementations selected at runtime from an environment variable.
# ---------------------------------------------------------------------------
def get_judge() -> DeepEvalBaseLLM:
    """General-purpose judge — qwen3:14b for prose, tone, safety, screenshot evals."""
    provider = os.getenv("JUDGE_PROVIDER", "auto").lower()
    if provider == "gemini":
        return GeminiJudge(model_name=os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite"))
    if provider == "ollama":
        return OllamaJudge(
            model_name=os.getenv("OLLAMA_MODEL", "qwen3:14b"),
            base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
        )
    # "auto" (default): Ollama with Gemini cheapest-first fallback
    return FallbackJudge(
        ollama_model=os.getenv("OLLAMA_MODEL", "qwen3:14b"),
        ollama_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
        judge_name="general-judge(qwen3:14b)",
    )


def get_code_judge() -> DeepEvalBaseLLM:
    """Code-specialist judge — qwen2.5-coder for TypeScript, Playwright, locator strategy evals.

    Falls back to the general judge chain if qwen2.5-coder is unavailable.
    Override with OLLAMA_CODE_MODEL env var.
    """
    provider = os.getenv("JUDGE_PROVIDER", "auto").lower()
    if provider == "gemini":
        return GeminiJudge(model_name=os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite"))
    if provider == "ollama":
        return OllamaJudge(
            model_name=os.getenv("OLLAMA_CODE_MODEL", "qwen2.5-coder:32b"),
            base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
        )
    # "auto": try qwen2.5-coder:32b first, fall back to qwen3:14b then Gemini chain
    return FallbackJudge(
        ollama_model=os.getenv("OLLAMA_CODE_MODEL", "qwen2.5-coder:32b"),
        ollama_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
        judge_name="code-judge(qwen2.5-coder:32b)",
    )
# endregion
