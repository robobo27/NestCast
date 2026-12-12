"""Optional frame-stripping reverse proxy for desktop.local on a dedicated port."""

from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, Request, Response

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-encoding",
    "content-length",
}


def strip_frame_blocking_csp(csp_value: str) -> str:
    """Remove only frame-ancestors directives from a Content-Security-Policy header."""
    directives = [part.strip() for part in csp_value.split(";")]
    kept = [
        d
        for d in directives
        if d and not re.match(r"^frame-ancestors\b", d, flags=re.IGNORECASE)
    ]
    return "; ".join(kept)


def rewrite_location_header(location: str, upstream_base: str, proxy_origin: str) -> str:
    """Rewrite upstream redirect Location URLs back to the proxy origin."""
    upstream = urlparse(upstream_base)
    loc = urlparse(location)
    if loc.scheme and loc.netloc == upstream.netloc:
        path = loc.path or "/"
        query = f"?{loc.query}" if loc.query else ""
        fragment = f"#{loc.fragment}" if loc.fragment else ""
        return f"{proxy_origin.rstrip('/')}{path}{query}{fragment}"
    return location


def create_proxy_app(upstream_base: str) -> FastAPI:
    """Create a FastAPI reverse proxy app forwarding all routes to upstream_base."""
    upstream_base = upstream_base.rstrip("/")
    app = FastAPI(title="NestCast Target Proxy")

    @app.api_route(
        "/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    )
    async def proxy_all(request: Request, path: str) -> Response:
        query = f"?{request.url.query}" if request.url.query else ""
        target_url = f"{upstream_base}/{path}{query}" if path else f"{upstream_base}/{query}"

        req_headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower() not in {"host", "content-length"}
        }
        body = await request.body()

        async with httpx.AsyncClient(follow_redirects=False, timeout=20.0) as client:
            upstream_resp = await client.request(
                method=request.method,
                url=target_url,
                headers=req_headers,
                content=body,
            )

        proxy_origin = f"{request.url.scheme}://{request.headers.get('host', request.url.netloc)}"
        out_headers: list[tuple[str, str]] = []
        for k, v in upstream_resp.headers.multi_items():
            kl = k.lower()
            if kl in HOP_BY_HOP_HEADERS:
                continue
            if kl in {"x-frame-options", "content-security-policy-report-only"}:
                continue
            if kl == "content-security-policy":
                cleaned = strip_frame_blocking_csp(v)
                if cleaned:
                    out_headers.append((k, cleaned))
                continue
            if kl == "location":
                out_headers.append((k, rewrite_location_header(v, upstream_base, proxy_origin)))
                continue
            out_headers.append((k, v))

        response = Response(
            content=upstream_resp.content,
            status_code=upstream_resp.status_code,
        )
        for k, v in out_headers:
            response.headers.append(k, v)
        return response

    return app
