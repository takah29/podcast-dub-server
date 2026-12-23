import pytest

from podcast_dub_server.db import slugify
from podcast_dub_server.source_feed import (
    FeedError,
    _pick_transcript,
    html_to_text,
    parse_duration,
    parse_feed,
)


def test_parse_feed(origin):
    feed = parse_feed(origin.feed_xml.encode())
    assert feed.title == "Test & Talk"
    assert feed.image_url == "https://example.com/show.jpg"
    # 音声の無い項目は載せない。guid が無ければ enclosure の URL を使う
    audio2 = f"{origin.url}/audio/2.mp3"
    assert [e.guid for e in feed.episodes] == ["ep-3", audio2, "ep-1"]
    first = feed.episodes[0]
    assert first.audio_url == f"{origin.url}/audio/3.mp3?x=1&y=2"
    assert first.duration == 3723
    assert first.published_at == 1764756000
    # content:encoded を優先し、HTML は本文だけにする
    assert first.description == "Hello Jane & Bob\n\nSecond line"
    assert feed.episodes[1].description == "plain description"


def test_all_transcript_tags_are_considered(origin):
    # feedparser は最後の1つ(TXT)しか残さない。HTML は使わず、VTT を SRT より優先する
    feed = parse_feed(origin.feed_xml.encode())
    assert feed.episodes[0].transcript_url == f"{origin.url}/t/3.vtt"
    assert feed.episodes[2].transcript_url is None
    assert feed.episodes[0].page_url == "https://example.com/ep3?a=1&b=2"
    assert feed.episodes[2].page_url is None


def test_pick_transcript():
    def tag(url, kind=None):
        return {"url": f"https://x/{url}"} | ({"type": kind} if kind else {})

    assert _pick_transcript([tag("a", "text/vtt"), tag("b", "application/json")]) == "https://x/b"
    assert _pick_transcript([tag("a", "text/plain"), tag("b", "application/x-subrip")]).endswith(
        "b"
    )
    assert _pick_transcript([tag("a.srt?x=1")]) == "https://x/a.srt?x=1"
    assert _pick_transcript([tag("a", "text/html")]) is None


def test_broken_xml_is_read_as_far_as_possible(origin):
    feed = parse_feed(origin.feed_xml.replace("</rss>", "").encode())
    assert len(feed.episodes) == 3


@pytest.mark.parametrize("body", [b"", b"<html><body>hi</body></html>", b"{}"])
def test_not_a_feed(body):
    with pytest.raises(FeedError):
        parse_feed(body)


def test_parse_duration():
    assert parse_duration("605") == 605
    assert parse_duration("10:05") == 605
    assert parse_duration("1:02:03") == 3723
    assert parse_duration("about an hour") is None
    assert parse_duration(None) is None


def test_html_to_text_removes_control_characters():
    assert html_to_text("a\x08b<br>c") == "ab\nc"


def test_slugify():
    assert slugify("Test & Talk") == "test-talk"
    assert slugify("Café 24/7") == "cafe-24-7"
    assert slugify("日本語") == ""
