from __future__ import annotations

import json
from pathlib import Path

from fleetops.prompts.catalog import PROMPT_REGISTRY
from fleetops.prompts.claude_source import source_string_array


def test_claude_prompt_golden_registry_hashes_and_boundaries() -> None:
    fixture = json.loads(Path("tests/fixtures/prompts/claude_prompt_golden.json").read_text(encoding="utf-8"))
    expected = {item["prompt_id"]: item for item in fixture["prompts"]}
    assert {item.prompt_id for item in PROMPT_REGISTRY.definitions} == set(expected)
    for definition in PROMPT_REGISTRY.definitions:
        item = expected[definition.prompt_id]
        assert definition.runtime_version == item["runtime_version"]
        assert definition.runtime_sha256 == item["runtime_sha256"]
        assert definition.source_files_and_symbols == tuple(item["source_files_and_symbols"])
        assert definition.source_sha256 == tuple(item["source_sha256"])
        assert tuple(block["block"] for block in definition.adaptation_manifest) == tuple(item["composition_order"])
        for fragment in item["required_fragments"]:
            assert fragment.lower() in definition.text.lower()
        for fragment in item["forbidden_fragments"]:
            assert fragment.lower() not in definition.text.lower()


def test_memory_prompt_preserves_complete_source_blocks_in_order() -> None:
    definitions = {item.prompt_id: item for item in PROMPT_REGISTRY.definitions}
    for prompt_id in ("memory.policy", "memory.review"):
        text = definitions[prompt_id].text
        blocks = (
            source_string_array("memory_types.ts", "TYPES_SECTION_INDIVIDUAL"),
            source_string_array("memory_types.ts", "WHAT_NOT_TO_SAVE_SECTION"),
        )
        positions = [text.index("\n".join(block)) for block in blocks]
        assert positions == sorted(positions)


def test_prompt_behavior_contract_cases() -> None:
    fixture = json.loads(Path("tests/fixtures/prompts/prompt_behavior_cases.json").read_text(encoding="utf-8"))
    definitions = {item.prompt_id: item for item in PROMPT_REGISTRY.definitions}
    for case in fixture["cases"]:
        definition = definitions[case["prompt_id"]]
        for fragment in case["required_fragments"]:
            assert fragment.lower() in definition.text.lower()
        if "expected_contract" in case:
            assert case["expected_contract"]
            assert case["input"]
