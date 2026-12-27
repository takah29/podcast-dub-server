"""Web アプリ。画面、フィード、音声の配信。

画面の部分更新は HTMX で行う。操作のルートは中身を返さず、HX-Trigger で「何が変わったか」だけを
知らせ、画面の各部分が自分で取り直す。変わっていない部分には触らないので、再生が途切れない。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import mimetypes
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, urlsplit

import httpx
import segno
from dub_core.schemas import Transcript
from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.datastructures import Headers

from . import artwork
from .config import Config
from .converter import STAGES, Converter
from .db import SHOW, Database
from .refresher import Refresher
from .rss import build_feed
from .search import SearchError, search
from .source_feed import FeedError, fetch_feed
from .storage import ConvertingError, Storage
from .translator import Translator

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
PAGE_SIZE = 50
mimetypes.add_type("audio/mp4", ".m4a")  # Python や OS の版によっては、登録されていない
DEFAULT_RATIOS = [1.3, 2]  # 変換にかかる時間の、元の長さに対する倍率。まだ記録が無いとき

templates = Jinja2Templates(directory=HERE / "templates")


def _format_date(ts: int | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else ""


def _format_datetime(ts: int | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""


def _format_duration(seconds: float | None) -> str:
    if not seconds:
        return ""
    minutes, s = divmod(round(seconds), 60)
    h, m = divmod(minutes, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def _format_size(size: int) -> str:
    """1000 進の MB / GB。0 なら空。"""
    if not size:
        return ""
    if size >= 999_950_000:
        return f"{size / 1e9:.1f} GB"
    return f"{max(size / 1e6, 0.1):.1f} MB"


def _format_estimate(seconds: int | None, ratios: list[float]) -> str:
    """変換にかかる時間の目安。最近の回にかかった時間の、元の長さに対する倍率から出す。"""
    if not seconds:
        return ""
    low, high = (seconds * x / 60 for x in (min(ratios), max(ratios)))
    if high < 120:
        low, high, unit = max(round(low), 1), max(round(high), 1), "分"
    else:
        low, high, unit = round(low / 60, 1), round(high / 60, 1), "時間"
    return f"約 {low}〜{high} {unit}" if low < high else f"約 {low} {unit}"


def _format_stage(episode: sqlite3.Row) -> str:
    """「ステージ 6/7:読み上げ 120/480」。始まっていなければ空。"""
    if episode["stage"] not in STAGES:
        return ""
    n = list(STAGES).index(episode["stage"]) + 1
    label = f"ステージ {n}/{len(STAGES)}:{STAGES[episode['stage']]}"
    return f"{label} {episode['progress']}" if episode["progress"] else label


def _format_ago(ts: int) -> str:
    minutes = max(int(time.time() - ts) // 60, 0)
    if minutes < 1:
        return "たった今"
    if minutes < 60:
        return f"{minutes} 分前"
    return f"{minutes // 60} 時間前" if minutes < 48 * 60 else f"{minutes // 1440} 日前"


def _qr(url: str) -> Markup:
    """QR コードの SVG。暗い画面でも読めるよう、背景を白くする。"""
    svg = segno.make(url, error="m").svg_inline(scale=5, border=4, light="#fff")
    return Markup(svg)


_URL = re.compile(r"https?://[!-~]+", re.IGNORECASE)


def _mark_cuts(en: str, cuts: list[str]) -> list[tuple[str, bool]]:
    """原文を、広告として省いた部分とそれ以外に分ける。(文, 省いたか) の並び。

    エンジンが前後の発話から語を移すことがあり、原文に見つからない部分は飛ばす。
    """
    out, at = [], 0
    for cut in cuts:
        i = en.find(cut, at)
        if i >= 0:
            out += [(en[at:i], False), (cut, True)]
            at = i + len(cut)
    return [(text, gone) for text, gone in [*out, (en[at:], False)] if text]


def _links(text: str) -> Markup:
    """文中の URL を、新しいタブで開くリンクにする。"""
    out, end = Markup(), 0
    for m in _URL.finditer(text):
        url = re.split(r"[<>\"]", m[0])[0].rstrip(".,;:!?'*]")
        if url.endswith(")") and "(" not in url:  # URL を囲むかっこ
            url = url.rstrip(").,;:!?'")
        out += text[end : m.start()]
        out += Markup('<a href="{0}" target="_blank" rel="noopener noreferrer">{0}</a>').format(url)
        end = m.start() + len(url)
    return out + text[end:]


def _shown_title(episode: sqlite3.Row) -> str:
    return episode["title_ja"] or episode["title"]


def _ja_state(episode: sqlite3.Row) -> str:
    """訳の状態。画面の、タイトルと説明の部分の出し分けに使う。"""
    if episode["title_ja"]:
        return "ja"
    return "pending" if episode["ja_pending"] else "none"


templates.env.filters.update(
    shown_title=_shown_title,
    ja_state=_ja_state,
    ago=_format_ago,
    qr=_qr,
    links=_links,
    mark_cuts=_mark_cuts,
    date=_format_date,
    datetime=_format_datetime,
    duration=_format_duration,
    size=_format_size,
    estimate=_format_estimate,
    stage=_format_stage,
)


class SameOriginOnly:
    """別サイトのページからの、変換や削除の要求を断る。ログイン認証がないため。

    Sec-Fetch-Site は、HTTP の LAN 内のアドレスにはブラウザが送らないので使えない。
    Origin が無いのは、ブラウザ以外(curl など)からの要求。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD"):
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and urlsplit(origin).netloc != headers.get("host"):
                response = PlainTextResponse("別のサイトからの操作は受け付けません", 403)
                return await response(scope, receive, send)
        await self.app(scope, receive, send)


