"""Deterministic project identities and operational profiles for agent tasks."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class ProjectProfile:
    project_id: str
    aliases: tuple[str, ...]
    root: str
    architecture: str
    runtime: str
    toolchain_strategy: str
    start_command: str
    validation_command: str
    public_url: str = ""
    instructions: tuple[str, ...] = field(default_factory=tuple)
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


PROJECT_PROFILES: tuple[ProjectProfile, ...] = (
    ProjectProfile(
        project_id="songbrain",
        aliases=("songbrain", "song brain"),
        root="/opt/dev-projects/songbrain",
        architecture="Node application deployed with the Docker Compose prod profile",
        runtime="Docker production profile with scoped LiteLLM integration",
        toolchain_strategy="docker-compose-build",
        start_command="/opt/dev-projects/songbrain/start.sh",
        validation_command="/opt/dev-projects/songbrain/start.sh",
        public_url="https://videohead.duckdns.org/songbrain/",
        instructions=(
            "/opt/dev-projects/songbrain/AGENTS.md",
            "/opt/dev-projects/launch.md",
        ),
    ),
    ProjectProfile(
        project_id="audiobrain",
        aliases=("audiobrain", "audio brain"),
        root="/opt/dev-projects/audiobrain",
        architecture="TypeScript/React/Vite application built in a Node 22 stage and served by nginx",
        runtime="production-only nginx container; the running container has no node or npm",
        toolchain_strategy="docker-compose-build",
        start_command="/opt/dev-projects/audiobrain/start.sh",
        validation_command="/opt/dev-projects/audiobrain/start.sh",
        public_url="https://videohead.duckdns.org/audiobrain/",
        instructions=(
            "/opt/dev-projects/audiobrain/AGENTS.md",
            "/opt/dev-projects/audiobrain/.github/instructions/instructions.md",
            "/opt/dev-projects/launch.md",
        ),
        notes=(
            "Use /opt paths with MCP tools; /host is container-internal and must never be reused.",
            "The Docker build stage runs npm ci and npm run build:deploy.",
        ),
    ),
    ProjectProfile(
        project_id="videobrain",
        aliases=("videobrain", "video brain"),
        root="/opt/dev-projects/videobrain",
        architecture="Multi-service TypeScript application with web, control, polling, and MCP services",
        runtime="Docker Compose full stack with sibling controlbrain dependency",
        toolchain_strategy="docker-compose-build",
        start_command="/opt/dev-projects/videobrain/start.sh",
        validation_command="/opt/dev-projects/videobrain/start.sh",
        public_url="https://videohead.duckdns.org/videobrain/",
        instructions=(
            "/opt/dev-projects/videobrain/AGENTS.md",
            "/opt/dev-projects/videobrain/.github/instructions/instructions.md",
            "/opt/dev-projects/launch.md",
        ),
        notes=(
            "Requires /opt/dev-projects/controlbrain for full web/control builds.",
            "Consult /opt/dev-projects/launch.md for current known build blockers.",
        ),
    ),
    ProjectProfile(
        project_id="worldgraphstudio",
        aliases=("worldgraphstudio", "world graph studio"),
        root="/opt/dev-projects/worldgraphstudio",
        architecture="WordPress and MariaDB application with Node tooling and optional headless/tools profiles",
        runtime="Multi-container Docker Compose application",
        toolchain_strategy="docker-compose-build",
        start_command="/opt/dev-projects/worldgraphstudio/start.sh",
        validation_command="/opt/dev-projects/worldgraphstudio/start.sh",
        public_url="https://videohead.duckdns.org/worldgraphstudio/",
        instructions=(
            "/opt/dev-projects/worldgraphstudio/AGENTS.md",
            "/opt/dev-projects/launch.md",
        ),
    ),
    ProjectProfile(
        project_id="morphazoid",
        aliases=("morphazoid",),
        root="/opt/dev-projects/morphazoid",
        architecture="WebAudio application deployed through Docker Compose",
        runtime="Containerized web service; native audio control has separate host constraints",
        toolchain_strategy="docker-compose-build",
        start_command="/opt/dev-projects/morphazoid/start.sh",
        validation_command="/opt/dev-projects/morphazoid/start.sh",
        public_url="https://videohead.duckdns.org/morphazoid/",
        instructions=(
            "/opt/dev-projects/morphazoid/AGENTS.md",
            "/opt/dev-projects/launch.md",
        ),
    ),
    ProjectProfile(
        project_id="controlbrain",
        aliases=("controlbrain", "control brain"),
        root="/opt/dev-projects/controlbrain",
        architecture="Shared TypeScript control package consumed by Videobrain",
        runtime="Library/dependency with Docker Compose support",
        toolchain_strategy="docker-compose-build",
        start_command="docker compose -f /opt/dev-projects/controlbrain/docker-compose.yml up -d --build",
        validation_command="docker compose -f /opt/dev-projects/controlbrain/docker-compose.yml build",
        instructions=(
            "/opt/dev-projects/controlbrain/README.md",
            "/opt/dev-projects/launch.md",
        ),
        notes=("Changes can affect Videobrain compatibility and strict TypeScript builds.",),
    ),
)


def resolve_project_profiles(message: str) -> list[ProjectProfile]:
    """Resolve @project-id tags, explicit paths, and aliases to project profiles."""
    lowered = message.lower()
    resolved: list[ProjectProfile] = []
    for profile in PROJECT_PROFILES:
        tag_match = re.search(
            rf"(?<![a-z0-9])@{re.escape(profile.project_id.lower())}(?![a-z0-9])",
            lowered,
        )
        path_match = profile.root.lower() in lowered
        alias_match = any(
            re.search(rf"(?<![a-z0-9]){re.escape(alias.lower())}(?![a-z0-9])", lowered)
            for alias in profile.aliases
        )
        if tag_match or path_match or alias_match:
            resolved.append(profile)
    known_roots = {profile.root for profile in resolved}
    for match in re.finditer(r"/opt/dev-projects/([A-Za-z0-9._-]+)", message):
        project_id = match.group(1).lower()
        root = f"/opt/dev-projects/{match.group(1)}"
        if root in known_roots:
            continue
        resolved.append(
            ProjectProfile(
                project_id=project_id,
                aliases=(project_id,),
                root=root,
                architecture="Unknown; inspect current source and project instructions.",
                runtime="Docker-first dev project; resolve from current instructions and Compose files.",
                toolchain_strategy="discover-from-project-instructions",
                start_command=f"{root}/start.sh",
                validation_command=f"{root}/start.sh",
                instructions=(f"{root}/AGENTS.md", "/opt/dev-projects/launch.md"),
                notes=("This fallback profile was derived from an explicit path; verify all operational details.",),
            )
        )
        known_roots.add(root)
    return resolved


def profiles_to_prompt(profiles: list[dict[str, Any]]) -> str:
    """Render resolved profiles as authoritative operational context."""
    if not profiles:
        return ""
    lines = ["## Project profiles (authoritative operational context)"]
    for profile in profiles:
        lines.extend([
            f"### {profile.get('project_id')}",
            f"- Tag: @{profile.get('project_id')}",
            f"- Root: {profile.get('root')}",
            f"- Architecture: {profile.get('architecture')}",
            f"- Runtime: {profile.get('runtime')}",
            f"- Toolchain strategy: {profile.get('toolchain_strategy')}",
            f"- Start: {profile.get('start_command')}",
            f"- Validate: {profile.get('validation_command')}",
            f"- Public URL: {profile.get('public_url') or 'not configured'}",
            f"- Read first: {', '.join(profile.get('instructions', []))}",
        ])
        for note in profile.get("notes", []):
            lines.append(f"- Note: {note}")
    return "\n".join(lines)