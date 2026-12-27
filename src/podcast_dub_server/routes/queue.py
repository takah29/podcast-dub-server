"""キューのページ、変換の開始と停止、画面が定期的に見る状態。"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from .common import Context, changed, page, part, status_context, with_usage

router = APIRouter()

DEFAULT_RATIOS = [1.3, 2]  # 変換にかかる時間の、元の長さに対する倍率。まだ記録が無いとき


@router.get("/queue")
async def show_queue(request: Request, s: Context):
    # 画面全体でも、一覧の部分だけの取り直しでも、同じものを返す(hx-select で切り出す)
    return page(
        request,
        s,
        "queue.html",
        queued=with_usage(s, s.db.in_state("queued")),
        failed=with_usage(s, s.db.in_state("failed")),
        current=s.db.in_state("converting"),
        ratios=s.db.convert_ratios() or DEFAULT_RATIOS,
    )


@router.get("/status")
async def status(request: Request, s: Context, rev: str = ""):
    """2 秒ごとに呼ばれる。変わっていなければ何も返さず、押しかけのボタンを差し替えない。"""
    context = status_context(s)
    if context["status_rev"] == rev:
        return Response(status_code=204)
    response = part(request, "_status_poll.html", **context)
    names = ("", "queue-changed", "titles-changed", "new-changed")
    old = [*rev.split("."), "", "", "", ""]
    parts = zip(names, context["status_rev"].split("."), old, strict=False)
    if events := [name for name, now, before in parts if name and now != before]:
        response.headers["HX-Trigger"] = ", ".join(events)
    return response


@router.post("/queue/start")
async def start_queue(s: Context):
    s.converter.start()
    return changed()


@router.post("/queue/stop")
async def stop_queue(s: Context):
    s.converter.request_stop()
    return changed()


@router.post("/queue/finish")
async def finish_queue(s: Context):
    s.converter.finish_after_this(True)
    return changed()


@router.post("/queue/continue")
async def continue_queue(s: Context):
    s.converter.finish_after_this(False)
    return changed()