def _changed(*events: str, **headers: str) -> Response:
    """操作が済んだことと、取り直してほしい部分を画面に知らせる。"""
    return Response(
        status_code=204,
        headers={"HX-Trigger": ", ".join((*events, "refresh-status"))} | headers,
    )


# リンクとフォームに付ける属性。ページ全体ではなく <main> の中身だけを差し替えるので、ヘッダーと
# プレーヤーは残り、再生が途切れない
NAV = Markup(
    'hx-boost="true" hx-target="#main" hx-select="#main > *" hx-swap="innerHTML show:window:top"'
)
templates.env.globals["NAV"] = NAV
# 同じページの中での絞り込みと検索。見ている位置を変えない
templates.env.globals["FILTER"] = NAV.replace("show:window:top", "show:none")

# 更新した後に、ブラウザが控えた古い CSS と JS を使わないよう、中身が変わると URL も変える
STATIC_VERSION = hashlib.sha1(
    b"".join(
        (HERE / "static" / x).read_bytes() for x in ("style.css", "app.js", "icons.svg", "logo.svg")
    )
).hexdigest()[:8]
templates.env.globals["V"] = STATIC_VERSION


def _icon(name: str) -> Markup:
    return Markup(
        '<svg class="icon" aria-hidden="true"><use href="/static/icons.svg?v={}#{}"/></svg>'
    ).format(STATIC_VERSION, name)


templates.env.globals["icon"] = _icon


def _go(path: str) -> Response:
    """操作の後に、別のページを開き直させる。"""
    location = {"path": path, "target": "#main", "select": "#main > *", "swap": "innerHTML"}
    return _changed(**{"HX-Location": json.dumps(location)})


