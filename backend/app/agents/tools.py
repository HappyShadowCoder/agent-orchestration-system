import ast
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

from app.db.chroma import query_episodic_memory, query_guidelines
from app.db.postgres import SessionLocal, ToolAuditLog

# Repo root is four levels up from backend/app/agents/tools.py
_REPO_ROOT = Path(__file__).resolve().parents[3]

# Regex patterns for deterministic static security checks on added diff lines
_SECURITY_PATTERNS: list[tuple[str, str, re.Pattern[str], str]] = [
    (
        "SEC-001",
        "critical",
        re.compile(r"""(sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|-----BEGIN (RSA |EC )?PRIVATE KEY-----)"""),
        "Potential hardcoded secret or private key detected.",
    ),
    (
        "SEC-002",
        "critical",
        re.compile(r"""(password|secret|api_key|token)\s*=\s*["'][^"']{4,}["']""", re.IGNORECASE),
        "Hardcoded credential assignment detected.",
    ),
    (
        "SEC-003",
        "critical",
        re.compile(
            r"""((execute|raw)\(\s*f["'].*(SELECT|INSERT|UPDATE|DELETE)|"""
            r"""f["'].*(SELECT|INSERT|UPDATE|DELETE).*\{|"""
            r"""["'].*(SELECT|INSERT|UPDATE|DELETE).*["']\s*%\s*|"""
            r"""["'].*(SELECT|INSERT|UPDATE|DELETE).*["']\s*\.format\()""",
            re.IGNORECASE,
        ),
        "Potential SQL injection via unsafe string interpolation/formatting.",
    ),
    (
        "SEC-004",
        "high",
        re.compile(r"""\b(eval|exec)\s*\(|shell\s*=\s*True|\bpickle\.loads?\s*\("""),
        "Dangerous code execution, pickle deserialization, or shell=True subprocess call detected.",
    ),
    (
        "SEC-005",
        "high",
        re.compile(r"""(dangerouslySetInnerHTML|\.innerHTML\s*=)"""),
        "Potential XSS sink detected in frontend code.",
    ),
    (
        "SEC-006",
        "critical",
        re.compile(r"""\byaml\.load\s*\((?![^)]*SafeLoader)"""),
        "Unsafe yaml.load() without SafeLoader allows arbitrary code execution; use yaml.safe_load().",
    ),
    (
        "SEC-007",
        "high",
        re.compile(
            r"""\b(logger\.(debug|info|warning|error|critical)|print)\s*\([^)]*\b(token|api_key|secret|password)\b""",
            re.IGNORECASE,
        ),
        "Sensitive token, secret, or password may be leaked into application logs.",
    ),
    (
        "SEC-008",
        "critical",
        re.compile(r"""\bos\.path\.join\s*\([^)]*,\s*[a-zA-Z_]*(file|path|name|target)""", re.IGNORECASE),
        "Potential path traversal: user-supplied filename joined directly into a filesystem path without containment check.",
    ),
    (
        "SEC-009",
        "medium",
        re.compile(
            r"""\b(provided_sig|provided|sig|signature|token|secret|password|digest)\w*\s*==\s*""",
            re.IGNORECASE,
        ),
        "Secret/token compared with '=='; use hmac.compare_digest() to prevent timing attacks.",
    ),
]


def _scan_multiline_sqli(added_lines: list[tuple[int, str]], existing_lines: set[int]) -> list[dict[str, Any]]:
    """Catch SQL queries constructed across multiple lines with .format(), %, or f-strings."""
    findings: list[dict[str, Any]] = []
    sql_keyword_re = re.compile(r"""\b(SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b""", re.IGNORECASE)
    unsafe_tail_re = re.compile(r"""(\.format\s*\(|["']\s*%\s*[^=\s]|["']\s*\+\s*[a-zA-Z_])""")
    n = len(added_lines)
    for i in range(n):
        line_no, text = added_lines[i]
        if line_no in existing_lines or not sql_keyword_re.search(text):
            continue
        window = added_lines[i : min(i + 6, n)]
        joined = " ".join(t.strip() for _, t in window)
        # Only inspect windows that stay inside the same expression block
        if unsafe_tail_re.search(joined):
            # Prefer reporting the line containing .format( / % / + when present
            report_line, report_snip = line_no, text.strip()[:120]
            for w_line, w_text in window:
                if unsafe_tail_re.search(w_text):
                    report_line, report_snip = w_line, w_text.strip()[:120]
                    break
            if report_line not in existing_lines and line_no not in existing_lines:
                existing_lines.add(report_line)
                existing_lines.add(line_no)
                findings.append(
                    {
                        "rule_id": "SEC-003",
                        "severity": "critical",
                        "line": report_line,
                        "snippet": report_snip,
                        "message": "Potential SQL injection via multi-line string formatting/interpolation.",
                    }
                )
    return findings


