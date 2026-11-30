#!/bin/sh
# Run as root on the Hostinger VPS to install/update the take upload + browse + review pages.
#   curl -fsSL https://raw.githubusercontent.com/MOONx02/wearable-mic-array/main/esp32s3/tools/deploy_vest_takes_hostinger.sh | sh
set -e
base="https://raw.githubusercontent.com/MOONx02/wearable-mic-array/main/esp32s3/tools"
dest="/opt/vest-takes"
mkdir -p "$dest/vest_takes_web"
curl -fsSL "$base/take_upload_server.py" -o "$dest/take_upload_server.py"
curl -fsSL "$base/vest_takes_web/review.html" -o "$dest/vest_takes_web/review.html"
chmod 755 "$dest/take_upload_server.py"
systemctl restart vest-takes.service
sleep 1
systemctl --no-pager --full status vest-takes.service | head -20
echo
curl -sS http://127.0.0.1:8780/health; echo
code=$(curl -sS -o /tmp/vest-takes-home.html -w "%{http_code}" http://127.0.0.1:8780/)
echo "GET / -> HTTP $code"
code=$(curl -sS -o /tmp/vest-review.html -w "%{http_code}" http://127.0.0.1:8780/review)
echo "GET /review -> HTTP $code"
echo
echo "Browse:  http://187.77.27.36:8780/"
echo "Review:  http://187.77.27.36:8780/review"
echo "Token:   $(cat /etc/vest-takes/token 2>/dev/null || echo '(see /etc/vest-takes/token)')"
