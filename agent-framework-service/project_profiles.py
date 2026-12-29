"""Deterministic project identities and operational profiles for agent tasks."""

from __future__ import annotations

import pathlib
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
        project_id="core-services",
        aliases=("core-services", "core services"),
        root="/opt/core-services",
        architecture="Authenticated chatbot, Agent Framework, Task Gateway and host/browser MCP services",
        runtime="Single-host Docker Compose platform",
        toolchain_strategy="service-pinned-docker-tests",
        start_command="/opt/core-services/scripts/stack start",
        validation_command="/opt/core-services/test-utilities/run chatbot-unit",
        instructions=(
            "/opt/core-services/chatbot/AGENTS.md",
            "/opt/core-services/.github/instructions/test-utilities.instructions.md",
        ),
        notes=("Preserve existing staged and unstaged edits. Do not deploy or restart services unless requested.",),
    ),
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
    ProjectProfile(
        project_id="little-games",
        aliases=("little-games", "little games", "gamebrain"),
        root="/opt/dev-projects/little-games",
        architecture="Static game menu (gamebrain) served by a hardened read-only nginx container; image includes only site/",
        runtime="Docker Compose via manage wrapper; loopback-only on :8947 with RELEASE-tagged images",
        toolchain_strategy="docker-compose-build",
        start_command="/opt/dev-projects/little-games/start.sh",
        validation_command="/opt/dev-projects/little-games/manage smoke",
        public_url="https://videohead.duckdns.org/games/",
        instructions=(
            "/opt/dev-projects/little-games/README.md",
            "/opt/dev-projects/launch.md",
        ),
        notes=(
            "Use ./manage build|up|smoke|status|rollback TAG; start.sh/stop.sh wrap up/down.",
            "Public URL assumes the /games/ Traefik rollout from the README has been applied.",
        ),
    ),
    ProjectProfile(
        project_id="play-platform",
        aliases=("play-platform", "play platform", "playplatform"),
        root="/opt/dev-projects/play-platform",
        architecture="Play Platform Agent Development Kit v0.1.0: specifications, contracts, and backlog; not implemented, no application source yet",
        runtime="Planning-stage repository; no runtime or containers yet",
        toolchain_strategy="discover-from-project-instructions",
        start_command="/opt/dev-projects/play-platform/AGENTS.md",
        validation_command="/opt/dev-projects/play-platform/AGENTS.md",
        instructions=(
            "/opt/dev-projects/play-platform/AGENTS.md",
            "/opt/dev-projects/play-platform/docs/architecture.md",
            "/opt/dev-projects/play-platform/docs/contracts.md",
        ),
        notes=(
            "Specification-only project: read AGENTS.md and versioned contracts before any edit.",
            "Do not attempt to start or build the project; it has no implementation yet.",
        ),
    ),
)


def explicit_project_root(message: str) -> str | None:
    matches = re.findall(
        r"(?im)^[ \t]*(?:confirmed[ \t]+)?project[ \t]+root[ \t]*:[ \t]*(?:\"([^\"\n]+)\"|'([^'\n]+)'|(/[^\s;]*))[ \t]*[.;]?[ \t]*$",
        message,
    )
    if not matches:
        return None
    roots = {next(value for value in match if value).rstrip(".;") for match in matches}
    if len(roots) != 1:
        raise ValueError("Specify one unambiguous Project root for this task.")
    root = pathlib.PurePosixPath(roots.pop())
    if not root.is_absolute() or str(root) == "/" or ".." in root.parts or str(root).startswith("//"):
        raise ValueError("Project root must be an absolute, bounded directory without parent traversal.")
    return str(root)


def resolve_project_profiles(message: str) -> list[ProjectProfile]:
    """Resolve @project-id tags, explicit paths, and aliases to project profiles."""
    override = explicit_project_root(message)
    if override:
        registered = next((profile for profile in PROJECT_PROFILES if profile.root == override), None)
        if registered:
            return [registered]
        return [ProjectProfile(
            project_id=pathlib.PurePosixPath(override).name,
            aliases=(), root=override,
            architecture="Unknown; inspect source and instructions at the user-selected root.",
            runtime="Unknown; verify project instructions before execution.",
            toolchain_strategy="discover-from-project-instructions",
            start_command="Not established; inspect project instructions.",
            validation_command="Not established; inspect project instructions.",
            instructions=(f"{override}/AGENTS.md",),
            notes=("Explicit user-selected root; verify directly through MCP. Existing filesystem policy still applies.",),
        )]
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


