"""Helper commands: list devices, calibrate, label clips, train, re-identify, report."""

from __future__ import annotations

import re
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from . import logbook
from .audio import SR, Downsampler, level_dba, load_for_analysis
from .config import Config
from .features import extract
from .identify import NOT_A_DOG, DogIdentifier, decide

MIXED = "mixed"


# ---------------------------------------------------------------------- devices
def list_devices() -> None:
    import sounddevice as sd

    print(sd.query_devices())
    print("\nPut the index or part of the name in config.yaml -> audio.device")


# ---------------------------------------------------------------------- calibration
def calibrate(cfg: Config, config_path: str | None, reference: float | None, seconds: float) -> None:
    """Live meter; with --reference, measure and store the calibration offset."""
    import sounddevice as sd

    sr, ch = int(cfg["audio"]["samplerate"]), int(cfg["audio"]["channels"])
    offset = float(cfg["audio"]["calibration_offset_db"])
    down = Downsampler(sr // SR, ch)
    chunks: list[np.ndarray] = []
    print("Measuring... (Ctrl+C to stop)" if reference is None else
          f"Keep the reference sound steady for {seconds:.0f} s...")
    t_end = time.time() + seconds if reference is not None else float("inf")
    try:
        with sd.InputStream(device=cfg["audio"]["device"], channels=ch, samplerate=sr, dtype="float32") as s:
            while time.time() < t_end:
                block, _ = s.read(sr)
                x = down.process(block).mean(axis=1)
                raw = level_dba(x, 0.0)
                peak = float(np.abs(block).max())
                if not np.any(block) and len(chunks) >= 3 and not np.any(np.concatenate(chunks)):
                    from .miccheck import silence_help

                    print("\n" + silence_help())
                    return
                print(f"  {raw + offset:6.1f} dB(A)   (raw {raw:6.1f} dBFS(A), peak sample {peak:.2f}"
                      f"{'  CLIPPING - lower the mic gain!' if peak > 0.98 else ''})")
                chunks.append(x)
    except KeyboardInterrupt:
        pass
    if reference is None or not chunks:
        return
    new_offset = calibration_offset(chunks, reference)
    if new_offset is None:
        return
    if config_path and Path(config_path).exists():
        text = Path(config_path).read_text()
        new, n = re.subn(r"(calibration_offset_db:\s*)[-\d.]+", rf"\g<1>{new_offset}", text)
        if n:
            Path(config_path).write_text(new)
            print(f"Saved to {config_path}. {_restart_hint()}")
            return
    print("Put that value in config.yaml under audio: calibration_offset_db")


def calibration_offset(chunks: list[np.ndarray], reference: float) -> float | None:
    """Offset from one-second level readings, ignoring short bursts (a door, a clap, a cough).

    Uses the seconds within 3 dB of the median reading. Returns None (and explains) if the
    sound was not steady enough to calibrate against.
    """
    levels = np.array([level_dba(c, 0.0) for c in chunks])
    med = float(np.median(levels))
    steady = np.abs(levels - med) <= 3.0
    if steady.sum() < max(3, 0.6 * len(levels)):
        print(f"\nNot saved: the sound was not steady (readings ranged from {levels.min():.1f} to "
              f"{levels.max():.1f} dBFS(A)).\nUse a constant sound (fan, steady music, pink noise), keep "
              "quiet, and try again.")
        return None
    raw = level_dba(np.concatenate([c for c, ok in zip(chunks, steady) if ok]), 0.0)
    skipped = int((~steady).sum())
    if skipped:
        print(f"\nIgnored {skipped} second(s) that were more than 3 dB off the steady level "
              "(a knock, voice, etc.).")
    new_offset = round(reference - raw, 1)
    print(f"Measured {raw:.1f} dBFS(A); reference meter said {reference:.1f} dB(A)"
          f" -> calibration_offset_db = {new_offset}")
    return new_offset


def _restart_hint() -> str:
    if sys.platform == "darwin":
        return ("If bark run is running, stop it (Ctrl+C) and start it again; for the login agent: "
                "launchctl kickstart -k gui/$(id -u)/com.barkdetector")
    return "If the service is running, restart it: sudo systemctl restart barkdetector"


# ---------------------------------------------------------------------- labelling
def _player() -> list[str] | None:
    for cmd in (["aplay", "-q"], ["paplay"], ["afplay"], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]):
        if shutil.which(cmd[0]):
            return cmd
    return None


