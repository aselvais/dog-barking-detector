"""The bark log, stored in a SQLite database (data/barks.db).

Tables
  episodes        one row per barking episode
  labels          the dog you assigned to a clip with `bark label`
Views
  daily_summary   per day and dog: episodes, barks, minutes, night episodes, loudness
  hourly_summary  per hour of the day and dog

Query it with `bark query "SELECT ..."`, the `sqlite3` command line tool, or any SQLite
app (e.g. DB Browser for SQLite). The database can be read while the detector runs.
"""

from __future__ import annotations

import csv
import sqlite3
from contextlib import closing
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS episodes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    start_time      TEXT    NOT NULL,  -- 'YYYY-MM-DD HH:MM:SS', local time, first bark
    end_time        TEXT    NOT NULL,  -- last bark
    date            TEXT    NOT NULL,  -- 'YYYY-MM-DD'
    weekday         TEXT    NOT NULL,  -- 'Monday' ...
    time            TEXT    NOT NULL,  -- 'HH:MM:SS'
    hour            INTEGER NOT NULL,  -- 0..23
    duration_s      REAL    NOT NULL,  -- seconds from first to last bark
    barks           INTEGER NOT NULL,  -- number of individual barks
    peak_dba        REAL    NOT NULL,  -- loudest moment, dB(A), 125 ms 'Fast'
    leq_dba         REAL    NOT NULL,  -- average (energy) level, dB(A)
    dog             TEXT    NOT NULL,  -- dog id from config, 'unknown' or 'not_a_dog'
    dog_name        TEXT    NOT NULL,
    dog_confidence  REAL    NOT NULL,  -- 0..1 (1 = labelled by you)
    detector_score  REAL    NOT NULL,  -- 0..1, how sure the AI is that it is a dog
    night           INTEGER NOT NULL,  -- 1 if it started in the configured night period
    clip            TEXT               -- WAV clip, relative to the clips folder (NULL if not saved)
);
CREATE INDEX IF NOT EXISTS idx_episodes_start ON episodes(start_time);
CREATE INDEX IF NOT EXISTS idx_episodes_dog   ON episodes(dog, date);
CREATE INDEX IF NOT EXISTS idx_episodes_clip  ON episodes(clip);

CREATE TABLE IF NOT EXISTS labels (
    clip        TEXT PRIMARY KEY,      -- same as episodes.clip
    label       TEXT NOT NULL,         -- dog id, 'not_a_dog' or 'mixed'
    labelled_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE VIEW IF NOT EXISTS daily_summary AS
SELECT date, weekday, dog, dog_name,
       COUNT(*)                      AS episodes,
       SUM(barks)                    AS barks,
       ROUND(SUM(duration_s) / 60, 1) AS minutes_barking,
       SUM(night)                    AS night_episodes,
       MAX(peak_dba)                 AS max_peak_dba,
       ROUND(AVG(leq_dba), 1)        AS avg_leq_dba
FROM episodes
WHERE dog NOT IN ('not_a_dog', 'mixed')
GROUP BY date, dog
ORDER BY date, dog;

CREATE VIEW IF NOT EXISTS hourly_summary AS
SELECT hour, dog, dog_name,
       COUNT(*)   AS episodes,
       SUM(barks) AS barks,
       MAX(peak_dba) AS max_peak_dba
FROM episodes
WHERE dog NOT IN ('not_a_dog', 'mixed')
GROUP BY hour, dog
ORDER BY hour, dog;
"""

COLUMNS = ["start_time", "end_time", "date", "weekday", "time", "hour", "duration_s", "barks",
           "peak_dba", "leq_dba", "dog", "dog_name", "dog_confidence", "detector_score", "night", "clip"]


def connect(db: Path) -> sqlite3.Connection:
    """Open (and create if needed) the database."""
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db), timeout=30)
    conn.row_factory = sqlite3.Row
    # WAL lets you read/query the database while the detector is writing to it.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def append(db: Path, row: dict) -> int:
    with closing(connect(db)) as conn, conn:
        cur = conn.execute(
            f"INSERT INTO episodes ({', '.join(COLUMNS)}) VALUES ({', '.join('?' for _ in COLUMNS)})",
            [row.get(c) for c in COLUMNS])
        return int(cur.lastrowid)


def episodes(db: Path, since: str | None = None, dogs_only: bool = False) -> list[dict]:
    """All episodes (oldest first), optionally from date `since` ('YYYY-MM-DD')."""
    sql = "SELECT * FROM episodes WHERE 1=1"
    args: list = []
    if since:
        sql += " AND date >= ?"
        args.append(since)
    if dogs_only:
        sql += " AND dog NOT IN ('not_a_dog', 'mixed')"
    with closing(connect(db)) as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY start_time", args)]


def update_identification(db: Path, updates: list[tuple[str, str, str, float]]) -> int:
    """updates: (clip, dog, dog_name, confidence). Returns the number of rows whose dog changed."""
    with closing(connect(db)) as conn, conn:
        changed = 0
        for clip, dog, name, conf in updates:
            changed += conn.execute("UPDATE episodes SET dog=?, dog_name=?, dog_confidence=? "
                                    "WHERE clip=? AND dog<>?", (dog, name, round(conf, 2), clip, dog)).rowcount
            conn.execute("UPDATE episodes SET dog_confidence=? WHERE clip=?", (round(conf, 2), clip))
        return changed


def read_labels(db: Path) -> dict[str, str]:
    with closing(connect(db)) as conn:
        return {r["clip"]: r["label"] for r in conn.execute("SELECT clip, label FROM labels")}


def set_label(db: Path, clip: str, label: str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute("INSERT INTO labels (clip, label) VALUES (?, ?) "
                     "ON CONFLICT(clip) DO UPDATE SET label=excluded.label, "
                     "labelled_at=datetime('now', 'localtime')", (clip, label))


def delete_label(db: Path, clip: str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute("DELETE FROM labels WHERE clip=?", (clip,))


def import_labels(db: Path, other_db: Path) -> int:
    """Copy the labels from another bark database (e.g. one you labelled on a laptop)."""
    labels = read_labels(other_db)
    for clip, label in labels.items():
        set_label(db, clip, label)
    return len(labels)


def query(db: Path, sql: str) -> tuple[list[str], list[tuple]]:
    """Run a read-only query (the database can't be modified through this)."""
    connect(db).close()  # make sure tables and views exist
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)) as conn:
        cur = conn.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        return cols, cur.fetchall()


def export_csv(db: Path, out: Path, sql: str = "SELECT * FROM episodes ORDER BY start_time") -> int:
    cols, rows = query(db, sql)
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    return len(rows)
