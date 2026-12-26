"""キュー、停止と再開、起動と終了。"""

import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import time

import httpx
import psutil
import pytest
from conftest import TESTS, Service, wait_for
from dub_core.schemas import Meta
from fastapi.testclient import TestClient

from podcast_dub_server import converter, engine
from podcast_dub_server.app import create_app


@pytest.fixture
def slow_tts(monkeypatch):
    monkeypatch.setenv("FAKE_DUB_SLOW", "tts")
    monkeypatch.setenv("FAKE_DUB_DELAY", "60")


def engine_processes(parent: psutil.Process) -> list[psutil.Process]:
    """dub、ステージ(別セッション)、その子の3つがそろうまで待つ。"""
    return wait_for(lambda: parent.children(recursive=True), lambda c: len(c) >= 3)


def assert_gone(processes) -> None:
    assert psutil.wait_procs(processes, timeout=5)[1] == []


# ---- 停止と再開 ----


def test_progress_shows_step(service, origin, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_SLOW", "translate")
    monkeypatch.setenv("FAKE_DUB_DELAY", "60")
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    # 直した訳の行(「1/2」を含む)が続いても、途中経過は消えない
    log = service.work("ep-3") / "dub.stdout.log"
    wait_for(lambda: log.exists() and "訳を修正" in log.read_text(), bool)
    assert "ステージ 5/7:翻訳 見直し(語句) 20/51" in service.wait_status(lambda s: "20/51" in s)
    service.stop()


def test_stop_and_resume(service, origin, config, monkeypatch, slow_tts):
    config.keep_workdir = True
    service.add(origin.feed_url)
    service.enqueue("ep-3", "ep-1")
    service.start()
    assert service.wait_stage("ep-3", "tts")["state"] == "converting"
    status = service.wait_status(lambda s: "120/480" in s)
    assert "ステージ 6/7:読み上げ 120/480" in status and "続きから再開できます" in status
    [since] = re.findall(r'data-since="(\d+)"', status)
    assert 0 <= time.time() - int(since) < 60
    # ログは、変換が終わるのを待たずに読める
    assert "120/480" in (service.work("ep-3") / "dub.stdout.log").read_text()
    processes = engine_processes(psutil.Process())

    service.stop()
    assert_gone(processes)
    assert service.queue() == ["ep-3", "ep-1"]
    assert service.episode("ep-3")["error"] is None
    status = service.status()
    assert "前回の変換が途中です" in status and "読み上げ 120/480" in status
    assert "続きから再開" in status

    monkeypatch.setenv("FAKE_DUB_DELAY", "0")
    service.start()
    service.wait("ep-1", "done")
    assert service.state("ep-3") == "done"
    log = (service.work("ep-3") / "dub.stdout.log").read_text()
    assert "[translate] スキップ" in log and "[tts] 開始" in log


def test_stop_hint_for_other_stages(service, origin, monkeypatch, slow_tts):
    monkeypatch.setenv("FAKE_DUB_SLOW", "translate")
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_stage("ep-3", "translate")
    assert "この工程は最初からになります" in service.status()


def test_inputs_do_not_change_between_stop_and_resume(
    service, client, origin, config, monkeypatch, slow_tts
):
    config.keep_workdir = True
    slug = service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_stage("ep-3", "tts")
    service.stop()
    work = service.work("ep-3")
    before = {n: (work / n).read_bytes() for n in ("source.mp3", "meta.json", "transcript.txt")}

    # 番組側が説明文を直し、音声の中身(差し込み広告)と文字起こしも変わった
    origin.put("/feed.xml", origin.feed_xml.replace("Hello <b>Jane</b>", "Edited"), ETag='"v2"')
    origin.put("/audio/3.mp3?x=1&y=2", b"another ad")
    origin.put("/t/3.vtt", "WEBVTT\n\n00:00.000 --> 00:01.000\nEdited\n")
    client.post(f"/channels/{slug}/refresh")
    assert "Edited" in service.episode("ep-3")["description"]

    monkeypatch.setenv("FAKE_DUB_DELAY", "0")
    service.start()
    service.wait("ep-3", "done")
    assert {n: (work / n).read_bytes() for n in before} == before
    assert "Edited" not in Meta.load(work / "meta.json").show_notes
    assert "[asr] スキップ" in (work / "dub.stdout.log").read_text()


def test_sigterm_ignored(service, origin, monkeypatch, slow_tts):
    monkeypatch.setenv("FAKE_DUB_IGNORE_TERM", "1")
    monkeypatch.setattr(engine, "STOP_TIMEOUT", 0.5)
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_stage("ep-3", "tts")
    processes = engine_processes(psutil.Process())
    service.client.post("/queue/stop")
    service.client.post("/queue/stop")  # 待つ間にもう一度押しても、強制終了が抜けない
    assert "停止しています" in service.status()
    service.wait("ep-3", "queued")
    assert_gone(processes)


def test_stop_during_download(service, origin, config):
    # 応答を返さないサーバー
    with socket.create_server(("127.0.0.1", 0)) as silent:
        service.add(origin.feed_url)
        url = f"http://127.0.0.1:{silent.getsockname()[1]}/a.mp3"
        service.sql("UPDATE episodes SET audio_url = ? WHERE guid = 'ep-3'", url)
        service.enqueue("ep-3")
        service.start()
        service.wait("ep-3", "converting")
        assert "音声を取得中" in service.status()
        service.stop()
        assert service.queue() == ["ep-3"]


# ---- 終了コード ----


def test_stop_is_not_confused_with_failure(service, origin, monkeypatch, slow_tts):
    """どちらも終了コード 1 だが、停止はキューに戻り、失敗は failed になる。"""
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_stage("ep-3", "tts")
    service.stop()
    assert service.state("ep-3") == "queued"

    monkeypatch.setenv("FAKE_DUB_DELAY", "0")
    monkeypatch.setenv("FAKE_DUB_EXIT", "1")
    service.act("ep-3", "delete-work")
    service.start()
    e = service.wait("ep-3", "failed", "done")
    assert e["state"] == "failed" and "translate が失敗しました" in e["error"]


def test_dub_killed_from_outside_is_a_failure(service, origin, slow_tts):
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_stage("ep-3", "tts")
    dub, *stages = engine_processes(psutil.Process())
    dub.terminate()
    assert "中断しました" in service.wait("ep-3", "failed", "queued")["error"]
    assert_gone([dub, *stages])


def test_busy_is_retried(service, origin, monkeypatch):
    monkeypatch.setattr(engine, "BUSY_RETRY", 0.2)
    monkeypatch.setenv("FAKE_DUB_EXIT", "3")
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_status(lambda s: "他の dub の終了待ち" in s)
    assert service.state("ep-3") == "converting"
    monkeypatch.setenv("FAKE_DUB_EXIT", "0")
    assert service.wait("ep-3", "done", "failed")["state"] == "done"


def test_stop_while_waiting_for_other_dub(service, origin, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_EXIT", "3")
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_status(lambda s: "他の dub の終了待ち" in s)
    service.stop()
    assert service.queue() == ["ep-3"]
    assert service.episode("ep-3")["error"] is None


def test_usage_error_is_a_failure(service, origin, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_EXIT", "64")
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    assert "サービス側の不具合" in service.wait("ep-3", "failed")["error"]


# ---- キューの動作 ----


def test_queue_stops_when_empty(service, origin):
    service.add(origin.feed_url)
    service.convert("ep-3")
    service.enqueue("ep-1")
    assert "変換開始" in service.status()
    time.sleep(0.5)
    assert service.state("ep-1") == "queued"


def test_stop_after_this_episode(service, origin, monkeypatch):
    third = f"{origin.url}/audio/2.mp3"
    monkeypatch.setenv("FAKE_DUB_SLOW", "tts")
    monkeypatch.setenv("FAKE_DUB_DELAY", "2")
    service.add(origin.feed_url)
    service.client.post("/queue/finish")  # 変換していなければ、何も起きない
    service.enqueue("ep-3", "ep-1", third)
    service.start()
    service.wait_stage("ep-3", "tts")
    assert "この回で止める" in service.status()
    service.client.post("/queue/finish")
    assert "この回が終わったら止めます" in service.status()
    service.wait("ep-3", "done")
    status = service.wait_status(lambda s: "変換開始" in s)
    assert "この回が終わったら" not in status
    assert service.queue() == ["ep-1", third]

    # 次に始めたときは、また続けて変換する。頼んだ後に取り消しても同じ
    service.start()
    service.wait_stage("ep-1", "tts")
    assert "この回で止める" in service.status()
    service.client.post("/queue/finish")
    service.client.post("/queue/continue")
    monkeypatch.setenv("FAKE_DUB_DELAY", "0")
    service.wait(third, "done")
    assert service.state("ep-1") == "done"


def test_two_failures_in_a_row_stop_the_queue(service, origin, monkeypatch):
    third = f"{origin.url}/audio/2.mp3"
    monkeypatch.setenv("FAKE_DUB_EXIT", "1")
    service.add(origin.feed_url)
    service.enqueue("ep-3", "ep-1", third)
    service.start()
    service.wait("ep-1", "failed")
    service.wait_status(lambda s: "変換開始" in s)
    assert service.state("ep-3") == "failed"
    assert service.queue() == [third]
    assert "失敗 2 件" in service.status()


def test_one_failure_does_not_stop_the_queue(service, origin):
    del origin.files["/audio/1.mp3"]
    service.add(origin.feed_url)
    service.enqueue("ep-1", "ep-3")
    service.start()
    service.wait("ep-3", "done")
    assert "元の音声を取得できません" in service.episode("ep-1")["error"]


def test_order_cancel_and_retry(service, client, origin):
    second = f"{origin.url}/audio/2.mp3"
    service.add(origin.feed_url)
    service.enqueue("ep-3", second, "ep-1")
    service.enqueue("ep-3")  # 2回押しても順番は変わらない
    assert service.queue() == ["ep-3", second, "ep-1"]
    service.act("ep-1", "top")
    assert service.queue() == ["ep-1", "ep-3", second]
    service.act("ep-3", "cancel")
    assert service.queue() == ["ep-1", second]
    assert service.state("ep-3") == "none"
    page = client.get("/queue").text
    assert page.index("Oldest") < page.index("Middle")
    assert "約 13〜20 分" in page  # 10:05 の 1.3〜2 倍
    assert "2 件・全部の変換に約 26〜40 分" in page
    service.act("ep-3", "convert")  # 1:02:03 を足す
    assert "3 件・全部の変換に約 1.8〜2.7 時間" in client.get("/queue").text
    with sqlite3.connect(service.config.data_dir / "app.db") as con:
        con.execute("UPDATE episodes SET duration = NULL")  # 長さを載せない番組
    assert "3 件</p>" in client.get("/queue").text


def test_failed_episode_goes_to_the_tail(service, origin, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_EXIT", "1")
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait("ep-3", "failed")
    service.wait_status(lambda s: "変換を始めています" not in s)
    service.enqueue("ep-1", "ep-3")
    assert service.queue() == ["ep-1", "ep-3"]


# ---- 画面の部分更新 ----


def test_status_polling(service, client, origin):
    service.add(origin.feed_url)
    r = client.get("/status")
    rev = r.text.split("rev=")[1].split('"')[0]
    # 変わっていなければ、画面を差し替えない
    assert client.get(f"/status?rev={rev}").status_code == 204
    service.enqueue("ep-3")
    r = client.get(f"/status?rev={rev}")
    assert r.status_code == 200 and r.headers["HX-Trigger"] == "queue-changed"
    row = client.get(f"/episodes/{service.episode('ep-3')['id']}").text
    assert "queue-changed" in row and "変換待ち" in row


# ---- 起動と終了 ----


def test_shutdown_during_conversion(config, origin, monkeypatch, slow_tts):
    with TestClient(create_app(config)) as c:
        s = Service(c, config)
        s.add(origin.feed_url)
        s.enqueue("ep-3", "ep-1")
        s.start()
        s.wait_stage("ep-3", "tts")
        processes = engine_processes(psutil.Process())
    assert_gone(processes)
    assert s.queue() == ["ep-3", "ep-1"]

    monkeypatch.setenv("FAKE_DUB_DELAY", "0")
    with TestClient(create_app(config)) as c:
        s = Service(c, config)
        time.sleep(0.3)
        assert s.queue() == ["ep-3", "ep-1"]  # 自動では始まらない
        assert "続きから再開" in s.status()
        s.start()
        s.wait("ep-1", "done")


def test_recover_removes_partial_files_only(config, origin):
    with TestClient(create_app(config)) as c:
        s = Service(c, config)
        s.add(origin.feed_url)
        s.enqueue("ep-1")
    # 変換中に電源が落ちた跡
    s.sql("UPDATE episodes SET state = 'converting' WHERE guid = 'ep-3'")
    work = s.work("ep-3")
    work.mkdir(parents=True)
    (work / "source.mp3.part").write_bytes(b"half")
    (work / "asr.json").write_text("{}")
    with TestClient(create_app(config)):
        assert s.queue() == ["ep-3", "ep-1"]
        assert os.listdir(work) == ["asr.json"]


def test_recover_keeps_workdir_kept_on_purpose(config, origin):
    config.keep_workdir = True
    with TestClient(create_app(config)) as c:
        s = Service(c, config)
        s.add(origin.feed_url)
        s.convert("ep-3")
    config.keep_workdir = False
    with TestClient(create_app(config)):
        assert (s.work("ep-3") / "meta.json").exists()


class Server:
    """別プロセスで動かす本物のサーバー。"""

    def __init__(self, config, tmp_path):
        with socket.create_server(("127.0.0.1", 0)) as s:
            self.port = s.getsockname()[1]
        self.config = config
        self.path = tmp_path / "config.toml"
        command = ", ".join(f'"{x}"' for x in config.engine.command)
        self.path.write_text(
            f'base_url = "{config.base_url}"\nport = {self.port}\n'
            f'data_dir = "{config.data_dir}"\n[engine]\ncommand = [{command}]\n'
        )
        self.processes: list[subprocess.Popen] = []

    def start(self, *command: str, **env: str) -> Service:
        command = command or ("-m", "podcast_dub_server")
        self.process = subprocess.Popen(
            [sys.executable, *command, "--config", str(self.path)], env=os.environ | env
        )
        self.processes.append(self.process)
        client = httpx.Client(base_url=f"http://127.0.0.1:{self.port}")

        def up():
            try:
                return client.get("/status").status_code == 200
            except httpx.TransportError:
                return False

        wait_for(up, bool)
        return Service(client, self.config)


@pytest.fixture
def server(config, tmp_path):
    s = Server(config, tmp_path)
    yield s
    for p in s.processes:
        if p.poll() is None:
            p.terminate()
        p.wait(20)


def test_sigkill_and_restart(server, origin, monkeypatch, slow_tts):
    s = server.start()
    slug = s.add(origin.feed_url)
    s.enqueue("ep-3", "ep-1")
    s.start()
    s.wait_stage("ep-3", "tts")
    processes = engine_processes(psutil.Process(server.process.pid))
    # 電源断と同じく、サーバーも変換のプロセスも突然消える
    for p in [psutil.Process(server.process.pid), *processes]:
        p.kill()
    server.process.wait()
    assert s.state("ep-3") == "converting"

    monkeypatch.setenv("FAKE_DUB_DELAY", "0")
    s = server.start()
    assert s.queue() == ["ep-3", "ep-1"]
    status = s.status()
    assert "前回の変換が途中です" in status and "読み上げ 120/480" in status
    time.sleep(0.3)
    assert s.queue() == ["ep-3", "ep-1"]
    s.start()
    s.wait("ep-1", "done")
    assert len(s.feed_guids(slug)) == 2


def test_sigterm_exits_cleanly(server, origin, slow_tts):
    s = server.start()
    s.add(origin.feed_url)
    s.enqueue("ep-3")
    s.start()
    s.wait_stage("ep-3", "tts")
    processes = engine_processes(psutil.Process(server.process.pid))
    server.process.send_signal(signal.SIGTERM)
    server.process.wait(20)
    assert_gone(processes)
    assert s.queue() == ["ep-3"]


@pytest.mark.parametrize("crash_at", ["copy", "rename", "db"])
def test_crash_while_finishing(server, origin, crash_at):
    s = server.start(str(TESTS / "crashing_server.py"), CRASH_AT=crash_at)
    slug = s.add(origin.feed_url)
    s.enqueue("ep-3")
    s.start()
    assert server.process.wait(20) == 137
    assert s.work("ep-3").exists()

    s = server.start()
    if crash_at == "db":  # もう変換済みになっている
        assert s.state("ep-3") == "done"
    else:
        assert s.feed_guids() == []
        assert s.queue() == ["ep-3"]
        s.start()
        s.wait("ep-3", "done")
    assert s.feed_guids() == s.feed_guids(slug) == [f"{slug}:ep-3-ja"]
    e = s.episode("ep-3")
    media = s.config.media_dir / slug
    assert {p.name for p in media.iterdir()} == {
        f"{e['id']}{x}" for x in (".json", ".m4a", ".srt", ".records.tar.gz")
    }
    assert (media / f"{e['id']}.m4a").stat().st_size == e["ja_bytes"]
    wait_for(lambda: s.work("ep-3").exists(), lambda x: not x)


def test_records_are_kept_after_conversion(service, origin):
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    work = service.work("ep-3")
    (work / "logs").mkdir(parents=True)
    (work / "logs" / "tts.log").write_text("読み上げのログ")
    (work / "logs" / "llama-server.log").write_text("大きいログ")
    (work / "qc.json").write_text("{}")
    service.start()
    service.wait("ep-3", "done")
    wait_for(work.exists, lambda x: not x)
    path = next(service.config.media_dir.glob("*/*.records.tar.gz"))
    with tarfile.open(path) as tar:
        names = set(tar.getnames())
        assert tar.extractfile("logs/tts.log").read().decode() == "読み上げのログ"
    assert {"meta.json", "manifest.json", "transcript.json", "qc.json", "dub.stdout.log"} <= names
    assert not {n for n in names if "llama" in n or n.endswith((".mp3", ".m4a"))}


def test_conversion_succeeds_without_records(service, origin, monkeypatch):
    def full(*_):
        raise OSError("空きがありません")

    monkeypatch.setattr(converter, "_save_records", full)
    service.add(origin.feed_url)
    service.convert("ep-3")
    assert service.state("ep-3") == "done"


def test_estimate_from_recent_conversions(service, client, origin):
    service.add(origin.feed_url)
    service.convert("ep-3")
    [row] = service.sql("SELECT * FROM episodes WHERE guid = 'ep-3'")
    assert 0 < row["convert_seconds"] < 60
    with sqlite3.connect(service.config.data_dir / "app.db") as con:
        con.execute("UPDATE episodes SET convert_seconds = duration * 0.9 WHERE guid = 'ep-3'")
    service.enqueue("ep-1")
    assert "約 9 分" in client.get("/queue").text  # 10:05 の 0.9 倍


def test_resumed_conversion_is_not_timed(service, monkeypatch, origin):
    monkeypatch.setenv("FAKE_DUB_DELAY", "30")
    monkeypatch.setenv("FAKE_DUB_SLOW", "tts")
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_status(lambda s: "120/480" in s)
    service.stop()
    service.wait("ep-3", "queued")
    monkeypatch.setenv("FAKE_DUB_DELAY", "0")
    service.start()
    assert service.wait("ep-3", "done")["convert_seconds"] is None
