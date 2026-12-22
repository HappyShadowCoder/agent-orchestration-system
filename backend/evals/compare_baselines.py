"""Honest held-out evaluation harness: single LLM vs. static+LLM vs. parallel multi-agent.

Usage:
    python backend/evals/compare_baselines.py --dataset path/to/held_out_prs.jsonl

Each JSONL line must contain:
    {
      "id": "repo-pr-123",
      "title": "PR title",
      "diff": "unified diff text",
      "expected_vulnerable": true,
      "expected_critical": false,
      "notes": "optional human ground-truth description"
    }

This script intentionally ships with NO pre-baked "win" numbers—run it on 30-50
real, unseen PRs whose patterns are NOT referenced in the prompts.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.agents.tools import scan_diff_for_secrets_and_vulns
from app.agents.workers import performance_style_node, security_node
from app.llm import get_worker_llm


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
                    "and performance issues. Cite an exact added line verbatim in `snippet`."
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
    sec = security_node(state)["security_findings"]
    sty = performance_style_node(state)["style_findings"]
    return sec + sty, time.perf_counter() - t0


def _score(cases: list[dict[str, Any]], name: str, runner) -> dict[str, Any]:
    tp = fp = tn = fn = crit_ok = 0
    latencies: list[float] = []
    for case in cases:
        findings, elapsed = runner(case)
        latencies.append(elapsed)
        pred_vuln = len(findings) > 0
        exp_vuln = bool(case["expected_vulnerable"])
        pred_crit = any(f.get("severity") == "critical" for f in findings)
        if pred_crit == bool(case.get("expected_critical", False)):
            crit_ok += 1
        if pred_vuln and exp_vuln:
            tp += 1
        elif pred_vuln and not exp_vuln:
            fp += 1
        elif not pred_vuln and exp_vuln:
            fn += 1
        else:
            tn += 1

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
        "avg_latency_s": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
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
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
