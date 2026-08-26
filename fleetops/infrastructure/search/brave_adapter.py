"""Single-provider Brave Search adapter with secure credential resolution."""

from __future__ import annotations

import time
from datetime import datetime
from urllib.parse import urlsplit

import httpx

from fleetops.application.ports.credential_store import CredentialStore
from fleetops.application.ports.search import (
    SearchError,
    SearchPort,
    SearchRequest,
    SearchResult,
    SearchSource,
)
from fleetops.config.search import SearchSettings
from fleetops.domain.machine import CredentialRef


class DisabledSearchAdapter:
    async def search(self, request: SearchRequest) -> SearchResult:
        del request
        raise SearchError(
            "search_provider_unavailable",
            "Web Search is not configured for this desktop application",
        )

    async def close(self) -> None:
        return None


class BraveSearchAdapter:
    def __init__(
        self,
        settings: SearchSettings,
        credentials: CredentialStore,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if settings.provider != "brave" or not settings.credential_ref:
            raise ValueError("Brave Search requires a configured secure credential reference")
        self._settings = settings
        self._credentials = credentials
        self._credential_ref = CredentialRef(
            ref=settings.credential_ref, version=settings.credential_version
        )
        self._client = client or httpx.AsyncClient()
        self._owns_client = client is None

    async def search(self, request: SearchRequest) -> SearchResult:
        if request.allowed_domains and request.blocked_domains:
            raise SearchError("search_domain_filters_conflict", "Only one domain filter may be supplied")
        started = time.monotonic()
        try:
            credential = await self._credentials.resolve(self._credential_ref)
        except Exception as exc:
            raise SearchError(
                "search_provider_unavailable",
                "The configured Web Search credential is unavailable",
            ) from exc
        params: list[tuple[str, str]] = [("q", request.query), ("count", str(request.max_results))]
        if request.allowed_domains:
            params.extend(("site", item) for item in request.allowed_domains)
        if request.blocked_domains:
            params.extend(("-site", item) for item in request.blocked_domains)
        try:
            response = await self._client.get(
                self._settings.endpoint,
                params=params,
                headers={"Accept": "application/json", "X-Subscription-Token": credential.reveal()},
                timeout=self._settings.timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.TimeoutException as exc:
            raise SearchError("search_timeout", "Web Search provider timed out", retryable=True) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise SearchError("search_provider_failed", "Web Search provider request failed", retryable=True) from exc
        values = payload.get("web", {}).get("results", []) if isinstance(payload, dict) else []
        if not isinstance(values, list):
            raise SearchError("search_provider_invalid_response", "Web Search provider returned an invalid response")
        sources: list[SearchSource] = []
        for item in values[: request.max_results]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "")
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                continue
            published_at = _parse_timestamp(item.get("page_age"))
            sources.append(SearchSource(
                title=str(item.get("title") or parsed.hostname)[:500],
                url=url[:2048],
                snippet=str(item.get("description") or "")[:4000],
                domain=parsed.hostname.lower(),
                published_at=published_at,
            ))
        return SearchResult(
            sources=tuple(sources),
            duration_ms=max(0, int((time.monotonic() - started) * 1000)),
            truncated=len(values) > len(sources),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
