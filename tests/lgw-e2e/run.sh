#!/usr/bin/env bash
# E2E Local Gateway ↔ platforma (plan local-gateway, E3.7). Wymaga działającego stosu docker compose (api,
# postgres) i zbudowanego obrazu bramki (govai-gateway). Uruchamia drugi kontener tego obrazu w trybie LGW
# w sieci stosu i sprawdza: 503 bez pakietu → rejestracja → ruch (tryb demo) → zdarzenie w audit_log →
# zerwanie łączności (outbox rośnie, ruch idzie) → dosłanie bez luk → pakiet awaryjny (starszy odrzucony) →
# restart z zachowaniem stanu → dziennik treści i kotwice → unieważnienie (ruch na ostatnim pakiecie).
#
#   sh tests/lgw-e2e/run.sh            # lokalnie (Git Bash: MSYS_NO_PATHCONV ustawia skrypt) i w CI
set -euo pipefail
export MSYS_NO_PATHCONV=1

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
API_CONTAINER="${API_CONTAINER:-govai-api-1}"
PG_CONTAINER="${PG_CONTAINER:-govai-postgres-1}"
IMAGE="${LGW_IMAGE:-govai-gateway}"
NAME="govai-lgw-e2e"; VOL="$NAME-data"
NETWORK="${GOVAI_NETWORK:-$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$API_CONTAINER" | awk '{print $1}')}"
ADMIN_EMAIL="${GOVAI_ADMIN_EMAIL:-admin@kancelaria.local}"
ADMIN_PASSWORD="${GOVAI_ADMIN_PASSWORD:-GovAI_Admin_2026!}"   # hasło startowe z 002_auth.sql (stos testowy)
FAILS=0
# Pliki tymczasowe obok skryptu
TMP_DIR="$SCRIPT_DIR/.tmp"; mkdir -p "$TMP_DIR"

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   OK  %s\n' "$*"; }
fail() { printf '   FAIL %s\n' "$*"; FAILS=$((FAILS + 1)); }
check() { if eval "$1"; then ok "$2"; else fail "$2 [$1]"; fi; }
C()    { docker run --rm --network "$NETWORK" curlimages/curl:8.14.1 -s "$@"; }
PSQL() { docker exec "$PG_CONTAINER" psql -U govai -d govai -At -c "$1"; }
J()    { docker run --rm -i python:3.12-slim python -c "import json,sys; d=json.load(sys.stdin); print($1)"; }
API()  { C -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' "$@"; }
LGW()  { docker exec "$NAME" govai-lgw "$@"; }
CALL() { C -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
           --data-binary "{\"messages\":[{\"role\":\"user\",\"content\":\"$1\"}],\"max_tokens\":10}" "http://$NAME:8001/v1/chat/completions"; }
wait_health() { for _ in $(seq 1 60); do C -o /dev/null -w '%{http_code}' "http://$NAME:8001/health" 2>/dev/null | grep -qE '200|503' && return 0; sleep 2; done; echo "bramka nie wstała"; docker logs "$NAME" | tail -20; exit 1; }
start_lgw() {
  docker run -d --name "$NAME" --network "$NETWORK" -v "$VOL:/var/lib/govai" --read-only --tmpfs /tmp:rw,uid=10001,gid=10001 \
    -e GOVAI_MODE=lgw -e GOVAI_LGW_PLATFORM_URL=http://api:8000 -e GOVAI_LGW_BUNDLE_POLL_SECONDS=3 \
    -e GOVAI_LGW_EVENTS_FLUSH_SECONDS=2 -e GOVAI_LGW_HEARTBEAT_SECONDS=3 -e DEMO_MODE=true "$IMAGE" >/dev/null
  wait_health
}
cleanup() {
  [ -n "${GW_ID:-}" ] && API -o /dev/null -X POST "http://api:8000/gateways/$GW_ID/revoke" >/dev/null 2>&1 || true
  docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm -f "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm -f "$VOL" >/dev/null 2>&1 || true
docker image inspect curlimages/curl:8.14.1 >/dev/null 2>&1 || docker pull -q curlimages/curl:8.14.1 >/dev/null
docker image inspect python:3.12-slim >/dev/null 2>&1 || docker pull -q python:3.12-slim >/dev/null
echo "Sieć: $NETWORK, obraz: $IMAGE"

# ── przygotowanie w platformie: bramka + agent + klucz API ────────────────────────────────────
# Od 048 super-admin loguje się z MFA TOTP: pomocnik konfiguruje MFA na świeżym stosie, sekret trzymamy w .tmp
# (lokalne powtórki); można go też podać zmienną GOVAI_ADMIN_TOTP_SECRET.
TOTP_FILE="$TMP_DIR/admin_totp_secret"
TOTP_SECRET="${GOVAI_ADMIN_TOTP_SECRET:-$( [ -f "$TOTP_FILE" ] && cat "$TOTP_FILE" || true )}"
LOGIN_JSON=$(docker run --rm -i --network "$NETWORK" -e GOVAI_ADMIN_EMAIL="$ADMIN_EMAIL" -e GOVAI_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
  -e GOVAI_ADMIN_TOTP_SECRET="$TOTP_SECRET" python:3.12-slim python - < "$SCRIPT_DIR/admin_login.py")
echo "$LOGIN_JSON" | J 'd["secret"]' > "$TOTP_FILE"
TOK=$(echo "$LOGIN_JSON" | J 'd["token"]')
TENANT=$(C -H "Authorization: Bearer $TOK" http://api:8000/auth/me | J 'd["tenant"]["id"]')
ADMIN_ID=$(C -H "Authorization: Bearer $TOK" http://api:8000/auth/me | J 'd["id"]')
AGENT_ID=$(python3 -c 'import uuid;print(uuid.uuid4())' 2>/dev/null || docker run --rm python:3.12-slim python -c 'import uuid;print(uuid.uuid4())')
PSQL "INSERT INTO agents (id, tenant_id, name, description, owner_name, owner_email, risk_level, status, requires_oversight, model_id, created_by)
      VALUES ('$AGENT_ID', '$TENANT', 'LGW E2E $(date +%s)', 'agent testu e2e', 'e2e', 'e2e@example.invalid', 'minimal', 'active', false, 'gpt-4o-mini', '$ADMIN_ID')" >/dev/null
KEY=$(API --data-binary "{\"name\":\"lgw-e2e\",\"agent_id\":\"$AGENT_ID\"}" http://api:8000/auth/api-keys | J 'd["key"]')
GW=$(API --data-binary "{\"name\":\"lgw-e2e-$(date +%s)\",\"environment\":\"test\"}" http://api:8000/gateways)
GW_ID=$(echo "$GW" | J 'd["id"]'); TOKEN=$(echo "$GW" | J 'd["enrollment_token"]')
echo "organizacja $TENANT, bramka $GW_ID, agent $AGENT_ID"

say "1. Bramka bez pakietu odrzuca wywołania 503 config_unavailable"
start_lgw
check '[ "$(CALL test)" = 503 ]' "503 przed rejestracją"
check '[ "$(C http://$NAME:8001/health | J "d[\"checks\"][\"bundle\"]")" = "error: brak pakietu" ]' "health: brak pakietu"

say "2. Rejestracja CLI, serwer podchwytuje, ruch i zdarzenie w audit_log platformy"
LGW enroll "$TOKEN" --deployment vm-compose >/dev/null
sleep 8
check '[ "$(CALL "Pierwsze wywołanie")" = 200 ]' "200 po rejestracji (tryb demo)"
sleep 5
check '[ "$(PSQL "select count(*) from audit_log where metadata->>'"'"'gateway_id'"'"'='"'"'$GW_ID'"'"'")" = 1 ]' "zdarzenie w audit_log z gateway_id"
check '[ "$(PSQL "select status||'"'"'|'"'"'||coalesce(last_event_seq::text,'"'"'-'"'"')||'"'"'|'"'"'||event_gaps from gateways where id='"'"'$GW_ID'"'"'")" = "active|1|0" ]' "rejestr: active, last_event_seq=1, bez luk"
check '[ "$(C http://$NAME:8001/health | J "d[\"status\"]")" = healthy ]' "health healthy"

say "3. Zerwanie łączności: ruch idzie na ostatnim pakiecie, outbox rośnie; po powrocie dosłanie bez luk"
docker network disconnect "$NETWORK" "$NAME"
docker network connect --alias "$NAME" "$NETWORK" "$NAME" 2>/dev/null && docker network disconnect "$NETWORK" "$NAME"
# bez sieci nie dojdziemy curl-em z sieci stosu — wołamy z wnętrza kontenera
for i in 1 2 3; do docker exec "$NAME" python -c "
import urllib.request,json,sys
req=urllib.request.Request('http://127.0.0.1:8001/v1/chat/completions',data=json.dumps({'messages':[{'role':'user','content':'offline $i'}],'max_tokens':5}).encode(),headers={'Authorization':'Bearer $KEY','Content-Type':'application/json'})
print(urllib.request.urlopen(req).status)" ; done | tr '\n' ' ' | grep -q '200 200 200' && ok "3 wywołania 200 bez platformy" || fail "wywołania offline"
PENDING=$(docker exec "$NAME" sh -c 'cd /app && python -c "from lgw.outbox import Outbox; from pathlib import Path; print(Outbox(Path(\"/var/lib/govai/outbox.sqlite\")).pending())"')
check '[ "$PENDING" -ge 3 ]' "outbox oczekujących: $PENDING"
docker network connect --alias "$NAME" "$NETWORK" "$NAME"
sleep 12
check '[ "$(PSQL "select count(*) from audit_log where metadata->>'"'"'gateway_id'"'"'='"'"'$GW_ID'"'"'")" = 4 ]' "4 zdarzenia w platformie po dosłaniu"
check '[ "$(PSQL "select last_event_seq||'"'"'|'"'"'||event_gaps from gateways where id='"'"'$GW_ID'"'"'")" = "4|0" ]' "sekwencja 4, luk 0"

say "4. Restart: stan (tożsamość, pakiet, outbox, dziennik) na wolumenie; świeży pakiet pobrany przy starcie"
API http://api:8000/gateways/bundle/preview > "$TMP_DIR/older.json"
API -o /dev/null --data-binary "{\"name\":\"lgw-e2e-bump\",\"agent_id\":\"$AGENT_ID\"}" http://api:8000/auth/api-keys   # zmiana stanu → nowszy pakiet
# Po zerwaniu łączności pętle łącznika są w wykładniczym backoffie — restart zeruje go i pobiera pakiet od razu.
docker restart "$NAME" >/dev/null; wait_health; sleep 5
check '[ "$(CALL "po restarcie")" = 200 ]' "200 po restarcie bez ponownej rejestracji"
check 'LGW status | grep -q "Tożsamość:   bramka $GW_ID"' "ta sama tożsamość"
check '[ "$(LGW status | grep -c "kluczy API")" = 1 ]' "status pokazuje pakiet"

say "5. Pakiet awaryjny z podglądu panelu: starszy odrzucony, najnowszy przyjęty"
# rootfs tylko do odczytu → docker cp odpada; plik przez stdin do /tmp (tmpfs)
docker exec -i "$NAME" sh -c 'cat > /tmp/older.json' < "$TMP_DIR/older.json"
OUT=$(LGW apply /tmp/older.json 2>&1 || true); echo "   apply(starszy): $OUT"
echo "   bieżący: $(LGW status | grep 'Pakiet:')"
check 'echo "$OUT" | grep -q "starszy niż bieżący"' "apply starszego pakietu odrzucone"
# Scenariusz awaryjny: platforma nieosiągalna dla bramki, administrator dostaje pakiet poza siecią i wgrywa go.
docker network disconnect "$NETWORK" "$NAME"
API -o /dev/null --data-binary "{\"name\":\"lgw-e2e-bump2\",\"agent_id\":\"$AGENT_ID\"}" http://api:8000/auth/api-keys
API http://api:8000/gateways/bundle/preview > "$TMP_DIR/newest.json"
docker exec -i "$NAME" sh -c 'cat > /tmp/newest.json' < "$TMP_DIR/newest.json"
check 'LGW apply /tmp/newest.json | grep -q "zastosowany"' "apply najnowszego pakietu (awaryjny, bez łączności) zastosowany"
NEWEST_DIGEST=$(J 'd["digest"][:16]' < "$TMP_DIR/newest.json")
check 'LGW status | grep -q "Pakiet:      $NEWEST_DIGEST"' "status pokazuje skrót pakietu awaryjnego"
docker network connect --alias "$NAME" "$NETWORK" "$NAME"
check '[ "$(C http://$NAME:8001/health | J "d[\"checks\"][\"bundle\"]")" = ok ]' "serwer widzi pakiet po apply"
rm -rf "$TMP_DIR"

say "6. Dziennik treści: wpisy zaszyfrowane, kotwice w platformie, verify-journal"
sleep 8
check 'LGW verify-journal | grep -q "INTEGRALNOŚĆ POTWIERDZONA"' "verify-journal z kotwicami platformy"
check '[ "$(PSQL "select count(*) from gateway_journal_anchors where gateway_id='"'"'$GW_ID'"'"'")" -ge 1 ]' "kotwica w platformie"
check '! docker exec "$NAME" grep -rl "offline 1" /var/lib/govai/ >/dev/null 2>&1' "treść wywołań nie leży jawnym tekstem na wolumenie"

say "7. Nadzór wariant A: 202 → treść w bramce za tokenem platformy → decyzja w Core → status w bramce; offline → 503"
HIGH_ID=$(docker run --rm python:3.12-slim python -c 'import uuid;print(uuid.uuid4())')
PSQL "INSERT INTO agents (id, tenant_id, name, description, owner_name, owner_email, risk_level, status, requires_oversight, model_id, created_by)
      VALUES ('$HIGH_ID', '$TENANT', 'LGW E2E high $(date +%s)', 'agent wysokiego ryzyka', 'e2e', 'e2e@example.invalid', 'high', 'active', true, 'gpt-4o-mini', '$ADMIN_ID')" >/dev/null
HKEY=$(API --data-binary "{\"name\":\"lgw-e2e-high\",\"agent_id\":\"$HIGH_ID\"}" http://api:8000/auth/api-keys | J 'd["key"]')
API -o /dev/null -X PATCH --data-binary "{\"content_url\":\"http://$NAME:8001\"}" "http://api:8000/gateways/$GW_ID"
sleep 8   # nowy klucz i agent muszą dojść pakietem
OV=$(C -H "Authorization: Bearer $HKEY" -H 'Content-Type: application/json' \
      --data-binary '{"messages":[{"role":"user","content":"Jan Kowalski prosi o kredyt 50000 zł"}],"max_tokens":10}' "http://$NAME:8001/v1/chat/completions")
OV_ID=$(echo "$OV" | J 'd.get("oversight_id","")')
check '[ -n "$OV_ID" ] && echo "$OV" | grep -q oversight_pending' "202 oversight_pending z oversight_id"
sleep 6
check '[ "$(PSQL "select count(*) from oversight_queue where id='"'"'$OV_ID'"'"' and gateway_id='"'"'$GW_ID'"'"'")" = 1 ]' "sprawa w kolejce Core z gateway_id"
check '[ "$(C -H "Authorization: Bearer $HKEY" "http://$NAME:8001/v1/oversight/$OV_ID" | J "d[\"status\"]")" = pending ]' "GET /v1/oversight → pending"
CT=$(API -X POST "http://api:8000/oversight/$OV_ID/content-token")
CT_URL=$(echo "$CT" | J 'd["url"]'); CT_TOKEN=${CT_URL##*#token=}
check 'echo "$CT_URL" | grep -q "^http://$NAME:8001/oversight/$OV_ID#token="' "token podglądu i link do bramki"
check 'C "http://$NAME:8001/oversight/$OV_ID" | grep -q "token=" && ! C "http://$NAME:8001/oversight/$OV_ID" | grep -q Kowalski' "strona HTML bez treści"
check 'C -H "Authorization: Bearer $CT_TOKEN" "http://$NAME:8001/oversight/$OV_ID/content" | grep -q "Jan Kowalski"' "treść z lokalnego dziennika za tokenem"
check '[ "$(C -o /dev/null -w "%{http_code}" -H "Authorization: Bearer zly.token.x" "http://$NAME:8001/oversight/$OV_ID/content")" = 401 ]' "zły token → 401"
API -o /dev/null -X POST "http://api:8000/oversight/$OV_ID/start-review"; sleep 1
API -o /dev/null --data-binary '{"action":"approved","comment":"ok"}' "http://api:8000/oversight/$OV_ID/review"
for _ in $(seq 1 15); do [ "$(C -H "Authorization: Bearer $HKEY" "http://$NAME:8001/v1/oversight/$OV_ID" | J 'd["status"]')" = approved ] && break; sleep 2; done
check '[ "$(C -H "Authorization: Bearer $HKEY" "http://$NAME:8001/v1/oversight/$OV_ID" | J "d[\"status\"]")" = approved ]' "decyzja z Core dotarła poleceniem → status approved"
sleep 4
check '[ "$(PSQL "select count(*) from audit_log where event_type='"'"'content_viewed'"'"' and metadata->>'"'"'gateway_id'"'"'='"'"'$GW_ID'"'"'")" -ge 1 ]' "wyświetlenie treści w audit_log (content_viewed)"
check '! PSQL "select metadata::text from audit_log where metadata->>'"'"'gateway_id'"'"'='"'"'$GW_ID'"'"'" | grep -q Kowalski' "treść nie trafiła do platformy"
# offline: bez platformy nadzór niemożliwy → 503 (po ~30 s bez heartbeatu)
docker network disconnect "$NETWORK" "$NAME"; sleep 32
OFF=$(docker exec "$NAME" python -c "
import urllib.request,json,urllib.error
req=urllib.request.Request('http://127.0.0.1:8001/v1/chat/completions',data=json.dumps({'messages':[{'role':'user','content':'offline high'}],'max_tokens':5}).encode(),headers={'Authorization':'Bearer $HKEY','Content-Type':'application/json'})
try: print(urllib.request.urlopen(req).status)
except urllib.error.HTTPError as e: print(e.code, json.loads(e.read())['error']['code'])")
check '[ "$OFF" = "503 oversight_unavailable" ]' "agent wysokiego ryzyka bez platformy → 503 oversight_unavailable"
docker network connect --alias "$NAME" "$NETWORK" "$NAME"

say "8. Unieważnienie w panelu: platforma odrzuca bramkę, ruch idzie dalej na ostatnim pakiecie"
API -o /dev/null -X POST "http://api:8000/gateways/$GW_ID/revoke"
sleep 8
check 'docker logs "$NAME" 2>&1 | grep -q "odrzuciła podpis"' "bramka loguje odrzucenie podpisu"
check '[ "$(CALL "po unieważnieniu")" = 200 ]' "ruch nadal obsługiwany (STALE_BEHAVIOUR=continue)"
check 'LGW verify-journal --offline | grep -q "INTEGRALNOŚĆ POTWIERDZONA"' "verify-journal --offline"

printf '\n%s\n' "$( [ "$FAILS" = 0 ] && echo "E2E Local Gateway: wszystko OK" || echo "E2E Local Gateway: $FAILS błędów" )"
[ "$FAILS" = 0 ]
