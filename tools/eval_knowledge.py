"""Score exported Knowledge retrieval observations against the fixed evaluation set.

The integration harness writes one JSON line per question with ``query``,
``project_id``, ``document_ids``, ``locations``, ``cited``, ``latency_ms``,
and ``mode`` (``warm`` or ``fts_fallback``).  This utility is deliberately
offline: it never sends project text, queries, keys, or vectors to a service.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(value) for value in path.read_text(encoding="utf-8").splitlines() if value.strip()]


def percentile(values: list[float], value: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int((len(ordered) - 1) * value)))]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--questions", type=Path, default=Path("tests/eval/knowledge/questions.jsonl"))
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    questions = lines(args.questions)
    results = {(str(row.get("project_id")), str(row.get("query"))): row for row in lines(args.results)}
    if len(questions) < 30:
        raise SystemExit("evaluation set must contain at least 30 questions")
    recall = mrr = citation = no_answer_false_citations = 0
    answerable = no_answer = cross_project_leaks = 0
    warm: list[float] = []; fallback: list[float] = []; cache_rates: list[float] = []
    for item in questions:
        expected = set(str(value) for value in item["expected_document_ids"])
        result = results.get((str(item["project_id"]), str(item["query"])), {})
        found = [str(value) for value in result.get("document_ids", [])]
        locations = set(str(value) for value in result.get("locations", []))
        if any(str(value) != str(item["project_id"]) for value in result.get("project_ids", [item["project_id"]])):
            cross_project_leaks += 1
        latency = result.get("latency_ms")
        if isinstance(latency, (int, float)):
            (fallback if result.get("mode") == "fts_fallback" else warm).append(float(latency))
        rate = result.get("cache_reuse_rate")
        if isinstance(rate, (int, float)):
            cache_rates.append(float(rate))
        if bool(item["answerable"]):
            answerable += 1
            match_positions = [index + 1 for index, value in enumerate(found[:5]) if value in expected]
            if match_positions:
                recall += 1; mrr += 1 / match_positions[0]
            if bool(result.get("cited")) and expected.intersection(found) and set(str(value) for value in item["expected_locations"]).intersection(locations):
                citation += 1
        else:
            no_answer += 1
            if bool(result.get("cited")):
                no_answer_false_citations += 1
    report = {
        "questions": len(questions),
        "hit_recall_at_5": recall / answerable if answerable else 0,
        "mrr_at_5": mrr / answerable if answerable else 0,
        "citation_accuracy": citation / answerable if answerable else 0,
        "no_answer_false_citation_rate": no_answer_false_citations / no_answer if no_answer else 0,
        "cross_project_leaks": cross_project_leaks,
        "warm_search_p95_ms": percentile(warm, 0.95),
        "fts_fallback_p95_ms": percentile(fallback, 0.95),
        "rebuild_cache_reuse_rate": min(cache_rates) if cache_rates else 0,
    }
    report["passed"] = (
        report["hit_recall_at_5"] >= 0.85 and report["mrr_at_5"] >= 0.70
        and report["citation_accuracy"] >= 0.95 and report["no_answer_false_citation_rate"] <= 0.05
        and report["cross_project_leaks"] == 0 and report["warm_search_p95_ms"] <= 8_000
        and report["fts_fallback_p95_ms"] <= 300 and report["rebuild_cache_reuse_rate"] >= 1.0
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
