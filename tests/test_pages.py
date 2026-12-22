"""新着、番組の検索、絞り込み、まとめての変換。"""

import json
import re
import sqlite3

import pytest
from conftest import wait_for

from podcast_dub_server import app, search


def ids(page: str) -> list[int]:
    return [int(x) for x in re.findall(r'id="episode-(\d+)"', page)]


def feed(count: int, name: str = "Many") -> str:
    items = "".join(
        f"<item><guid>{name}-{n}</guid><title>{name} {n}</title>"
        f"<pubDate>Mon, 01 Dec 2025 10:{n // 2:02}:00 GMT</pubDate>"  # 同じ日時の回を混ぜる
        f'<enclosure url="https://example.com/{n}.mp3" length="1" type="audio/mpeg"/></item>'
        for n in range(count)
    )
    return f'<rss version="2.0"><channel><title>{name}</title>{items}</channel></rss>'


def test_new_page_lists_all_channels_and_loads_more(service, client, origin, monkeypatch):
    assert 'name="feed_url"' in client.get("/").text  # 番組が無ければ追加欄を出す
    monkeypatch.setattr(app, "PAGE_SIZE", 3)
    service.add(origin.put("/a", feed(4, "A")))
    service.add(origin.put("/b", feed(4, "B")))
    seen, url = [], "/"
    while url:
        page = client.get(url).text
        seen += ids(page)
        more = re.search(r'hx-get="(/\?[^"]*after=\d+)"', page)
        url = more and more[1].replace("&amp;", "&")
    rows = service.sql("SELECT id FROM episodes ORDER BY published_at DESC, id")
    assert seen == [r["id"] for r in rows]
    assert client.get("/?show=unknown").status_code == 404


def test_new_marks(service, client, origin):
    slug = service.add(origin.feed_url)
    assert client.get("/new-count").text == ""  # 最初からある回は新着にしない
    items = "".join(
        f"<item><guid>n{n}</guid><title>New {n}</title>"
        f'<enclosure url="https://example.com/n{n}.mp3" length="1" type="audio/mpeg"/></item>'
        for n in range(3)
    )
    xml = origin.feed_xml.replace("</channel>", items + "</channel>")
    origin.put("/feed.xml", xml, ETag='"v2"')
    rev = service.status().split("rev=")[1].split('"')[0]
    client.post(f"/channels/{slug}/refresh")
    assert client.get("/new-count").text == "3"
    assert "new-changed" in client.get("/status", params={"rev": rev}).headers["HX-Trigger"]

    # 見ただけでは消えない。再生したとき、変換に入れたときに消える
    page = client.get("/?show=new").text
    assert len(ids(page)) == 3 and page.count('class="chip new"') == 3
    service.act("n0", "seen")
    service.enqueue("n1")
    assert client.get("/new-count").text == "1"
    r = client.post("/seen")
    assert json.loads(r.headers["HX-Location"])["path"] == "/"
    assert ids(client.get("/?show=new").text) == []


def test_convert_checked_episodes_together(service, client, origin):
    service.add(origin.feed_url)
    chosen = [service.episode(g)["id"] for g in ("ep-3", "ep-1")]
    r = client.post("/convert", data={"ids": chosen})
    assert service.queue() == ["ep-3", "ep-1"]
    assert all(f"episode-{i}" in r.headers["HX-Trigger"] for i in chosen)


def test_channel_filter(service, client, origin):
    slug = service.add(origin.feed_url)
    service.convert("ep-3")
    done = service.episode("ep-3")["id"]
    assert ids(client.get(f"/channels/{slug}?show=done").text) == [done]
    todo = ids(client.get(f"/channels/{slug}?show=todo").text)
    assert todo and done not in todo


def test_refresh_all_now(service, client, origin):
    service.add(origin.feed_url)
    gone = service.add(origin.put("/gone", feed(1, "Gone")))
    del origin.files["/gone"]
    assert client.post("/refresh").status_code == 204
    state = wait_for(lambda: client.get("/refresh").text, lambda t: "HTTP 404" in t)
    state = wait_for(lambda: client.get("/refresh").text, lambda t: "最終取得" in t)
    assert f"/channels/{gone}" in state and "今すぐ取得" in state


