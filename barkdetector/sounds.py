"""Every sound the detector hears, not only barks: grouped into 'sound events' for the log.

Each analysis window (every 0.5 s) YAMNet names the main sound it hears ("Speech", "Car",
"Bird", "Dog", ...). Consecutive windows with the same main sound are merged into one
sound event: a row in the `sound_events` table (no audio is kept). Windows too quiet to
analyse (below detection.min_level_db) are not recorded.

Each of YAMNet's 521 sound classes also belongs to one of a few broad categories, so
charts stay readable and keep the same colour for the same kind of sound.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Callable

# Broad categories, in fixed chart order (the web UI colours them in this order).
CATEGORIES = ["dog", "people", "vehicles", "animals", "music", "weather", "things", "background"]
CATEGORY_NAMES = {
    "dog": "Dogs", "people": "People", "vehicles": "Traffic & engines", "animals": "Birds & animals",
    "music": "Music", "weather": "Wind & water", "things": "Household & tools", "background": "Background",
}
DOG_CLASSES = {"Dog", "Bark", "Yip", "Howl", "Bow-wow", "Growling", "Whimper (dog)", "Canidae, dogs, wolves"}

# The AudioSet class list is ordered by ontology, so each category is a range that starts
# at the class named here (and ends where the next one starts).
_RANGES = [("Speech", "people"), ("Animal", "animals"), ("Music", "music"), ("Wind", "weather"),
           ("Vehicle", "vehicles"), ("Door", "things"), ("Silence", "background")]


def category_map(class_names: list[str], dog_classes: list[str] | None = None) -> dict[str, str]:
    """{class name: category} for YAMNet's class list."""
    dogs = DOG_CLASSES | set(dog_classes or [])
    starts = sorted((class_names.index(n), cat) for n, cat in _RANGES if n in class_names)
    out: dict[str, str] = {}
    for i, name in enumerate(class_names):
        cat = "background"
        for start, c in starts:
            if i >= start:
                cat = c
        out[name] = "dog" if name in dogs else cat
    return out


class SoundEventTracker:
    """Feed it every analysis window; calls `on_event(row)` when a sound event ends."""

    def __init__(self, hop_s: float, on_event: Callable[[dict], None], max_s: float = 60.0):
        self.max_gap = hop_s * 1.5 + 0.05  # a missing window ends the event
        self.max_s = max_s
        self.on_event = on_event
        self.cur: dict | None = None

    def window(self, t_start: float, t_end: float, sound: str, category: str, level: float, dog_score: float) -> None:
        """One analysed window. sound == 'quiet' means too quiet to analyse."""
        c = self.cur
        if c and (sound != c["sound"] or t_end - c["t_end"] > self.max_gap or t_end - c["t_start"] > self.max_s):
            self.flush()
            c = None
        if sound == "quiet":
            return
        if c is None:
            self.cur = {"t_start": t_start, "t_end": t_end, "sound": sound, "category": category, "windows": 1,
                        "peak": level, "energy": 10 ** (level / 10), "dog_score": dog_score}
            return
        c["t_end"] = t_end
        c["windows"] += 1
        c["peak"] = max(c["peak"], level)
        c["energy"] += 10 ** (level / 10)
        c["dog_score"] = max(c["dog_score"], dog_score)

    def flush(self) -> None:
        c, self.cur = self.cur, None
        if c is None:
            return
        t0, t1 = datetime.fromtimestamp(c["t_start"]), datetime.fromtimestamp(c["t_end"])
        self.on_event({
            "start_time": f"{t0:%Y-%m-%d %H:%M:%S}", "end_time": f"{t1:%Y-%m-%d %H:%M:%S}",
            "date": f"{t0:%Y-%m-%d}", "hour": t0.hour, "minute": t0.minute,
            "duration_s": round(c["t_end"] - c["t_start"], 1),
            "sound": c["sound"], "category": c["category"], "windows": c["windows"],
            "peak_dba": round(c["peak"], 1),
            "avg_dba": round(10 * math.log10(c["energy"] / c["windows"]), 1),
            "max_dog_score": round(c["dog_score"], 3),
        })
