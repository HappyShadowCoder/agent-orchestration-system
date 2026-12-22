"""Repository context collector: full changed files, callers, and referenced definitions.

Instead of reviewing diff hunks in isolation, this module gathers lightweight AST-guided
context from the checked-out repository (strictly read-only, never executing target code):
  1. Full contents of changed Python files (so decorators, auth guards, and helpers are visible).
  2. Callers in other files that invoke functions/classes touched by the diff.
  3. Definitions in other files of symbols called inside the touched functions.

Used by both the LangGraph pipeline (shallow-cloning the PR head once before fan-out)
and the standalone GitHub Action CLI (reading directly from $GITHUB_WORKSPACE).
"""

from __future__ import annotations

import ast
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.github import parse_unified_diff_added_lines

_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "dist",
    "build",
    ".next",
}
_BUILTIN_NOISE = {
    "print",
    "len",
    "str",
    "int",
    "float",
    "bool",
    "dict",
    "list",
    "set",
    "tuple",
    "range",
    "enumerate",
    "zip",
    "sum",
    "min",
    "max",
    "sorted",
    "isinstance",
    "issubclass",
    "getattr",
    "setattr",
    "hasattr",
    "super",
    "type",
    "open",
    "any",
    "all",
    "map",
    "filter",
    "reversed",
    "ValueError",
    "TypeError",
    "KeyError",
    "RuntimeError",
    "Exception",
    "HTTPException",
    "Depends",
    "Field",
}
_REPO_FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass
class RepoContext:
    """Structured context bundle attached to a PR review."""

    changed_files: list[dict[str, Any]] = field(default_factory=list)
    callers: list[dict[str, Any]] = field(default_factory=list)
    definitions: list[dict[str, Any]] = field(default_factory=list)
    truncated_files: list[str] = field(default_factory=list)
    note: str | None = None

    @property
    def is_empty(self) -> bool:
        return not (self.changed_files or self.callers or self.definitions)

    def stats(self) -> dict[str, int]:
        return {
            "files_loaded": len(self.changed_files),
            "callers_found": len(self.callers),
            "definitions_found": len(self.definitions),
            "truncated_files": len(self.truncated_files),
        }

    def format_for_prompt(self, max_chars: int = 12000) -> str:
        """Render a compact text block suitable for LLM review prompts."""
        if self.is_empty:
            return ""
        sections: list[str] = []
        if self.changed_files:
            parts = ["### Full Changed Files"]
            for item in self.changed_files:
                suffix = " [truncated]" if item.get("truncated") else ""
                parts.append(f"--- {item['path']}{suffix} ---\n{item['content']}")
            sections.append("\n".join(parts))

        if self.callers:
            parts = ["### Callers of Changed Functions (elsewhere in repo)"]
            for c in self.callers:
                parts.append(f"- `{c['symbol']}` called at `{c['path']}:{c['line']}`: `{c['snippet']}`")
            sections.append("\n".join(parts))

        if self.definitions:
            parts = ["### Referenced Helper Definitions (elsewhere in repo)"]
            for d in self.definitions:
                parts.append(f"- `{d['symbol']}` defined at `{d['path']}:{d['line']}`:\n{d['snippet']}")
            sections.append("\n".join(parts))

        if self.truncated_files:
            sections.append(
                f"_Note: {len(self.truncated_files)} changed file(s) omitted from full-file context "
                f"due to size/count limits: {', '.join(self.truncated_files[:6])}._"
            )

        rendered = "\n\n".join(sections)
        if len(rendered) > max_chars:
            return rendered[:max_chars] + "\n... [repository context truncated]"
        return rendered


def _iter_python_files(repo_root: Path, max_files: int = 400) -> list[Path]:
    collected: list[Path] = []
    for path in sorted(repo_root.rglob("*.py")):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        if path.is_symlink():
            continue
        collected.append(path)
        if len(collected) >= max_files:
            break
    return collected


def _safe_resolve_under(repo_root: Path, rel_path: str) -> Path | None:
    """Resolve `rel_path` strictly inside `repo_root`, rejecting traversal and symlinks."""
    if not rel_path or rel_path.startswith("/") or ".." in Path(rel_path).parts:
        return None
    candidate = repo_root / rel_path
    if candidate.is_symlink():
        return None
    try:
        resolved = candidate.resolve()
        resolved.relative_to(repo_root.resolve())
        return resolved if resolved.is_file() else None
    except (OSError, ValueError):
        return None


def _extract_changed_file_lines(diff_text: str) -> dict[str, set[int]]:
    """Map relative file path -> set of added right-side line numbers."""
    entries = parse_unified_diff_added_lines(diff_text)
    result: dict[str, set[int]] = {}
    for entry in entries:
        path = str(entry.get("path") or "").strip()
        line_no = entry.get("new_line")
        if path:
            bucket = result.setdefault(path, set())
            if isinstance(line_no, int):
                bucket.add(line_no)
    if result:
        return result
    # Fallback: pick up `diff --git a/... b/...` headers if no right-side line map matched
    for m in re.finditer(r"^diff --git a/.+? b/(.+)$", diff_text, re.MULTILINE):
        result.setdefault(m.group(1).strip(), set())
    return result


