"""回のタイトルと説明、番組の説明を、エンジンの `dub translate-text`(PLaMo)で日本語にする。

対象は、画面で見た回、新着、変換に入れた回。全部の回を訳すと、長く続く番組では GPU を長く使うため。
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from pathlib import Path

from . import engine
from .config import Config
from .db import Database

log = logging.getLogger(__name__)

POLL = 1.0  # 訳すものが無いか調べる間隔(秒)
BATCH = 10  # 一度に訳す数。この間、変換の開始を待たせる


class Translator:
    def __init__(self, config: Config, db: Database, gpu: asyncio.Lock):
        self.config = config
        self.db = db
        self.gpu = gpu

    async def run(self) -> None:
        while True:
            await asyncio.sleep(POLL)
            try:
                while await self._translate_batch():
                    pass
            except Exception:
                log.exception("番組情報の翻訳で予期しないエラー")
                await asyncio.sleep(engine.BUSY_RETRY)  # 同じ失敗を毎秒くり返さない

    async def _translate_batch(self) -> bool:
        """訳すものが残っていそうなら True。"""
        channels = self.db.untranslated_channels()
        episodes = self.db.untranslated_episodes(BATCH)
        if not channels and not episodes:
            return False
        items = [
            {"id": f"c{c['id']}", "context": c["title"], "texts": [c["description"]]}
            for c in channels
        ] + [
            {
                "id": f"e{e['id']}",
                "context": e["channel_title"],
                "texts": [e["title"], e["description"]],
            }
            for e in episodes
        ]
        with tempfile.TemporaryDirectory(prefix="podcast-dub-") as tmp:
            code, ja = await self._run_engine(Path(tmp), items)
        if code == engine.BUSY:
            await asyncio.sleep(engine.BUSY_RETRY)
            return True
        for c in channels:
            # 訳せなければ空にして、原文を見せる
            self.db.set_channel_ja(c, ja.get(f"c{c['id']}", [""])[0])
        for e in episodes:
            if texts := ja.get(f"e{e['id']}"):
                # 題名の終わりの句点は付いたり付かなかったりするので、そろえる
                self.db.set_episode_ja(e, texts[0].rstrip("。"), texts[1])
            else:
                self.db.fail_translation(e["id"])
        return True

    async def _run_engine(self, tmp: Path, items: list[dict]) -> tuple[int, dict[str, list[str]]]:
        src, dst = tmp / "in.json", tmp / "out.json"
        src.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
        cmd = [*self.config.engine.command, "translate-text", str(src), str(dst)]
        if self.config.engine.config:
            cmd += ["--config", str(self.config.engine.config)]
        async with self.gpu:
            code = await engine.run_dub(cmd, tmp)
        if code == engine.OK:
            doc = json.loads(dst.read_text("utf-8"))
            return code, {i["id"]: i["texts"] for i in doc["items"]}
        if code != engine.BUSY:
            log.warning("番組情報を訳せません: %s", engine.tail(tmp / "dub.stderr.log"))
        return code, {}
