"""Lazy, bounded stdio JSON-RPC manager for Pyright and TypeScript LSP."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from fleetops.application.ports.lsp import LspError, LspLocation, LspPort, LspQuery, LspResult
from fleetops.config.lsp import LspServerCommand, LspSettings


_EXTENSIONS = {
    ".py": "python", ".pyi": "python", ".ts": "typescript", ".tsx": "typescript",
}


@dataclass(slots=True)
class _Server:
    command: LspServerCommand
    workspace_root: Path
    timeout_seconds: float
    process: asyncio.subprocess.Process | None = None
    next_id: int = 1
    opened: dict[str, str] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def start(self) -> None:
        if self.process is not None and self.process.returncode is None:
            return
        try:
            self.process = await asyncio.create_subprocess_exec(
                *self.command.argv, cwd=str(self.workspace_root),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (OSError, ValueError) as exc:
            raise LspError("lsp_unavailable", f"{self.command.language} language server is unavailable") from exc
        try:
            await self.request("initialize", {
                "processId": None, "rootUri": self.workspace_root.as_uri(),
                "capabilities": {"textDocument": {"definition": {"dynamicRegistration": False}}},
            })
            await self.notify("initialized", {})
        except Exception:
            await self.close()
            raise

    async def request(self, method: str, params: dict[str, Any]) -> Any:
        if self.process is None or self.process.stdin is None or self.process.stdout is None:
            raise LspError("lsp_unavailable", "Language server process is unavailable")
        request_id = self.next_id
        self.next_id += 1
        await self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            while True:
                value = await asyncio.wait_for(self._read(), timeout=self.timeout_seconds)
                if value.get("id") != request_id:
                    continue
                if "error" in value:
                    raise LspError("lsp_request_failed", "Language server rejected the semantic query")
                return value.get("result")
        except asyncio.TimeoutError as exc:
            raise LspError("lsp_timeout", "Language server did not respond before the request deadline", retryable=True) from exc
        except asyncio.IncompleteReadError as exc:
            raise LspError("lsp_crashed", "Language server stopped while processing the request", retryable=True) from exc

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._write({"jsonrpc": "2.0", "method": method, "params": params})

    async def sync_document(self, path: Path, content: str) -> str:
        uri = path.as_uri()
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        previous = self.opened.get(uri)
        if previous is None:
            await self.notify("textDocument/didOpen", {
                "textDocument": {"uri": uri, "languageId": self.command.language,
                                 "version": 1, "text": content},
            })
        elif previous != digest:
            await self.notify("textDocument/didChange", {
                "textDocument": {"uri": uri, "version": 1,
                                 "contentChanges": [{"text": content}]},
            })
        self.opened[uri] = digest
        return uri

    async def _write(self, value: dict[str, Any]) -> None:
        assert self.process is not None and self.process.stdin is not None
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.process.stdin.write(f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload)
        await self.process.stdin.drain()

    async def _read(self) -> dict[str, Any]:
        assert self.process is not None and self.process.stdout is not None
        length = None
        while True:
            line = await self.process.stdout.readline()
            if not line:
                raise asyncio.IncompleteReadError(partial=b"", expected=1)
            if line in {b"\r\n", b"\n"}:
                break
            name, _, value = line.decode("ascii", errors="ignore").partition(":")
            if name.lower() == "content-length":
                try:
                    length = int(value.strip())
                except ValueError as exc:
                    raise LspError("lsp_protocol_error", "Language server returned an invalid message length") from exc
        if length is None or not 0 < length <= 10_000_000:
            raise LspError("lsp_protocol_error", "Language server returned an invalid message")
        raw = await self.process.stdout.readexactly(length)
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise LspError("lsp_protocol_error", "Language server returned an invalid response")
        return value

    async def close(self) -> None:
        process, self.process = self.process, None
        self.opened.clear()
        if process is None or process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=2)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()


class LspManager(LspPort):
    def __init__(self, settings: LspSettings) -> None:
        self._settings = settings
        self._commands = {item.language: item for item in settings.commands()}
        self._servers: dict[tuple[str, str], _Server] = {}
        self._lock = asyncio.Lock()

    async def query(self, request: LspQuery) -> LspResult:
        if not self._settings.enabled:
            raise LspError("lsp_unavailable", "Language-server support is disabled")
        root = Path(request.workspace_root).resolve()
        if request.operation == "workspace_symbol":
            return await self._workspace_symbol(root, request)
        language = self._language(request.path)
        if language is None:
            raise LspError("lsp_language_unsupported", "Only Python and TypeScript files are supported")
        return await self._query_language(root, language, request)

    async def _workspace_symbol(self, root: Path, request: LspQuery) -> LspResult:
        languages = self._workspace_languages(root)
        if not languages:
            raise LspError("lsp_language_unsupported", "Only Python and TypeScript workspaces are supported")
        results: list[LspResult] = []
        errors: list[LspError] = []
        for language in languages:
            try:
                results.append(await self._query_language(root, language, request))
            except LspError as exc:
                errors.append(exc)
        if not results:
            raise errors[0]
        return _merge_workspace_symbol_results(results, self._settings.max_results)

    async def _query_language(
        self, root: Path, language: str, request: LspQuery
    ) -> LspResult:
        server = await self._server(root, language)
        async with server.lock:
            await server.start()
            params = await self._params(server, root, request)
            method = {
                "definition": "textDocument/definition", "references": "textDocument/references",
                "hover": "textDocument/hover", "document_symbol": "textDocument/documentSymbol",
                "workspace_symbol": "workspace/symbol",
            }[request.operation]
            raw = await server.request(method, params)
        return _project(raw, request.operation, root, self._settings.max_results)

    @staticmethod
    def _workspace_languages(root: Path) -> tuple[str, ...]:
        languages: set[str] = set()
        inspected = 0
        ignored_directories = {".git", ".venv", "node_modules"}
        try:
            candidates = root.rglob("*")
            for path in candidates:
                inspected += 1
                if inspected > 4_096:
                    break
                if ignored_directories.intersection(path.relative_to(root).parts):
                    continue
                if path.is_file():
                    language = _EXTENSIONS.get(path.suffix.lower())
                    if language is not None:
                        languages.add(language)
        except OSError as exc:
            raise LspError("lsp_workspace_unavailable", "LSP workspace cannot be inspected") from exc
        return tuple(language for language in ("python", "typescript") if language in languages)

    async def close(self) -> None:
        servers = tuple(self._servers.values())
        self._servers.clear()
        await asyncio.gather(*(item.close() for item in servers), return_exceptions=True)

    async def _server(self, root: Path, language: str) -> _Server:
        key = (str(root), language)
        async with self._lock:
            server = self._servers.get(key)
            if server is None:
                server = _Server(self._commands[language], root, self._settings.request_timeout_seconds)
                self._servers[key] = server
            return server

    async def _params(self, server: _Server, root: Path, request: LspQuery) -> dict[str, Any]:
        if request.operation == "workspace_symbol":
            return {"query": request.query or ""}
        if not request.path or request.content is None:
            raise LspError("lsp_invalid_request", "This LSP operation requires one workspace file")
        path = (root / request.path).resolve()
        if path != root and root not in path.parents:
            raise LspError("lsp_path_denied", "LSP path escapes the workspace")
        uri = await server.sync_document(path, request.content)
        if request.operation == "document_symbol":
            return {"textDocument": {"uri": uri}}
        if request.line is None or request.character is None:
            raise LspError("lsp_invalid_request", "This LSP operation requires a source position")
        position = {"line": request.line - 1, "character": request.character}
        base = {"textDocument": {"uri": uri}, "position": position}
        if request.operation == "references":
            base["context"] = {"includeDeclaration": True}
        return base

    @staticmethod
    def _language(path: str | None) -> str | None:
        return _EXTENSIONS.get(Path(path or "").suffix.lower())


def _project(raw: Any, operation: str, root: Path, limit: int) -> LspResult:
    if operation == "hover":
        return LspResult(hover=_hover(raw))
    values = _flatten(raw)
    locations: list[LspLocation] = []
    for item in values:
        location = _location(item, root)
        if location is not None:
            locations.append(location)
        if len(locations) >= limit:
            break
    return LspResult(tuple(locations), truncated=len(values) > len(locations))


def _merge_workspace_symbol_results(
    results: list[LspResult], limit: int
) -> LspResult:
    locations: list[LspLocation] = []
    seen: set[tuple[object, ...]] = set()
    for result in results:
        for location in result.locations:
            key = (
                location.path, location.line, location.character,
                location.end_line, location.end_character, location.name,
            )
            if key in seen:
                continue
            seen.add(key)
            locations.append(location)
            if len(locations) >= limit:
                return LspResult(tuple(locations), truncated=True)
    return LspResult(
        tuple(locations), truncated=any(result.truncated for result in results)
    )


def _flatten(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        return [value]
    return []


def _location(value: dict[str, Any], root: Path) -> LspLocation | None:
    source = value.get("location") if isinstance(value.get("location"), dict) else value
    uri = source.get("uri") if isinstance(source, dict) else None
    range_value = source.get("range") if isinstance(source, dict) else None
    if not isinstance(uri, str) or not isinstance(range_value, dict):
        return None
    try:
        raw_path = unquote(urlparse(uri).path)
        if len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
            raw_path = raw_path[1:]
        path = Path(raw_path).resolve()
        relative = path.relative_to(root).as_posix()
        start = range_value["start"]
        end = range_value.get("end", start)
        return LspLocation(
            path=relative, line=int(start["line"]) + 1, character=int(start["character"]),
            end_line=int(end["line"]) + 1, end_character=int(end["character"]),
            name=str(value.get("name")) if value.get("name") is not None else None,
            kind=str(value.get("kind")) if value.get("kind") is not None else None,
            detail=str(value.get("detail"))[:1000] if value.get("detail") is not None else None,
        )
    except (KeyError, TypeError, ValueError):
        return None


def _hover(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    contents = value.get("contents")
    if isinstance(contents, str):
        return contents[:8000]
    if isinstance(contents, dict):
        return str(contents.get("value") or "")[:8000] or None
    if isinstance(contents, list):
        parts = [item if isinstance(item, str) else str(item.get("value") or "") for item in contents if isinstance(item, (str, dict))]
        return "\n".join(part for part in parts if part)[:8000] or None
    return None
