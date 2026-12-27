"""番組の一覧、追加、番組ページ、番組ごとの削除。"""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..search import SearchError, search
from ..services import Services
from ..source_feed import FeedError, fetch_feed
from .common import Channel, Context, confirm, episode_list, go, page

router = APIRouter(prefix="/channels")


def _channels_page(
    request: Request, s: Services, status_code: int = 200, **context
) -> HTMLResponse:
    usage = s.storage.usage_by_channel()
    return page(
        request,
        s,
        "channels.html",
        status_code,
        channels=s.db.channels(),
        usage=usage,
        media_total=sum(u.media for u in usage.values()),
        work_total=sum(u.work for u in usage.values()),
        disk_free=s.storage.disk_free(),
        **context,
    )


@router.get("")
async def show_channels(request: Request, s: Context, q: str = ""):
    if not (q := q.strip()):
        return _channels_page(request, s)
    try:
        found = await search(s.http, q)
    except SearchError as e:
        return _channels_page(request, s, 422, error=str(e), query=q)
    slugs = {c["feed_url"]: c["slug"] for c in s.db.channels()}
    return _channels_page(request, s, query=q, found=found, slugs=slugs)


@router.post("")
async def add_channel(request: Request, s: Context, feed_url: Annotated[str, Form()]):
    """URL なら追加し、それ以外は番組名として検索する。"""
    feed_url = feed_url.strip()
    if "://" not in feed_url:
        return RedirectResponse(f"/channels?q={quote(feed_url)}", status_code=303)
    if not s.db.channel_by_url(feed_url):
        try:
            feed = await fetch_feed(s.http, feed_url)
        except FeedError as e:
            return _channels_page(request, s, 422, error=str(e), query=feed_url)
        assert feed  # None は、前回の取得の情報を渡したときだけ
        # 取得を待つ間に、同じ番組が追加されていることがある
        if not s.db.channel_by_url(feed_url):
            s.db.add_channel(feed_url, feed)
    channel = s.db.channel_by_url(feed_url)
    assert channel
    return RedirectResponse(f"/channels/{channel['slug']}", status_code=303)


@router.get("/{slug}")
async def show_channel(
    request: Request,
    s: Context,
    channel: Channel,
    show: str = "all",
    after: int | None = None,
    q: str = "",
):
    return page(
        request,
        s,
        "channel.html",
        channel=channel,
        usage=s.storage.usage_by_channel()[channel["slug"]],
        **episode_list(s, show, after, channel["id"], q.strip()[:200]),
    )


@router.post("/{slug}/refresh")
async def refresh_channel(s: Context, channel: Channel):
    await s.refresher.refresh(channel)
    return RedirectResponse(f"/channels/{channel['slug']}", status_code=303)


@router.get("/{slug}/delete-media")
async def confirm_delete_media(request: Request, s: Context, channel: Channel):
    s.storage.check_channel(channel)
    note = (
        f"「{channel['title']}」の日本語版と途中データをすべて消し、待機中の回もキューから"
        "外します。購読、一覧、話者の声と読み方の辞書は残ります。"
    )
    return confirm(request, "変換データをすべて削除", note, *s.storage.converted(channel))


@router.post("/{slug}/delete-media")
async def delete_media(s: Context, channel: Channel):
    s.storage.delete_media(channel)
    return go(f"/channels/{channel['slug']}")


@router.get("/{slug}/delete")
async def confirm_delete_channel(request: Request, s: Context, channel: Channel):
    s.storage.check_channel(channel)
    note = (
        f"「{channel['title']}」の購読、一覧、日本語版、途中データ、話者の声と読み方の辞書を"
        "すべて消します。この番組のフィードの URL は使えなくなります。"
    )
    return confirm(request, "番組を削除", note, *s.storage.converted(channel, with_show=True))


@router.post("/{slug}/delete")
async def delete_channel(s: Context, channel: Channel):
    s.storage.delete_channel(channel)
    return go("/channels")
