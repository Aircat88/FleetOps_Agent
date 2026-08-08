"""Streaming bounded HTTP/HTTPS adapter with per-hop validation."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx

from fleetops.application.ports.web import WebFetchError, WebRequest, WebResult


class HttpxWebAdapter:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        allow_private_hosts: bool = False,
    ) -> None:
        self._client = client or httpx.AsyncClient(follow_redirects=False)
        self._owns_client = client is None
        self._allow_private_hosts = allow_private_hosts

    async def fetch(self, request: WebRequest) -> WebResult:
        if not 0 < request.timeout_seconds <= 120:
            raise ValueError("WebFetch timeout must be between 0 and 120 seconds")
        if not 1 <= request.max_bytes <= 20_000_000:
            raise ValueError("WebFetch byte limit is invalid")
        if not 0 <= request.max_redirects <= 10:
            raise ValueError("WebFetch redirect limit is invalid")
        current = request.url
        redirects = []
        for _ in range(request.max_redirects + 1):
            await self._validate_url(current)
            try:
                async with self._client.stream(
                    "GET",
                    current,
                    headers={"Accept": "text/html,text/plain,application/json,application/octet-stream;q=0.5"},
                    timeout=request.timeout_seconds,
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise WebFetchError("web_redirect_missing", "Web redirect has no destination")
                        if len(redirects) >= request.max_redirects:
                            raise WebFetchError("web_redirect_limit", "Web redirect limit was reached")
                        current = urljoin(str(response.url), location)
                        redirects.append(current)
                        continue
                    response.raise_for_status()
                    declared = response.headers.get("content-length")
                    if declared is not None and int(declared) > request.max_bytes:
                        raise WebFetchError("web_response_too_large", "Web response exceeds the byte limit")
                    chunks = []
                    byte_count = 0
                    async for chunk in response.aiter_bytes():
                        byte_count += len(chunk)
                        if byte_count > request.max_bytes:
                            raise WebFetchError("web_response_too_large", "Web response exceeds the byte limit")
                        chunks.append(chunk)
                    media_type = response.headers.get("content-type", "application/octet-stream").split(";", 1)[0].strip().lower()
                    return WebResult(
                        requested_url=request.url,
                        final_url=str(response.url),
                        redirect_chain=tuple(redirects),
                        status_code=response.status_code,
                        media_type=media_type,
                        encoding=response.encoding,
                        content=b"".join(chunks),
                    )
            except WebFetchError:
                raise
            except httpx.TimeoutException as exc:
                raise WebFetchError("web_timeout", "Web request timed out", retryable=True) from exc
            except httpx.HTTPStatusError as exc:
                raise WebFetchError("web_http_error", f"Web server returned HTTP {exc.response.status_code}") from exc
            except httpx.HTTPError as exc:
                raise WebFetchError("web_transport_error", "Web request failed", retryable=True) from exc
        raise WebFetchError("web_redirect_limit", "Web redirect limit was reached")

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _validate_url(self, value: str) -> None:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise WebFetchError("web_url_invalid", "Only absolute HTTP and HTTPS URLs are allowed")
        if parsed.username is not None or parsed.password is not None:
            raise WebFetchError("web_url_credentials", "Credentials in URLs are not allowed")
        if self._allow_private_hosts:
            return
        try:
            addresses = await asyncio.to_thread(
                socket.getaddrinfo, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise WebFetchError("web_dns_failed", "Web host could not be resolved", retryable=True) from exc
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if not ip.is_global:
                raise WebFetchError("web_private_address", "Private and local network addresses are not allowed")

