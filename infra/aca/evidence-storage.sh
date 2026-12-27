#!/usr/bin/env bash
# Magazyn dowodów zgodności w Azure Blob (krok 1g; decyzja 18.12: Polska Środkowa) — wąsko, jedno środowisko:
# konto storage + kontener `evidence` + rola „Storage Blob Data Contributor” dla tożsamości zarządzanej API
# + zmienne EVIDENCE_* w govai-api<sfx>. Bez sekretów: API uwierzytelnia się tożsamością systemową.
#
# Ustawienia konta: Standard_ZRS (trzy strefy w regionie), tylko HTTPS, TLS 1.2, bez publicznego dostępu do blobów,
# soft delete 30 dni i wersjonowanie blobów (dowód nie znika po omyłkowym nadpisaniu), bez dostępu kluczem
# współdzielonym (tylko Entra ID / tożsamość zarządzana).
#
# Uruchom (Git Bash):
#   AZURE_CONFIG_DIR=C:/Users/apt/.azure-govai bash infra/aca/evidence-storage.sh int     # albo prod
set -euo pipefail
# Git Bash zamienia argumenty zaczynające się od / (np. --scope /subscriptions/...) na ścieżki Windows — wyłączamy.
export MSYS_NO_PATHCONV=1

ENV_ARG="${1:?int|prod}"
SUB="${GOVAI_SUBSCRIPTION:-5e23c5f2-d269-41d3-b558-7d65dad68f1e}"
RG=rg-govai
LOC="${GOVAI_LOCATION:-polandcentral}"
case "$ENV_ARG" in
  int) SFX=-int; ACCOUNT=stgovaievidint ;;
  prod) SFX=""; ACCOUNT=stgovaievidprod ;;
  *) echo "Pierwszy argument: int albo prod" >&2; exit 1 ;;
esac
export AZURE_CONFIG_DIR="${AZURE_CONFIG_DIR:-C:/Users/apt/.azure-govai}"
case "$AZURE_CONFIG_DIR" in
  *.azure-govai*) ;;
  *) echo "Uruchom z AZURE_CONFIG_DIR wskazującym katalog GovAI (C:/Users/apt/.azure-govai)" >&2; exit 1 ;;
esac
azs() { az "$@" --subscription "$SUB"; }

APP="govai-api$SFX"
CONTAINER=evidence

echo "→ konto $ACCOUNT ($LOC, Standard_ZRS, tylko Entra ID)"
if ! azs storage account show -g "$RG" -n "$ACCOUNT" --output none 2>/dev/null; then
  azs storage account create -g "$RG" -n "$ACCOUNT" -l "$LOC" --sku Standard_ZRS --kind StorageV2 \
    --https-only true --min-tls-version TLS1_2 --allow-blob-public-access false --allow-shared-key-access false \
    --output none
fi
azs storage account blob-service-properties update -g "$RG" --account-name "$ACCOUNT" \
  --enable-delete-retention true --delete-retention-days 30 \
  --enable-container-delete-retention true --container-delete-retention-days 30 \
  --enable-versioning true --output none

echo "→ kontener $CONTAINER"
azs storage container create --account-name "$ACCOUNT" -n "$CONTAINER" --auth-mode login --output none 2>/dev/null \
  || true

echo "→ rola Storage Blob Data Contributor dla tożsamości $APP"
PID=$(azs containerapp show -g "$RG" -n "$APP" --query identity.principalId -o tsv | tr -d '\r')
SCOPE=$(azs storage account show -g "$RG" -n "$ACCOUNT" --query id -o tsv | tr -d '\r')
if [ -n "$(azs role assignment list --assignee "$PID" --scope "$SCOPE" --role "Storage Blob Data Contributor" --query "[0].id" -o tsv | tr -d '\r')" ]; then
  echo "  (rola już przypisana)"
else
  # bez 2>/dev/null i bez „|| echo”: nieudane nadanie roli ma zatrzymać skrypt (21.12 ukryło to błąd konwersji ścieżki)
  azs role assignment create --assignee-object-id "$PID" --assignee-principal-type ServicePrincipal \
    --role "Storage Blob Data Contributor" --scope "$SCOPE" --output none
fi

echo "→ $APP: EVIDENCE_STORAGE=blob"
azs containerapp update -g "$RG" -n "$APP" --output none --set-env-vars \
  EVIDENCE_STORAGE=blob EVIDENCE_BLOB_ACCOUNT_URL="https://$ACCOUNT.blob.core.windows.net" EVIDENCE_BLOB_CONTAINER="$CONTAINER"
echo "OK. Nowe dowody trafiają do https://$ACCOUNT.blob.core.windows.net/$CONTAINER/<tenant>/<evidence>/<sha256>;"
echo "    dowody zapisane wcześniej w bazie (storage = db) pozostają czytelne."
