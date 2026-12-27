"""変換の結果の公開。配信用に圧縮し、media に移す。"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import tarfile
from pathlib import Path

from dub_core.schemas import Transcript

from .config import Config
from .db import Database
from .engine import ConvertError
from .files import part_of, replace_durably

log = logging.getLogger(__name__)

OUTPUTS = {"transcript.json": ".json", "ja.srt": ".srt", "ja.m4a": ".m4a"}
RECORDS = ".records.tar.gz"  # 変換の途中のテキスト。あとから原因を調べるために残す
KEEP = ".keep"  # keep_workdir で残した印。無ければ、変換済みの回の作業ディレクトリは消し残し

# 可変ビットレートの mp3 は、再生位置を変えたときに、ブラウザーで何秒もずれるので使わない。
# faststart は、全部を取得しなくても再生を始められるようにする
AAC = ["-c:a", "aac", "-movflags", "+faststart", "-f", "ipod"]


async def compress(work: Path, kbps: int) -> None:
    """配信用に、小さい m4a を作る。"""
    tmp = part_of(work / "ja.m4a")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(work / "ja.mp3")]
    cmd += [*AAC, "-b:a", f"{kbps}k", str(tmp)]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
    except FileNotFoundError as e:
        raise ConvertError("ffmpeg が見つかりません") from e
    try:
        _, err = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        raise ConvertError(f"音声を圧縮できません: {err.decode('utf-8', 'replace')[-500:]}")
    os.replace(tmp, work / "ja.m4a")


def publish(
    config: Config,
    db: Database,
    episode: sqlite3.Row,
    work: Path,
    *,
    fallback: bool,
    seconds: float | None,
) -> None:
    """出力を配信用の場所に移し、フィードに載せる。何度行っても結果は同じ。"""
    # 途中で停止の要求が割り込まないよう、await を挟まずに最後まで行う
    dst = config.media_dir / episode["slug"]
    try:
        duration = Transcript.load(work / "transcript.json").duration
        dst.mkdir(parents=True, exist_ok=True)
        for name, suffix in OUTPUTS.items():
            path = dst / f"{episode['id']}{suffix}"
            shutil.copyfile(work / name, part_of(path))
            replace_durably(part_of(path), path)
    except (OSError, ValueError) as e:
        raise ConvertError(f"変換の出力を取り込めません: {e}") from e
    try:
        _save_records(work, dst / f"{episode['id']}{RECORDS}")
    except OSError as e:  # 記録が無くても聞けるので、失敗にはしない
        log.warning("変換の記録を残せません: %s", e)
    size = (dst / f"{episode['id']}.m4a").stat().st_size
    if config.keep_workdir:
        (work / KEEP).touch()
    db.finish(episode["id"], fallback=fallback, duration=duration, size=size, seconds=seconds)
    if not config.keep_workdir:
        shutil.rmtree(work, ignore_errors=True)


def _save_records(work: Path, dst: Path) -> None:
    """変換の途中のテキスト(聞き取り、訳、読み上げの検査、ログ)を、1つに圧縮して残す。"""
    files = [p for p in work.iterdir() if p.suffix in (".json", ".log", ".txt")]
    # llama-server のログは大きく、調べる役に立たない
    files += [p for p in work.glob("logs/*.log") if not p.name.startswith("llama-server")]
    tmp = part_of(dst)
    with tarfile.open(tmp, "w:gz") as tar:
        for p in sorted(files):
            tar.add(p, p.relative_to(work))
    replace_durably(tmp, dst)
