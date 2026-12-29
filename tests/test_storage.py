"""容量の表示、削除の4操作、別サイトからの操作の拒否。"""

import re
import shutil

import pytest

from podcast_dub_server.templating import format_size


def usage_of(client, slug: str):
    # DB の接続はイベントループのスレッドだけで使えるので、そちらで呼ぶ
    return client.portal.call(client.app.state.services.storage.usage_by_channel)[slug]


def size_of(path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


@pytest.fixture
def mixed(service, origin, monkeypatch):
    """ep-3 は変換済み、ep-1 は失敗(途中データあり)、もう1つは途中データを持って待機中。"""
    slug = service.add(origin.feed_url)
    service.convert("ep-3")
    monkeypatch.setenv("FAKE_DUB_EXIT", "1")
    queued = f"{origin.url}/audio/2.mp3"
    service.enqueue(queued, "ep-1")
    service.start()
    service.wait("ep-1", "failed")
    service.wait_status(lambda s: "変換を始めています" not in s and "停止</button>" not in s)
    monkeypatch.setenv("FAKE_DUB_EXIT", "0")
    service.enqueue(queued)
    for guid in ("ep-1", queued):
        (service.work(guid) / "big.wav").write_bytes(b"x" * 2_000_000)
    service.slug, service.queued = slug, queued
    return service


@pytest.fixture
def converting(service, origin, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_SLOW", "tts")
    monkeypatch.setenv("FAKE_DUB_DELAY", "60")
    service.slug = service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait_stage("ep-3", "tts")
    return service


# ---- 容量 ----


def test_usage_matches_files(mixed, client, config):
    media, work = size_of(config.media_dir), size_of(config.data_dir / "work")
    assert work > 4_000_000
    usage = usage_of(client, mixed.slug)
    assert (usage.media, usage.work) == (media, work)
    for page in ("/channels", f"/channels/{mixed.slug}"):
        text = client.get(page).text
        assert f"使用中 {format_size(media + work)}" in text
        assert f"変換済み {format_size(media)}" in text
        assert f"途中データ {format_size(work)}" in text
    assert client.get("/done").text.count(format_size(media)) == 1
    assert client.get("/queue").text.count(format_size(size_of(mixed.work("ep-1")))) == 2

    mixed.act("ep-1", "delete-work")
    assert usage_of(client, mixed.slug).work == size_of(config.data_dir / "work") < work


def test_done_sorted_by_size(service, client, origin, config):
    slug = service.add(origin.feed_url)
    service.convert("ep-3", "ep-1")
    big = config.media_dir / slug / f"{service.episode('ep-3')['id']}.m4a"
    big.write_bytes(b"x" * 5_000_000)
    page = client.get("/done?sort=size").text
    assert page.index("Newest") < page.index("Oldest")


def test_done_sort_orders(service, client, origin):
    service.add(origin.feed_url)
    service.convert("ep-3", "ep-1")
    new, old = (service.episode(guid)["id"] for guid in ("ep-3", "ep-1"))
    for converted_at, seconds, id in ((1000, 60.0, new), (2000, 30.0, old)):
        query = "UPDATE episodes SET converted_at = ?, ja_duration = ? WHERE id = ?"
        service.sql(query, converted_at, seconds, id)

    def order(sort):
        page = client.get(f"/done{sort}").text
        return [int(x) for x in re.findall(r'id="episode-(\d+)"', page)]

    assert order("") == order("?sort=converted") == order("?sort=unknown") == [old, new]
    assert order("?sort=published") == order("?sort=channel") == [new, old]
    assert order("?sort=short") == [old, new]
    assert order("?sort=long") == [new, old]


# ---- 削除 ----


def test_delete_ja(mixed, client, config):
    e = mixed.episode("ep-3")
    media = config.media_dir / mixed.slug
    text = client.get(f"/episodes/{e['id']}/delete-ja").text
    assert "対象 1 件" in text and format_size(size_of(media)) in text
    assert mixed.state("ep-3") == "done"  # 確認だけでは消えない

    assert mixed.act("ep-3", "delete-ja").status_code == 204
    after = mixed.episode("ep-3")
    assert after["state"] == "none"
    assert after["converted_at"] is after["convert_seconds"] is after["ja_bytes"] is None
    assert list(media.iterdir()) == []
    assert mixed.feed_guids() == mixed.feed_guids(mixed.slug) == []
    assert client.get(f"/media/{mixed.slug}/{e['id']}.m4a").status_code == 404
    mixed.convert("ep-3")  # もう一度変換できる


def test_delete_work(mixed):
    assert mixed.act("ep-1", "delete-work").status_code == 204
    assert not mixed.work("ep-1").exists()
    e = mixed.episode("ep-1")
    assert (e["state"], e["error"], e["stage"]) == ("none", None, None)

    before = mixed.episode(mixed.queued)
    r = mixed.act(mixed.queued, "delete-work")
    assert "queue-changed" in r.headers["HX-Trigger"]  # キュー画面の一覧も取り直させる
    e = mixed.episode(mixed.queued)
    assert (e["state"], e["queue_pos"]) == ("queued", before["queue_pos"])  # 順番は残る
    assert e["stage"] is None
    assert mixed.state("ep-3") == "done"


def test_delete_channel_media(mixed, client, config):
    total = size_of(config.media_dir) + size_of(config.data_dir / "work")
    text = client.get(f"/channels/{mixed.slug}/delete-media").text
    assert "対象 3 件" in text and format_size(total) in text

    voices = config.show_dir(mixed.slug) / "voices.yaml"
    voices.write_text("{}")
    r = client.post(f"/channels/{mixed.slug}/delete-media")
    assert r.status_code == 204 and "/channels/" in r.headers["HX-Location"]
    assert size_of(config.media_dir) == size_of(config.data_dir / "work") == 0
    assert {r["state"] for r in mixed.sql("SELECT state FROM episodes")} == {"none"}
    assert mixed.queue() == [] == mixed.feed_guids(mixed.slug)
    assert voices.exists()


def test_delete_channel(mixed, client, config, origin):
    other = mixed.add(origin.put("/other.xml", origin.feed_xml.replace("Test &amp; Talk", "Other")))
    other_id = mixed.sql("SELECT id FROM channels WHERE slug = ?", other)[0]["id"]
    kept = config.media_dir / other / "x.mp3"
    kept.parent.mkdir()
    kept.write_bytes(b"x")

    r = client.post(f"/channels/{mixed.slug}/delete")
    assert r.status_code == 204 and '"/channels"' in r.headers["HX-Location"]
    assert not (config.media_dir / mixed.slug).exists()
    assert not config.show_dir(mixed.slug).exists()
    assert size_of(config.data_dir / "work") == 0
    assert client.get(f"/feeds/{mixed.slug}.xml").status_code == 404
    assert mixed.feed_guids() == []
    # ほかの番組には触らない
    assert kept.exists()
    assert {r[0] for r in mixed.sql("SELECT channel_id FROM episodes")} == {other_id}


def test_delete_when_files_are_already_gone(mixed, client, config):
    for d in ("media", "work", "shows"):
        for p in (config.data_dir / d).iterdir():
            shutil.rmtree(p)
    assert mixed.act("ep-3", "delete-ja").status_code == 204
    assert mixed.act("ep-1", "delete-work").status_code == 204
    assert mixed.state("ep-3") == mixed.state("ep-1") == "none"
    assert client.post(f"/channels/{mixed.slug}/delete-media").status_code == 204
    assert client.post(f"/channels/{mixed.slug}/delete").status_code == 204


def test_files_are_deleted_before_db(mixed, client, config, monkeypatch):
    """途中で落ちても、もう一度削除できる(画面から消せないファイルが残らない)。"""
    db = client.app.state.services.db

    def fail(*_):
        raise RuntimeError("crash")

    with monkeypatch.context() as m:
        m.setattr(db, "reset_episodes", fail)
        with pytest.raises(RuntimeError):
            mixed.act("ep-3", "delete-ja")
    assert list((config.media_dir / mixed.slug).iterdir()) == []
    assert mixed.state("ep-3") == "done"
    assert mixed.act("ep-3", "delete-ja").status_code == 204
    assert mixed.state("ep-3") == "none"


def test_delete_is_refused_while_converting(converting, client, config):
    s = converting
    e = s.episode("ep-3")
    before = size_of(s.work("ep-3"))
    for url in (
        f"/episodes/{e['id']}/delete-ja",
        f"/episodes/{e['id']}/delete-work",
        f"/channels/{s.slug}/delete-media",
        f"/channels/{s.slug}/delete",
    ):
        for r in (client.get(url), client.post(url)):
            assert (r.status_code, r.text) == (409, "先に変換を停止してください")
    assert s.state("ep-3") == "converting"
    assert size_of(s.work("ep-3")) >= before > 0
    # 変換中の途中データも、番組の合計に含める
    assert usage_of(client, s.slug).work >= before


# ---- 別サイトからの操作 ----


def test_cross_site_requests_are_refused(mixed, client):
    e1, e3 = mixed.episode("ep-1")["id"], mixed.episode("ep-3")["id"]
    urls = [
        f"/episodes/{e1}/convert",
        f"/episodes/{e3}/delete-ja",
        f"/channels/{mixed.slug}/delete",
        "/queue/start",
    ]
    for origin in ("http://evil.example", "http://testserver:9999", "null"):
        for url in urls:
            assert client.post(url, headers={"Origin": origin}).status_code == 403
    assert (mixed.state("ep-1"), mixed.state("ep-3")) == ("failed", "done")

    same = client.post(urls[0], headers={"Origin": "http://testserver"})
    assert same.status_code == 204
    assert client.post(urls[1]).status_code == 204  # Origin の無い curl など
    assert (
        client.get("/feeds/all.xml", headers={"Origin": "http://evil.example"}).status_code == 200
    )