@dataclass(frozen=True)
class ProjectUnresolved:
    """A candidate project token that matched no known profile."""

    token: str
    suggestions: tuple[str, ...]


@dataclass(frozen=True)
class ProjectResolution:
    """Resolution outcome for a single request message."""

    profiles: list[ProjectProfile]
    unresolved: list[ProjectUnresolved]


_KNOWN_PROJECT_ROOT = "/opt/dev-projects"

def _directory_candidates() -> tuple[str, ...]:
    """Directory names under /opt/dev-projects, as extra suggestion material."""
    root = pathlib.Path(_KNOWN_PROJECT_ROOT)
    try:
        return tuple(
            sorted(child.name for child in root.iterdir()
                   if child.is_dir() and not child.name.startswith("."))
        )
    except OSError:
        return ()

# Words that never introduce a project reference, plus common request verbs
# and harness/platform vocabulary that is never a project name.
_STOPWORD_TOKENS = frozenset({
    "project", "projects", "repo", "repos", "repository", "codebase",
    "app", "application", "the", "and", "for", "with", "under", "at",
    "in", "on", "of", "to", "a", "an", "this", "that", "my",
    "locate", "inventory", "implementation", "instructions", "instruction",
    "summarize", "summarise", "refactor", "audit", "review", "verify",
    "validate", "fix", "build", "deploy", "inspect", "create", "update",
    "add", "test", "document", "explain", "help", "what", "when", "where",
    "which", "about", "into", "from", "please", "work", "working", "task",
    "agent", "harness", "framework", "pipeline", "documentation", "details",
    "condense", "find", "search", "list", "check", "run", "start", "stop",
    "setup", "config", "configure", "integration", "architecture",
})


def _levenshtein(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (ca != cb),
            ))
        previous = current
    return previous[-1]


