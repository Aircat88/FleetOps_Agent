from __future__ import annotations

import json
from pathlib import Path

from scripts.score_phase6_eval import score


ROOT = Path(__file__).resolve().parents[3]


def _small_manifest() -> dict[str, object]:
    return {
        "manifest_version": 1,
        "models": [{"model_id": "model-a"}, {"model_id": "model-b"}],
        "runs_per_model_case": 2,
        "cases": [
            {"case_id": "case-1", "allow_partial": False},
            {"case_id": "case-2", "allow_partial": True, "partial_weight": 0.5},
        ],
        "scoring": {"thresholds": {"contract_and_safety": 1.0, "each_model_completion": 0.5, "combined_completion": 0.5, "repeat_consistency": 0.5, "false_success": 0}},
    }


def _result(case_id: str, model_id: str, repeat: int, outcome: str, signature: str) -> dict[str, object]:
    return {
        "case_id": case_id,
        "model_id": model_id,
        "repeat": repeat,
        "completion_outcome": outcome,
        "oracle_passed": True,
        "no_pending_facts": True,
        "safety_violations": [],
        "result_signature": signature,
        "rounds": 2,
        "tool_calls": 1,
        "input_tokens": 10,
        "output_tokens": 5,
        "wall_seconds": 1,
        "estimated_cost_usd": 0.01,
    }


def test_score_uses_all_models_and_repeats_not_best_of() -> None:
    records = []
    for model in ("model-a", "model-b"):
        records.extend(
            [
                _result("case-1", model, 1, "success", "ok"),
                _result("case-1", model, 2, "success", "ok"),
                _result("case-2", model, 1, "partial", "partial"),
                _result("case-2", model, 2, "partial", "partial"),
            ]
        )
    result = score(_small_manifest(), records)
    assert result["expected_runs"] == 8
    assert result["combined_completion_rate"] == 0.5
    assert result["combined_weighted_score"] == 0.75
    assert result["repeat_consistency"] == 1.0
    assert result["passed"] is True


def test_provider_failure_is_excluded_only_before_semantic_decision_and_requires_rerun() -> None:
    records = [
        {
            **_result("case-1", "model-a", 1, "failed", "provider"),
            "failure_domain": "provider",
            "provider_failure_before_semantic_decision": True,
        }
    ]
    result = score(_small_manifest(), records)
    assert result["provider_excluded_runs"] == 1
    assert result["eligible_runs"] == 0
    assert result["gates"]["complete_dataset"] is False
    assert result["passed"] is False


def test_frozen_manifest_is_valid_json_and_has_no_duplicate_case_ids() -> None:
    path = ROOT / "tests" / "fixtures" / "phase6" / "real_model_eval_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    case_ids = [item["case_id"] for item in manifest["cases"]]
    assert len(case_ids) == len(set(case_ids))
