"""Acoustic fingerprint of a bark episode, used to tell the dogs apart.

Each dog has a characteristic voice: pitch, timbre (spectral shape), bark length and
rhythm. With two microphones we also get the direction the sound came from, which is
usually the strongest clue when the dogs live on different sides of the house.
"""

from __future__ import annotations

import numpy as np

from .audio import SR, a_weighted_power, frame, to_db

FRAME = 400  # 25 ms
HOP = 160  # 10 ms
N_MELS = 32
FMIN, FMAX = 100.0, 7500.0


def _mel_filterbank(n_fft: int) -> np.ndarray:
    def hz_to_mel(f):
        return 2595 * np.log10(1 + f / 700)

    def mel_to_hz(m):
        return 700 * (10 ** (m / 2595) - 1)

    mels = np.linspace(hz_to_mel(FMIN), hz_to_mel(FMAX), N_MELS + 2)
    hz = mel_to_hz(mels)
    bins = np.fft.rfftfreq(n_fft, 1 / SR)
    fb = np.zeros((N_MELS, len(bins)))
    for i in range(N_MELS):
        lo, mid, hi = hz[i], hz[i + 1], hz[i + 2]
        up = (bins - lo) / (mid - lo)
        down = (hi - bins) / (hi - mid)
        fb[i] = np.maximum(0, np.minimum(up, down))
    return fb


_FB = _mel_filterbank(512)
_WIN = np.hanning(FRAME)


def bark_segments(mono: np.ndarray, rel_db: float = 12.0, min_gap_s: float = 0.08,
                  min_len_s: float = 0.04) -> list[tuple[int, int]]:
    """Find individual barks: stretches of frames within `rel_db` of the loudest frame.

    Returns (start_frame, end_frame) pairs in units of HOP samples.
    """
    frames = frame(mono, FRAME, HOP)
    db = to_db(a_weighted_power(frames))
    if len(db) == 0:
        return []
    # Smooth a bit so a single bark doesn't split in two.
    db = np.convolve(db, np.ones(3) / 3, mode="same")
    floor = np.percentile(db, 20)
    thr = max(db.max() - rel_db, floor + 6)
    active = db >= thr
    segs: list[list[int]] = []
    gap = int(min_gap_s * SR / HOP)
    for i, a in enumerate(active):
        if not a:
            continue
        if segs and i - segs[-1][1] <= gap:
            segs[-1][1] = i
        else:
            segs.append([i, i])
    min_len = int(min_len_s * SR / HOP)
    return [(s, e + 1) for s, e in segs if e + 1 - s >= min_len]


def _pitch(frames: np.ndarray) -> float:
    """Median fundamental frequency (Hz) over voiced frames, autocorrelation method."""
    lo, hi = int(SR / 1500), int(SR / 120)
    f0s = []
    for fr in frames:
        fr = fr - fr.mean()
        ac = np.fft.irfft(np.abs(np.fft.rfft(fr, 2 * FRAME)) ** 2)[:FRAME]
        if ac[0] <= 0:
            continue
        ac = ac / ac[0]
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] > 0.4:  # voiced enough
            f0s.append(SR / lag)
    return float(np.median(f0s)) if f0s else 0.0


def _gcc_phat_ms(left: np.ndarray, right: np.ndarray, max_ms: float = 10.0) -> float:
    """Time difference of arrival between the two microphones, in ms (+ = left first)."""
    n = 2 * len(left)
    L, R = np.fft.rfft(left, n), np.fft.rfft(right, n)
    cross = L * np.conj(R)
    cc = np.fft.irfft(cross / (np.abs(cross) + 1e-12), n)
    m = int(SR * max_ms / 1000)
    cc = np.concatenate([cc[-m:], cc[: m + 1]])
    return float((m - int(np.argmax(cc))) * 1000 / SR)


FEATURE_GROUPS = {
    # group name -> number of values
    "timbre": N_MELS,
    "voice": 4,       # pitch, spectral centroid, roll-off, flatness
    "rhythm": 3,      # mean bark length, median gap, barks per second
    "direction": 2,   # level difference L/R (dB), time difference (ms)
}


def extract(audio: np.ndarray) -> dict:
    """audio: (n, ch) at 16 kHz. Returns {'vector': [...], 'barks': int, 'stereo': bool}."""
    mono = audio.mean(axis=1)
    segs = bark_segments(mono)
    frames = frame(mono, FRAME, HOP)
    if segs:
        idx = np.concatenate([np.arange(s, e) for s, e in segs])
        idx = idx[idx < len(frames)]
    else:
        idx = np.arange(len(frames))
    bark_frames = frames[idx] * _WIN

    spec = np.abs(np.fft.rfft(bark_frames, 512, axis=1)) ** 2
    mean_spec = spec.mean(axis=0) + 1e-12
    mel = np.log10(_FB @ mean_spec + 1e-12)
    timbre = (mel - mel.mean()) * 10  # shape only, independent of loudness

    freqs = np.fft.rfftfreq(512, 1 / SR)
    centroid = float((freqs * mean_spec).sum() / mean_spec.sum())
    cum = np.cumsum(mean_spec) / mean_spec.sum()
    rolloff = float(freqs[np.searchsorted(cum, 0.85)])
    flatness = float(np.exp(np.mean(np.log(mean_spec))) / mean_spec.mean())
    pitch = _pitch(frames[idx][:200])
    voice = [pitch / 100, centroid / 100, rolloff / 100, flatness * 10]

    if segs:
        lengths = [(e - s) * HOP / SR for s, e in segs]
        gaps = [(segs[i + 1][0] - segs[i][1]) * HOP / SR for i in range(len(segs) - 1)]
        span = (segs[-1][1] - segs[0][0]) * HOP / SR
        rhythm = [float(np.mean(lengths)) * 10, float(np.median(gaps)) * 10 if gaps else 0.0,
                  len(segs) / max(span, 0.5)]
    else:
        rhythm = [0.0, 0.0, 0.0]

    stereo = audio.shape[1] == 2
    if stereo:
        lf = frame(audio[:, 0], FRAME, HOP)[idx]
        rf = frame(audio[:, 1], FRAME, HOP)[idx]
        ild = float(to_db((lf**2).mean()) - to_db((rf**2).mean()))
        a, b = (segs[0][0] * HOP, segs[-1][1] * HOP + FRAME) if segs else (0, len(mono))
        b = min(b, a + 4 * SR)  # a few seconds is plenty
        tdoa = _gcc_phat_ms(audio[a:b, 0], audio[a:b, 1]) if b - a > 64 else 0.0
        direction = [ild, tdoa]
    else:
        direction = [0.0, 0.0]

    vector = list(map(float, timbre)) + voice + rhythm + direction
    first = segs[0][0] * HOP if segs else 0
    last = segs[-1][1] * HOP + FRAME if segs else len(mono)
    return {"vector": vector, "barks": len(segs), "stereo": stereo,
            "first_sample": first, "last_sample": min(last, len(mono))}


def count_barks(audio: np.ndarray) -> int:
    return len(bark_segments(audio.mean(axis=1)))
