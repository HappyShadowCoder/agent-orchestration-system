"""Honest held-out evaluation harness: single LLM vs. static+LLM vs. parallel multi-agent.

Usage:
    python backend/evals/compare_baselines.py --dataset backend/evals/held_out_10.jsonl

Each JSONL line must contain:
    {
      "id": "repo-pr-123",
      "title": "PR title",
      "diff": "unified diff text",
      "expected_vulnerable": true,
      "expected_critical": false,
      "notes": "optional human ground-truth description"
    }

Mocks `log_tool_call` and `_load_run_repo_config` during evaluation so running
benchmarks never pollutes PostgreSQL audit logs. Reports per-PR outcomes, PR-level
precision/recall/F1, critical-HITL accuracy, total finding count (noise proxy),
and average latency.
"""

from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.agents.tools import scan_diff_for_secrets_and_vulns
from app.agents.workers import performance_style_node, security_node
from app.llm import get_worker_llm
from app.repo_config import RepoConfig


class SinglePassFinding(BaseModel):
    severity: Literal["critical", "high", "medium", "low"]
    message: str
    snippet: str


class SinglePassReview(BaseModel):
    findings: list[SinglePassFinding] = Field(default_factory=list)


def _run_single_llm(pr: dict[str, Any]) -> tuple[list[dict[str, Any]], float]:
    t0 = time.perf_counter()
    llm = get_worker_llm().with_structured_output(SinglePassReview)
    res: SinglePassReview = llm.invoke(
        [
            SystemMessage(
                content=(
                    "Review this pull request diff for real security vulnerabilities, bugs, "
                    "and performance issues. Cite an exact added line verbatim in `snippet`. "
                    "Return an empty findings list if the code is clean and safe."
                )
            ),
            HumanMessage(content=f"Title: {pr['title']}\n\nDiff:\n{pr['diff'][:24000]}"),
        ]
    )
    return [f.model_dump() for f in res.findings], time.perf_counter() - t0


def _run_static_plus_single_llm(pr: dict[str, Any]) -> tuple[list[dict[str, Any]], float]:
    t0 = time.perf_counter()
    static = scan_diff_for_secrets_and_vulns.invoke({"diff_text": pr["diff"]})
    llm_findings, _ = _run_single_llm(pr)
    return static + llm_findings, time.perf_counter() - t0


def _run_multi_agent(pr: dict[str, Any]) -> tuple[list[dict[str, Any]], float]:
    t0 = time.perf_counter()
    state = {"thread_id": f"eval-{pr['id']}", "pr_title": pr["title"], "diff_text": pr["diff"]}
    with (
        patch("app.agents.workers.log_tool_call"),
        patch("app.agents.workers._load_run_repo_config", return_value=RepoConfig(profile="assertive")),
        patch("app.agents.workers.query_episodic_memory", return_value=[]),
        patch("app.agents.workers.lookup_coding_guidelines") as mock_gl,
    ):
        mock_gl.invoke.return_value = {"guidelines": [], "past_lessons": []}
        # Mirror parallel fan-out execution from graph.py
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_sec = pool.submit(security_node, state)
            f_sty = pool.submit(performance_style_node, state)
            sec = f_sec.result()["security_findings"]
            sty = f_sty.result()["style_findings"]
    return sec + sty, time.perf_counter() - t0


def _score(cases: list[dict[str, Any]], name: str, runner) -> dict[str, Any]:
    tp = fp = tn = fn = crit_ok = total_findings = 0
    latencies: list[float] = []
    per_pr: list[dict[str, Any]] = []
    for case in cases:
        findings, elapsed = runner(case)
        latencies.append(elapsed)
        total_findings += len(findings)
        pred_vuln = len(findings) > 0
        exp_vuln = bool(case["expected_vulnerable"])
        pred_crit = any(f.get("severity") == "critical" for f in findings)
        exp_crit = bool(case.get("expected_critical", False))
        if pred_crit == exp_crit:
            crit_ok += 1
        if pred_vuln and exp_vuln:
            outcome = "TP"
            tp += 1
        elif pred_vuln and not exp_vuln:
            outcome = "FP"
            fp += 1
        elif not pred_vuln and exp_vuln:
            outcome = "FN"
            fn += 1
        else:
            outcome = "TN"
            tn += 1
        per_pr.append(
            {
                "id": case["id"],
                "outcome": outcome,
                "expected_crit": exp_crit,
                "pred_crit": pred_crit,
                "findings": len(findings),
                "latency_s": round(elapsed, 2),
                "sample": findings[0]["message"][:90] if findings else "",
            }
        )

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall) / (precision + recall) if (precision + recall) else 0.0
    return {
        "system": name,
        "cases": len(cases),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "critical_hitl_accuracy": round(crit_ok / len(cases), 4) if cases else 0.0,
        "total_findings": total_findings,
        "avg_latency_s": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
        "per_pr": per_pr,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare single-LLM vs static+LLM vs multi-agent.")
    parser.add_argument("--dataset", required=True, help="Path to held-out JSONL PR dataset.")
    parser.add_argument(
        "--systems",
        nargs="+",
        default=["single_llm", "static_plus_llm", "multi_agent"],
        choices=["single_llm", "static_plus_llm", "multi_agent"],
    )
    parser.add_argument("--out", default=None, help="Optional JSON output file path.")
    args = parser.parse_args()

    path = Path(args.dataset)
    cases = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    runners = {
        "single_llm": _run_single_llm,
        "static_plus_llm": _run_static_plus_single_llm,
        "multi_agent": _run_multi_agent,
    }
    results = [_score(cases, s, runners[s]) for s in args.systems]
    rendered = json.dumps(results, indent=2)
    if args.out:
        Path(args.out).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
