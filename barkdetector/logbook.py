"""The bark log, stored in a SQLite database (data/barks.db).

Tables
  episodes        one row per barking episode
  labels          the dog you assigned to a clip with `bark label`
  sound_events    every sound heard (speech, traffic, birds, dogs...), see sounds.py; no audio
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

CREATE TABLE IF NOT EXISTS sound_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    start_time      TEXT    NOT NULL,  -- 'YYYY-MM-DD HH:MM:SS', local time
    end_time        TEXT    NOT NULL,
    date            TEXT    NOT NULL,  -- 'YYYY-MM-DD'
    hour            INTEGER NOT NULL,  -- 0..23
    minute          INTEGER NOT NULL,  -- 0..59
    duration_s      REAL    NOT NULL,
    sound           TEXT    NOT NULL,  -- main sound, YAMNet class name ('Speech', 'Car', 'Dog', ...)
    category        TEXT    NOT NULL,  -- dog, people, vehicles, animals, music, weather, things, background
    windows         INTEGER NOT NULL,  -- number of 0.5 s analysis windows
    peak_dba        REAL    NOT NULL,
    avg_dba         REAL    NOT NULL,
    max_dog_score   REAL    NOT NULL   -- 0..1
);
CREATE INDEX IF NOT EXISTS idx_sound_events_start ON sound_events(start_time);
CREATE INDEX IF NOT EXISTS idx_sound_events_date  ON sound_events(date, category);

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


SOUND_COLUMNS = ["start_time", "end_time", "date", "hour", "minute", "duration_s", "sound", "category",
                 "windows", "peak_dba", "avg_dba", "max_dog_score"]


def append_sounds(db: Path, rows: list[dict]) -> None:
    """Add sound events (batched: the detector writes them every few seconds)."""
    if not rows:
        return
    with closing(connect(db)) as conn, conn:
        conn.executemany(
            f"INSERT INTO sound_events ({', '.join(SOUND_COLUMNS)}) VALUES ({', '.join('?' for _ in SOUND_COLUMNS)})",
            [[r.get(c) for c in SOUND_COLUMNS] for r in rows])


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


# ---------------------------------------------------------------------- backup / move to another machine
# A backup .zip holds barks.db, the clips (clips/YYYY-MM-DD/*.wav) and dog_model.json. Importing a
# backup, a barks.db or a CSV *merges* it into this database: rows that are already there (same
# start/end time) are skipped, so importing the same file twice is harmless.

EPISODE_KEY = "start_time = ? AND end_time = ?"
SOUND_KEY = "start_time = ? AND end_time = ? AND sound = ?"


def snapshot(db: Path, out: Path) -> None:
    """A consistent single-file copy of the database, safe while the detector is writing."""
    with closing(connect(db)) as src, closing(sqlite3.connect(str(out))) as dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")  # one self-contained file, no -wal next to it


def write_backup_zip(db: Path, clips_dir: Path, model: Path, out: Path) -> None:
    import tempfile
    import zipfile

    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "barks.db"
        snapshot(db, snap)
        with zipfile.ZipFile(out, "w") as z:
            z.write(snap, "barks.db", compress_type=zipfile.ZIP_DEFLATED)
            if model.is_file():
                z.write(model, "dog_model.json", compress_type=zipfile.ZIP_DEFLATED)
            if clips_dir.is_dir():
                for f in sorted(clips_dir.rglob("*.wav")):  # WAV hardly compresses: store
                    z.write(f, "clips/" + f.relative_to(clips_dir).as_posix(), compress_type=zipfile.ZIP_STORED)


def _clean(v):
    return None if v == "" else v


def merge(db: Path, episodes: list[dict] = (), sounds: list[dict] = (), labels: list[dict] = ()) -> dict:
    """Add rows that aren't in the database yet. Existing labels are kept (yours win)."""
    added = {"episodes": 0, "sounds": 0, "labels": 0}
    with closing(connect(db)) as conn, conn:
        for r in episodes:
            r = {k: _clean(v) for k, v in r.items()}
            if conn.execute(f"SELECT 1 FROM episodes WHERE {EPISODE_KEY}", (r["start_time"], r["end_time"])).fetchone():
                continue
            conn.execute(f"INSERT INTO episodes ({', '.join(COLUMNS)}) VALUES ({', '.join('?' for _ in COLUMNS)})",
                         [r.get(c) for c in COLUMNS])
            added["episodes"] += 1
        for r in sounds:
            r = {k: _clean(v) for k, v in r.items()}
            if conn.execute(f"SELECT 1 FROM sound_events WHERE {SOUND_KEY}",
                            (r["start_time"], r["end_time"], r["sound"])).fetchone():
                continue
            conn.execute(f"INSERT INTO sound_events ({', '.join(SOUND_COLUMNS)}) "
                         f"VALUES ({', '.join('?' for _ in SOUND_COLUMNS)})", [r.get(c) for c in SOUND_COLUMNS])
            added["sounds"] += 1
        for r in labels:
            if not r.get("clip") or not r.get("label"):
                continue
            cur = conn.execute("INSERT OR IGNORE INTO labels (clip, label, labelled_at) "
                               "VALUES (?, ?, COALESCE(?, datetime('now', 'localtime')))",
                               (r["clip"], r["label"], _clean(r.get("labelled_at"))))
            added["labels"] += cur.rowcount
    return added


