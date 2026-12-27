"""SQLite への読み書き。接続は1本で、イベントループのスレッドからだけ使う。"""

from __future__ import annotations

import contextlib
import re
import sqlite3
import time
import unicodedata
from pathlib import Path

from .source_feed import ParsedFeed

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  slug          TEXT NOT NULL UNIQUE,
  feed_url      TEXT NOT NULL UNIQUE,
  title         TEXT NOT NULL,
  description   TEXT NOT NULL DEFAULT '',
  image_url     TEXT,
  etag          TEXT,
  last_modified TEXT,
  refreshed_at  INTEGER,
  refresh_error TEXT
);
CREATE TABLE IF NOT EXISTS episodes (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_id     INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
  guid           TEXT NOT NULL,
  title          TEXT NOT NULL,
  description    TEXT NOT NULL DEFAULT '',
  published_at   INTEGER,
  duration       INTEGER,
  audio_url      TEXT NOT NULL,
  image_url      TEXT,
  transcript_url TEXT,
  state          TEXT NOT NULL DEFAULT 'none'
                 CHECK (state IN ('none', 'queued', 'converting', 'done', 'failed')),
  queue_pos      INTEGER,
  stage          TEXT,
  progress       TEXT,
  error          TEXT,
  fallback       INTEGER NOT NULL DEFAULT 0,
  converted_at   INTEGER,
  ja_duration    REAL,
  ja_bytes       INTEGER,
  is_new         INTEGER NOT NULL DEFAULT 0,
  UNIQUE (channel_id, guid)
);
CREATE INDEX IF NOT EXISTS episodes_by_state ON episodes (state, queue_pos);
CREATE INDEX IF NOT EXISTS episodes_by_date ON episodes (channel_id, published_at);
CREATE INDEX IF NOT EXISTS episodes_new ON episodes (is_new) WHERE is_new;
"""

# 後から足した列。古い DB には起動時に加える
COLUMNS = {
    # 訳していなければ NULL。空なら、訳せなかったか、訳すものが無い
    "channels": {"description_ja": "TEXT"},
    # want_ja: 1 = 訳す、0 = 頼まれていない(変換に入れた回は訳す)、-1 = 訳せなかった
    "episodes": {
        "title_ja": "TEXT",
        "description_ja": "TEXT",
        "want_ja": "INTEGER NOT NULL DEFAULT 0",
        "page_url": "TEXT",
        "convert_seconds": "REAL",  # 変換にかかった時間。途中から再開した回は NULL
    },
}

# これから訳す回
PENDING = "(e.title_ja IS NULL AND (e.want_ja = 1 OR (e.want_ja = 0 AND e.state != 'none')))"

# 回に、その番組の情報を添えて読む
EPISODES = f"""
SELECT e.*, c.slug, c.title AS channel_title, c.image_url AS channel_image_url,
  {PENDING} AS ja_pending
