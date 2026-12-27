"""途中で落ちても、壊れたファイルを残さない書き込み。"""

from __future__ import annotations

import os
from pathlib import Path

PART = ".part"  # 書きかけのファイル。起動時に消す


def part_of(path: Path) -> Path:
    return path.with_name(path.name + PART)


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace_durably(tmp: Path, dst: Path) -> None:
    """中身をディスクに書き出してから名前を確定する。電源が切れても、空のファイルが残らない。"""
    _fsync(tmp)
    os.replace(tmp, dst)
    _fsync(dst.parent)
