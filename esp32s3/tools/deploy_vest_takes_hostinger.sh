#!/bin/sh
# Run as root on the Hostinger VPS to install/update the take upload + browse page.
#   curl -fsSL https://raw.githubusercontent.com/MOONx02/wearable-mic-array/main/esp32s3/tools/deploy_vest_takes_hostinger.sh | sh
set -e
url="https://raw.githubusercontent.com/MOONx02/wearable-mic-array/main/esp32s3/tools/take_upload_server.py"
dest="/opt/vest-takes/take_upload_server.py"
mkdir -p /opt/vest-takes
curl -fsSL "$url" -o "$dest"
chmod 755 "$dest"
systemctl restart vest-takes.service
sleep 1
systemctl --no-pager --full status vest-takes.service | head -20
echo
curl -sS http://127.0.0.1:8780/health; echo
code=$(curl -sS -o /tmp/vest-takes-home.html -w "%{http_code}" http://127.0.0.1:8780/)
echo "GET / -> HTTP $code"
head -c 120 /tmp/vest-takes-home.html; echo
echo
echo "Open http://187.77.27.36:8780/ and paste the token from /etc/vest-takes/token"
