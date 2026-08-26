from __future__ import annotations

import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "tests" / "fixtures" / "prompts" / "phase10_tool_provenance.json"


def test_phase10_tool_provenance_locks_contract_sources_and_runtime_files():
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["source_snapshot"]["license_authority"]
    assert len(payload["tool_families"]) == 6
    for family in payload["tool_families"]:
        assert family["id"] and family["adaptation"]
        for source in family["source_files_and_symbols"]:
            assert "#" in source["path"] and len(source["sha256"]) == 64
        for runtime in family["fleetops_files_and_symbols"]:
            path, _symbol = runtime["path"].split("#", 1)
            content = (ROOT / path).read_bytes()
            assert hashlib.sha256(content).hexdigest().upper() == runtime["sha256"]
