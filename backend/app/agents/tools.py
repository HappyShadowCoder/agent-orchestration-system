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


def _strip_python_comment(line: str) -> str:
    """Strip inline `# ...` comments outside single/double quotes."""
    in_quote: str | None = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote:
            escaped = True
            continue
        if ch in {"'", '"'}:
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
            continue
        if ch == "#" and in_quote is None:
            return line[:idx]
    return line


def _is_comment_line(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith(("#", "//", "/*", "*"))


# Regex patterns for deterministic static security checks on code lines (comments stripped)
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
        re.compile(
            r"""\b[a-zA-Z0-9_]*(password|secret|api_key|access_token|auth_token|signing_secret)\s*=\s*["'][^"']{4,}["']""",
            re.IGNORECASE,
        ),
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
            r"""\b(logger\.(debug|info|warning|error|critical)|print)\s*\([^)]*\b(token|api_key|secret|password|signing_secret)\b""",
            re.IGNORECASE,
        ),
        "Sensitive token, secret, or password may be leaked into application logs.",
    ),
]

_TIMING_SAFE_VAR_RE = re.compile(
    r"""\b(provided_sig|sig|signature|digest|hmac_val|expected_sig|secret|password|api_key|auth_token|signing_secret|token)\b""",
    re.IGNORECASE,
)
_NON_SECRET_TOKEN_RE = re.compile(
    r"""\btoken_(type|url|count|id|name|limit|length|expiry|ttl|scope|prefix)\b""",
    re.IGNORECASE,
)
_EQ_COMPARISON_RE = re.compile(
    r"""([a-zA-Z_][\w\.]*)\s*==\s*([^=,\)\n:#]+)""",
)
_LITERAL_RHS_RE = re.compile(
    r"""^\s*(["'].*["']|\d+(\.\d+)?|None|True|False|\[\]|\{\})\s*$"""
)


def _check_timing_attack(line_no: int, code_line: str) -> dict[str, Any] | None:
    """Flag `==` comparisons on secret/signature variables ONLY against non-literal expressions."""
    for match in _EQ_COMPARISON_RE.finditer(code_line):
        lhs, rhs = match.group(1).strip(), match.group(2).strip()
        if _NON_SECRET_TOKEN_RE.search(lhs) or _NON_SECRET_TOKEN_RE.search(rhs):
            continue
        if _LITERAL_RHS_RE.match(rhs) or _LITERAL_RHS_RE.match(lhs):
            continue
        if _TIMING_SAFE_VAR_RE.search(lhs) or _TIMING_SAFE_VAR_RE.search(rhs):
            return {
                "rule_id": "SEC-009",
                "severity": "medium",
                "line": line_no,
                "snippet": code_line.strip()[:120],
                "message": "Secret/signature compared with '=='; use hmac.compare_digest() to prevent timing attacks.",
            }
    return None


_OS_PATH_JOIN_RE = re.compile(r"""\bos\.path\.join\s*\(([^)]+)\)""")


_ALL_CAPS_CONST_RE = re.compile(r"""^[A-Z][A-Z0-9_]*$""")
_DYNAMIC_PATH_ARG_RE = re.compile(
    r"""^([a-zA-Z_][\w\.]*(\[[^\]]+\]|\([^)]*\))*|f["'].*["'])$"""
)


def _check_path_traversal(line_no: int, code_line: str) -> dict[str, Any] | None:
    """Flag os.path.join(base, dynamic_arg) including subscripts like request.args["f"].

    Skips constant string literals and ALL_CAPS constants (e.g., STATIC_DIR).
    """
    if "commonpath" in code_line or "relative_to" in code_line:
        return None
    for match in _OS_PATH_JOIN_RE.finditer(code_line):
        # Split on top-level commas only so call args like request.args.get("f", "") stay intact
        raw_args = match.group(1)
        args: list[str] = []
        depth = 0
        in_q: str | None = None
        buf: list[str] = []
        for ch in raw_args:
            if ch in {"'", '"'}:
                in_q = None if in_q == ch else (ch if in_q is None else in_q)
            elif in_q is None:
                if ch in "([":
                    depth += 1
                elif ch in ")]":
                    depth = max(0, depth - 1)
                elif ch == "," and depth == 0:
                    args.append("".join(buf).strip())
                    buf = []
                    continue
            buf.append(ch)
        if buf:
            args.append("".join(buf).strip())
        if len(args) < 2:
            continue
        for arg in args[1:]:
            if not arg:
                continue
            if (arg.startswith('"') and arg.endswith('"')) or (arg.startswith("'") and arg.endswith("'")):
                continue
            if arg in {"__file__", "os.pardir", ".."} or _ALL_CAPS_CONST_RE.match(arg):
                continue
            if _DYNAMIC_PATH_ARG_RE.match(arg):
                return {
                    "rule_id": "SEC-008",
                    "severity": "critical",
                    "line": line_no,
                    "snippet": code_line.strip()[:120],
                    "message": (
                        f"Potential path traversal: dynamic value '{arg}' joined via os.path.join() "
                        "without verifying containment (e.g., os.path.commonpath / Path.relative_to)."
                    ),
                }
    return None