def label(cfg: Config, only_unknown: bool, newest_first: bool, limit: int) -> None:
    db = cfg.path("storage", "db_path")
    rows = [r for r in logbook.episodes(db) if r["clip"]]
    labels = logbook.read_labels(db)
    clips_dir = cfg.path("storage", "clips_dir")
    todo = [r for r in rows if r["clip"] not in labels and (clips_dir / r["clip"]).exists()
            and (not only_unknown or r["dog"] == "unknown")]
    if newest_first:
        todo.reverse()
    todo = todo[:limit] if limit else todo
    player = _player()
    if not todo:
        print("Nothing to label.")
        return
    if player is None:
        print("No audio player found (install alsa-utils). You can still label by listening to the files"
              " on another computer.")

    dogs = cfg["dogs"]
    keys = {str(i + 1): d["id"] for i, d in enumerate(dogs)}
    menu = "  ".join(f"[{k}] {cfg.dog_name(v)}" for k, v in keys.items())
    menu += "  [o] not a dog  [m] several dogs  [r] replay  [s] skip  [q] quit"
    print(f"{len(todo)} clips to label. Tip: label at least 10-20 clips of each dog.\n")

    for i, r in enumerate(todo, 1):
        path = clips_dir / r["clip"]
        print(f"({i}/{len(todo)}) {r['start_time']}  {r['barks']} barks  peak {r['peak_dba']} dB(A)"
              f"  guess: {r['dog_name']} ({r['dog_confidence']:.2f})  {r['clip']}")
        while True:
            if player:
                subprocess.run(player + [str(path)], check=False)
            ans = input(menu + "\n> ").strip().lower()
            if ans == "r":
                continue
            break
        if ans == "q":
            break
        if ans == "s" or ans == "":
            continue
        value = keys.get(ans) or {"o": NOT_A_DOG, "m": MIXED}.get(ans)
        if value is None:
            print("  (unrecognised key, skipped)")
            continue
        logbook.set_label(db, r["clip"], value)
        labels[r["clip"]] = value
    counts = Counter(labels.values())
    print("\nLabels so far: " + ", ".join(f"{k}: {v}" for k, v in counts.items()))
    print("When each dog has 10+ labels, run:  python -m barkdetector train")


# ---------------------------------------------------------------------- training
def _features_for_clip(cfg: Config, path: Path) -> list[float]:
    audio = load_for_analysis(path)
    ch = int(cfg["audio"]["channels"])
    if audio.shape[1] != ch:
        audio = np.repeat(audio.mean(axis=1, keepdims=True), ch, axis=1)
    return extract(audio)["vector"]


def train(cfg: Config, update_log: bool) -> None:
    labels = logbook.read_labels(cfg.path("storage", "db_path"))
    clips_dir = cfg.path("storage", "clips_dir")
    X, y = [], []
    for clip, lab in labels.items():
        if lab == MIXED or not (clips_dir / clip).exists():
            continue
        X.append(_features_for_clip(cfg, clips_dir / clip))
        y.append(lab)
    counts = Counter(y)
    print("Training examples: " + ", ".join(f"{cfg.dog_name(k)}: {v}" for k, v in counts.items()))
    dogs_present = [d for d in cfg.dog_ids() if counts.get(d, 0) >= 3]
    if len(dogs_present) < 1 or len(counts) < 2:
        sys.exit("Need at least 3 labelled clips for at least two categories (e.g. both dogs, or a dog and"
                 " 'not a dog'). Label more clips first.")
    stereo = int(cfg["audio"]["channels"]) == 2
    model = DogIdentifier.train(X, y, stereo, float(cfg["identification"]["direction_weight"]))
    model.save(cfg.path("identification", "model_path"))
    acc = model.leave_one_out_accuracy()
    print(f"Model saved. Estimated accuracy (leave-one-out): {acc:.0%}")
    if acc < 0.8:
        print("Tip: accuracy is low. Label more clips; with two microphones pointing at each neighbour,"
              " direction makes this much easier (audio.channels: 2).")
    if update_log:
        reidentify(cfg)


