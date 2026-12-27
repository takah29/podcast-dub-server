"""新着の自動取得。"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time

import httpx

from .config import Config
from .db import Database
from .source_feed import FeedError, fetch_feed

log = logging.getLogger(__name__)

TICK = 60.0  # 取得の時期が来た番組を探す間隔(秒)
FIRST_RETRY = 60  # 失敗したときに、最初の再試行までに空ける秒数。続けて失敗すると倍ずつ延ばす
CONCURRENCY = 4


class Refresher:
    """番組のフィードを、決めた間隔で取得する。"""

    def __init__(self, config: Config, db: Database, http: httpx.AsyncClient):
        self.interval = config.refresh_interval_min * 60
        self.db = db
        self.http = http
        self._limit = asyncio.Semaphore(CONCURRENCY)
        # 番組の id から (続けて失敗した回数, 次に試す時刻)。起動し直したらすぐ試すよう、DB には
        # 持たない
        self._failures: dict[int, tuple[int, float]] = {}
        self.finished = self.total = 0  # いま取得している番組の、済んだ数と全体の数
        self._all: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.total > 0

    def refresh_all(self) -> None:
        """「今すぐ取得」。時期を待たず、全番組を取得する。"""
        if not self.running:
            self._all = asyncio.create_task(self._refresh_many(self.db.channels()))

    async def _refresh_many(self, channels: list[sqlite3.Row]) -> None:
        self.total += len(channels)
        try:
            await asyncio.gather(*(self._limited_refresh(c) for c in channels))
        finally:
            self.finished = self.total = 0

    async def run(self) -> None:
        """時期が来た番組を取得し続ける。"""
        while True:
            try:
                if not self.running and (due := self._due()):
                    await self._refresh_many(due)
            except Exception:
                log.exception("新着の取得で予期しないエラー")
            await asyncio.sleep(TICK)

    def _due(self) -> list[sqlite3.Row]:
        """取得の時期が来た番組。時刻で決めるので、止まっていた間の分も、起動の直後に取得する。"""
        now = time.time()
        return [
            c
            for c in self.db.channels()
            # 時計が戻って refreshed_at が未来になったときも取得する
            if not 0 <= now - (c["refreshed_at"] or 0) < self.interval
            and self._failures.get(c["id"], (0, 0))[1] <= now
        ]

    async def _limited_refresh(self, channel: sqlite3.Row) -> None:
        async with self._limit:
            await self.refresh(channel)
        self.finished += 1

    async def close(self) -> None:
        if self._all and not self._all.done():
            self._all.cancel()
            await asyncio.wait([self._all])

    async def refresh(self, channel: sqlite3.Row) -> None:
        """1つの番組を取得する。失敗しても一覧は残し、理由を番組ページに出す。"""
        cid = channel["id"]
        try:
            feed = await fetch_feed(
                self.http, channel["feed_url"], channel["etag"], channel["last_modified"]
            )
            if not self.db.channel_exists(cid):  # 取得を待つ間に削除された
                return
            if feed:
                self.db.update_channel(cid, feed)
            else:
                self.db.touch_channel(cid)
            self._failures.pop(cid, None)
        except Exception as e:
            if not isinstance(e, FeedError):
                log.exception("フィードを処理できません: %s", channel["feed_url"])
            count = self._failures.get(cid, (0, 0))[0] + 1
            delay = min(FIRST_RETRY * 2 ** min(count - 1, 20), self.interval)
            self._failures[cid] = (count, time.time() + delay)
            self.db.set_refresh_error(cid, str(e) or type(e).__name__)
