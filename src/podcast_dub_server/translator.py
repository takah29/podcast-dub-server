"""回のタイトルと説明、番組の説明を、エンジンの `dub translate-text`(PLaMo)で日本語にする。

対象は、画面で見た回、新着、変換に入れた回。全部の回を訳すと、長く続く番組では GPU を長く使うため。
モデルを何度も読み込まないよう、まとめて訳す。変換が始まるときは途中で止めて GPU を譲り、訳し終えた
分は残す。変換する回は、変換の直前に先に訳す。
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
BATCH = 20  # モデルを1回読み込むごとに訳す数


class Translator:
    def __init__(self, config: Config, db: Database, gpu: asyncio.Lock):
        self.config = config
        self.db = db
        self.gpu = gpu
        self._job: asyncio.Task | None = None  # 裏で動いている翻訳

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
            rows = {f"c{c['id']}": c for c in self.db.untranslated_channels()}
            rows |= {f"e{e['id']}": e for e in self.db.untranslated_episodes(BATCH)}
            if not rows:
                return False
            self._job = asyncio.create_task(self._translate(rows))
            try:
                code = await self._job
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise  # サーバーの終了
                return True  # give_way で止めた。残りは、GPU が空いてから訳す
            finally:
                self._job = None
        if code == engine.BUSY:
            await asyncio.sleep(engine.BUSY_RETRY)
        return True

    def give_way(self) -> None:
        """裏の翻訳を止めて、GPU を空けさせる。"""
        if self._job and not self._job.cancelling():
            self._job.cancel()

    async def translate_episode(self, e: sqlite3.Row) -> None:
        """1話のタイトルと説明を訳す。呼ぶ側が GPU を確保しておく。"""
        await self._translate({f"e{e['id']}": e})

    async def _translate(self, rows: dict[str, sqlite3.Row]) -> int:
        """rows の鍵は、番組なら c、回なら e で始まる。"""
        left = dict(rows)
        with tempfile.TemporaryDirectory(prefix="podcast-dub-") as d:
            tmp = Path(d)
            src, dst = tmp / "in.json", tmp / "out.json"

            def save_done(_line: str = "") -> None:
                """訳し終えた分を保存する。出力のファイルは、1件ごとに増える。"""
                if not dst.exists():
                    return
                for item in json.loads(dst.read_text("utf-8"))["items"]:
                    if row := left.pop(item["id"], None):
                        self._save(item["id"], row, item["texts"])

            items = [_to_item(key, row) for key, row in rows.items()]
            src.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
            cmd = [*self.config.engine.command, "translate-text", str(src), str(dst)]
            if self.config.engine.config:
                cmd += ["--config", str(self.config.engine.config)]
            code = await engine.run_dub(cmd, tmp, save_done)
            save_done()
            if left and code != engine.BUSY:
                log.warning("番組情報を訳せません: %s", engine.tail(tmp / "dub.stderr.log"))
                # 止まった所の1件だけを失敗とし、残りは次に訳す
                self._save(*next(iter(left.items())), None)
        return code

    def _save(self, key: str, row: sqlite3.Row, ja: list[str] | None) -> None:
        if key.startswith("c"):
            # 訳せなければ空にして、原文を見せる
            self.db.set_channel_ja(row, ja[0] if ja else "")
        elif ja:
            # 題名の終わりの句点は付いたり付かなかったりするので、そろえる
            self.db.set_episode_ja(row, ja[0].rstrip("。"), ja[1])
        else:
            self.db.fail_translation(row["id"])


def _to_item(key: str, row: sqlite3.Row) -> dict:
    if key.startswith("c"):
        return {"id": key, "context": row["title"], "texts": [row["description"]]}
    texts = [row["title"], row["description"]]
    return {"id": key, "context": row["channel_title"], "texts": texts}
