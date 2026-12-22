"""回のタイトルと説明、番組の説明を、エンジンの `dub translate-text`(PLaMo)で日本語にする。

対象は、画面で見た回、新着、変換に入れた回。全部の回を訳すと、長く続く番組では GPU を長く使うため。
1件ずつ訳し、変換を長く待たせない。変換する回は、変換の直前に先に訳す。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import tempfile
from pathlib import Path

from . import engine
from .config import Config
from .db import Database

log = logging.getLogger(__name__)

POLL = 1.0  # 訳すものが無いか調べる間隔(秒)


class Translator:
    def __init__(self, config: Config, db: Database, gpu: asyncio.Lock):
        self.config = config
        self.db = db
        self.gpu = gpu

    async def run(self) -> None:
        while True:
            await asyncio.sleep(POLL)
            try:
                while await self._translate_next():
                    pass
            except Exception:
                log.exception("番組情報の翻訳で予期しないエラー")
                await asyncio.sleep(engine.BUSY_RETRY)  # 同じ失敗を毎秒くり返さない

    async def _translate_next(self) -> bool:
        """訳すものが残っていそうなら True。"""
        # 待つ間に変換の側が訳すことがあるので、GPU が空いてから選ぶ
        async with self.gpu:
            if channels := self.db.untranslated_channels():
                code = await self._translate_channel(channels[0])
            elif episodes := self.db.untranslated_episodes(1):
                code = await self.translate_episode(episodes[0])
            else:
                return False
        if code == engine.BUSY:
            await asyncio.sleep(engine.BUSY_RETRY)
        return True

    async def _translate_channel(self, c: sqlite3.Row) -> int:
        code, ja = await self._translate(c["title"], [c["description"]])
        if code != engine.BUSY:
            # 訳せなければ空にして、原文を見せる
            self.db.set_channel_ja(c, ja[0] if ja else "")
        return code

    async def translate_episode(self, e: sqlite3.Row) -> int:
        """1話のタイトルと説明を訳す。呼ぶ側が GPU を確保しておく。"""
        code, ja = await self._translate(e["channel_title"], [e["title"], e["description"]])
        if ja:
            # 題名の終わりの句点は付いたり付かなかったりするので、そろえる
            self.db.set_episode_ja(e, ja[0].rstrip("。"), ja[1])
        elif code != engine.BUSY:
            self.db.fail_translation(e["id"])
        return code

    async def _translate(self, context: str, texts: list[str]) -> tuple[int, list[str] | None]:
        item = {"id": "1", "context": context, "texts": texts}
        with tempfile.TemporaryDirectory(prefix="podcast-dub-") as d:
            tmp = Path(d)
            src, dst = tmp / "in.json", tmp / "out.json"
            src.write_text(json.dumps({"items": [item]}, ensure_ascii=False), encoding="utf-8")
            cmd = [*self.config.engine.command, "translate-text", str(src), str(dst)]
            if self.config.engine.config:
                cmd += ["--config", str(self.config.engine.config)]
            code = await engine.run_dub(cmd, tmp)
            if code == engine.OK:
                return code, json.loads(dst.read_text("utf-8"))["items"][0]["texts"]
            if code != engine.BUSY:
                log.warning("番組情報を訳せません: %s", engine.tail(tmp / "dub.stderr.log"))
            return code, None
