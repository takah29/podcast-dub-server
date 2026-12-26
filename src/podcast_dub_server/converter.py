"""変換ワーカー。キューの回を上から1本ずつ、エンジン `dub` のサブプロセスで変換する。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import tarfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dub_core.schemas import Meta, Transcript

from . import engine
from .config import Config
from .db import Database
from .translator import Translator

log = logging.getLogger(__name__)

AUDIO_SUFFIXES = {".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wav", ".flac"}
OUTPUTS = {"transcript.json": ".json", "ja.srt": ".srt", "ja.m4a": ".m4a"}
RECORDS = ".records.tar.gz"  # 変換の途中のテキスト。あとから原因を調べるために残す
PART = ".part"  # 書きかけのファイル。起動時に消す
KEEP = ".keep"  # keep_workdir で残した印。無ければ、変換済みの回の作業ディレクトリは消し残し

# 配信用の圧縮。ビットレートは設定の audio_kbps。
# 可変ビットレートの mp3 は、再生位置を変えたときに、ブラウザーで何秒もずれるので使わない。
# faststart は、全部を取得しなくても再生を始められるようにする
AAC = ["-c:a", "aac", "-movflags", "+faststart", "-f", "ipod"]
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
_PROGRESS = re.compile(r"((?:.* )?\d+/\d+) (?:発話|件|文|区間)")  # 「見直し(語句) 20/51 件」など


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


def _save_records(work: Path, dst: Path) -> None:
    """変換の途中のテキスト(聞き取り、訳、読み上げの検査、ログ)を、1つに圧縮して残す。"""
    files = [p for p in work.iterdir() if p.suffix in (".json", ".log", ".txt")]
    # llama-server のログは大きく、調べる役に立たない
    files += [p for p in work.glob("logs/*.log") if not p.name.startswith("llama-server")]
    tmp = dst.with_name(dst.name + PART)
    with tarfile.open(tmp, "w:gz") as tar:
        for p in sorted(files):
            tar.add(p, p.relative_to(work))
    replace_durably(tmp, dst)


class Converter:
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
            if work.exists() and not (work / KEEP).exists():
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
        work = self.config.work_dir(episode["id"])
        work.mkdir(parents=True, exist_ok=True)
        source = await self._prepare_source(episode, work)
        meta = await self._prepare_meta(episode, work)
        self.translator.give_way()
        async with self.gpu:
            # 変換が終わったとき、フィードに日本語で載るように
            if self.db.episode(episode["id"])["ja_pending"]:
                self.db.set_waiting(episode["id"], "この回のタイトルと説明を翻訳中")
                await self.translator.translate_episode(episode)
            self.db.set_waiting(episode["id"], None)
            fresh = not (work / "manifest.json").exists()
            while (code := await self._run_engine(episode, source, work, meta)) == engine.BUSY:
                self.db.set_waiting(episode["id"], "他の dub の終了待ち")
                await asyncio.sleep(engine.BUSY_RETRY)
                self.began = time.time()
        if code not in (engine.OK, engine.FALLBACK):
            reason = (
                engine.tail(work / "dub.stderr.log") or f"dub が終了コード {code} で終わりました"
            )
            raise ConvertError(
                f"サービス側の不具合です。{reason}" if code == engine.USAGE else reason
            )
        await self._compress(work)
        # 途中から再開した回は、かかった時間が分からない
        seconds = time.time() - self.began if fresh else None
        self._publish(episode, work, code == engine.FALLBACK, seconds)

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
        return await engine.run_dub(
            cmd, work, lambda line: self._record_progress(episode["id"], line)
        )

    def _record_progress(self, episode_id: int, line: str) -> None:
        m = _LINE.match(line)
        # 飛ばしたステージは記録しない。再開した直後も、どこまで進んでいたかを表示できるように
        if not m or m[1] not in STAGES or "スキップ" in m[2]:
            return
        # 途中経過でない行(直した訳など)では、出ている途中経過を消さない
        if progress := _PROGRESS.fullmatch(m[2]):
            self.db.set_progress(episode_id, m[1], progress[1])
        elif m[2].startswith("開始"):
            self.db.set_progress(episode_id, m[1], None)

    # ---- 完了 ----

    async def _compress(self, work: Path) -> None:
        """配信用に、小さい m4a を作る。"""
        tmp = work / f"ja.m4a{PART}"
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(work / "ja.mp3")]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                *AAC,
                "-b:a",
                f"{self.config.audio_kbps}k",
                str(tmp),
                stdin=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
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

    def _publish(
        self, episode: sqlite3.Row, work: Path, fallback: bool, seconds: float | None
    ) -> None:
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
        try:
            _save_records(work, dst / f"{episode['id']}{RECORDS}")
        except OSError as e:  # 記録が無くても聞けるので、失敗にはしない
            log.warning("変換の記録を残せません: %s", e)
        size = (dst / f"{episode['id']}.m4a").stat().st_size
        if self.config.keep_workdir:
            (work / KEEP).touch()
        self.db.finish(
            episode["id"], fallback=fallback, duration=duration, size=size, seconds=seconds
        )
        if not self.config.keep_workdir:
            shutil.rmtree(work, ignore_errors=True)
