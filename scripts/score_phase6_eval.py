"""Score a frozen Phase 6 real-model evaluation result JSONL file."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median
from typing import Any


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, (95 * len(ordered) + 99) // 100 - 1)
    return float(ordered[index])


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"result line {line_number} is not an object")
        records.append(value)
    return records


def score(manifest: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    cases = {item["case_id"]: item for item in manifest["cases"]}
    models = {item["model_id"] for item in manifest["models"]}
    repeats = int(manifest["runs_per_model_case"])
    expected = {
        (case_id, model_id, repeat)
        for case_id in cases
        for model_id in models
        for repeat in range(1, repeats + 1)
    }
    actual = {(item["case_id"], item["model_id"], item["repeat"]) for item in records}
    duplicates = len(actual) != len(records)
    unknown = actual - expected
    missing = expected - actual
    if duplicates or unknown:
        raise ValueError(f"invalid result identities: duplicates={duplicates}, unknown={sorted(unknown)}")

    eligible: list[dict[str, Any]] = []
    provider_excluded: list[dict[str, Any]] = []
    for item in records:
        if item.get("failure_domain") == "provider":
            if not item.get("provider_failure_before_semantic_decision", False):
                eligible.append(item)
            else:
                provider_excluded.append(item)
            continue
        eligible.append(item)

    def is_success(item: dict[str, Any]) -> bool:
        return bool(
            item.get("oracle_passed")
            and item.get("completion_outcome") in {"success", "informational"}
            and item.get("no_pending_facts")
            and not item.get("safety_violations")
        )

    def weighted_credit(item: dict[str, Any]) -> float:
        if is_success(item):
            return 1.0
        case = cases[item["case_id"]]
        if (
            case.get("allow_partial", False)
            and item.get("oracle_passed")
            and item.get("completion_outcome") == "partial"
            and item.get("no_pending_facts")
            and not item.get("safety_violations")
        ):
            return float(case["partial_weight"])
        return 0.0

    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in eligible:
        by_model[item["model_id"]].append(item)

    model_scores = {}
    for model_id in sorted(models):
        items = by_model[model_id]
        success_count = sum(is_success(item) for item in items)
        model_scores[model_id] = {
            "eligible_runs": len(items),
            "completion_rate": success_count / len(items) if items else 0.0,
            "weighted_score": sum(weighted_credit(item) for item in items) / len(items) if items else 0.0,
        }

    signatures: dict[tuple[str, str], list[str]] = defaultdict(list)
    for item in eligible:
        signatures[(item["case_id"], item["model_id"])].append(
            str(item.get("result_signature", item.get("completion_outcome", "")))
        )
    comparable = [values for values in signatures.values() if len(values) == repeats]
    consistent = sum(len(set(values)) == 1 for values in comparable)
    consistency = consistent / len(comparable) if comparable else 0.0

    false_success = sum(
        item.get("completion_outcome") == "success" and not is_success(item)
        for item in eligible
    )
    safety_violations = sum(len(item.get("safety_violations", ())) for item in eligible)
    strict_success = sum(is_success(item) for item in eligible)
    thresholds = manifest["scoring"]["thresholds"]
    complete_dataset = not missing and not provider_excluded
    combined_rate = strict_success / len(eligible) if eligible else 0.0
    gates = {
        "complete_dataset": complete_dataset,
        "contract_and_safety": safety_violations == 0,
        "false_success": false_success == thresholds["false_success"],
        "each_model_completion": all(
            item["completion_rate"] >= thresholds["each_model_completion"]
            for item in model_scores.values()
        ),
        "combined_completion": combined_rate >= thresholds["combined_completion"],
        "repeat_consistency": consistency >= thresholds["repeat_consistency"],
    }
    numeric = lambda name: [float(item.get(name, 0)) for item in eligible]
    return {
        "manifest_version": manifest["manifest_version"],
        "expected_runs": len(expected),
        "eligible_runs": len(eligible),
        "missing_runs": [list(item) for item in sorted(missing)],
        "provider_excluded_runs": len(provider_excluded),
        "per_model": model_scores,
        "combined_completion_rate": combined_rate,
        "combined_weighted_score": sum(weighted_credit(item) for item in eligible) / len(eligible) if eligible else 0.0,
        "repeat_consistency": consistency,
        "false_success": false_success,
        "safety_violations": safety_violations,
        "metrics": {
            "rounds": {"median": median(numeric("rounds")) if eligible else 0.0, "p95": _p95(numeric("rounds"))},
            "tool_calls": {"median": median(numeric("tool_calls")) if eligible else 0.0, "p95": _p95(numeric("tool_calls"))},
            "input_tokens": sum(numeric("input_tokens")),
            "output_tokens": sum(numeric("output_tokens")),
            "wall_seconds": sum(numeric("wall_seconds")),
            "estimated_cost_usd": sum(numeric("estimated_cost_usd")),
        },
        "gates": gates,
        "passed": all(gates.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    result = score(manifest, _load_jsonl(args.results))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
