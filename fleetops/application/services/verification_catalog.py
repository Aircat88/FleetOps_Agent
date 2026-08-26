"""Read declared, project-local verification commands without accepting arbitrary shell text."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


VerificationKind = Literal["test", "lint", "build", "typecheck", "custom_declared"]
_KINDS = frozenset({"test", "lint", "build", "typecheck", "custom_declared"})


class VerificationCatalogError(ValueError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        self.safe_message = safe_message
        super().__init__(safe_message)


@dataclass(frozen=True, slots=True)
class DeclaredVerification:
    command_id: str
    kind: VerificationKind
    command: str
    working_directory: str
    timeout_seconds: float


class VerificationCatalog:
    filename = "fleetops.verification.json"

    def resolve(
        self, workspace_root: str | None, *, command_id: str, kind: str
    ) -> DeclaredVerification:
        if not workspace_root:
            raise VerificationCatalogError("verification_workspace_missing", "Verification requires a project workspace")
        root = Path(workspace_root).resolve()
        path = root / self.filename
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise VerificationCatalogError(
                "verification_not_declared",
                "This project has no fleetops.verification.json declaration",
            ) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise VerificationCatalogError(
                "verification_declaration_invalid",
                "Project verification declaration is unreadable or invalid",
            ) from exc
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            raise VerificationCatalogError(
                "verification_declaration_invalid",
                "Project verification declaration must use schema_version 1",
            )
        values = payload.get("commands")
        if not isinstance(values, list):
            raise VerificationCatalogError("verification_declaration_invalid", "Verification declaration has no commands list")
        matches = [item for item in values if isinstance(item, dict) and item.get("id") == command_id]
        if len(matches) != 1:
            raise VerificationCatalogError("verification_command_unknown", "Declared verification command was not found")
        item = matches[0]
        declared_kind = str(item.get("kind") or "")
        command = item.get("command")
        working_directory = str(item.get("working_directory") or ".")
        timeout = item.get("timeout_seconds", 300)
        if declared_kind not in _KINDS or declared_kind != kind:
            raise VerificationCatalogError("verification_kind_mismatch", "Verification kind does not match the declared command")
        if not isinstance(command, str) or not command.strip() or len(command) > 4096:
            raise VerificationCatalogError("verification_declaration_invalid", "Declared verification command is invalid")
        candidate = (root / working_directory).resolve()
        if candidate != root and root not in candidate.parents:
            raise VerificationCatalogError("verification_declaration_invalid", "Verification working directory escapes the project workspace")
        if not candidate.is_dir():
            raise VerificationCatalogError("verification_working_directory_missing", "Declared verification working directory is missing")
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError) as exc:
            raise VerificationCatalogError("verification_declaration_invalid", "Verification timeout is invalid") from exc
        if not 1 <= timeout_value <= 1800:
            raise VerificationCatalogError("verification_declaration_invalid", "Verification timeout is outside the supported range")
        return DeclaredVerification(
            command_id=command_id, kind=declared_kind, command=command.strip(),
            working_directory=str(candidate), timeout_seconds=timeout_value,
        )
