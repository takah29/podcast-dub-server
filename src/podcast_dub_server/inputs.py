"""エンジンに渡す入力。元の音声と meta.json。

最初の変換開始時に作り、変換が終わるまで作り直さない。中身が変わると、途中から再開できないため。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dub_core.schemas import Meta

from .engine import ConvertError
from .files import PART, part_of, replace_durably

log = logging.getLogger(__name__)

AUDIO_SUFFIXES = {".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wav", ".flac"}


async def prepare_source(http: httpx.AsyncClient, episode: sqlite3.Row, work: Path) -> Path:
    """元の音声を取得する。"""
    for p in work.glob("source.*"):
        if p.suffix != PART:
            return p
    url = episode["audio_url"]
    suffix = Path(urlsplit(url).path).suffix.lower()
    source = work / f"source{suffix if suffix in AUDIO_SUFFIXES else '.mp3'}"
    tmp = part_of(source)
    try:
        async with http.stream("GET", url) as r:
            r.raise_for_status()
            with tmp.open("wb") as f:
                async for chunk in r.aiter_bytes(1 << 20):
                    f.write(chunk)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise ConvertError(f"元の音声を取得できません: {e or type(e).__name__}") from e
    replace_durably(tmp, source)
    return source


async def prepare_meta(http: httpx.AsyncClient, episode: sqlite3.Row, work: Path) -> Path:
    """番組と回の情報を書き出す。"""
    path = work / "meta.json"
    if not path.exists():
        meta = Meta(
            show=episode["channel_title"],
            title=episode["title"],
            show_notes=episode["description"],
            transcript_path=await _fetch_transcript(http, episode["transcript_url"], work),
        )
        meta.save(path)
    return path


async def _fetch_transcript(http: httpx.AsyncClient, url: str | None, work: Path) -> str | None:
    """公式の文字起こしを保存し、meta.json からの相対パスを返す。無くても変換はできる。"""
    if not url:
        return None
    try:
        r = await http.get(url)
        r.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        log.warning("文字起こしを取得できません。無しで続けます: %s (%r)", url, e)
        return None
    text = r.text.lstrip("\ufeff")
    name = _transcript_name(text)
    if not name:
        log.warning("文字起こしとして読めない内容です。無しで続けます: %s", url)
        return None
    tmp = part_of(work / name)
    tmp.write_text(text, encoding="utf-8")
    replace_durably(tmp, work / name)
    return name


def _transcript_name(text: str) -> str | None:
    """保存する名前。エンジンは JSON だけを拡張子で、ほかは中身で見分ける。読めなければ None。"""
    head = text.lstrip()[:15].lower()
    if head.startswith(("{", "[{")):
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        segments = doc.get("segments") if isinstance(doc, dict) else doc
        ok = isinstance(segments, list) and all(isinstance(s, dict) for s in segments)
        return "transcript.json" if ok else None
    if not head or head.startswith(("<!doctype", "<html")):
        return None
    return "transcript.txt"
