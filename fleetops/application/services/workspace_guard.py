"""Conservative workspace-boundary analysis for local shell commands."""

from __future__ import annotations

import os
import re


_VALUE = r'(?:"([^"]+)"|\'([^\']+)\'|([^\s;|&]+))'
_ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\r\n;|&<>]*")
_PATH_PARAM_RE = re.compile(
    r"(?:-Path|-LiteralPath|-Destination|-FilePath)\s+" + _VALUE,
    re.IGNORECASE,
)
_LOCATION_RE = re.compile(
    r"(?:^|[;|&]\s*)(?:Set-Location|Push-Location|cd|chdir)\s+" + _VALUE,
    re.IGNORECASE,
)
_REDIRECT_RE = re.compile(r">{1,2}\s*" + _VALUE)
_TRAVERSAL_RE = re.compile(r"(?:^|[\\/])\.\.(?:[\\/]|$)")
_DYNAMIC_PATH_RE = re.compile(
    r"\$\(|\$\{|\$env:|%[A-Za-z_][A-Za-z0-9_]*%|"
    r"\b(?:Join-Path|Resolve-Path|Convert-Path)\b|"
    r"\[(?:System\.)?IO\.Path\]",
    re.IGNORECASE,
)


def evaluate_local_permission(
    command_text: str,
    working_directory: str,
    workspace_root: str,
) -> str:
    """Return ``allow`` or ``require_approval`` for a local command."""

    if not working_directory or not workspace_root:
        return "require_approval"
    resolved_cwd = resolve_workspace_working_directory(
        working_directory, workspace_root
    )
    if not _is_within_workspace(resolved_cwd, workspace_root):
        return "require_approval"
    if _DYNAMIC_PATH_RE.search(command_text):
        return "require_approval"
    for path in extract_path_references(command_text):
        if _TRAVERSAL_RE.search(path):
            return "require_approval"
        if not _is_within_workspace(_resolve(path, resolved_cwd), workspace_root):
            return "require_approval"
    return "allow"


def resolve_workspace_working_directory(
    working_directory: str, workspace_root: str
) -> str:
    """Resolve a model-supplied working directory relative to its workspace."""

    return _resolve(working_directory, workspace_root)


def extract_path_references(command_text: str) -> tuple[str, ...]:
    """Extract explicit paths without attempting to interpret PowerShell."""

    paths: list[str] = []
    for regex in (_PATH_PARAM_RE, _LOCATION_RE, _REDIRECT_RE):
        for match in regex.finditer(command_text):
            paths.append(next(value for value in match.groups() if value is not None))
    for match in _ABS_PATH_RE.finditer(command_text):
        paths.append(match.group(0).strip().strip('"\''))
    return tuple(dict.fromkeys(paths))


def _resolve(path: str, cwd: str) -> str:
    expanded = os.path.expandvars(os.path.expanduser(path.strip().strip('"\'')))
    if not os.path.isabs(expanded):
        expanded = os.path.join(cwd, expanded)
    return os.path.realpath(os.path.normpath(expanded))


def _is_within_workspace(resolved: str, workspace_root: str) -> bool:
    candidate = os.path.normcase(os.path.realpath(resolved))
    workspace = os.path.normcase(os.path.realpath(workspace_root))
    try:
        return os.path.commonpath((candidate, workspace)) == workspace
    except ValueError:
        return False
