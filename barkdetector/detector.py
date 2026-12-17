"""The bark detector: listens continuously, groups barks into episodes and logs them."""

from __future__ import annotations

import contextlib
import logging
import queue
import shutil
import signal
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import numpy as np

from . import logbook, miccheck
from .audio import SR, Downsampler, RingBuffer, fast_levels_dba, level_dba, load_for_analysis, write_wav
from .classifier import WINDOW, EnergyDetector, YamnetDetector
from .config import Config, is_night
from .features import extract
from .identify import DogIdentifier, decide
from .live import LiveState
from .sounds import SoundEventTracker

log = logging.getLogger("barkdetector")


class Detector:
    """Feed it 16 kHz audio blocks; it calls `on_episode(row)` for each barking episode."""

    def __init__(self, cfg: Config, on_episode: Callable[[dict], None] | None = None,
                 save_clips: bool | None = None, on_sound: Callable[[dict], None] | None = None):
        self.cfg = cfg
        d = cfg["detection"]
        self.d = d
        self.offset = float(cfg["audio"]["calibration_offset_db"])
        self.channels = int(cfg["audio"]["channels"])
        self.hop = int(d["hop_s"] * SR)
        self.merge_gap = int(d["merge_gap_s"] * SR)
        self.max_episode = int(d["max_episode_s"] * SR)
        self.preroll = int(d["preroll_s"] * SR)
        self.postroll = int(d["postroll_s"] * SR)
        cap = self.max_episode + self.preroll + self.merge_gap + self.postroll + 10 * SR
        self.ring = RingBuffer(cap, self.channels)
        self.next_end = WINDOW
        self.anchor_idx, self.anchor_time = 0, time.time()
        self.episode: dict | None = None
        self.on_episode = on_episode or (lambda row: None)
        self.save_clips = cfg["storage"]["save_clips"] if save_clips is None else save_clips
        self.clips_dir = cfg.path("storage", "clips_dir")
        self.last_status: dict = {}
        # Optional: called after every analysis window (used by the live web dashboard).
        self.on_window: Callable[..., None] | None = None

        if d["method"] == "yamnet":
            self.model = YamnetDetector(cfg.path("detection", "model_path"),
                                        cfg.path("detection", "class_map_path"), d["dog_classes"])
        elif d["method"] == "energy":
            self.model = EnergyDetector(float(d["energy_threshold_db"]))
        else:
            raise ValueError(f"Unknown detection.method {d['method']!r}")
        # Every sound heard (not only barks), grouped into events for the sound_events table.
        self.sounds = SoundEventTracker(d["hop_s"], on_sound) if on_sound else None
        self.reload_identifier()

    def reload_identifier(self) -> None:
        self.identifier = DogIdentifier.load(self.cfg.path("identification", "model_path"))
        if self.identifier is None:
            log.info("No dog identification model yet: dogs will be logged as 'unknown'.")

    # ------------------------------------------------------------------ streaming
    def time_of(self, idx: int) -> datetime:
        return datetime.fromtimestamp(self.anchor_time - (self.anchor_idx - idx) / SR)

    def feed(self, block: np.ndarray, end_time: float) -> None:
        """block: (n, channels) float32 at 16 kHz; end_time: wall clock of its last sample."""
        self.ring.write(block)
        self.anchor_idx, self.anchor_time = self.ring.total, end_time
        while self.ring.total >= self.next_end:
            self._analyse(self.next_end - WINDOW, self.next_end)
            self.next_end += self.hop
        ep = self.episode
        if ep and self.ring.total - ep["last"] > max(self.merge_gap, self.postroll):
            self._finish()

    def flush(self) -> None:
        if self.episode:
            self._finish()
        if self.sounds:
            self.sounds.flush()

    def _analyse(self, start: int, end: int) -> None:
        window = self.ring.read(start, end).mean(axis=1)
        level = level_dba(window, self.offset)
        score, top = 0.0, "quiet"
        if level >= self.d["min_level_db"]:
            if isinstance(self.model, EnergyDetector):
                score, top = self.model.dog_score(window, level)
            else:
                score, top = self.model.dog_score(window)
        # A window that counts as barking is a dog, even when YAMNet's top label is e.g. "Animal".
        category = ("quiet" if top == "quiet" else
                    "dog" if score >= self.d["score_threshold"] else self.model.category(top))
        if self.sounds:
            self.sounds.window(self.time_of(start).timestamp(), self.time_of(end).timestamp(), top, category,
                               level, score)
        self.last_status = {"time": self.time_of(end), "level": level, "score": score, "top": top}
        log.debug("%s  level %5.1f dB(A)  dog %.2f  (%s)", self.time_of(end).strftime("%H:%M:%S"),
                  level, score, top)

        if score >= self.d["score_threshold"]:
            if self.episode is None:
                self.episode = {"start": start, "last": end, "scores": []}
            self.episode["last"] = end
            self.episode["scores"].append(score)
            if end - self.episode["start"] >= self.max_episode:
                self._finish()
        if self.on_window:
            ep = self.episode
            self.on_window(self.time_of(end).timestamp(), level, score, top, ep is not None,
                           self.time_of(ep["start"]).timestamp() if ep else None, category)

    # ------------------------------------------------------------------ episode end
    def _finish(self) -> None:
        ep, self.episode = self.episode, None
        if ep is None or len(ep["scores"]) < int(self.d["min_windows"]):
            return
        core = self.ring.read(ep["start"], ep["last"])
        if len(core) < SR // 4:
            return
        feats = extract(core)
        mono = core.mean(axis=1)
        a, b = feats["first_sample"], max(feats["last_sample"], feats["first_sample"] + 1)
        loud = mono[a:b]
        peak = float(np.max(fast_levels_dba(loud, self.offset))) if len(loud) else 0.0
        leq = level_dba(loud, self.offset) if len(loud) else 0.0
        dog, conf = decide(self.identifier, feats["vector"], float(self.cfg["identification"]["min_confidence"]))

        t0, t1 = self.time_of(ep["start"] + a), self.time_of(ep["start"] + b)
        clip_rel = ""
        if self.save_clips:
            clip_rel = f"{t0:%Y-%m-%d}/{t0:%Y-%m-%d_%H-%M-%S}.wav"
            audio = self.ring.read(ep["start"] - self.preroll, ep["last"] + self.postroll)
            write_wav(self.clips_dir / clip_rel, audio)

        row = {
            "start_time": f"{t0:%Y-%m-%d %H:%M:%S}",
            "end_time": f"{t1:%Y-%m-%d %H:%M:%S}",
            "date": f"{t0:%Y-%m-%d}", "weekday": f"{t0:%A}", "time": f"{t0:%H:%M:%S}", "hour": t0.hour,
            "duration_s": round((b - a) / SR, 1),
            "barks": max(feats["barks"], 1),
            "peak_dba": round(peak, 1), "leq_dba": round(leq, 1),
            "dog": dog, "dog_name": self.cfg.dog_name(dog),
            "dog_confidence": round(conf, 2),
            "detector_score": round(float(np.mean(ep["scores"])), 2),
            "night": int(is_night(t0, self.cfg)),
            "clip": clip_rel or None,
        }
        self.on_episode(row)


