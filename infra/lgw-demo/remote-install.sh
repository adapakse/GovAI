#!/usr/bin/env bash
# Instalacja / aktualizacja Local Gateway demo GovAI na VM danych (vm-govai-data) — uruchamiane przez
# infra/lgw-demo/deploy.sh (az vm run-command). Demo GovAI działa jak u klienta: paczka compose z wydania GitHub,
# rejestracja tokenem, klucze dostawców lokalnie (Key Vault przez tożsamość VM), Azure OpenAI platformy tożsamością VM.
#
# Zmienne (ustawia deploy.sh): LGW_VERSION (np. lgw-v0.1.0), LGW_IMAGE_DIGEST (sha256:…), LGW_ENV (int|prod),
#   PLATFORM_URL, AZURE_ENDPOINT, KEY_VAULT_NAME, TOKEN_SECRET (nazwa sekretu z tokenem rejestracji; może nie istnieć).
# Idempotentny; sukces = GOVAI_RESULT=OK.
set -eu; set -o pipefail 2>/dev/null || true
: "${LGW_VERSION:?}" "${LGW_IMAGE_DIGEST:?}" "${LGW_ENV:?}" "${PLATFORM_URL:?}" "${AZURE_ENDPOINT:?}" "${KEY_VAULT_NAME:?}" "${TOKEN_SECRET:?}"
DEST=/opt/govai-lgw
RELEASE="https://github.com/adapakse/GovAI/releases/download/$LGW_VERSION"
log() { echo "$(date '+%F %T') [lgw-demo] $*"; }
die() { log "BŁĄD: $*"; exit 1; }

imds_token() {
  curl -sS -H Metadata:true "http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=$1" | jq -r .access_token
}
kv_get() {   # kv_get <token> <nazwa> → wartość albo pusty (404)
  local body code
  body=$(mktemp)
  code=$(curl -sS -o "$body" -w '%{http_code}' -H "Authorization: Bearer $1" \
    "https://${KEY_VAULT_NAME}.vault.azure.net/secrets/$2?api-version=7.4")
  case $code in
    200) jq -r .value "$body"; rm -f "$body" ;;
    404) rm -f "$body" ;;
    *) rm -f "$body"; die "Key Vault $KEY_VAULT_NAME: sekret $2 — HTTP $code" ;;
  esac
}

# ── paczka compose z wydania (publiczne, podpisane) ──────────────────────────────────────────────
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
ver="${LGW_VERSION#lgw-v}"
asset="govai-lgw-compose-$ver.tar.gz"
curl -fsSL -o "$tmp/$asset" "$RELEASE/$asset"
curl -fsSL -o "$tmp/SHA256SUMS" "$RELEASE/SHA256SUMS"
# SHA256SUMS wydania: "<suma>  <nazwa pliku>" — sprawdzamy tylko wiersz paczki compose, w katalogu z plikiem
(cd "$tmp" && grep " $asset\$" SHA256SUMS | sha256sum -c --quiet -) \
  || die "suma SHA256 paczki compose nie zgadza się z SHA256SUMS wydania"
tar -xzf "$tmp/$asset" -C "$tmp"
log "paczka $LGW_VERSION pobrana i zweryfikowana"

# install.sh wydania: /opt/govai-lgw, systemd, cron kopii; stan na dysku danych VM (katalog obok danych INT)
export GOVAI_LGW_DATA_DEVICE=""
bash "$tmp/compose/install.sh" >/dev/null
[ -f "$DEST/allowed-providers.txt" ] || cp "$tmp/compose/allowed-providers.txt.example" "$DEST/allowed-providers.txt"

# ── .env: sekrety z Key Vault (tożsamość VM), nic na stdout ─────────────────────────────────────
token=$(imds_token "https%3A%2F%2Fvault.azure.net") || die "brak tokenu IMDS"
sfx=$([ "$LGW_ENV" = int ] && echo "-int" || echo "")
anthropic=$(kv_get "$token" "anthropic-api-key$sfx")
deepseek=$(kv_get "$token" "deepseek-api-key$sfx")
journal_key=$(kv_get "$token" "lgw-demo-$LGW_ENV-journal-key")
if [ -z "$journal_key" ]; then
  # klucz dziennika treści generowany raz i odkładany do KV (dostęp Secrets Officer VM — jeśli brak, zostaje plik na wolumenie)
  journal_key=$(openssl rand -hex 32)
  code=$(curl -sS -o /dev/null -w '%{http_code}' -X PUT -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
    -d "{\"value\":\"$journal_key\"}" "https://${KEY_VAULT_NAME}.vault.azure.net/secrets/lgw-demo-$LGW_ENV-journal-key?api-version=7.4")
  [ "$code" = 200 ] && log "klucz dziennika treści zapisany w KV (lgw-demo-$LGW_ENV-journal-key)" \
    || { log "KV nie przyjął klucza dziennika (HTTP $code) — klucz zostaje w pliku journal.key na wolumenie"; journal_key=""; }
