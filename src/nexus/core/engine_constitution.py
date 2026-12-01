"""Loader for Nexus Modular System Instructions (`Master`, `Orchestrator`, and `Subagent`).

The root instruction documents live in `Vault/` so that:
  - Humans can edit shared and role-specific rules live in Obsidian like any other Vault note.
  - The primary `NexusAgent` Orchestrator boots with `Master + Orchestrator` via `inject_root_instructions()`.
  - Spawned `spawn_subagent` workers boot with `Master + Subagent` via `inject_subagent_instructions()`.
  - IDE Resident/Builder agents inject the exact same hydrated Orchestrator prompt at boot by running
    `python -m nexus.core.engine_constitution` (or `--role subagent` / `--role master` for inspection).
"""

import argparse
from pathlib import Path
import re
import sys

from nexus.core.constants import VAULT_PATH
# Import deterministic vault directory tree builder for zero-overhead prompt structure hydration (<1ms disk read)
from nexus.shared_tools.vault_reader import get_directory_tree

# Canonical Vault-root Markdown paths for shared and role-specific instruction layers
MASTER_INSTRUCTIONS_PATH: Path = VAULT_PATH / "Master Instructions.md"
ORCHESTRATOR_INSTRUCTIONS_PATH: Path = VAULT_PATH / "Orchestrator Instructions.md"
SUBAGENT_INSTRUCTIONS_PATH: Path = VAULT_PATH / "Subagent Instructions.md"


# `markdown_text: str` is raw UTF-8 Markdown read from an instruction note in `Vault/`.
# `-> str` returns the trimmed body with YAML frontmatter and Obsidian `**Back to:**` nav bar removed.
def _strip_obsidian_header(markdown_text: str) -> str:
    """Strip Obsidian YAML frontmatter (`--- ... ---`) and top `**Back to:**` navigation bar to save prompt tokens."""
    # `flags=re.DOTALL` lets `.` match newlines inside the opening YAML frontmatter block (`count=1` touches only line 1)
    cleaned = re.sub(r"^---\s*\r?\n.*?\r?\n---\s*\r?\n?", "", markdown_text, count=1, flags=re.DOTALL)
    # `flags=re.MULTILINE` anchors `^` to line starts so any leading `**Back to:**` breadcrumb line is stripped cleanly
    cleaned = re.sub(r"^\*\*Back to:\*\*.*\r?\n+", "", cleaned, count=1, flags=re.MULTILINE)
    return cleaned.strip()


# `-> str` returns hydrated `Vault/Master Instructions.md` shared across both Orchestrator and Subagents.
def inject_master_instructions() -> str:
    """Return the shared `Vault/Master Instructions.md` foundation with `{vault_structure}` deterministically hydrated."""
    # Read fresh on every call (<1ms): human edits in Obsidian take effect immediately on the next LLM turn.
    template = _strip_obsidian_header(MASTER_INSTRUCTIONS_PATH.read_text(encoding="utf-8"))

    # Deterministically hydrate the live folder structure (folders only, max_depth=2 with depth-3 children inline)
    # to compress the directory tree from ~100 lines to ~28 lines while preserving all 3rd-level section names.
    vault_structure_tree = get_directory_tree(path=None, show_files=False, max_depth=2)

    # `str.replace` (not `str.format`): Markdown legitimately contains literal `{braces}` in code/template examples
    # where `.format()` would raise `KeyError`.
    return template.replace("{vault_structure}", vault_structure_tree)


# `-> str` returns the stripped `Vault/Orchestrator Instructions.md` role overlay for the primary Head Agent.
def load_orchestrator_instructions() -> str:
    """Load and strip `Vault/Orchestrator Instructions.md` (delegation thresholds, lifecycle, and Cognitive Flush)."""
    return _strip_obsidian_header(ORCHESTRATOR_INSTRUCTIONS_PATH.read_text(encoding="utf-8"))


# `-> str` returns the stripped `Vault/Subagent Instructions.md` role overlay for isolated `spawn_subagent` workers.
def load_subagent_instructions() -> str:
    """Load and strip `Vault/Subagent Instructions.md` (worker scope, governance, batching, and return contract)."""
    return _strip_obsidian_header(SUBAGENT_INSTRUCTIONS_PATH.read_text(encoding="utf-8"))


# `cache_stable: bool = True` is retained for backward-compatible signature callers.
# Dynamic timestamps (`[Current Time: YYYY-MM-DD HH:MM]`) are attached to incoming `HumanMessage` turns (`src/nexus/agent/api.py`)
# rather than `SystemMessage` so the composed `Master + Orchestrator` prefix remains 100% static and KV-cache-aligned.
# `-> str` returns the full hydrated `Master + Orchestrator` Markdown prompt ready for Head Agent `SystemMessage` injection.
def inject_root_instructions(cache_stable: bool = True) -> str:
    """Return the composed Orchestrator prompt (`Master Instructions.md` + `Orchestrator Instructions.md`)."""
    _ = cache_stable
    return f"{inject_master_instructions()}\n\n{load_orchestrator_instructions()}"


# `-> str` returns the full hydrated `Master + Subagent` Markdown prompt ready for Subagent `SystemMessage` injection.
def inject_subagent_instructions() -> str:
    """Return the composed Subagent prompt (`Master Instructions.md` + `Subagent Instructions.md`)."""
    return f"{inject_master_instructions()}\n\n{load_subagent_instructions()}"


if __name__ == "__main__":
    # UTF-8 reconfigure: instruction notes contain arrows/symbols that crash Windows' default cp1252 console.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Render hydrated Nexus system instructions.")
    parser.add_argument(
        "--role",
        choices=("orchestrator", "subagent", "master"),
        default="orchestrator",
        help="Instruction profile to print (default: orchestrator = Master + Orchestrator).",
    )
    args = parser.parse_args()
    if args.role == "subagent":
        print(inject_subagent_instructions())
    elif args.role == "master":
        print(inject_master_instructions())
    else:
        print(inject_root_instructions())
