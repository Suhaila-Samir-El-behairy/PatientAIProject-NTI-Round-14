"""Staff dashboard page: GET /staff serves a static page; every piece of data it shows
comes from the token-protected /pages and /admin endpoints, called by the browser.

The page and its script are public files. They hold no data and no secrets.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

router = APIRouter(tags=["staff"])
WEB = Path(__file__).resolve().parents[2] / "web"
ASSETS = {"staff.js": "text/javascript", "staff.css": "text/css"}

# Script and styles come only from this server; no inline code, no framing, no referrer,
# no caching (the page shows patient data once signed in).
HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                "img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                                "frame-ancestors 'none'"),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


@router.get("/staff", include_in_schema=False)
def staff_page() -> FileResponse:
    return FileResponse(WEB / "staff.html", media_type="text/html", headers=HEADERS)


@router.get("/staff/{name}", include_in_schema=False)
def staff_asset(name: str) -> FileResponse:
    if name not in ASSETS:
        raise HTTPException(404)
    return FileResponse(WEB / name, media_type=ASSETS[name], headers=HEADERS)
