"""公式の文字起こしの見分け。"""

import pytest

from podcast_dub_server.inputs import _transcript_name


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("WEBVTT\n\n00:00.000 --> 00:01.000\nHi", "transcript.txt"),
        ('{"segments": [{"body": "Hi"}]}', "transcript.json"),
        ('[{"body": "Hi"}]', "transcript.json"),
        ("[Music] Hi", "transcript.txt"),
        ('{"segments": ["Hi"]}', None),
        ("{broken", None),
        (" <HTML>login", None),
        (" \n", None),
    ],
)
def test_transcript_name(text, name):
    assert _transcript_name(text) == name
