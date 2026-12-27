"""テンプレートと、その中で使う書式。"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import segno
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from .converter import STAGES

HERE = Path(__file__).parent

_URL = re.compile(r"https?://[!-~]+", re.IGNORECASE)

# リンクとフォームに付ける属性。<main> の中身だけを差し替えるので、ヘッダーとプレーヤーは残り、
# 再生が途切れない
NAV = Markup(
    'hx-boost="true" hx-target="#main" hx-select="#main > *" hx-swap="innerHTML show:window:top"'
)
# 同じページの中での絞り込みと検索。見ている位置を変えない
FILTER = NAV.replace("show:window:top", "show:none")

# CSS と JS の URL に付ける番号。更新した後に、ブラウザが控えた古いものを使わせない
STATIC_VERSION = hashlib.sha1(
    b"".join(
        (HERE / "static" / x).read_bytes() for x in ("style.css", "app.js", "icons.svg", "logo.svg")
    )
).hexdigest()[:8]


def format_date(ts: int | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else ""


def format_datetime(ts: int | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""


def format_duration(seconds: float | None) -> str:
    if not seconds:
        return ""
    minutes, s = divmod(round(seconds), 60)
    h, m = divmod(minutes, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def format_size(size: int) -> str:
    """1000 進の MB / GB。0 なら空。"""
    if not size:
        return ""
    if size >= 999_950_000:
        return f"{size / 1e9:.1f} GB"
    return f"{max(size / 1e6, 0.1):.1f} MB"


def format_estimate(seconds: int | None, ratios: list[float]) -> str:
    """変換にかかる時間の目安。ratios は、最近の回にかかった時間の、元の長さに対する倍率。"""
    if not seconds:
        return ""
    low, high = (seconds * x / 60 for x in (min(ratios), max(ratios)))
    if high < 120:
        low, high, unit = max(round(low), 1), max(round(high), 1), "分"
    else:
        low, high, unit = round(low / 60, 1), round(high / 60, 1), "時間"
    return f"約 {low}〜{high} {unit}" if low < high else f"約 {low} {unit}"


def format_stage(episode: sqlite3.Row) -> str:
    """「ステージ 6/7:読み上げ 120/480」。始まっていなければ空。"""
    if episode["stage"] not in STAGES:
        return ""
    n = list(STAGES).index(episode["stage"]) + 1
    label = f"ステージ {n}/{len(STAGES)}:{STAGES[episode['stage']]}"
    return f"{label} {episode['progress']}" if episode["progress"] else label


def format_ago(ts: int) -> str:
    minutes = max(int(time.time() - ts) // 60, 0)
    if minutes < 1:
        return "たった今"
    if minutes < 60:
        return f"{minutes} 分前"
    return f"{minutes // 60} 時間前" if minutes < 48 * 60 else f"{minutes // 1440} 日前"


def qr(url: str) -> Markup:
    """QR コードの SVG。暗い画面でも読めるよう、背景を白くする。"""
    svg = segno.make(url, error="m").svg_inline(scale=5, border=4, light="#fff")
    return Markup(svg)


def mark_cuts(en: str, cuts: list[str]) -> list[tuple[str, bool]]:
    """原文を、広告として省いた部分とそれ以外に分ける。(文, 省いたか) の並び。"""
    out, at = [], 0
    for cut in cuts:
        i = en.find(cut, at)
        if i >= 0:  # エンジンが前後の発話へ語を移すと、見つからないことがある
            out += [(en[at:i], False), (cut, True)]
            at = i + len(cut)
    return [(text, gone) for text, gone in [*out, (en[at:], False)] if text]


def links(text: str) -> Markup:
    """文中の URL を、新しいタブで開くリンクにする。"""
    out, end = Markup(), 0
    for m in _URL.finditer(text):
        url = re.split(r"[<>\"]", m[0])[0].rstrip(".,;:!?'*]")
        if url.endswith(")") and "(" not in url:  # URL を囲むかっこ
            url = url.rstrip(").,;:!?'")
        out += text[end : m.start()]
        out += Markup('<a href="{0}" target="_blank" rel="noopener noreferrer">{0}</a>').format(url)
        end = m.start() + len(url)
    return out + text[end:]


def shown_title(episode: sqlite3.Row) -> str:
    return episode["title_ja"] or episode["title"]


def ja_state(episode: sqlite3.Row) -> str:
    """訳の状態。画面の、タイトルと説明の部分の出し分けに使う。"""
    if episode["title_ja"]:
        return "ja"
    return "pending" if episode["ja_pending"] else "none"


def icon(name: str) -> Markup:
    return Markup(
        '<svg class="icon" aria-hidden="true"><use href="/static/icons.svg?v={}#{}"/></svg>'
    ).format(STATIC_VERSION, name)


templates = Jinja2Templates(directory=HERE / "templates")
_globals: dict[str, Any] = {"NAV": NAV, "FILTER": FILTER, "V": STATIC_VERSION, "icon": icon}
templates.env.globals.update(_globals)
templates.env.filters.update(
    shown_title=shown_title,
    ja_state=ja_state,
    ago=format_ago,
    qr=qr,
    links=links,
    mark_cuts=mark_cuts,
    date=format_date,
    datetime=format_datetime,
    duration=format_duration,
    size=format_size,
    estimate=format_estimate,
    stage=format_stage,
)
