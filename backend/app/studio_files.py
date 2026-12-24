"""The Studio, if this installation carries it: plain files, served on the API's own address.

They are built from ``frontend/`` by ``scripts/build_studio.py`` and are part of released packages
and images. Without them, for example in a checkout that never built them, the API works the same.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

FILES = Path(__file__).parent / "studio"

# Everything the pages load comes from here. The pages carry small inline scripts.
_POLICY = "; ".join((
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))


def included() -> bool:
    return (FILES / "index.html").is_file()


class _Studio(StaticFiles):
    async def get_response(self, path: str, scope):
        if path == "api" or path.startswith("api/"):
            # An unknown address of the API must not answer with a page.
            raise HTTPException(404)
        # /reviews is in reviews.html, so that the addresses are the same as with the Studio's own server.
        page = f"{path}.html"
        response = await super().get_response(page if (FILES / page).is_file() else path, scope)
        # Files below _next/static carry a hash of their content in their name.
        lasting = path.startswith("_next/static/") and response.status_code == 200
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if lasting else "no-cache"
        response.headers["Content-Security-Policy"] = _POLICY
        return response


def mount(app: FastAPI) -> None:
    """Answer what no route of the API does.

    Not mounted at "/", which would be a route that fits everything: the API would no longer redirect from an address
    with a slash too many or too few, and answer 404 instead.
    """
    if not included():
        return
    studio, nothing = _Studio(directory=FILES, html=True), app.router.default

    async def left_over(scope, receive, send) -> None:
        await (studio if scope["type"] == "http" else nothing)(scope, receive, send)

    app.router.default = left_over
