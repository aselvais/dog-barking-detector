"""Microphone diagnostics: spot a blocked or muted mic and say how to fix it."""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import time

import numpy as np

from .audio import SR, Downsampler, level_dba
from .config import Config

log = logging.getLogger("barkdetector")

IS_MAC = sys.platform == "darwin"


def mac_input_volume() -> int | None:
    """The macOS input volume (0-100) from System Settings > Sound > Input, or None."""
    if not IS_MAC or not shutil.which("osascript"):
        return None
    try:
        out = subprocess.run(["osascript", "-e", "input volume of (get volume settings)"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out)
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


def silence_help() -> str:
    """Explain why a mic delivers pure digital silence on this platform."""
    if IS_MAC:
        return (
            "The microphone delivers pure silence (every sample is exactly 0). On a Mac this almost always\n"
            "means macOS has not given microphone access to the app you started bark from.\n"
            "  1. Open System Settings > Privacy & Security > Microphone.\n"
            "  2. Turn ON the app you run bark in (Terminal, iTerm, Visual Studio Code, ...).\n"
            "     If it is not in the list, run 'bark mic-test' in that app again: macOS asks the first time.\n"
            "     If you clicked 'Don't Allow' before, reset the answer with:  tccutil reset Microphone\n"
            "     (then run 'bark mic-test' again and click Allow).\n"
            "  3. Quit that app completely (Cmd+Q) and open it again: the permission only applies after a restart.\n"
            "  4. Check System Settings > Sound > Input: 'MacBook Air Microphone' selected, input volume not at 0."
        )
    return (
        "The microphone delivers pure silence (every sample is exactly 0). Check that the right device is set\n"
        "in config.yaml (bark devices), that it is not muted (alsamixer, press F4 for capture) and that\n"
        "the user running bark is in the 'audio' group."
    )


def low_volume_help(vol: int) -> str:
    return (f"The macOS input volume is only {vol}%. Barks will be recorded very quietly and the dB values\n"
            "will be off. Set it to about 75% in System Settings > Sound > Input (or run:\n"
            "  osascript -e 'set volume input volume 75' )\n"
            "keep it there, and run 'bark calibrate' again afterwards.")


def check_input_volume() -> None:
    """Warn at start-up if the Mac's input volume is set very low."""
    vol = mac_input_volume()
    if vol is not None and vol < 40:
        log.warning(low_volume_help(vol))


def mic_test(cfg: Config, seconds: float) -> int:
    """Record a few seconds, show a level meter and diagnose problems. Returns an exit code."""
    import sounddevice as sd

    sr, ch = int(cfg["audio"]["samplerate"]), int(cfg["audio"]["channels"])
    device = cfg["audio"]["device"]
    offset = float(cfg["audio"]["calibration_offset_db"])
    try:
        name = sd.query_devices(device, "input")["name"]
    except Exception as e:  # noqa: BLE001 - show any device error plainly
        print(f"Cannot open input device {device!r}: {e}\nRun 'bark devices' and fix audio: device in config.yaml.")
        return 2

    print(f"Testing '{name}' ({sr} Hz, {ch} ch) for {seconds:.0f} s. Talk, clap or snap your fingers...")
    down = Downsampler(sr // SR, ch)
    peak = 0.0
    nonzero = False
    t_end = time.time() + seconds
    with sd.InputStream(device=device, channels=ch, samplerate=sr, dtype="float32") as s:
        while time.time() < t_end:
            block, _ = s.read(sr // 4)
            nonzero |= bool(np.any(block))
            p = float(np.abs(block).max())
            peak = max(peak, p)
            db = level_dba(down.process(block).mean(axis=1), offset)
            bar = "#" * max(0, min(50, int((db - 20) / 2)))
            print(f"\r  {db:5.1f} dB(A) |{bar:<50}|", end="", flush=True)
    print()

    if not nonzero:
        print("\nPROBLEM: " + silence_help())
        return 1
    vol = mac_input_volume()
    if vol is not None and vol < 40:
        print("\nWARNING: " + low_volume_help(vol))
    if peak < 0.01:
        print(f"\nThe mic works but the signal is very weak (loudest sample {peak:.3f}). Make some noise close to it,"
              "\nor raise the input volume / gain.")
        return 1
    if peak > 0.98:
        print("\nWARNING: the signal clipped. Lower the input volume / gain a little.")
    print(f"\nOK: the microphone works (loudest sample {peak:.2f}).")
    return 0