def create_app(config: Config) -> FastAPI:
    config.media_dir.mkdir(parents=True, exist_ok=True)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(config.data_dir / "app.db")
        async with httpx.AsyncClient(follow_redirects=True, timeout=30) as http:
            translator = Translator(config, db, asyncio.Lock())
            converter = Converter(config, db, http, translator)
            converter.recover()
            refresher = Refresher(config, db, http)
            app.state.db, app.state.http, app.state.converter = db, http, converter
            app.state.refresher, app.state.storage = refresher, Storage(config, db)
            # 取得を待たずに、画面とフィードの配信を始める
            background = [
                asyncio.create_task(refresher.run()),
                asyncio.create_task(translator.run()),
            ]
            yield
            for task in background:
                task.cancel()
            await asyncio.wait(background)
            await refresher.close()
            await converter.shutdown()
        db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SameOriginOnly)
    app.mount("/static", StaticFiles(directory=HERE / "static"))
    app.mount("/media", StaticFiles(directory=config.media_dir))

    # DB の接続はイベントループのスレッドだけで使うので、ルートはすべて async def にする

    def db() -> Database:
        return app.state.db

    def converter() -> Converter:
        return app.state.converter

    def storage() -> Storage:
        return app.state.storage

    @app.exception_handler(ConvertingError)
    async def converting(request: Request, exc: ConvertingError):
        return PlainTextResponse("先に変換を停止してください", 409)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return PlainTextResponse(exc.detail, exc.status_code)

    def status_context() -> dict:
        """ヘッダーに出すキューの状態。rev は、前に渡したものから変わったかの判定に使う。"""
        queued = db().in_state("queued")
        current = db().in_state("converting")
        body = templates.get_template("_status.html").render(
            queued=queued,
            current=current[0] if current else None,
            failed=len(db().in_state("failed")),
            running=converter().running,
            stopping=converter().stopping,
            last=converter().last,
            began=converter().began,
        )
        digest = [hashlib.sha1(x.encode()).hexdigest()[:12] for x in (body, db().queue_signature())]
        new = db().count_new()
        return {
            "status_body": body,
            "status_rev": f"{'.'.join(digest)}.{db().ja_rev}.{new}",
            "new_count": new,
        }

    def render(request: Request, name: str, status_code: int = 200, **context) -> HTMLResponse:
        context |= {"base_url": config.base_url} | status_context()
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    def find_channel(slug: str) -> sqlite3.Row:
        if channel := db().channel(slug):
            return channel
        raise HTTPException(404, "番組がありません")

    def find_episode(episode_id: int) -> sqlite3.Row:
        if episode := db().episode(episode_id):
            return episode
        raise HTTPException(404, "この回はありません")

    def with_usage(episodes: list[sqlite3.Row]) -> list[dict]:
        return [dict(e) | {"usage": storage().episode_usage(e)} for e in episodes]

    # ---- 画面 ----

    def page_of(show: str, after: int | None, channel_id: int | None = None, q: str = "") -> dict:
        """一覧の1画面分。画面に出す回は、タイトルと説明も訳す。"""
        if show not in SHOW:
            raise HTTPException(404, "この絞り込みはありません")
        ids = [e["id"] for e in db().episodes(PAGE_SIZE + 1, channel_id, show, after, q)]
        db().want_ja(ids[:PAGE_SIZE])
        episodes = db().episodes(PAGE_SIZE, channel_id, show, after, q)
        more = ids[PAGE_SIZE - 1] if len(ids) > PAGE_SIZE else None
        shown = {"show": show, "after": after, "more": more, "q": q}
        return {"episodes": with_usage(episodes)} | shown

    def refresh_context() -> dict:
        channels = db().channels()
        return {
            "refresher": app.state.refresher,
            "last_refresh": max((c["refreshed_at"] or 0 for c in channels), default=0),
            "refresh_failed": [c for c in channels if c["refresh_error"]],
        }

    @app.get("/")
    async def show_new(request: Request, show: str = "all", after: int | None = None):
        context = page_of(show, after) | refresh_context()
        return render(request, "new.html", has_channels=bool(db().channels()), **context)

    def render_channels(request: Request, status_code: int = 200, **context) -> HTMLResponse:
        usage = storage().usage_by_channel()
        return render(
            request,
            "channels.html",
            status_code,
            channels=db().channels(),
            usage=usage,
            media_total=sum(u.media for u in usage.values()),
            work_total=sum(u.work for u in usage.values()),
            disk_free=storage().disk_free(),
            **context,
        )

    @app.get("/channels")
    async def show_channels(request: Request, q: str = ""):
        if not (q := q.strip()):
            return render_channels(request)
        try:
            found = await search(app.state.http, q)
        except SearchError as e:
            return render_channels(request, 422, error=str(e), query=q)
        slugs = {c["feed_url"]: c["slug"] for c in db().channels()}
        return render_channels(request, query=q, found=found, slugs=slugs)

    @app.post("/channels")
    async def add_channel(request: Request, feed_url: str = Form()):
        """URL なら追加し、それ以外は番組名として検索する。"""
        feed_url = feed_url.strip()
        if "://" not in feed_url:
            return RedirectResponse(f"/channels?q={quote(feed_url)}", status_code=303)
        channel = db().channel_by_url(feed_url)
        if not channel:
            try:
                feed = await fetch_feed(app.state.http, feed_url)
            except FeedError as e:
                return render_channels(request, 422, error=str(e), query=feed_url)
            # 取得を待つ間に、同じ番組が追加されていることがある
            channel = db().channel_by_url(feed_url)
        slug = channel["slug"] if channel else db().add_channel(feed_url, feed)
        return RedirectResponse(f"/channels/{slug}", status_code=303)

    @app.get("/channels/{slug}")
    async def show_channel(
        request: Request, slug: str, show: str = "all", after: int | None = None, q: str = ""
    ):
        channel = find_channel(slug)
        return render(
            request,
            "channel.html",
            channel=channel,
            usage=storage().usage_by_channel()[slug],
            **page_of(show, after, channel["id"], q.strip()[:200]),
        )

    @app.post("/channels/{slug}/refresh")
    async def refresh_channel(slug: str):
        await app.state.refresher.refresh(find_channel(slug))
        return RedirectResponse(f"/channels/{slug}", status_code=303)

    @app.get("/done")
    async def show_done(request: Request, sort: str = "date"):
        episodes = with_usage(db().done_episodes())
        by_size = sort == "size"
        episodes.sort(
            key=lambda e: e["usage"].total if by_size else e["converted_at"], reverse=True
        )
        return render(request, "done.html", episodes=episodes, sort=sort)

    @app.get("/episodes/{episode_id}/transcript")
    async def show_transcript(request: Request, episode_id: int):
        """英語と日本語の対訳。変換の完了時に保存したものを使う。"""
        e = find_episode(episode_id)
        try:
            doc = Transcript.load(config.media_dir / e["slug"] / f"{e['id']}.json")
        except (OSError, ValueError) as error:
            raise HTTPException(404, "この回の対訳はありません") from error
        speakers = list(dict.fromkeys(x.speaker for x in doc.items))
        # 音声の無い発話から始まる項目は、押しても再生できないので出さない
        starts = {x.id: x.ja_start for x in doc.items if x.ja_start is not None and not x.skip}
        chapters = [(starts[c.id], c.title) for c in doc.chapters if c.id in starts]
        return render(
            request, "transcript.html", e=e, doc=doc, speakers=speakers, chapters=chapters
        )

    @app.get("/queue")
    async def show_queue(request: Request):
        # 画面全体でも、一覧の部分だけの取り直しでも、同じものを返す(hx-select で切り出す)
        return render(
            request,
            "queue.html",
            queued=with_usage(db().in_state("queued")),
            failed=with_usage(db().in_state("failed")),
            current=db().in_state("converting"),
            ratios=db().convert_ratios() or DEFAULT_RATIOS,
        )

    # ---- 部分更新 ----

    @app.get("/status")
    async def status(request: Request, rev: str = ""):
        """2 秒ごとに呼ばれる。変わっていなければ何も返さず、押しかけのボタンを差し替えない。"""
        context = status_context()
        if context["status_rev"] == rev:
            return Response(status_code=204)
        response = templates.TemplateResponse(request, "_status_poll.html", context)
        names = ("", "queue-changed", "titles-changed", "new-changed")
        old = [*rev.split("."), "", "", "", ""]
        parts = zip(names, context["status_rev"].split("."), old, strict=False)
        if events := [name for name, now, before in parts if name and now != before]:
            response.headers["HX-Trigger"] = ", ".join(events)
        return response

    @app.get("/episodes/{episode_id}")
    async def episode_state(request: Request, episode_id: int):
        [episode] = with_usage([find_episode(episode_id)])
        return templates.TemplateResponse(request, "_episode.html", {"e": episode})

    @app.get("/new-count")
    async def new_count():
        return PlainTextResponse(str(db().count_new() or ""))

    @app.get("/refresh")
    async def refresh_state(request: Request):
        """新着の取得の状況。"""
        return templates.TemplateResponse(request, "_refresh.html", refresh_context())

    @app.post("/refresh")
    async def refresh_all():
        app.state.refresher.refresh_all()
        return _changed("refresh-changed")

    @app.get("/episodes/{episode_id}/info")
    async def episode_info(request: Request, episode_id: int, state: str = ""):
        """タイトルと説明。訳の状態が変わっていなければ、開いた説明を閉じないよう何も返さない。"""
        episode = find_episode(episode_id)
        if _ja_state(episode) == state:
            return Response(status_code=204)
        return templates.TemplateResponse(request, "_info.html", {"e": episode})

    @app.post("/episodes/{episode_id}/translate")
    async def translate(episode_id: int):
        find_episode(episode_id)
        db().want_ja([episode_id], retry=True)
        return _changed("titles-changed")

    # ---- キューの操作。既にその状態になっていれば、何もせずに今の状態を見せる ----

    @app.post("/queue/start")
    async def start_queue():
        converter().start()
        return _changed()

    @app.post("/queue/stop")
    async def stop_queue():
        converter().request_stop()
        return _changed()

    @app.post("/queue/finish")
    async def finish_queue():
        converter().finish_after_this(True)
        return _changed()

    @app.post("/queue/continue")
    async def continue_queue():
        converter().finish_after_this(False)
        return _changed()

    @app.post("/episodes/{episode_id}/convert")
    async def convert(episode_id: int):
        find_episode(episode_id)
        db().enqueue(episode_id)
        return _changed(f"episode-{episode_id}")

    @app.post("/convert")
    async def convert_many(ids: Annotated[list[int], Form()]):
        """チェックを付けた回を、まとめて変換に入れる。"""
        for i in ids:
            db().enqueue(i)
        return _changed(*(f"episode-{i}" for i in ids))

    @app.post("/seen")
    async def mark_all_seen():
        db().mark_seen()
        return _go("/")

    @app.post("/episodes/{episode_id}/seen")
    async def mark_seen(episode_id: int):
        find_episode(episode_id)
        db().mark_seen(episode_id)
        return _changed(f"episode-{episode_id}")

    @app.post("/episodes/{episode_id}/cancel")
    async def cancel(episode_id: int):
        find_episode(episode_id)
        db().cancel(episode_id)
        return _changed(f"episode-{episode_id}")

    @app.post("/episodes/{episode_id}/top")
    async def move_to_head(episode_id: int):
        find_episode(episode_id)
        db().move_to_head(episode_id)
        return _changed(f"episode-{episode_id}")

    # ---- 削除。GET で件数と空く容量を見せて確かめ、POST で実行する ----

    def confirm(request: Request, title: str, note: str, count: int, size: int) -> HTMLResponse:
        context = {"title": title, "note": note, "count": count, "size": size}
        return templates.TemplateResponse(request, "_confirm.html", context)

    @app.get("/episodes/{episode_id}/delete-ja")
    async def confirm_delete_ja(request: Request, episode_id: int):
        episode = find_episode(episode_id)
        storage().check_episode(episode)
        note = (
            f"「{_shown_title(episode)}」は一覧に残り、未変換に戻ります。フィードからは消えます。"
        )
        size = storage().episode_usage(episode).total
        return confirm(request, "日本語版を削除", note, 1, size)

    @app.post("/episodes/{episode_id}/delete-ja")
    async def delete_ja(episode_id: int):
        storage().delete_ja(find_episode(episode_id))
        return _changed(f"episode-{episode_id}")

    @app.get("/episodes/{episode_id}/delete-work")
    async def confirm_delete_work(request: Request, episode_id: int):
        episode = find_episode(episode_id)
        storage().check_episode(episode)
        note = f"「{_shown_title(episode)}」を次に変換するときは、最初からになります。"
        size = storage().episode_usage(episode).work
        return confirm(request, "途中データを削除", note, 1, size)

    @app.post("/episodes/{episode_id}/delete-work")
    async def delete_work(episode_id: int):
        storage().delete_work(find_episode(episode_id))
        # 待機中の回は状態も順番も変わらないので、/status では気づけない
        return _changed(f"episode-{episode_id}", "queue-changed")

    @app.get("/channels/{slug}/delete-media")
    async def confirm_delete_media(request: Request, slug: str):
        channel = find_channel(slug)
        storage().check_channel(channel)
        note = (
            f"「{channel['title']}」の日本語版と途中データをすべて消し、待機中の回もキューから"
            "外します。購読、一覧、話者の声と読み方の辞書は残ります。"
        )
        count, size = storage().converted(channel)
        return confirm(request, "変換データをすべて削除", note, count, size)

    @app.post("/channels/{slug}/delete-media")
    async def delete_media(slug: str):
        storage().delete_media(find_channel(slug))
        return _go(f"/channels/{slug}")

    @app.get("/channels/{slug}/delete")
    async def confirm_delete_channel(request: Request, slug: str):
        channel = find_channel(slug)
        storage().check_channel(channel)
        note = (
            f"「{channel['title']}」の購読、一覧、日本語版、途中データ、話者の声と読み方の辞書を"
            "すべて消します。この番組のフィードの URL は使えなくなります。"
        )
        count, size = storage().converted(channel, with_show=True)
        return confirm(request, "番組を削除", note, count, size)

    @app.post("/channels/{slug}/delete")
    async def delete_channel(slug: str):
        storage().delete_channel(find_channel(slug))
        return _go("/channels")

    # ---- フィード ----

    def feed_response(episodes: list[sqlite3.Row], channel: sqlite3.Row | None = None) -> Response:
        return Response(
            build_feed(config.base_url, episodes, channel),
            media_type="application/rss+xml; charset=utf-8",
        )

    @app.api_route("/artwork/{episode_id}-{version}.jpg", methods=["GET", "HEAD"])
    async def episode_artwork(episode_id: int, version: str):
        episode = db().episode(episode_id)
        if not episode or episode["state"] != "done" or not episode["image_url"]:
            raise HTTPException(404)
        # 初めて頼まれたときに作る。作れなければ、元の画像に任せる
        path = artwork.cache_path(config.media_dir, episode)
        if not path.exists():
            try:
                image = await artwork.make(app.state.http, episode["image_url"])
            except artwork.ArtworkError as e:
                log.warning("画像を用意できません: %s %s", episode["title"], e)
                return RedirectResponse(episode["image_url"], status_code=302)
            # 待つ間に回が削除されていたら、保存しない。画面から消せないファイルが残るため
            now = db().episode(episode_id)
            if not now or now["state"] != "done":
                raise HTTPException(404)
            artwork.save(path, image)
        return FileResponse(path, media_type="image/jpeg")

    # @app.get は HEAD に 405 を返すので、明示的に登録する
    @app.api_route("/feeds/all.xml", methods=["GET", "HEAD"])
    async def all_feed():
        return feed_response(db().done_episodes())

    @app.api_route("/feeds/{slug}.xml", methods=["GET", "HEAD"])
    async def channel_feed(slug: str):
        channel = find_channel(slug)
        return feed_response(db().done_episodes(channel["id"]), channel)

    return app
