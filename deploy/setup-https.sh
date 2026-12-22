#!/usr/bin/env bash
# Gives AI in Ideal an https address, so browsers allow voice input and location.
# Run on the server:  sudo bash /var/www/ai-service-desk/deploy/setup-https.sh [name]
# The name defaults to 102-210-149-128.sslip.io, a free name that points at this server.
# It adds one nginx site next to the existing ones (they aren't changed), gets a free
# Let's Encrypt certificate that renews itself, and sets APP_URL for email links.
set -euo pipefail

NAME="${1:-102-210-149-128.sslip.io}"
APP_DIR=/var/www/ai-service-desk
SITE=/etc/nginx/sites-available/ai-service-desk
LINK=/etc/nginx/sites-enabled/ai-service-desk

if [ "$(id -u)" -ne 0 ]; then echo "Run it with sudo: sudo bash $0"; exit 1; fi
command -v nginx >/dev/null || { echo "nginx isn't installed on this server."; exit 1; }

echo "==> 1/5 Adding the nginx site for $NAME"
if [ -e "$SITE" ] && grep -q "ssl_certificate" "$SITE"; then
  echo "    $SITE already has a certificate; keeping it."
else
  cat > "$SITE" <<NGINX
server {
    listen 80;
    server_name $NAME;
    client_max_body_size 20m;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_buffering off;
        proxy_read_timeout 300s;
    }
}
NGINX
fi
ln -sf "$SITE" "$LINK"
if ! nginx -t; then
  echo "nginx rejected the new site, so it was removed again and nothing changed."
  rm -f "$LINK"
  exit 1
fi
systemctl reload nginx

echo "==> 2/5 Installing certbot"
if ! command -v certbot >/dev/null; then
  apt-get update -qq
  apt-get install -y certbot python3-certbot-nginx
fi

echo "==> 3/5 Getting the certificate (it asks for an email and the Let's Encrypt terms)"
certbot --nginx -d "$NAME" --redirect

echo "==> 4/5 Setting APP_URL=https://$NAME"
ENV="$APP_DIR/backend/.env"
if [ -f "$ENV" ]; then
  if grep -q '^APP_URL=' "$ENV"; then sed -i "s|^APP_URL=.*|APP_URL=https://$NAME|" "$ENV"
  else echo "APP_URL=https://$NAME" >> "$ENV"; fi
else
  echo "    $ENV not found; set APP_URL=https://$NAME there yourself."
fi
systemctl restart ai-service-desk

echo "==> 5/5 Checking"
sleep 3
if curl -fsS --max-time 15 "https://$NAME/api/health" >/dev/null; then
  echo "Done. Open https://$NAME  (voice input and location now work there)."
else
  echo "The certificate is in place, but https://$NAME didn't answer yet."
  echo "Check: systemctl status ai-service-desk   and   sudo nginx -t"
fi
