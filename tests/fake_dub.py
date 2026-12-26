"""GPU もモデルも使わない、偽の `dub`。`engine.command` で差し替えて使う。

本物と同じ約束事を守る: 引数、進捗の行、出力ファイル、終了コード。入力が前回と同じなら、終わった
ステージを飛ばす。各ステージは別セッションの子プロセス(とその子)で動き、SIGTERM を受けると
子孫を止めてからコード 1 で終わる。

環境変数:
  FAKE_DUB_EXIT         終了コード 0 / 1 / 2 / 3 / 64(既定 0)
  FAKE_DUB_DELAY        1ステージの秒数(既定 0)
  FAKE_DUB_SLOW         FAKE_DUB_DELAY を効かせるステージ(既定は全部)
  FAKE_DUB_IGNORE_TERM  1 なら SIGTERM を無視する
  FAKE_DUB_TEXT_EXIT    translate-text の終了コード(既定 0)
  FAKE_DUB_TEXT_DELAY   translate-text の1件の秒数(既定 0)
  FAKE_DUB_LOCK         同時に1本だけ動くためのロックファイル。取れなければコード 3
"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from dub_core.schemas import Chapter, Manifest, Meta, Point, Texts, Transcript, TranscriptItem

STAGES = ("prepare", "asr", "diarize", "refs", "translate", "tts", "assemble")
JA_MP3 = Path(__file__).parent / "data" / "ja.mp3"
JA_DURATION = 30.0


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(64, f"dub: {message}\n")


def run_stage(name: str) -> None:
    print(f"[{name}] 開始 (adapter: fake)")
    if name == "tts":
        print("[tts] 120/480 文")
    if name == "translate":
        print("[translate] 見直し(語句) 20/51 件")
        print("[translate] 訳を修正: u0001 1/2 の訳が違う")
    slow = os.environ.get("FAKE_DUB_SLOW", name) == name
    delay = os.environ.get("FAKE_DUB_DELAY", "0") if slow else "0"
    if float(delay):
        proc = subprocess.Popen(
            ["sh", "-c", f"sleep {delay} & wait"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            proc.wait()
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            proc.wait()
    print(f"[{name}] 完了 0.0s, ピークVRAM 0MB")


def translate_text(src: Path, dst: Path) -> int:
    if code := int(os.environ.get("FAKE_DUB_TEXT_EXIT", "0")):
        print("dub: fake text failure", file=sys.stderr)
        return code
    doc, done = Texts.load(src), Texts(items=[])
    for item in doc.items:
        time.sleep(float(os.environ.get("FAKE_DUB_TEXT_DELAY", "0")))
        done.items.append(item.model_copy(update={"texts": [t and f"訳:{t}" for t in item.texts]}))
        done.save(dst)  # 1件ごとに書き出す
        print(f"[translate] {len(done.items)}/{len(doc.items)} 件")
    return 0


def main() -> int:
    ap = Parser(prog="dub")
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=Parser)
    run = sub.add_parser("run")
    run.add_argument("audio", type=Path)
    run.add_argument("--workdir", type=Path, required=True)
    run.add_argument("--show-dir", type=Path)
    run.add_argument("--meta", type=Path)
    run.add_argument("--config", type=Path)
    text = sub.add_parser("translate-text")
    text.add_argument("input", type=Path)
    text.add_argument("output", type=Path)
    text.add_argument("--config", type=Path)
    a = ap.parse_args()

    def on_term(*_):
        raise KeyboardInterrupt

    ignore = os.environ.get("FAKE_DUB_IGNORE_TERM") == "1"
    signal.signal(signal.SIGTERM, signal.SIG_IGN if ignore else on_term)
    sys.stdout.reconfigure(line_buffering=True)
    code = int(os.environ.get("FAKE_DUB_EXIT", "0"))
    lock = open(os.environ.get("FAKE_DUB_LOCK", os.devnull), "a")  # noqa: SIM115
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        code = 3
    if code == 3:
        print("dub: 別の dub が実行中です (pid 1)", file=sys.stderr)
        return code
    if a.cmd == "translate-text":
        return translate_text(a.input, a.output)
    if code == 64:
        ap.error("fake usage error")

    meta = Meta.load(a.meta) if a.meta else Meta()
    if meta.transcript_path and not (a.meta.parent / meta.transcript_path).is_file():
        print("dub: 文字起こしがありません", file=sys.stderr)
        return 1
    if not a.audio.is_file():
        print(f"dub: 音声ファイルがありません: {a.audio}", file=sys.stderr)
        return 1
    a.show_dir.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(
        engine_version="fake", config_hash="", source=str(a.audio.resolve()), source_sha256=""
    )
    # 入力が変わったら、終わったステージもやり直す
    inputs = hashlib.sha256(a.audio.read_bytes() + a.meta.read_bytes()).hexdigest()
    state_path = a.workdir / "fake_state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    finished = state.get("finished", []) if state.get("inputs") == inputs else []
    try:
        for name in STAGES:
            if name in finished:
                print(f"[{name}] スキップ(出力済み)")
                continue
            run_stage(name)
            finished.append(name)
            state_path.write_text(json.dumps({"inputs": inputs, "finished": finished}))
            if code == 1 and name == "translate":
                print("Traceback: fake failure\ndub: translate が失敗しました", file=sys.stderr)
                manifest.status = "failed"
                manifest.save(a.workdir / "manifest.json")
                return code
    except KeyboardInterrupt:
        manifest.status = "failed"
        manifest.save(a.workdir / "manifest.json")
        print("dub: 中断しました(再実行すると続きから再開します)", file=sys.stderr)
        return 1

    shutil.copyfile(JA_MP3, a.workdir / "ja.mp3")
    item = TranscriptItem(
        id="u1",
        speaker="S1",
        start=0,
        end=30,
        ja_start=0,
        ja_end=30,
        en="Hello.",
        ja="こんにちは。",
    )
    Transcript(
        engine_version="fake",
        title=meta.title,
        duration=JA_DURATION,
        items=[item],
        points=[Point(text="あいさつの話。", ids=["u1"])],
        chapters=[Chapter(id="u1", title="はじめのあいさつ")],
    ).save(a.workdir / "transcript.json")
    (a.workdir / "ja.srt").write_text(
        "1\n00:00:00,000 --> 00:00:30,000\nこんにちは。\n", encoding="utf-8"
    )
    manifest.status = "done_with_fallback" if code == 2 else "done"
    manifest.save(a.workdir / "manifest.json")
    return code


if __name__ == "__main__":
    sys.exit(main())
