"""変換ワーカー。キューの回を上から1本ずつ、エンジン `dub` のサブプロセスで変換する。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psutil
from dub_core.schemas import Meta, Transcript

from .config import Config
from .db import Database

log = logging.getLogger(__name__)

AUDIO_SUFFIXES = {".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wav", ".flac"}
OUTPUTS = {"transcript.json": ".json", "ja.srt": ".srt", "ja.mp3": ".mp3"}
PART = ".part"  # 書きかけのファイル。起動時に消す
KEEP = ".keep"  # keep_workdir で残した印。無ければ、変換済みの回の作業ディレクトリは消し残し

OK, FALLBACK, BUSY, USAGE = 0, 2, 3, 64  # dub の終了コード
STOP_TIMEOUT = 60.0  # SIGTERM を送ってから、強制終了するまでの秒数
BUSY_RETRY = 30.0  # ほかの dub が GPU を使っているときに、再試行するまでの秒数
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
_LINE = re.compile(r"\[(\w+)\] (.*)")
_COUNT = re.compile(r"\d+/\d+")


class ConvertError(Exception):
    """利用者にそのまま見せる、変換の失敗の理由。"""


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace_durably(tmp: Path, dst: Path) -> None:
    """中身をディスクに書き出してから名前を確定する。電源が切れても、空のファイルが残らない。"""
    _fsync(tmp)
    os.replace(tmp, dst)
    _fsync(dst.parent)


def _tail(path: Path, lines: int = 15) -> str:
    return "\n".join(path.read_text("utf-8", errors="replace").splitlines()[-lines:])


class Converter:
    def __init__(self, config: Config, db: Database, http: httpx.AsyncClient):
        self.config = config
        self.db = db
        self.http = http
        self._task: asyncio.Task | None = None
        self._stop_requested = False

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
            if work.exists() and not (work / KEEP).exists():
                shutil.rmtree(work, ignore_errors=True)

    def start(self) -> None:
        if not self.running:
            self._stop_requested = False
            self._task = asyncio.create_task(self._run())

    def request_stop(self) -> None:
        """停止を頼む。変換中の回は、`dub` が終わりしだいキューの先頭に戻る。"""
        # 2回目の取り消しは、dub の終了を待っている所に割り込んでしまうので送らない
        if self.running and not self._stop_requested:
            self._stop_requested = True
            self._task.cancel()

    async def shutdown(self) -> None:
        """停止を頼み、終わるまで待つ。"""
        self.request_stop()
        if self._task:
            await asyncio.wait([self._task])

    async def _run(self) -> None:
        failures = 0
        while episode := self.db.take_next():
            log.info("変換開始: %s", episode["title"])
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

    async def _convert(self, episode: sqlite3.Row) -> None:
        work = self.config.work_dir(episode["id"])
        work.mkdir(parents=True, exist_ok=True)
        source = await self._prepare_source(episode, work)
        meta = await self._prepare_meta(episode, work)
        while (code := await self._run_engine(episode, source, work, meta)) == BUSY:
            self.db.set_waiting(episode["id"], "他の dub の終了待ち")
            await asyncio.sleep(BUSY_RETRY)
        if code not in (OK, FALLBACK):
            reason = _tail(work / "dub.stderr.log") or f"dub が終了コード {code} で終わりました"
            raise ConvertError(f"サービス側の不具合です。{reason}" if code == USAGE else reason)
        self._publish(episode, work, fallback=code == FALLBACK)

    # ---- 入力。最初の変換開始時に作り、変換が終わるまで作り直さない ----
    # 中身が変わると、エンジンが途中から再開できず、終わったステージもやり直しになるため

    async def _prepare_source(self, episode: sqlite3.Row, work: Path) -> Path:
        for p in work.glob("source.*"):
            if p.suffix != PART:
                return p
        url = episode["audio_url"]
        suffix = Path(urlsplit(url).path).suffix.lower()
        source = work / f"source{suffix if suffix in AUDIO_SUFFIXES else '.mp3'}"
        tmp = source.with_name(source.name + PART)
        try:
            async with self.http.stream("GET", url) as r:
                r.raise_for_status()
                with tmp.open("wb") as f:
                    async for chunk in r.aiter_bytes(1 << 20):
                        f.write(chunk)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise ConvertError(f"元の音声を取得できません: {e or type(e).__name__}") from e
        replace_durably(tmp, source)
        return source

    async def _prepare_meta(self, episode: sqlite3.Row, work: Path) -> Path:
        path = work / "meta.json"
        if not path.exists():
            meta = Meta(
                show=episode["channel_title"],
                title=episode["title"],
                show_notes=episode["description"],
                transcript_path=await self._fetch_transcript(episode["transcript_url"], work),
            )
            meta.save(path)
        return path

    async def _fetch_transcript(self, url: str | None, work: Path) -> str | None:
        """公式の文字起こしを保存し、meta.json からの相対パスを返す。無くても変換はできる。"""
        if not url:
            return None
        try:
            r = await self.http.get(url)
            r.raise_for_status()
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            log.warning("文字起こしを取得できません。無しで続けます: %s (%r)", url, e)
            return None
        text = r.text.lstrip("\ufeff")
        # エンジンは、JSON だけを拡張子で、VTT・SRT・TXT は中身で見分ける
        name = "transcript.txt"
        if text.lstrip().startswith(("{", "[{")):
            try:
                doc = json.loads(text)
            except ValueError:
                doc = None
            segments = doc.get("segments") if isinstance(doc, dict) else doc
            if not isinstance(segments, list) or not all(isinstance(s, dict) for s in segments):
                log.warning("文字起こしの JSON を読めません。無しで続けます: %s", url)
                return None
            name = "transcript.json"
        elif not text.strip() or text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
            log.warning("文字起こしではない内容が返りました。無しで続けます: %s", url)
            return None
        tmp = work / (name + PART)
        tmp.write_text(text, encoding="utf-8")
        replace_durably(tmp, work / name)
        return name

    # ---- 実行 ----

    async def _run_engine(self, episode: sqlite3.Row, source: Path, work: Path, meta: Path) -> int:
        show_dir = self.config.show_dir(episode["slug"])
        cmd = [*self.config.engine.command, "run", str(source), "--workdir", str(work)]
        cmd += ["--show-dir", str(show_dir), "--meta", str(meta)]
        if self.config.engine.config:
            cmd += ["--config", str(self.config.engine.config)]
        with (
            # 変換中でもログを読めるよう、1行ごとに書き出す
            (work / "dub.stdout.log").open("wb", buffering=0) as out,
            (work / "dub.stderr.log").open("wb") as err,
        ):
            # 別セッションにして、開発中の Ctrl-C が dub に直接届かないようにする
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=err,
                start_new_session=True,
                limit=1 << 20,
            )
            try:
                async for line in proc.stdout:
                    out.write(line)
                    self._record_progress(episode["id"], line.decode("utf-8", "replace"))
                return await proc.wait()
            except BaseException:
                # 停止の要求でも、こちらの不具合でも、dub を動かしたままにしない
                await self._terminate(proc)
                raise

    def _record_progress(self, episode_id: int, line: str) -> None:
        m = _LINE.match(line)
        # 飛ばしたステージは記録しない。再開した直後も、どこまで進んでいたかを表示できるように
        if m and m[1] in STAGES and "スキップ" not in m[2]:
            count = _COUNT.search(m[2])
            self.db.set_progress(episode_id, m[1], count and count[0])

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        # SIGTERM を dub 本体に1回だけ。dub が自分でステージを子孫ごと止め、VRAM を空ける
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            # 標準出力も読み捨てる。パイプが詰まって dub が終われなくなるのを防ぐ
            await asyncio.wait_for(proc.communicate(), STOP_TIMEOUT)
        except TimeoutError:
            # dub だけを kill すると、別セッションのステージが VRAM を握ったまま残る。先に列挙する
            log.warning("dub が SIGTERM で終わらないので、子孫ごと強制終了します")
            with contextlib.suppress(psutil.NoSuchProcess):
                parent = psutil.Process(proc.pid)
                for p in [*parent.children(recursive=True), parent]:
                    with contextlib.suppress(psutil.NoSuchProcess):
                        p.kill()
            await proc.wait()

    # ---- 完了 ----

    def _publish(self, episode: sqlite3.Row, work: Path, fallback: bool) -> None:
        """出力を配信用の場所に移し、フィードに載せる。何度行っても結果は同じ。

        途中で停止の要求が割り込まないよう、await を挟まずに最後まで行う。
        """
        try:
            duration = Transcript.load(work / "transcript.json").duration
            dst = self.config.media_dir / episode["slug"]
            dst.mkdir(parents=True, exist_ok=True)
            for name, suffix in OUTPUTS.items():
                path = dst / f"{episode['id']}{suffix}"
                tmp = path.with_name(path.name + PART)
                shutil.copyfile(work / name, tmp)
                replace_durably(tmp, path)
        except (OSError, ValueError) as e:
            raise ConvertError(f"変換の出力を取り込めません: {e}") from e
        size = (dst / f"{episode['id']}.mp3").stat().st_size
        if self.config.keep_workdir:
            (work / KEEP).touch()
        self.db.finish(episode["id"], fallback=fallback, duration=duration, size=size)
        if not self.config.keep_workdir:
            shutil.rmtree(work, ignore_errors=True)
