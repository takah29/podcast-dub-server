"""元のポッドキャストのフィードの取得と解釈。"""

from __future__ import annotations

import asyncio
import calendar
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html.parser import HTMLParser

import feedparser
import httpx

CONTENT_ENCODED = "{http://purl.org/rss/1.0/modules/content/}encoded"

# エンジンが読める文字起こしの形式を、優先する順に。(MIME タイプに含まれる語, 拡張子)
TRANSCRIPT_TYPES = (("json", ".json"), ("vtt", ".vtt"), ("srt", ".srt"), ("plain", ".txt"))

_XML_INVALID = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class FeedError(Exception):
    """利用者にそのまま見せる、取得の失敗の理由。"""


@dataclass
class ParsedEpisode:
    guid: str
    title: str
    description: str
    published_at: int | None
    duration: int | None
    audio_url: str
    image_url: str | None
    transcript_url: str | None
    page_url: str | None  # 元の番組の、その回の Web ページ


@dataclass
class ParsedFeed:
    title: str
    description: str
    image_url: str | None
    episodes: list[ParsedEpisode] = field(default_factory=list)
    etag: str | None = None
    last_modified: str | None = None


def clean_text(s: str) -> str:
    """XML で使えない制御文字を取り除く。"""
    return _XML_INVALID.sub("", s)


class _TextExtractor(HTMLParser):
    """HTML から本文を取り出す。段落などの区切りは改行にする。"""

    BREAK = frozenset(
        ["p", "br", "div", "li", "ul", "ol", "tr", "h1", "h2", "h3", "h4", "h5", "h6"]
    )
    HIDDEN = frozenset({"script", "style"})

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in self.HIDDEN
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        self.hidden -= tag in self.HIDDEN and self.hidden > 0
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(data)


def html_to_text(s: str) -> str:
    """HTML を、空白と空行を整えた文にする。"""
    p = _TextExtractor()
    p.feed(s)
    p.close()
    lines = (" ".join(x.split()) for x in "".join(p.out).splitlines())
    return clean_text(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip())


def parse_duration(s: str | None) -> int | None:
    """`3723`・`62:03`・`1:02:03` を秒にする。"""
    if not s or not re.fullmatch(r"\d+(:\d+){0,2}(\.\d+)?", s.strip()):
        return None
    total = 0
    for part in s.strip().split(":"):
        total = total * 60 + int(float(part))
    return total or None


def _http_url(url: str | None) -> str | None:
    """画面にリンクとして出すので、http(s) 以外は受け付けない。"""
    return url if url and url.lower().startswith(("http://", "https://")) else None


def _pick_transcript(tags: list[dict[str, str]]) -> str | None:
    """エンジンが読める文字起こしのうち、最も優先する形式の URL。"""
    for mime, ext in TRANSCRIPT_TYPES:
        for t in tags:
            url = _http_url(t.get("url"))
            kind = t.get("type", "").lower()
            if ext == ".srt":
                kind = kind.replace("subrip", "srt")
            if url and (mime in kind or (not kind and url.split("?")[0].lower().endswith(ext))):
                return url
    return None


def _read_items(raw: bytes, count: int) -> list[tuple[str | None, str | None]]:
    """各回の (content:encoded, 文字起こしの URL)。"""
    # feedparser は、複数ある <podcast:transcript> の最後の1つしか残さず、content:encoded と
    # description の区別も失うので、この2つだけ XML を直接読む
    try:
        items = list(ET.fromstring(raw).iter("item"))
    except ET.ParseError:
        items = []
    if len(items) != count:  # 壊れた XML。feedparser が読めた分だけで続ける
        return [(None, None)] * count
    return [
        (
            item.findtext(CONTENT_ENCODED),
            _pick_transcript([dict(c.attrib) for c in item if c.tag.endswith("}transcript")]),
        )
        for item in items
    ]


def parse_feed(raw: bytes) -> ParsedFeed:
    """RSS を読む。音声の無い項目は載せない。"""
    d = feedparser.parse(raw)
    if not d.get("version"):
        raise FeedError("RSS フィードとして読めません。番組の RSS の URL か確かめてください")
    episodes = []
    for e, (encoded, transcript_url) in zip(
        d.entries, _read_items(raw, len(d.entries)), strict=True
    ):
        enclosures = (_http_url(x.get("href")) for x in e.get("enclosures", []))
        audio_url = next(filter(None, enclosures), None)
        if not audio_url:
            continue
        published = e.get("published_parsed")
        episodes.append(
            ParsedEpisode(
                guid=clean_text(e.get("id") or audio_url),
                title=html_to_text(e.get("title", "")) or "(無題)",
                description=html_to_text(encoded or e.get("summary", "")),
                published_at=calendar.timegm(published) if published else None,
                duration=parse_duration(e.get("itunes_duration")),
                audio_url=audio_url,
                image_url=_http_url(e.get("image", {}).get("href")),
                transcript_url=transcript_url,
                page_url=_http_url(e.get("link")),
            )
        )
    if d.entries and not episodes:
        raise FeedError(
            "音声の付いた回が1つもありません。ポッドキャストではなく、ブログなどの RSS のようです"
        )
    return ParsedFeed(
        title=html_to_text(d.feed.get("title", "")) or "(無題)",
        description=html_to_text(d.feed.get("subtitle", "")),
        image_url=_http_url(d.feed.get("image", {}).get("href")),
        episodes=episodes,
    )


async def fetch_feed(
    http: httpx.AsyncClient, url: str, etag: str | None = None, last_modified: str | None = None
) -> ParsedFeed | None:
    """フィードを取得する。前回から変わっていなければ None。"""
    headers = {}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    try:
        r = await http.get(url, headers=headers)
        if r.status_code == httpx.codes.NOT_MODIFIED:
            return None
        r.raise_for_status()
    except httpx.HTTPStatusError as e:
        raise FeedError(f"フィードを取得できません(HTTP {e.response.status_code})") from e
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise FeedError(f"フィードを取得できません({e or type(e).__name__})") from e
    feed = await asyncio.to_thread(parse_feed, r.content)  # 大きいフィードは数秒かかる
    feed.etag = r.headers.get("etag")
    feed.last_modified = r.headers.get("last-modified")
    return feed
