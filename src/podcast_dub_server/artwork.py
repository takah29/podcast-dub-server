"""フィードに載せる、回ごとの小さい画像。

元の画像は 3000×3000 のものもあり、アプリが取得に失敗しやすいので、小さい JPEG にして配る。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
from pathlib import Path

import httpx

from .files import part_of

SIZE = 600  # 幅と高さの上限(px)
MAX_BYTES = 20 << 20  # 元の画像の上限
TIMEOUT = 20  # 取得と変換にかける秒数の上限


class ArtworkError(Exception):
    """画像を用意できない理由。"""


def version(url: str) -> str:
    """元の画像が変わったら URL も変え、アプリに取り直させる。"""
    return hashlib.sha256(url.encode()).hexdigest()[:8]


def feed_url(base_url: str, episode: sqlite3.Row) -> str:
    """フィードに書く、画像の URL。"""
    return f"{base_url}/artwork/{episode['id']}-{version(episode['image_url'])}.jpg"


def cache_path(media_dir: Path, episode: sqlite3.Row) -> Path:
    """画像の置き場所。音声と同じ名前で始め、回を削除したときに一緒に消えるようにする。"""
    name = f"{episode['id']}.{version(episode['image_url'])}.jpg"
    return media_dir / episode["slug"] / name


async def _download(http: httpx.AsyncClient, url: str) -> bytes:
    """元の画像を取得する。"""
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
    """SIZE に収まる JPEG にする。"""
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
    """元の画像を取得し、小さい JPEG にする。"""
    try:
        async with asyncio.timeout(TIMEOUT):
            return await _shrink(await _download(http, url))
    except TimeoutError as e:
        raise ArtworkError("画像の取得に時間がかかりすぎています") from e


def save(path: Path, image: bytes) -> None:
    part_of(path).write_bytes(image)
    os.replace(part_of(path), path)
