"""Bark detection: YAMNet (Google's AudioSet sound classifier) or a plain loudness rule."""

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np

WINDOW = 15600  # 0.975 s at 16 kHz, YAMNet's input size


def _load_interpreter(model_path: Path):
    errors = []
    for mod in ("ai_edge_litert.interpreter", "tflite_runtime.interpreter"):
        try:
            module = __import__(mod, fromlist=["Interpreter"])
            return module.Interpreter(model_path=str(model_path), num_threads=2)
        except ImportError as e:
            errors.append(f"{mod}: {e}")
    try:
        import tensorflow as tf  # type: ignore

        return tf.lite.Interpreter(model_path=str(model_path), num_threads=2)
    except ImportError as e:
        errors.append(f"tensorflow: {e}")
    raise ImportError("No TensorFlow Lite runtime found. Install `ai-edge-litert`.\n" + "\n".join(errors))


class YamnetDetector:
    def __init__(self, model_path: Path, class_map_path: Path, dog_classes: list[str]):
        if not model_path.exists():
            raise FileNotFoundError(f"YAMNet model not found at {model_path}. Run ./install.sh (or see README).")
        self.interp = _load_interpreter(model_path)
        inp = self.interp.get_input_details()[0]
        if list(inp["shape"]) != [WINDOW]:
            self.interp.resize_tensor_input(inp["index"], [WINDOW])
        self.interp.allocate_tensors()
        self.in_idx = inp["index"]
        self.out_idx = self.interp.get_output_details()[0]["index"]

        with open(class_map_path, newline="", encoding="utf-8") as f:
            names = [row["display_name"] for row in csv.DictReader(f)]
        self.class_names = names
        wanted = {c.lower() for c in dog_classes}
        self.dog_idx = [i for i, n in enumerate(names) if n.lower() in wanted]
        if not self.dog_idx:
            raise ValueError(f"None of {dog_classes} found in {class_map_path}")
        from .sounds import category_map

        self.categories = category_map(names, dog_classes)

    def category(self, name: str) -> str:
        return self.categories.get(name, "background")

    def scores(self, window: np.ndarray) -> np.ndarray:
        x = np.zeros(WINDOW, dtype=np.float32)
        x[: min(len(window), WINDOW)] = window[:WINDOW]
        self.interp.set_tensor(self.in_idx, x)
        self.interp.invoke()
        return self.interp.get_tensor(self.out_idx).reshape(-1)

    def dog_score(self, window: np.ndarray) -> tuple[float, str]:
        """Probability-like score that the window contains a dog, and the top class overall."""
        s = self.scores(window)
        top = self.class_names[int(np.argmax(s))]
        return float(np.max(s[self.dog_idx])), top


class EnergyDetector:
    """Fallback: anything louder than a threshold counts. Expect false positives."""

    def __init__(self, threshold_db: float):
        self.threshold_db = threshold_db

    def dog_score(self, window: np.ndarray, level_db: float = 0.0) -> tuple[float, str]:
        return (1.0 if level_db >= self.threshold_db else 0.0), "loud"

    def category(self, name: str) -> str:
        return "background"
