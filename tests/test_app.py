import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime

import pytest
from conftest import BASE_URL, Service
from dub_core.schemas import Meta
from fastapi.testclient import TestClient

from podcast_dub_server.app import create_app

ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


def items(client, slug):
    r = client.get(f"/feeds/{slug}.xml")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/rss+xml")
    channel = ET.fromstring(r.content).find("channel")
    assert channel.findtext(f"{ITUNES}block") == "Yes"
    return channel.findall("item")


# ---- 端から端まで ----


def test_add_convert_and_deliver(service, client, origin, config):
    slug = service.add(origin.feed_url)
    assert slug == "test-talk"
    page = client.get(f"/channels/{slug}").text
    assert "Newest &amp; greatest" in page and "1:02:03" in page
    assert "alert(1)" not in page

    # 変換が0件でも、先に購読できる
    assert items(client, slug) == items(client, "all") == []

    # 「変換」を押しただけでは始まらない
    service.enqueue("ep-3")
    time.sleep(0.2)
    assert service.episode("ep-3")["state"] == "queued"
    service.start()
    e = service.wait("ep-3", "done", "failed")
    m4a = (config.media_dir / slug / f"{e['id']}.m4a").read_bytes()
    assert (e["state"], e["ja_duration"], e["ja_bytes"]) == ("done", 30.0, len(m4a))
    # 目次(moov)が音声(mdat)より前にあり、取得しながら再生できる
    assert 0 < m4a.index(b"moov") < m4a.index(b"mdat")
    assert e["fallback"] == 0

    media = config.media_dir / slug
    assert sorted(p.name for p in media.iterdir()) == [
        f"{e['id']}{x}" for x in (".json", ".m4a", ".records.tar.gz", ".srt")
    ]
    assert not config.work_dir(e["id"]).exists()
    assert config.show_dir(slug).is_dir()
    assert f"/media/{slug}/{e['id']}.m4a" in client.get(f"/channels/{slug}").text

    for name in (slug, "all"):
        [item] = items(client, name)
        enclosure = item.find("enclosure")
        assert enclosure.get("type") == "audio/mp4"
        url = enclosure.get("url")
        assert url == f"{BASE_URL}/media/{slug}/{e['id']}.m4a"
        audio = client.get(url.removeprefix(BASE_URL))
        assert audio.content == m4a
        assert int(enclosure.get("length")) == len(audio.content)
        assert item.findtext(f"{ITUNES}duration") == "30"
        assert item.find("guid").attrib == {"isPermaLink": "false"}
        assert item.findtext("guid") == "test-talk:ep-3-ja"
        assert item.findtext("link") == f"{BASE_URL}/episodes/{e['id']}/transcript"
        assert client.get(f"/episodes/{e['id']}/transcript").status_code == 200


def test_feed_order_and_titles(service, client, origin):
    slug = service.add(origin.feed_url)
    service.convert("ep-3")
    before = [ET.tostring(i.find("guid")) for i in items(client, "all")]
    time.sleep(1.1)  # converted_at は秒単位
    service.convert("ep-1")  # 古い回を後から変換する

    own, all_ = items(client, slug), items(client, "all")
    # どちらも、変換した順ではなく、元の公開日時の順
    assert [i.findtext("title") for i in own] == ["Newest & greatest", "Oldest"]
    assert own[1].findtext("pubDate") == "Mon, 01 Dec 2025 10:00:00 GMT"
    assert [i.findtext("title") for i in all_] == [
        "[Test & Talk] Newest & greatest",
        "[Test & Talk] Oldest",
    ]
    assert [i.findtext("pubDate") for i in all_] == [i.findtext("pubDate") for i in own]
    # 画面の「変換済み」は、変換した順。変換した日時も出す
    page = client.get("/done").text
    assert page.index("Oldest") < page.index("Newest &amp; greatest")
    assert page.count(f"変換済み {datetime.now():%Y-%m-%d}") == 2
    # guid は変わらない
    assert ET.tostring(all_[0].find("guid")) == before[0]


def test_control_characters_do_not_break_feed(service, client, origin, config):
    slug = service.add(origin.feed_url)
    service.convert("ep-3")
    with sqlite3.connect(config.data_dir / "app.db") as con:
        con.execute("UPDATE episodes SET title = ?, description = ?", ("a\x08 & <b>", "x\x00y"))
    assert items(client, slug)[0].findtext("title") == "a & <b>"
    assert items(client, slug)[0].findtext("description") == "xy"


