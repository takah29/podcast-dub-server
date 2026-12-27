"""ルートで共用する、データの受け取りと応答の作り方。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from ..db import SHOW
from ..services import Services
from ..templating import templates

PAGE_SIZE = 50


async def _services(request: Request) -> Services:
    return request.app.state.services


Context = Annotated[Services, Depends(_services)]


async def _find_channel(s: Context, slug: str) -> sqlite3.Row:
    if channel := s.db.channel(slug):
        return channel
    raise HTTPException(404, "番組がありません")


async def _find_episode(s: Context, episode_id: int) -> sqlite3.Row:
    if episode := s.db.episode(episode_id):
        return episode
    raise HTTPException(404, "この回はありません")


# URL の slug と episode_id が指すもの。無ければ 404
Channel = Annotated[sqlite3.Row, Depends(_find_channel)]
Episode = Annotated[sqlite3.Row, Depends(_find_episode)]


def status_context(s: Services) -> dict:
    """ヘッダーに出すキューの状態。rev は、前に渡したものから変わったかの判定に使う。"""
    current = s.db.in_state("converting")
    body = templates.get_template("_status.html").render(
        queued=s.db.in_state("queued"),
        current=current[0] if current else None,
        failed=len(s.db.in_state("failed")),
        running=s.converter.running,
        stopping=s.converter.stopping,
        last=s.converter.last,
        began=s.converter.began,
    )
    digest = [hashlib.sha1(x.encode()).hexdigest()[:12] for x in (body, s.db.queue_signature())]
    new = s.db.count_new()
    return {
        "status_body": body,
        "status_rev": f"{'.'.join(digest)}.{s.db.ja_rev}.{new}",
        "new_count": new,
    }


def page(
    request: Request, s: Services, name: str, status_code: int = 200, **context
) -> HTMLResponse:
    """ヘッダーの付いた、ページ全体。"""
    context |= {"base_url": s.config.base_url} | status_context(s)
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def part(request: Request, name: str, **context) -> HTMLResponse:
    """ページの一部。"""
    return templates.TemplateResponse(request, name, context)


def with_usage(s: Services, episodes: list[sqlite3.Row]) -> list[dict]:
    """回に、使っている容量を添える。"""
    return [dict(e) | {"usage": s.storage.episode_usage(e)} for e in episodes]


def episode_list(
    s: Services, show: str, after: int | None, channel_id: int | None = None, q: str = ""
) -> dict:
    """一覧の1画面分。画面に出す回は、タイトルと説明も訳す。"""
    if show not in SHOW:
        raise HTTPException(404, "この絞り込みはありません")
    ids = [e["id"] for e in s.db.episodes(PAGE_SIZE + 1, channel_id, show, after, q)]
    s.db.want_ja(ids[:PAGE_SIZE])
    episodes = s.db.episodes(PAGE_SIZE, channel_id, show, after, q)
    more = ids[PAGE_SIZE - 1] if len(ids) > PAGE_SIZE else None
    return {
        "episodes": with_usage(s, episodes),
        "show": show,
        "after": after,
        "more": more,
        "q": q,
    }


def changed(*events: str, **headers: str) -> Response:
    """操作が済んだことと、取り直してほしい部分を画面に知らせる。"""
    return Response(
        status_code=204,
        headers={"HX-Trigger": ", ".join((*events, "refresh-status"))} | headers,
    )


def episode_changed(episode: sqlite3.Row, *events: str) -> Response:
    return changed(f"episode-{episode['id']}", *events)


def go(path: str) -> Response:
    """操作の後に、別のページを開き直させる。"""
    location = {"path": path, "target": "#main", "select": "#main > *", "swap": "innerHTML"}
    return changed(**{"HX-Location": json.dumps(location)})


def confirm(request: Request, title: str, note: str, count: int, size: int) -> HTMLResponse:
    """削除の前の確認。件数と空く容量を見せる。"""
    return part(request, "_confirm.html", title=title, note=note, count=count, size=size)
