#!/usr/bin/env bash
# Instalacja GovAI Local Gateway na VM z Dockerem (jako root). Idempotentna.
#   sudo ./install.sh                      # /opt/govai-lgw, wolumen Dockera
#   GOVAI_LGW_DATA_DEVICE=/dev/sdc1 sudo ./install.sh   # osobny dysk na stan (zalecane)
# Potem: edytuj /opt/govai-lgw/.env, `systemctl start govai-lgw`, `docker compose exec lgw govai-lgw enroll <token>`.
set -euo pipefail
DEST=/opt/govai-lgw
SRC=$(cd "$(dirname "$0")" && pwd)

[ "$(id -u)" = 0 ] || { echo "uruchom jako root (sudo)"; exit 1; }
command -v docker >/dev/null || { echo "brak Dockera — zainstaluj Docker Engine + plugin compose"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "brak pluginu docker compose"; exit 1; }

install -d -m 750 "$DEST"
install -m 644 "$SRC/docker-compose.yml" "$DEST/docker-compose.yml"
[ -f "$DEST/.env" ] || { install -m 600 "$SRC/.env.example" "$DEST/.env"; echo "utworzono $DEST/.env — uzupełnij"; }
[ -f "$DEST/allowed-providers.txt" ] || install -m 644 "$SRC/allowed-providers.txt.example" "$DEST/allowed-providers.txt"
install -m 755 "$SRC/backup.sh" "$DEST/backup.sh"

# Osobny dysk na stan: montowany w /var/lib/govai-lgw i podstawiany jako wolumen bind.
if [ -n "${GOVAI_LGW_DATA_DEVICE:-}" ]; then
  MNT=/var/lib/govai-lgw
  install -d "$MNT"
  blkid "$GOVAI_LGW_DATA_DEVICE" >/dev/null 2>&1 || mkfs.ext4 -q "$GOVAI_LGW_DATA_DEVICE"
  UUID=$(blkid -s UUID -o value "$GOVAI_LGW_DATA_DEVICE")
  grep -q "$UUID" /etc/fstab || echo "UUID=$UUID $MNT ext4 defaults,nofail,noexec,nosuid,nodev 0 2" >> /etc/fstab
  mountpoint -q "$MNT" || mount "$MNT"
  chown 10001:10001 "$MNT" && chmod 700 "$MNT"
  docker volume inspect govai-lgw-data >/dev/null 2>&1 || \
    docker volume create --driver local --opt type=none --opt o=bind --opt device="$MNT" govai-lgw-data >/dev/null
  echo "stan bramki na $GOVAI_LGW_DATA_DEVICE → $MNT (wolumen govai-lgw-data)"
fi

install -m 644 "$SRC/govai-lgw.service" /etc/systemd/system/govai-lgw.service
systemctl daemon-reload
systemctl enable govai-lgw >/dev/null

# Kopia zapasowa stanu codziennie o 02:30 (outbox, dziennik treści, tożsamość) → /var/backups/govai-lgw
cat > /etc/cron.d/govai-lgw-backup <<'CRON'
30 2 * * * root /opt/govai-lgw/backup.sh >> /var/log/govai-lgw-backup.log 2>&1
CRON
chmod 644 /etc/cron.d/govai-lgw-backup

cat <<EOF

Zainstalowano w $DEST. Dalej:
  1. $DEST/.env — obraz (wersja/skrót), GOVAI_LGW_PLATFORM_URL, poświadczenia dostawców
  2. $DEST/allowed-providers.txt — hosty dostawców AI (zalecane)
  3. systemctl start govai-lgw && docker compose -f $DEST/docker-compose.yml exec lgw govai-lgw enroll <token>
  4. docker compose -f $DEST/docker-compose.yml exec lgw govai-lgw status

Zapora wychodząca (standard §18.4): dozwolone tylko DNS oraz 443/tcp do platformy i dostawców z listy, np. ufw:
  ufw default deny outgoing; ufw allow out 53; ufw allow out to <IP platformy> port 443 proto tcp
  ufw allow out to <IP dostawcy> port 443 proto tcp   # dla każdego hosta z allowed-providers.txt
Wejście: port ${GOVAI_LGW_PORT:-8001} tylko z sieci aplikacji klienta (domyślnie bind 127.0.0.1).
EOF