# ---------------------------------------------------------------------- housekeeping
def cleanup_clips(cfg: Config) -> None:
    days = int(cfg["storage"]["keep_clips_days"])
    root = cfg.path("storage", "clips_dir")
    if days <= 0 or not root.exists():
        return
    labelled = set(logbook.read_labels(cfg.path("storage", "db_path")))
    limit = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    for d in root.iterdir():
        if d.is_dir() and d.name < limit:
            # Keep the clips you labelled: they are your training data.
            if any(c.startswith(d.name + "/") for c in labelled):
                for f in d.glob("*.wav"):
                    if f"{d.name}/{f.name}" not in labelled:
                        f.unlink()
            else:
                shutil.rmtree(d)
                log.info("Deleted old clips in %s", d)


def _print_row(row: dict) -> None:
    log.info("BARK %s  %4.1fs  %3d barks  peak %5.1f dB(A)  %-12s (%.2f)  %s", row["start_time"],
             row["duration_s"], row["barks"], row["peak_dba"], row["dog_name"], row["dog_confidence"],
             row["clip"] or "")


# ---------------------------------------------------------------------- live mode
def _simulated_input(path: Path, channels: int, q: queue.Queue, stop: threading.Event) -> None:
    """Feed a recording in real time instead of the microphone (for trying out the dashboard)."""
    audio = load_for_analysis(path)
    if audio.shape[1] != channels:
        audio = np.repeat(audio.mean(axis=1, keepdims=True), channels, axis=1)
    step = SR // 10
    pos, t_next = 0, time.time()
    while not stop.is_set():
        blk = audio[pos:pos + step] if pos < len(audio) else np.zeros((step, channels), np.float32)
        if len(blk) < step:
            blk = np.vstack([blk, np.zeros((step - len(blk), channels), np.float32)])
        pos += step
        t_next += 0.1
        time.sleep(max(0.0, t_next - time.time()))
        q.put((blk, time.time()))


