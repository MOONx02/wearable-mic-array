#!/bin/sh
# One-time (or update) install of vest6_process on the Hostinger VPS so /review Process works.
# Run as root:
#   curl -fsSL https://raw.githubusercontent.com/MOONx02/wearable-mic-array/main/esp32s3/tools/install_vest_process_hostinger.sh | sh
set -e

ROOT=/opt/vest-takes
REPO_URL=${VEST_REPO_URL:-https://github.com/MOONx02/wearable-mic-array.git}
ESP="$ROOT/esp32s3"
VENV="$ROOT/process-venv"
MODEL=${VEST_PROCESS_MODEL:-base.en}

echo "== packages =="
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git \
  libgl1 libegl1 libxkbcommon0 libdbus-1-3 libfontconfig1 libxcb-cursor0 \
  libglib2.0-0 libnss3 libx11-xcb1 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
  libxcb-render-util0 libxcb-shape0 libxcb-xfixes0 libxcb-xinerama0 libxcomposite1 \
  libxdamage1 libxi6 libxrandr2 libxrender1 libxkbfile1 2>/dev/null || \
apt-get install -y -qq python3 python3-venv python3-pip git libgl1 libegl1 libxkbcommon0 libdbus-1-3 libfontconfig1

echo "== esp32s3 tools =="
if [ -d "$ROOT/repo/.git" ]; then
  git -C "$ROOT/repo" fetch --depth 1 origin main
  git -C "$ROOT/repo" checkout -f FETCH_HEAD
else
  rm -rf "$ROOT/repo"
  git clone --depth 1 --branch main "$REPO_URL" "$ROOT/repo"
fi
rm -rf "$ESP"
mkdir -p "$ESP/tools"
# Only what process needs (keeps the tree small).
cp -a "$ROOT/repo/esp32s3/tools/vest6_process.py" "$ESP/tools/"
cp -a "$ROOT/repo/esp32s3/tools/sd_import.py" "$ESP/tools/"
cp -a "$ROOT/repo/esp32s3/mic_camera_view.py" "$ESP/"
cp -a "$ROOT/repo/esp32s3/mic_camera_view360.py" "$ESP/"
cp -a "$ROOT/repo/esp32s3/mic_caption_view.py" "$ESP/"  # sd_import imports this for HOP / Whisper helpers
# Keep upload server + review page in sync while we're here.
if [ -f "$ROOT/repo/esp32s3/tools/take_upload_server.py" ]; then
  cp -a "$ROOT/repo/esp32s3/tools/take_upload_server.py" "$ROOT/take_upload_server.py"
  mkdir -p "$ROOT/vest_takes_web"
  cp -a "$ROOT/repo/esp32s3/tools/vest_takes_web/review.html" "$ROOT/vest_takes_web/review.html"
fi

echo "== process venv =="
if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV"
fi
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q "numpy" "faster-whisper" "PySide6" "pyserial"

echo "== whisper model ($MODEL) =="
HF_HUB_DISABLE_TELEMETRY=1 "$VENV/bin/python" - <<PY
from faster_whisper import WhisperModel
print("loading $MODEL …", flush=True)
WhisperModel("$MODEL", device="cpu", compute_type="int8")
print("model ready", flush=True)
PY

echo "== import check =="
cd "$ESP"
QT_QPA_PLATFORM=offscreen HF_HUB_DISABLE_TELEMETRY=1 \
  "$VENV/bin/python" "$ESP/tools/vest6_process.py" --help >/dev/null
echo "vest6_process --help ok"

echo "== systemd =="
mkdir -p /etc/systemd/system/vest-takes.service.d
cat > /etc/systemd/system/vest-takes.service.d/process.conf <<EOF
[Service]
Environment=VEST_PROCESS_PY=$VENV/bin/python
Environment=VEST_PROCESS_DIR=$ESP
Environment=VEST_PROCESS_MODEL=$MODEL
Environment=QT_QPA_PLATFORM=offscreen
Environment=HF_HUB_DISABLE_TELEMETRY=1
EOF
systemctl daemon-reload
systemctl restart vest-takes.service
sleep 2
systemctl --no-pager --full status vest-takes.service | head -25
echo
curl -sS http://127.0.0.1:8780/health; echo
echo
echo "Done. Open http://187.77.27.36:8780/review — Process should work for 6/8-mic takes."
