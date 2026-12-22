import os

from app.agents.tools import run_sandboxed_pytest, scan_diff_for_secrets_and_vulns


def test_scan_detects_secret_and_sqli():
    diff = (
        "diff --git a/app.py b/app.py\n"
        "+ api_key = 'sk-1234567890abcdefghijklmnop'\n"
        "+ cursor.execute(f\"SELECT * FROM users WHERE id={uid}\")\n"
        "- old_safe_line = 'ignored'\n"
    )
    findings = scan_diff_for_secrets_and_vulns.invoke({"diff_text": diff})
    rule_ids = {f["rule_id"] for f in findings}
    assert "SEC-001" in rule_ids or "SEC-002" in rule_ids
    assert "SEC-003" in rule_ids
    assert all(f["severity"] == "critical" for f in findings)


def test_scan_detects_xss_and_shell_true():
    diff = (
        "+ subprocess.run(cmd, shell=True)\n"
        "+ return <div dangerouslySetInnerHTML={{ __html: userInput }} />\n"
    )
    findings = scan_diff_for_secrets_and_vulns.invoke({"diff_text": diff})
    rule_ids = {f["rule_id"] for f in findings}
    assert "SEC-004" in rule_ids
    assert "SEC-005" in rule_ids


def test_scan_clean_diff_returns_empty():
    diff = (
        "+ def add(a: int, b: int) -> int:\n"
        "+     \"\"\"Add two integers.\"\"\"\n"
        "+     return a + b\n"
    )
    assert scan_diff_for_secrets_and_vulns.invoke({"diff_text": diff}) == []


def test_pytest_runner_recursion_guard(monkeypatch):
    monkeypatch.setenv("AOS_TEST_RUNNER_ACTIVE", "1")
    result = run_sandboxed_pytest.invoke({"target_path": "backend/tests"})
    assert result["status"] == "skipped"
    assert result["exit_code"] == 0
    assert os.environ["AOS_TEST_RUNNER_ACTIVE"] == "1"


def test_scan_detects_multiline_sqli_and_timing_attack():
    diff = (
        "+ is_valid = provided_sig == expected\n"
        "+ query = (\n"
        "+     \"SELECT cache_key, payload \"\n"
        "+     \"FROM query_cache WHERE scope = '{}'\"\n"
        "+ ).format(scope)\n"
    )
    findings = scan_diff_for_secrets_and_vulns.invoke({"diff_text": diff})
    rule_ids = {f["rule_id"] for f in findings}
    assert "SEC-003" in rule_ids
    assert "SEC-009" in rule_ids


def test_scanner_reviewer_probes_path_traversal_comments_and_token_type():
    # 1. Must catch os.path.join(BASE_DIR, user_input) regardless of variable name
    traversal = scan_diff_for_secrets_and_vulns.invoke(
        {"diff_text": "+ target = os.path.join(BASE_DIR, user_input)\n"}
    )
    assert any(f["rule_id"] == "SEC-008" and f["severity"] == "critical" for f in traversal)

    # 2. Must NOT flag constant literal joins
    const_join = scan_diff_for_secrets_and_vulns.invoke(
        {"diff_text": '+ cfg = os.path.join(BASE_DIR, "config.json")\n'}
    )
    assert const_join == []

    # 3. Must NOT flag token_type == "bearer"
    token_type = scan_diff_for_secrets_and_vulns.invoke(
        {"diff_text": '+ if token_type == "bearer":\n+     pass\n'}
    )
    assert token_type == []

    # 4. Must NOT flag comments mentioning eval()
    comment = scan_diff_for_secrets_and_vulns.invoke(
        {"diff_text": "+ # Never use eval() on untrusted input\n+ x = 1  # avoids eval()\n"}
    )
    assert comment == []

    # 5. Must STILL flag credentials containing '#' inside quotes (quote-aware comment stripping)
    hash_pw = scan_diff_for_secrets_and_vulns.invoke(
        {"diff_text": '+ password = "abc#12345"\n'}
    )
    assert any(f["rule_id"] == "SEC-002" and f["severity"] == "critical" for f in hash_pw)

    # 6. Must catch subscript path traversal like request.args["f"]
    subscript_traversal = scan_diff_for_secrets_and_vulns.invoke(
        {"diff_text": '+ target = os.path.join(BASE_DIR, request.args["f"])\n'}
    )
    assert any(f["rule_id"] == "SEC-008" and f["severity"] == "critical" for f in subscript_traversal)

    # 7. Must NOT flag ALL_CAPS constants like STATIC_DIR
    const_dir = scan_diff_for_secrets_and_vulns.invoke(
        {"diff_text": "+ path = os.path.join(BASE_DIR, STATIC_DIR)\n"}
    )
    assert const_dir == []

    # 8. Must NOT flag real function/module docstrings mentioning eval()
    docstring = scan_diff_for_secrets_and_vulns.invoke(
        {
            "diff_text": (
                "+ def helper(x: int) -> int:\n"
                '+     """Helper docs.\n'
                "+     Never use eval() here.\n"
                '+     """\n'
                "+     return x\n"
            )
        }
    )
    assert docstring == []

    # 9. Must STILL flag triple-quoted SQLi using .format() (regression test)
    triple_format_sqli = scan_diff_for_secrets_and_vulns.invoke(
        {
            "diff_text": (
                '+ q = """\n'
                "+ SELECT * FROM users WHERE id = {}\n"
                '+ """.format(uid)\n'
            )
        }
    )
    assert any(f["rule_id"] == "SEC-003" and f["severity"] == "critical" for f in triple_format_sqli)

    # 10. Must flag multi-line triple-quoted f-string SQLi inside execute()
    triple_fstring_sqli = scan_diff_for_secrets_and_vulns.invoke(
        {
            "diff_text": (
                '+ cursor.execute(f"""\n'
                "+ SELECT * FROM users WHERE id = {uid}\n"
                '+ """)\n'
            )
        }
    )
    assert any(f["rule_id"] == "SEC-003" and f["severity"] == "critical" for f in triple_fstring_sqli)
