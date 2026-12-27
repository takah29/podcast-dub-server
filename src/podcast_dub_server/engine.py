"""エンジン `dub` のサブプロセスの起動と停止。変換と、番組情報の翻訳で共用する。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Sequence
from pathlib import Path

import psutil

from .config import Engine

log = logging.getLogger(__name__)

OK, FALLBACK, BUSY, USAGE = 0, 2, 3, 64  # dub の終了コード
STOP_TIMEOUT = 60.0  # SIGTERM を送ってから、強制終了するまでの秒数
BUSY_RETRY = 30.0  # ほかの dub が GPU を使っているときに、再試行するまでの秒数


class ConvertError(Exception):
    """利用者にそのまま見せる、変換の失敗の理由。"""


async def run_dub(
    config: Engine, args: Sequence[str | Path], logs: Path, on_line: Callable[[str], None]
) -> int:
    """`dub` を最後まで動かし、終了コードを返す。取り消されたら、止めてから戻る。"""
    options = ["--config", config.config] if config.config else []
    with (
        # 動いている間もログを読めるよう、1行ごとに書き出す
        (logs / "dub.stdout.log").open("wb", buffering=0) as out,
        (logs / "dub.stderr.log").open("wb") as err,
    ):
        # 別セッションにして、開発中の Ctrl-C が dub に直接届かないようにする
        proc = await asyncio.create_subprocess_exec(
            *config.command,
            *args,
            *options,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=err,
            start_new_session=True,
            limit=1 << 20,
        )
        assert proc.stdout
        try:
            async for line in proc.stdout:
                out.write(line)
                on_line(line.decode("utf-8", "replace"))
            return await proc.wait()
        except BaseException:
            # 停止の要求でも、こちらの不具合でも、dub を動かしたままにしない
            await _terminate(proc)
            raise


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """dub を止める。終わらなければ、子孫ごと強制終了する。"""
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


def tail(path: Path, lines: int = 15) -> str:
    """ログの最後の数行。"""
    return "\n".join(path.read_text("utf-8", errors="replace").splitlines()[-lines:])
