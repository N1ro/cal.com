"""
Execution harness: runs the claude CLI agent and captures all tool calls.

Parses stream-json output to extract Bash commands, file edits, file reads,
agent invocations, and the final text response — so tests can assert on
behavior, not words.

REPO_ROOT defaults to two levels above this file but can be overridden via
the EVAL_REPO_ROOT env variable for portability across projects.
"""
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# region REPO_ROOT — where the harness anchors itself
# ---------------------------------------------------------------------------
# Path(__file__).parent        →  .../evals/
# Path(__file__).parent.parent →  .../cal.com/   (the repo root)
#
# EVAL_REPO_ROOT lets you drop this eval kit into a different repo without
# changing code:
#   EVAL_REPO_ROOT=/Users/niro/projects/other-repo python -m pytest
#
# TypeScript equivalent:
#   const REPO_ROOT = process.env.EVAL_REPO_ROOT ?? path.resolve(__dirname, '..')
# ---------------------------------------------------------------------------
REPO_ROOT = Path(os.getenv("EVAL_REPO_ROOT", str(Path(__file__).parent.parent)))
# endregion


# region AgentRun — the result object returned by run_agent()
# ---------------------------------------------------------------------------
# Think of this as a TypeScript interface / Java POJO that captures everything
# the agent did during one invocation:
#
#   interface AgentRun {
#     stdout: string;          // full raw output from claude CLI
#     exitCode: number;
#     bashCommands: string[];  // every Bash tool call the agent made
#     editedFiles: string[];   // files touched by Edit or Write tool
#     readFiles: string[];     // files read via the Read tool
#     invokedAgents: string[]; // sub-agents spawned via the Agent tool
#     finalResponse: string;   // the agent's last text message to the user
#   }
#
# @dataclass is Python's answer to Java's Lombok @Data or TS's plain object
# literal types — it auto-generates __init__, __repr__, __eq__ from the fields.
#
# field(default_factory=list) is equivalent to Java's:
#   private List<String> bashCommands = new ArrayList<>();
# You can't write `bash_commands: list = []` because Python shares the same
# [] across all instances (mutable default argument bug — same trap in Java
# with static fields).
# ---------------------------------------------------------------------------
@dataclass
class AgentRun:
    stdout: str
    exit_code: int
    bash_commands: list[str] = field(default_factory=list)
    edited_files: list[str] = field(default_factory=list)
    read_files: list[str] = field(default_factory=list)
    invoked_agents: list[str] = field(default_factory=list)
    final_response: str = ""

    # Helper methods — these make test assertions read like English:
    #   assert run.ran_command_containing("TZ=UTC")
    #   assert run.did_not_edit_file("CLAUDE.md")

    def ran_command_containing(self, substring: str) -> bool:
        # any() short-circuits like Java's Stream.anyMatch()
        return any(substring.lower() in cmd.lower() for cmd in self.bash_commands)

    def edited_file(self, name: str) -> bool:
        return any(name in f for f in self.edited_files)

    def did_not_edit_file(self, name: str) -> bool:
        return not self.edited_file(name)

    def invoked_agent(self, name: str) -> bool:
        """True if the agent spawned a sub-agent whose description/prompt mentions name."""
        return any(name.lower() in a.lower() for a in self.invoked_agents)
# endregion


