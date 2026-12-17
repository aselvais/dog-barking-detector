"""Web dashboard: live activity, the bark log (with clip playback and labelling) and reports.

Standard library only. Started by `bark run` (with the live view) or `bark web` (log and
reports only). Pages are in barkdetector/webui/.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import mimetypes
import queue
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import zipfile
from contextlib import closing
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__, logbook
from .config import Config
from .identify import NOT_A_DOG
from .live import LiveState
from .sounds import CATEGORIES, CATEGORY_NAMES

log = logging.getLogger("barkdetector")

UI_DIR = Path(__file__).parent / "webui"
MIXED = "mixed"
MAX_UPLOAD = 4 << 30  # 4 GB: a backup with months of clips
NON_DOGS = (NOT_A_DOG, MIXED)
SORTS = {"newest": "e.start_time DESC", "oldest": "e.start_time ASC", "loudest": "e.peak_dba DESC",
         "longest": "e.duration_s DESC", "most_barks": "e.barks DESC"}


class _Training:
    """One background training run at a time; its printed output is shown in the browser."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.output = ""
        self.finished: float | None = None
        self.ok: bool | None = None

    def start(self, cfg: Config, live: LiveState | None) -> bool:
        with self.lock:
            if self.running:
                return False
            self.running, self.output, self.ok = True, "", None
        threading.Thread(target=self._run, args=(cfg, live), daemon=True).start()
        return True

    def _run(self, cfg: Config, live: LiveState | None) -> None:
        from . import tools

        buf = io.StringIO()
        ok = False
        try:
            with contextlib.redirect_stdout(buf):
                tools.train(cfg, update_log=True)
            ok = True
            if live:
                live.reload_model.set()
        except SystemExit as e:  # train() exits with a message when there are too few labels
            buf.write(f"\n{e.code}" if isinstance(e.code, str) else "")
        except Exception as e:  # noqa: BLE001 - show any failure in the browser
            log.exception("Training failed")
            buf.write(f"\nTraining failed: {e}")
        with self.lock:
            self.running, self.output, self.ok, self.finished = False, buf.getvalue().strip(), ok, time.time()

    def state(self) -> dict:
        with self.lock:
            return {"running": self.running, "output": self.output, "ok": self.ok, "finished": self.finished}


def _date_range(qs: dict) -> tuple[str, str]:
    """from/to as 'YYYY-MM-DD' (inclusive). Default: the last 30 days."""
    today = date.today()
    to = _one(qs, "to") or today.isoformat()
    frm = _one(qs, "from") or (date.fromisoformat(to) - timedelta(days=29)).isoformat()
    date.fromisoformat(frm), date.fromisoformat(to)  # validate
    return frm, to


def _one(qs: dict, key: str, default: str = "") -> str:
    return (qs.get(key) or [default])[0].strip()


def _episode_filters(qs: dict) -> tuple[str, list]:
    where, args = ["1=1"], []
    frm, to = _one(qs, "from"), _one(qs, "to")
    if frm:
        where.append("e.date >= ?")
        args.append(date.fromisoformat(frm).isoformat())
    if to:
        where.append("e.date <= ?")
        args.append(date.fromisoformat(to).isoformat())
    dog = _one(qs, "dog")
    if dog == "dogs":
        where.append(f"e.dog NOT IN {NON_DOGS!r}")
    elif dog:
        where.append("e.dog = ?")
        args.append(dog)
    if _one(qs, "night") == "1":
        where.append("e.night = 1")
    if _one(qs, "unlabelled") == "1":
        where.append("l.label IS NULL AND e.clip IS NOT NULL")
    min_db = _one(qs, "min_db")
    if min_db:
        where.append("e.peak_dba >= ?")
        args.append(float(min_db))
    return " AND ".join(where), args


def _sound_filters(qs: dict) -> tuple[str, list]:
    where, args = ["1=1"], []
    for key, op in (("from", ">="), ("to", "<=")):
        if _one(qs, key):
            where.append(f"date {op} ?")
            args.append(date.fromisoformat(_one(qs, key)).isoformat())
    if _one(qs, "category"):
        where.append("category = ?")
        args.append(_one(qs, "category"))
    if _one(qs, "sound"):
        where.append("sound LIKE ?")
        args.append(f"%{_one(qs, 'sound')}%")
    if _one(qs, "min_db"):
        where.append("peak_dba >= ?")
        args.append(float(_one(qs, "min_db")))
    return " AND ".join(where), args


