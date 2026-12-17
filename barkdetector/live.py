"""Live state shared between the listening loop and the web dashboard."""

from __future__ import annotations

import json
import queue
import threading
import time
from collections import deque


class LiveState:
    """Thread-safe: the detector writes to it, web clients read from it and subscribe to events."""

    def __init__(self, history_s: float = 600, hop_s: float = 0.5):
        self._lock = threading.Lock()
        self.points: deque = deque(maxlen=int(history_s / hop_s) + 4)
        self.status: dict = {"started": time.time()}
        self.recent: deque = deque(maxlen=20)
        self.recent_sounds: deque = deque(maxlen=30)
        self._subs: set[queue.Queue] = set()
        # Set by the web UI after training a new dog model; the listening loop reloads it.
        self.reload_model = threading.Event()
        # Listening paused from the web UI (e.g. to play clips without the mic logging them).
        # resume_at: time.time() when it resumes by itself, or None (until resumed by hand).
        self.paused = False
        self.resume_at: float | None = None

    # ------------------------------------------------------------------ writers (detector thread)
    def window(self, t: float, level: float, score: float, top: str, barking: bool,
               episode_start: float | None, category: str = "quiet") -> None:
        p = {"t": round(t, 2), "level": round(level, 1), "score": round(score, 3), "top": top,
             "cat": category, "barking": barking, "episode_start": episode_start}
        with self._lock:
            self.points.append(p)
        self._publish({"type": "tick", **p})

    def episode(self, row: dict) -> None:
        with self._lock:
            self.recent.appendleft(row)
        self._publish({"type": "episode", "row": row})

    def sound(self, row: dict) -> None:
        """A sound event ended (it is written to the database a few seconds later)."""
        with self._lock:
            self.recent_sounds.appendleft(row)
        self._publish({"type": "sound", "row": row})

    def set_status(self, **kw) -> None:
        with self._lock:
            self.status.update(kw)
            st = dict(self.status)
        self._publish({"type": "status", "status": st})

    def set_paused(self, paused: bool, minutes: float | None = None) -> None:
        """Called by the web UI; the listening loop acts on it within a fraction of a second."""
        with self._lock:
            self.paused = paused
            self.resume_at = time.time() + minutes * 60 if paused and minutes else None

    def pause_state(self) -> tuple[bool, float | None]:
        with self._lock:
            if self.paused and self.resume_at and time.time() >= self.resume_at:
                self.paused, self.resume_at = False, None
            return self.paused, self.resume_at

    # ------------------------------------------------------------------ readers (web threads)
    def snapshot(self) -> dict:
        with self._lock:
            return {"status": dict(self.status), "points": list(self.points), "recent": list(self.recent),
                    "recent_sounds": list(self.recent_sounds)}

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def _publish(self, event: dict) -> None:
        data = json.dumps(event, default=str)
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(data)
            except queue.Full:  # a stalled browser tab: drop its events rather than block detection
                pass
