"""Loopback-only preview of the exact site assets and reviewed files. No dashboard routes."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .bundle import DOCUMENT, pending_review, resolve
from .presentation import read

CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; object-src 'none'; form-action 'none'"
)


def create(assets: Path, documents: Path) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    app.add_middleware(GZipMiddleware, minimum_size=1100)

    @app.api_route("/{resource:path}", methods=["GET", "HEAD"])
    def serve(resource: str, request: Request):
        headers = {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
            "X-Robots-Tag": "noindex",
        }
        if request.headers.get("sec-fetch-site") == "cross-site" and resource.startswith("api/"):
            return Response(status_code=403)
        if resource.startswith("api/"):
            if request.url.query:
                return Response(status_code=404)
            if resource == "api/demo":
                file = documents / "paper.json"
            elif resource.startswith("api/view/") and DOCUMENT.fullmatch(resource[9:]):
                try:
                    file = resolve(documents, resource[9:], int(time.time()))
                except (ValueError, KeyError, OSError, TypeError):
                    file = None
            else:
                return Response(status_code=404)
            if not file or not file.is_file() or file.is_symlink():
                return Response(status_code=503, headers=headers)
            if resource == "api/view/index":
                current = read(documents, "current")
                at = pending_review(documents, current, int(time.time()))
                if at and current["files"]["index"] == file.stem:
                    return JSONResponse(
                        {**json.loads(file.read_bytes()), "review_pending": at}, headers=headers
                    )
            return FileResponse(file, media_type="application/json", headers=headers)
        if resource in ("demo/", "zh/demo/"):
            headers["Content-Security-Policy"] = CSP
        name = (resource + "index.html") if not resource or resource.endswith("/") else resource
        file = (assets / name).resolve()
        if not file.is_relative_to(assets.resolve()) or not file.is_file():
            return Response(status_code=404)
        return FileResponse(file, headers=headers)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--documents", required=True, type=Path)
    parser.add_argument("--port", type=int, default=18602)
    args = parser.parse_args()
    uvicorn.run(create(args.assets, args.documents), host="127.0.0.1", port=args.port, access_log=False)