fi
umask 077
{
  echo "GOVAI_LGW_IMAGE=ghcr.io/adapakse/govai-gateway@$LGW_IMAGE_DIGEST"
  echo "GOVAI_LGW_PLATFORM_URL=$PLATFORM_URL"
  echo "GOVAI_LGW_STALE_BEHAVIOUR=continue"
  echo "GOVAI_LGW_AZURE_MANAGED_IDENTITY=1"
  echo "GOVAI_LGW_AZURE_ENDPOINT=$AZURE_ENDPOINT"
  [ -n "$anthropic" ] && echo "GOVAI_LGW_PROVIDER_KEY_ANTHROPIC=$anthropic"
  [ -n "$deepseek" ] && echo "GOVAI_LGW_PROVIDER_KEY_DEEPSEEK=$deepseek"
  [ -n "$journal_key" ] && echo "GOVAI_LGW_JOURNAL_KEY=$journal_key"
  # edge (Container Apps) dochodzi po IP prywatnym VM; NSG wpuszcza 8001 tylko z podsieci ACA
  echo "GOVAI_LGW_BIND=0.0.0.0"
  echo "GOVAI_LGW_PORT=8001"
  echo "GOVAI_LGW_ALLOWED_PROVIDERS=./allowed-providers.txt"
} > "$DEST/.env"
anthropic=""; deepseek=""; journal_key=""
# przypięta lista: Azure OpenAI platformy + typy dostawców z kluczami lokalnymi
host=$(echo "$AZURE_ENDPOINT" | sed -E 's|https?://([^/]+).*|\1|')
printf '# Local Gateway demo GovAI — dozwolone hosty/typy dostawców\n%s\nazure\nanthropic\ndeepseek\n' "$host" > "$DEST/allowed-providers.txt"
log ".env i lista dostawców zapisane (klucze z KV: $(grep -c PROVIDER_KEY "$DEST/.env") dostawców)"

# ── start / aktualizacja ────────────────────────────────────────────────────────────────────────
systemctl enable --now govai-lgw >/dev/null 2>&1 || true
(cd "$DEST" && docker compose pull -q && docker compose up -d --remove-orphans) >/dev/null
for _ in $(seq 1 60); do
  s=$(docker inspect govai-lgw --format '{{.State.Health.Status}}' 2>/dev/null || true)
  [ "$s" = healthy ] && break; sleep 3
done
[ "$s" = healthy ] || { docker logs --tail 40 govai-lgw; die "bramka nie osiągnęła stanu healthy"; }
log "kontener govai-lgw healthy (obraz po skrócie $LGW_IMAGE_DIGEST)"

# ── rejestracja (token z KV, jednorazowy) ───────────────────────────────────────────────────────
if docker exec govai-lgw govai-lgw status | grep -q "Tożsamość:   bramka"; then
  log "bramka już zarejestrowana"
else
  enroll_token=$(kv_get "$token" "$TOKEN_SECRET")
  if [ -z "$enroll_token" ]; then
    log "brak sekretu $TOKEN_SECRET w KV — bramka czeka na rejestrację (panel INT → Bramki → Dodaj → token → KV)"
  else
    docker exec govai-lgw govai-lgw enroll "$enroll_token" --deployment vm-compose | head -1
    enroll_token=""
    # token zużyty — usuwamy sekret (soft delete), żeby nie leżał w KV
    curl -sS -o /dev/null -X DELETE -H "Authorization: Bearer $token" \
      "https://${KEY_VAULT_NAME}.vault.azure.net/secrets/$TOKEN_SECRET?api-version=7.4" || true
    sleep 6
  fi
fi
docker exec govai-lgw govai-lgw status | sed 's/^/   /'
echo "GOVAI_RESULT=OK"
