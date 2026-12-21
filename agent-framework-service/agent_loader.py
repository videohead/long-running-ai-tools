"""Load first-class MAF pipeline agents from named ``.agent.md`` files.

The pipeline stages (planner / generator / evaluator) and the harness system
prompt previously lived as long inline string literals smeared across app.py and
pipeline.py, duplicating the same operational rules in several places and making
each stage's real prompt impossible to test in isolation. MAF agents are
first-class and async, so the right home for a stage is a named, versioned
``.agent.md`` file: YAML frontmatter for identity/tooling, markdown body for the
instruction text that becomes the agent's ``instructions``.

This module is the single loader. It parses the frontmatter, returns the body
verbatim (no rewriting), and caches by path so repeated stage builds do not
re-read the file. A missing or malformed file raises immediately at startup --
a pipeline that cannot load its agent definitions must fail fast, not run with a
half-empty prompt.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# {{include:name}} pulls in agents/<name>.md (a shared snippet, no frontmatter).
# This is how the operational rules duplicated across stage prompts get written
# ONCE and reused, instead of being copy-pasted into every inline string.
_INCLUDE_RE = re.compile(r"\{\{include:([a-z0-9_\-]+)\}\}")

# Directory holding the pipeline's .agent.md files. Overridable so tests can
# point at a fixture dir without touching the deployed set.
_AGENTS_DIR = Path(os.environ.get("PIPELINE_AGENTS_DIR", str(Path(__file__).parent / "agents")))

_CACHE: dict[str, "AgentDefinition"] = {}


@dataclass(frozen=True)
class AgentDefinition:
    """A parsed .agent.md: identity from frontmatter, instructions from the body."""

    name: str
    description: str
    tools: tuple[str, ...]
    instructions: str
    source_path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "tools": list(self.tools),
            "source_path": self.source_path,
            "instruction_chars": len(self.instructions),
        }


def _resolve_includes(body: str, agents_dir: Path, source_path: str, _depth: int = 0) -> str:
    """Inline {{include:name}} snippets from agents/<name>.md (no frontmatter).

    Guards against accidental include cycles with a small depth cap.
    """
    if _depth > 8:
        raise ValueError(f"{source_path}: include depth exceeded (possible cycle)")

    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        inc_path = (agents_dir / f"{name}.md").resolve()
        if not inc_path.is_file():
            raise FileNotFoundError(f"{source_path}: include not found: {inc_path}")
        return _resolve_includes(
            inc_path.read_text(encoding="utf-8"), agents_dir, str(inc_path), _depth + 1
        ).strip()

    return _INCLUDE_RE.sub(_sub, body)


def _parse_agent_md(text: str, source_path: str, agents_dir: Path) -> AgentDefinition:
    """Split YAML frontmatter from the markdown instruction body."""
    stripped = text.lstrip()
    if not stripped.startswith("---"):
        raise ValueError(f"{source_path}: missing opening '---' frontmatter fence")
    # Find the closing fence after the opening one.
    closing = stripped.find("\n---", 3)
    if closing == -1:
        raise ValueError(f"{source_path}: missing closing '---' frontmatter fence")
    frontmatter_raw = stripped[3:closing]
    body = stripped[closing + len("\n---"):].lstrip("\n")

    meta = yaml.safe_load(frontmatter_raw) or {}
    if not isinstance(meta, dict):
        raise ValueError(f"{source_path}: frontmatter must be a mapping")

    name = str(meta.get("name") or "").strip()
    if not name:
        raise ValueError(f"{source_path}: frontmatter 'name' is required")
    description = str(meta.get("description") or "").strip()
    raw_tools = meta.get("tools") or []
    if isinstance(raw_tools, str):
        raw_tools = [raw_tools]
    if not isinstance(raw_tools, list):
        raise ValueError(f"{source_path}: frontmatter 'tools' must be a list")
    tools = tuple(str(t) for t in raw_tools)

    instructions = _resolve_includes(body.strip(), agents_dir, source_path).strip()
    if not instructions:
        raise ValueError(f"{source_path}: instruction body is empty")

    return AgentDefinition(
        name=name,
        description=description,
        tools=tools,
        instructions=instructions,
        source_path=source_path,
    )


def load_agent(agent_name: str, *, agents_dir: Path | None = None) -> AgentDefinition:
    """Load one named agent definition from ``<agents_dir>/<agent_name>.agent.md``.

    Cached by resolved path. Raises FileNotFoundError / ValueError on a missing
    or malformed file so a broken agent definition fails the pipeline at boot.
    """
    directory = agents_dir or _AGENTS_DIR
    path = (directory / f"{agent_name}.agent.md").resolve()
    key = str(path)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    if not path.is_file():
        raise FileNotFoundError(f"agent definition not found: {path}")
    definition = _parse_agent_md(path.read_text(encoding="utf-8"), key, directory)
    _CACHE[key] = definition
    return definition


def load_instructions(agent_name: str, *, agents_dir: Path | None = None) -> str:
    """Convenience: just the instruction body for a named agent."""
    return load_agent(agent_name, agents_dir=agents_dir).instructions


def clear_cache() -> None:
    """Drop the loader cache (used by tests that rewrite fixture files)."""
    _CACHE.clear()
