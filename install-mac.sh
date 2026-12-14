#!/usr/bin/env bash
# Installs the dog bark detector on a Mac (Apple Silicon or Intel, macOS 13+).
# Run from the project folder:   ./install-mac.sh
# Add --service to also make it start automatically when you log in.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

echo "==> Looking for Python 3.10 or newer"
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY="$(command -v "$c")"; break
  fi
done
if [ -z "$PY" ]; then
  if command -v brew >/dev/null 2>&1; then
    echo "    Installing Python with Homebrew"
    brew install python@3.12
    PY="$(brew --prefix python@3.12)/bin/python3.12"
  else
    cat <<MSG
The Python that comes with macOS (3.9) is too old. Install a newer one, then re-run this script:
  - Homebrew (https://brew.sh):  brew install python@3.12
  - or the installer from https://www.python.org/downloads/macos/
MSG
    exit 1
  fi
fi
echo "    Using $PY ($("$PY" --version))"

echo "==> Creating Python virtual environment in .venv"
"$PY" -m venv .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt

echo "==> Downloading the YAMNet sound classifier (about 4 MB)"
mkdir -p models data
[ -f models/yamnet.tflite ] || curl -fL -o models/yamnet.tflite \
  https://storage.googleapis.com/download.tensorflow.org/models/tflite/task_library/audio_classification/android/lite-model_yamnet_classification_tflite_1.tflite
[ -f models/yamnet_class_map.csv ] || curl -fL -o models/yamnet_class_map.csv \
  https://raw.githubusercontent.com/tensorflow/models/master/research/audioset/yamnet/yamnet_class_map.csv

[ -f config.yaml ] || cp config.example.yaml config.yaml

echo "==> Checking the classifier loads"
.venv/bin/python - <<'PY'
from barkdetector.classifier import YamnetDetector
from pathlib import Path
d = YamnetDetector(Path("models/yamnet.tflite"), Path("models/yamnet_class_map.csv"), ["Dog", "Bark"])
print("YAMNet OK, dog classes:", [d.class_names[i] for i in d.dog_idx])
PY

echo "==> Adding the 'bark' command to ~/.zshrc"
ALIAS="alias bark='$DIR/.venv/bin/python -m barkdetector -c $DIR/config.yaml'"
touch "$HOME/.zshrc"
grep -v "^alias bark=" "$HOME/.zshrc" > "$HOME/.zshrc.bark-tmp" || true
echo "$ALIAS" >> "$HOME/.zshrc.bark-tmp"
mv "$HOME/.zshrc.bark-tmp" "$HOME/.zshrc"

if [ "${1:-}" = "--service" ]; then
  echo "==> Installing the login agent (starts the detector when you log in)"
  mkdir -p "$HOME/Library/LaunchAgents" "$DIR/data"
  PLIST="$HOME/Library/LaunchAgents/com.barkdetector.plist"
  sed -e "s#__DIR__#$DIR#g" deploy/com.barkdetector.plist > "$PLIST"
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  echo "    Started. Output goes to $DIR/data/barkdetector.log"
fi

cat <<MSG

Installed. Open a NEW Terminal window (or run: source ~/.zshrc), then
(README section "Running on a Mac"):
  1. bark devices      # find your microphone
  2. bark mic-test     # macOS asks for microphone access: click Allow
  3. bark calibrate    # set the dB level
  4. bark -v run       # test, Ctrl+C to stop
  5. while it runs, open http://localhost:8080 (web dashboard)
MSG
