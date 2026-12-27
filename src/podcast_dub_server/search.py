"""番組名での検索。iTunes Search API を使う(登録もキーも要らない)。"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

URL = "https://itunes.apple.com/search"


class SearchError(Exception):
    """利用者にそのまま見せる、検索の失敗の理由。"""


@dataclass(frozen=True)
class Found:
    """見つかった番組。"""

    title: str
    author: str
    feed_url: str
    image_url: str | None
    episodes: int | None


def _is_http(url: object) -> bool:
    return isinstance(url, str) and url.lower().startswith(("http://", "https://"))


async def search(http: httpx.AsyncClient, term: str) -> list[Found]:
    """番組名で探す。追加できる番組だけを返す。"""
    try:
        r = await http.get(URL, params={"media": "podcast", "term": term, "limit": 25})
        r.raise_for_status()
        results = r.json()["results"]
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        hint = "。少し待ってから試してください" if code in (403, 429) else ""
        raise SearchError(f"検索できません(HTTP {code}){hint}") from e
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        raise SearchError(f"検索できません({e or type(e).__name__})") from e
    return [
        Found(
            title=x.get("collectionName") or "(無題)",
            author=x.get("artistName") or "",
            feed_url=x["feedUrl"],
            image_url=x["artworkUrl100"] if _is_http(x.get("artworkUrl100")) else None,
            episodes=x.get("trackCount"),
        )
        for x in results
        if _is_http(x.get("feedUrl"))  # RSS を公開していない番組は追加できない
    ]
