"""タイトルと説明の日本語化。"""

import sqlite3
import xml.etree.ElementTree as ET

import pytest
from conftest import wait_for

from podcast_dub_server import engine, translator
from podcast_dub_server.db import Database


@pytest.fixture(autouse=True)
def _fast(monkeypatch, _no_translation):
    monkeypatch.setattr(translator, "POLL", 0.05)
    monkeypatch.setenv("FAKE_DUB_TEXT_EXIT", "0")


def info(client, service, guid, state=""):
    return client.get(f"/episodes/{service.episode(guid)['id']}/info", params={"state": state})


def wait_ja(service, guid):
    return wait_for(lambda: service.episode(guid), lambda e: e["title_ja"])


def test_only_seen_episodes_are_translated_and_page_updates(service, client, origin):
    slug = service.add(origin.feed_url)
    wait_for(lambda: service.sql("SELECT * FROM channels")[0], lambda c: c["description_ja"])
    assert service.episode("ep-3")["title_ja"] is None  # まだ誰も見ていない

    rev = service.status().split("rev=")[1].split('"')[0]
    page = client.get(f"/channels/{slug}").text
    assert page.count("翻訳待ち") == len(service.sql("SELECT id FROM episodes"))
    e = wait_ja(service, "ep-3")
    assert e["title_ja"] == "訳:Newest & greatest"
    assert e["description_ja"].startswith("訳:")
    # 画面は、2 秒ごとの問い合わせで気づいて、その部分だけを取り直す
    assert "titles-changed" in client.get("/status", params={"rev": rev}).headers["HX-Trigger"]
    part = info(client, service, "ep-3", "pending").text
    assert "Newest &amp; greatest" in part and "訳:Newest &amp; greatest" in part
    assert 'data-lang="ja"' in part and "English" in part
    # 変わっていなければ、開いた説明を閉じないよう何も返さない
    assert info(client, service, "ep-3", "ja").status_code == 204


def test_feed_uses_japanese(service, client, origin):
    slug = service.add(origin.feed_url)
    service.enqueue("ep-3")  # 画面で見ていなくても、変換に入れれば訳す
    wait_ja(service, "ep-3")
    service.convert()
    service.start()
    service.wait("ep-3", "done")
    for name, title in ((slug, "訳:"), ("all", "[Test & Talk] 訳:")):
        [item] = ET.fromstring(client.get(f"/feeds/{name}.xml").content).iter("item")
        assert item.findtext("title") == f"{title}Newest & greatest"
        assert item.findtext("description").startswith("訳:")
        assert item.findtext("description").endswith("原題: Newest & greatest")
        assert item.findtext("guid") == "test-talk:ep-3-ja"


def test_changed_title_is_translated_again(service, client, origin):
    slug = service.add(origin.feed_url)
    client.get(f"/channels/{slug}")
    wait_ja(service, "ep-3")
    xml = origin.feed_xml.replace("Newest &amp; greatest", "Renamed")
    assert xml != origin.feed_xml
    origin.put("/feed.xml", xml, ETag='"v2"')
    client.post(f"/channels/{slug}/refresh")  # 番組ページに戻る
    wait_for(lambda: service.episode("ep-3")["title_ja"], lambda t: t == "訳:Renamed")


def test_failure_shows_original_and_can_be_retried(service, client, origin, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_TEXT_EXIT", "1")
    slug = service.add(origin.feed_url)
    client.get(f"/channels/{slug}")
    wait_for(lambda: service.episode("ep-3")["want_ja"], lambda w: w == -1)
    # 画面を開き直しただけでは、失敗をくり返さない
    assert "日本語に訳す" in client.get(f"/channels/{slug}").text
    assert service.episode("ep-3")["want_ja"] == -1

    monkeypatch.setenv("FAKE_DUB_TEXT_EXIT", "0")
    r = service.act("ep-3", "translate")
    assert "titles-changed" in r.headers["HX-Trigger"]
    wait_ja(service, "ep-3")


def test_waits_while_another_dub_is_running(service, client, origin, monkeypatch):
    monkeypatch.setattr(engine, "BUSY_RETRY", 0.1)
    monkeypatch.setenv("FAKE_DUB_EXIT", "3")
    slug = service.add(origin.feed_url)
    client.get(f"/channels/{slug}")
    monkeypatch.setenv("FAKE_DUB_EXIT", "0")
    wait_ja(service, "ep-3")


def test_old_database_gets_new_columns(tmp_path):
    path = tmp_path / "app.db"
    Database(path).close()
    con = sqlite3.connect(path)
    for table, name in (("channels", "description_ja"), ("episodes", "want_ja")):
        con.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
    con.close()
    db = Database(path)
    assert db.untranslated_channels() == db.untranslated_episodes(1) == []
    db.close()


def test_translated_before_conversion(service, client, origin, monkeypatch):
    """変換に入れてすぐ始めても、フィードには最初から日本語で載る。"""
    monkeypatch.setattr(translator, "POLL", 3600)  # 裏の翻訳は動かさない
    slug = service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    service.wait("ep-3", "done")
    [item] = ET.fromstring(client.get(f"/feeds/{slug}.xml").content).iter("item")
    assert item.findtext("title") == "訳:Newest & greatest"


def test_conversion_goes_on_when_translation_fails(service, origin, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_TEXT_EXIT", "1")
    service.add(origin.feed_url)
    service.enqueue("ep-3")
    service.start()
    assert service.wait("ep-3", "done")["title_ja"] is None


def test_gives_way_to_conversion_and_keeps_finished(service, client, origin, monkeypatch):
    """変換を始めると裏の翻訳は途中で止まり、訳し終えた分は残る。残りは変換の後に訳す。"""
    monkeypatch.setenv("FAKE_DUB_TEXT_DELAY", "1")
    monkeypatch.setenv("FAKE_DUB_SLOW", "tts")
    monkeypatch.setenv("FAKE_DUB_DELAY", "1")
    slug = service.add(origin.feed_url)
    client.get(f"/channels/{slug}")
    # 番組、ep-3、Middle、ep-1 の順に、1回の起動で訳す
    wait_ja(service, "ep-3")
    service.enqueue("ep-1")
    service.start()
    # GPU が空く圧縮の間に翻訳が再開するので、変換が終わる前に確かめる
    assert service.wait_stage("ep-1", "tts")["title_ja"] == "訳:Oldest"
    [middle] = service.sql("SELECT * FROM episodes WHERE title = 'Middle'")
    assert middle["title_ja"] is None and middle["want_ja"] == 1  # 失敗とは扱わない
    wait_for(
        lambda: service.sql("SELECT * FROM episodes WHERE title = 'Middle'")[0],
        lambda e: e["title_ja"],
    )
