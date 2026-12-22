"""フィードに載せる、回ごとの小さい画像を作る。

元の画像は 3000×3000 と大きいものがあり、Podcast Addict で、一度出た画像が番組のアイコンに
戻ってしまう回があった。小さい JPEG にそろえ、LAN の中から配って、取得の失敗を減らす。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
from pathlib import Path

import httpx

SIZE = 600
MAX_BYTES = 20 << 20
TIMEOUT = 20


class ArtworkError(Exception):
    pass


def version(url: str) -> str:
    """元の画像が変わったら URL も変え、アプリに取り直させる。"""
    return hashlib.sha256(url.encode()).hexdigest()[:8]


def feed_url(base_url: str, episode: sqlite3.Row) -> str:
    return f"{base_url}/artwork/{episode['id']}-{version(episode['image_url'])}.jpg"


def cache_path(media_dir: Path, episode: sqlite3.Row) -> Path:
    """音声と同じ名前で始め、回を削除したときに一緒に消えるようにする。"""
    name = f"{episode['id']}.{version(episode['image_url'])}.jpg"
    return media_dir / episode["slug"] / name


async def _download(http: httpx.AsyncClient, url: str) -> bytes:
    data = bytearray()
    try:
        async with http.stream("GET", url) as r:
            r.raise_for_status()
            async for chunk in r.aiter_bytes():
                data += chunk
                if len(data) > MAX_BYTES:
                    raise ArtworkError("画像が大きすぎます")
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise ArtworkError(f"画像を取得できません: {e or type(e).__name__}") from e
    return bytes(data)


async def _shrink(data: bytes) -> bytes:
    fit = f"scale={SIZE}:{SIZE}:force_original_aspect_ratio=decrease"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0", "-frames:v", "1", "-vf", fit]
    cmd += ["-pix_fmt", "yuvj420p", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1"]
    pipe = asyncio.subprocess.PIPE
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, stdin=pipe, stdout=pipe, stderr=pipe)
    except FileNotFoundError as e:
        raise ArtworkError("ffmpeg が見つかりません") from e
    try:
        out, err = await proc.communicate(data)
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode or not out:
        raise ArtworkError(f"画像を変換できません: {err.decode('utf-8', 'replace')[-300:]}")
    return out


async def make(http: httpx.AsyncClient, url: str) -> bytes:
    try:
        async with asyncio.timeout(TIMEOUT):
            return await _shrink(await _download(http, url))
    except TimeoutError as e:
        raise ArtworkError("画像の取得に時間がかかりすぎています") from e


def save(path: Path, image: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(image)
    os.replace(tmp, path)
