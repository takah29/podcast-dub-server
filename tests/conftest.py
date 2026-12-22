"""偽のエンジンと、手元の HTTP サーバーが出す元フィードで、アプリ全体を動かす。"""

import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_dub_server import search, translator
from podcast_dub_server.app import create_app
from podcast_dub_server.config import Config

TESTS = Path(__file__).parent
FAKE_DUB = [sys.executable, str(TESTS / "fake_dub.py")]
BASE_URL = "http://192.168.1.10:8710"


class Origin:
    """元の番組のサーバー。`files` に (内容, ヘッダー) を置くと配信する。"""

    def __init__(self, port: int = 0):
        self.files: dict[str, tuple[bytes, dict[str, str]]] = {}
        self.requests: list[tuple[str, dict[str, str]]] = []
        origin = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                origin.requests.append((self.path, dict(self.headers)))
                body, headers = origin.files.get(self.path, (None, {}))
                etag = headers.get("ETag")
                if body is None:
                    status, body = 404, b"not found"
                elif etag and self.headers.get("If-None-Match") == etag:
                    status, body = 304, b""
                else:
                    status = 200
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def put(self, path: str, body: bytes | str, **headers: str) -> str:
        self.files[path] = (body.encode() if isinstance(body, str) else body, headers)
        return self.url + path

    def paths(self) -> list[str]:
        return [p for p, _ in self.requests]


@pytest.fixture
def origin():
    o = Origin()
    o.feed_xml = (TESTS / "data" / "feed.xml").read_text("utf-8").replace("{base}", o.url)
    o.feed_url = o.put("/feed.xml", o.feed_xml, ETag='"v1"')
    o.put("/audio/3.mp3?x=1&y=2", b"audio 3")
    o.put("/audio/2.mp3", b"audio 2")
    o.put("/audio/1.mp3", b"audio 1")
    o.put("/t/3.vtt", "WEBVTT\n\n00:00.000 --> 00:01.000\nHello\n")
    yield o
    o.close()


@pytest.fixture(autouse=True)
def _fake_dub_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_LOCK", str(tmp_path / "dub.lock"))


@pytest.fixture(autouse=True)
def _no_translation(monkeypatch):
    """番組情報の翻訳は、そのテスト(test_translator.py)でだけ動かす。"""
    monkeypatch.setattr(translator, "POLL", 3600)
    monkeypatch.setenv("FAKE_DUB_TEXT_EXIT", "1")  # 変換の直前の翻訳も、原文のままにする


@pytest.fixture(autouse=True)
def _no_real_search(monkeypatch):
    monkeypatch.setattr(search, "URL", "http://127.0.0.1:1/")


@pytest.fixture
def config(tmp_path):
    return Config(base_url=BASE_URL, data_dir=tmp_path / "data", engine={"command": FAKE_DUB})


@pytest.fixture
def client(config):
    with TestClient(create_app(config)) as c:
        yield c


class Service:
    """利用者が画面で行う操作と、DB の確認。client は TestClient でも httpx.Client でもよい。"""

    def __init__(self, client, config: Config):
        self.client = client
        self.config = config

    def add(self, feed_url: str) -> str:
        r = self.client.post("/channels", data={"feed_url": feed_url}, follow_redirects=False)
        assert r.status_code == 303, r.text
        return r.headers["location"].removeprefix("/channels/")

    def sql(self, query: str, *args) -> list[sqlite3.Row]:
        con = sqlite3.connect(self.config.data_dir / "app.db")
        con.row_factory = sqlite3.Row
        try:
            with con:
                return con.execute(query, args).fetchall()
        finally:
            con.close()

    def episode(self, guid: str) -> sqlite3.Row:
        return self.sql("SELECT * FROM episodes WHERE guid = ?", guid)[0]

    def state(self, guid: str) -> str:
        return self.episode(guid)["state"]

    def queue(self) -> list[str]:
        """待っている回の guid を、処理する順に。"""
        rows = self.sql("SELECT guid FROM episodes WHERE state = 'queued' ORDER BY queue_pos")
        return [r["guid"] for r in rows]

    def work(self, guid: str) -> Path:
        return self.config.work_dir(self.episode(guid)["id"])

    def act(self, guid: str, action: str):
        return self.client.post(f"/episodes/{self.episode(guid)['id']}/{action}")

    def enqueue(self, *guids: str) -> None:
        for g in guids:
            assert self.act(g, "convert").status_code == 204

    def start(self) -> None:
        assert self.client.post("/queue/start").status_code == 204

    def stop(self) -> None:
        assert self.client.post("/queue/stop").status_code == 204
        self.wait_status(lambda s: "停止しています" not in s)

    def status(self) -> str:
        return self.client.get("/status").text

    def wait_status(self, check, timeout: float = 15) -> str:
        return wait_for(self.status, check, timeout)

    def wait(self, guid: str, *states: str, timeout: float = 15) -> sqlite3.Row:
        return wait_for(lambda: self.episode(guid), lambda e: e["state"] in states, timeout)

    def wait_stage(self, guid: str, stage: str) -> sqlite3.Row:
        return wait_for(lambda: self.episode(guid), lambda e: e["stage"] == stage)

    def convert(self, *guids: str) -> None:
        self.enqueue(*guids)
        self.start()
        for g in guids:
            e = self.wait(g, "done", "failed")
            assert e["state"] == "done", e["error"]
        self.wait_status(lambda s: "変換を始めています" not in s)

    def feed_guids(self, slug: str = "all") -> list[str]:
        r = self.client.get(f"/feeds/{slug}.xml")
        assert r.status_code == 200
        return [x.text for x in ET.fromstring(r.content).iter("guid")]


def wait_for(get, check, timeout: float = 15):
    end = time.monotonic() + timeout
    while not check(value := get()):
        assert time.monotonic() < end, dict(value) if isinstance(value, sqlite3.Row) else value
        time.sleep(0.02)
    return value


@pytest.fixture
def service(client, config):
    return Service(client, config)