def set_image(config, url):
    with sqlite3.connect(config.data_dir / "app.db") as con:
        con.execute("UPDATE episodes SET image_url = ? WHERE guid = 'ep-3'", (url,))


def image_path(client, slug):
    url = items(client, slug)[0].find(f"{ITUNES}image").get("href")
    assert url.startswith(f"{BASE_URL}/artwork/") and url.endswith(".jpg")
    return url.removeprefix(BASE_URL)


def test_artwork_is_small_jpeg(service, client, origin, config):
    slug = service.add(origin.feed_url)
    service.convert("ep-3")
    # 大きい画像(podcast-dub.png は 1400×1400)
    cover = client.get("/static/podcast-dub.png").content
    set_image(config, origin.put("/art.jpg?x=1", cover))
    path = image_path(client, slug)
    assert image_path(client, "all") == path
    r = client.get(path)
    assert (r.status_code, r.headers["content-type"]) == (200, "image/jpeg")
    assert r.content[:3] == b"\xff\xd8\xff" and len(r.content) < 200_000
    # 2回目は元の画像を取りに行かない
    count = origin.paths().count("/art.jpg?x=1")
    assert client.get(path).content == r.content and client.head(path).status_code == 200
    assert origin.paths().count("/art.jpg?x=1") == count == 1

    # 元の画像が変わったら、別の URL になる
    set_image(config, origin.put("/new.png", cover))
    assert image_path(client, slug) != path

    # 日本語版を削除すると、画像も消える
    assert service.act("ep-3", "delete-ja").status_code == 204
    assert not list((config.media_dir / slug).iterdir())
    assert client.get(path).status_code == 404