def _suggest_project_ids(token: str, limit: int = 3) -> tuple[str, ...]:
    """Rank known project IDs and dev-projects directories closest to the token."""
    token_norm = re.sub(r"[^a-z0-9]", "", token.lower())
    if not token_norm:
        return ()
    candidates: dict[str, int] = {}

    def score(candidate: str) -> int | None:
        cand_norm = re.sub(r"[^a-z0-9]", "", candidate.lower())
        if not cand_norm:
            return None
        distance = min(_levenshtein(token_norm, cand_norm),
                       _levenshtein(token_norm, candidate.lower()))
        prefix = 0
        while prefix < min(len(token_norm), len(cand_norm)) and token_norm[prefix] == cand_norm[prefix]:
            prefix += 1
        substring = token_norm in cand_norm or cand_norm in token_norm
        # A substantial shared fragment (prefix or substring) always qualifies,
        # even for long candidates; otherwise fall back to edit distance.
        threshold = max(2, len(cand_norm) // 3)
        if not (substring or prefix >= max(2, len(token_norm) // 3)) and distance > threshold:
            return None
        return distance * 4 - (prefix * 2 if substring else prefix)

    for profile in PROJECT_PROFILES:
        for candidate in (profile.project_id, *profile.aliases):
            value = score(candidate)
            if value is not None:
                candidates[candidate] = min(candidates.get(candidate, value), value)
    for name in _directory_candidates():
        value = score(name)
        if value is not None:
            candidates[name] = min(candidates.get(name, value), value)
    ranked = sorted(candidates.items(), key=lambda item: (item[1], item[0]))
    # Collapse space-separated aliases to their hyphenated/ID form so the
    # suggestion list never mixes two spellings of the same project.
    by_id: dict[str, str] = {}
    for profile in PROJECT_PROFILES:
        by_id[profile.project_id] = profile.project_id
        for alias in profile.aliases:
            by_id[alias] = profile.project_id
    seen: set[str] = set()
    output: list[str] = []
    for name, _ in ranked:
        canonical = by_id.get(name, name)
        if canonical in seen:
            continue
        seen.add(canonical)
        output.append(canonical)
        if len(output) >= limit:
            break
    return tuple(output)


def _unresolved_tokens(message: str) -> list[str]:
    """Candidate bare project-name tokens not explained by any profile."""
    resolved = resolve_project_profiles(message)
    covered: list[str] = []
    for profile in resolved:
        covered.extend(profile.aliases)
    covered.extend(match.group(1) for match in re.finditer(
        rf"{re.escape(_KNOWN_PROJECT_ROOT)}/([A-Za-z0-9._-]+)", message))
    lowered = message.lower()
    tokens: list[str] = []
    for match in re.finditer(r"@?([A-Za-z][A-Za-z0-9_-]*)", message):
        token = match.group(0).lstrip("@")
        lowered_token = token.lower()
        if lowered_token in _STOPWORD_TOKENS or len(lowered_token) < 4:
            continue
        if any(boundary in token for boundary in ("-", "_", ".")):
            continue
        if any(re.search(rf"(?<![a-z0-9]){re.escape(alias.lower())}(?![a-z0-9])", lowered)
               for alias in covered):
            continue
        if lowered_token not in tokens:
            tokens.append(lowered_token)
    return tokens


def resolve_project_resolution(message: str) -> ProjectResolution:
    """Resolve profiles and surface near-miss project tokens as blockers."""
    if explicit_project_root(message):
        return ProjectResolution(resolve_project_profiles(message), [])
    return ProjectResolution(
        profiles=resolve_project_profiles(message),
        unresolved=[
            ProjectUnresolved(token=token, suggestions=_suggest_project_ids(token))
            for token in _unresolved_tokens(message)
        ],
    )


def resolve_verified_projects(message: str, directory_names: list[str], verified_roots: tuple[str, ...] = ()) -> ProjectResolution:
    """Resolve project tags against a host inventory without guessing a path."""
    override = explicit_project_root(message)
    if override:
        return ProjectResolution(resolve_project_profiles(message), []) if override in verified_roots else ProjectResolution([], [ProjectUnresolved(override, ())])
    names = {name for name in directory_names if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)}
    tags = re.findall(r"(?<![\w/])@([A-Za-z][A-Za-z0-9_-]*)", message)
    explicit = re.findall(r"/opt/dev-projects/([A-Za-z0-9_-]+)(?=[/\s.,:]|$)", message)
    requested = tags or explicit
    profiles = resolve_project_profiles(message) if not requested else []
    unresolved: list[ProjectUnresolved] = []
    for token in requested:
        matches = [profile for profile in PROJECT_PROFILES
                   if token.lower() in {profile.project_id, *profile.aliases}]
        if matches:
            profiles.extend(matches)
        elif token in names:
            profiles.extend(resolve_project_profiles(f"/opt/dev-projects/{token}"))
        else:
            normalized = re.sub(r"[^a-z0-9]", "", token.lower())
            candidates = tuple(sorted(name for name in names
                                     if normalized in re.sub(r"[^a-z0-9]", "", name.lower())
                                     or re.sub(r"[^a-z0-9]", "", name.lower()) in normalized))
            unresolved.append(ProjectUnresolved(token, candidates or tuple(sorted(names))))
    verified: dict[str, ProjectProfile] = {}
    for profile in profiles:
        if profile.root in verified_roots or (str(pathlib.PurePosixPath(profile.root).parent) == _KNOWN_PROJECT_ROOT and pathlib.PurePosixPath(profile.root).name in names):
            verified[profile.root] = profile
        else:
            unresolved.append(ProjectUnresolved(profile.project_id, tuple(sorted(names))))
    return ProjectResolution(list(verified.values()), unresolved)


def profiles_to_prompt(profiles: list[dict[str, Any]], unresolved: list[ProjectUnresolved] | None = None) -> str:
    """Render resolved profiles (and unresolved-reference blockers) as context."""
    if not profiles and not unresolved:
        return ""
    lines: list[str] = ["## Project profiles (authoritative operational context)"]
    lines.append(
        "Project tags resolve to registered roots, usually /opt/dev-projects; @core-services resolves to /opt/core-services. For a resolved profile, use its canonical "
        "Root even when a delegated request guesses another path. Verify that root directly "
        "with list_directory/read_file; do not search all of /opt to prove uniqueness. "
        "For execute_command, use the canonical Root as working_dir and relative file paths."
    )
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
    if not profiles:
        lines.append("No project profile matched this request; see blockers below if any.")
    if unresolved:
        lines.append("")
        lines.append("## Unresolved project references (blocker — do not guess paths)")
        for item in unresolved:
            suggestions = ", ".join(f"@{candidate}" for candidate in item.suggestions) or "no known match"
            lines.append(
                f"- The request mentions \"{item.token}\" but no project profile matches it. "
                f"Registered candidates: {suggestions}. "
                f"Do NOT invent a filesystem path for it. Stop and ask the user to confirm "
                f"the intended project, or list {_KNOWN_PROJECT_ROOT}/ to verify. "
                f"Do not recursively search /opt or inspect unrelated protected directories."
            )
    return "\n".join(lines)