"""画面の書式。"""

import re
import time
from html import unescape

import pytest

from podcast_dub_server import templating


def test_duration():
    assert templating.format_duration(None) == ""
    assert templating.format_duration(65) == "1:05"
    assert templating.format_duration(3723.4) == "1:02:03"


def test_size():
    assert templating.format_size(0) == ""
    assert templating.format_size(1) == "0.1 MB"
    assert templating.format_size(12_340_000) == "12.3 MB"
    assert templating.format_size(999_960_000) == "1.0 GB"
    assert templating.format_size(1_500_000_000) == "1.5 GB"


def test_estimate():
    assert templating.format_estimate(None, [1]) == ""
    assert templating.format_estimate(10, [0.5]) == "約 1 分"
    assert templating.format_estimate(3000, [0.4, 0.6, 0.5]) == "約 20〜30 分"
    assert templating.format_estimate(7200, [1, 1.5]) == "約 2.0〜3.0 時間"


def test_stage():
    assert templating.format_stage({"stage": None}) == ""
    assert templating.format_stage({"stage": "asr", "progress": None}) == "ステージ 2/7:音声認識"
    episode = {"stage": "tts", "progress": "120/480"}
    assert templating.format_stage(episode) == "ステージ 6/7:読み上げ 120/480"


@pytest.mark.parametrize(
    ("minutes", "text"),
    [(-5, "たった今"), (0, "たった今"), (59, "59 分前"), (60, "1 時間前"), (2 * 1440, "2 日前")],
)
def test_ago(minutes, text):
    assert templating.format_ago(int(time.time()) - minutes * 60) == text


@pytest.mark.parametrize(
    ("text", "urls"),
    [
        ("See https://a.example/x?b=1&c=2.", ["https://a.example/x?b=1&amp;c=2"]),
        (
            "(https://a.example/x), https://b.example/y_(z)",
            ["https://a.example/x", "https://b.example/y_(z)"],
        ),
        ("詳しくはhttps://a.example/xを参照。", ["https://a.example/x"]),
        ('https://a.example/"onclick="x', ["https://a.example/"]),
        ("javascript:alert(1) <b>", []),
    ],
)
def test_urls_become_links(text, urls):
    html = str(templating.links(text))
    assert re.findall(r'<a href="([^"]*)"', html) == urls
    assert "<b>" not in html
    assert unescape(re.sub(r"</?a[^>]*>", "", html)) == text


def test_mark_cuts():
    assert templating.mark_cuts("A. B. C. D.", ["B.", "D."]) == [
        ("A. ", False),
        ("B.", True),
        (" C. ", False),
        ("D.", True),
    ]
    assert templating.mark_cuts("A.", ["B."]) == [("A.", False)]  # 見つからなければ、そのまま出す
    assert templating.mark_cuts("A.", []) == [("A.", False)]
