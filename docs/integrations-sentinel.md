# Microsoft Sentinel — eksport zdarzeń GOVai (etap 3d, migracja 053)

GOVai wysyła zdarzenia organizacji (koperta `govai.event.v1`, tylko metadane — `docs/integrations.md`) do obszaru
roboczego Log Analytics klienta przez **Azure Monitor Logs Ingestion API**: punkt końcowy zbierania danych (DCE),
reguła zbierania danych (DCR) ze strumieniem `Custom-GovAIEvents_CL` i tabela niestandardowa `GovAIEvents_CL`.
Uwierzytelnienie: aplikacja Entra **w dzierżawie klienta** (client credentials) z rolą
**Monitoring Metrics Publisher** na DCR. GOVai przechowuje client secret zaszyfrowany (`secret_box`) i nigdy go nie
zwraca.

## Co robi klient (jednorazowo, w swojej subskrypcji)

Wymagany obszar roboczy Log Analytics z włączonym Sentinelem. Polecenia `az` (Bash; w PowerShell zamień `\` na `` ` ``):

```bash
SUB=<subskrypcja-klienta>; RG=<grupa-zasobów>; LOC=polandcentral; WS=<nazwa-obszaru-roboczego>
WS_ID=$(az monitor log-analytics workspace show -g $RG -n $WS --subscription $SUB --query id -o tsv)

# 1. Tabela niestandardowa GovAIEvents_CL
az monitor log-analytics workspace table create --subscription $SUB -g $RG --workspace-name $WS -n GovAIEvents_CL \
  --retention-time 90 --columns TimeGenerated=datetime EventId=string EventType=string Severity=string \
  TenantSlug=string SubjectType=string SubjectId=string SubjectName=string ActorType=string ActorId=string \
  Data=dynamic SchemaVersion=string

# 2. Punkt końcowy zbierania danych (DCE)
az monitor data-collection endpoint create --subscription $SUB -g $RG -n govai-dce -l $LOC --public-network-access Enabled
DCE_URL=$(az monitor data-collection endpoint show --subscription $SUB -g $RG -n govai-dce --query logsIngestion.endpoint -o tsv)
DCE_ID=$(az monitor data-collection endpoint show --subscription $SUB -g $RG -n govai-dce --query id -o tsv)

# 3. Reguła zbierania danych (DCR) — plik dcr.json niżej
az monitor data-collection rule create --subscription $SUB -g $RG -n govai-dcr -l $LOC --rule-file dcr.json
DCR_ID=$(az monitor data-collection rule show --subscription $SUB -g $RG -n govai-dcr --query id -o tsv)
DCR_IMMUTABLE=$(az monitor data-collection rule show --subscription $SUB -g $RG -n govai-dcr --query immutableId -o tsv)

# 4. Aplikacja Entra i rola na DCR
APP=$(az ad app create --display-name "GOVai Sentinel export" --query appId -o tsv)
az ad sp create --id $APP
SECRET=$(az ad app credential reset --id $APP --display-name govai --years 1 --query password -o tsv)
az role assignment create --assignee $APP --role "Monitoring Metrics Publisher" --scope $DCR_ID
echo "DCE: $DCE_URL  DCR: $DCR_IMMUTABLE  tenant: $(az account show --query tenantId -o tsv)  client: $APP"
```

`dcr.json` (zastąp `<DCE_ID>` i `<WS_ID>`):

```json
{
  "location": "polandcentral",
  "properties": {
    "dataCollectionEndpointId": "<DCE_ID>",
    "streamDeclarations": {
      "Custom-GovAIEvents_CL": {
        "columns": [
          {"name": "TimeGenerated", "type": "datetime"}, {"name": "EventId", "type": "string"},
          {"name": "EventType", "type": "string"}, {"name": "Severity", "type": "string"},
          {"name": "TenantSlug", "type": "string"}, {"name": "SubjectType", "type": "string"},
          {"name": "SubjectId", "type": "string"}, {"name": "SubjectName", "type": "string"},
          {"name": "ActorType", "type": "string"}, {"name": "ActorId", "type": "string"},
          {"name": "Data", "type": "dynamic"}, {"name": "SchemaVersion", "type": "string"}
        ]
      }
    },
    "destinations": {"logAnalytics": [{"workspaceResourceId": "<WS_ID>", "name": "ws"}]},
    "dataFlows": [{"streams": ["Custom-GovAIEvents_CL"], "destinations": ["ws"],
                   "transformKql": "source", "outputStream": "Custom-GovAIEvents_CL"}]
  }
}
```

Następnie w GOVai: **Admin → Integracje → Microsoft Sentinel** — DCE, niezmienny identyfikator DCR, strumień
(domyślnie `Custom-GovAIEvents_CL`), identyfikator dzierżawy, client ID i client secret → **Zapisz** → **Test
połączenia** (pobranie tokenu i jedno zdarzenie `integration.test`). Rotacja sekretu: nowy sekret w Entra → wpisz
w polu „Sekret klienta” → Zapisz.

## Jak działa wysyłka

- Partie do 500 zdarzeń / ~1 MB; kursor (`siem_connectors.cursor_seq`) przesuwany **dopiero po udanej wysyłce partii**
  — po awarii nic nie ginie i nic się nie dubluje (przy ponowieniu partii odbiorca może dostać część zdarzeń drugi raz;
  `EventId` jest stały).
- Pierwszy zapis konektora startuje od bieżącego końca strumienia (bez historii).
- Błąd (token, 4xx/5xx Logs Ingestion, adres niedozwolony) → `last_error`, kolejne próby z odczekaniem
  30 s · 2^n (do 1 h). Token Entra trzymany w pamięci do wygaśnięcia.
- Filtr typów i minimalnej wagi jak w webhookach; odfiltrowane zdarzenia też przesuwają kursor.
- Adres DCE i serwera logowania podlega tej samej ochronie SSRF co webhooki.

## Przykładowe zapytania KQL

```kusto
// Blokady per agent (7 dni)
GovAIEvents_CL
| where TimeGenerated > ago(7d) and EventType == "call.blocked"
| summarize blocks = count() by Agent = SubjectName, Code = tostring(Data.block_code)
| order by blocks desc

// Incydenty krytyczne i ich przebieg
GovAIEvents_CL
| where EventType startswith "incident." and tostring(Data.severity) == "critical"
| project TimeGenerated, EventType, Number = tostring(Data.number), SubjectName, Status = tostring(Data.status)
| order by TimeGenerated desc

// Naruszenia wskaźników ryzyka (KRI)
GovAIEvents_CL
| where EventType == "kri.breach_opened"
| summarize breaches = count(), last = max(TimeGenerated) by Kri = SubjectName, Level = tostring(Data.level)
```

## Proponowane reguły analityczne Sentinela

| Reguła | Zapytanie (skrót) | Waga |
|---|---|---|
| Dane poufne do dostawcy spoza UE | `call.pii_detected` z `Data.data_sensitivity in ("confidential","privileged")` i `Data.provider_id` z listy dostawców spoza UE (watchlist) | High |
| Seria blokad agenta | `call.blocked` ≥ 20 w 15 min dla jednego `SubjectId` | Medium |
| Bramka lokalna offline | `gateway.offline` | High |
| Klucz API unieważniony poza oknem zmian | `credential.revoked` poza godzinami pracy | Medium |
| Incydent krytyczny w GOVai | `incident.opened` z `Severity == "critical"` | High |

Kolejne SIEM-y (Splunk HEC, Elastic) dołączą jako nowe `siem_connectors.kind` z tym samym strumieniem i kursorem.