def _scan_python_ast_added_lines(
    added_lines: list[tuple[int, str]],
) -> list[dict[str, Any]]:
    """Use Python's ast module to catch structural bugs (e.g., mutable default args) safely."""
    findings: list[dict[str, Any]] = []
    # Match def lines directly via regex + ast fallback so partial diffs still parse cleanly
    mutable_default_re = re.compile(r"""^\s*(async\s+)?def\s+\w+\([^)]*=\s*(\[\]|\{\}|set\(\))""")
    for line_no, text in added_lines:
        if mutable_default_re.search(text):
            findings.append(
                {
                    "rule_id": "BUG-001",
                    "severity": "medium",
                    "line": line_no,
                    "snippet": text.strip()[:120],
                    "message": "Mutable default argument ([], {}, set()) is shared across calls; default to None and initialize inside the function.",
                }
            )
    # Try parsing the full added snippet as Python AST to catch multi-line mutable defaults too
    code = "\n".join(text for _, text in added_lines)
    if code.strip():
        try:
            tree = ast.parse(code)
            seen_snippets = {f["snippet"] for f in findings}
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defaults = list(node.args.defaults) + [
                        d for d in node.args.kw_defaults if d is not None
                    ]
                    if any(isinstance(d, (ast.List, ast.Dict, ast.Set)) for d in defaults):
                        idx = node.lineno - 1
                        if 0 <= idx < len(added_lines):
                            line_no, raw = added_lines[idx]
                            snip = raw.strip()[:120]
                            if snip not in seen_snippets:
                                seen_snippets.add(snip)
                                findings.append(
                                    {
                                        "rule_id": "BUG-001",
                                        "severity": "medium",
                                        "line": line_no,
                                        "snippet": snip,
                                        "message": f"Function '{node.name}' uses a mutable default argument shared across calls; use None instead.",
                                    }
                                )
        except SyntaxError:
            pass
    return findings


def log_tool_call(
    thread_id: str,
    agent_name: str,
    tool_name: str,
    input_summary: str,
    output_summary: str,
) -> None:
    """Persist an audit record to PostgreSQL whenever an agent invokes a tool."""
    db = SessionLocal()
    try:
        db.add(
            ToolAuditLog(
                thread_id=thread_id,
                agent_name=agent_name,
                tool_name=tool_name,
                input_summary=input_summary[:500],
                output_summary=output_summary[:1000],
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@tool
def scan_diff_for_secrets_and_vulns(diff_text: str) -> list[dict[str, Any]]:
    """Run static regex + Python AST checks on added lines in a PR diff."""
    findings: list[dict[str, Any]] = []
    added_lines: list[tuple[int, str]] = []
    lines = diff_text.splitlines()
    # Focus on added lines in unified diffs; if not a unified diff, scan all lines
    has_diff_markers = any(line.startswith("+") and not line.startswith("+++") for line in lines)

    for idx, line in enumerate(lines, start=1):
        if has_diff_markers and (not line.startswith("+") or line.startswith("+++")):
            continue
        clean_line = line[1:] if line.startswith("+") else line
        added_lines.append((idx, clean_line))
        for rule_id, severity, pattern, message in _SECURITY_PATTERNS:
            if pattern.search(clean_line):
                findings.append(
                    {
                        "rule_id": rule_id,
                        "severity": severity,
                        "line": idx,
                        "snippet": clean_line.strip()[:120],
                        "message": message,
                    }
                )
    sqli_lines = {int(f["line"]) for f in findings if f.get("rule_id") == "SEC-003" and f.get("line")}
    findings.extend(_scan_multiline_sqli(added_lines, sqli_lines))
    findings.extend(_scan_python_ast_added_lines(added_lines))
    return findings


@tool
def lookup_coding_guidelines(diff_summary: str) -> dict[str, Any]:
    """Retrieve relevant repo coding guidelines and past PR review lessons from ChromaDB."""
    guidelines = query_guidelines(diff_summary, k=3)
    past_lessons = query_episodic_memory(diff_summary, k=2)
    return {
        "guidelines": guidelines,
        "past_lessons": past_lessons,
    }


@tool
def run_sandboxed_pytest(target_path: str = "backend/tests") -> dict[str, Any]:
    """Execute pytest in a subprocess with a 30s timeout and return structured pass/fail results."""
    path = Path(target_path)
    if not path.is_absolute():
        path = (_REPO_ROOT / path).resolve()
    else:
        path = path.resolve()

    # Always enforce path containment before any other guard (prevents traversal outside repo root)
    try:
        path.relative_to(_REPO_ROOT.resolve())
    except ValueError:
        return {
            "status": "skipped",
            "exit_code": -1,
            "summary": f"Rejected test path outside repository root: '{target_path}'.",
        }

    # Prevent infinite recursion if pytest itself invokes the test_runner agent
    if os.environ.get("AOS_TEST_RUNNER_ACTIVE") == "1":
        return {
            "status": "skipped",
            "exit_code": 0,
            "summary": "Skipped recursive pytest execution inside active test runner.",
        }

    if not path.exists():
        return {
            "status": "skipped",
            "exit_code": None,
            "summary": f"Test path '{target_path}' does not exist yet.",
        }

    try:
        env = {**os.environ, "AOS_TEST_RUNNER_ACTIVE": "1"}
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", str(path), "-q", "--tb=short"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(_REPO_ROOT),
            env=env,
            # Detach from parent controlling TTY so pytest never pauses on SIGTTIN/SIGTTOU
            start_new_session=True,
        )
        output = (proc.stdout + "\n" + proc.stderr).strip()
        # pytest exit code 5 means no tests were collected
        status = "passed" if proc.returncode == 0 else ("no_tests" if proc.returncode == 5 else "failed")
        return {
            "status": status,
            "exit_code": proc.returncode,
            "summary": output[-1500:] if output else "No output",
        }
    except subprocess.TimeoutExpired:
        return {
            "status": "timeout",
            "exit_code": -1,
            "summary": "pytest exceeded the 30s sandbox timeout.",
        }
