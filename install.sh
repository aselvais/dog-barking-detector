#!/usr/bin/env bash
# Installs the dog bark detector on a Raspberry Pi (Raspberry Pi OS 64-bit, Bookworm or newer).
# Run from the project folder:  ./install.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

echo "==> Installing system packages"
sudo apt-get update
sudo apt-get install -y python3-venv python3-dev libportaudio2 alsa-utils curl sqlite3

echo "==> Creating Python virtual environment in .venv"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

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

echo "==> Installing the systemd service"
sudo usermod -aG audio "$USER"
sed -e "s#__USER__#$USER#g" -e "s#__DIR__#$DIR#g" deploy/barkdetector.service \
  | sudo tee /etc/systemd/system/barkdetector.service > /dev/null
sudo systemctl daemon-reload

cat <<MSG

Installed. Next steps (see README):
  1. .venv/bin/python -m barkdetector devices         # find your microphone
  2. edit config.yaml (audio.device, channels, dog names)
  3. .venv/bin/python -m barkdetector calibrate        # check levels / calibrate dB
  4. sudo systemctl enable --now barkdetector          # start now and at every boot
  5. journalctl -u barkdetector -f                     # watch it work
  6. open http://$(hostname).local:8080 on your phone or laptop: the web dashboard
MSG