def test_artwork_falls_back_to_original(service, client, origin, config):
    slug = service.add(origin.feed_url)
    service.convert("ep-3")
    for url in (origin.url + "/missing.jpg", origin.put("/broken.jpg", b"not an image")):
        set_image(config, url)
        r = client.get(image_path(client, slug), follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (302, url)
    assert not list((config.media_dir / slug).glob("*.jpg*"))


def test_range_and_head(service, client, origin):
    slug = service.add(origin.feed_url)
    service.convert("ep-3")
    url = f"/media/{slug}/{service.episode('ep-3')['id']}.m4a"
    m4a = client.get(url).content

    r = client.get(url, headers={"Range": "bytes=1000-1999"})
    assert r.status_code == 206
    assert r.content == m4a[1000:2000]
    assert r.headers["content-range"] == f"bytes 1000-1999/{len(m4a)}"

    r = client.head(url)
    assert (r.status_code, r.headers["content-type"]) == (200, "audio/mp4")
    assert int(r.headers["content-length"]) == len(m4a)

    for name in (slug, "all"):
        assert client.head(f"/feeds/{name}.xml").status_code == 200
    assert client.get("/feeds/unknown.xml").status_code == 404
    assert client.get("/static/podcast-dub.png").headers["content-type"] == "image/png"


# ---- 番組の追加と更新 ----


def test_add_errors(client, origin):
    for url in (
        origin.url + "/missing",
        origin.put("/page", "<html></html>"),
        "http://127.0.0.1:1/",
        "ftp://x",
    ):
        r = client.post("/channels", data={"feed_url": url})
        assert r.status_code == 422 and 'class="error"' in r.text
    assert "まだ番組がありません" in client.get("/channels").text


def test_blog_feed_is_rejected(client, origin):
    xml = re.sub(r"<enclosure[^>]*/>", "", origin.feed_xml)
    r = client.post("/channels", data={"feed_url": origin.put("/blog.xml", xml)})
    assert r.status_code == 422 and "音声の付いた回が1つもありません" in r.text
    assert "まだ番組がありません" in client.get("/channels").text


def test_add_same_feed_twice(service, client, origin):
    assert service.add(origin.feed_url) == service.add(origin.feed_url)
    assert client.get("/channels").text.count("未変換 ") == 1


@pytest.mark.parametrize("title", ["日本語の番組", "All"])
def test_slug_fallback(service, client, origin, title):
    url = origin.put("/b.xml", origin.feed_xml.replace("Test &amp; Talk", title))
    slug = service.add(url)
    assert slug == "ch-1"
    assert items(client, slug) == []


def test_refresh(service, client, origin):
    slug = service.add(origin.feed_url)
    assert service.episode("ep-3")["is_new"] == 0  # 追加時の過去の回は「新着」にしない

    client.post(f"/channels/{slug}/refresh")  # 変更なし
    assert origin.requests[-1][1]["If-None-Match"] == '"v1"'

    item = """<item><title>Brand new</title><guid>ep-4</guid>
              <enclosure url="https://example.com/4.mp3" length="1" type="audio/mpeg"/></item>"""
    xml = origin.feed_xml.replace("Newest &amp; greatest", "Renamed")
    xml = xml.replace("<item>", item + "<item>", 1)
    origin.put("/feed.xml", xml, ETag='"v2"')
    client.post(f"/channels/{slug}/refresh")
    assert service.episode("ep-3")["title"] == "Renamed"
    assert service.episode("ep-3")["is_new"] == 0
    new = service.episode("ep-4")
    assert (new["state"], new["is_new"]) == ("none", 1)

    # 取得に失敗しても一覧は残り、理由が出る
    del origin.files["/feed.xml"]
    page = client.post(f"/channels/{slug}/refresh").text
    assert "HTTP 404" in page and "Renamed" in page


# ---- 変換 ----


def test_inputs_given_to_engine(service, origin, config):
    config.keep_workdir = True
    slug = service.add(origin.feed_url)
    service.convert("ep-3", "ep-1")
    e = service.episode("ep-3")
    work = config.work_dir(e["id"])
    assert (work / "source.mp3").read_bytes() == b"audio 3"
    meta = Meta.load(work / "meta.json")
    assert (meta.show, meta.title) == ("Test & Talk", "Newest & greatest")
    assert meta.show_notes == "Hello Jane & Bob\n\nSecond line"
    assert "Hello" in (work / meta.transcript_path).read_text()
    assert (
        Meta.load(config.work_dir(service.episode("ep-1")["id"]) / "meta.json").transcript_path
        is None
    )
    assert slug == "test-talk"


@pytest.mark.parametrize(
    ("body", "name"),
    [
        ('{"version": "1.0", "segments": [{"body": "Hi"}]}', "transcript.json"),
        ('{"error": "gone"}', None),
        ("<!DOCTYPE html><p>login</p>", None),
        (None, None),  # 404
    ],
)
def test_unusable_transcript_does_not_stop_conversion(service, origin, config, body, name):
    config.keep_workdir = True
    if body is None:
        del origin.files["/t/3.vtt"]
    else:
        origin.put("/t/3.vtt", body)
    service.add(origin.feed_url)
    service.convert("ep-3")
    work = config.work_dir(service.episode("ep-3")["id"])
    assert Meta.load(work / "meta.json").transcript_path == name


def test_fallback_voice(service, client, origin, monkeypatch):
    monkeypatch.setenv("FAKE_DUB_EXIT", "2")
    slug = service.add(origin.feed_url)
    service.convert("ep-3")
    assert service.episode("ep-3")["fallback"] == 1
    assert "標準音声で代替" in client.get(f"/channels/{slug}").text


def test_failure_then_retry(service, client, origin, monkeypatch):
    slug = service.add(origin.feed_url)
    monkeypatch.setenv("FAKE_DUB_EXIT", "1")
    service.enqueue("ep-3")
    service.start()
    assert "translate が失敗しました" in service.wait("ep-3", "failed")["error"]
    assert "再試行" in client.get(f"/channels/{slug}").text
    assert items(client, slug) == []

    monkeypatch.setenv("FAKE_DUB_EXIT", "0")
    downloads = origin.paths().count("/audio/3.mp3?x=1&y=2")
    service.convert("ep-3")
    # 途中から再開できるよう、元の音声は取り直さない
    assert origin.paths().count("/audio/3.mp3?x=1&y=2") == downloads == 1


def test_download_failure(service, origin):
    del origin.files["/audio/1.mp3"]
    service.add(origin.feed_url)
    service.enqueue("ep-1")
    service.enqueue("ep-3")
    service.start()
    assert "元の音声を取得できません" in service.wait("ep-1", "failed")["error"]
    service.wait("ep-3", "done")  # 1話が失敗しても次へ進む


def test_audio_bitrate_is_configurable(config, origin):
    sizes = []
    for kbps in (32, 96):
        c = config.model_copy(
            update={"audio_kbps": kbps, "data_dir": config.data_dir.with_name(f"d{kbps}")}
        )
        with TestClient(create_app(c)) as client:
            service = Service(client, c)
            service.add(origin.feed_url)
            service.convert("ep-3")
            sizes.append(service.episode("ep-3")["ja_bytes"])
    assert sizes[0] * 2 < sizes[1]
