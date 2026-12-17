"""Command line: python -m barkdetector <command> [options]"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

from .config import load_config


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="barkdetector", description="Detect, identify and log dog barking.")
    p.add_argument("-c", "--config", help="path to config.yaml (default: ./config.yaml)")
    p.add_argument("-v", "--verbose", action="store_true", help="print every analysis window")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="listen continuously and log barking (what the service runs)")
    r.add_argument("--no-web", action="store_true", help="don't start the web dashboard")
    r.add_argument("--simulate", type=Path, metavar="WAV",
                   help="play a recording in real time instead of using the microphone (try-out / demo)")

    sub.add_parser("web", help="web dashboard with the log and reports, without listening")
    sub.add_parser("devices", help="list audio input devices")

    m = sub.add_parser("mic-test", help="check that the microphone works (and why not)")
    m.add_argument("--seconds", type=float, default=5)

    c = sub.add_parser("calibrate", help="sound level meter / set the dB calibration")
    c.add_argument("--reference", type=float, help="reading of a real sound level meter, dB(A)")
    c.add_argument("--seconds", type=float, default=10)

    f = sub.add_parser("analyze", help="run the detector on a WAV recording")
    f.add_argument("wav", type=Path)
    f.add_argument("--start", help="recording start time, e.g. '2026-12-14 21:30:00' (default: from file date)")
    f.add_argument("--log", action="store_true", help="also append the results to the bark log")

    lb = sub.add_parser("label", help="listen to saved clips and say which dog it is")
    lb.add_argument("--unknown", action="store_true", help="only clips currently logged as 'unknown'")
    lb.add_argument("--newest", action="store_true", help="newest clips first")
    lb.add_argument("--limit", type=int, default=0)

    t = sub.add_parser("train", help="train dog identification from your labels")
    t.add_argument("--no-update-log", action="store_true", help="don't re-identify dogs in the existing log")

    sub.add_parser("reidentify", help="re-run dog identification on the whole log")

    il = sub.add_parser("import-labels", help="copy labels from another barks.db (e.g. labelled on a laptop)")
    il.add_argument("db", help="the other barks.db file")

    b = sub.add_parser("backup", help="save the log, clips and dog model to a .zip (or just the database to a .db)")
    b.add_argument("out", nargs="?", help="default: bark-backup_<date>.zip")

    im = sub.add_parser("import", help="merge a backup .zip, barks.db or CSV export into this log")
    im.add_argument("file")

    q = sub.add_parser("query", help="run an SQL query on the bark database")
    q.add_argument("sql", help='e.g. "SELECT * FROM daily_summary"')
    q.add_argument("--csv", help="write the result to this CSV file instead of printing it")

    e = sub.add_parser("export", help="export the bark log to a CSV file (for Excel)")
    e.add_argument("out", nargs="?", default="barks.csv")
    e.add_argument("--since", help="start date YYYY-MM-DD")

    r = sub.add_parser("report", help="summary of the barking")
    r.add_argument("--days", type=int, default=7)
    r.add_argument("--since", help="start date YYYY-MM-DD (overrides --days)")
    r.add_argument("--csv", help="also write a daily summary CSV here")

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    cfg = load_config(a.config)
    config_path = a.config or (str(cfg.base_dir / "config.yaml") if (cfg.base_dir / "config.yaml").exists() else None)

    from . import tools

    if a.cmd == "run":
        from .detector import run_live

        run_live(cfg, simulate=a.simulate, web=False if a.no_web else None)
    elif a.cmd == "web":
        from .webserver import serve

        serve(cfg)
    elif a.cmd == "devices":
        tools.list_devices()
    elif a.cmd == "mic-test":
        from .miccheck import mic_test

        sys.exit(mic_test(cfg, a.seconds))
    elif a.cmd == "calibrate":
        tools.calibrate(cfg, config_path, a.reference, a.seconds)
    elif a.cmd == "analyze":
        from .detector import analyse_file

        start = datetime.fromisoformat(a.start) if a.start else None
        rows = analyse_file(cfg, a.wav, start, a.log)
        print(f"{len(rows)} barking episode(s) found.")
    elif a.cmd == "label":
        tools.label(cfg, a.unknown, a.newest, a.limit)
    elif a.cmd == "train":
        tools.train(cfg, not a.no_update_log)
    elif a.cmd == "reidentify":
        tools.reidentify(cfg)
    elif a.cmd == "import-labels":
        tools.import_labels(cfg, a.db)
    elif a.cmd == "backup":
        tools.backup(cfg, a.out)
    elif a.cmd == "import":
        tools.import_data(cfg, a.file)
    elif a.cmd == "query":
        tools.query(cfg, a.sql, a.csv)
    elif a.cmd == "export":
        tools.export(cfg, a.out, a.since)
    elif a.cmd == "report":
        tools.report(cfg, a.days, a.since, a.csv)


if __name__ == "__main__":
    sys.exit(main())