def _find_docstring_lines(added_lines: list[tuple[int, str]]) -> set[int]:
    """Return original diff line numbers belonging to TRUE Python docstrings only.

    Uses `ast` so triple-quoted assignments (`q = \"\"\"...\"\"\"`) and calls
    (`execute(f\"\"\"...\"\"\")`) are NEVER skipped. Falls back conservatively on
    unparseable partial diffs by only skipping standalone triple-quoted blocks
    immediately after a `def`/`class` header or at the start of a file.
    """
    if not added_lines:
        return set()
    code = "\n".join(text for _, text in added_lines)
    doc_lines: set[int] = set()
    try:
        tree = ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if not node.body:
                    continue
                first = node.body[0]
                if (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)
                ):
                    start = first.lineno - 1
                    end = (first.end_lineno or first.lineno) - 1
                    for i in range(max(0, start), min(len(added_lines), end + 1)):
                        doc_lines.add(added_lines[i][0])
        return doc_lines
    except SyntaxError:
        pass

    # Conservative fallback for partial/mixed diffs: skip only standalone triple-quoted
    # blocks that immediately follow a `def`/`class` header line (ending in ':') and do
    # NOT trail with `.format(`, `%`, or `)` (which indicate executable SQL/code strings).
    i = 0
    while i < len(added_lines):
        line_no, raw = added_lines[i]
        stripped = raw.strip()
        prev_is_header = (
            i == 0
            or added_lines[i - 1][1].strip().endswith(":")
            and re.match(r"^(async\s+)?(def|class)\s+", added_lines[i - 1][1].strip()) is not None
        )
        if prev_is_header and stripped.startswith(('"""', "'''")):
            delim = stripped[:3]
            if stripped.count(delim) >= 2 and stripped.endswith(delim):
                doc_lines.add(line_no)
                i += 1
                continue
            if stripped.count(delim) == 1:
                block = [line_no]
                j = i + 1
                closed = False
                while j < len(added_lines):
                    b_no, b_raw = added_lines[j]
                    b_strip = b_raw.strip()
                    block.append(b_no)
                    if delim in b_strip:
                        closed = b_strip.endswith(delim)
                        break
                    j += 1
                if closed:
                    doc_lines.update(block)
                    i = j + 1
                    continue
        i += 1
    return doc_lines


def _scan_multiline_sqli(added_lines: list[tuple[int, str]], existing_lines: set[int]) -> list[dict[str, Any]]:
    """Catch SQL queries constructed across multiple lines with .format(), %, concat, or f-strings."""
    findings: list[dict[str, Any]] = []
    sql_keyword_re = re.compile(r"""\b(SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b""", re.IGNORECASE)
    unsafe_tail_re = re.compile(r"""(\.format\s*\(|["']\s*%\s*[^=\s]|["']\s*\+\s*[a-zA-Z_])""")
    fstring_start_re = re.compile(r"""\bf(""" + '"""' + r"""|'''|"|')""")
    interp_brace_re = re.compile(r"""\{[a-zA-Z_][^\}]*\}""")
    n = len(added_lines)
    for i in range(n):
        line_no, text = added_lines[i]
        if line_no in existing_lines or not sql_keyword_re.search(text):
            continue
        window = added_lines[i : min(i + 6, n)]
        joined = " ".join(t.strip() for _, t in window)
        # Also look back up to 2 lines for an opening `f"""` / `f'''` / `.execute(f"""`
        lookback = " ".join(t.strip() for _, t in added_lines[max(0, i - 2) : i + 1])
        is_fstring_sqli = bool(fstring_start_re.search(lookback) and interp_brace_re.search(joined))
        if unsafe_tail_re.search(joined) or is_fstring_sqli:
            report_line, report_snip = line_no, text.strip()[:120]
            for w_line, w_text in window:
                if unsafe_tail_re.search(w_text) or (is_fstring_sqli and interp_brace_re.search(w_text)):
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
    """Use Python's ast module (plus regex fallback for partial diffs) to catch mutable default args."""
    findings: list[dict[str, Any]] = []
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
    """Run static regex + comment-aware + AST checks on added lines in a PR diff."""
    findings: list[dict[str, Any]] = []
    added_lines: list[tuple[int, str]] = []
    lines = diff_text.splitlines()
    has_diff_markers = any(line.startswith("+") and not line.startswith("+++") for line in lines)

    # First collect all non-comment raw added lines, then identify TRUE Python docstring
    # lines via AST so assignments like `q = """SELECT ..."""` are NEVER skipped.
    candidate_lines: list[tuple[int, str]] = []
    for idx, line in enumerate(lines, start=1):
        if has_diff_markers and (not line.startswith("+") or line.startswith("+++")):
            continue
        raw_line = line[1:] if line.startswith("+") else line
        if _is_comment_line(raw_line):
            continue
        candidate_lines.append((idx, raw_line))

    doc_line_nos = _find_docstring_lines(candidate_lines)

    for idx, raw_line in candidate_lines:
        if idx in doc_line_nos:
            continue
        code_line = _strip_python_comment(raw_line)
        if not code_line.strip():
            continue
        added_lines.append((idx, code_line))

        for rule_id, severity, pattern, message in _SECURITY_PATTERNS:
            if pattern.search(code_line):
                findings.append(
                    {
                        "rule_id": rule_id,
                        "severity": severity,
                        "line": idx,
                        "snippet": raw_line.strip()[:120],
                        "message": message,
                    }
                )
        path_finding = _check_path_traversal(idx, code_line)
        if path_finding:
            path_finding["snippet"] = raw_line.strip()[:120]
            findings.append(path_finding)
        timing_finding = _check_timing_attack(idx, code_line)
        if timing_finding:
            timing_finding["snippet"] = raw_line.strip()[:120]
            findings.append(timing_finding)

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
    """Execute pytest on a local repo path inside a subprocess with containment & 30s timeout.

    NOTE: Only invoke this for local self-repo checks. For external GitHub PRs, use
    `app.sandbox.run_target_repo_tests()` so we never misleadingly run AOS Triage's own tests.
    """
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
            "summary": f"pytest timed out after 30s on '{target_path}'.",
        }
