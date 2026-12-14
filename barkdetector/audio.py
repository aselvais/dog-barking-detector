"""Audio helpers: resampling, A-weighted levels, ring buffer, WAV read/write.

Everything is analysed at 16 kHz float32 in the range [-1, 1].
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SR = 16000  # analysis sample rate (what YAMNet expects)


# --------------------------------------------------------------------------- resampling
class Downsampler:
    """Streaming integer-factor downsampler (low-pass FIR + decimation)."""

    def __init__(self, factor: int, channels: int, taps: int = 63):
        self.factor = factor
        self.channels = channels
        if factor == 1:
            return
        # Windowed-sinc low-pass at 0.45 * output rate.
        cutoff = 0.45 / factor
        n = np.arange(taps) - (taps - 1) / 2
        h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
        self.h = (h / h.sum()).astype(np.float32)
        self.hist = np.zeros((taps - 1, channels), dtype=np.float32)
        self.phase = 0  # index (within the next block) of the next sample to keep

    def process(self, x: np.ndarray) -> np.ndarray:
        """x: (n, channels) float32 at input rate -> (m, channels) at 16 kHz."""
        if self.factor == 1:
            return x
        buf = np.concatenate([self.hist, x], axis=0)
        taps = len(self.h)
        out = np.empty((len(x), self.channels), dtype=np.float32)
        for c in range(self.channels):
            out[:, c] = np.convolve(buf[:, c], self.h, mode="valid")
        self.hist = buf[-(taps - 1):]
        keep = out[self.phase::self.factor]
        self.phase = (self.phase - len(x)) % self.factor
        return keep


def resample_to_16k(x: np.ndarray, sr: int) -> np.ndarray:
    """Offline resampling (for files). x: (n, ch)."""
    if sr == SR:
        return x
    if sr % SR == 0:
        return Downsampler(sr // SR, x.shape[1]).process(x.astype(np.float32))
    # Generic fallback: linear interpolation (good enough for analysis).
    n_out = int(round(len(x) * SR / sr))
    t_in = np.arange(len(x)) / sr
    t_out = np.arange(n_out) / SR
    return np.stack([np.interp(t_out, t_in, x[:, c]) for c in range(x.shape[1])], axis=1).astype(np.float32)


# --------------------------------------------------------------------------- levels
def _a_weight_gain(freqs: np.ndarray) -> np.ndarray:
    """IEC 61672 A-weighting, as a power gain (linear)."""
    f2 = np.maximum(freqs, 1e-6) ** 2
    ra = (12194.0**2 * f2**2) / (
        (f2 + 20.6**2) * np.sqrt((f2 + 107.7**2) * (f2 + 737.9**2)) * (f2 + 12194.0**2)
    )
    gain_db = 20 * np.log10(np.maximum(ra, 1e-12)) + 2.0
    return 10 ** (gain_db / 10)


_AW_CACHE: dict[int, np.ndarray] = {}


def a_weighted_power(frames: np.ndarray) -> np.ndarray:
    """Mean-square A-weighted power of each row of `frames` (shape (k, n))."""
    n = frames.shape[1]
    if n not in _AW_CACHE:
        _AW_CACHE[n] = _a_weight_gain(np.fft.rfftfreq(n, 1 / SR))
    spec = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    spec[:, 1:-1] *= 2  # one-sided spectrum
    return (spec * _AW_CACHE[n]).sum(axis=1) / (n * n)


def to_db(power: np.ndarray | float, offset: float = 0.0) -> np.ndarray | float:
    return 10 * np.log10(np.maximum(power, 1e-12)) + offset


def frame(x: np.ndarray, size: int, hop: int) -> np.ndarray:
    """Mono signal -> (k, size) frames (zero padded at the end)."""
    if len(x) < size:
        x = np.pad(x, (0, size - len(x)))
    k = 1 + (len(x) - size) // hop
    idx = np.arange(size)[None, :] + hop * np.arange(k)[:, None]
    return x[idx]


def level_dba(x: np.ndarray, offset: float) -> float:
    """Equivalent continuous A-weighted level (Leq) of a mono signal, in dB."""
    frames = frame(x, 2048, 2048)
    return float(to_db(a_weighted_power(frames).mean(), offset))


def fast_levels_dba(x: np.ndarray, offset: float, frame_s: float = 0.125) -> np.ndarray:
    """A-weighted level every 125 ms (like a sound level meter on 'Fast')."""
    n = int(SR * frame_s)
    return to_db(a_weighted_power(frame(x, n, n)), offset)


# --------------------------------------------------------------------------- ring buffer
class RingBuffer:
    """Keeps the last `capacity` samples; addressed with absolute sample indices."""

    def __init__(self, capacity: int, channels: int):
        self.buf = np.zeros((capacity, channels), dtype=np.float32)
        self.capacity = capacity
        self.total = 0  # number of samples ever written

    def write(self, x: np.ndarray) -> None:
        n = len(x)
        if n >= self.capacity:
            x = x[-self.capacity:]
            self.total += n - self.capacity
            n = self.capacity
        start = self.total % self.capacity
        end = start + n
        if end <= self.capacity:
            self.buf[start:end] = x
        else:
            k = self.capacity - start
            self.buf[start:] = x[:k]
            self.buf[: n - k] = x[k:]
        self.total += n

    def read(self, start: int, end: int) -> np.ndarray:
        """Samples [start, end) in absolute indices (clipped to what is still stored)."""
        start = max(start, self.total - self.capacity, 0)
        end = min(end, self.total)
        if end <= start:
            return np.zeros((0, self.buf.shape[1]), dtype=np.float32)
        idx = np.arange(start, end) % self.capacity
        return self.buf[idx]


# --------------------------------------------------------------------------- WAV files
def write_wav(path: Path, x: np.ndarray, sr: int = SR) -> None:
    """x: (n, ch) float32 -> 16-bit PCM WAV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(x.shape[1])
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    """Read a PCM WAV -> ((n, ch) float32, samplerate)."""
    with wave.open(str(path), "rb") as w:
        ch, width, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if width == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
    elif width == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648
    elif width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        i = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
        i = np.where(i >= 1 << 23, i - (1 << 24), i)
        x = i.astype(np.float32) / (1 << 23)
    elif width == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128) / 128
    else:
        raise ValueError(f"Unsupported WAV sample width: {width}")
    return x.reshape(-1, ch), sr


def load_for_analysis(path: Path) -> np.ndarray:
    """Read any PCM WAV and return (n, ch) float32 at 16 kHz."""
    x, sr = read_wav(path)
    return resample_to_16k(x, sr)
