"""Hierarchical AGENTS.md discovery without permission semantics."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class InstructionDocument:
    path: str
    content: str


class ProjectInstructionResolver:
    def __init__(self, global_instruction_path: Path | None = None) -> None:
        self._global = (
            global_instruction_path.expanduser().resolve()
            if global_instruction_path is not None
            else None
        )

    def resolve(
        self, workspace_root: Path, touched_paths: tuple[str, ...] = ()
    ) -> tuple[InstructionDocument, ...]:
        root = workspace_root.expanduser().resolve()
        candidates = []
        if self._global is not None and self._global.is_file():
            candidates.append(self._global)
        project = root / "AGENTS.md"
        if project.is_file():
            candidates.append(project)
        for relative in touched_paths:
            value = Path(relative)
            if value.is_absolute() or ".." in value.parts:
                raise ValueError("instruction lookup path must stay inside the workspace")
            directory = (root / value).parent
            ancestry = []
            while directory != root:
                instruction = directory / "AGENTS.md"
                if instruction.is_file():
                    ancestry.append(instruction)
                directory = directory.parent
            candidates.extend(reversed(ancestry))
        unique = tuple(dict.fromkeys(candidates))
        return tuple(
            InstructionDocument(
                path=(
                    str(path)
                    if path == self._global
                    else path.relative_to(root).as_posix()
                ),
                content=path.read_text(encoding="utf-8"),
            )
            for path in unique
        )
