from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


ROOT = Path(__file__).parents[2]


def test_wheel_contains_webui_bundle_and_upstream_licenses(tmp_path: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            ".",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(tmp_path),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(tmp_path.glob("fleetops_agent-*.whl"))
    with ZipFile(wheel) as archive:
        names = set(archive.namelist())

    assert "fleetops/webui/dist/index.html" in names
    assert any(name.startswith("fleetops/webui/dist/assets/") and name.endswith(".js") for name in names)
    assert any(name.startswith("fleetops/webui/dist/assets/") and name.endswith(".css") for name in names)
    assert any(name.startswith("fleetops/webui/dist/assets/") and name.endswith(".woff2") for name in names)
    assert any(name.endswith("/licenses/webui/NANOBOT_LICENSE") for name in names)
    assert any(name.endswith("/licenses/webui/NOTO_SANS_SC_LICENSE") for name in names)
    assert any(name.endswith("/licenses/webui/NOTICE.md") for name in names)
