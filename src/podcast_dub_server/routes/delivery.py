"""ポッドキャストアプリへの配信。RSS と、回ごとの画像。"""

from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse, RedirectResponse

from .. import artwork
from ..rss import build_feed
from ..services import Services
from .common import Channel, Context

log = logging.getLogger(__name__)
router = APIRouter()
GET = ["GET", "HEAD"]  # router.get は HEAD に 405 を返す


def _feed(s: Services, channel: sqlite3.Row | None = None) -> Response:
    episodes = s.db.done_episodes(channel["id"] if channel else None)
    return Response(
        build_feed(s.config.base_url, episodes, channel),
        media_type="application/rss+xml; charset=utf-8",
    )


@router.api_route("/feeds/all.xml", methods=GET)
async def all_feed(s: Context):
    return _feed(s)


@router.api_route("/feeds/{slug}.xml", methods=GET)
async def channel_feed(s: Context, channel: Channel):
    return _feed(s, channel)


@router.api_route("/artwork/{episode_id}-{version}.jpg", methods=GET)
async def episode_artwork(s: Context, episode_id: int, version: str):
    """回の画像。初めて頼まれたときに作り、作れなければ元の画像に任せる。"""
    episode = s.db.episode(episode_id)
    if not episode or episode["state"] != "done" or not episode["image_url"]:
        raise HTTPException(404)
    path = artwork.cache_path(s.config.media_dir, episode)
    if not path.exists():
        try:
            image = await artwork.make(s.http, episode["image_url"])
        except artwork.ArtworkError as e:
            log.warning("画像を用意できません: %s %s", episode["title"], e)
            return RedirectResponse(episode["image_url"], status_code=302)
        # 待つ間に回が削除されていたら、保存しない。画面から消せないファイルが残るため
        now = s.db.episode(episode_id)
        if not now or now["state"] != "done":
            raise HTTPException(404)
        artwork.save(path, image)
    return FileResponse(path, media_type="image/jpeg")