class Api:
    def __init__(self, cfg: Config, live: LiveState | None):
        self.cfg, self.live = cfg, live
        self.db = cfg.path("storage", "db_path")
        self.clips = cfg.path("storage", "clips_dir").resolve()
        self.model = cfg.path("identification", "model_path")
        self.training = _Training()
        logbook.connect(self.db).close()  # create the database if needed

    def conn(self):
        return closing(logbook.connect(self.db))

    # ------------------------------------------------------------------ GET
    def info(self, qs: dict) -> dict:
        model = self.cfg.path("identification", "model_path")
        return {
            "version": __version__,
            "dogs": [{"id": d["id"], "name": d["name"]} for d in self.cfg["dogs"]],
            "night": [self.cfg["report"]["night_start"], self.cfg["report"]["night_end"]],
            "live": self.live is not None,
            "min_level_db": float(self.cfg["detection"]["min_level_db"]),
            "score_threshold": float(self.cfg["detection"]["score_threshold"]),
            "model_trained": model.exists(),
            "model_date": datetime.fromtimestamp(model.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            if model.exists() else None,
            "today": date.today().isoformat(),
            "sound_categories": [{"id": c, "name": CATEGORY_NAMES[c]} for c in CATEGORIES],
            "record_sounds": bool(self.cfg["storage"]["record_sounds"]),
        }

    def live_snapshot(self, qs: dict) -> dict:
        if not self.live:
            return {"live": False}
        snap = self.live.snapshot()
        today = date.today().isoformat()
        with self.conn() as c:
            snap["today"] = [dict(r) for r in c.execute(
                "SELECT dog, COUNT(*) AS episodes, SUM(barks) AS barks, ROUND(SUM(duration_s)) AS seconds,"
                " MAX(peak_dba) AS max_peak FROM episodes WHERE date = ? GROUP BY dog", (today,))]
            last = c.execute("SELECT * FROM episodes WHERE dog NOT IN (?, ?) ORDER BY start_time DESC LIMIT 1",
                             NON_DOGS).fetchone()
            snap["last"] = dict(last) if last else None
            snap["recent"] = [dict(r) for r in c.execute(
                "SELECT e.*, l.label FROM episodes e LEFT JOIN labels l ON l.clip = e.clip "
                "ORDER BY e.start_time DESC LIMIT 8")]
        snap["live"] = True
        return snap

    def episodes(self, qs: dict) -> dict:
        where, args = _episode_filters(qs)
        order = SORTS.get(_one(qs, "sort", "newest"), SORTS["newest"])
        limit = max(1, min(500, int(_one(qs, "limit", "50"))))
        offset = max(0, int(_one(qs, "offset", "0")))
        base = f"FROM episodes e LEFT JOIN labels l ON l.clip = e.clip WHERE {where}"
        with self.conn() as c:
            total = c.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
            rows = [dict(r) for r in c.execute(
                f"SELECT e.*, l.label {base} ORDER BY {order} LIMIT ? OFFSET ?", [*args, limit, offset])]
        return {"total": total, "rows": rows, "limit": limit, "offset": offset}

    def report(self, qs: dict) -> dict:
        if _one(qs, "from") == "all":  # from the first logged event
            with self.conn() as c:
                first = c.execute("SELECT MIN(date) FROM episodes").fetchone()[0]
            qs = {**qs, "from": [first or date.today().isoformat()]}
        frm, to = _date_range(qs)
        args = (frm, to, *NON_DOGS)
        flt = "date >= ? AND date <= ? AND dog NOT IN (?, ?)"
        with self.conn() as c:
            q = lambda sql: [dict(r) for r in c.execute(sql, args)]  # noqa: E731
            totals = q(f"""SELECT dog, COUNT(*) AS episodes, SUM(barks) AS barks,
                    ROUND(SUM(duration_s)/60.0, 1) AS minutes, SUM(night) AS night_episodes,
                    ROUND(SUM(CASE WHEN night=1 THEN duration_s ELSE 0 END)/60.0, 1) AS night_minutes,
                    MAX(peak_dba) AS max_peak, ROUND(AVG(peak_dba), 1) AS avg_peak,
                    COUNT(DISTINCT date) AS days_with_barking,
                    MIN(start_time) AS first, MAX(start_time) AS last
                    FROM episodes WHERE {flt} GROUP BY dog""")
            daily = q(f"""SELECT date, dog, COUNT(*) AS episodes, SUM(barks) AS barks,
                    ROUND(SUM(duration_s)/60.0, 2) AS minutes, MAX(peak_dba) AS max_peak
                    FROM episodes WHERE {flt} GROUP BY date, dog ORDER BY date""")
            hourly = q(f"""SELECT hour, dog, COUNT(*) AS episodes, SUM(barks) AS barks,
                    ROUND(SUM(duration_s)/60.0, 2) AS minutes
                    FROM episodes WHERE {flt} GROUP BY hour, dog""")
            heat = q(f"""SELECT CAST(strftime('%w', date) AS INTEGER) AS wd, hour, COUNT(*) AS episodes,
                    SUM(barks) AS barks, ROUND(SUM(duration_s)/60.0, 2) AS minutes
                    FROM episodes WHERE {flt} GROUP BY wd, hour""")
            loudest = [dict(r) for r in c.execute(
                """SELECT e.*, l.label FROM episodes e LEFT JOIN labels l ON l.clip = e.clip
                    WHERE e.date >= ? AND e.date <= ? AND e.dog NOT IN (?, ?)
                    ORDER BY e.peak_dba DESC LIMIT 10""", args)]
            longest = [dict(r) for r in c.execute(
                """SELECT e.*, l.label FROM episodes e LEFT JOIN labels l ON l.clip = e.clip
                    WHERE e.date >= ? AND e.date <= ? AND e.dog NOT IN (?, ?)
                    ORDER BY e.duration_s DESC LIMIT 10""", args)]
            sargs = (frm, to)
            sound_daily = [dict(r) for r in c.execute(
                """SELECT date, category, COUNT(*) AS events, ROUND(SUM(duration_s)/60.0, 2) AS minutes
                   FROM sound_events WHERE date >= ? AND date <= ? GROUP BY date, category""", sargs)]
            sound_hourly = [dict(r) for r in c.execute(
                """SELECT hour, category, COUNT(*) AS events, ROUND(SUM(duration_s)/60.0, 2) AS minutes
                   FROM sound_events WHERE date >= ? AND date <= ? GROUP BY hour, category""", sargs)]
            sound_types = [dict(r) for r in c.execute(
                """SELECT sound, category, COUNT(*) AS events, ROUND(SUM(duration_s)/60.0, 2) AS minutes,
                   MAX(peak_dba) AS max_peak, ROUND(AVG(avg_dba), 1) AS avg_dba,
                   COUNT(DISTINCT date) AS days, MAX(start_time) AS last
                   FROM sound_events WHERE date >= ? AND date <= ?
                   GROUP BY sound ORDER BY minutes DESC LIMIT 40""", sargs)]
        days = (date.fromisoformat(to) - date.fromisoformat(frm)).days + 1
        return {"from": frm, "to": to, "days": days, "totals": totals, "daily": daily, "hourly": hourly,
                "heatmap": heat, "loudest": loudest, "longest": longest,
                "sound_daily": sound_daily, "sound_hourly": sound_hourly, "sound_types": sound_types}

    def day(self, qs: dict) -> dict:
        """One day, minute by minute: barks per dog and sounds per category."""
        day = date.fromisoformat(_one(qs, "date") or date.today().isoformat()).isoformat()
        with self.conn() as c:
            minutes = [dict(r) for r in c.execute(
                """SELECT CAST(substr(time, 1, 2) AS INTEGER) * 60 + CAST(substr(time, 4, 2) AS INTEGER) AS m,
                   dog, COUNT(*) AS episodes, SUM(barks) AS barks, ROUND(SUM(duration_s), 1) AS seconds,
                   MAX(peak_dba) AS max_peak
                   FROM episodes WHERE date = ? AND dog NOT IN (?, ?) GROUP BY m, dog""", (day, *NON_DOGS))]
            sounds = [dict(r) for r in c.execute(
                """SELECT hour, category, COUNT(*) AS events, ROUND(SUM(duration_s), 1) AS seconds
                   FROM sound_events WHERE date = ? GROUP BY hour, category""", (day,))]
            top_sounds = [dict(r) for r in c.execute(
                """SELECT sound, category, COUNT(*) AS events, ROUND(SUM(duration_s), 1) AS seconds,
                   MAX(peak_dba) AS max_peak FROM sound_events WHERE date = ?
                   GROUP BY sound ORDER BY seconds DESC LIMIT 15""", (day,))]
            first = c.execute("SELECT MIN(d) FROM (SELECT MIN(date) AS d FROM episodes "
                              "UNION ALL SELECT MIN(date) FROM sound_events)").fetchone()[0]
        return {"date": day, "minutes": minutes, "sounds": sounds, "top_sounds": top_sounds,
                "first_date": first, "today": date.today().isoformat()}

    def sounds(self, qs: dict) -> dict:
        """The sound event log, newest first."""
        w, args = _sound_filters(qs)
        limit = max(1, min(500, int(_one(qs, "limit", "50"))))
        offset = max(0, int(_one(qs, "offset", "0")))
        with self.conn() as c:
            total = c.execute(f"SELECT COUNT(*) FROM sound_events WHERE {w}", args).fetchone()[0]
            rows = [dict(r) for r in c.execute(
                f"SELECT * FROM sound_events WHERE {w} ORDER BY start_time DESC LIMIT ? OFFSET ?",
                [*args, limit, offset])]
        return {"total": total, "rows": rows, "limit": limit, "offset": offset}

    def train_state(self, qs: dict) -> dict:
        st = self.training.state()
        with self.conn() as c:
            st["labels"] = {r["label"]: r["n"] for r in c.execute(
                "SELECT label, COUNT(*) AS n FROM labels GROUP BY label")}
        return st

    def export_sounds_csv(self, qs: dict) -> str:
        where, args = _sound_filters(qs)
        with self.conn() as c:
            cur = c.execute(f"SELECT * FROM sound_events WHERE {where} ORDER BY start_time", args)
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow([d[0] for d in cur.description])
            w.writerows(cur.fetchall())
        return out.getvalue()

    def export_csv(self, qs: dict) -> str:
        where, args = _episode_filters(qs)
        with self.conn() as c:
            cur = c.execute(f"SELECT e.*, l.label FROM episodes e LEFT JOIN labels l ON l.clip = e.clip "
                            f"WHERE {where} ORDER BY e.start_time", args)
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow([d[0] for d in cur.description])
            w.writerows(cur.fetchall())
        return out.getvalue()

    def export_labels_csv(self, qs: dict) -> str:
        with self.conn() as c:
            cur = c.execute("SELECT clip, label, labelled_at FROM labels ORDER BY labelled_at")
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow([d[0] for d in cur.description])
            w.writerows(cur.fetchall())
        return out.getvalue()

    def data_summary(self, qs: dict) -> dict:
        with self.conn() as c:
            one = lambda sql: c.execute(sql).fetchone()[0]  # noqa: E731
            return {"episodes": one("SELECT COUNT(*) FROM episodes"),
                    "sounds": one("SELECT COUNT(*) FROM sound_events"),
                    "labels": one("SELECT COUNT(*) FROM labels"),
                    "first": one("SELECT MIN(d) FROM (SELECT MIN(date) AS d FROM episodes "
                                 "UNION ALL SELECT MIN(date) FROM sound_events)"),
                    "last": one("SELECT MAX(d) FROM (SELECT MAX(date) AS d FROM episodes "
                                "UNION ALL SELECT MAX(date) FROM sound_events)"),
                    "clips": sum(1 for _ in self.clips.rglob("*.wav")) if self.clips.is_dir() else 0,
                    "model": self.model.exists()}

    def import_upload(self, path: Path) -> dict:
        result = logbook.import_file(self.db, path, self.clips, self.model)
        if result.get("model") and self.live:
            self.live.reload_model.set()
        log.info("Imported data: %s", result)
        return result

    # ------------------------------------------------------------------ POST
    def label(self, body: dict) -> dict:
        clip, label = str(body.get("clip") or ""), str(body.get("label") or "")
        with self.conn() as c:
            if not c.execute("SELECT 1 FROM episodes WHERE clip = ?", (clip,)).fetchone():
                raise ValueError("unknown clip")
        if not label:
            logbook.delete_label(self.db, clip)
            return {"ok": True, "label": None}
        if label not in [*self.cfg.dog_ids(), *NON_DOGS]:
            raise ValueError(f"unknown label {label!r}")
        logbook.set_label(self.db, clip, label)
        # Your label wins straight away (as `bark train` / `bark reidentify` would do).
        logbook.update_identification(self.db, [(clip, label, self.cfg.dog_name(label), 1.0)])
        return {"ok": True, "label": label, "dog_name": self.cfg.dog_name(label)}

    def train(self, body: dict) -> dict:
        return {"started": self.training.start(self.cfg, self.live)}

    def listen(self, body: dict) -> dict:
        """{"paused": true, "minutes": 15} pauses listening (minutes optional), {"paused": false} resumes."""
        if not self.live:
            raise ValueError("listening can only be paused when the dashboard runs inside `bark run`")
        minutes = body.get("minutes")
        minutes = float(minutes) if minutes else None
        if minutes is not None and not 0 < minutes <= 7 * 24 * 60:
            raise ValueError("minutes must be between 0 and one week")
        self.live.set_paused(bool(body.get("paused")), minutes)
        return {"ok": True}


def make_handler(api: Api):
    get_routes = {"/api/info": api.info, "/api/live": api.live_snapshot, "/api/episodes": api.episodes,
                  "/api/report": api.report, "/api/train": api.train_state,
                  "/api/day": api.day, "/api/sounds": api.sounds, "/api/data": api.data_summary}
    post_routes = {"/api/label": api.label, "/api/train": api.train, "/api/listen": api.listen}

    class Handler(BaseHTTPRequestHandler):
        server_version = f"bark/{__version__}"

        def log_message(self, fmt, *args):  # quiet: only in verbose mode
            log.debug("web %s - %s", self.address_string(), fmt % args)

        # -------------------------------------------------------------- helpers
        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, default=str).encode(), "application/json; charset=utf-8")

        def _error(self, code: int, msg: str) -> None:
            self._json({"error": msg}, code)

        # -------------------------------------------------------------- GET
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            try:
                if url.path in get_routes:
                    return self._json(get_routes[url.path](qs))
                if url.path == "/api/stream":
                    return self._stream()
                if url.path == "/api/export.csv":
                    name = f"barks_{_one(qs, 'from') or 'all'}_{_one(qs, 'to') or date.today().isoformat()}.csv"
                    return self._send(200, api.export_csv(qs).encode("utf-8"), "text/csv; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="{name}"'})
                if url.path == "/api/sounds.csv":
                    name = f"sounds_{_one(qs, 'from') or 'all'}_{_one(qs, 'to') or date.today().isoformat()}.csv"
                    return self._send(200, api.export_sounds_csv(qs).encode("utf-8"), "text/csv; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="{name}"'})
                if url.path == "/api/labels.csv":
                    return self._send(200, api.export_labels_csv(qs).encode("utf-8"), "text/csv; charset=utf-8",
                                      {"Content-Disposition": 'attachment; filename="labels.csv"'})
                if url.path in ("/api/backup.zip", "/api/backup.db"):
                    return self._backup(url.path.endswith(".zip"))
                if url.path.startswith("/clips/"):
                    return self._clip(unquote(url.path[len("/clips/"):]))
                return self._static(url.path)
            except (ValueError, KeyError) as e:
                return self._error(400, str(e))
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _backup(self, with_clips: bool) -> None:
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "backup"
                if with_clips:
                    logbook.write_backup_zip(api.db, api.clips, api.model, out)
                    ctype, name = "application/zip", f"bark-backup_{stamp}.zip"
                else:
                    logbook.snapshot(api.db, out)
                    ctype, name = "application/vnd.sqlite3", f"barks_{stamp}.db"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(out.stat().st_size))
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if self.command != "HEAD":
                    with open(out, "rb") as f:
                        shutil.copyfileobj(f, self.wfile, 1 << 20)

        def _import(self) -> None:
            """The file is sent as the raw request body (no multipart), streamed to a temp file."""
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return self._error(400, "empty upload")
            if n > MAX_UPLOAD:
                return self._error(413, "file too large")
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "upload"
                with open(path, "wb") as f:
                    left = n
                    while left:
                        chunk = self.rfile.read(min(left, 1 << 20))
                        if not chunk:
                            return self._error(400, "upload interrupted")
                        f.write(chunk)
                        left -= len(chunk)
                try:
                    self._json(api.import_upload(path))
                except (ValueError, KeyError, zipfile.BadZipFile, sqlite3.DatabaseError, UnicodeDecodeError) as e:
                    self._error(400, f"Can't import this file: {e}")

        def _static(self, path: str) -> None:
            name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
            f = (UI_DIR / name).resolve()
            if f.parent != UI_DIR.resolve() or not f.is_file():
                return self._error(404, "not found")
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self._send(200, f.read_bytes(), ctype)

        def _clip(self, rel: str) -> None:
            f = (api.clips / rel).resolve()
            if api.clips not in f.parents or f.suffix.lower() != ".wav" or not f.is_file():
                return self._error(404, "clip not found (it may have been deleted after keep_clips_days)")
            data = f.read_bytes()
            # Range support: Safari won't play audio without it.
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-")
                start = int(a) if a else max(0, len(data) - int(b))
                end = min(int(b), len(data) - 1) if a and b else len(data) - 1
                if start >= len(data):
                    return self._send(416, b"", "audio/wav", {"Content-Range": f"bytes */{len(data)}"})
                return self._send(206, data[start:end + 1], "audio/wav",
                                  {"Content-Range": f"bytes {start}-{end}/{len(data)}", "Accept-Ranges": "bytes"})
            self._send(200, data, "audio/wav", {"Accept-Ranges": "bytes"})

        def _stream(self) -> None:
            """Server-sent events: every analysis window, every new episode, status changes."""
            if not api.live:
                return self._error(404, "live view only with `bark run`")
            q = api.live.subscribe()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.wfile.write(b"retry: 3000\n\n")
                while True:
                    try:
                        data = q.get(timeout=15)
                        self.wfile.write(f"data: {data}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                api.live.unsubscribe(q)

        # -------------------------------------------------------------- POST
        def do_POST(self):
            url = urlparse(self.path)
            # A custom header can't be sent cross-site without CORS approval, so other web
            # pages you visit can't change your labels behind your back.
            if self.headers.get("X-Bark") != "1":
                return self._error(403, "missing X-Bark header")
            if url.path == "/api/import":
                return self._import()
            if url.path not in post_routes:
                return self._error(404, "not found")
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 65536)
                body = json.loads(self.rfile.read(n) or b"{}")
                self._json(post_routes[url.path](body))
            except (ValueError, KeyError) as e:
                self._error(400, str(e))

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _urls(host: str, port: int) -> list[str]:
    if host not in ("0.0.0.0", "::", ""):
        return [f"http://{host}:{port}"]
    urls = [f"http://localhost:{port}"]
    hostname = socket.gethostname()
    if hostname:
        name = hostname if hostname.endswith(".local") else f"{hostname.split('.')[0]}.local"
        urls.append(f"http://{name}:{port}")
    with contextlib.suppress(OSError):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the LAN interface
        urls.append(f"http://{s.getsockname()[0]}:{port}")
        s.close()
    return urls


def make_server(cfg: Config, live: LiveState | None) -> ThreadingHTTPServer:
    host, port = str(cfg["web"]["host"]), int(cfg["web"]["port"])
    try:
        server = _Server((host, port), make_handler(Api(cfg, live)))
    except OSError as e:
        raise SystemExit(f"Can't start the web dashboard on {host}:{port}: {e}. Is another `bark run`/`bark web` "
                         f"already running? Change web: port in config.yaml or set web: enabled: false.")
    log.info("Web dashboard: %s", "  or  ".join(_urls(host, port)))
    return server


def start_in_background(cfg: Config, live: LiveState) -> ThreadingHTTPServer:
    server = make_server(cfg, live)
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    return server


def serve(cfg: Config) -> None:
    """`bark web`: log and reports without listening (e.g. on a laptop with a copy of the data)."""
    server = make_server(cfg, None)
    log.info("Log and reports only; the live view needs `bark run`. Ctrl+C to stop.")
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
