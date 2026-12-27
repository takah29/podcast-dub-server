"""変換ワーカー。キューの回を上から1本ずつ、エンジン `dub` のサブプロセスで変換する。"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import sqlite3
import time
from pathlib import Path

import httpx

from . import engine, inputs, publish
from .config import Config
from .db import Database
from .engine import ConvertError
from .files import PART
from .translator import Translator

log = logging.getLogger(__name__)

MAX_FAILURES = 2  # 続けてこの数だけ失敗したら、環境側の問題とみなして止める

STAGES = {
    "prepare": "準備",
    "asr": "音声認識",
    "diarize": "話者の区別",
    "refs": "声の手本選び",
    "translate": "翻訳",
    "tts": "読み上げ",
    "assemble": "組み立て",
}
# エンジンの出力の「[ステージ] 内容」と、内容のうちの途中経過「見直し(語句) 20/51 件」など
_LINE = re.compile(r"\[(\w+)\] (.*)")
_PROGRESS = re.compile(r"((?:.* )?\d+/\d+) (?:発話|件|文|区間)")


class Converter:
    """キューの変換と、その開始と停止。"""

    def __init__(
        self, config: Config, db: Database, http: httpx.AsyncClient, translator: Translator
    ):
        self.config = config
        self.db = db
        self.http = http
        self.translator = translator
        self.gpu = translator.gpu  # 番組情報の翻訳と、同時に GPU を使わないため
        self._task: asyncio.Task | None = None
        self._stop_requested = False
        self.last = False  # いまの回が終わったら、次へ進まずに止める
        self.began = 0.0  # いまの回の変換を始めた時刻。他の dub を待った分は含めない

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def stopping(self) -> bool:
        return self.running and self._stop_requested

    def recover(self) -> None:
        """前回どこで落ちていても、正しい状態に戻す。起動時に1回だけ呼ぶ。"""
        self.db.requeue_converting()
        for d in (self.config.media_dir, self.config.data_dir / "work"):
            for p in d.glob(f"*/*{PART}"):
                p.unlink()
        # 変換済みにした直後、作業ディレクトリを消す前に落ちた跡
        for episode in self.db.in_state("done"):
            work = self.config.work_dir(episode["id"])
            if work.exists() and not (work / publish.KEEP).exists():
                shutil.rmtree(work, ignore_errors=True)

    def start(self) -> None:
        if not self.running:
            self._stop_requested = False
            self.last = False
            self._task = asyncio.create_task(self._run())

    def finish_after_this(self, on: bool) -> None:
        """いまの回が終わったら止めるか、次の回へ続けるか。"""
        self.last = on and self.running

    def request_stop(self) -> None:
        """停止を頼む。変換中の回は、`dub` が終わりしだいキューの先頭に戻る。"""
        # 2回目の取り消しは、dub の終了を待っている所に割り込んでしまうので送らない
        if self._task and self.running and not self._stop_requested:
            self._stop_requested = True
            self._task.cancel()

    async def shutdown(self) -> None:
        """停止を頼み、終わるまで待つ。"""
        self.request_stop()
        if self._task:
            await asyncio.wait([self._task])

    async def _run(self) -> None:
        """キューが空になるか、止められるまで、1本ずつ変換する。"""
        failures = 0
        while episode := self.db.take_next():
            log.info("変換開始: %s", episode["title"])
            self.began = time.time()
            try:
                await self._convert(episode)
                failures = 0
            except asyncio.CancelledError:
                # 停止を要求されたときだけここに来る。dub の失敗(同じ終了コード 1)とは混ざらない
                self.db.requeue_converting()
                raise
            except Exception as e:
                if not isinstance(e, ConvertError):
                    log.exception("変換中の予期しないエラー")
                self.db.fail(episode["id"], str(e) or type(e).__name__)
                failures += 1
                if failures == MAX_FAILURES:
                    log.warning("%d 話続けて失敗したので、変換を止めます", failures)
                    return
            if self.last:
                return

    async def _convert(self, episode: sqlite3.Row) -> None:
        """1話を、入力の用意から公開まで行う。"""
        work = self.config.work_dir(episode["id"])
        work.mkdir(parents=True, exist_ok=True)
        source = await inputs.prepare_source(self.http, episode, work)
        meta = await inputs.prepare_meta(self.http, episode, work)
        self.translator.give_way()
        async with self.gpu:
            # 変換が終わったとき、フィードに日本語で載るように
            now = self.db.episode(episode["id"])
            if now and now["ja_pending"]:
                self.db.set_waiting(episode["id"], "この回のタイトルと説明を翻訳中")
                await self.translator.translate_episode(episode)
            self.db.set_waiting(episode["id"], None)
            fresh = not (work / "manifest.json").exists()
            while (code := await self._run_engine(episode, source, work, meta)) == engine.BUSY:
                self.db.set_waiting(episode["id"], "他の dub の終了待ち")
                await asyncio.sleep(engine.BUSY_RETRY)
                self.began = time.time()
        if code not in (engine.OK, engine.FALLBACK):
            reason = engine.tail(work / "dub.stderr.log")
            reason = reason or f"dub が終了コード {code} で終わりました"
            prefix = "サービス側の不具合です。" if code == engine.USAGE else ""
            raise ConvertError(prefix + reason)
        await publish.compress(work, self.config.audio_kbps)
        publish.publish(
            self.config,
            self.db,
            episode,
            work,
            fallback=code == engine.FALLBACK,
            # 途中から再開した回は、かかった時間が分からない
            seconds=time.time() - self.began if fresh else None,
        )

    async def _run_engine(self, episode: sqlite3.Row, source: Path, work: Path, meta: Path) -> int:
        show_dir = self.config.show_dir(episode["slug"])
        args = ["run", source, "--workdir", work, "--show-dir", show_dir, "--meta", meta]
        return await engine.run_dub(
            self.config.engine, args, work, lambda line: self._record_progress(episode["id"], line)
        )

    def _record_progress(self, episode_id: int, line: str) -> None:
        """エンジンの出力の1行から、いまのステージと途中経過を画面に出す。"""
        m = _LINE.match(line)
        # 飛ばしたステージは記録しない。再開した直後も、どこまで進んでいたかを表示できるように
        if not m or m[1] not in STAGES or "スキップ" in m[2]:
            return
        # 途中経過でない行(直した訳など)では、出ている途中経過を消さない
        if progress := _PROGRESS.fullmatch(m[2]):
            self.db.set_progress(episode_id, m[1], progress[1])
        elif m[2].startswith("開始"):
            self.db.set_progress(episode_id, m[1], None)
