"""Bounded fixed probes for local Python environments."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import platform
import shutil
import sys
from typing import Literal

from fleetops.application.ports.local_system_inspection import (
    LocalSystemInspectionResult,
    PythonEnvironmentInfo,
)


DiscoverySource = Literal[
    "current_process", "path", "py_launcher", "conda", "workspace"
]


class LocalSystemInspector:
    async def inspect_python_environments(
        self,
        *,
        workspace_root: Path | None,
        include_workspace: bool,
        include_conda: bool,
        timeout_seconds: float,
    ) -> LocalSystemInspectionResult:
        candidates: dict[str, tuple[Path, set[DiscoverySource], str | None]] = {}
        warnings: list[str] = []
        methods: list[str] = ["current_process"]

        self._add(candidates, Path(sys.executable), "current_process")
        for name in ("python.exe", "python3.exe", "python", "python3"):
            resolved = shutil.which(name)
            if resolved:
                self._add(candidates, Path(resolved), "path")
        if any("path" in item[1] for item in candidates.values()):
            methods.append("path")

        launcher = shutil.which("py.exe") or shutil.which("py")
        if launcher:
            output, error = await self._run_fixed(
                (launcher, "-0p"), timeout_seconds=min(timeout_seconds, 5.0)
            )
            if error:
                warnings.append(f"Python Launcher probe unavailable: {error}")
            else:
                methods.append("py_launcher")
                for path in self._launcher_paths(output):
                    self._add(candidates, path, "py_launcher")

        if include_conda:
            conda = shutil.which("conda.exe") or shutil.which("conda")
            if conda:
                output, error = await self._run_fixed(
                    (conda, "env", "list", "--json"),
                    timeout_seconds=min(timeout_seconds, 8.0),
                )
                if error:
                    warnings.append(f"Conda probe unavailable: {error}")
                else:
                    try:
                        roots = json.loads(output).get("envs", ())
                        if not isinstance(roots, list):
                            raise ValueError("envs is not a list")
                        methods.append("conda")
                        for root in roots:
                            if isinstance(root, str):
                                self._add(
                                    candidates,
                                    Path(root) / ("python.exe" if os.name == "nt" else "bin/python"),
                                    "conda",
                                    environment_root=root,
                                )
                    except (json.JSONDecodeError, ValueError, AttributeError):
                        warnings.append("Conda returned an invalid environment list.")

        if include_workspace and workspace_root is not None:
            found_workspace = False
            for name in (".venv", "venv", ".conda"):
                root = workspace_root / name
                executable = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
                if executable.is_file():
                    found_workspace = True
                    self._add(
                        candidates,
                        executable,
                        "workspace",
                        environment_root=str(root.resolve()),
                    )
            if found_workspace:
                methods.append("workspace")

        environments = await asyncio.gather(*(
            self._inspect_candidate(path, sources, root, timeout_seconds)
            for path, sources, root in candidates.values()
        ))
        environments = tuple(sorted(environments, key=lambda item: os.path.normcase(item.interpreter_path)))
        return LocalSystemInspectionResult(
            platform=platform.system().lower(),
            environments=environments,
            discovery_methods=tuple(dict.fromkeys(methods)),
            incomplete=bool(warnings) or any(item.confidence != "confirmed" for item in environments),
            warnings=tuple(warnings),
        )

    async def _inspect_candidate(
        self,
        path: Path,
        sources: set[DiscoverySource],
        environment_root: str | None,
        timeout_seconds: float,
    ) -> PythonEnvironmentInfo:
        resolved = path.expanduser().resolve(strict=False)
        probe = (
            "import json,platform,sys;"
            "print(json.dumps({'version':platform.python_version(),"
            "'implementation':platform.python_implementation().lower(),"
            "'architecture':platform.architecture()[0],"
            "'prefix':sys.prefix,'base_prefix':getattr(sys,'base_prefix',sys.prefix)}))"
        )
        output, error = await self._run_fixed(
            (str(resolved), "-I", "-S", "-c", probe),
            timeout_seconds=min(timeout_seconds, 5.0),
        )
        data: dict[str, object] = {}
        warnings: tuple[str, ...] = ()
        confidence: Literal["confirmed", "reported", "candidate"] = "confirmed"
        if error:
            confidence = "candidate"
            warnings = (f"Interpreter probe unavailable: {error}",)
        else:
            try:
                parsed = json.loads(output.strip())
                if isinstance(parsed, dict):
                    data = parsed
                else:
                    raise ValueError
            except (json.JSONDecodeError, ValueError):
                confidence = "reported"
                warnings = ("Interpreter returned an invalid identity response.",)

        prefix = environment_root or (
            str(data.get("prefix")) if data.get("prefix") else None
        )
        base_prefix = str(data.get("base_prefix")) if data.get("base_prefix") else None
        kind = self._environment_kind(sources, resolved, prefix, base_prefix)
        implementation = str(data.get("implementation") or "unknown")
        if implementation not in {"cpython", "pypy", "ironpython"}:
            implementation = "unknown"
        return PythonEnvironmentInfo(
            interpreter_path=str(resolved),
            version=str(data.get("version")) if data.get("version") else None,
            implementation=implementation,
            architecture=str(data.get("architecture")) if data.get("architecture") else None,
            environment_kind=kind,
            environment_root=prefix,
            is_active=os.path.normcase(str(resolved)) == os.path.normcase(str(Path(sys.executable).resolve())),
            discovered_by=tuple(sorted(sources)),
            confidence=confidence,
            warnings=warnings,
        )

    @staticmethod
    def _environment_kind(
        sources: set[DiscoverySource], interpreter: Path,
        prefix: str | None, base_prefix: str | None,
    ) -> Literal["system", "venv", "virtualenv", "conda", "pyenv", "workspace", "unknown"]:
        if "conda" in sources:
            return "conda"
        if "workspace" in sources:
            return "workspace"
        environment_root = interpreter.parent.parent
        if (environment_root / "pyvenv.cfg").is_file():
            return "venv"
        if prefix and base_prefix and os.path.normcase(prefix) != os.path.normcase(base_prefix):
            return "venv"
        return "system" if {"current_process", "path", "py_launcher"} & sources else "unknown"

    @staticmethod
    def _add(
        candidates: dict[str, tuple[Path, set[DiscoverySource], str | None]],
        path: Path,
        source: DiscoverySource,
        environment_root: str | None = None,
    ) -> None:
        resolved = path.expanduser().resolve(strict=False)
        key = os.path.normcase(str(resolved))
        if key in candidates:
            candidates[key][1].add(source)
            return
        candidates[key] = (resolved, {source}, environment_root)

    @staticmethod
    def _launcher_paths(output: str) -> tuple[Path, ...]:
        result: list[Path] = []
        for line in output.splitlines():
            value = line.strip().lstrip("-V:")
            marker = value.find(" ")
            if marker >= 0:
                value = value[marker:].strip().lstrip("*").strip()
            if value.lower().endswith(("python.exe", "python")):
                result.append(Path(value))
        return tuple(result)

    @staticmethod
    async def _run_fixed(
        argv: tuple[str, ...], *, timeout_seconds: float
    ) -> tuple[str, str | None]:
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=timeout_seconds
            )
        except asyncio.TimeoutError:
            if "process" in locals() and process.returncode is None:
                process.kill()
                await process.wait()
            return "", "timeout"
        except (OSError, ValueError):
            return "", "not executable"
        if process.returncode != 0:
            return "", f"exit {process.returncode}"
        return stdout.decode("utf-8", errors="replace")[:256_000], None
