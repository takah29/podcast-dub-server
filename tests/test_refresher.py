"""新着の自動取得。"""

import asyncio
import time

import pytest
from conftest import Origin, Service, wait_for
from fastapi.testclient import TestClient

from podcast_dub_server import refresher
from podcast_dub_server.app import create_app

NEW_ITEM = """<item><title>Brand new</title><guid>new-{n}</guid>
<enclosure url="https://example.com/{n}.mp3" length="1" type="audio/mpeg"/></item>"""


@pytest.fixture(autouse=True)
def _fast_tick(monkeypatch):
    monkeypatch.setattr(refresher, "TICK", 0.05)


def feed(origin, n: int, new: bool = False) -> str:
    xml = origin.feed_xml.replace("Test &amp; Talk", f"Show {n}").replace("ep-", f"s{n}-ep-")
    if new:
        xml = xml.replace("<item>", NEW_ITEM.format(n=n) + "<item>", 1)
    return xml


def guids(service) -> set[str]:
    return {r["guid"] for r in service.sql("SELECT guid FROM episodes WHERE guid LIKE 'new-%'")}


def age(service, slug: str, minutes: int) -> None:
    now = int(time.time()) - minutes * 60
    service.sql("UPDATE channels SET refreshed_at = ? WHERE slug = ?", now, slug)


def test_only_due_channels_are_fetched_after_startup(config, origin):
    with TestClient(create_app(config)) as c:
        s = Service(c, config)
        slugs = [s.add(origin.put(f"/{n}.xml", feed(origin, n))) for n in range(3)]
        assert s.sql("SELECT COUNT(*) FROM episodes WHERE is_new")[0][0] == 0
    age(s, slugs[0], 61)
    age(s, slugs[1], 59)
    age(s, slugs[2], 24 * 60)
    for n in range(3):
        origin.put(f"/{n}.xml", feed(origin, n, new=True))
    del origin.requests[:]

    with TestClient(create_app(config)):
        wait_for(lambda: guids(s), lambda g: g == {"new-0", "new-2"})
        time.sleep(0.3)
        assert sorted(origin.paths()) == ["/0.xml", "/2.xml"]  # 取得した番組は、次の時期まで待つ
    new = s.episode("new-0")
    assert (new["state"], new["is_new"]) == ("none", 1)  # キューには入れない
    assert s.queue() == []
    assert s.episode("s0-ep-3")["is_new"] == 0


def test_one_failing_channel_does_not_block_others(config, origin):
    with TestClient(create_app(config)) as c:
        s = Service(c, config)
        slugs = [s.add(origin.put(f"/{n}.xml", feed(origin, n))) for n in range(3)]
        origin.put("/0.xml", "<html>broken</html>")
        del origin.files["/1.xml"]
        origin.put("/2.xml", feed(origin, 2, new=True))
        for slug in slugs:
            age(s, slug, 61)
        wait_for(lambda: guids(s), lambda g: g == {"new-2"})
        assert "HTTP 404" in wait_for(
            lambda: s.sql("SELECT refresh_error FROM channels WHERE slug = ?", slugs[1])[0][0], bool
        )
        # 一覧は残る。失敗した番組をすぐに何度も取りに行かない
        assert "Newest" in c.get(f"/channels/{slugs[1]}").text
        time.sleep(0.3)
        assert origin.paths().count("/1.xml") == 2


def test_backoff_doubles_up_to_the_interval(config):
    class Db:
        def set_refresh_error(self, *_):
            pass

    r = refresher.Refresher(config, Db(), None)  # http が無いので、取得は必ず失敗する
    channel = {"id": 1, "feed_url": "x", "etag": None, "last_modified": None}
    delays = []
    for _ in range(8):
        asyncio.run(r.refresh(channel))
        delays.append(round((r._failures[1][1] - time.time()) / 60))
    assert delays == [1, 2, 4, 8, 16, 32, 60, 60]


def test_start_without_network(config, origin, monkeypatch):
    with TestClient(create_app(config)) as c:
        s = Service(c, config)
        slug = s.add(origin.feed_url)
        s.convert("ep-3")
    age(s, slug, 61)
    port = origin.server.server_port
    origin.close()  # つながらない

    monkeypatch.setattr(refresher, "FIRST_RETRY", 0.2)
    with TestClient(create_app(config)) as c:
        s = Service(c, config)
        wait_for(lambda: s.sql("SELECT refresh_error FROM channels")[0][0], bool)
        assert "Newest" in c.get(f"/channels/{slug}").text
        assert s.feed_guids() == [f"{slug}:ep-3-ja"]

        back = Origin(port)  # つながった
        try:
            xml = origin.feed_xml.replace("<item>", NEW_ITEM.format(n=1) + "<item>", 1)
            back.put("/feed.xml", xml)
            wait_for(lambda: guids(s), lambda g: g == {"new-1"})
            assert s.sql("SELECT refresh_error FROM channels")[0][0] is None
        finally:
            back.close()
