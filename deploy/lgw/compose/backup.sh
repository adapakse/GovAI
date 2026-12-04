#!/usr/bin/env bash
# Kopia zapasowa stanu Local Gateway: tożsamość bramki, klucz platformy, klucz i baza dziennika treści, outbox,
# pakiet konfiguracji. Spójne kopie SQLite przez `sqlite3 .backup` w kontenerze (bez zatrzymywania bramki).
# Wynik: /var/backups/govai-lgw/lgw-<data>.tar.gz (0600). Archiwum zawiera KLUCZE — przechowuj jak sekret.
set -euo pipefail
COMPOSE="docker compose -f /opt/govai-lgw/docker-compose.yml"
OUT=${GOVAI_LGW_BACKUP_DIR:-/var/backups/govai-lgw}
KEEP_DAYS=${GOVAI_LGW_BACKUP_KEEP_DAYS:-14}
STAMP=$(date +%Y%m%d-%H%M%S)
install -d -m 700 "$OUT"

$COMPOSE exec -T lgw python - <<'PY'
import os, shutil, sqlite3, tarfile
d = "/var/lib/govai"; tmp = "/tmp/lgw-backup"
shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
for name in ("outbox.sqlite", "journal.sqlite"):
    p = os.path.join(d, name)
    if os.path.exists(p):
        src = sqlite3.connect(p); dst = sqlite3.connect(os.path.join(tmp, name))
        src.backup(dst); dst.close(); src.close()
for name in ("identity.json", "platform-key.json", "journal.key", "bundle.json", "bundle.prev.json"):
    p = os.path.join(d, name)
    if os.path.exists(p):
        shutil.copy2(p, tmp)
with tarfile.open("/tmp/lgw-backup.tar.gz", "w:gz") as t:
    t.add(tmp, arcname="govai-lgw")
shutil.rmtree(tmp)
PY
$COMPOSE cp lgw:/tmp/lgw-backup.tar.gz "$OUT/lgw-$STAMP.tar.gz"
$COMPOSE exec -T lgw rm -f /tmp/lgw-backup.tar.gz
chmod 600 "$OUT/lgw-$STAMP.tar.gz"
find "$OUT" -name 'lgw-*.tar.gz' -mtime +"$KEEP_DAYS" -delete
echo "kopia: $OUT/lgw-$STAMP.tar.gz ($(du -h "$OUT/lgw-$STAMP.tar.gz" | cut -f1))"
