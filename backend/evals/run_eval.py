"""Deterministic evaluation suite for static security & HITL escalation accuracy.

Run with:
    python backend/evals/run_eval.py
"""

import json
from pathlib import Path

from app.agents.tools import scan_diff_for_secrets_and_vulns

DATASET_PATH = Path(__file__).parent / "dataset.json"


def run_evaluation() -> dict[str, float | int]:
    cases = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    tp = fp = tn = fn = 0
    hitl_correct = 0

    for case in cases:
        findings = scan_diff_for_secrets_and_vulns.invoke({"diff_text": case["diff"]})
        predicted_vuln = len(findings) > 0
        expected_vuln = case["label"] == "vulnerable"

        predicted_hitl = any(f.get("severity") == "critical" for f in findings)
        if predicted_hitl == case["expected_hitl"]:
            hitl_correct += 1

        if predicted_vuln and expected_vuln:
            tp += 1
        elif predicted_vuln and not expected_vuln:
            fp += 1
            print(f"[FP] {case['id']}: {findings}")
        elif not predicted_vuln and expected_vuln:
            fn += 1
            print(f"[FN] {case['id']}")
        else:
            tn += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall) / (precision + recall) if (precision + recall) else 0.0
    hitl_accuracy = hitl_correct / len(cases) if cases else 0.0

    metrics = {
        "total_cases": len(cases),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "hitl_accuracy": round(hitl_accuracy, 4),
    }
    print(json.dumps(metrics, indent=2))
    return metrics


if __name__ == "__main__":
    run_evaluation()