@pytest.fixture
def itunes(origin, monkeypatch):
    monkeypatch.setattr(search, "URL", origin.url + "/search?x")
    results = [
        {"collectionName": "Test & Talk", "artistName": "Someone", "feedUrl": origin.feed_url},
        {"collectionName": "No feed"},
        {"collectionName": "Bad", "feedUrl": "javascript:alert(1)"},
    ]

    def put(body):
        # 問い合わせの文字列によらず同じものを返す
        origin.files = {k: v for k, v in origin.files.items() if not k.startswith("/search")}
        for term in ("talk", "日本"):
            origin.put(
                str(search.httpx.URL(search.URL, params=params(term)).raw_path, "ascii"), body
            )

    def params(term):
        return {"media": "podcast", "term": term, "limit": 25}

    put(json.dumps({"results": results}))
    return put


def test_search_and_add(service, client, origin, itunes):
    # URL でなければ、番組名として検索する
    page = client.post("/channels", data={"feed_url": "talk"}).text
    assert "Test &amp; Talk" in page and "Someone" in page
    assert "No feed" not in page and "javascript:" not in page
    assert f'value="{origin.feed_url}"' in page
    service.add(origin.feed_url)
    assert "追加済み" in client.get("/channels", params={"q": "talk"}).text


def test_search_failure_is_shown(client, itunes):
    itunes("not json")
    r = client.get("/channels", params={"q": "日本"})
    assert r.status_code == 422 and "検索できません" in r.text


def test_feed_url_has_qr_code(service, client, origin):
    slug = service.add(origin.feed_url)
    for page in ("/done", f"/channels/{slug}"):
        assert 'class="segno"' in client.get(page).text


def test_channel_page_shows_images(service, client, origin):
    """番組の画像と、画像の無い回の代わりの画像。"""
    slug = service.add(origin.feed_url)
    with sqlite3.connect(service.config.data_dir / "app.db") as con:
        con.execute("UPDATE channels SET image_url = 'https://example.com/show.jpg'")
        con.execute("UPDATE episodes SET image_url = NULL")
        con.execute("UPDATE episodes SET image_url = 'https://example.com/ep.jpg' WHERE id = 1")
    page = client.get(f"/channels/{slug}").text
    images = re.findall(r'<img src="https://example.com/(\w+).jpg"', page)
    assert images[0] == "show" and images.count("ep") == 1
    assert len(images) == 1 + len(ids(page))


def test_search_in_channel(service, client, origin):
    slug = service.add(origin.feed_url)
    id_of = {g: service.episode(g)["id"] for g in ("ep-3", "ep-1")}

    def find(q, **params):
        return client.get(f"/channels/{slug}", params={"q": q} | params).text

    assert ids(find("NEWEST")) == [id_of["ep-3"]]  # 大文字と小文字は区別しない
    assert ids(find("hello newest")) == [id_of["ep-3"]]  # 説明とタイトルに分かれていてもよい
    assert ids(find("old one")) == [id_of["ep-1"]]
    assert ids(find("old newest")) == []
    assert len(ids(find("  "))) == 3
    for wild in ("%", "_", "\\"):  # LIKE の記号も、ただの文字として探す
        assert ids(find(wild)) == []
    assert "「&lt;b&gt;」を含む回がありません" in find("<b>")

    with sqlite3.connect(service.config.data_dir / "app.db") as con:
        con.execute("UPDATE episodes SET title_ja = '最古の回' WHERE guid = 'ep-1'")
    assert ids(find("最古")) == [id_of["ep-1"]]
    assert ids(find("最古", show="done")) == []


def test_search_continues_on_scroll(service, client, origin, monkeypatch):
    monkeypatch.setattr(app, "PAGE_SIZE", 2)
    slug = service.add(origin.put("/many", feed(5, "A&B")))
    page = client.get(f"/channels/{slug}", params={"q": "A&B"}).text
    seen = ids(page)
    while more := re.search(r'hx-get="([^"]*after=\d+)"', page):
        page = client.get(more[1].replace("&amp;", "&")).text
        seen += ids(page)
    assert len(seen) == len(set(seen)) == 5
