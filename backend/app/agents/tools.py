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
        re.compile(r"""(execute|raw)\(\s*f["'].*(SELECT|INSERT|UPDATE|DELETE)|f["'].*(SELECT|INSERT|UPDATE|DELETE).*\{""", re.IGNORECASE),
        "Potential SQL injection via f-string interpolation.",
    ),
    (
        "SEC-004",
        "high",
        re.compile(r"""\b(eval|exec)\s*\(|shell\s*=\s*True"""),
        "Dangerous code execution or shell=True subprocess call detected.",
    ),
    (
        "SEC-005",
        "high",
        re.compile(r"""(dangerouslySetInnerHTML|\.innerHTML\s*=)"""),
        "Potential XSS sink detected in frontend code.",
    ),
]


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
    """Run static regex checks on added lines in a PR diff for secrets, SQLi, XSS, and unsafe calls."""
    findings: list[dict[str, Any]] = []
    lines = diff_text.splitlines()
    # Focus on added lines in unified diffs; if not a unified diff, scan all lines
    has_diff_markers = any(line.startswith("+") and not line.startswith("+++") for line in lines)

    for idx, line in enumerate(lines, start=1):
        if has_diff_markers and (not line.startswith("+") or line.startswith("+++")):
            continue
        clean_line = line[1:] if line.startswith("+") else line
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
    # Prevent infinite recursion if pytest itself invokes the test_runner agent
    if os.environ.get("AOS_TEST_RUNNER_ACTIVE") == "1":
        return {
            "status": "skipped",
            "exit_code": 0,
            "summary": "Skipped recursive pytest execution inside active test runner.",
        }

    path = Path(target_path)
    if not path.is_absolute():
        path = _REPO_ROOT / path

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
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(_REPO_ROOT),
            env=env,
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