def reidentify(cfg: Config) -> None:
    """Re-run dog identification on every logged clip (manual labels always win)."""
    db = cfg.path("storage", "db_path")
    model = DogIdentifier.load(cfg.path("identification", "model_path"))
    labels = logbook.read_labels(db)
    clips_dir = cfg.path("storage", "clips_dir")
    min_conf = float(cfg["identification"]["min_confidence"])

    updates = []
    for r in logbook.episodes(db):
        clip = r["clip"]
        if not clip:
            continue
        if clip in labels:
            dog, conf = labels[clip], 1.0
        elif (clips_dir / clip).exists():
            dog, conf = decide(model, _features_for_clip(cfg, clips_dir / clip), min_conf)
        else:
            continue
        updates.append((clip, dog, cfg.dog_name(dog), conf))
    changed = logbook.update_identification(db, updates)
    print(f"Re-identified {len(updates)} episodes in the log ({changed} changed).")


def import_labels(cfg: Config, other: str) -> None:
    if not Path(other).exists():
        sys.exit(f"{other} not found")
    n = logbook.import_labels(cfg.path("storage", "db_path"), Path(other))
    print(f"Imported {n} labels. Now run:  bark train")


def backup(cfg: Config, out: str | None) -> None:
    out = out or f"bark-backup_{datetime.now():%Y-%m-%d_%H-%M}.zip"
    db = cfg.path("storage", "db_path")
    if out.endswith(".zip"):
        logbook.write_backup_zip(db, cfg.path("storage", "clips_dir"), cfg.path("identification", "model_path"), Path(out))
        print(f"Backup (log, clips and dog model) written to {out}")
    else:
        logbook.snapshot(db, Path(out))
        print(f"Database copied to {out}")


def import_data(cfg: Config, path: str) -> None:
    if not Path(path).exists():
        sys.exit(f"{path} not found")
    try:
        r = logbook.import_file(cfg.path("storage", "db_path"), Path(path),
                                cfg.path("storage", "clips_dir"), cfg.path("identification", "model_path"))
    except (ValueError, KeyError, zipfile.BadZipFile, sqlite3.DatabaseError, UnicodeDecodeError) as e:
        sys.exit(f"Can't import {path}: {e}")
    parts = [f"{r['episodes']} bark events", f"{r['sounds']} sounds", f"{r['labels']} labels"]
    if "clips" in r:
        parts.append(f"{r['clips']} clips")
    print("Added " + ", ".join(parts) + " (rows already here were skipped).")
    if r.get("model"):
        print("The dog model was copied too. Restart `bark run` to use it.")