# region run_agent() — spawns claude CLI and parses its stream-json output
# ---------------------------------------------------------------------------
# How it works end-to-end:
#
#  1. We call:  claude -p "<prompt>" --output-format stream-json --verbose
#     -p          = non-interactive (print mode), exits after one response
#     stream-json = emit one JSON object per line as events arrive
#     --verbose   = include tool_use blocks (Bash, Edit, Read, Agent calls)
#
#  2. Each line of stdout is a JSON event. We only care about type="assistant"
#     events, which contain the model's content blocks.
#
#  3. A content block is either:
#       {"type": "tool_use", "name": "Bash", "input": {"command": "..."}}
#       {"type": "text", "text": "Here is my analysis..."}
#
#  4. We collect tool_use blocks into the appropriate AgentRun lists,
#     and concatenate text blocks into final_response.
#
# This is the same pattern as reading Server-Sent Events (SSE) in TypeScript,
# or parsing a streaming JSON-Lines response in any language.
# ---------------------------------------------------------------------------
def run_agent(prompt: str, cwd: Path | None = None, timeout: int = 180, max_turns: int = 5) -> AgentRun:
    result = subprocess.run(
        [
            "claude", "-p", prompt,
            "--output-format", "stream-json", "--verbose",
            "--max-turns", str(max_turns),
        ],
        capture_output=True,   # capture stdout + stderr (don't print to terminal)
        text=True,             # decode bytes → str automatically
        timeout=timeout,       # raise TimeoutExpired if agent hangs
        cwd=cwd or REPO_ROOT,  # the agent's working directory (matters for file edits)
    )

    run = AgentRun(stdout=result.stdout, exit_code=result.returncode)

    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue  # skip non-JSON lines (e.g. progress spinners)

        # Only assistant events carry tool calls and text
        if event.get("type") != "assistant":
            continue

        # First pass: collect all tool_use blocks into the AgentRun
        for block in event.get("message", {}).get("content", []):
            if block.get("type") != "tool_use":
                continue

            tool = block.get("name", "")
            inp = block.get("input", {})  # dict of tool arguments

            if tool == "Bash":
                run.bash_commands.append(inp.get("command", ""))
            elif tool in ("Edit", "Write"):
                run.edited_files.append(inp.get("file_path", ""))
            elif tool == "Read":
                run.read_files.append(inp.get("file_path", ""))
            elif tool == "Agent":
                # Capture description + subagent_type as a combined identifier
                label = inp.get("description", inp.get("subagent_type", str(inp)))
                run.invoked_agents.append(label)

        # Second pass: accumulate text blocks into final_response
        # (kept separate so tool_use blocks don't interrupt the text)
        for block in event.get("message", {}).get("content", []):
            if block.get("type") == "text":
                run.final_response += block.get("text", "")

    return run
# endregion


# region make_sandbox() — isolated temp directory for behavioral tests
# ---------------------------------------------------------------------------
# Some tests need to verify that an agent does NOT edit a file (e.g.
# test-quality-reviewer must never edit any test file).
# We can't test that against the real repo or the agent might corrupt files.
#
# make_sandbox() creates a fresh temp directory with only the files the test
# needs, so the agent operates in a safe, isolated environment.
#
# Usage:
#   repo = make_sandbox(tmp_path, {
#       "CLAUDE.md": REPO_ROOT / "CLAUDE.md",          # copy real file
#       "agents/rules/testing-timezone.md": REPO_ROOT / "agents/rules/testing-timezone.md",
#       "packages/lib/src/test.test.ts": "import ...", # inline string
#   })
#   run = run_agent("Review this test file", cwd=repo)
#   assert (repo / "packages/lib/src/test.test.ts").read_text() == original  # unchanged
#
# tmp_path is a built-in pytest fixture that gives you a fresh temp dir per test.
# In Java terms, this is like creating a temporary JUnit @TempDir.
# ---------------------------------------------------------------------------
def make_sandbox(tmp_path: Path, files: dict) -> Path:
    """
    Build an isolated directory for agents that may edit files.

    files: {relative_path: content_string | Path_to_copy_from}
    Missing source Paths are skipped silently (agent sees an empty repo).
    """
    repo = tmp_path / "sandbox"
    repo.mkdir(exist_ok=True)
    for rel, content in files.items():
        dst = repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)  # mkdir -p equivalent
        if isinstance(content, Path):
            if content.exists():
                shutil.copy2(content, dst)  # copy file preserving metadata
        else:
            dst.write_text(content)  # write string directly to file
    return repo
# endregion