def _read_db(path: Path) -> dict:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "episodes" not in tables:
            raise ValueError("this is not a bark database (no episodes table)")
        get = lambda t: [dict(r) for r in conn.execute(f"SELECT * FROM {t}")] if t in tables else []  # noqa: E731
        return {"episodes": get("episodes"), "sounds": get("sound_events"), "labels": get("labels")}


def _read_csv(path: Path) -> dict:
    """An episodes, sounds or labels CSV, as exported by the dashboard or `bark export`."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    cols = set(rows[0]) if rows else set()
    if {"start_time", "end_time", "dog", "barks"} <= cols:
        labels = [{"clip": r["clip"], "label": r["label"]} for r in rows if r.get("label") and r.get("clip")]
        return {"episodes": rows, "sounds": [], "labels": labels}
    if {"start_time", "end_time", "sound", "category"} <= cols:
        return {"episodes": [], "sounds": rows, "labels": []}
    if {"clip", "label"} <= cols:
        return {"episodes": [], "sounds": [], "labels": rows}
    raise ValueError("unrecognised CSV: expected a bark log, sounds or labels export")


def import_file(db: Path, path: Path, clips_dir: Path, model: Path) -> dict:
    """Merge a backup .zip, a barks.db or a CSV into this database. Returns what was added."""
    import tempfile
    import zipfile

    with open(path, "rb") as f:
        head = f.read(16)
    if head.startswith(b"PK"):
        result = {"clips": 0, "model": False}
        clips_root = clips_dir.resolve()
        with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as tmp:
            names = set(z.namelist())
            if "barks.db" not in names:
                raise ValueError("this zip is not a bark backup (no barks.db inside)")
            z.extract("barks.db", tmp)
            result |= merge(db, **_read_db(Path(tmp) / "barks.db"))
            for name in names:
                if not (name.startswith("clips/") and name.lower().endswith(".wav")):
                    continue
                dest = (clips_root / name[len("clips/"):]).resolve()
                if clips_root not in dest.parents or dest.exists():
                    continue  # outside the clips folder, or already there
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(name) as src, open(dest, "wb") as out:
                    while chunk := src.read(1 << 20):
                        out.write(chunk)
                result["clips"] += 1
            if "dog_model.json" in names and not model.exists():  # don't replace a model trained here
                model.parent.mkdir(parents=True, exist_ok=True)
                model.write_bytes(z.read("dog_model.json"))
                result["model"] = True
        return result
    if head.startswith(b"SQLite format 3"):
        return merge(db, **_read_db(path))
    return merge(db, **_read_csv(path))