# ---------------------------------------------------------------------- query / export
def _print_table(cols: list[str], rows: list[tuple]) -> None:
    if not cols:
        return
    text = [[("" if v is None else str(v)) for v in r] for r in rows]
    widths = [min(max([len(c)] + [len(r[i]) for r in text]), 40) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    print("  ".join("-" * w for w in widths))
    for r in text:
        print("  ".join(v[:w].ljust(w) for v, w in zip(r, widths)))
    print(f"({len(rows)} row{'s' if len(rows) != 1 else ''})")


def query(cfg: Config, sql: str, csv_out: str | None) -> None:
    db = cfg.path("storage", "db_path")
    if csv_out:
        n = logbook.export_csv(db, Path(csv_out), sql)
        print(f"{n} rows written to {csv_out}")
        return
    try:
        cols, rows = logbook.query(db, sql)
    except sqlite3.Error as e:
        sys.exit(f"SQL error: {e}  (bark query is read-only; use the sqlite3 tool to change data)")
    _print_table(cols, rows)


def export(cfg: Config, out: str, since: str | None) -> None:
    db = cfg.path("storage", "db_path")
    sql = "SELECT * FROM episodes"
    if since:
        date.fromisoformat(since)  # validates the format
        sql += f" WHERE date >= '{since}'"
    n = logbook.export_csv(db, Path(out), sql + " ORDER BY start_time")
    print(f"{n} episodes written to {out}")


# ---------------------------------------------------------------------- report
def report(cfg: Config, days: int, since: str | None, csv_out: str | None) -> None:
    db = cfg.path("storage", "db_path")
    start = date.fromisoformat(since) if since else date.today() - timedelta(days=days - 1)
    rows = logbook.episodes(db, since=start.isoformat(), dogs_only=True)
    if not rows:
        print(f"No barking logged since {start}.")
        return
    dogs = [d for d in cfg.dog_ids() if any(r["dog"] == d for r in rows)]
    if any(r["dog"] not in cfg.dog_ids() for r in rows):
        dogs.append("unknown")

    def key(r):
        return r["dog"] if r["dog"] in cfg.dog_ids() else "unknown"

    def name(d):
        return cfg.dog_name(d) if d != "unknown" else "Unknown dog"

    print(f"\nBARK REPORT  {start} -> {date.today()}   ({len(rows)} episodes)\n")

    # Per dog totals
    print(f"{'Dog':28} {'episodes':>8} {'barks':>7} {'minutes':>8} {'night ep.':>9} {'max dB(A)':>9}")
    for d in dogs:
        rs = [r for r in rows if key(r) == d]
        print(f"{name(d)[:28]:28} {len(rs):8d} {sum(r['barks'] for r in rs):7d} "
              f"{sum(r['duration_s'] for r in rs) / 60:8.1f} "
              f"{sum(r['night'] for r in rs):9d} {max(r['peak_dba'] for r in rs):9.1f}")

    # Per day
    print("\nPer day (episodes / barks / max dB(A)):")
    print(f"{'date':12}" + "".join(f"{name(d)[:22]:>24}" for d in dogs))
    daily: dict = defaultdict(lambda: defaultdict(list))
    for r in rows:
        daily[r["date"]][key(r)].append(r)
    for day in sorted(daily):
        line = f"{day:12}"
        for d in dogs:
            rs = daily[day][d]
            if rs:
                b = sum(r["barks"] for r in rs)
                p = max(r["peak_dba"] for r in rs)
                line += f"{f'{len(rs)} / {b} / {p:.0f}':>24}"
            else:
                line += f"{'-':>24}"
        print(line)

    # Hour of day
    print("\nBarks by hour of day (all dogs):")
    hours = Counter()
    for r in rows:
        hours[r["hour"]] += r["barks"]
    top = max(hours.values())
    for h in range(24):
        bar = "#" * int(40 * hours[h] / top) if top else ""
        print(f"  {h:02d}h {hours[h]:6d} {bar}")

    # Loudest
    print("\nLoudest episodes:")
    for r in sorted(rows, key=lambda r: -r["peak_dba"])[:10]:
        print(f"  {r['start_time']}  {r['peak_dba']:.1f} dB(A)  {r['barks']:>3} barks  {name(key(r))}"
              f"  {r['clip'] or ''}")

    if csv_out:
        n = logbook.export_csv(db, Path(csv_out),
                               f"SELECT * FROM daily_summary WHERE date >= '{start.isoformat()}'")
        print(f"\nDaily summary ({n} rows) written to {csv_out}")