def _analyze_touched_symbols(source: str, added_lines: set[int]) -> tuple[set[str], set[str]]:
    """Return `(touched_def_names, called_symbol_names)` from a changed Python file."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set(), set()

    touched_defs: set[str] = set()
    called_symbols: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = node.lineno
            end = node.end_lineno or node.lineno
            if not added_lines or any(start <= ln <= end for ln in added_lines):
                if not node.name.startswith("__"):
                    touched_defs.add(node.name)
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call):
                        if isinstance(sub.func, ast.Name):
                            name = sub.func.id
                        elif isinstance(sub.func, ast.Attribute):
                            name = sub.func.attr
                        else:
                            continue
                        if name not in _BUILTIN_NOISE and len(name) >= 3:
                            called_symbols.add(name)
    # Remove symbols defined inside the same file only when looking up external definitions
    return touched_defs, called_symbols


def build_repo_context(
    repo_root: Path,
    diff_text: str,
    max_changed_files: int = 6,
    max_file_chars: int = 4500,
    max_callers_per_symbol: int = 4,
    max_definitions: int = 12,
    max_scan_files: int = 400,
) -> RepoContext:
    """Build AST-guided repository context from a local checkout and unified PR diff."""
    ctx = RepoContext()
    root = repo_root.resolve()
    if not root.is_dir():
        ctx.note = f"Checkout directory '{repo_root}' not found."
        return ctx

    changed_map = _extract_changed_file_lines(diff_text)
    if not changed_map:
        return ctx

    touched_defs: set[str] = set()
    referenced_calls: set[str] = set()
    changed_rel_paths: set[str] = set()

    for rel_path, added_lines in sorted(changed_map.items()):
        if not rel_path.endswith(".py"):
            continue
        changed_rel_paths.add(rel_path)
        if len(ctx.changed_files) >= max_changed_files:
            ctx.truncated_files.append(rel_path)
            continue
        resolved = _safe_resolve_under(root, rel_path)
        if not resolved:
            continue
        try:
            source = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        t_defs, c_syms = _analyze_touched_symbols(source, added_lines)
        touched_defs.update(t_defs)
        referenced_calls.update(c_syms)
        truncated = len(source) > max_file_chars
        ctx.changed_files.append(
            {
                "path": rel_path,
                "content": source[:max_file_chars],
                "truncated": truncated,
            }
        )

    if not touched_defs and not referenced_calls:
        return ctx

    # Don't look up external definitions for symbols already defined right in the changed files
    external_needed = referenced_calls - touched_defs
    caller_counts: dict[str, int] = {}
    seen_defs: set[str] = set()

    for py_file in _iter_python_files(root, max_files=max_scan_files):
        try:
            rel = str(py_file.relative_to(root))
        except ValueError:
            continue
        if rel in changed_rel_paths:
            continue
        try:
            source = py_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Fast pre-filter before paying ast.parse cost
        if not any(sym in source for sym in (touched_defs | external_needed)):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        lines = source.splitlines()

        for node in ast.walk(tree):
            # 1. Definitions of symbols called by changed code
            if (
                len(ctx.definitions) < max_definitions
                and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.name in external_needed
                and node.name not in seen_defs
            ):
                seen_defs.add(node.name)
                start = max(0, node.lineno - 1)
                end = min(len(lines), start + 10)
                snippet = "\n".join(lines[start:end])[:450]
                ctx.definitions.append(
                    {
                        "symbol": node.name,
                        "path": rel,
                        "line": node.lineno,
                        "snippet": snippet,
                    }
                )

            # 2. Callers invoking changed functions/classes
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    sym = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    sym = node.func.attr
                else:
                    continue
                if sym in touched_defs and caller_counts.get(sym, 0) < max_callers_per_symbol:
                    caller_counts[sym] = caller_counts.get(sym, 0) + 1
                    ln = getattr(node, "lineno", 1)
                    snippet = lines[ln - 1].strip()[:140] if 1 <= ln <= len(lines) else ""
                    ctx.callers.append(
                        {
                            "symbol": sym,
                            "path": rel,
                            "line": ln,
                            "snippet": snippet,
                        }
                    )

    return ctx


def fetch_and_build_repo_context(
    repo_full_name: str,
    pr_number: int | None,
    diff_text: str,
    github_token: str | None = None,
) -> RepoContext:
    """Shallow-clone a GitHub PR head read-only into a temp dir and collect repo context."""
    ctx = RepoContext()
    if not repo_full_name or not _REPO_FULL_NAME_RE.match(repo_full_name):
        return ctx

    clone_url = (
        f"https://x-access-token:{github_token}@github.com/{repo_full_name}.git"
        if github_token
        else f"https://github.com/{repo_full_name}.git"
    )
    with tempfile.TemporaryDirectory(prefix="diffgate_ctx_") as tmpdir:
        repo_dir = Path(tmpdir) / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(
                ["git", "init", "-q", str(repo_dir)],
                check=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
            )
            ref = f"refs/pull/{pr_number}/head" if pr_number else "HEAD"
            fetch = subprocess.run(
                ["git", "-C", str(repo_dir), "fetch", "--depth", "1", clone_url, ref],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=45,
                start_new_session=True,
            )
            if fetch.returncode != 0:
                err = (fetch.stderr or "").replace(github_token or "", "***") if github_token else (fetch.stderr or "")
                ctx.note = f"Could not fetch {repo_full_name} ({ref}): {err.strip()[:250]}"
                return ctx
            subprocess.run(
                ["git", "-C", str(repo_dir), "checkout", "-q", "FETCH_HEAD"],
                check=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
            )
        except Exception as exc:
            msg = str(exc).replace(github_token or "", "***") if github_token else str(exc)
            ctx.note = f"Failed to collect repository context: {msg[:250]}"
            return ctx
        return build_repo_context(repo_dir, diff_text)
