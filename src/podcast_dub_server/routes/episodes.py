"""変換済みのページ、対訳、回ごとの操作と削除。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from dub_core.schemas import Transcript, TranscriptItem
from fastapi import APIRouter, Form, HTTPException, Request, Response

from ..templating import ja_state, shown_title
from .common import Context, Episode, changed, confirm, episode_changed, page, part, with_usage

router = APIRouter()

SPEAKER_COLORS = 12  # 名札の色の数(style.css)。その次の番号は灰色


def speaker_colors(items: list[TranscriptItem]) -> dict[str, int]:
    """話者の名札の色。日本語版で長く話す順に別の色を付け、足りない分は灰色にする。"""
    seconds: dict[str, float] = {}
    for x in items:
        seconds[x.speaker] = seconds.get(x.speaker, 0) + (0 if x.skip else x.end - x.start)
    order = sorted(seconds, key=lambda s: -seconds[s])
    return {s: min(i, SPEAKER_COLORS) for i, s in enumerate(order)}


# 変換済みの並べ方。名前 → (表示, 並べる値)。同じ値の回は、公開日の新しい順
SORTS: dict[str, tuple[str, Callable[[dict], Any]]] = {
    "converted": ("変換日の新しい順", lambda e: -e["converted_at"]),
    "published": ("公開日の新しい順", lambda e: -(e["published_at"] or e["converted_at"])),
    "channel": ("番組ごと", lambda e: (e["channel_title"].casefold(), e["channel_id"])),
    "short": ("日本語版の短い順", lambda e: e["ja_duration"]),
    "long": ("日本語版の長い順", lambda e: -e["ja_duration"]),
    "size": ("容量の大きい順", lambda e: -e["usage"].total),
}


@router.get("/done")
async def show_done(request: Request, s: Context, sort: str = ""):
    sort = sort if sort in SORTS else next(iter(SORTS))
    episodes = sorted(with_usage(s, s.db.done_episodes()), key=SORTS[sort][1])
    labels = {name: label for name, (label, _) in SORTS.items()}
    return page(request, s, "done.html", episodes=episodes, sort=sort, sorts=labels)


@router.get("/episodes/{episode_id}/transcript")
async def show_transcript(request: Request, s: Context, e: Episode):
    """英語と日本語の対訳。変換の完了時に保存したものを使う。"""
    try:
        doc = Transcript.load(s.config.media_dir / e["slug"] / f"{e['id']}.json")
    except (OSError, ValueError) as error:
        raise HTTPException(404, "この回の対訳はありません") from error
    # 音声の無い発話から始まる項目は、押しても再生できないので出さない
    starts = {x.id: x.ja_start for x in doc.items if x.ja_start is not None and not x.skip}
    chapters = [(starts[c.id], c.title) for c in doc.chapters if c.id in starts]
    return page(
        request,
        s,
        "transcript.html",
        e=e,
        doc=doc,
        colors=speaker_colors(doc.items),
        chapters=chapters,
    )


@router.get("/episodes/{episode_id}")
async def episode_state(request: Request, s: Context, episode: Episode):
    return part(request, "_episode.html", e=with_usage(s, [episode])[0])


@router.get("/episodes/{episode_id}/info")
async def episode_info(request: Request, episode: Episode, state: str = ""):
    """タイトルと説明。訳の状態が変わっていなければ、開いた説明を閉じないよう何も返さない。"""
    if ja_state(episode) == state:
        return Response(status_code=204)
    return part(request, "_info.html", e=episode)


@router.post("/episodes/{episode_id}/translate")
async def translate(s: Context, episode: Episode):
    s.db.want_ja([episode["id"]], retry=True)
    return changed("titles-changed")


@router.post("/convert")
async def convert_many(s: Context, ids: Annotated[list[int], Form()]):
    """チェックを付けた回を、まとめて変換に入れる。"""
    for i in ids:
        s.db.enqueue(i)
    return changed(*(f"episode-{i}" for i in ids))


@router.post("/episodes/{episode_id}/convert")
async def convert(s: Context, episode: Episode):
    s.db.enqueue(episode["id"])
    return episode_changed(episode)


@router.post("/episodes/{episode_id}/cancel")
async def cancel(s: Context, episode: Episode):
    s.db.cancel(episode["id"])
    return episode_changed(episode)


@router.post("/episodes/{episode_id}/top")
async def move_to_head(s: Context, episode: Episode):
    s.db.move_to_head(episode["id"])
    return episode_changed(episode)


@router.post("/episodes/{episode_id}/seen")
async def mark_seen(s: Context, episode: Episode):
    s.db.mark_seen(episode["id"])
    return episode_changed(episode)


@router.get("/episodes/{episode_id}/delete-ja")
async def confirm_delete_ja(request: Request, s: Context, episode: Episode):
    s.storage.check_episode(episode)
    note = f"「{shown_title(episode)}」は一覧に残り、未変換に戻ります。フィードからは消えます。"
    return confirm(request, "日本語版を削除", note, 1, s.storage.episode_usage(episode).total)


@router.post("/episodes/{episode_id}/delete-ja")
async def delete_ja(s: Context, episode: Episode):
    s.storage.delete_ja(episode)
    return episode_changed(episode)


@router.get("/episodes/{episode_id}/delete-work")
async def confirm_delete_work(request: Request, s: Context, episode: Episode):
    s.storage.check_episode(episode)
    note = f"「{shown_title(episode)}」を次に変換するときは、最初からになります。"
    return confirm(request, "途中データを削除", note, 1, s.storage.episode_usage(episode).work)


@router.post("/episodes/{episode_id}/delete-work")
async def delete_work(s: Context, episode: Episode):
    s.storage.delete_work(episode)
    # 待機中の回は状態も順番も変わらないので、/status では気づけない
    return episode_changed(episode, "queue-changed")
