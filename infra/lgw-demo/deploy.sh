#!/usr/bin/env bash
# Local Gateway demo GovAI (plan local-gateway E6.1, projekt §17): organizacja demo ma własną bramkę
# zainstalowaną jak u klienta — paczka compose z wydania GitHub na VM danych (vm-govai-data), rejestracja
# tokenem, klucze dostawców lokalnie (Key Vault przez tożsamość VM), Azure OpenAI platformy tożsamością VM
# (rola Cognitive Services OpenAI User — test E3.5 na prawdziwej VM). Edge kieruje lgw-demo.<domena> → VM:8001.
#
#   AZURE_CONFIG_DIR=C:/Users/apt/.azure-govai bash infra/lgw-demo/deploy.sh int [lgw-v0.1.0]
#
# Przed pierwszym uruchomieniem: w panelu (organizacja demo, jako partner/it_admin) Bramki → Dodaj (np. demo-vm)
# i token → `az keyvault secret set --vault-name kv-govai -n lgw-demo-int-enroll-token --value <token>`.
# Skrypt jest idempotentny: bez tokenu instaluje i czeka na rejestrację; z zarejestrowaną bramką tylko aktualizuje.
set -euo pipefail
export MSYS_NO_PATHCONV=1
ENV=${1:?int|prod}; VERSION=${2:-lgw-v0.1.0}
case "$ENV" in int|prod) ;; *) echo "środowisko: int|prod" >&2; exit 2 ;; esac
SUB=${GOVAI_SUBSCRIPTION:-5e23c5f2-d269-41d3-b558-7d65dad68f1e}
RG=${GOVAI_RG:-rg-govai}; KV=${GOVAI_KV:-kv-govai}; VM=${GOVAI_DATA_VM:-vm-govai-data}; NSG=nsg-govai-data
azs() { az "$@" --subscription "$SUB"; }   # subskrypcja jawnie, po poleceniu (az nie przyjmuje jej przed grupą)
HERE=$(cd "$(dirname "$0")" && pwd)
domain=$([ "$ENV" = int ] && echo int.govai.pl || echo govai.pl)

log() { printf '\n== %s\n' "$*"; }

log "Wydanie $VERSION — skrót obrazu z GitHub Release"
digest=$(gh release view "$VERSION" --json body -q .body | grep -o 'sha256:[0-9a-f]\{64\}' | head -1)
[ -n "$digest" ] || { echo "brak skrótu obrazu w notatkach wydania $VERSION" >&2; exit 1; }
echo "  $digest"

log "Azure OpenAI platformy i rola tożsamości VM (Cognitive Services OpenAI User)"
# bez jq (brak na Windows) — dwa zapytania JMESPath
oai_id=$(azs cognitiveservices account list -g "$RG" --query "[?kind=='OpenAI'] | [0].id" -o tsv | tr -d '\r')
endpoint=$(azs cognitiveservices account list -g "$RG" --query "[?kind=='OpenAI'] | [0].properties.endpoint" -o tsv | tr -d '\r')
[ -n "$oai_id" ] && [ -n "$endpoint" ] || { echo "brak zasobu Azure OpenAI w $RG" >&2; exit 1; }
pid=$(azs vm show -g "$RG" -n "$VM" --query identity.principalId -o tsv | tr -d '\r')
if ! azs role assignment list --assignee "$pid" --scope "$oai_id" --query "[?roleDefinitionName=='Cognitive Services OpenAI User']" -o tsv | grep -q .; then
  azs role assignment create --assignee-object-id "$pid" --assignee-principal-type ServicePrincipal \
    --role "Cognitive Services OpenAI User" --scope "$oai_id" --output none
  echo "  rola nadana ($endpoint) — propagacja do kilku minut"
else
  echo "  rola już jest ($endpoint)"
fi

log "NSG: 8001/tcp z podsieci Container Apps do VM (edge → bramka)"
ports=$(azs network nsg rule show -g "$RG" --nsg-name "$NSG" -n allow-data-from-aca --query "destinationPortRanges" -o tsv | tr -d '\r' | tr '\n' ' ')   # az na Windows kończy wiersze CRLF
if ! echo " $ports " | grep -q " 8001 "; then
  # shellcheck disable=SC2086
  azs network nsg rule update -g "$RG" --nsg-name "$NSG" -n allow-data-from-aca --destination-port-ranges $ports 8001 --output none
  echo "  dodano 8001 (było: $ports)"
else
  echo "  8001 już otwarty"
fi

log "Edge: lgw-demo.$domain → http://10.50.2.10:8001 (zmienne govai-edge-$ENV; blok renderuje edge-entrypoint.sh)"
sfx=$([ "$ENV" = int ] && echo "-int" || echo "")
azs containerapp update -g "$RG" -n "govai-edge$sfx" --set-env-vars \
  LGW_DEMO_HOST="lgw-demo.$domain" LGW_DEMO_UPSTREAM="http://10.50.2.10:8001" --output none
echo "  ustawione (działa po wdrożeniu obrazu edge z blokiem LGW_DEMO)"

log "Instalacja/aktualizacja na VM (run-command)"
tmp=$(mktemp); trap 'rm -f "$tmp"' EXIT
{
  # run-command uruchamia skrypt przez sh (dash) — remote-install.sh wymaga bash (pipefail)
  echo '[ -z "${BASH_VERSION:-}" ] && exec bash "$0" "$@"'
  echo "export LGW_VERSION='$VERSION' LGW_IMAGE_DIGEST='$digest' LGW_ENV='$ENV'"
  echo "export PLATFORM_URL='https://app.$domain/api' AZURE_ENDPOINT='$endpoint' KEY_VAULT_NAME='$KV'"
  echo "export TOKEN_SECRET='lgw-demo-$ENV-enroll-token'"
  cat "$HERE/remote-install.sh"
} > "$tmp"
bash "$HERE/../db-vm/vm-run.sh" "@$tmp"

log "Gotowe. Sprawdzenie z zewnątrz (po wdrożeniu edge): curl -s https://lgw-demo.$domain/health"
