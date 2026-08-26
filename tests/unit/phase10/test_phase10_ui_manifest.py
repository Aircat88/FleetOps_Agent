from __future__ import annotations

import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "webui" / "nanobot-phase10-ui-manifest.json"
CLASSIFICATIONS = {
    "upstream-identical",
    "extracted-upstream",
    "fleetops-adapter",
    "fleetops-only",
}


def test_phase10_ui_manifest_locks_sources_and_existing_fleetops_files():
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["upstream"]["lock_method"] == "sha256"
    assert payload["components"]

    for component in payload["components"]:
        assert component["classification"] in CLASSIFICATIONS
        assert len(component["nanobot_sha256"]) == 64
        assert component["adaptation"]
        assert component["verification"]
        fleetops_file = component["fleetops_file"]
        if fleetops_file is None:
            assert component["classification"] == "extracted-upstream"
            assert component["fleetops_sha256"] is None
            continue
        source = ROOT / fleetops_file
        assert source.is_file()
        actual_hash = hashlib.sha256(source.read_bytes()).hexdigest().upper()
        assert actual_hash == component["fleetops_sha256"]
        if component["classification"] == "upstream-identical":
            assert component["fleetops_sha256"] == component["nanobot_sha256"]
