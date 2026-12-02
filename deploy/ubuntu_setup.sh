#!/usr/bin/env bash
# Task Vision serverini Ubuntu VPS ga o'rnatish yoki yangilash.
#
#   sudo bash ubuntu_setup.sh                 # IP manzil orqali (http)
#   sudo bash ubuntu_setup.sh taskvision.uz   # domen bilan (https, Let's Encrypt)
#
# Qayta ishga tushirsa, kodni yangilaydi va xizmatni qayta yuklaydi. Ma'lumotlar o'chmaydi.
set -euo pipefail

DOMAIN="${1:-}"
APP=/opt/task-vision
DATA=/var/lib/task-vision
REPO=https://github.com/Husan08092004/task-vision.git
SVC=task-vision

[ "$(id -u)" -eq 0 ] || { echo "sudo bilan ishga tushiring: sudo bash $0 $DOMAIN"; exit 1; }

echo "== 1/6 Paketlar"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y -q
apt-get install -y -q python3 python3-venv git nginx curl

echo "== 2/6 Kod: $APP"
if [ -d "$APP/.git" ]; then
  git -C "$APP" fetch -q origin && git -C "$APP" reset -q --hard origin/main
else
  git clone -q "$REPO" "$APP"
fi

echo "== 3/6 Python muhiti"
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --upgrade pip
"$APP/.venv/bin/pip" install -q -r "$APP/requirements-server.txt"

echo "== 4/6 Xizmat (systemd)"
id taskvision >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin taskvision
mkdir -p "$DATA"
chown -R taskvision:taskvision "$DATA"
chmod 750 "$DATA"
cat > /etc/systemd/system/$SVC.service <<EOF
[Unit]
Description=Task Vision server
After=network-online.target
Wants=network-online.target

[Service]
User=taskvision
Group=taskvision
Environment=TV_DATA=$DATA
Environment=PYTHONIOENCODING=utf-8
WorkingDirectory=$APP
ExecStart=$APP/.venv/bin/python $APP/server.py --port 8000 --local-only
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$DATA
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable -q $SVC
systemctl restart $SVC

echo "== 5/6 nginx"
cat > /etc/nginx/sites-available/$SVC <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name ${DOMAIN:-_};
    client_max_body_size 60m;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
    }
}
EOF
ln -sf /etc/nginx/sites-available/$SVC /etc/nginx/sites-enabled/$SVC
[ -z "$DOMAIN" ] && rm -f /etc/nginx/sites-enabled/default
nginx -t -q
systemctl reload nginx
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow OpenSSH >/dev/null
  ufw allow 'Nginx Full' >/dev/null
fi

echo "== 6/6 HTTPS"
if [ -n "$DOMAIN" ]; then
  apt-get install -y -q certbot python3-certbot-nginx
  certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos --register-unsafely-without-email --redirect \
    || echo "DIQQAT: sertifikat olinmadi. Domen DNS'i shu server IP manziliga yo'naltirilganini tekshiring va skriptni qayta ishga tushiring."
  # IP manzil orqali kirganlarni ham https domenga yo'naltiramiz
  cat > /etc/nginx/sites-available/$SVC-ip <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    return 301 https://$DOMAIN\$request_uri;
}
EOF
  ln -sf /etc/nginx/sites-available/$SVC-ip /etc/nginx/sites-enabled/$SVC-ip
  rm -f /etc/nginx/sites-enabled/default
  nginx -t -q && systemctl reload nginx
else
  rm -f /etc/nginx/sites-enabled/$SVC-ip
  nginx -t -q && systemctl reload nginx
fi

sleep 2
if curl -fsS -m 5 http://127.0.0.1:8000/api/status >/dev/null; then
  IP=$(curl -fsS -m 5 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')
  echo
  if [ -n "$DOMAIN" ]; then SITE="https://$DOMAIN"; else SITE="http://$IP"; fi
  echo "Tayyor. Sayt: $SITE"
  echo "Birinchi kirishda administrator yarating. Ma'lumotlar: $DATA"
  echo "Jurnal: journalctl -u $SVC -f"
else
  echo "Server javob bermadi. Jurnal: journalctl -u $SVC -n 50"; exit 1
fi
