"""変換済み(media)と途中データ(work)の、容量の集計と削除。"""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .db import Database


class ConvertingError(Exception):
    """変換中の回を含むので、削除できない。"""


@dataclass(frozen=True)
class Usage:
    """使っている容量(バイト)。"""

    media: int = 0
    work: int = 0

    @property
    def total(self) -> int:
        return self.media + self.work

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.media + other.media, self.work + other.work)


def _size(path: Path) -> int:
    """ファイルかディレクトリの合計。数えている間に消えたものは 0 とする。"""
    total = 0
    with contextlib.suppress(FileNotFoundError):
        if not path.is_dir():
            return path.stat().st_size
        with os.scandir(path) as entries:
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    total += _size(Path(e.path))
                else:
                    with contextlib.suppress(FileNotFoundError):
                        total += e.stat(follow_symlinks=False).st_size
    return total


def _remove(path: Path) -> None:
    """既に無ければ何もしない。消せなければ例外になり、DB は更新されない。"""
    with contextlib.suppress(FileNotFoundError):
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


class Storage:
    """容量は DB に持たず、実体とずれないよう、そのつどファイルから数える。"""

    def __init__(self, config: Config, db: Database):
        self.config = config
        self.db = db

    # ---- 容量 ----

    def _media_files(self, slug: str, episode_id: int) -> list[Path]:
        return list((self.config.media_dir / slug).glob(f"{episode_id}.*"))

    def episode_usage(self, episode: sqlite3.Row) -> Usage:
        """回が使っている容量。"""
        files = self._media_files(episode["slug"], episode["id"])
        return Usage(sum(map(_size, files)), _size(self.config.work_dir(episode["id"])))

    def usage_by_channel(self) -> dict[str, Usage]:
        """番組の slug ごとの合計。変換中の回の途中データも含む。"""
        usage: dict[str, Usage] = defaultdict(Usage)
        for d in self.config.media_dir.iterdir():
            usage[d.name] += Usage(media=_size(d))
        slugs = self.db.episode_slugs()
        for d in (self.config.data_dir / "work").glob("[0-9]*"):
            if slug := slugs.get(int(d.name)):
                usage[slug] += Usage(work=_size(d))
        return usage

    def converted(self, channel: sqlite3.Row, with_show: bool = False) -> tuple[int, int]:
        """番組の、変換データがある回の件数と容量の合計。with_show なら話者の声と辞書も含む。"""
        usages = [self.episode_usage(e) for e in self.db.episodes(-1, channel["id"])]
        size = sum(u.total for u in usages)
        if with_show:
            size += _size(self.config.show_dir(channel["slug"]))
        return sum(u.total > 0 for u in usages), size

    def disk_free(self) -> int:
        return shutil.disk_usage(self.config.data_dir).free

    # ---- 削除。元に戻せない ----
    # ファイルを先に消し、その後で DB を更新する。逆にすると、途中で落ちたときに、画面から
    # 消せないファイルが残って容量を食い続ける

    def check_episode(self, episode: sqlite3.Row) -> None:
        if episode["state"] == "converting":
            raise ConvertingError

    def check_channel(self, channel: sqlite3.Row) -> None:
        if self.db.in_state("converting", channel["id"]):
            raise ConvertingError

    def delete_ja(self, episode: sqlite3.Row) -> None:
        """回の日本語版を削除する。"""
        self.check_episode(episode)
        for p in self._media_files(episode["slug"], episode["id"]):
            _remove(p)
        _remove(self.config.work_dir(episode["id"]))
        self.db.reset_episodes("id", episode["id"])

    def delete_work(self, episode: sqlite3.Row) -> None:
        """回の途中データを削除する。"""
        self.check_episode(episode)
        _remove(self.config.work_dir(episode["id"]))
        self.db.forget_work(episode["id"])

    def delete_media(self, channel: sqlite3.Row) -> None:
        """番組の変換データをすべて削除する。購読、一覧、話者の声と辞書は残る。"""
        self.check_channel(channel)
        self._delete_channel_files(channel)
        self.db.reset_episodes("channel_id", channel["id"])

    def delete_channel(self, channel: sqlite3.Row) -> None:
        """番組を、話者の声と辞書も含めて削除する。"""
        self.check_channel(channel)
        self._delete_channel_files(channel)
        _remove(self.config.show_dir(channel["slug"]))
        self.db.delete_channel(channel["id"])

    def _delete_channel_files(self, channel: sqlite3.Row) -> None:
        _remove(self.config.media_dir / channel["slug"])
        for episode_id, slug in self.db.episode_slugs().items():
            if slug == channel["slug"]:
                _remove(self.config.work_dir(episode_id))
