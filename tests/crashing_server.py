"""変換完了の処理の、決めた段階でプロセスごと落ちるサーバー。CRASH_AT で段階を選ぶ。"""

import os
import shutil

from podcast_dub_server import __main__, converter
from podcast_dub_server.db import Database


def crash(*_, **__):
    os._exit(137)


def crash_after(func):
    def wrapper(*args, **kwargs):
        func(*args, **kwargs)
        crash()

    return wrapper


def half_copy(src, dst):
    if str(dst).endswith(".mp3.part"):
        with open(src, "rb") as f, open(dst, "wb") as g:
            g.write(f.read(1000))
        crash()
    return copyfile(src, dst)


copyfile = shutil.copyfile
match os.environ["CRASH_AT"]:
    case "copy":
        converter.shutil.copyfile = half_copy
    case "rename":  # 3つとも名前が確定した直後
        Database.finish = crash
    case "db":  # DB 更新の直後、作業ディレクトリを消す前
        Database.finish = crash_after(Database.finish)

__main__.main()
