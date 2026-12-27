"""新着のページと、新着の取得。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from ..services import Services
from .common import Context, changed, episode_list, go, page, part

router = APIRouter()


def _refresh_context(s: Services) -> dict:
    channels = s.db.channels()
    return {
        "refresher": s.refresher,
        "last_refresh": max((c["refreshed_at"] or 0 for c in channels), default=0),
        "refresh_failed": [c for c in channels if c["refresh_error"]],
    }


@router.get("/")
async def show_new(request: Request, s: Context, show: str = "all", after: int | None = None):
    context = episode_list(s, show, after) | _refresh_context(s)
    return page(request, s, "new.html", has_channels=bool(s.db.channels()), **context)


@router.get("/new-count")
async def new_count(s: Context):
    return PlainTextResponse(str(s.db.count_new() or ""))


@router.get("/refresh")
async def refresh_state(request: Request, s: Context):
    """新着の取得の状況。"""
    return part(request, "_refresh.html", **_refresh_context(s))


@router.post("/refresh")
async def refresh_all(s: Context):
    s.refresher.refresh_all()
    return changed("refresh-changed")


@router.post("/seen")
async def mark_all_seen(s: Context):
    s.db.mark_seen()
    return go("/")
