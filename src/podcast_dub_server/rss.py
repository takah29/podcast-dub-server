"""変換済みの回を載せる RSS フィードを作る。"""

from __future__ import annotations

import sqlite3
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import format_datetime

from . import artwork
from .source_feed import clean_text

ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ET.register_namespace("itunes", ITUNES)


def _add(parent: ET.Element, tag: str, text: str | None = None, **attrs: str) -> None:
    el = ET.SubElement(parent, tag, {k: clean_text(v) for k, v in attrs.items()})
    if text is not None:
        el.text = clean_text(text)


def build_feed(
    base_url: str, episodes: list[sqlite3.Row], channel: sqlite3.Row | None = None
) -> bytes:
    """`channel` を渡せばその番組の、渡さなければ全番組のフィード。"""
    default_image = f"{base_url}/static/podcast-dub.png"
    rss = ET.Element("rss", {"version": "2.0"})
    ch = ET.SubElement(rss, "channel")
    if channel:
        title = f"{channel['title']}(日本語)"
        description = channel["description_ja"] or channel["description"] or title
        image = channel["image_url"] or default_image
    else:
        title, description = "Podcast Dub", "変換済みのすべての回"
        image = default_image
    _add(ch, "title", title)
    _add(ch, "link", base_url)
    _add(ch, "description", description)
    _add(ch, "language", "ja")
    _add(ch, f"{{{ITUNES}}}image", href=image)
    _add(ch, f"{{{ITUNES}}}block", "Yes")

    for e in episodes:
        name = e["title_ja"] or e["title"]
        description = e["description"]
        if e["title_ja"]:
            description = f"{e['description_ja'] or description}\n\n原題: {e['title']}".strip()
        item = ET.SubElement(ch, "item")
        _add(item, "title", name if channel else f"[{e['channel_title']}] {name}")
        published = e["published_at"] or e["converted_at"]  # 元の回に日時が無いこともある
        # アプリの回の詳細から、対訳のページを開けるようにする
        transcript = f"{base_url}/episodes/{e['id']}/transcript"
        _add(item, "link", transcript)
        _add(item, "description", f"対訳を読む: {transcript}\n\n{description}".strip())
        # 変えてはいけない。アプリが別の回とみなし、二重に取得する
        _add(item, "guid", f"{e['slug']}:{e['guid']}-ja", isPermaLink="false")
        _add(item, "pubDate", format_datetime(datetime.fromtimestamp(published, UTC), usegmt=True))
        _add(
            item,
            "enclosure",
            url=f"{base_url}/media/{e['slug']}/{e['id']}.m4a",
            length=str(e["ja_bytes"]),
            type="audio/mp4",
        )
        _add(item, f"{{{ITUNES}}}duration", str(round(e["ja_duration"])))
        _add(
            item,
            f"{{{ITUNES}}}image",
            href=artwork.feed_url(base_url, e)
            if e["image_url"]
            else e["channel_image_url"] or default_image,
        )
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)
