"""Configuration loading: defaults merged with the user's config.yaml."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml

DEFAULTS: dict = {
    "audio": {
        # sounddevice input device: null = system default, or an index / part of the name
        # (run `python -m barkdetector devices` to list them).
        "device": None,
        # Capture rate. Must be 16000, 32000 or 48000 (audio is analysed at 16 kHz).
        "samplerate": 48000,
        # 1 = single microphone, 2 = stereo / two microphones (enables direction cues).
        "channels": 1,
        # dB(A) SPL = dBFS(A) + calibration_offset_db. Set it with `calibrate`.
        "calibration_offset_db": 100.0,
    },
    "detection": {
        # "yamnet" (AI sound classifier, recommended) or "energy" (loudness only).
        "method": "yamnet",
        "model_path": "models/yamnet.tflite",
        "class_map_path": "models/yamnet_class_map.csv",
        # YAMNet classes that count as "dog barking".
        "dog_classes": ["Dog", "Bark", "Bow-wow", "Yip", "Howl"],
        # Minimum combined dog score (0..1) for a 1-second window to count as barking.
        "score_threshold": 0.30,
        # Skip the classifier when the window is quieter than this (dB(A) SPL). Saves CPU
        # and ignores barks so far away that they don't matter.
        "min_level_db": 45.0,
        # For method "energy": windows louder than this (dB(A) SPL) count as barking.
        "energy_threshold_db": 65.0,
        # Seconds between analyses (windows overlap; each window is 0.975 s long).
        "hop_s": 0.5,
        # Barks separated by less than this many seconds belong to the same episode.
        "merge_gap_s": 4.0,
        # Long episodes are cut into pieces of at most this many seconds.
        "max_episode_s": 60.0,
        # Audio kept before / after the episode in the saved clip.
        "preroll_s": 1.0,
        "postroll_s": 0.5,
        # Number of positive analysis windows needed before an episode is logged
        # (1 = log even a single bark; 2 = more robust against one-off false alarms).
        "min_windows": 1,
    },
    "dogs": [
        {"id": "dog_a", "name": "Dog A (left neighbour)"},
        {"id": "dog_b", "name": "Dog B (right neighbour)"},
    ],
    "identification": {
        "model_path": "data/dog_model.json",
        # Below this vote share the dog is logged as "unknown".
        "min_confidence": 0.6,
        # Extra weight given to left/right direction cues (only with 2 channels).
        "direction_weight": 3.0,
    },
    "storage": {
        # SQLite database with the bark log and your labels.
        "db_path": "data/barks.db",
        "clips_dir": "data/clips",
        # Save a WAV clip of each episode (needed to label and train dog identification).
        "save_clips": True,
        # Delete clips older than this many days (0 = keep forever). The log itself is kept.
        "keep_clips_days": 60,
        # Also log every other sound heard (speech, traffic, birds...) in the sound_events
        # table: the type of sound, when, how long and how loud. No audio is kept.
        "record_sounds": True,
    },
    "web": {
        # Web dashboard, served by `bark run` (and `bark web`): http://<this computer>:8080
        "enabled": True,
        # "0.0.0.0" = reachable from other devices on your network (phone, laptop);
        # "127.0.0.1" = only from this computer.
        "host": "0.0.0.0",
        "port": 8080,
    },
    "report": {
        # Night period for bylaw purposes (24 h clock).
        "night_start": "22:00",
        "night_end": "07:00",
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Config(dict):
    """Dict with a `base_dir` attribute; relative paths resolve against it."""

    base_dir: Path

    def path(self, section: str, key: str) -> Path:
        p = Path(os.path.expanduser(self[section][key]))
        return p if p.is_absolute() else self.base_dir / p

    def dog_ids(self) -> list[str]:
        return [d["id"] for d in self["dogs"]]

    def dog_name(self, dog_id: str) -> str:
        for d in self["dogs"]:
            if d["id"] == dog_id:
                return d["name"]
        return dog_id


def is_night(dt, cfg: Config) -> bool:
    """True if the datetime falls inside report.night_start .. report.night_end."""
    def minutes(hhmm: str) -> int:
        h, m = str(hhmm).split(":")
        return int(h) * 60 + int(m)

    start, end = minutes(cfg["report"]["night_start"]), minutes(cfg["report"]["night_end"])
    t = dt.hour * 60 + dt.minute
    return (start <= t or t < end) if start > end else (start <= t < end)


def load_config(path: str | None) -> Config:
    data: dict = {}
    if path is None:
        for candidate in ("config.yaml", os.path.expanduser("~/dog-barking-detector/config.yaml")):
            if os.path.exists(candidate):
                path = candidate
                break
    if path is not None:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        base = Path(path).resolve().parent
    else:
        base = Path.cwd()
    cfg = Config(_merge(DEFAULTS, data))
    cfg.base_dir = base
    sr = cfg["audio"]["samplerate"]
    if sr not in (16000, 32000, 48000):
        raise ValueError(f"audio.samplerate must be 16000, 32000 or 48000 (got {sr})")
    if cfg["audio"]["channels"] not in (1, 2):
        raise ValueError("audio.channels must be 1 or 2")
    return cfg
