"""Single registry for Claude-derived prompt assets and provenance."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Mapping


@dataclass(frozen=True, slots=True)
class PromptDefinition:
    prompt_id: str
    runtime_version: str
    text: str
    source_repo: str
    source_commit_or_build: str
    source_files_and_symbols: tuple[str, ...]
    source_sha256: tuple[str, ...]
    adaptation_manifest: tuple[dict[str, str], ...]
    input_schema: str
    output_schema: str
    token_budget: int

    @property
    def runtime_sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    def as_dict(self) -> dict[str, object]:
        return {
            "prompt_id": self.prompt_id,
            "runtime_version": self.runtime_version,
            "runtime_sha256": self.runtime_sha256,
            "source_repo": self.source_repo,
            "source_commit_or_build": self.source_commit_or_build,
            "source_files_and_symbols": self.source_files_and_symbols,
            "source_sha256": self.source_sha256,
            "adaptation_manifest": self.adaptation_manifest,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "token_budget": self.token_budget,
            "text": self.text,
        }


class PromptRegistry:
    def __init__(self, definitions: tuple[PromptDefinition, ...] = ()) -> None:
        self._definitions = {item.prompt_id: item for item in definitions}
        if len(self._definitions) != len(definitions):
            raise ValueError("duplicate prompt id")

    def register(self, definition: PromptDefinition) -> None:
        if definition.prompt_id in self._definitions:
            raise ValueError("prompt id already registered")
        self._definitions[definition.prompt_id] = definition

    def require(self, prompt_id: str) -> PromptDefinition:
        return self._definitions[prompt_id]

    @property
    def definitions(self) -> tuple[PromptDefinition, ...]:
        return tuple(self._definitions[key] for key in sorted(self._definitions))

