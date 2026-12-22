"""Per-repository `.aos.yml` configuration parser, path filter, and instruction matcher.

Mirrors CodeRabbit's `.coderabbit.yaml` concept:
    profile: chill | assertive
    path_filters:
      - "!**/*.lock"
      - "!dist/**"
    path_instructions:
      - path: "backend/app/routes/**"
        instructions: "Ensure every route checks user ownership."
    sequence_diagrams: true
"""

from fnmatch import fnmatch
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


class PathInstruction(BaseModel):
    path: str
    instructions: str


class RepoConfig(BaseModel):
    profile: Literal["chill", "assertive"] = "assertive"
    sequence_diagrams: bool = True
    path_filters: list[str] = Field(
        default_factory=lambda: [
            "!**/*.lock",
            "!package-lock.json",
            "!**/dist/**",
            "!**/node_modules/**",
            "!**/*.min.js",
        ]
    )
    path_instructions: list[PathInstruction] = Field(default_factory=list)


def parse_repo_config(raw_yaml: str | None) -> RepoConfig:
    """Safely parse `.aos.yml` using yaml.safe_load(), falling back to defaults on invalid input."""
    if not raw_yaml or not raw_yaml.strip():
        return RepoConfig()
    try:
        loaded = yaml.safe_load(raw_yaml)
    except yaml.YAMLError:
        return RepoConfig()
    if not isinstance(loaded, dict):
        return RepoConfig()

    # Support either top-level keys or nested under `reviews:` (CodeRabbit-compatible)
    section = loaded.get("reviews") if isinstance(loaded.get("reviews"), dict) else loaded

    profile = section.get("profile", "assertive")
    if profile not in {"chill", "assertive"}:
        profile = "assertive"

    seq = section.get("sequence_diagrams", True)
    if not isinstance(seq, bool):
        seq = True

    filters = section.get("path_filters")
    path_filters = (
        [str(x).strip() for x in filters if str(x).strip()]
        if isinstance(filters, list)
        else RepoConfig().path_filters
    )

    raw_instructions = section.get("path_instructions")
    instructions: list[PathInstruction] = []
    if isinstance(raw_instructions, list):
        for item in raw_instructions:
            if isinstance(item, dict) and item.get("path") and item.get("instructions"):
                instructions.append(
                    PathInstruction(
                        path=str(item["path"]).strip(),
                        instructions=str(item["instructions"]).strip()[:2000],
                    )
                )

    return RepoConfig(
        profile=profile,
        sequence_diagrams=seq,
        path_filters=path_filters,
        path_instructions=instructions,
    )


def _match_glob(file_path: str, pattern: str) -> bool:
    """Match a repo-relative file path against a glob pattern including `**/`."""
    norm_path = file_path.lstrip("./")
    norm_pat = pattern.lstrip("./")
    if fnmatch(norm_path, norm_pat):
        return True
    # Allow `**/*.lock` to match root-level `uv.lock`
    if norm_pat.startswith("**/") and fnmatch(norm_path, norm_pat[3:]):
        return True
    if norm_pat.endswith("/**") and norm_path.startswith(norm_pat[:-2]):
        return True
    return False


def is_file_included(file_path: str, path_filters: list[str]) -> bool:
    """Apply ordered include/exclude (`!pattern`) path filters to a changed file."""
    if not path_filters:
        return True
    includes = [p for p in path_filters if not p.startswith("!")]
    excludes = [p[1:] for p in path_filters if p.startswith("!")]

    if includes and not any(_match_glob(file_path, pat) for pat in includes):
        return False
    if any(_match_glob(file_path, pat) for pat in excludes):
        return False
    return True


def filter_diff_by_paths(diff_text: str, path_filters: list[str]) -> tuple[str, list[str]]:
    """Strip excluded files from a unified git diff and return (filtered_diff, skipped_paths)."""
    if not diff_text.strip() or not path_filters:
        return diff_text, []

    chunks: list[tuple[str | None, list[str]]] = []
    cur_path: str | None = None
    cur_lines: list[str] = []

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if cur_lines:
                chunks.append((cur_path, cur_lines))
            parts = line.split()
            cur_path = parts[3][2:] if len(parts) >= 4 and parts[3].startswith("b/") else None
            cur_lines = [line]
        else:
            cur_lines.append(line)
    if cur_lines:
        chunks.append((cur_path, cur_lines))

    kept: list[str] = []
    skipped: list[str] = []
    for path, lines in chunks:
        if path and not is_file_included(path, path_filters):
            skipped.append(path)
            continue
        kept.extend(lines)

    return ("\n".join(kept) if kept else diff_text), skipped


def extract_diff_paths(diff_text: str) -> list[str]:
    """Extract unique modified file paths from a unified diff."""
    paths: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target != "/dev/null":
                clean = target[2:] if target.startswith("b/") else target
                if clean not in paths:
                    paths.append(clean)
    return paths


def matching_path_instructions(diff_text: str, config: RepoConfig) -> list[dict[str, str]]:
    """Return path_instructions entries matching any changed file in this diff."""
    changed = extract_diff_paths(diff_text)
    if not changed or not config.path_instructions:
        return []
    matched: list[dict[str, str]] = []
    for entry in config.path_instructions:
        if any(_match_glob(path, entry.path) for path in changed):
            matched.append({"path": entry.path, "instructions": entry.instructions})
    return matched


def summarize_repo_config(config: RepoConfig, skipped_files: list[str] | None = None) -> dict[str, Any]:
    return {
        "profile": config.profile,
        "sequence_diagrams": config.sequence_diagrams,
        "path_filters": config.path_filters,
        "path_instructions_count": len(config.path_instructions),
        "skipped_files": skipped_files or [],
    }
