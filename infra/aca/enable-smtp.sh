#!/usr/bin/env bash
# Włącza wysyłkę powiadomień e-mail (budżety agentów) w API na Azure Container Apps — wąsko: jeden sekret
# Key Vault + zmienne SMTP tylko w govai-api<sfx>. Bez tego powiadomienia są zapisywane wyłącznie w panelu.
#
# Przed uruchomieniem: skrzynka nadawcy (np. powiadomienia@govai.pl w Zoho, hasło aplikacji) i hasło w Key Vault:
#   az keyvault secret set --subscription 5e23c5f2-d269-41d3-b558-7d65dad68f1e --vault-name kv-govai \
#      -n smtp-password<sfx> --file <plik-z-hasłem> --encoding utf-8      # <sfx> = -int dla INT, puste dla PROD
#
# Uruchom (Git Bash):
#   AZURE_CONFIG_DIR=C:/Users/apt/.azure-govai bash infra/aca/enable-smtp.sh int \
#       smtp.zoho.eu 587 powiadomienia@govai.pl "GovAI <powiadomienia@govai.pl>"
#   (prod: pierwszy argument `prod`)
set -euo pipefail

ENV_ARG="${1:?int|prod}"; HOST="${2:?SMTP host}"; PORT="${3:-587}"; USERNAME="${4:?SMTP użytkownik}"
FROM="${5:?SMTP nadawca, np. \"GovAI <powiadomienia@govai.pl>\"}"; SECURITY="${6:-starttls}"

SUB="${GOVAI_SUBSCRIPTION:-5e23c5f2-d269-41d3-b558-7d65dad68f1e}"
RG=rg-govai
KV=kv-govai
case "$ENV_ARG" in
  int) SFX=-int ;;
  prod) SFX="" ;;
  *) echo "Pierwszy argument: int albo prod" >&2; exit 1 ;;
esac
export AZURE_CONFIG_DIR="${AZURE_CONFIG_DIR:-C:/Users/apt/.azure-govai}"
case "$AZURE_CONFIG_DIR" in
  *.azure-govai*) ;;
  *) echo "Uruchom z AZURE_CONFIG_DIR wskazującym katalog GovAI (C:/Users/apt/.azure-govai)" >&2; exit 1 ;;
esac
azs() { az "$@" --subscription "$SUB"; }

APP="govai-api$SFX"
KV_URI=$(azs keyvault show -n "$KV" --query properties.vaultUri -o tsv | tr -d '\r')
KV_URI="${KV_URI%/}"
azs keyvault secret show --vault-name "$KV" -n "smtp-password$SFX" --query id -o tsv >/dev/null \
  || { echo "Brak sekretu smtp-password$SFX w $KV — dodaj go najpierw (instrukcja na górze skryptu)." >&2; exit 1; }

echo "→ $APP: sekret smtp-password (Key Vault) + zmienne SMTP"
azs containerapp secret set -g "$RG" -n "$APP" \
  --secrets "smtp-password=keyvaultref:$KV_URI/secrets/smtp-password$SFX,identityref:system" --output none
azs containerapp update -g "$RG" -n "$APP" --output none --set-env-vars \
  SMTP_HOST="$HOST" SMTP_PORT="$PORT" SMTP_USERNAME="$USERNAME" SMTP_PASSWORD=secretref:smtp-password \
  SMTP_FROM="$FROM" SMTP_SECURITY="$SECURITY"
echo "OK. Następne powiadomienie o budżecie pójdzie e-mailem (pętla co 5 min). Stan wysyłki: panel → Wykorzystanie."
