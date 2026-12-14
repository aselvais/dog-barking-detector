"""Tell which dog is barking: k-nearest-neighbours on the acoustic fingerprint.

The model is trained from clips you label yourself (`python -m barkdetector label`,
then `python -m barkdetector train`). Until then every episode is logged as "unknown".
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np

from .features import FEATURE_GROUPS

NOT_A_DOG = "not_a_dog"


def _group_weights(direction_weight: float, stereo: bool) -> np.ndarray:
    """Give each feature group roughly equal say, whatever its number of values."""
    w = []
    for name, n in FEATURE_GROUPS.items():
        g = 1.0 / np.sqrt(n)
        if name == "direction":
            g *= direction_weight if stereo else 0.0
        w += [g] * n
    return np.array(w)


class DogIdentifier:
    def __init__(self, data: dict):
        self.labels = data["labels"]
        self.X = np.array(data["X"], dtype=float)
        self.mean = np.array(data["mean"])
        self.std = np.array(data["std"])
        self.weights = np.array(data["weights"])
        self.k = data.get("k", 5)
        self.max_dist = data.get("max_dist", float("inf"))

    # ------------------------------------------------------------------ training
    @classmethod
    def train(cls, vectors: list[list[float]], labels: list[str], stereo: bool,
              direction_weight: float) -> "DogIdentifier":
        X = np.array(vectors, dtype=float)
        mean, std = X.mean(axis=0), X.std(axis=0) + 1e-6
        weights = _group_weights(direction_weight, stereo)
        Z = (X - mean) / std * weights
        # Reject far-away sounds: 2x the typical distance to the nearest same-label example.
        nn = []
        for i in range(len(Z)):
            same = [j for j in range(len(Z)) if j != i and labels[j] == labels[i]]
            if same:
                nn.append(np.min(np.linalg.norm(Z[same] - Z[i], axis=1)))
        max_dist = float(np.percentile(nn, 95) * 2) if nn else float("inf")
        k = int(min(5, max(1, min(Counter(labels).values()))))
        return cls({"labels": labels, "X": Z.tolist(), "mean": mean.tolist(), "std": std.tolist(),
                    "weights": weights.tolist(), "k": k, "max_dist": max_dist})

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"labels": self.labels, "X": self.X.tolist(), "mean": self.mean.tolist(),
                                    "std": self.std.tolist(), "weights": self.weights.tolist(),
                                    "k": self.k, "max_dist": self.max_dist}))

    @classmethod
    def load(cls, path: Path) -> "DogIdentifier | None":
        if not path.exists():
            return None
        return cls(json.loads(path.read_text()))

    # ------------------------------------------------------------------ prediction
    def predict(self, vector: list[float], exclude: int | None = None) -> tuple[str, float]:
        z = (np.array(vector) - self.mean) / self.std * self.weights
        d = np.linalg.norm(self.X - z, axis=1)
        if exclude is not None:
            d[exclude] = np.inf
        order = np.argsort(d)[: self.k]
        if d[order[0]] > self.max_dist:
            return "unknown", 0.0
        votes: Counter = Counter()
        for i in order:
            votes[self.labels[i]] += 1.0 / (d[i] + 1e-6)
        label, v = votes.most_common(1)[0]
        return label, float(v / sum(votes.values()))

    def leave_one_out_accuracy(self) -> float:
        hits = 0
        for i in range(len(self.X)):
            z = self.X[i] / self.weights.clip(1e-9) * self.std + self.mean  # back to raw
            label, _ = self.predict(z.tolist(), exclude=i)
            hits += label == self.labels[i]
        return hits / max(len(self.X), 1)


def decide(identifier: DogIdentifier | None, vector: list[float], min_conf: float) -> tuple[str, float]:
    if identifier is None:
        return "unknown", 0.0
    label, conf = identifier.predict(vector)
    if conf < min_conf:
        return "unknown", conf
    return label, conf