FROM episodes e JOIN channels c ON c.id = e.channel_id
"""

# 一覧の絞り込み
SHOW = {"all": "1", "new": "e.is_new", "todo": "e.state != 'done'", "done": "e.state = 'done'"}

HEAD = "(SELECT COALESCE(MIN(queue_pos), 0) - 1 FROM episodes WHERE state = 'queued')"
TAIL = "(SELECT COALESCE(MAX(queue_pos), 0) + 1 FROM episodes WHERE state = 'queued')"


def slugify(title: str) -> str:
    """URL とディレクトリの名前に使う、英数字とハイフンだけの名前。"""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_title.lower())[:60].strip("-")


class Database:
    """番組、回、変換の状態。状態の移り変わりは、すべてここの関数を通す。"""

    def __init__(self, path: Path):
        # 自動コミット。まとめて書くときだけ transaction() を使う
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        for table, columns in COLUMNS.items():
            existing = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name in existing:
                    continue
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                if name == "page_url":
                    # 変更なし(304)で済まさずに取り直し、今ある回にも入れる
                    self.conn.execute("UPDATE channels SET etag = NULL, last_modified = NULL")
        # 訳が変わるたびに増える番号。画面が、訳を取り直すかを決めるのに使う
        self.ja_rev = int(time.time())

    def close(self) -> None:
        self.conn.close()

    @contextlib.contextmanager
    def transaction(self):
        """まとめて書く。途中で失敗したら、すべて取り消す。"""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # ---- 番組 ----

    def channels(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT c.*, COUNT(e.id) AS episodes, COALESCE(SUM(e.state = 'done'), 0) AS done
               FROM channels c LEFT JOIN episodes e ON e.channel_id = c.id
               GROUP BY c.id ORDER BY c.title"""
        ).fetchall()

    def channel(self, slug: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM channels WHERE slug = ?", (slug,)).fetchone()

    def channel_exists(self, channel_id: int) -> bool:
        query = "SELECT 1 FROM channels WHERE id = ?"
        return self.conn.execute(query, (channel_id,)).fetchone() is not None

    def delete_channel(self, channel_id: int) -> None:
        self.conn.execute("DELETE FROM channels WHERE id = ?", (channel_id,))  # 回も一緒に消える

    def channel_by_url(self, feed_url: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM channels WHERE feed_url = ?", (feed_url,)
        ).fetchone()

    def add_channel(self, feed_url: str, feed: ParsedFeed) -> str:
        """番組と、いまある回をすべて加える。slug を返す。"""
        with self.transaction():
            [channel_id] = self.conn.execute(
                "INSERT INTO channels (slug, feed_url, title) VALUES (?, ?, ?) RETURNING id",
                (f"?{feed_url}", feed_url, feed.title),  # slug は id が決まってから付ける
            ).fetchone()
            slug = slugify(feed.title)
            # all は全番組のフィード(/feeds/all.xml)に使う
            if not slug or slug == "all" or self.channel(slug):
                slug = f"ch-{channel_id}"
            self.conn.execute("UPDATE channels SET slug = ? WHERE id = ?", (slug, channel_id))
            # 過去の回が全部「新着」にならないよう、最初の取得では印を付けない
            self._store(channel_id, feed, is_new=False)
        return slug

    def update_channel(self, channel_id: int, feed: ParsedFeed) -> None:
        with self.transaction():
            self._store(channel_id, feed, is_new=True)

    def touch_channel(self, channel_id: int) -> None:
        """変更なし(304)だった。"""
        self.conn.execute(
            "UPDATE channels SET refreshed_at = ?, refresh_error = NULL WHERE id = ?",
            (int(time.time()), channel_id),
        )

    def set_refresh_error(self, channel_id: int, error: str) -> None:
        self.conn.execute("UPDATE channels SET refresh_error = ? WHERE id = ?", (error, channel_id))

    def _store(self, channel_id: int, feed: ParsedFeed, is_new: bool) -> None:
        """取得した番組と回を書き込む。フィードから消えた回には触らない。"""
        self.conn.execute(
            """UPDATE channels SET title = ?1, description = ?2,
                 description_ja = CASE WHEN description = ?2 THEN description_ja END,
                 image_url = ?3, etag = ?4, last_modified = ?5, refreshed_at = ?6,
                 refresh_error = NULL WHERE id = ?7""",
            (
                feed.title,
                feed.description,
                feed.image_url,
                feed.etag,
                feed.last_modified,
                int(time.time()),
                channel_id,
            ),
        )
        self.conn.executemany(
            """INSERT INTO episodes (channel_id, guid, title, description, published_at, duration,
                                     audio_url, image_url, transcript_url, is_new,
                                     want_ja, page_url)
               VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?10, ?11)
               ON CONFLICT (channel_id, guid) DO UPDATE SET
                 -- 説明は取得のたびに変わる番組があるので、題名が変わったときだけ訳し直す
                 title_ja = CASE WHEN title = excluded.title THEN title_ja END,
                 title = excluded.title, description = excluded.description,
                 published_at = excluded.published_at, duration = excluded.duration,
                 audio_url = excluded.audio_url, image_url = excluded.image_url,
                 transcript_url = excluded.transcript_url, page_url = excluded.page_url""",
            [
                (
                    channel_id,
                    e.guid,
                    e.title,
                    e.description,
                    e.published_at,
                    e.duration,
                    e.audio_url,
                    e.image_url,
                    e.transcript_url,
                    is_new,
                    e.page_url,
                )
                for e in feed.episodes
            ],
        )

    # ---- 回 ----

    def episode(self, episode_id: int) -> sqlite3.Row | None:
        return self.conn.execute(EPISODES + "WHERE e.id = ?", (episode_id,)).fetchone()

    def episode_slugs(self) -> dict[int, str]:
        """回の id から番組の slug を引く表。"""
        return dict(
            self.conn.execute(
                "SELECT e.id, c.slug FROM episodes e JOIN channels c ON c.id = e.channel_id"
            ).fetchall()
        )

    def in_state(self, state: str, channel_id: int | None = None) -> list[sqlite3.Row]:
        """その状態の回。待っている回は、処理する順に並ぶ。"""
        return self.conn.execute(
            EPISODES + "WHERE e.state = ? AND (?2 IS NULL OR e.channel_id = ?2)"
            " ORDER BY e.queue_pos, e.id",
            (state, channel_id),
        ).fetchall()

    def episodes(
        self,
        limit: int,
        channel_id: int | None = None,
        show: str = "all",
        after: int | None = None,
        q: str = "",
    ) -> list[sqlite3.Row]:
        """公開日の新しい順。show は SHOW の名前、after はこの id の回の次から。"""
        # q は空白区切りの語。タイトルと説明(原文と訳)に、すべてを含む回に絞る
        words = [re.sub(r"([\\%_])", r"\\\1", w) for w in q.split()]
        columns = ("title", "title_ja", "description", "description_ja")
        text = "(" + " || char(10) || ".join(f"COALESCE(e.{c}, '')" for c in columns) + ")"
        match = "".join(
            f" AND {text} LIKE '%' || ?{n} || '%' ESCAPE '\\'" for n in range(4, 4 + len(words))
        )
        # 件数ではなく回で区切る。読み進める間に回が増えても、抜けや重なりが出ない
        return self.conn.execute(
            EPISODES
            + f"""WHERE (?1 IS NULL OR e.channel_id = ?1) AND {SHOW[show]}{match}
                AND (?2 IS NULL OR (COALESCE(e.published_at, 0), -e.id) <
                     (SELECT COALESCE(published_at, 0), -id FROM episodes WHERE id = ?2))
                ORDER BY COALESCE(e.published_at, 0) DESC, e.id LIMIT ?3""",
            (channel_id, after, limit, *words),
        ).fetchall()

    def done_episodes(self, channel_id: int | None = None) -> list[sqlite3.Row]:
        """変換済みの回。元の公開日時の新しい順。`channel_id` を渡せば、その番組だけ。"""
        return self.conn.execute(
            EPISODES + "WHERE e.state = 'done' AND (?1 IS NULL OR e.channel_id = ?1)"
            " ORDER BY COALESCE(e.published_at, e.converted_at) DESC, e.id",
            (channel_id,),
        ).fetchall()

    def queue_signature(self) -> str:
        """キューの中身が変わったかどうかを見分けるための値。進捗では変わらない。"""
        rows = self.conn.execute(
            """SELECT id, state, queue_pos FROM episodes
               WHERE state IN ('queued', 'converting', 'failed') ORDER BY id"""
        ).fetchall()
        return repr([tuple(r) for r in rows])

    # ---- 新着の印 ----

    def count_new(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM episodes WHERE is_new").fetchone()[0]

    def mark_seen(self, episode_id: int | None = None) -> None:
        """1つの回か、すべての回を確認済みにする。"""
        self.conn.execute(
            "UPDATE episodes SET is_new = 0 WHERE is_new AND (?1 IS NULL OR id = ?1)", (episode_id,)
        )

    # ---- タイトルと説明の翻訳 ----

    def want_ja(self, episode_ids: list[int], retry: bool = False) -> None:
        """訳すように頼む。前に訳せなかった回は、retry のときだけ頼み直す。"""
        self.conn.executemany(
            """UPDATE episodes SET want_ja = 1
               WHERE id = ? AND title_ja IS NULL AND (want_ja = 0 OR ?)""",
            [(i, retry) for i in episode_ids],
        )

    def untranslated_channels(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM channels WHERE description_ja IS NULL AND description != ''"
        ).fetchall()

    def untranslated_episodes(self, limit: int) -> list[sqlite3.Row]:
        """変換に入れた回を先に、あとは新しい順に。"""
        return self.conn.execute(
            EPISODES + f"WHERE {PENDING}"
            " ORDER BY e.state = 'none', e.published_at DESC, e.id LIMIT ?",
            (limit,),
        ).fetchall()

    def set_channel_ja(self, channel: sqlite3.Row, description: str) -> None:
        """訳している間に説明が変わっていたら、何もしない(もう一度訳される)。"""
        self.conn.execute(
            "UPDATE channels SET description_ja = ? WHERE id = ? AND description = ?",
            (description, channel["id"], channel["description"]),
        )

    def set_episode_ja(self, episode: sqlite3.Row, title: str, description: str) -> None:
        """訳している間に題名が変わっていたら、何もしない(もう一度訳される)。"""
        self.conn.execute(
            """UPDATE episodes SET title_ja = ?, description_ja = ?, want_ja = 0
               WHERE id = ? AND title = ?""",
            (title, description, episode["id"], episode["title"]),
        )
        self.ja_rev += 1

    def fail_translation(self, episode_id: int) -> None:
        self.conn.execute("UPDATE episodes SET want_ja = -1 WHERE id = ?", (episode_id,))
        self.ja_rev += 1

    # ---- 状態の移り変わり ----

    def enqueue(self, episode_id: int) -> bool:
        """変換・再試行。キューの末尾に加える。"""
        cur = self.conn.execute(
            f"""UPDATE episodes SET state = 'queued', queue_pos = {TAIL}, error = NULL, is_new = 0
                WHERE id = ? AND state IN ('none', 'failed')""",
            (episode_id,),
        )
        return cur.rowcount == 1

    def cancel(self, episode_id: int) -> bool:
        """キューから外す。途中データは残るので、また変換に入れれば続きから始まる。"""
        cur = self.conn.execute(
            "UPDATE episodes SET state = 'none', queue_pos = NULL WHERE id = ? AND state = 'queued'",
            (episode_id,),
        )
        return cur.rowcount == 1

    def move_to_head(self, episode_id: int) -> bool:
        """キューの先頭に移す。"""
        cur = self.conn.execute(
            f"UPDATE episodes SET queue_pos = {HEAD} WHERE id = ? AND state = 'queued'",
            (episode_id,),
        )
        return cur.rowcount == 1

    def take_next(self) -> sqlite3.Row | None:
        """キューの先頭の回を「変換中」にして返す。"""
        with self.transaction():
            row = self.conn.execute(
                EPISODES + "WHERE e.state = 'queued' ORDER BY e.queue_pos LIMIT 1"
            ).fetchone()
            if row:
                self.conn.execute(
                    "UPDATE episodes SET state = 'converting', queue_pos = NULL WHERE id = ?",
                    (row["id"],),
                )
        return row

    def requeue_converting(self) -> None:
        """変換中の回をキューの先頭に戻す。変換が終わっていれば何もしない。"""
        self.conn.execute(
            f"""UPDATE episodes SET state = 'queued', queue_pos = {HEAD}, error = NULL
                WHERE state = 'converting'"""
        )

    def set_progress(self, episode_id: int, stage: str, progress: str | None) -> None:
        self.conn.execute(
            "UPDATE episodes SET stage = ?, progress = ?, error = NULL WHERE id = ?",
            (stage, progress, episode_id),
        )

    def set_waiting(self, episode_id: int, reason: str | None) -> None:
        """変換中なのに進まない理由。失敗ではない。"""
        self.conn.execute(
            "UPDATE episodes SET error = ? WHERE id = ? AND state = 'converting'",
            (reason, episode_id),
        )

    def finish(
        self,
        episode_id: int,
        *,
        fallback: bool,
        duration: float,
        size: int,
        seconds: float | None = None,
    ) -> None:
        """「変換済み」にする。"""
        self.conn.execute(
            """UPDATE episodes SET state = 'done', fallback = ?, converted_at = ?, ja_duration = ?,
               ja_bytes = ?, convert_seconds = ?, stage = NULL, progress = NULL, error = NULL
               WHERE id = ? AND state = 'converting'""",
            (fallback, int(time.time()), duration, size, seconds, episode_id),
        )

    def convert_ratios(self, count: int = 3) -> list[float]:
        """最近の count 話の変換にかかった時間の、元の長さに対する倍率。"""
        rows = self.conn.execute(
            """SELECT convert_seconds / duration AS ratio FROM episodes
               WHERE state = 'done' AND convert_seconds > 0 AND duration > 0
               ORDER BY converted_at DESC LIMIT ?""",
            (count,),
        )
        return [r["ratio"] for r in rows]

    def fail(self, episode_id: int, error: str) -> None:
        """「失敗」にして、理由を残す。"""
        self.conn.execute(
            "UPDATE episodes SET state = 'failed', error = ? WHERE id = ? AND state = 'converting'",
            (error, episode_id),
        )

    # ---- 削除。ファイルを消した後に呼ぶ ----

    def forget_work(self, episode_id: int) -> None:
        """途中データを消した。待っている回は順番を残し、失敗した回は「未変換」に戻す。"""
        self.conn.execute(
            """UPDATE episodes SET stage = NULL, progress = NULL, error = NULL,
               state = CASE state WHEN 'failed' THEN 'none' ELSE state END WHERE id = ?""",
            (episode_id,),
        )

    def reset_episodes(self, column: str, value: int) -> None:
        """変換の結果と途中経過をすべて忘れ、「未変換」に戻す。column は id か channel_id。"""
        assert column in ("id", "channel_id")
        self.conn.execute(
            f"""UPDATE episodes SET state = 'none', queue_pos = NULL, stage = NULL, progress = NULL,
                error = NULL, fallback = 0, converted_at = NULL, ja_duration = NULL,
                ja_bytes = NULL WHERE {column} = ?""",
            (value,),
        )