def run_live(cfg: Config, simulate: Path | None = None, web: bool | None = None) -> None:
    """Listen continuously (or play `simulate`, a WAV file, in real time) and log barking."""
    db_path = cfg.path("storage", "db_path")
    live: LiveState | None = None
    if cfg["web"]["enabled"] if web is None else web:
        from . import webserver

        live = LiveState(hop_s=float(cfg["detection"]["hop_s"]))

    def on_episode(row: dict) -> None:
        row = dict(row, id=logbook.append(db_path, row))
        _print_row(row)
        if live:
            live.episode(row)

    # Sound events come several times a minute: buffer them and write in batches.
    sound_buf: list[dict] = []

    def on_sound(row: dict) -> None:
        sound_buf.append(row)
        if live:
            live.sound(row)

    def flush_sounds() -> None:
        if sound_buf:
            try:
                logbook.append_sounds(db_path, sound_buf)
                sound_buf.clear()
            except Exception:  # noqa: BLE001 - never stop listening because of the sound log
                log.exception("Could not write sound events")
                del sound_buf[:-2000]

    def new_detector() -> Detector:
        d = Detector(cfg, on_episode, on_sound=on_sound if cfg["storage"]["record_sounds"] else None)
        if live:
            d.on_window = live.window
        return d

    det = new_detector()
    sr, ch = int(cfg["audio"]["samplerate"]), det.channels
    q: queue.Queue = queue.Queue(maxsize=600)
    overflows = 0

    def callback(indata, frames, time_info, status):
        nonlocal overflows
        if status:
            overflows += 1
        try:
            q.put_nowait((indata.copy(), time.time()))
        except queue.Full:
            overflows += 1

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    device = cfg["audio"]["device"]
    if simulate:
        source, sr = f"simulation: {simulate.name}", SR
    else:
        import sounddevice as sd

        try:
            info = sd.query_devices(device, "input")
        except Exception:  # noqa: BLE001 - not an input device (indexes shift when devices are plugged in)
            info = None
        if device is not None and (info is None or info["max_input_channels"] < ch):
            fallback = sd.query_devices(None, "input")
            log.warning("Audio device %r is not a usable input (%s); using the default input '%s' instead. "
                        "Set audio.device to part of the mic's name (see `bark devices`) to make it stable.",
                        device, info["name"] if info else "not found", fallback["name"])
            device, info = None, fallback
        source = info["name"] if info else str(device)
    down = Downsampler(sr // SR, ch)
    log.info("Listening on %s (%d Hz, %d ch). Log: %s", source, sr, ch, db_path)
    cleanup_clips(cfg)
    last_cleanup = last_status = last_sound_flush = time.time()
    model_path = cfg.path("identification", "model_path")
    model_mtime = model_path.stat().st_mtime if model_path.exists() else 0

    if live:
        live.set_status(source=source, samplerate=sr, channels=ch, method=cfg["detection"]["method"],
                        min_level_db=float(cfg["detection"]["min_level_db"]),
                        score_threshold=float(cfg["detection"]["score_threshold"]),
                        model=det.identifier is not None, mic_silent=False, overflows=0,
                        paused=False, paused_since=None, resume_at=None)
        webserver.start_in_background(cfg, live)

    if not simulate:
        miccheck.check_input_volume()
    # Watch for pure digital silence: a mic without permission (macOS) or muted capture.
    silent_since: float | None = time.time()
    silence_warned = 0.0
    interactive = sys.stdin.isatty()

    if simulate:
        threading.Thread(target=_simulated_input, args=(simulate, ch, q, stop), daemon=True).start()
        stream = contextlib.nullcontext()
    else:
        stream = sd.InputStream(device=device, channels=ch, samplerate=sr, dtype="float32",
                                blocksize=int(sr * 0.1), callback=callback)
    paused = False
    with stream:
        while not stop.is_set():
            if live:
                want_pause, resume_at = live.pause_state()
                if want_pause != paused or (paused and resume_at != live.status.get("resume_at")):
                    if want_pause and not paused:
                        # Close the current episode and sound events now, and release the microphone.
                        det.flush()
                        flush_sounds()
                        if not simulate:
                            stream.stop()
                        log.info("Listening paused from the dashboard%s.", f" until {datetime.fromtimestamp(resume_at):%H:%M}"
                                 if resume_at else "")
                        live.set_status(paused=True, paused_since=time.time(), resume_at=resume_at, mic_silent=False)
                    elif want_pause:  # only the resume time changed
                        live.set_status(resume_at=resume_at)
                    else:
                        # Start afresh: no audio from before the pause in the next clip's pre-roll.
                        det, down = new_detector(), Downsampler(sr // SR, ch)
                        while not q.empty():
                            q.get_nowait()
                        silent_since = time.time()
                        if not simulate:
                            stream.start()
                        log.info("Listening resumed.")
                        live.set_status(paused=False, paused_since=None, resume_at=None)
                    paused = want_pause
                if paused:
                    while not q.empty():  # the simulation keeps feeding: drop it
                        q.get_nowait()
                    if stop.wait(0.25):
                        break
                    continue
            try:
                block, t = q.get(timeout=0.5)
            except queue.Empty:
                continue
            det.feed(down.process(block), t)

            if np.any(block):
                if silent_since is None and live and live.status.get("mic_silent"):
                    live.set_status(mic_silent=False)
                silent_since = None
            elif silent_since is not None and t - silent_since > 5 and t - silence_warned > 600:
                log.error(miccheck.silence_help())
                silence_warned = t
                if live:
                    live.set_status(mic_silent=True)
                if interactive:
                    raise SystemExit(1)

            if live and live.reload_model.is_set():
                live.reload_model.clear()
                det.reload_identifier()
                model_mtime = model_path.stat().st_mtime if model_path.exists() else 0
                live.set_status(model=det.identifier is not None)
                log.info("Reloaded dog identification model.")

            now = time.time()
            if now - last_sound_flush > 5:
                flush_sounds()
                last_sound_flush = now
            if now - last_status > 600:
                s = det.last_status
                log.info("alive: level %.1f dB(A), last top sound: %s%s", s.get("level", 0), s.get("top", "?"),
                         f", {overflows} audio overflows" if overflows else "")
                last_status = now
                if live:
                    live.set_status(overflows=overflows)
                # Pick up a newly trained dog model without restarting.
                m = model_path.stat().st_mtime if model_path.exists() else 0
                if m != model_mtime:
                    model_mtime = m
                    det.reload_identifier()
                    log.info("Reloaded dog identification model.")
            if now - last_cleanup > 3600:
                cleanup_clips(cfg)
                last_cleanup = now
    det.flush()
    flush_sounds()
    log.info("Stopped.")


# ---------------------------------------------------------------------- file mode
def analyse_file(cfg: Config, path: Path, start: datetime | None, write_log: bool) -> list[dict]:
    """Run the detector on a recording. Useful for testing settings and old recordings."""
    audio = load_for_analysis(path)
    want = int(cfg["audio"]["channels"])
    if audio.shape[1] != want:
        audio = np.repeat(audio.mean(axis=1, keepdims=True), want, axis=1)
    t0 = (start or datetime.fromtimestamp(path.stat().st_mtime) - timedelta(seconds=len(audio) / SR)).timestamp()
    rows: list[dict] = []
    db_path = cfg.path("storage", "db_path")

    def on_episode(row: dict) -> None:
        rows.append(row)
        if write_log:
            logbook.append(db_path, row)
        _print_row(row)

    sounds: list[dict] = []
    det = Detector(cfg, on_episode, save_clips=write_log and cfg["storage"]["save_clips"],
                   on_sound=sounds.append if write_log and cfg["storage"]["record_sounds"] else None)
    step = SR // 10
    for i in range(0, len(audio), step):
        blk = audio[i:i + step]
        det.feed(blk, t0 + (i + len(blk)) / SR)
    # Let the last episode close naturally, then flush.
    det.feed(np.zeros((det.merge_gap + det.postroll + SR, want), dtype=np.float32),
             t0 + len(audio) / SR + (det.merge_gap + det.postroll + SR) / SR)
    det.flush()
    if sounds:
        logbook.append_sounds(db_path, sounds)
        log.info("Logged %d sound events.", len(sounds))
    return rows
